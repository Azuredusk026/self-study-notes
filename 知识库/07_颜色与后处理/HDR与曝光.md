# HDR与曝光

*[[00_知识库说明/知识地图#曝光、颜色与后处理|曝光、颜色与后处理专题]]　·　入门读 [[07_颜色与后处理/后处理链|后处理链]]*

镜头从隧道里转向出口，最初白得看不清路，过一会儿路面纹理逐渐显出来。把镜头转回车内，仪表盘又要等一会儿才亮起来。光源可以一直不变，变化的是相机给整幅画面用了多大的曝光倍率。

沿着出口处同一块路面看，可以分清三个问题。**HDR 缓冲**能否同时保留路面和车内的亮度差？**曝光**把这两处亮度送到显示曲线的哪一段？引擎若用**预曝光**调整存储范围，如何让同一块路面在不同帧里仍能比较？

把这几个问题落到代码里，每一处都有具体的坏味道：

1. **测光被一小片灯芯带跑**：把线性亮度直接平均，极亮的灯和极暗的墙各占一半权重，路面于是时暗时亮。改用对数亮度做几何均值，效果立刻不同，取桶和百分位时还要算准每个桶贡献多少个像素。
2. **适应速度在亮暗两侧不对称**：同一帧间隔下突变一个测光目标，从暗到亮、从亮到暗都该按时间常数走，直接平均倍率会得到错误的 2.5，而不是按档位得到 2。
3. **预曝光的倍率被重复乘**：缓冲里存的是 $pC$ 还是 $C$，历史要乘什么比值，送进曲线前该除谁，三处一旦混用，静止的车身也会隔帧跳亮度。
4. **降频测光后曝光纹理被交换卷走**：更新一次省下三次绘制，可若跳过的帧还在交换读写槽，下游读到的倍率就成了 1、2、1、2 地来回跳。

## 先固定曝光，观察场景里有多少光

用 $C$ 表示场景线性颜色，$e$ 表示正的显示曝光倍率。送入 [[07_颜色与后处理/Tone Mapping|Tone Mapping]] 的颜色为 $eC$。保持 $e$ 不变，把灯光贡献从 4 加到 8，这部分输入也翻倍。开启自动曝光后，若相机恰好把 $e$ 减半，曲线收到的数值就与原来相同。

场景线性值可以远大于 1。若缓冲提前把 4 和 8 都截成 1，后来再降低曝光也分不出它们。高动态范围（HDR）缓冲让这份差别保留到显示映射时。即便最后输出到普通 SDR 屏幕，也能从中获益。

| 常用格式 | 每像素存储 | 适用条件 |
|---|---|---|
| `R11G11B10_FLOAT` | 32 位，无 Alpha，只表示非负值 | 场景颜色或 Bloom 金字塔不需保留负值，带宽紧张 |
| `RGBA16F` | 64 位，有 Alpha，可表示负值 | 负权滤波、色域变换或合成还需这些分量 |

按相同像素数计算，后者的原始存储量是前者的两倍。实际耗时还取决于压缩、缓存、混合与无序访问视图（UAV）支持。移动端还要看分块渲染的附件占用。

### 摄影参数怎样换成乘数

摄影式控制常用光圈值 $N$、以秒计的快门时间 $t$ 和感光度 $ISO$ 算出曝光值

$$
EV_{100}=\log_2\left(\frac{N^2}{t}\frac{100}{ISO}\right).
$$

在下面采用的标定下，曝光倍率 $e=1/(K\,2^{EV_{100}})$，$K$ 为正的标定常数。光圈值和感光度固定时，快门时间翻倍，$EV_{100}$ 降一档，曝光倍率上升一档。着色器乘的是 $e$。快门还会改变运动轨迹的长度，见 [[07_颜色与后处理/景深与运动模糊|景深与运动模糊]]。

*EV100 换算曝光倍率（HLSL 片段）*

```hlsl
float ComputeEV100(float apertureFNumber, float shutterSeconds, float iso)
{
    float ev = (apertureFNumber * apertureFNumber) / max(shutterSeconds, 1e-6);
    return log2(ev * 100.0 / max(iso, 1.0));
}

float ExposureFromEV100(float ev100, float calibrationConst)
{
    // 传感器饱和度标定的一种约定取 1.2
    return 1.0 / max(calibrationConst * exp2(ev100), 1e-6);
}
```

## 自动曝光怎样选出目标亮度

### 先判断哪些像素代表主体

隧道里有大块暗墙和几盏极亮的灯。若把所有像素的线性亮度直接平均，小片灯芯也能显著拉高平均值，让路面变暗。一个常见做法是按对数亮度统计，让相同档数的变化占据相同的间距。

在线性 sRGB 中，亮度 $Y=0.2126R+0.7152G+0.0722B$。其他工作原色要换用对应的 Y 系数，推导见 [[07_颜色与后处理/颜色空间|颜色空间]]。给有效像素分配非负权重 $w_i$，用加权几何均值 $\bar Y$ 估计场景亮度，再把它映到目标中灰 $k$。

$$
\bar Y=\exp\left(\frac{\sum_i w_i\ln\max(Y_i,\epsilon)}{\sum_i w_i}\right),\qquad e_{target}=k/\bar Y.
$$

取四个等权亮度 `[0.01, 0.1, 1, 100]`，中灰取 0.18。全部参与时几何均值约为 0.56234，目标倍率约为 0.3201。若去掉最高和最低各一个样本，只剩 0.1 和 1，均值约为 0.31623，目标倍率升到 0.5692。同一幅图，仅改变参与测光的区域，路面就能亮不少。

### 用直方图限制极端值

实际画面可按对数亮度分桶，累计像素数量或权重，再挑选指定百分位内的部分参与测光。黑边可以遮罩掉，极暗像素也可以单独归桶。百分位落在桶内时还要约定如何分配权重，前面的四像素排序只演示筛选的影响。

下面的函数接收还原后的线性场景颜色，要求 `binCount >= 2`，对数亮度范围为正。以 5 桶为例，0 号桶留给极暗值，余下 4 桶等宽。归一化位置 0.75 和 1 都落在 4 号桶。若分桶时只乘 3，末桶就只能接到钳制为 1 的值。

*对数亮度直方图桶映射（HLSL 片段）*

```hlsl
static const float3 kRec709Luma = float3(0.2126, 0.7152, 0.0722);

uint LuminanceToHistogramBin(
    float3 sceneLinearRGB, float minLog2Lum, float invLog2LumRange, uint binCount)
{
    float lum = dot(max(sceneLinearRGB, 0.0), kRec709Luma);
    if (lum < 1e-5)
        return 0u;
    float norm = saturate((log2(lum) - minLog2Lum) * invLog2LumRange);
    return 1u + min(uint(norm * float(binCount - 1u)), binCount - 2u);
}
```

分桶算法定了，接下来决定每个桶参与多少。从暗到亮的三个非空桶各有 2、5、3 个像素。只保留第 10 到第 80 百分位，等于在累计数量轴上截取 $[1,8)$。每个桶参与测光的数量就是它与这段范围的**重叠长度**。

```text
累计编号    0 1 │ 2 3 4 5 6 │ 7 8 9
保留样本    · ● │ ● ● ● ● ● │ ● · ·
桶内权重      1 │     5     │   1
```

*累计量从左往右增长。两端的桶各贡献一个像素，整桶丢弃会让中间桶独占测光。*

设桶的左右累计量为 $a,b$，保留范围为 $[L,H)$，权重可直接写成 $\max(0,\min(b,H)-\max(a,L))$。这也适用于带小数的测光权重。若三个桶代表的 $\log_2$ 亮度分别是 −2、0、4，保留部分的平均档位为 $2/7$，对应亮度约 1.219。只留中间桶会算成 1。

### 从目标倍率逐渐走到当前倍率

从隧道转向出口时，测光目标可以在一帧内突变。若每帧直接套用新目标，灯光掠过画面时整幅图都会闪。用 $x=\log_2 e$ 表示曝光所在的档位，按经过的秒数 $\Delta t$ 和时间常数 $\tau$ 平滑变化。

$$
a=1-\exp(-\Delta t/\tau),\qquad x_t=(1-a)x_{t-1}+a x_{target},\qquad e_t=2^{x_t}.
$$

从倍率 1 走向 4，取 $a=0.5$。档位从 0 走到 1，还原后倍率是 2。直接平均两个倍率会得到 2.5。按档位平滑时，同样的时间可以消去同样比例的档位差。明暗适应可用不同的正时间常数。

下例的 `weightedLogLumSum` 累加自然对数，`weightSum` 累加对应权重。配置满足 `0 < minExposure <= maxExposure`。没有有效像素时保持上次曝光，极暗场景由最小亮度和最大曝光共同限制。

*对数域自动曝光适应与极值钳制（HLSL 片段）*

```hlsl
struct AutoExposureConfig {
    float middleGrey;
    float minExposure;
    float maxExposure;
    float tauBright;
    float tauDark;
};
float AdaptExposureLog2(
    float prevExposure, float weightedLogLumSum, float weightSum,
    float deltaTime, AutoExposureConfig cfg)
{
    float safePrev = clamp(prevExposure, cfg.minExposure, cfg.maxExposure);
    if (weightSum <= 1e-6 || !isfinite(weightedLogLumSum))
        return safePrev;

    float avgLum = exp(weightedLogLumSum / weightSum);
    float targetExp = clamp(cfg.middleGrey / max(avgLum, 1e-5), cfg.minExposure, cfg.maxExposure);
    float prevLog2 = log2(safePrev);
    float targetLog2 = log2(targetExp);
    float tau = (targetLog2 < prevLog2) ? cfg.tauBright : cfg.tauDark;
    float alpha = 1.0 - exp(-max(deltaTime, 0.0) / max(tau, 1e-4));
    return exp2(lerp(prevLog2, targetLog2, alpha));
}
```

## 预曝光为何需要两次不同的换算

极亮的场景值可能逼近低精度浮点格式的上限。引擎可以在写入 HDR 缓冲之前乘一个正倍率 $p_t$，让常见亮度落在更容易存储的范围内。此时缓冲里是 $S_t=p_t C_t$。测光若要统计场景亮度，读取后先除以 $p_t$。

以亮度始终为 20 的路面为例，上一帧用 $p_{t-1}=0.5$ 存成 10，这一帧用 $p_t=2$ 存成 40。直接混合历史会凭空制造亮度变化。先问清要把它换到哪一步用的尺度，乘除方向就很明确。

| 用途 | 换算 | 路面的数值 |
|---|---|---|
| 时域重建要比较同一位置的两帧 | 历史颜色乘 $p_t/p_{t-1}$ | $10×2/0.5=40$，与当前缓冲一致 |
| 色调映射要用本帧显示曝光 $e_t$ | 当前存储颜色乘 $e_t/p_t$ | 取 $e_t=0.25$ 得 $40×0.25/2=5$，等于 $20×0.25$ |

```mermaid
flowchart TD
    Scene["场景线性颜色 C"] --> Store["乘预曝光倍率 p 存储"]
    Store --> Meter["除以 p 还原亮度并测光"]
    Meter --> Adapt["时间适应得到显示曝光 e"]
    History["上一帧历史颜色"] --> Align["重投影后乘当前与原存储倍率之比"]
    Store --> Post["时域重建与 HDR 滤波"]
    Align --> Post
    Post --> Display["乘 e / p"]
    Adapt --> Display
    Display --> TM["色调映射"]
```
*图 1　历史换算让两帧可以比较，显示曝光换算让曲线收到预期亮度。图中滤波结果沿用当前存储倍率。*

*跨帧历史预曝光尺度对齐与显示曝光换算（HLSL 片段）*

```hlsl
float3 HistoryInCurrentScale(float3 history, float previousScale, float currentScale)
{
    return history * (currentScale / previousScale);
}
float3 ExposureForDisplay(float3 storedScene, float currentScale, float displayExposure)
{
    return storedScene * (displayExposure / currentScale);
}
```

调用前确认各倍率有限且大于零，无法确认原存储倍率的历史应丢弃。Unreal 5.6 文档描述了用上帧曝光预先缩放本帧场景颜色的做法。这里的 $p_t$ 指当前缓冲实际使用的乘数，来源可以是上一帧的测光结果。遇到存倒数的接口，要从写入公式核对方向。

## 降低测光频率后怎样保持画面稳定

### 先把亮度归约到一个像素

以三次绘制为例，先从 HDR 场景取 64×64 个样本，再归约到 8×8，最后写到一张持久的 1×1 纹理并结合上次曝光做适应。中间每块都要传递对数亮度加权和、权重和，才能保留各块实际参与的样本数。

一个块只有 1 个亮度为 1 的样本，另一个块有 3 个亮度为 16 的样本。正确的几何均值是 $2^{(0+3×4)/4}=8$。把两个块的对数均值等权合并再还原，只能得到 4。

### 跳过测光时保持最新的纹理

假设每台相机独立保存 A、B 两张曝光纹理，A 刚写入倍率 2，B 仍是上个周期的 1。若只跳过绘制却每帧交换读写槽，下游会读到 1、2、1、2。即使相机完全静止，画面也会隔帧跳一档。

| 相机状态 | 本帧给 Bloom 和最终调色使用的曝光 |
|---|---|
| 固定曝光或固定值预览 | 立即使用指定值，回到自动时重新初始化 |
| 首帧、切镜或历史失效 | 立即测光，以钳制后的目标初始化，空样本用安全初值 |
| 到期更新 | 读最近有效的 A，写 B，后续读取 B，下一次更新交换角色 |
| 两次更新之间 | 继续读取最新纹理，省去三次绘制和两张临时目标 |

图构建时将同一版本交给各个使用者。多帧在途时，写入前还要等旧读者结束，双缓冲本身无法保证同步。资源依赖见 [[13_渲染架构/Render Graph|Render Graph]]。

### 经过八帧就补八帧的时间

令 $s=1/(\tau\ln 2)$，用以 2 为底的指数表示剩余档位误差。当目标和速率固定时，多步适应的结果只取决于总秒数。

$$
\prod_i 2^{-s\Delta t_i}=2^{-s\sum_i\Delta t_i}.
$$

等帧长下可以把速率乘间隔 $N$ 传给单步着色器。直接把混合权重 $a$ 乘 $N$ 会改变这条曲线。下面用 60 Hz、$s=3$、目标从 0 档跳到 2 档比较第八帧的结果。

```python
from math import isclose

def adapt(x, target, speed, seconds):
    return target + (x - target) * 2 ** (-speed * seconds)

x = 0.0
for _ in range(8):
    x = adapt(x, 2, 3, 1 / 60)
held = adapt(0, 2, 3, 8 / 60)
assert isclose(x, held) and isclose(held, 0.48428343, abs_tol=1e-8)
assert isclose(held, adapt(0, 2, 24, 1 / 60))
```

两种做法在第八帧都到约 0.484 档，但低频方案的前七帧仍显示 0 档。若闪光只发生在第 2 至 4 帧，测光可能完全错过。想让过渡连续，可以低频更新目标，每帧向缓存目标适应。

间歇渲染的相机要按自己的上次更新时间计算秒差。第 5 帧首次更新、第 8 帧再次更新，只过了 3 帧。只在奇数帧渲染的相机甚至永远遇不到全局帧号为 8 的倍数。可按相机记录下次截止时间，暂停恢复时限制步长或重置，逐帧调试时将调度和补偿间隔一起设为 1。

### 能节省多少工作

间隔取 2、4、8 帧，稳定运行时分别跳过 50%、75%、87.5% 的测光。上面三次绘制的方案每 8 帧更新一次，一个周期少 21 次绘制、14 次临时目标请求和 $7×4096=28672$ 次首轮 HDR 采样。下游合成仍逐帧执行，资源池请求数也不能直接折算成显存分配次数。

假设每次测光独占 0.16 ms，跳过成本忽略，平均每帧节省 $0.16×7/8=0.14$ ms。这是按假设估算的上限，实际收益需要计时。

## 验证方法

1. 锁定显示曝光，改变灯光强度并还原预曝光，检查场景亮度比例。单独改变 $p$ 时，送入曲线的值应保持不变。
2. 开启自动曝光，记录直方图、目标倍率和实际倍率。分别从亮处转向暗处、从暗处转向亮处，核对适应速度。
3. 连续捕获至少一个测光周期，核对 1×1 纹理的写入和读取。若整体曝光稳定但光晕跳变，按 [[07_颜色与后处理/Bloom|Bloom]] 检查阈值所在的亮度尺度。

[test_post.py](../examples/revision/test_post.py) 可复算时间步长不变性、历史倍率换算和非法参数拒绝。GPU 纹理切换和实际带宽需在目标平台验证。

---

**试一试**　一辆静止的车在自动曝光下隔帧变亮变暗，纹理和几何都没变。除了测光值本身，还该先怀疑哪两张资源？

> [!question]- 展开看推理
> 先看 A、B 两张 1×1 曝光纹理：跳过更新却仍然交换读写槽，下游会交替读到新旧倍率。再看历史颜色是否按 $p_t/p_{t-1}$ 换过尺度，预曝光倍率一变而历史没跟着换算，静止表面也会被当成亮度突变。

**接着读**　[[07_颜色与后处理/Tone Mapping|色调映射]]　·　[[00_知识库说明/知识地图#曝光、颜色与后处理|回到专题自测]]

## 参考资料

- [Epic 的 Unreal 5.6 自动曝光文档](https://dev.epicgames.com/documentation/en-us/unreal-engine/auto-exposure-in-unreal-engine?application_version=5.6) 介绍 Histogram、Basic 和 Pre-Exposure。
- [W3C 的线性 sRGB 到 XYZ 转换](https://www.w3.org/TR/css-color-4/#color-conversion-code) 给出亮度 Y 对应的矩阵系数。
- [Filament 的 Imaging pipeline](https://google.github.io/filament/main/filament.html#imagingpipeline) 说明曝光、物理相机与显示变换的关系。
- 后处理框架、Volume 混合与 Bloom/Tonemapping，《[知乎专栏](https://zhuanlan.zhihu.com/p/2069546841197241168)》（自动曝光与后处理曝光尺度的衔接）。
