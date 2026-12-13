# VFX性能

一张烟雾贴片只有两个三角形，却可能让大片像素反复混合。定位粒子特效的开销，需要把模拟、碰撞、排序和像素着色分开计量。

假设 4 层烟雾恰好盖住同一块 100 × 100 像素的区域，每层都通过深度测试。
屏幕上只有 1 万个像素受影响，混合操作却要处理 4 万个片元。保持粒子数不变、缩小贴片面积，就能测试开销是否随覆盖变化。

## 透明效果成本

### 重复绘制的成本

低面数粒子的渲染成本依然可能很高。半透明粒子通常关闭深度写入，同一像素会执行多层片元着色器、纹理采样、混合和渲染目标读写。

粗略成本更接近：

$$
\text{Pixel Cost}\propto \text{Covered Pixels}\times\text{Layers}\times\text{Shader Cost}
$$

因此一个贴近镜头的全屏烟片，可能比数千个远处小火星更贵。

下方 HLSL 诊断机制片段在关闭深度写入的透明统计通道中，以像素坐标 `posCS.xy` 为索引记录单帧有效覆盖像素与叠加层数，并按层数预算映射热力图颜色：

```hlsl
// @title: 统计透明片元覆盖层数并映射为热力图 | HLSL 机制片段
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

这是诊断数据结构示意，字段来自实际Profiler或设备计数器；没有测量时不填假数字。

`SystemBudget` 可按三组字段记录。`alive` 和 `peakEvents` 反映规模与峰值，`simulationTime`、`sortTime` 和 `drawTime` 区分耗时来源，`coveredPixels`、`layers` 与 `textureBytes` 用于追踪覆盖和访存。

半分辨率表示宽高各减半，像素数变为四分之一；但模拟和排序的粒子数没有因此减少。若原通道中模拟 1 毫秒、像素部分 4 毫秒，理想像素缩放只能把这两项之和从 5 降到 2 毫秒，实际还要加上深度处理与上采样。上述数值为用于拆分成本边界的预算算例（实测需以目标设备采集为准）。先拆开这几项，才能判断低分辨率是否值得。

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

*Fig. 01 · 流程图：半分辨率粒子绘制通过降采样深度处理遮挡，再按场景深度上采样并合成。*

### 常见降级手段

- 减小 Billboard 中无效透明边界，或使用更贴合轮廓的低面数网格。
- 按屏幕占比限制发射、尺寸和寿命。
- 远距离减少发射器、Flipbook 帧率和材质采样。
- 烟雾在宽高各减半或各减为四分之一的缓冲渲染，再做深度感知上采样。
- 分离必须排序和使用加法混合的粒子。
- 限制动态光源、阴影粒子和场景颜色/深度采样。
- 为移动端准备独立材质与发射器 LOD，同步控制采样复杂度、屏幕覆盖面积与总粒子数。

低分辨率透明需要处理物体边缘、深度不连续和 TAA 历史，否则会出现 Halo、泄漏和拖影。

下方 HLSL 机制片段演示半分辨率粒子缓冲的最近深度感知上采样：输入为屏幕 UV（`[0,1]`）、全分辨率线性视角深度（米）以及半分辨率颜色与深度纹理，输出与前景边缘对齐的合成颜色：

```hlsl
// @title: 定位半分辨率粒子缓冲的邻域样本 | HLSL 机制片段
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

```hlsl
// @title: 按深度差加权合成粒子颜色 | HLSL 机制片段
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

### 预算与验证

预算统计应覆盖完整维度，至少包括：

- 同屏系统/发射器/存活粒子；
- Draw Call、材质/Variant；
- 屏幕覆盖率与重复绘制热力图；
- 模拟/排序/渲染 GPU 时间；
- Flipbook/噪声纹理内存和带宽；
- 光源、阴影、碰撞和事件数量。

测试应包含近距离、多个效果叠加、低帧率、大战斗和移动端热稳定状态。单独预览器中的单特效数据仅反映隔离状态，玩法峰值需在综合场景中测量。

## 验证方法

近镜头、大战斗、多个效果重叠与持续热状态分别测试。降低分辨率、采样或排序时一次改一个因素，记录画质与整帧关键路径。通用混合公式见Alpha表示，这里只解释工作负载。

实现状态：正文片段用于解释本页数据流与边界条件；完整宿主的编译、运行及性能测量尚未执行。可运行的独立模型以本页列出的具体测试为准。

## 相关主题

- [[14_性能分析与优化/性能对照实验]]
- [[10_VFX与模拟/GPU粒子系统]]
- [[10_VFX与模拟/VFX纹理动画]]
- [[10_VFX与模拟/溶解材质]]
- [[10_VFX与模拟/屏幕扰动]]
- [[10_VFX与模拟/软粒子]]

## 参考资料

- [GPU Gems 3 第23章：High-Speed, Off-Screen Particles](https://developer.nvidia.com/gpugems/gpugems3/part-iv-image-effects/chapter-23-high-speed-screen-particles)：23.1—23.2：低分辨率绘制、深度缩小和合成开销；正文预算数字是算例。
