# VFX纹理动画

同一张纹理可以逐帧换图，也可以沿流向连续移动。VFX纹理动画先选择时间参数怎样映射到采样坐标，再处理周期接缝、帧间插值和mip。两种表示都要保持动画尺度与资产布局一致。

## Flipbook

### 图集索引与帧间混合

Flipbook 把多帧烟、火或爆炸打包进一张图集。给定列数 $C$、行数 $R$ 和帧索引 $f$：

$$
x=f\bmod C,\qquad y=\lfloor f/C\rfloor
$$

局部 UV 缩放到单格后加上 $(x/C,y/R)$ 偏移。需要确认贴图原点方向，否则帧序会上下颠倒。

帧间直接切换会抖动。帧间混合同时采样相邻两帧并插值，运动更平滑，但纹理采样翻倍，也可能产生重影。

图集每格需要边缘扩展。Mipmap 和双线性过滤会跨格采到相邻帧，产生边缘串色。可以扩边、使用专用 Mip，或在着色器中收紧单格 UV。

以下 HLSL 机制片段演示左上起点图集的相邻帧混合采样：输入局部坐标 `localUV` 位于 $[0,1]^2$，`gridSize` 为列数与行数 `(C, R)`，`frameFloat` 为连续浮点帧号，`padUV` 为单格内部收缩边距（归一化单格比例，用于抑制双线性过滤跨格串色）。

```hlsl
// @title: 采样左上起点 Flipbook 图集并混合相邻帧 | HLSL 机制片段
float4 SampleFlipbookBlended(
    Texture2D atlasTex, SamplerState linearClamp,
    float2 localUV, uint2 gridSize, float frameFloat, float padUV)
{
    uint totalFrames = gridSize.x * gridSize.y;
    float wrappedFrame = fmod(max(frameFloat, 0.0), (float)totalFrames);
    uint idx0 = (uint)floor(wrappedFrame);
    uint idx1 = (idx0 + 1u) % totalFrames;
    float blendT = frac(wrappedFrame);

    float2 safeUV = lerp(padUV, 1.0 - padUV, saturate(localUV)); // 内缩单格 UV 防止跨格 Mip 串色
    float2 cellScale = 1.0 / (float2)gridSize;

    float2 cell0 = float2(idx0 % gridSize.x, idx0 / gridSize.x);
    float2 cell1 = float2(idx1 % gridSize.x, idx1 / gridSize.x);

    float2 uv0 = (cell0 + safeUV) * cellScale;
    float2 uv1 = (cell1 + safeUV) * cellScale;

    float4 c0 = atlasTex.Sample(linearClamp, uv0);
    float4 c1 = atlasTex.Sample(linearClamp, uv1);
    return lerp(c0, c1, blendT);
}
```

## 极坐标 UV、流向与噪声

### 多尺度噪声与选型对比

圆形冲击波可把中心化 UV 转为极坐标：半径控制环形推进，角度控制沿圆周的纹理采样。

流向图用 RG 表示二维流向，按时间偏移 UV。单次滚动在周期重置时会跳变；常用两组相差半周期的采样，再用三角权重交叉淡入淡出。

噪声分层应明确各自视觉职责，按尺度拆分用途：

- 大尺度噪声改变整体轮廓；
- 中尺度噪声控制密度和卷动；
- 小尺度噪声补表面细节；
- 时间偏移控制运动速度。

多层噪声会增加采样和 Alias，应为远距离准备简化版本。

### 极坐标映射与导数保护

以下 HLSL 机制片段演示环形冲击波的极坐标 UV 映射与接缝 Mip 保护：输入 `[0,1]^2` 局部纹理坐标 `uv`、径向推进量 `radialOffset` 与圆周重复数 `angleTiles`（无量纲），输出经中心遮罩与导数修正后的纹理采样值，通过比较半周错位方位角的屏幕导数消除 `atan2` 跳变线上的 Mip 伪影。

```hlsl
// @title: 极坐标 UV 冲击波映射与接缝 Mip 导数保护 | HLSL 机制片段
float4 SamplePolarShockwave(
    Texture2D noiseTex, SamplerState linearWrap,
    float2 uv, float radialOffset, float angleTiles, float radialScale)
{
    float2 centered = uv * 2.0 - 1.0;
    float radius = length(centered);
    float safeRadius = max(radius, 1e-4);

    // 连续方位角与错位半周的参考角，取导数较小者规避 -PI/PI 跳变触发高级 Mip
    float angleA = atan2(centered.y, centered.x) * (0.5 / PI) + 0.5;
    float angleB = frac(angleA + 0.5);

    float2 polarA = float2(radius * radialScale - radialOffset, angleA * angleTiles);
    float2 polarB = float2(radius * radialScale - radialOffset, angleB * angleTiles);

    float2 ddxA = ddx(polarA), ddyA = ddy(polarA);
    float2 ddxB = ddx(polarB), ddyB = ddy(polarB);
    float2 gradX = (abs(ddxA.y) < abs(ddxB.y)) ? ddxA : ddxB;
    float2 gradY = (abs(ddyA.y) < abs(ddyB.y)) ? ddyA : ddyB;

    float4 texSample = noiseTex.SampleGrad(linearWrap, polarA, gradX, gradY);
    float centerMask = smoothstep(0.02, 0.12, safeRadius);
    return texSample * centerMask;
}
```

| 动画方案 | 坐标映射方式 | 单像素采样开销 | 典型边界与工程要点 |
|---|---|---|---|
| Flipbook 逐帧切换 | 局部 UV 缩放到单格并加 `(x/C, y/R)` 偏移 | 1 次纹理采样 | 低帧率时易顿挫；需核对原点方向与扩边防 Mip 串色 |
| Flipbook 帧间混合 | 取相邻两帧索引并按帧号小数插值 | 2 次纹理采样 | 过渡更平滑，但采样翻倍且快速变形帧易出现重影 |
| 极坐标 UV | 中心化 UV 映射为 `(半径, 角度)` 滚动 | 1 次采样 + 三角运算 | 适合冲击波等环形扩散；需处理角度接缝与中心畸变 |
| 双相流向图 | RG 存二维流向，两路半周期偏移配三角权重 | 2 次目标纹理 + 1 次流向图 | 周期回绕跳变被零权重屏蔽；权重和需保持为 1 |
| 多层噪声叠加 | 按大/中/小尺度分别驱动轮廓、卷动与细节 | 随层数线性上升 | 高频细节易产生混叠，远距离需切换低层简化版 |

## 双相流动

### 半周期相位交叉原理

双相流动使用两路相差半个周期的 UV 采样与互补三角权重，在单路周期回绕瞬间把跳变采样权重压到零。下图展示了从输入时间与流向到双相采样、权重计算与最终混合的数据流。

```mermaid
flowchart LR
    Input["输入: UV、flow、time"] --> P0["相位 0\nphase0 = frac(time)"]
    Input --> P1["相位 1 (偏移 0.5 周期)\nphase1 = frac(time + 0.5)"]
    P0 --> S0["采样 c0\nUV0 = uv - flow * phase0"]
    P0 --> W0["三角权重 w0\n1 - abs(2 * phase0 - 1)"]
    P1 --> S1["采样 c1\nUV1 = uv - flow * phase1"]
    P1 --> W1["三角权重 w1\n1 - abs(2 * phase1 - 1)"]
    S0 --> Mix["加权输出\nc0 * w0 + c1 * w1\n(w0 + w1 = 1)"]
    W0 --> Mix
    S1 --> Mix
    W1 --> Mix
```
*Fig. 01 · 机制示意图：双相流向图的两路半周期 UV 采样与三角权重互补混合流程。*

以下伪代码输入归一化 UV 坐标、每周期二维流向向量 `flow`（UV 单位）与周期时间 `time`（无量纲周期数），输出按互补三角权重混合后的采样颜色。

```text
// @title: 计算双相流向偏移与互补三角权重 | 伪代码
phase0 = frac(time)
phase1 = frac(time+0.5) // 错位半个周期以遮盖回绕跳变
c0 = Sample(uv-flow*phase0)
c1 = Sample(uv-flow*phase1)
weight0 = 1 - abs(2*phase0 - 1)
weight1 = 1 - abs(2*phase1 - 1)
color = c0*weight0 + c1*weight1
```

例如周期时间 0.25 时，两相位为 0.25、0.75，权重均为 0.5；时间到 1 时第一相位从接近 1 跳回 0，但它的权重同时趋零，第二相位为 0.5 且权重为 1，遮住了第一份 UV 的跳变。这要求纹理采样本身在第二相位附近连续，资产里的 UV 缝仍须单独处理。

每个相位在回绕到零时权重同步降至零，该相位的纹理坐标跳变被权重完全屏蔽。两组相差半周期，三角权重之和为一；若改成两个任意正弦权重，必须重新归一化，否则整张纹理会周期性明暗。这里 `time` 表示已乘流动频率的周期数，`flow` 表示每周期的 UV 位移。

### 流向图解码与混合实现

以下 HLSL 参考实现演示双相流向图采样与相位权重归一化：输入归一化纹理坐标 `uv`、已乘频率的周期时间 `cycleTime`、单周期最大 UV 偏移幅度 `flowStrength`（无量纲 UV 单位）及流向贴图 `flowMap`（RG 通道以 `[0,1]` 编码二维流向），输出混合后的纹理颜色。

```hlsl
// @title: 解码流向图 RG 通道并执行双相三角混合 | HLSL 最小参考实现
float4 SampleDualPhaseFlow(
    Texture2D colorTex, Texture2D flowMap, SamplerState linearWrap,
    float2 uv, float cycleTime, float flowStrength, float flowJumpBias)
{
    // 将流向图 RG 通道从 [0, 1] 解码至 [-1, 1] 二维流向向量，B 通道可选作相位抖动
    float3 flowSample = flowMap.Sample(linearWrap, uv).rgb;
    float2 flowDir = (flowSample.rg * 2.0 - 1.0) * flowStrength;
    float timeShifted = cycleTime + flowSample.b * flowJumpBias;

    float phase0 = frac(timeShifted);
    float phase1 = frac(timeShifted + 0.5);

    float2 uv0 = uv - flowDir * phase0;
    float2 uv1 = uv - flowDir * phase1;

    float4 c0 = colorTex.Sample(linearWrap, uv0);
    float4 c1 = colorTex.Sample(linearWrap, uv1);

    float weight0 = 1.0 - abs(2.0 * phase0 - 1.0);
    float weight1 = 1.0 - abs(2.0 * phase1 - 1.0);
    float weightSum = max(weight0 + weight1, 1e-4);
    return (c0 * weight0 + c1 * weight1) / weightSum;
}
```

## 验证方法

固定时间检查图集帧索引与原点，跨周期观察连续性。移动镜头检查mip串色与UV缝，流向速度单位、纹理重复和遮罩是否跟随预期空间分别核对。

实现状态：正文片段用于解释本页数据流与边界条件；完整宿主的编译、运行及性能测量尚未执行。可运行的独立模型以本页列出的具体测试为准。

## 相关主题

- [[06_纹理技术/纹理图集]]
- [[01_数学与采样/程序噪声]]
- [[10_VFX与模拟/溶解材质]]
- [[10_VFX与模拟/屏幕扰动]]
- [[10_VFX与模拟/软粒子]]
- [[14_性能分析与优化/VFX性能]]

## 参考资料

- [Microsoft：frac](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/dx-graphics-hlsl-frac)：周期小数部分；正文双相流权重与回绕连续性为独立推导。
