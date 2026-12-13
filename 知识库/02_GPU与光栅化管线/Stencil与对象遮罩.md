# Stencil与对象遮罩

多个遮罩组合后裁掉目标对象，通常源于模板位相互覆写。先对齐 8 位模板的位段分配、读/写掩码以及 `sfail`/`dpfail`/`dppass` 更新时机，才能避免通道间状态污染。

## Stencil

Stencil Buffer 保存少量整数位。每个样本可以根据比较结果执行 Keep、Replace、Increment 等操作。

常见用途：

- 标记角色或区域，限制后处理；
- Light Volume 中限制灯光计算；
- Portal 和 Mask；
- 镜面、描边和特殊材质分类。

Stencil可在允许提前测试的条件下减少着色，但附件访问与状态仍有成本，位数也有限。项目需要统一位分配，否则不同系统会互相覆盖。

### 用模板做对象分类

超出单个效果的用法是把模板当作全局的像素分类系统：几何阶段给每类对象写入约定的模板值，后续各 Pass 用模板测试筛选自己关心的像素。

这与在 Shader 内读取材质 ID 分支判断是两种不同层次的手段：

| | 模板测试 | Shader 内分类标记 |
|---|---|---|
| 决定的事 | 这个像素要不要进这个 Pass | 进来之后走哪个分支 |
| 执行时机 | 光栅化阶段，硬件完成 | 片元着色器内 |
| 成本 | 能提前执行模板测试时，可省去被拒绝样本的着色；时机受材质和 API 约束 | 需执行相应着色代码后判断 |

合理的分工是：模板做大类切分（天空、角色、场景），着色器内的分类标记做大类内部的细分（角色中的皮肤、头发、布料）。

### 位分配与数值顺序

模板通常只有 8 位，所有系统共享，因此位分配必须全局规划。一种常见结构是低位留给临时标记（如光体积），高位段编码对象大类。

数值的**排列顺序**可以用来减少比较次数。若角色、普通物体、地形依次取递增值，一次 `GreaterEqual` 比较配合适当的读掩码就能同时覆盖这三类，而把天空这类取更高值的对象排除在外（输入 8 位模板值与 `readMask`/`reference`，输出布尔通过结果）：

```text
// @title: 高 4 位对象大类编码与 GreaterEqual 区间筛选示例 | 掩码规则示例
Character = 0x10
Lit       = 0x20
Terrain   = 0x30
Sky       = 0x80

readMask = 0xF0, reference = 0x30, compare = GreaterEqual
→ 一次比较命中全部三类 PBR 对象，排除天空
```

本例采用 OpenGL 比较语义：`(reference & readMask) op (stencil & readMask)`。`0x30 >= 0x10/0x20/0x30` 为真，`0x30 >= 0x80` 为假。零值仍满足比较，因此未标记样本需由其他条件排除，或使用精确分类判断。数值区间能减少比较，但分配方案会受排序约束。

### 位宽紧张下的取舍

假设高4位保存对象大类，低4位由局部效果使用。把皮肤归入角色大类后，贴花可一次排除全部角色；需要单独处理皮肤的通道则读取材质分类缓冲。这个分工要求皮肤识别数据在消费时仍可访问，节省的模板位也必须足以抵消额外数据读取。

写掩码控制更新哪些位。设操作结果为 $v$，原值为 $s$，8位写掩码为 $m$，最终值是 $(s\mathbin{\&}\sim m)\mathbin{|}(v\mathbin{\&}m)$。例如原值0x15、Replace值0x20、写掩码0xF0，结果为0x25；低4位的0x5保留下来。

模板失败时执行 `sfail`；模板通过但深度失败时执行 `dpfail`；两者都通过时执行 `dppass`。选中Replace分支后仍受写掩码约束。对象分类通常只在深度通过时写入，否则后方对象会覆盖前方表面的类别。

以下 C++ 机制片段以 8 位模板的高 4 位对象类别掩码与低 4 位局部效果掩码为输入（基于 OpenGL 状态接口），通过写掩码隔离几何分类写入与局部标记清理：

```cpp
// @title: 隔离高 4 位对象分类写入与低 4 位局部模板清理 | C++ 机制片段
constexpr uint8_t kCategoryMask    = 0xF0; // 高 4 位：全局对象大类
constexpr uint8_t kLocalEffectMask = 0x0F; // 低 4 位：光体积/描边等临时标记
constexpr uint8_t kCatCharacter    = 0x10;
constexpr uint8_t kCatLit          = 0x20;
constexpr uint8_t kCatTerrain      = 0x30;
constexpr uint8_t kCatSky          = 0x80;

// GBuffer 几何 Pass：仅在深度通过时写入高 4 位对象类别，保留低 4 位临时标记
void BindCategoryWriteState(uint8_t categoryBits) {
    glEnable(GL_STENCIL_TEST);
    glStencilFunc(GL_ALWAYS, categoryBits & kCategoryMask, kCategoryMask);
    glStencilOp(GL_KEEP, GL_KEEP, GL_REPLACE);
    glStencilMask(kCategoryMask);
}

// 局部效果清理：仅对低 4 位清零，保持高 4 位全局分类完整
void ClearLocalStencilBits(uint8_t localMask) {
    glStencilMask(localMask & kLocalEffectMask);
    glClearStencil(0);
    glClear(GL_STENCIL_BUFFER_BIT);
}
```

下面的流程图完整追踪了单个样本如何经模板比较、深度测试选择对应更新操作，并最终受写掩码按位合成写回 Stencil Buffer。

```mermaid
flowchart TD
    In["输入样本\n(旧模板值 s, 参考值 ref, 读掩码 rMask, 写掩码 wMask)"] --> ST{"模板测试\n(ref AND rMask) op (s AND rMask)"}
    ST -->|"失败"| SFail["执行 sfail 操作\n生成候选值 v"]
    ST -->|"通过"| DT{"深度测试\n(关闭时视为通过)"}
    DT -->|"失败"| DPFail["执行 dpfail 操作\n生成候选值 v"]
    DT -->|"通过"| DPPass["执行 dppass 操作\n生成候选值 v"]
    SFail --> Mask["写掩码合成\nnewS = (s AND NOT wMask) OR (v AND wMask)"]
    DPFail --> Mask
    DPPass --> Mask
    Mask --> Out["写回 Stencil Buffer\n(仅更新 wMask 为 1 的位)"]
    DPPass -->|"样本可见"| Color["继续着色与颜色及深度写入"]
```
*Fig. 01 · 流程图：模板测试与深度测试分支选择 sfail/dpfail/dppass 候选值，并按写掩码合成回写 8 位模板缓冲。*

### 模板描边的执行顺序

模板描边需要两次绘制同一对象。以下 C++ 片段在当前有效 OpenGL 上下文与已绑定带模板 FBO 中运行，以正常材质 Pass 与法线扩张 Pass 为输入，将两遍描边结果写入当前颜色与共享深度模板附件：

```cpp
// @title: 独立演示通道下的两遍模板描边状态配置 | C++ 机制片段
// 独立演示通道独占8位模板；FBO已具备模板附件；关闭Scissor以清理整个附件
glDisable(GL_SCISSOR_TEST);
glStencilMask(0xFF);
glClearStencil(0);
glClear(GL_STENCIL_BUFFER_BIT);
glEnable(GL_DEPTH_TEST);
glDepthMask(GL_TRUE);
glEnable(GL_STENCIL_TEST);
glStencilOp(GL_KEEP, GL_KEEP, GL_REPLACE);

glStencilMask(0xFF);
glStencilFunc(GL_ALWAYS, 1, 0xFF);
DrawObject(materialPass);

glStencilMask(0x00);
glStencilFunc(GL_NOTEQUAL, 1, 0xFF);
glDisable(GL_DEPTH_TEST);
DrawObject(outlinePass); // Vertex Shader 沿法线扩张位置

glEnable(GL_DEPTH_TEST);
glStencilMask(0xFF);
glStencilFunc(GL_ALWAYS, 0, 0xFF);
glDisable(GL_STENCIL_TEST);
```

该 C++ 片段要求当前有效 OpenGL 上下文、已绑定 FBO 和着色程序；`DrawObject` 封装网格绑定与绘制。演示通道使用已知初始状态，并在退出后由下一通道重新设置状态。共享模板附件时需按位分配执行局部清理，避免全位清空破坏其他系统的标签。输入是同一网格、正常材质 Pass 和扩张描边 Pass；输出写入当前颜色附件和共享 Depth/Stencil Attachment。第一遍的 `GL_REPLACE` 只应发生在通过所选测试的样本上。第二遍关闭模板写入，防止描边区域污染后续对象。

第二遍关闭深度测试时，所有未标成 1 的扩张样本都能着色。第一遍只标记可见部分，所以遮挡区域的原物体内部也保留 0；第二遍会把这部分被遮挡的内部区域一并填满，产生实心填充效果，因此难以直接得到仅含外轮廓的透视描边。要让描边服从场景遮挡，可在第二遍保留深度测试。要得到完整物体轮廓的透视显示，则先单独绘制原网格的完整模板遮罩，关闭颜色写入与深度测试，再以扩张形状减去这份遮罩。

沿对象空间法线扩张在非均匀缩放、尖角和远近透视下会宽度不稳，扩张计算见[[11_NPR与风格化渲染/描边]]。验证时放一面墙遮住对象中部，逐次查看两遍 Draw 的模板输入、模板输出和颜色输出：遮挡内区是否着色可以直接区分“扩张形状填充”与“轮廓线”。

### 连续对象的模板寿命

若A和B都用模板值1标记，先画A本体、再画B本体、最后画A扩张壳，B区域也会让A的`NotEqual 1`失败。这个结果对应“联合对象外边缘”，无法保留A/B内部边界。想逐对象画线，可以先标A再画A的壳，随后只清理所属模板位，再处理B；这样改变了遮挡与覆盖顺序，还要验证B本体是否随后盖住A的线。需要稳定保留对象间边界时，独立ID提供比共享二值位更多的信息，见 [[11_NPR与风格化渲染/描边]]。清理位之前须确认后续通道已经消费它，整附件清零还会破坏其他效果的标签。

## 验证方法

- 在捕获中分别查看模板输入、比较值和三种更新操作。
- 组合描边、贴花和角色分类，检查位写入不会互相覆盖。
- 为数值区间比较枚举全部类别，确认天空和未标记像素被正确处理。

以下 HLSL 诊断视图参考实现以屏幕像素坐标 `SV_Position` 和只读模板纹理（`.g` 分量承载 8 位模板值）为输入，将高 4 位对象分类与低 4 位局部标记叠加着色输出：

```hlsl
// @title: 解码模板纹理高 4 位大类与低 4 位局部标记以排查覆写 | HLSL 诊断视图参考实现
// 诊断视图：解码 DXGI_FORMAT_X24_TYPELESS_G8_UINT 模板纹理的高/低 4 位
Texture2D<uint2> g_StencilSRV : register(t0); // .g 分量保存 8 位模板值

float4 DebugStencilPS(float4 svPos : SV_Position) : SV_Target
{
    uint stencil = g_StencilSRV.Load(int3(int2(svPos.xy), 0)).g;
    uint category = stencil & 0xF0u;
    uint localBits = stencil & 0x0Fu;

    float3 catColor = float3(0.08, 0.08, 0.08); // 0x00 未标记背景
    if      (category == 0x10u) catColor = float3(0.95, 0.35, 0.25); // Character
    else if (category == 0x20u) catColor = float3(0.25, 0.75, 0.40); // Lit
    else if (category == 0x30u) catColor = float3(0.65, 0.55, 0.30); // Terrain
    else if (category == 0x80u) catColor = float3(0.25, 0.55, 0.95); // Sky
    else if (category != 0x00u) catColor = float3(1.00, 0.00, 1.00); // 越界类别高亮

    // 低 4 位存在局部标记时叠加高亮条纹，便于检出跨系统覆写
    float stripe = ((int(svPos.x) + int(svPos.y)) & 4) ? 1.0 : 0.4;
    float3 outColor = (localBits != 0u) ? lerp(catColor, float3(1.0, 1.0, 0.2), 0.45 * stripe) : catColor;
    return float4(outColor, 1.0);
}
```

## 相关主题

- [[02_GPU与光栅化管线/渲染帧流程]]
- [[02_GPU与光栅化管线/可见性与合成]]
- [[06_纹理技术/纹理采样与过滤]]
- [[14_性能分析与优化/帧瓶颈诊断]]
- [[13_渲染架构/Draw Call与合批]]
- [[13_渲染架构/GBuffer布局]]

- [[02_GPU与光栅化管线/光栅化可见性]]

实现与验证：[raster_models.py](../examples/revision/raster_models.py) 与 [test_raster.py](../examples/revision/test_raster.py)枚举256个原值检查写掩码隔离，并核对分类比较结果，运行 `python -B 知识库/examples/revision/test_raster.py`。OpenGL上下文与两遍描边未运行；模板图像需用目标工程捕获。

## 参考资料

- [Khronos glStencilFunc规范源文件](https://github.com/KhronosGroup/OpenGL-Refpages/blob/main/gl4/glStencilFunc.xml)：2026-10-22核读mask参数与GL_GEQUAL条目，两边均先应用读掩码。
- [Khronos glStencilOp规范源文件](https://github.com/KhronosGroup/OpenGL-Refpages/blob/main/gl4/glStencilOp.xml)：2026-10-22核读sfail、dpfail、dppass和Replace定义。关闭深度测试时，模板通过也进入dppass分支。
