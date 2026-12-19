# VFX性能

*[[00_知识库说明/知识地图#帧时间与性能优化|帧时间与性能优化专题]]　·　入门读 [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]*

同一团烟从街角飘到镜头前，**粒子数**没变，画面却开始掉帧。粒子系统每帧要更新位置、处理碰撞和事件，有些效果还要排序。绘制时，每张烟雾贴片又会在覆盖的像素上采样、着色和混合。

保持发射种子和模拟时刻不变，把镜头推近。若模拟与排序耗时不动，透明绘制却随覆盖面积变慢，就可以先从屏幕上的重叠区域查起。

## 透明效果成本

### 重复绘制的成本

低面数粒子的渲染成本依然可能很高。半透明粒子通常关闭**深度写入**，同一像素会执行多层片元着色器、纹理采样、混合和渲染目标读写。

四层烟雾盖住同一块 100 × 100 像素的地方，若都通过深度测试，单样本下就要处理四万次混合。可以用下面的关系粗估像素工作量。

$$
\text{Pixel Cost}\propto \text{Covered Pixels}\times\text{Layers}\times\text{Shader Cost}
$$

因此一个贴近镜头的全屏烟片，可能比数千个远处小火星更贵。

下方 HLSL 诊断代码片段在关闭深度写入的透明统计通道中，以像素坐标 `posCS.xy` 为索引记录单帧有效覆盖像素与叠加层数，并按层数预算映射热力图颜色。

*统计透明片元覆盖层数并映射为热力图（HLSL 片段）*

```hlsl
// 诊断通道：关闭深度写入，依赖前置不透明深度测试，逐有效片元原子累加屏幕层数
RWTexture2D<uint>        gOverdrawLayers; // 格式 R32_UINT，每帧清零
RWStructuredBuffer<uint> gVfxCounters;    // [0]=总覆盖像素数, [1]=总片元层数

[earlydepthstencil]
void PS_CountVfxOverdraw(float4 posCS : SV_Position, float alpha : TEXCOORD0)
{
    if (alpha <= 1e-3f) discard; // 过滤全透明空白边，统计有效混合层
    uint2 pix = (uint2)posCS.xy;
    uint prevLayers = 0u;
    InterlockedAdd(gOverdrawLayers[pix], 1u, prevLayers);
    InterlockedAdd(gVfxCounters[1], 1u);
    if (prevLayers == 0u)
        InterlockedAdd(gVfxCounters[0], 1u); // 仅首次命中该像素时计入 Covered Pixels
}

float3 EvaluateOverdrawHeatmap(uint2 pix, uint budgetLayers)
{
    float layers = (float)gOverdrawLayers[pix];
    float t = saturate(layers / max((float)budgetLayers, 1.0f));
    // 蓝(安全) -> 绿(中载) -> 红(超出层数预算)
    return float3(saturate(2.0f * t - 1.0f), 1.0f - abs(2.0f * t - 1.0f), saturate(1.0f - 2.0f * t));
}
```

### 分辨率修改的成本边界

降低烟雾缓冲的分辨率，能减轻绘制负担，模拟与排序仍要处理原来的粒子集合。把 `SystemBudget` 中的 `simulationTime`、`sortTime` 和 `drawTime` 分开看，再对照存活粒子数、事件峰值、覆盖层数与纹理读取量。

假设模拟用 1 ms，像素处理用 4 ms，二者串行执行。宽高各减半，像素工作理想情况下只剩四分之一，两项合起来仍要 2 ms。深度处理和上采样还会占用额外时间。

观察降低分辨率后哪些通道仍然保留。模拟和排序处理原来的粒子集合，合成前还要利用全分辨率深度恢复边缘。

```mermaid
flowchart LR
    Sim["粒子模拟与排序\n(随存活粒子数缩放)"] --> DrawLow["半分辨率离屏绘制\n(像素数降为 1/4)"]
    FullZ["全分辨率场景深度"] --> DownZ["深度降采样\n(Min/Max 或棋盘格)"]
    DownZ --> DrawLow
    DrawLow --> Upsample["深度感知双边上采样\n(抑制前景边界泄漏)"]
    FullZ --> Upsample
    Upsample --> Comp["合成至主场景颜色缓冲"]
```

*图 1　半分辨率粒子绘制通过降采样深度处理遮挡，再按场景深度上采样并合成。*

再问烟雾要铺多大才值得单独画。沿用上面的 4 ms，设它对应一次全屏覆盖，烟雾实际覆盖比例为 f，层数和每层开销保持不变。假设降采样和合成共用 0.6 ms，始终跑满屏。两种方案共有的模拟成本可以相消，剩下比较 `4f` 和 `f + 0.6`，分界点为 `f = 0.2`。

覆盖十分之一时，原来的 0.4 ms 反而会增至 0.7 ms。覆盖一半时，2 ms 可降至 1.1 ms。这些是假设下的算例。若能让合成也只画烟雾包围矩形，或近景烟雾层数更多，就要按实际绘制范围重算。

### 常见降级手段

- 减小 Billboard 中无效透明边界，或使用更贴合轮廓的低面数网格。
- 按屏幕占比限制发射、尺寸和寿命。
- 远距离减少发射器、Flipbook 帧率和材质采样。
- 烟雾在宽高各减半或各减为四分之一的缓冲渲染，再做深度感知上采样。
- 分离必须排序和使用加法混合的粒子。
- 限制动态光源、阴影粒子和场景颜色/深度采样。
- 为移动端准备独立材质与发射器 LOD，同步控制采样复杂度、屏幕覆盖面积与总粒子数。

低分辨率透明需要处理物体边缘、深度不连续和 TAA 历史，否则会出现 Halo、泄漏和拖影。

下面的 HLSL 代码演示半分辨率粒子缓冲的最近深度感知上采样，输入为屏幕 UV（`[0,1]`）、全分辨率线性视角深度（米）以及半分辨率颜色与深度纹理，输出与前景边缘对齐的合成颜色。

*定位半分辨率粒子缓冲的邻域样本（HLSL 片段）*

```hlsl
Texture2D<float4> gHalfResVfxColor;
Texture2D<float>  gHalfResLinearDepth;
SamplerState      gPointClamp;

float4 UpsampleHalfResVfx(float2 uv, float fullLinearDepth, float2 halfTexelSize)
{
    const float2 offsets[4] = {
        float2(-0.5, -0.5), float2(0.5, -0.5),
        float2(-0.5,  0.5), float2(0.5,  0.5)
    };
```

同一邻域可能跨越前景轮廓。以全分辨率场景深度为基准，降低深度差异较大样本的贡献。

*按深度差加权合成粒子颜色（HLSL 片段）*

```hlsl
    float4 weightedColor = 0.0;
    float  weightSum     = 0.0;
    float4 nearestColor  = 0.0;
    float  minDepthDiff  = 1e9;

    [unroll]
    for (int i = 0; i < 4; ++i) {
        float2 sampleUv = uv + offsets[i] * halfTexelSize;
        float  zHalf    = gHalfResLinearDepth.SampleLevel(gPointClamp, sampleUv, 0);
        float4 cHalf    = gHalfResVfxColor.SampleLevel(gPointClamp, sampleUv, 0);
        float  diff     = abs(fullLinearDepth - zHalf);
        float  w        = rcp(diff + 1e-4); // 深度差越大权重越低，阻断跨边界混合
        weightedColor  += cHalf * w;
        weightSum      += w;
        if (diff < minDepthDiff) { minDepthDiff = diff; nearestColor = cHalf; }
    }
    return (weightSum > 1e-5) ? (weightedColor / weightSum) : nearestColor;
}
```

| 降级手段 | 直接削减的成本维度 | 保持不变的阶段 | 画质与伪影边界 |
|---|---|---|---|
| 收紧轮廓网格（Cutout Mesh） | 无效透明像素覆盖与纹理采样 | 存活粒子数、模拟与排序 | 顶点数略增，需核对轮廓裁切是否截断羽化边 |
| 屏幕占比限流与距离 LOD | 发射量、覆盖面积、Flipbook 采样 | 单个近景主特效着色路径 | 距离阈值突变易引起闪烁，需配合平滑淡出 |
| 半/四分之一分辨率离屏渲染 | 片元着色、纹理带宽与混合写入 | CPU/GPU 模拟、粒子排序 | 细火花易丢失，前景边缘需深度感知上采样防 Halo |
| 拆分加法混合与排序队列 | 排序计算与透明合批打断 | 覆盖面积与单像素着色成本 | 加法混合与 Alpha 混合交错时顺序边界需人工划分 |
| 裁剪动态光照与阴影投射 | 光照循环、Shadow Map 额外绘制 | 粒子几何覆盖与基础贴图混合 | 削弱体积受光层次，适合中远景或次要氛围层 |

## 同样的粒子数为何有不同的帧时间

镜头推近后，若每张贴片的投影宽高都翻倍且没有被裁掉，覆盖总量就变成四倍。材质和绘制数保持不变时，对照重叠热图与透明通道时间，可以判断增加的片元工作是否推迟了帧末。

若尖峰只出现在爆炸瞬间，检查同时触发的发射器、碰撞事件、动态光和阴影。还要看 Flipbook 和噪声贴图是否刚刚进入内存。稳定烟雾和首次爆炸应分开测量。

先把离屏目标宽高减半，比较粒子绘制与升采样合计时间。若耗时不随覆盖下降，再固定分辨率单独关排序或简化采样。观察近景软边、交叠处颜色和远处细火花。独立预览用于隔离单项成本，低帧率、多效果叠加和热稳态窗口用于核对整帧表现。

## 相关主题

**试一试**　粒子数没变，烟雾飘到镜头前却掉帧。怎样区分模拟和绘制的代价？

> [!question]- 展开看推理
> 固定粒子状态，只改变投影覆盖范围，比较模拟与透明绘制各自的耗时。近处烟片可能让同一个像素被反复着色。

[[00_知识库说明/知识地图#帧时间与性能优化|返回专题，选择其他读法]]

- [[14_性能分析与优化/性能对照实验|性能对照实验]]
- [[10_VFX与模拟/GPU粒子系统|GPU粒子系统]]
- [[10_VFX与模拟/VFX纹理动画|VFX纹理动画]]
- [[10_VFX与模拟/溶解材质|溶解材质]]
- [[10_VFX与模拟/屏幕扰动|屏幕扰动]]
- [[10_VFX与模拟/软粒子|软粒子]]

## 参考资料

- [GPU Gems 3 第23章，High-Speed, Off-Screen Particles](https://developer.nvidia.com/gpugems/gpugems3/part-iv-image-effects/chapter-23-high-speed-screen-particles)　23.1—23.2，低分辨率绘制、深度缩小和合成开销。正文预算数字是算例。
