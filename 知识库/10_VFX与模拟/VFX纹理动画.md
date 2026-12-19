# VFX纹理动画

*[[00_知识库说明/知识地图#火焰、烟雾与粒子|火焰、烟雾与粒子专题]]　·　入门读 [[10_VFX与模拟/VFX效果组合|特效组合]]*

爆炸要从火球长成烟团，可以把形状变化画进一张**多帧图集**。河水要不停绕过石头，可以让纹理沿流向移动。前者怕选错帧，后者怕周期结束时整片跳回原位。

先把几组量和约定说明白。图集把 $F=C\times R$ 帧按 $C$ 列、$R$ 行铺在一张贴图里，帧索引 $f$ 从 0 开始；`frameFloat` 是连续的帧号，整数部分选帧、小数部分做帧间混合。流向图用 RG 两通道保存把方向编码到 $[0,1]$ 的二维流速，`cycleTime` 以周期计，`flowStrength` 是每周期移动的 UV 距离。所有采样都在线性空间进行，纹理原点方向需要和导出工具核对一次。

从一张会动的贴图推到整片会流动的水面，有四道关口：

1. **图集里当前帧和下一帧怎么算**：单次播放与循环播放的间隔数不同，算错会让爆炸将熄时闪一下。
2. **帧号正确、缩小后却冒出黑线**：内缩 `padUV` 只在基础级有效，Mip 越粗越不够。
3. **环形与流向动画的坐标怎么选**：极坐标要绕开角度接缝，流向图要配合双相采样。
4. **流水回到起点时怎样藏住跳变**：两份错半周期的采样配三角权重，权重之和必须恒为 1。

## 从图集里找到当前帧和下一帧

拿 [[10_VFX与模拟/VFX效果组合|贴着砖墙的火焰]] 做一段只播一次的动画。给图集的 16 格标上从 0 到 15 的数字，规定第 0 秒看到第一格，第 1 秒恰好到最后一格。两端之间共 15 个间隔，半秒时连续帧号为 `0.5×15=7.5`。改成每秒一圈的循环火焰，最后一格还要接回第一格，共 16 个间隔，半秒时就该读第 8 格。

在 0.98 s 暂停。单次播放读到 14.7，画面里只该有 14 和 15。循环播放读到 15.68，第一格已经占了 68%。若爆炸将熄时又闪了一下，先看编号，再看 [[10_VFX与模拟/溶解材质|溶解材质]] 留下的覆盖率。即使残留面积很小，混进来的第一格也可能非常亮。

把图集停在一格，给火焰内部加一层沿流向滚动的细纹。此时大轮廓固定，内部仍有运动。若改成让同一股热流带动身后的砖纹，就要把偏移加到 [[10_VFX与模拟/屏幕扰动|背景取色坐标]] 上。把砖墙换成方格图，依次冻结这两组坐标，就能看清究竟是哪层在动。

Flipbook 把多帧烟、火或爆炸打包进一张图集。给定列数 $C$、行数 $R$ 和帧索引 $f$，可以算出这一帧所在的列和行。

$$
x=f\bmod C,\qquad y=\lfloor f/C\rfloor
$$

局部 UV 缩放到单格后加上 $(x/C,y/R)$ 偏移。需要确认贴图原点方向，否则帧序会上下颠倒。

例如 4 列 4 行的图集，从零编号，连续帧号 3.75 横跨两行。第 3 帧在 `(3,0)`，第 4 帧在 `(0,1)`，颜色权重分别为 0.25 和 0.75。先用两组 UV 各采一次，再混合颜色。直接插值两组 UV 会扫过中间的无关格子。两帧轮廓相距很远时，混合也可能看到重影。

图集每格要向外扩展边缘。收紧单格 UV 可以减轻**双线性过滤**串色，但如果低分辨率 mip 已经把两帧平均到一起，再收紧坐标也无法分开。可以逐格生成 mip 或用纹理数组隔离各帧。

下例从左上角开始排，`gridSize` 是列数和行数，`padUV` 是相对单格宽高的内缩比例。所有格子都参与循环。若一场爆炸只播一次，把 `frameFloat` 限制到 `[0,帧数−1]`，下一帧也钳到末帧，避免快消散的烟突然混入第一帧火光。

*// @title: 图集相邻帧混合 | 两组 UV 各采一次，不插值 UV 而是插值颜色*

```hlsl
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

### 帧号正确，为什么缩小后火焰旁边冒出黑线

给 4×4 图集填上纯色，每格宽 256 个纹素，选第二列的一格，把它的左邻改成黑色。让当前格一直显示白色，沿左边缘读 `localUV.x=0`。上面的 `safeUV` 会把采样点向格内挪 `padUV.x`。若取 `0.5/256`，第 0 级的采样点正好落在第一列纹素中心。

缩到第 3 级，每格只剩 32 列。相同的内缩只相当于这一级的 0.0625 个纹素。此时双线性过滤会按距离混合左右两个中心。

```text
邻格最后一列        格界   采样点          本格第一列
    −0.5             0     0.0625             0.5
    黑色权重 0.4375             白色权重 0.5625
```

想让第 3 级也落到白色中心，最少要内缩 `0.5/32=4/256`。这等于基础级每边少用 4 列，火焰会跟着放大。制作时可给每帧留出复制边缘的空间，再按有效内容范围映射 UV。用两级之间的三线性过滤时，较粗一级也要有足够的边距。测试时先锁定 mip，再恢复 3.75 帧的跨行混合，能分清黑线来自空间过滤还是时间混合。

## 极坐标 UV、流向与噪声

### 冲击波、水流和噪声各用什么坐标

圆形冲击波可把中心化 UV 转为极坐标：半径控制环形推进，角度控制沿圆周的纹理采样。

流向图用 RG 表示二维流向，按时间偏移 UV。单次滚动在周期重置时会跳变；常用两组相差半周期的采样，再用三角权重交叉淡入淡出。

噪声分层应明确各自视觉职责，按尺度拆分用途：

- 大尺度噪声改变整体轮廓；
- 中尺度噪声控制密度和卷动；
- 小尺度噪声补表面细节；
- 时间偏移控制运动速度。

多层噪声会增加采样和 Alias，应为远距离准备简化版本。

### 极坐标映射与导数保护

环形纹理首尾相接，角度坐标却会从接近 1 突然跳到 0。直接算屏幕导数会误以为一个像素跨过了整张图，接缝因此变糊。下例把角度错开半圈再算一次导数，选没有跨缝的结果。中心点方向不确定，用遮罩隐藏。

*// @title: 极坐标冲击波采样 | 错位半圈取导数，规避接缝触发高级 Mip*

```hlsl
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

## 流水回到起点时怎样藏住跳变

让两份相同纹理相差半个周期。当第一份刚要回到起点，第二份正流到一半。把第一份的权重减到零，就只看得到仍在连续移动的第二份。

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
*图 1 · 一路坐标回绕时，另一路承担全部颜色。*

`time` 以周期计，`flow` 是每周期移动的 UV 距离。

*// @title: 双相流向采样 | 一相回绕时另一相权重为 1*

```text
phase0 = frac(time)
phase1 = frac(time+0.5) // 错位半个周期以遮盖回绕跳变
c0 = Sample(uv-flow*phase0)
c1 = Sample(uv-flow*phase1)
weight0 = 1 - abs(2*phase0 - 1)
weight1 = 1 - abs(2*phase1 - 1)
color = c0*weight0 + c1*weight1
```

例如周期时间 0.25 时，两相位为 0.25、0.75，权重均为 0.5；时间到 1 时第一相位从接近 1 跳回 0，但它的权重同时趋零，第二相位为 0.5 且权重为 1，遮住了第一份 UV 的跳变。这要求纹理采样本身在第二相位附近连续，资产里的 UV 缝仍须单独处理。

如果换成正弦权重，仍要让回绕的一路权重为零，并让两路之和保持为一。用纯白贴图替换原纹理，亮度若还在起伏，就先查混合权重。

### 流向图解码与混合实现

流向图用线性 RG 通道把两个方向编码到 `[0,1]`。解码后乘 `flowStrength` 得到每周期的偏移，再用乘过频率的 `cycleTime` 取相位。

*// @title: 流向图解码与双相混合 | 权重归一化兜底，防浮点误差导致亮度起伏*

```hlsl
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

## 暂停在换行、循环和接缝处

固定时间检查图集帧索引与原点，跨周期观察连续性。移动镜头检查mip串色与UV缝，流向速度单位、纹理重复和遮罩是否跟随预期空间分别核对。

## 相关主题

**试一试**　双相流向采样里把权重换成 `sin` 曲线，画面在周期交替时亮度为什么会忽明忽暗？

> [!question]- 展开看推理
> 两路权重的和必须恒为 1，才能保证换相时画面幅度不跳。正弦权重在相位 0.25 与 0.75 附近会出现和不为 1 的区间，等价于整体亮度被调制。用纯白贴图替换原纹理，若亮度仍在起伏，就能确认问题出在权重而不是纹理本身。

**接着读**　[[10_VFX与模拟/溶解材质|溶解材质]]　·　[[00_知识库说明/知识地图#火焰、烟雾与粒子|回到专题自测]]

- [[06_纹理技术/纹理图集|纹理图集]]
- [[01_数学与采样/程序噪声|程序噪声]]
- [[10_VFX与模拟/溶解材质|溶解材质]]
- [[10_VFX与模拟/屏幕扰动|屏幕扰动]]
- [[10_VFX与模拟/软粒子|软粒子]]
- [[14_性能分析与优化/VFX性能|VFX性能]]

## 参考资料

- [Microsoft：frac](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/dx-graphics-hlsl-frac)：周期小数部分；正文双相流权重与回绕连续性为独立推导。
- [Microsoft：SampleGrad](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/dx-graphics-hlsl-sampler-sg)：显式导数采样，用于规避极坐标角度接缝触发高级 Mip。
- [Valve：Improved Alpha-Tested Magnification for Vector Textures and Special Effects (SIGGRAPH 2007)](https://steamcdn-a.akamaihd.net/apps/valve/2007/SIGGRAPH2007_AlphaTestedMagnification.pdf)：显式求导与屏幕导数插值在动画纹理中的推广用法。
- [后处理框架、Volume 混合与 Bloom/Tonemapping](https://zhuanlan.zhihu.com/p/2069546841197241168)：动画纹理与后处理链路的采样约定。
