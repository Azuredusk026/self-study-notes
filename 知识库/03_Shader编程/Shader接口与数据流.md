# Shader接口与数据流

CPU 上传参数后 Shader 却读到错位值，根源常在于两端内存对齐与打包规则不一致。明确顶点布局、常量缓冲对齐与资源视图契约，能把编译期绑定错误与运行时数据错位分开定位。

## 接口与布局

下面的数据流图展示了数据从 CPU 结构体与顶点缓冲进入 Vertex/Pixel Shader，再写入颜色与深度附件的接口契约，重点观察跨阶段连接点的对齐与绑定边界：

```mermaid
flowchart LR
    CPU["CPU 结构体与数据上传\n按 16B 边界对齐与频率分槽"] -->|"cbuffer / StructuredBuffer"| Bind["资源视图与状态契约\nSRV 只读 / UAV 读写 / Sampler"]
    VB["Vertex Buffer + Input Layout\n格式与步长校验"] --> VS["Vertex Shader\n读取属性与常量，输出 Varying"]
    Bind --> VS
    Bind --> PS["Pixel / Fragment Shader\n采样纹理，消费内建系统值"]
    VS -->|"Semantic / Location\n透视插值或 flat"| PS
    PS -->|"RTV / DSV 与深度写约束"| Out["颜色与深度附件输出"]
```
*Fig. 01 · 流程图：CPU 参数上传、顶点输入、着色器阶段语义传递与输出附件之间的契约链路。*

### HLSL、GLSL 和 ShaderLab

- HLSL 是 Direct3D 体系常用的着色语言，也被 Unity、Unreal 和现代跨平台编译链广泛使用。
- GLSL 是 OpenGL 体系的着色语言。
- Vulkan 常使用 SPIR-V 中间表示，源语言可以是 GLSL、HLSL 或其他前端。
- Unity ShaderLab 负责声明 SubShader、Pass、状态和属性；其中的 HLSL 才是 GPU 程序。

跨平台适配的核心摩擦集中在资源绑定模型、坐标约定、编译目标和引擎生成代码，着色语言本身的语法差异相对容易映射。

### 顶点输入

Vertex Shader 通常读取：

- Position；
- Normal、Tangent；
- UV、Vertex Color；
- Skin Weight 和 Bone Index；
- Instance ID 或自定义实例数据。

数据来自 Vertex Buffer。Input Layout/Vertex Declaration 说明每个属性的格式、步长和位置。Shader 声明与 Buffer 实际布局不一致时，渲染结果会直接出错，而图形 API 通常只检查字节边界，语义错位需开发者主动核对。

### Constant、Uniform 和 Buffer

同一个 Draw 中保持不变的小数据通常放在 Constant/Uniform Buffer：

- 变换矩阵；
- 相机和时间；
- 光源参数；
- 材质参数。

GPU 读取常量时偏好对齐后的连续布局。HLSL传统Constant Buffer按16字节向量边界装填，变量不能跨越该边界；`float3`后可接一个float填满16字节，而float2若放不下就从下一边界开始。CPU 结构、Shader 结构和 API 绑定必须使用同一布局。

大量结构化数据可以使用 Structured Buffer、Byte Address Buffer 或 Storage Buffer。它们比普通常量灵活，但访问成本、缓存行为和平台支持不同。

HLSL 用 `cbuffer` 声明常量缓冲区，并可用 `register(b0)` 指定绑定槽位。CPU 侧需要创建同样大小和布局的 Buffer，把数据写入后绑定到对应 Shader Stage。

D3D11动态资源常用`Map/Unmap`：`WRITE_DISCARD` 取得一段可重新分配的写入区域，适合整块替换；`NO_OVERWRITE` 保证不会覆盖 GPU 尚未读取的区间，适合环形缓冲中的追加写入。NO_OVERWRITE在常量缓冲等用途上的支持受D3D11版本与能力标志限制。D3D12上传堆和Vulkan映射内存使用不同的接口；共同要求是避免覆盖GPU仍在读取的区间。

常量应按更新频率拆分为多个独立 Buffer，避免低频全局数据随高频逐对象参数一起反复上传：

- Per-frame：时间、全局环境；
- Per-view：相机、投影和曝光；
- Per-material：材质参数；
- Per-draw：对象矩阵和对象 ID。

频率分组能避免只改一个对象时重新上传全局数据。Unity SRP Batcher 要求材质属性位于 `UnityPerMaterial`，引擎按对象提供的数据位于 `UnityPerDraw`，并保持各 Pass 的布局一致。违反布局约定会失去批处理兼容性或读到错误偏移。

#### 对齐示例

以下 HLSL 常量缓冲声明按 Direct3D 16 字节向量边界对齐（单位：字节），输入视角矩阵 `ViewProjection`、世界空间相机位置 `CameraPositionWS`、曝光值 `Exposure` 与屏幕尺寸 `RenderSize`/`InvRenderSize`，打包为 96 字节：

```hlsl
// @title: 16 字节对齐的 PerView 常量缓冲布局 | HLSL 机制片段
cbuffer PerView : register(b1)
{
    row_major float4x4 ViewProjection; // 偏移 0, 占 64B
    float3 CameraPositionWS;           // 偏移 64, 占 12B
    float Exposure;                    // 偏移 76, 占 4B (填满 16B)
    float2 RenderSize;                 // 偏移 80, 占 8B
    float2 InvRenderSize;              // 偏移 88, 占 8B (总计 96B)
};
```

CPU 侧对应结构体采用相同字段顺序、32 位浮点精度和 `alignas(16)` 对齐规则声明，并用 `static_assert` 校验总字节数满足 16 字节倍数：

```cpp
// @title: 与 HLSL cbuffer 等距对齐的 CPU 端 PerView 结构体 | C++ 机制片段
struct alignas(16) PerViewConstants
{
    Matrix4x4 viewProjection;
    Float3 cameraPositionWS;
    float exposure;
    Float2 renderSize;
    Float2 invRenderSize;
};
// 仅校验总大小满足 16B 倍数；逐字段偏移仍需配合 offsetof 与 Shader 反射核对
static_assert(sizeof(PerViewConstants) % 16 == 0);
```

本例32位float和4×4矩阵下，偏移依次为0、64、76、80、88字节，总大小96字节。`static_assert` 仅能校验总字节数对齐到 16 的倍数，还须用 `offsetof` 和 Shader 反射逐字段核对偏移。row_major说明缓冲中的矩阵排列；`mul`的操作数顺序另行决定向量变换约定。GLSL 的 `std140`、HLSL `cbuffer` 与结构化 Buffer 使用的布局规则也不能混用。

### 字节错位的定位

以 PerView 布局为例，若CPU省掉Exposure字段，把RenderSize写在偏移76，而Shader仍按偏移80读取，CPU上传宽1920、高1080时，Shader的Exposure会把宽度当曝光，RenderSize.x会读到高度，RenderSize.y则来自后续字段。两端字段名称都正确，96字节总大小也可能因尾部填充保持正确，画面仍会异常。

先在CPU把每个字段填成易区分的值，再查看捕获中的原始字节与Shader反射偏移。对应PerView布局，CameraPosition从64开始占12字节、Exposure在76、RenderSize在80，逐字段核对可以直接定位第一处偏移。修正结构体后再检查绑定槽与上传时机；仅改Shader变量名不会改变字节含义。

## 资源访问

### 资源视图与访问权限

同一底层资源可以通过不同视图进入管线。Direct3D 常见名称包括：

- SRV（Shader Resource View）：Shader 只读访问纹理或 Buffer；
- UAV（Unordered Access View）：Shader 随机读写，常用于 Compute 和图像写入；
- RTV（Render Target View）：作为颜色输出；
- DSV（Depth Stencil View）：作为深度模板输出。

视图决定同一底层资源的格式解释、Mip、数组层和允许的访问方式，底层物理内存保持共享。资源从 Render Target 写入转为 Shader 读取时，现代显式 API 还需要正确的 Resource State、Barrier 和同步范围。在缺少合法读写模型与同步时，对重叠子资源的并发读写会形成冲突；调试时应同时检查视图、槽位和状态转换。

| 绑定与视图类型 | Shader 访问权限 | 布局与同步契约 | 典型数据与排查重点 |
| :--- | :--- | :--- | :--- |
| Constant Buffer (`cbuffer` / UBO) | 只读小块常量 | 16 字节向量边界装填，禁止跨界打包 | 按 Per-frame/view/material/draw 分频；核对 `offsetof` 与反射偏移 |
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

## 阶段数据

### Varying 和插值

Vertex Shader 输出会在三角形内部插值，再进入 Pixel Shader。常见数据有 UV、世界位置、法线和颜色。

注意：

- 方向插值后通常需要重新归一化；
- 使用太多 Varying 会增加寄存器和带宽压力；
- `flat/nointerpolation` 不做插值，适合 ID 等离散数据；
- `noperspective` 使用屏幕线性插值，不做透视修正。

以下是展示 HLSL 顶点到片元阶段语义、系统值与插值修饰符的机制片段：`materialId` 通过 `nointerpolation` 保持离散整数，`screenUV` 通过 `noperspective` 执行屏幕线性插值，世界法线在片元阶段依据 `SV_IsFrontFace` 校正朝向并重新归一化。

```hlsl
// @title: 顶点到片元阶段语义、插值修饰符与系统值输出 | HLSL 机制片段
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
    // 将法线方向映射到 [0, 1] 作为阶段契约与正反面诊断输出
    return float4(n * 0.5f + 0.5f, (float)(input.materialId & 255u) / 255.0f);
}
```

### Semantic 和 Location

HLSL 常用 `POSITION`、`TEXCOORD0`、`SV_Position` 等 Semantic 连接阶段。GLSL/Vulkan 常用显式 Location。

System Value 是图形管线固定阶段自动提供的内置数据（例如 Vertex ID、Instance ID、Position、Depth），由硬件或管线直接注入，独立于用户提供的普通顶点属性。

#### GLSL 接口块与片元内建输入

接口块把跨阶段的多个字段组织在一起。以下 OpenGL GLSL 330 片段以顶点位置 `positionOS` 为输入、输出片元颜色 `color`（`location = 0`）并按名称 `VertexData` 链接两阶段（`vsOut` 与 `fsIn` 实例名可不同，成员类型、顺序、数组与限定符须一致；顶点端由宿主补全 `main` 与矩阵赋值）：

```glsl
// @title: GLSL 330 同名接口块链接与片元内建输入 | GLSL 片段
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

片元 Shader 可以写 `gl_FragDepth` 覆盖光栅器生成的深度。任意改写深度会限制提前深度测试；能保证写出值只比原深度更近或更远时，可使用保守深度布局向驱动声明约束。验证时同时显示颜色和深度附件：接口错配常表现为属性全零或跳变，深度约定错误会表现为遮挡反转或 Early-Z 效率下降。

## 数值与控制流

### 精度

`float`、`half`、`min16float` 的实际位宽和运算方式受目标平台、编译器和 GPU 影响。桌面 GPU 可能把 `half` 仍按 32 位执行，移动 GPU 则可能真正受益。

低精度容易出问题的位置：

- 大世界坐标；
- 深度和重建；
- 长时间累积；
- HDR 亮度；
- 很小的法线或概率值。

精度优化必须看编译结果和目标硬件，不应只改类型名。

### 分支

#### 编译期分支

预处理宏会产生不同程序。未选中的代码不会进入当前变体，但组合过多会增加编译、包体和加载成本。

#### 运行时分支

条件在运行时判断。若同一 Wave 中线程走不同路径，GPU 可能依次执行两边并屏蔽不参与的 Lane。

运行时分支的实际开销取决于控制流一致性与分支体量，以下场景通常具备较高效率：

- 条件在整个 Draw 中一致时，通常不会产生像素间发散；
- 分支能跳过很重的工作时可能值得；
- 很短的分支可能被编译器改成无分支选择。

### Shader Graph

Shader Graph 是生成 Shader 源码的可视化前端，最终仍编译并运行在同一条 GPU 管线上。所有节点最终都会展开为采样、算术、分支、Varying 和 Pass。

检查 Shader Graph 性能时，应直接核查生成代码、变体数量、纹理采样数和最终编译指令，画布上的节点数本身无法反映真实 GPU 开销。

## 调试方法

- 结合编译后的 HLSL、SPIR-V 或 ISA 核对最终指令与寄存器分配，补足纯源码阅读的盲区。
- 在 RenderDoc 中检查资源绑定、Constant Buffer 和 Shader Input/Output。
- 用纯色或方向 RGB 逐段验证中间结果。
- 对比引擎坐标转换函数和手写矩阵结果。
- 在不同平台检查精度、UV 原点、深度范围和纹理格式。

## 相关主题

- [[02_GPU与光栅化管线/渲染帧流程]]
- [[03_Shader编程/Shader Variant管理]]
- [[03_Shader编程/Compute Shader]]、[[03_Shader编程/GPU归约与前缀和]]、[[03_Shader编程/GPU异步回读]]
- [[06_纹理技术/纹理采样与过滤]]

实现与验证：[compile_shader.py](../examples/revision/compile_shader.py)从正文提取PerView，使用全部字段生成入口，经DXC编译并检查反射偏移0/64/76/80/88和大小96字节。GLSL 330的同名块和不同实例名通过离线链接，成员类型不匹配的反例被拒绝；CPU上传与实际OpenGL上下文仍未运行。

## 参考资料

- [Microsoft HLSL常量装填规则](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/dx-graphics-hlsl-packing-rules)：2026-10-22核读16字节跨界、结构及数组规则。
- [Khronos GLSL规范源文件，Interface Blocks](https://github.com/KhronosGroup/GLSL/blob/main/chapters/variables.adoc)：2026-10-22核读块名匹配与实例名可不同的条款。
- 矩阵与字段实际偏移由本库DXC反射探针检查，平台布局不得跨API推定。
