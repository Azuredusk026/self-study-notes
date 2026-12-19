# Shader接口与数据流

*[[00_知识库说明/知识地图#着色器与绘制状态|专题与自测 · 着色器与绘制状态]]*

把游戏窗口从 1280×720 拉到 1920×1080，场景突然变得过亮。看起来像曝光算法出了问题，实际可能是 CPU 把窗口宽度写到了着色器读取曝光值的位置。CPU 与 GPU 之间没有任何类型检查：一段内存被两端按各自的规则解释，字段名对得上、总字节数也对得上，画面照样出错。

一次绘制里，位置和 UV 随顶点变化，曝光和相机矩阵通常对整次绘制保持不变，表面颜色还要从纹理里取。**Shader 接口**规定这些数据从哪里来、按什么格式解释，以及计算结果交给谁。这条数据通路上任何一环的偏移、步长或访问权限对不上，都会以"位置错位""颜色发糊""莫名偏亮"的形式出现在最终画面上，而排查的难点在于现象与病因相隔很远。

本文的排版约定如下：字节偏移一律以常量的 CPU 结构体起始地址为 0 计，格式如 `偏移 76, 占 4B`；HLSL 常量缓冲按 16 字节向量边界装填，CPU 结构用 `alignas(16)` 与 `static_assert(offsetof(...))` 逐字段锁定；坐标统一用列向量并左乘；视图类型名称取 Direct3D 的 SRV、UAV、RTV、DSV，括号里附 OpenGL/Vulkan 的对应概念。

顺着这几个高频故障，下面把接口拆成四段来核对：

1. **窗口拉宽后画面整体过亮**：CPU 省掉一个 `float` 字段之后，96 字节总大小没变、字段名没改，为什么 Exposure 会读到宽度值。
2. **两次绘制都读偏移 76 却拿到不同曝光**：常量缓冲视图的绑定起点与 256 字节对齐，怎样把同一份参数放到两个不同的位置。
3. **顶点属性从哪儿来**：交错顶点布局的偏移与步长、`noperspective` 与 `nointerpolation` 插值修饰符各影响什么。
4. **同一张纹理的几种身份**：SRV、UAV、RTV、DSV 视图与 Texture/Sampler 分离带来的状态转换与采样开销。

## 用一个像素读懂两个着色阶段

先画 [[02_GPU与光栅化管线/渲染帧流程|那半张棋盘]]。在 8 × 8 的方格纸上，三个角分别落在左下、右下和左上。顶点程序每处理一个角，就交出一个裁剪位置和一对纹理坐标。三个角的 UV 依次为 $(0,0)$、$(1,0)$、$(0,1)$。先保持三个 $w$ 都为 1，暂时关掉混合、光照和显示转换，直接读线性颜色附件。

像素程序只做一件事，把 U 和 V 分别写进红、绿通道，蓝色写 0。左下角像素中心的读数约为 $(0.0625,0.0625,0)$。向右走一格，只有红色升到 0.1875。回到原处向上走一格，只有绿色升到 0.1875。顶点程序从没给出过 0.1875，这个数来自光栅器在三个角之间的插值。

现在只把右下角的 U 从 1 改为 0.5。三角形外形不动，整片红色减半，绿色保持原样。再给像素程序一个统一的曝光倍数 2，让它乘上输出颜色。红色恢复，绿色却翻倍了。只看红通道，两次变化正好抵消。把两个通道一起看，就能分辨随顶点变化的属性和整次绘制共用的常量。

最后才把渐变换成棋盘采样。渐变就已错位，先核对"从顶点到片元"里的属性偏移与插值。渐变正确，方格边缘却变糊，先在"资源视图与访问权限"里分清纹理与采样器。若缩放窗口连两个通道的亮度都一起改了，接着查下面的曝光值究竟写在哪四个字节里。

```mermaid
flowchart LR
    CPU["CPU 结构体与数据上传<br/>按 16B 边界对齐与频率分槽"] -->|"cbuffer / StructuredBuffer"| Bind["资源视图与访问方式<br/>SRV 只读 / UAV 读写 / Sampler"]
    VB["Vertex Buffer + Input Layout<br/>格式与步长校验"] --> VS["Vertex Shader<br/>读取属性与常量，输出 Varying"]
    Bind --> VS
    Bind --> PS["Pixel / Fragment Shader<br/>采样纹理，读取内建系统值"]
    VS -->|"Semantic / Location<br/>透视插值或 flat"| PS
    PS -->|"RTV / DSV 与深度写约束"| Out["颜色与深度附件输出"]
```

## CPU 写入的字节怎样变成常量

同一个 Draw 中保持不变的小数据通常放在 Constant/Uniform Buffer：

- 变换矩阵；
- 相机和时间；
- 光源参数；
- 材质参数。

GPU 读取常量时偏好对齐后的连续布局。HLSL传统Constant Buffer按16字节向量边界装填，变量不能跨越该边界；`float3` 后可接一个float填满16字节，而float2若放不下就从下一边界开始。CPU 结构、Shader 结构和 API 绑定必须使用同一布局。

### 一个 96 字节的视图参数块

HLSL 用 `register(b1)` 指定常量缓冲槽。矩阵占 64 字节，相机位置占 12 字节，剩下的 4 字节正好容纳曝光值。

```hlsl
// @title: 96 字节 PerView 常量块 | 偏移 0/64/76/80/88 逐字段对齐
cbuffer PerView : register(b1)
{
    row_major float4x4 ViewProjection; // 偏移 0, 占 64B
    float3 CameraPositionWS;           // 偏移 64, 占 12B
    float Exposure;                    // 偏移 76, 占 4B (填满 16B)
    float2 RenderSize;                 // 偏移 80, 占 8B
    float2 InvRenderSize;              // 偏移 88, 占 8B (总计 96B)
};
```

CPU 端要按相同顺序写入。下面假设 `Float3` 紧密占用 12 字节，矩阵元素按行存放。

```cpp
// @title: CPU 侧镜像结构 | 用 static_assert 把偏移钉死在编译期
struct alignas(16) PerViewConstants
{
    Matrix4x4 viewProjection;
    Float3 cameraPositionWS;
    float exposure;
    Float2 renderSize;
    Float2 invRenderSize;
};
static_assert(sizeof(PerViewConstants) == 96);
static_assert(offsetof(PerViewConstants, cameraPositionWS) == 64);
static_assert(offsetof(PerViewConstants, exposure) == 76);
static_assert(offsetof(PerViewConstants, renderSize) == 80);
static_assert(offsetof(PerViewConstants, invRenderSize) == 88);
```

以 PerView 布局为例，若CPU省掉Exposure字段，把RenderSize写在偏移76，而Shader仍按偏移80读取，CPU上传宽1920、高1080时，Shader的Exposure会把宽度当曝光，RenderSize.x会读到高度，RenderSize.y则来自后续字段。两端字段名称都正确，96字节总大小也可能因尾部填充保持正确，画面仍会异常。

在抓帧工具中看 `b1` 的原始字节，再对照编译器反射给出的字段偏移。若偏移 76 处的值跟窗口宽度一起变化，就能找到那次错误的写入。

### 两次绘制都读偏移 76，为什么曝光不同

给棋盘和棋子各准备一份 `PerView`，把两份记录放在同一块上传内存里。**绑定起点**决定本次绘制把哪个字节当作记录开头。以 D3D12 的常量缓冲视图（CBV）为例，假设缓冲起始地址已经按 256 字节对齐。给每份记录单独建视图时，视图大小向上补到 256 字节，下一份记录也从对齐处开始。

```text
缓冲内偏移      0         76    96              256      332   352       512
               | 棋盘参数  E=1 |    空余         | 棋子参数 E=2 |   空余   |
视图起点        ↑                               ↑
```

用 Python 模拟两次上传即可检查地址。`<f` 按小端顺序读写一个 32 位浮点数。

```python
# @title: 模拟 256B 对齐的两份 PerView | 偏移 76 与 332 各存一个曝光
from struct import pack_into, unpack_from

stride = ((96 + 255) // 256) * 256
upload = bytearray(2 * stride)
for i, e in enumerate((1.0, 2.0)):
    pack_into('<f', upload, i * stride + 76, e)
for base in (0, stride):
    print(unpack_from('<f', upload, base + 76)[0])
```

第二次读的是 $256+76=332$。若 CPU 按 `sizeof(PerViewConstants)` 紧挨着写，第二个曝光会落到 $96+76=172$，视图仍读 332。这个例子的内存初始为零，所以读到 0。实际复用上传内存时，还可能读到上一帧留下的值。若 332 处是 2，画面却仍用 1，就该查第二次绘制绑定到 `b1` 的视图起点。这里的 256 来自 [D3D12 的 CBV 对齐要求](https://learn.microsoft.com/en-us/windows/win32/direct3d12/creating-descriptors)，HLSL 里 `Exposure` 的偏移始终是 76。

### 按更新频率组织常量

常量应按更新频率拆分为多个独立 Buffer，避免低频全局数据随高频逐对象参数一起反复上传：

- Per-frame：时间、全局环境；
- Per-view：相机、投影和曝光；
- Per-material：材质参数；
- Per-draw：对象矩阵和对象 ID。

频率分组能避免只改一个对象时重新上传全局数据。Unity SRP Batcher 要求材质属性位于 `UnityPerMaterial`，引擎按对象提供的数据位于 `UnityPerDraw`，并保持各 Pass 的布局一致。违反布局约定会失去批处理兼容性或读到错误偏移。

D3D11动态资源常用`Map/Unmap`：`WRITE_DISCARD` 取得一段可重新分配的写入区域，适合整块替换；`NO_OVERWRITE` 保证不会覆盖 GPU 尚未读取的区间，适合环形缓冲中的追加写入。NO_OVERWRITE在常量缓冲等用途上的支持受D3D11版本与能力标志限制。D3D12上传堆和Vulkan映射内存使用不同的接口；共同要求是避免覆盖GPU仍在读取的区间。

## 从顶点到片元

一个交错存放的位置、法线和 UV 的顶点，可以用两个 `float3` 加一个 `float2` 表示。紧密排列时，三个属性的偏移分别为 0、12 和 24 字节，步长 32 字节。输入布局把这些字节对应到着色器的属性。实例编号等系统值还可以由管线提供。

### Varying 和插值

Vertex Shader 输出会在三角形内部插值，再进入 Pixel Shader。常见数据有 UV、世界位置、法线和颜色。

注意：

- 方向插值后通常需要重新归一化；
- 使用太多 Varying 会增加寄存器和带宽压力；
- `flat/nointerpolation` 不做插值，适合 ID 等离散数据；
- `noperspective` 使用屏幕线性插值，不做透视修正。

下面让材质编号在整个三角形上保持不变，让屏幕坐标在屏幕空间线性插值，再根据正反面调整法线。

```hlsl
// @title: 顶点→片元属性传递 | normal/uv 透视插值，screenUV 屏幕线性，materialId 不插值
struct VSInput
{
    float3 positionOS : POSITION;
    float3 normalOS   : NORMAL;
    float2 uv         : TEXCOORD0;
    uint   instanceId : SV_InstanceID;
};

struct VSOutput
{
    float4               positionCS : SV_Position;
    float3               normalWS   : TEXCOORD0;
    float2               uv         : TEXCOORD1;
    noperspective float2 screenUV   : TEXCOORD2;
    nointerpolation uint materialId : TEXCOORD3;
};

float4 PSMain(VSOutput input, bool isFrontFace : SV_IsFrontFace) : SV_Target0
{
    float3 n = normalize(input.normalWS);
    n = isFrontFace ? n : -n;
    // 将法线方向映射到 [0, 1] 作为正反面和法线方向的可视化结果
    return float4(n * 0.5f + 0.5f, (float)(input.materialId & 255u) / 255.0f);
}
```

### Semantic 和 Location

HLSL 常用 `POSITION`、`TEXCOORD0`、`SV_Position` 等 Semantic 连接阶段。GLSL/Vulkan 常用显式 Location。

例如 `SV_Position` 在顶点阶段输出齐次裁剪位置，进入像素阶段后表示光栅器生成的屏幕位置。即使语义名称相同，也要结合阶段理解它的单位。

#### GLSL 接口块与片元内建输入

GLSL 可以用接口块把要传递的字段放在一起。下例把顶点与片元声明并列展示，两个阶段各有自己的入口。

```glsl
// @title: GLSL 接口块与内建输入 | gl_FrontFacing 翻法线，gl_FragCoord 画 8×8 棋盘
// Vertex Shader
layout(location = 0) in vec3 positionOS;
out VertexData { vec2 uv; vec3 normalWS; } vsOut;

// Fragment Shader
in VertexData { vec2 uv; vec3 normalWS; } fsIn;
layout(location = 0) out vec4 color;

void main()
{
    // 依据绕序翻转背面法线，并用窗口像素坐标生成 8×8 诊断棋盘格
    vec3 normal = gl_FrontFacing ? fsIn.normalWS : -fsIn.normalWS;
    float checker = mod(floor(gl_FragCoord.x / 8.0)
                      + floor(gl_FragCoord.y / 8.0), 2.0);
    color = vec4(normalize(normal) * 0.5 + 0.5, checker);
}
```

`gl_FragCoord.xy` 是窗口空间片元坐标，原点和像素中心约定应以当前 API 设置为准。`gl_FrontFacing` 来自图元绕序与正反面判断，双面材质可以用它翻转几何法线，但 Normal Map 的切线手性也要一致处理。

片元着色器写入 `gl_FragDepth` 可以替换插值深度，也会限制提前测试。已知深度只向一个方向改变时，可以使用保守深度声明。

## 资源视图与访问权限

同一底层资源可以通过不同视图进入管线。Direct3D 常见名称包括：

- SRV（Shader Resource View）：Shader 只读访问纹理或 Buffer；
- UAV（Unordered Access View）：Shader 随机读写，常用于 Compute 和图像写入；
- RTV（Render Target View）：作为颜色输出；
- DSV（Depth Stencil View）：作为深度模板输出。

视图决定同一底层资源的格式解释、Mip、数组层和允许的访问方式，底层物理内存保持共享。资源从 Render Target 写入转为 Shader 读取时，现代显式 API 还需要正确的 Resource State、Barrier 和同步范围。在缺少合法读写模型与同步时，对重叠子资源的并发读写会形成冲突；调试时应同时检查视图、槽位和状态转换。

| 绑定与视图类型 | Shader 访问权限 | 布局与同步 | 典型数据与排查重点 |
| :--- | :--- | :--- | :--- |
| Constant Buffer (`cbuffer` / UBO) | 只读小块常量 | 传统 HLSL 按 16 字节向量装填，UBO 依布局而定 | 按 Per-frame/view/material/draw 分频；核对 `offsetof` 与反射偏移 |
| Structured / Storage Buffer | 只读 (SRV) 或读写 (UAV) | 遵循结构化元素步长，独立于 `cbuffer`/`std140` 规则 | 大规模实例、骨骼与计算缓冲；核查元素 stride 与读写状态 |
| Texture + Sampler (SRV) | 只读采样与过滤 | 明确格式解码、sRGB 线性化、Mip 与寻址模式 | 分离纹理数据与采样状态；三线性/各向异性触发多笔显存读取 |
| Unordered Access View (UAV) | 随机并发读写 | 读写切换与并发区段配置显式 Barrier 同步 | Compute 输出与图像写入；排查竞态与写后读屏障缺失 |
| RTV / DSV 附件视图 | 光栅化阶段颜色/深度输出 | 转为后续 SRV 读取前执行 Resource State 转换 | 核对深度约定与 `gl_FragDepth` 对 Early-Z 的影响 |

### Texture 和 Sampler

Texture 保存数据。Sampler 描述如何读取：过滤、寻址、LOD 等。

它们在某些 API 中可以独立绑定，也可以组合成一个对象。引擎可能复用 Sampler，避免每张纹理重复创建相同状态。

一次纹理采样包含：

1. 计算坐标；
2. 选择 Mip；
3. 应用寻址；
4. 读取并按资源格式解码Texel；
5. 对sRGB颜色先转换到线性域，再执行所需过滤；
6. 返回采样结果。

因此单次纹理采样指令在三线性或各向异性过滤下可能触发多次显存与缓存读取。

## HLSL、GLSL 和 ShaderLab

- HLSL 是 Direct3D 体系常用的着色语言，也被 Unity、Unreal 和现代跨平台编译链广泛使用。
- GLSL 是 OpenGL 体系的着色语言。
- Vulkan 常使用 SPIR-V 中间表示，源语言可以是 GLSL、HLSL 或其他前端。
- Unity ShaderLab 负责声明 SubShader、Pass、状态和属性；其中的 HLSL 才是 GPU 程序。

### Shader Graph

Shader Graph 是生成 Shader 源码的可视化前端，最终仍编译并运行在同一条 GPU 管线上。生成的程序可能包含采样、算术、分支、Varying 和 Pass。

节点图中两条支路可能共用一次采样，也可能分别在不同 Pass 中生成代码。查看生成的源码和最终编译指令，才能知道实际留下了多少次读取。

## 数值精度

`float`、`half`、`min16float` 的实际位宽和运算方式受目标平台、编译器和 GPU 影响。桌面 GPU 可能把 `half` 仍按 32 位执行，移动 GPU 则可能真正受益。

低精度容易出问题的位置：

- 大世界坐标；
- 深度和重建；
- 长时间累积；
- HDR 亮度；
- 很小的法线或概率值。

在大世界坐标附近试一段很小的位移，再观察变换后的位置。如果两个不同位置在低精度表示下已经相同，后面即使用更高精度做减法也恢复不了差值。

## 着色器中的分支

一个材质开关可以决定编译时保留哪段代码，也可以在绘制时决定执行哪段代码。

给棋盘加一个显示 UV 的调试开关。同一次绘制共用一个开关，整片都会走同一路。若改成左半边显示 UV、右半边显示棋盘，靠近分界线的线程就可能要分别执行两边的代码。再把开关写进编译条件，打包时若只保留棋盘程序，运行时修改常量也调不出渐变了。[[03_Shader编程/Shader Variant管理|Shader Variant 管理]] 从这里继续区分程序有没有生成、有没有留下、第一次调用要等多久。

如果目标改成把棋盘缩成一张小图，可以直接给每个输出位置分配工作。此时没有三个角帮忙提供 UV，得从线程编号算出要读的纹素。[[03_Shader编程/Compute Shader|Compute Shader]] 先复制一张图，再用同一批编号做缩小和统计。

### 编译期分支

预处理宏会产生不同程序。未选中的代码不会进入当前变体，但组合过多会增加编译、包体和加载成本。

### 运行时分支

条件在运行时判断。若同一 Wave 中线程走不同路径，GPU 可能依次执行两边并屏蔽不参与的 Lane。

运行时分支的实际开销取决于控制流一致性与分支体量，以下场景通常具备较高效率：

- 条件在整个 Draw 中一致时，通常不会产生像素间发散；
- 分支能跳过很重的工作时可能值得；
- 很短的分支可能被编译器改成无分支选择。

## 相关主题

**接着读**　[[02_GPU与光栅化管线/GPU执行与访存|GPU 执行与访存]]　·　[[00_知识库说明/知识地图#着色器与绘制状态|回到专题自测]]

- [[02_GPU与光栅化管线/渲染帧流程|渲染帧流程]]
- [[03_Shader编程/Shader Variant管理|Shader Variant管理]]
- [[03_Shader编程/Compute Shader|Compute Shader]]、[[03_Shader编程/GPU归约与前缀和|GPU归约与前缀和]]、[[03_Shader编程/GPU异步回读|GPU异步回读]]
- [[06_纹理技术/纹理采样与过滤|纹理采样与过滤]]

**试一试**　窗口从 1280×720 拉到 1920×1080 后画面整体变亮，但总字节数与字段名都没变，先在抓帧数据里核对什么？

> [!question]- 展开看推理
> 看常量缓冲反射出的字段偏移，再对照原始字节。若偏移 76 处的值随窗口宽度变化，说明 CPU 结构体少了一个 `float`，把 `RenderSize` 顶到了 `Exposure` 的位置上；总大小靠尾部填充仍是 96 字节，所以 `sizeof` 检查不会报错。

## 参考资料

- [Microsoft HLSL常量装填规则](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/dx-graphics-hlsl-packing-rules)
- [Khronos GLSL规范源文件，Interface Blocks](https://github.com/KhronosGroup/GLSL/blob/main/chapters/variables.adoc)
- [Fabian Giesen: A trip through the Graphics Pipeline](https://fgiesen.wordpress.com/2011/07/09/a-trip-through-the-graphics-pipeline-2011-index/) 按阶段讲清顶点属性、插值与资源绑定的硬件视角。
- [视图变换和投影变换矩阵的原理及推导，以及OpenGL，DirectX和Unity的对应矩阵](https://zhuanlan.zhihu.com/p/362713511) 对应本文常量的矩阵布局与行主序/列主序差异部分。
