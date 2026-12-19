# Stencil与对象遮罩

*[[00_知识库说明/知识地图#可见性和透明合成|可见性和透明合成专题]]　·　入门读 [[02_GPU与光栅化管线/可见性与合成|可见性与合成]]*

选中一个角色时，希望只有轮廓亮起来。可以把角色稍微放大再画一遍，再减去身体原本占据的那部分像素。要减去哪部分，取决于第二次绘制是否知道第一次画到了哪里。**模板缓冲**（Stencil Buffer）正是给每个样本留下一小段整数标记的设备：既能当“选区遮罩”限制后续绘制的作用范围（窗框、镜面、门洞、局部光锥），又能把两次绘制的可见性关系编码进那 8 位整数里。

读之前先约定几件事：模板值是一个 8 位无符号整数，写作十六进制，位 7 到 0 中通常高几位记“对象大类”、低几位记“临时局部标记”；比较语义随 API 不同，本文以 OpenGL 的 `(reference & readMask) op (stencil & readMask)` 与 Direct3D 的 `ComparisonFunc` 说法对照；`sfail / dpfail / dppass` 分别指模板测试失败、模板通过但深度失败、两者都通过。涉及反向深度时沿用 [[02_GPU与光栅化管线/深度缓冲与位置重建|深度缓冲与位置重建]] 的约定，但模板本身的比较不需要知道深度方向。

顺着工程里最常见的两种需求，下文分四步走：

1. **一个样本怎样读写模板**：读掩码比较、三种分支动作、写掩码按位合并，用 `0x15 / Replace 0x20 / 写掩码 0xF0` 得到 `0x25` 的手算过程把机制钉死。
2. **两遍描边怎么算才不出错**：扩充网格 + `NOTEQUAL 1` 这类经典做法，在矮墙遮挡、关闭深度测试、连续多选角色三种情形下分别会穿什么帮。
3. **多个效果怎样共享这 8 位**：类别编码为什么能靠一次 `GreaterEqual` 同时选中多类对象，以及清理时为什么必须用写掩码只动自己那几位。
4. **怎么把模板值画成颜色自查**：用一张诊断视图解出高 4 位、低 4 位，直接看出哪一步跨系统覆写了别人的标记。

## 一个样本怎样读写模板

先看单样本上的完整决策。测试时，读掩码决定比较哪些位。比较结果和深度测试一起决定要执行的操作。最后，**写掩码**决定哪些位可以被改动。

模板失败时执行 `sfail`；模板通过但深度失败时执行 `dpfail`；两者都通过时执行 `dppass`。选中 Replace 分支后仍受写掩码约束。对象分类通常只在深度通过时写入，否则后方对象会覆盖前方表面的类别。

```mermaid
flowchart TD
    In["输入样本<br/>(旧模板值 s, 参考值 ref, 读掩码 rMask, 写掩码 wMask)"] --> ST{"模板测试<br/>(ref AND rMask) op (s AND rMask)"}
    ST -->|"失败"| SFail["执行 sfail 操作<br/>生成候选值 v"]
    ST -->|"通过"| DT{"深度测试<br/>(关闭时视为通过)"}
    DT -->|"失败"| DPFail["执行 dpfail 操作<br/>生成候选值 v"]
    DT -->|"通过"| DPPass["执行 dppass 操作<br/>生成候选值 v"]
    SFail --> Mask["写掩码合成<br/>newS = (s AND NOT wMask) OR (v AND wMask)"]
    DPFail --> Mask
    DPPass --> Mask
    Mask --> Out["写回 Stencil Buffer<br/>(仅更新 wMask 为 1 的位)"]
    DPPass -->|"样本可见"| Color["继续着色与颜色及深度写入"]
```

写掩码控制更新哪些位。设操作结果为 $v$，原值为 $s$，8 位写掩码为 $m$，最终值是 $(s\mathbin{\&}\sim m)\mathbin{|}(v\mathbin{\&}m)$。例如原值 `0x15`、Replace 值 `0x20`、写掩码 `0xF0`，结果为 `0x25`；低 4 位的 `0x5` 保留下来。

先只检查一条水平扫描线。让角色占据中间三个样本，放大后的形状左右各多一个。模板从全零开始，第一遍只标记角色，得到 `[0,1,1,1,0]`。第二遍覆盖这五点，只接受标记不等于 1 的位置，应该恰好亮起两端。

再把 [[02_GPU与光栅化管线/光栅化可见性|矮墙]] 挪到左边两点前面。若第一遍只标记可见部分，模板会变成 `[0,0,1,1,0]`。第二遍若关闭深度测试，左边连身体内部也会被涂亮。保留墙的深度并照常测试，才只剩右边露出的轮廓。先决定要不要隔墙显示，再配两遍的状态。

这里还有一个容易被忽视的算术陷阱：把低四位借给一个嵌套遮罩当计数器。旧值 `0x2F`，只写低四位，模板操作选 OpenGL 的 `GL_INCR`。它做的是整个八位整数的饱和递增，到 `0xFF` 才停。这里先加到 `0x30`，再按 `0x0F` 合并，最后得到 `0x20`。第十六层竟会和零层共用一个标记。

用[模板合并算例](../examples/revision/raster_models.py)复算时，把加完的 `0x30` 传给 `stencil_replace` 的 `reference`，表达式 `old & (~write_mask & 255)` 留下高位 `0x20`。若希望第十五层以后都停在 15，可以先用读掩码筛掉低四位已经全为 1 的样本，让模板失败分支执行 `KEEP`。

### 模板描边的执行顺序

上一节的扫描线只解决“标记什么”，真实描边还要处理执行顺序与深度状态。假设当前帧缓冲带有模板附件，并且这个例子独占全部八位。先清零，再用正常材质绘制角色。第二遍沿法线扩张网格，只读模板，把通过的部分画成描边色。

```cpp
// @title: 两遍模板描边状态序列 | 第一遍写模板=1，第二遍关闭深度测试画扩张外壳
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

第二遍关闭深度测试时，所有未标成 1 的扩张样本都能着色。第一遍只标记可见部分，所以遮挡区域的原物体内部也保留 0；第二遍会把这部分被遮挡的内部区域一并填满，产生实心填充效果，因此难以直接得到仅含外轮廓的透视描边。要让描边服从场景遮挡，可在第二遍保留深度测试。要得到完整物体轮廓的透视显示，则先单独绘制原网格的完整模板遮罩，关闭颜色写入与深度测试，再以扩张形状减去这份遮罩。

沿对象空间法线扩张在非均匀缩放、尖角和远近透视下会宽度不稳，扩张计算见[[11_NPR与风格化渲染/描边|描边]]。

### 同时选中两个角色

角色 A 和 B 都标为 1 时，先画两人的本体再画 A 的扩张外壳，B 所在区域也会挡住 A 的描边。这样可以画出整组角色的外轮廓。若两人之间也要有线，可以逐个绘制本体和外壳，每画完一个角色只清掉它用过的位。后画的角色仍可能盖住先前的线，需要区分对象时可以改用独立 ID。

## 多个效果共享八位模板

单个描边例子只占一位，可真实游戏的 8 位模板要同时服务几套系统，所以位分配的规划比具体 API 调用更要紧。几何绘制时，给天空、地形、角色写入不同的类别。后面的光照或贴花就能先用模板测试选出一大类，再让着色器细分皮肤、头发和布料。

| | 模板测试 | Shader 内分类标记 |
|---|---|---|
| 决定的事 | 这个像素要不要进这个 Pass | 进来之后走哪个分支 |
| 执行时机 | 光栅化阶段，硬件完成 | 片元着色器内 |
| 成本 | 能提前执行模板测试时，可省去被拒绝样本的着色；时机受材质和 API 约束 | 需执行相应着色代码后判断 |

### 位分配与数值顺序

模板通常只有 8 位，所有系统共享，因此位分配必须全局规划。一种常见结构是低位留给临时标记（如光体积），高位段编码对象大类。

按数值顺序分配类别，有时一次比较就能选中多类对象。下面让高四位保存类别。

```text

Character = 0x10
Lit       = 0x20
Terrain   = 0x30
Sky       = 0x80

readMask = 0xF0, reference = 0x30, compare = GreaterEqual
→ 一次比较命中全部三类 PBR 对象，排除天空
```

本例采用 OpenGL 比较语义：`(reference & readMask) op (stencil & readMask)`。对于类别 `0x10`、`0x20`、`0x30`，`0x30 >= stencilClass` 为真，`0x30 >= 0x80` 为假。零值仍满足比较，因此未标记样本需由其他条件排除，或使用精确分类判断。数值区间能减少比较，但分配方案会受排序约束。

### 只更新自己使用的位

能靠一个比较同时选中多类，代价是不同系统必须互不串味。如果高四位记录角色类别，低四位记录局部效果，清理临时标记时就只能写低四位。下面用 OpenGL 分别设置这两种写入。

```cpp
// @title: 模板位段分工 | 高 4 位全局类别、低 4 位临时效果，各自用写掩码圈地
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

## 把模板值画成颜色

位段规划好了还可能被别的系统悄悄覆写，所以需要一个自查手段。把角色、贴花和描边同时打开，观察局部标记清除前后角色颜色是否变化。下面的 HLSL 示例假设只读模板视图把八位值放在 `.g` 分量，具体分量由视图格式决定。

```hlsl
// @title: 模板值可视化诊断视图 | 高 4 位着色为对象类别，低 4 位非零处叠条纹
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

**试一试**　窗框被前景挡住一半，整块窗面都写模板会怎样？

> [!question]- 展开看推理
> 如果遮挡部分也写入了允许绘制的值，后面的绘制只看模板就可能穿过前景。检查深度失败时的模板操作和绘制顺序。

[[00_知识库说明/知识地图#可见性和透明合成|返回专题，选择其他读法]]

- [[02_GPU与光栅化管线/渲染帧流程|渲染帧流程]]
- [[02_GPU与光栅化管线/可见性与合成|可见性与合成]]
- [[06_纹理技术/纹理采样与过滤|纹理采样与过滤]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]
- [[13_渲染架构/Draw Call与合批|Draw Call与合批]]
- [[13_渲染架构/GBuffer布局|GBuffer布局]]

- [[02_GPU与光栅化管线/光栅化可见性|光栅化可见性]]

## 参考资料

- [Khronos glStencilFunc规范源文件](https://github.com/KhronosGroup/OpenGL-Refpages/blob/main/gl4/glStencilFunc.xml)
- [Khronos glStencilOp规范源文件](https://github.com/KhronosGroup/OpenGL-Refpages/blob/main/gl4/glStencilOp.xml)
- [深入探索GPU图形架构笔记](https://zhuanlan.zhihu.com/p/545569145)：梳理光栅化后测试与输出合并阶段的硬件流程，有助于理解模板测试在像素着色器前后的位置。
- [Microsoft：Output-Merger Stage](https://learn.microsoft.com/en-us/windows/win32/direct3d11/d3d10-graphics-programming-guide-output-merger-stage)：Direct3D 官方的输出合并阶段说明，含模板读写掩码与深度比较组合规则。

- [计算示例](../examples/revision/raster_models.py)和[对应数例](../examples/revision/test_raster.py)
