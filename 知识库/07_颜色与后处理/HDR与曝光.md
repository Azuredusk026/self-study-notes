# HDR与曝光

灯光强度提高，最终画面却不一定更亮，因为自动曝光会改变整体缩放。HDR先保存超过显示白色的场景值，曝光决定它们进入显示曲线的位置；预曝光还要让历史颜色处于可比较尺度。

## 场景亮度

### HDR Buffer

场景线性光照可能远大于显示白色 1.0。HDR Render Target 使用浮点或高动态范围格式保存这些值，例如 `R11G11B10_FLOAT`、`RGBA16F`。前者没有Alpha且只表示非负值；后者可保存负值，适合部分滤波或色域变换的中间结果。

格式选择影响：

- 动态范围和精度；
- Alpha 是否存在；
- Blend/UAV 支持；
- 带宽和内存；
- 移动端 Tile/Attachment 成本。

### Exposure

曝光把场景亮度缩放到适合显示和 Tone Mapping 的范围：

$$
C_{exposed}=C_{scene}\cdot exposure
$$

摄影式工作流常用 $EV_{100}=\log_2(N^2/t\cdot100/ISO)$，其中 $N$ 是光圈值，$t$ 是以秒计的曝光时间。把EV换成Shader倍率还涉及测光标定，不能把EV数值直接当乘数。曝光倍率翻倍相当于增加一档输入光能。

Auto Exposure 通常从亮度直方图或平均对数亮度估计目标，再按不同明暗适应速度平滑变化。直方图需要排除极端高亮和黑边，否则结果会被少数像素拉走。

以下 HLSL 机制片段给出摄影式曝光参数（光圈值 `N`、秒级快门 `t`、感光度 `ISO`）到线性倍率的换算，以及线性 sRGB 颜色到对数亮度直方图桶索引的边界映射：

```hlsl
// @title: EV100 换算曝光倍率与对数亮度直方图桶映射 | HLSL 机制片段
static const float3 kRec709Luma = float3(0.2126, 0.7152, 0.0722);

float ComputeEV100(float apertureFNumber, float shutterSeconds, float iso)
{
    float ev = (apertureFNumber * apertureFNumber) / max(shutterSeconds, 1e-6);
    return log2(ev * 100.0 / max(iso, 1.0));
}

float ExposureFromEV100(float ev100, float calibrationConst)
{
    // calibrationConst 对应传感器标定系数（如 SBS 约定下常取 1.2）
    return 1.0 / max(calibrationConst * exp2(ev100), 1e-6);
}

uint LuminanceToHistogramBin(
    float3 sceneLinearRGB, float minLog2Lum, float invLog2LumRange, uint binCount)
{
    float lum = dot(max(sceneLinearRGB, 0.0), kRec709Luma);
    if (lum < 1e-5)
        return 0u; // 极暗像素单独归入 0 号桶，便于测光阶段剔除黑边
    float norm = saturate((log2(lum) - minLog2Lum) * invLog2LumRange);
    return min(uint(norm * float(binCount - 2u) + 1.0), binCount - 1u);
}
```

### 测光与时间适应

以下是明确的简化测光模型。在线性sRGB原色下，亮度 $Y=0.2126R+0.7152G+0.0722B$；换工作原色时需要对应的亮度系数。对有效像素使用权重 $w_i$，计算

$$
\bar Y=\exp\left(\frac{\sum_iw_i\ln\max(Y_i,\epsilon)}{\sum_iw_i}\right),\qquad
e_{target}=k/\bar Y.
$$

$k$ 是目标中灰，例如本模型取0.18。直方图方案先限制亮度范围和参与统计的百分位，再估计目标；空有效集合保持上一曝光，全黑画面以最小亮度和最大曝光限制避免发散。若输入已预曝光，统计前需除以对应倍率，或者把目标一致地换算到该尺度。

在对数曝光 $x=\log_2 e$ 上采用 $a=1-e^{-\Delta t/\tau}$、$x_t=(1-a)x_{t-1}+a x_{target}$，再取 $e_t=2^{x_t}$。$\Delta t$ 与 $\tau$ 使用秒，明适应和暗适应可选择不同的正时间常数。这个模型按经过的时间响应，固定目标时两个半步与一个整步相等；每帧使用固定混合系数则会随帧率改变速度。

以下 HLSL 机制片段以对数亮度加权和 `weightedLogLumSum`、有效权重和 `weightSum`、上一帧线性曝光 `prevExposure` 及秒级步长 `deltaTime` 为输入，执行明暗分设时间常数的对数域平滑适应与极值边界保护：

```hlsl
// @title: 对数域帧率无关自动曝光适应与极值钳制 | HLSL 机制片段
struct AutoExposureConfig {
    float middleGrey;  // 目标中灰系数 k（如 0.18）
    float minExposure; // 防止高亮画面发散的曝光下限
    float maxExposure; // 防止全黑画面发散的曝光上限
    float tauBright;   // 明适应时间常数（秒，正值）
    float tauDark;     // 暗适应时间常数（秒，正值）
};
float AdaptExposureLog2(
    float prevExposure, float weightedLogLumSum, float weightSum,
    float deltaTime, AutoExposureConfig cfg)
{
    float safePrev = clamp(prevExposure, cfg.minExposure, cfg.maxExposure);
    if (weightSum <= 1e-6 || !isfinite(weightedLogLumSum))
        return safePrev; // 有效像素集合为空时保持上一帧曝光

    float avgLum = exp(weightedLogLumSum / weightSum);
    float targetExp = clamp(cfg.middleGrey / max(avgLum, 1e-5), cfg.minExposure, cfg.maxExposure);
    float prevLog2 = log2(safePrev);
    float targetLog2 = log2(targetExp);
    float tau = (targetLog2 < prevLog2) ? cfg.tauBright : cfg.tauDark;
    float alpha = 1.0 - exp(-max(deltaTime, 0.0) / max(tau, 1e-4));
    return exp2(lerp(prevLog2, targetLog2, alpha));
}
```

### Pre-Exposure

预曝光把场景颜色乘以管线定义的曝光缩放，让HDR值保持在更适合存储的范围。不同引擎参数可能以曝光值或其倒数表达，核对目标代码和前后解码再确定乘除方向。后处理和历史 Buffer 需要理解这个缩放，否则不同帧的值不能直接比较。

以四个等权线性亮度`[0.01,0.1,1,100]`演示测光。全体对数均值为`(0.01*0.1*1*100)^(1/4)≈0.56234`，目标中灰0.18得到倍率约0.3201。教学策略若剔除最低与最高各一个样本，只剩0.1和1，几何均值约0.31623，目标倍率约0.5692。真实直方图的百分位涉及桶内分配，这个排序例只解释极端值怎样改变统计。

目标倍率变大意味着场景被提亮。在对数曝光上，从当前倍率1向目标4适应，若本步权重a=0.5，先混合log2倍率0与2，得到1，再指数还原成2；直接在线性倍率混合则为2.5，两者具有不同的响应定义。

## 历史曝光换算

下面的流程图描绘了场景线性颜色在预曝光存储、自动测光、历史对齐与显示曝光换算之间的数据流，请重点观察预曝光倍率 $p_t$ 与显示曝光 $e_t$ 在各节点间的比值换算关系。

```mermaid
flowchart LR
    Scene["场景真实线性光照 Ct"] --> PreExp["乘以当前预曝光倍率 pt\n存入 HDR Buffer St = pt * Ct"]
    PreExp --> Meter["还原场景亮度并测光\n(对数均值或百分位直方图)"]
    Meter --> Adapt["对数域时间适应\nxt = (1-a)*x(t-1) + a*x_target\net = 2^xt"]
    PrevHist["前帧历史缓冲\nH(t-1) = p(t-1) * C(t-1)"] --> Rescale["历史尺度对齐\nH_aligned = H(t-1) * (pt / p(t-1))"]
    PreExp --> Post["时域重建 / Bloom 等 HDR 后处理"]
    Rescale --> Post
    Post --> DispScale["换算至显示曝光尺度\nC_disp = St * (et / pt)"]
    Adapt --> DispScale
    DispScale --> TM["送入 Tone Mapping 曲线"]
```
*Fig. 01 · 流程图：场景线性光照经预曝光缓冲、对数域时间适应、历史尺度重投影对齐到显示曝光换算的完整链路。*

令当前场景真实线性颜色为 $C_t$，写入缓冲的正预曝光倍率为 $p_t$，则 $S_t=p_tC_t$。前帧历史为 $H_{t-1}=p_{t-1}C_{t-1}$，重投影后换到当前存储尺度时应乘 $p_t/p_{t-1}$。显示曲线所需的倍率为 $e_t$，当前存储值只需再乘 $e_t/p_t$。以下 HLSL 机制片段以预曝光存储的线性颜色 `history` / `storedScene` 与正的线性曝光倍率 `previousScale`、`currentScale`、`displayExposure` 为输入，输出对齐到当前缓冲尺度或显示曝光尺度的线性颜色：

```hlsl
// @title: 跨帧历史预曝光尺度对齐与显示曝光换算 | HLSL 机制片段
float3 HistoryInCurrentScale(float3 history, float previousScale, float currentScale)
{
    return history * (currentScale / previousScale); // 换算到当前缓冲预曝光尺度
}
float3 ExposureForDisplay(float3 storedScene, float currentScale, float displayExposure)
{
    return storedScene * (displayExposure / currentScale); // 换算到显示曲线所需曝光尺度
}
```

函数是HLSL机制片段，调用前验证三个倍率有限且大于零，无效历史直接拒绝。若 $C=20$、$p_{t-1}=0.5$，历史保存10；当前 $p_t=2$ 时应换成40。若当前显示曝光为0.25，进入显示曲线的值为 $40\times0.25/2=5$，与直接算 $20\times0.25$ 一致。

Unreal 5.6官方文档描述在写入场景颜色前应用前帧曝光。上面的 $p_t$ 表示当前缓冲实际采用的倍率，其来源可为上一帧曝光估计，不能仅凭变量含“current”或“previous”推断乘除方向。

## 验证方法

下表归纳了常用 HDR 缓冲格式与曝光换算环节的数值能力及排查要点：

| 缓冲格式 / 换算环节 | 数值特性与表达式 | 典型适用环节 | 工程边界与排查要点 |
|---|---|---|---|
| `R11G11B10_FLOAT` | 32 bit 无符号浮点，无 Alpha，仅支持非负值 | 常规场景颜色与带宽敏感的 Bloom 金字塔 | 负值会被截断为 0，广色域变换或负权滤波可能失真 |
| `RGBA16F` | 64 bit 半精度浮点，带 Alpha，支持负值 | 保留负值或 Alpha 语义的滤波、色域变换与 UI 合成 | 显存与带宽翻倍，移动端需权衡 Tile Attachment 成本 |
| 历史缓冲尺度对齐 | $H_{aligned} = H_{t-1} \cdot (p_t / p_{t-1})$ | TAA、动态 GI 与跨帧重投影后处理 | 核对乘除方向，前帧倍率为零、无效或切换相机时拒绝历史 |
| 显示曲线曝光换算 | $C_{disp} = S_t \cdot (e_t / p_t)$ | Tone Mapping 前置缩放及 Bloom 阈值同步 | 预曝光下测光与 Bloom 阈值需保持统一尺度，避免命名误判方向 |

固定曝光检查线性灯光比例，再开自动曝光观察直方图、目标与适应曲线。切换相机或曝光时核对历史缩放，前帧系数为零或无效时拒绝历史。格式动态范围和GPU支持按平台核对。

[test_post.py](../examples/revision/test_post.py) 检查时间步长不变性、预曝光比例和零值/非有限倍率拒绝，正文换算函数通过DXC编译。实际测光直方图、引擎历史缓冲和GPU格式支持尚未运行。

## 相关主题

- [[07_颜色与后处理/颜色空间]]
- [[07_颜色与后处理/Tone Mapping]]
- [[07_颜色与后处理/Alpha表示]]

## 参考资料

- [Epic：Auto Exposure，Unreal 5.6](https://dev.epicgames.com/documentation/en-us/unreal-engine/auto-exposure-in-unreal-engine?application_version=5.6)，Histogram/Basic与Pre-Exposure段。
- [W3C：线性sRGB到XYZ转换](https://www.w3.org/TR/css-color-4/#color-conversion-code)，亮度为XYZ中的Y分量。
