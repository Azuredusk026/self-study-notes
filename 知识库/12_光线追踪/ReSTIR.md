# ReSTIR

*[[00_知识库说明/知识地图#实时光线追踪|实时光线追踪专题]]　·　入门读 [[12_光线追踪/光线求交与BVH|光线求交与包围体层次结构]]*

夜景里有成排的窗户和路灯。每个像素只随机试一盏，墙面上就会有些点恰好抽到近灯，另一些只抽到远处的暗窗。若相邻像素已经找到一盏亮灯，能否让这面墙上的其他像素也试试它？

ReSTIR 把一组候选压缩成一个带权样本，存入**蓄水池**。邻居借来的是灯上的采样位置。新位置的表面朝向、距离和遮挡都会变化，所以要在接收它的像素重新估算贡献。这一层借用把一个像素的运气分给了整面墙，也把一大堆偏差陷阱搬进实现里，下面几处最容易踩空：

1. **只记住一个代表会不会丢能量**：四块灯板逐块查是有准的参考答案，可每帧只发一条阴影射线。256 种抽样序列枚举下来，单轮流式选择仍收敛到 2，但方差 18 高于均匀抽一块的 12——省射线不等于更稳。
2. **灯面变形后权重量纲悄悄变了**：面积为 2 平方米、面积域贡献恒为 1 时，$W_{area}=2$；下一帧面积变 6，沿用旧 $W_{area}$ 只得到 2 而已，换成参数测度 $W_{param}=W_{area}/A$ 才能跟上。
3. **借来的样本在新的表面该算多少**：光域两个点、两个源池各出一个候选，目标值 4 和 1 时合并权重为 8 和 2，归一化输出 2.5 和 25，期望才是 7。换像素就必须重算，不能照搬邻居的乘数。
4. **墙角两边只共享一部分光源**：把邻居那些“根本不可能抽到这盏灯”的尝试也计入分母，亮度就会掉；要么两遍合并把支持失配补进归一化，要么继续承受这份偏暗。
5. **历史计数涨到 100 还信多少**：时域限幅 $m=\min(M,20K)$ 只改参与合并的计数，不改归一化后的 $W$。若选样时按 100 放大、分母只按 40，历史占比直接被放错 2.5 倍。

从 [[12_光线追踪/实时光追采样|实时光追采样]] 的直接光估计出发，先看单个像素怎样选代表、怎样补偿选择概率，再考虑跨像素和跨帧复用。这里以直接光照为例。

## 一盏灯有四块板，只能查一次遮挡怎么办

沿用路面和栏杆的例子。四块灯板中仍然只有第四块可见，这次把第一块的功率调高。假设各板无遮挡时对路面的贡献依次为 `[6,2,2,2]`。可以先根据灯和路面的位置算出这四个数，再选一块去查遮挡。若总选最大的第一块，每次都被栏杆挡住，结果会一直是零。

### 候选逐个到来，怎样只记住一块

先看一轮具体抽样。独立均匀抽四次，恰好按顺序抽到第一至第四块。每次抽中一块的概率为 1/4，用无遮挡贡献除以它，得到四个权重 `24、8、8、8`。

| 新来的板 | 累计权重 | 换成新板的概率 | 这一步后仍选第一块的概率 |
|---|---|---|---|
| 第一块 | 24 | 1 | 1 |
| 第二块 | 32 | 8/32 | 3/4 |
| 第三块 | 40 | 8/40 | 3/5 |
| 第四块 | 48 | 8/48 | 1/2 |

第一块先到，仍要连续三次躲过替换才能留下来，概率是 `3/4×4/5×5/6=1/2`。第四块最后到，只需赢一次，概率是 `1/6`。两者入选的机会正好相差三倍。中途只需记住当前代表、累计权重和已看过的候选数。

### 只给最后留下的板发射线

对这一组候选，选到第四块时按 `2÷(1/6)=12` 写回，另外三块都被挡住，写回 0。平均仍是 2。原来均匀抽一块时，有四分之一的机会写回 8。现在只有六分之一的机会写回 12。亮板藏在栏杆后面，按无遮挡亮度选样反倒加重了闪烁。

刚才固定了四块各出现一次。若这一轮抽到 `[1,1,2,3]`，无论怎样替换，结果都是零。若抽到四次第四块，四个候选都代表同一位置，最终又该写多少？用下文的乘数计算，累计权重为 32，候选数为 4，目标值为 2，乘数为 `32/(4×2)=4`，写回 8。

四次独立抽样共有 256 种等概率的序列。按第四块出现的次数分组，出现 0、1、2、3、4 次的序列分别有 81、108、54、12、1 种。每多出现一次第四块，就给这组候选的平均估计增加 `2÷(1/4)÷4=2`。把每组的平均估计按出现次数加权，得到 `(81×0+108×2+54×4+12×6+1×8)/256=2`，正好等于逐块检查的结果。下面推导为什么只保留一块板也能得到这个平均数。

还可以把 256 组里的亮度波动算出来。以下用 1 到 4 表示灯板编号。设第四块出现 k 次，累计权重为 S。每个第四块占 8 份，最终选到任意一个第四块的概率为 `8k/S`，选到时写回 `2×S/(4×2) = S/4`。两者相乘得到 `2k`，但求平方的均值时还会剩下 S。于是 `[4,2,2,2]` 与 `[4,1,1,1]` 虽然都只有一块可见，闪烁程度却不同。

```python
from itertools import product
from fractions import Fraction

second = 0
for draws in product((1, 2, 3, 4), repeat=4):
    total = sum(24 if x == 1 else 8 for x in draws)
    chance = Fraction(8 * draws.count(4), total)
    second += chance * Fraction(total, 4)**2
assert second / 256 - 2**2 == 18
```

这里枚举候选，再对最后一次选择按概率求和。第一组有四分之一机会写 8，第二组只有十分之一机会写 20。整轮方差为 18，高于只均匀抽一次的 12。若给四个候选都查遮挡再平均，独立时方差能降到 3，却要四条阴影射线。比较算法时要同时报出候选生成和遮挡查询的次数。

## 单像素的重要性重采样

上一节已经看出，流式替换能把一整组候选压缩成一个代表，代价是换来了新的挑选规则。接下来按这个思路，先把单个像素的取样规则从头推一遍。先讨论固定像素的直接光积分 $I=\int f(y)\,dy$。$y$ 表示光源及光源表面位置，$f$ 包含颜色贡献与最终可见性。候选按密度 $p(y)$ 产生，所有密度使用相同测度，例如光源面积与光源选择概率的联合测度。若改用立体角密度，需要同时转换几何项，不能混用数值。

设场景里有 N 个面积非零的发光三角形。先以 `1/N` 的概率选一个，再取两个独立均匀随机数 u、v，令 `a=√u`，得到重心坐标 `(1-a,a*(1-v),a*v)`。这样抽到的点在三角形上均匀分布。面积为 Ai 时，联合密度 `p(y)=1/(N*Ai)`。只用 `1/N` 会漏掉在灯面上选点的密度。

建表时排除退化三角形，保留光源 ID 的版本。保存灯号和重心坐标以后，即使灯移动了，也能找到同一个采样点在新一帧的位置。

设 `L` 从着色点指向灯面采样点，`Le` 是灯的出射辐亮度，距离以米计。按面积积分时，两个表面的朝向都影响 RGB 贡献 `Le * BRDF * max(Nx·L,0) * max(Nlight·(-L),0) / distance² * visibility`。

要把阴影射线留到最后，可以先令 `visibility=1`，用所得 RGB 的非负线性亮度挑选代表。选定后再查遮挡，把乘数作用于含当前可见性的完整 RGB。为避免自相交或误把发光面当作遮挡物，按 [[12_光线追踪/实时光追采样|实时光追采样]] 设置射线起点偏移和最大距离。

混合采样点光源时，用类型标签标明离散样本。点光源的贡献按选中它的概率补偿，三角形上的采样点还要计入面积密度。

比较两盏面积不同的灯时，选到一盏灯的概率和在灯面上选中单位面积的密度都会影响结果。下表按计算顺序区分这些量。

| 符号 / 量 | 所在测度与定义 | 核心职责 | 典型失配后果 |
| --- | --- | --- | --- |
| 提议密度 $p(y)$ | 面积测度 `1/(N*Ai)` 或参数测度 `1/N` | 补偿候选生成概率 | 漏乘面积项导致大光小光能量失真 |
| 目标函数 $\hat p(y)$ | 非负标量（如未遮挡亮度），与 $p(y)$ 同测度 | 引导重采样偏向高贡献候选 | 支持域小于真实贡献时丢失能量 |
| 流式权重和 $S$ | $\sum w_i$，仅在单轮合并内累加 | 驱动流式替换概率 $w_i/S$ | 误当最终乘数写出导致跨阶段重复缩放 |
| 贡献乘数 $W$ | 归一化后的无偏权重，时空池统一存 `W_param` | 还原选中样本的无偏期望 | 跨帧变形时沿用旧 `W_area` 保留错误面积 |
| 候选计数 $M$ | 来源参与合并的计数，时域限幅 `m=min(M,20K)` | 控制各来源在合并与归一化中的占比 | 选样计数与归一化分母不一致引发偏差 |

为便宜地比较候选，选取非负标量目标函数 $\hat p(y)$，例如未遮挡贡献的亮度。它不必归一化，但应在实际贡献非零的位置为正。每个候选的重采样权重是 $w_i=\hat p(y_i)/p(y_i)$。依次累计 $S=\sum_iw_i$，第 $i$ 个候选以 $w_i/S$ 的概率替换当前代表，最终样本的选择概率就与其权重成正比。

伪代码中的 `random01` 每次返回独立的 $[0,1)$ 均匀随机数。抽中位置的提议密度必须为正。零权重候选仍计入总数，全部为零时池里没有代表。权重和、计数和乘数需要保持有限，直接截断大权重会改变期望。

*单像素流式重要性重采样（RIS）主循环（伪代码）*

```text
M = 0; S = 0; selected = invalid
for candidate in candidates:
    M += 1
    w = target(candidate) / proposalPdf(candidate)
    S += w
    if w > 0 and random01() * S < w:
        selected = candidate
if S > 0:
    W = S / (M * target(selected))
    estimate = contributionWithVisibility(selected) * W
else:
    estimate = 0
```

$W$ 是最终贡献的乘数，$S$ 是更新时的权重和。只输出入选样本的颜色，频繁入选的亮灯就会偏亮。固定候选集合，对替换过程取期望，可以看到选择概率如何被抵消。

$$\sum_i\frac{w_i}{S}\frac{f(y_i)S}{M\hat p(y_i)} = \frac1M\sum_i\frac{f(y_i)}{p(y_i)}$$

右侧正是原候选的 Monte Carlo 估计。因此固定像素、有效支持和正确密度下，选择一个代表仍能保持期望。目标函数忽略遮挡时，最终着色阶段按真实可见性重算完整贡献仍保持无偏。若所选代表频繁被遮挡，则表现为方差升高。

### 面光源变形后怎样换算采样权重

面光源变形以后，前后两帧的三角形面积不同。用 `y=(稳定光源 ID,u,v)` 记录样本，u 和 v 是生成重心坐标的两个均匀随机数。单位正方形经 `a=√u` 的采样映射覆盖整个三角形，面积雅可比等于该帧的三角形面积 A。若改用重心坐标本身作为参数，参数域是三角形，面积缩放系数也会变化。

面积为 A 的三角形映射到单位正方形后，贡献、目标和提议密度都要乘 A。建初始池时用 `f_param=A*f_area`、`target_param=A*target_area` 和 `p_param=A*p_area=1/N`。候选权重 `target/p` 中的 A 相消。要让最终估计 `f*W` 也保持不变，乘数就要除以 A，即 `W_param=W_area/A`。

若程序已按面积建池，在写入初始缓冲 A 前，用入选三角形在来源帧的面积换算 W。下文各池 A、B、C、H 的 W、当前目标和来源目标 h 都用参数测度。池中保留面积版本，供重算 h 时查回当时的面积。

只有一个光源、面积2平方米、面积域贡献恒为1时，均匀候选密度为1/2，单样本W_area为2。转成参数域后f为2、密度为1、W为1，估计仍为2。下一帧面积变为6平方米且对应各点贡献仍为1，当前参数贡献为6，历史参数W仍为1，得到6。直接拿旧W_area=2乘当前面积域贡献1，只会得到2，错误地保留旧面积。若光源仅发生刚体移动且面积恒定，距离与两端余弦仍会随位置改变，因此每帧仍需按当前几何位置重算贡献。

计算来源目标 h 时使用来源时刻的面积和几何，计算当前目标和最终贡献时使用本帧的值。灯光变化后，先判断原来的参数还能否定位同一个点。

- **版本整体失效**　整份光源ID被不兼容地重新编号、或来源的参数化规则整体失效时，按预定版本规则拒绝该来源。
- **单灯删除或退化**　单个光被删除或当前退化时，将其当前目标置零，该代表退出选择，同时保留来源集合、M和历史支持评价，防止因随机选中的单个代表失效而误删整池。
- **面积变化与新增光源**　只要三角形未退化，面积改变后仍可映射原来的采样点。新灯不在历史来源的支持域内，对应的 h 为零，由本帧候选提供覆盖。

下面的示例代码先完成参数测度下发光三角形的几何重建与退化保护（顶点位于世界空间且单位为米，`uv` 位于 $[0,1)^2$，输出面积单位为平方米）。

*参数测度下发光三角形采样点重建与退化保护（HLSL 片段）*

```hlsl
struct EmissiveTriangle {
    float3 v0, v1, v2;   // 世界空间顶点（米）
    float3 emission;     // 出射辐亮度 Le
    uint   lightVersion; // 光源列表版本号
};

bool ReconstructTriangleSample(EmissiveTriangle tri, float2 uv,
                               out float3 posWS, out float3 normalWS, out float areaM2)
{
    float3 crossVec = cross(tri.v1 - tri.v0, tri.v2 - tri.v0);
    float doubleArea = length(crossVec);
    areaM2 = 0.5f * doubleArea;
    if (areaM2 <= 1e-6f) { // 退化三角形保护
        posWS = 0.0f; normalWS = 0.0f;
        return false;
    }
    float a = sqrt(saturate(uv.x));
    float b0 = 1.0f - a, b1 = a * (1.0f - saturate(uv.y)), b2 = a * saturate(uv.y);
    posWS = b0 * tri.v0 + b1 * tri.v1 + b2 * tri.v2;
    normalWS = crossVec / doubleArea;
    return true;
}
```

几何位置与三角形面积确立后，初始蓄水池写出前须把面积测度下的提议密度、目标值与乘数统一换算到参数测度，使跨帧变形时历史乘数保持与几何面积解耦（输入面积单位为平方米，`wArea` 为面积域贡献乘数）。

*把光照贡献、目标函数和权重换算到参数空间（HLSL 片段）*

```hlsl
struct AreaToParamSample {
    float fParam;      // 参数域完整贡献 A * f_area
    float targetParam; // 参数域目标值 A * target_area
    float pdfParam;    // 参数域提议密度 A * p_area
};

AreaToParamSample ConvertAreaSampleToParam(float fArea, float targetArea, float pdfArea, float areaM2)
{
    AreaToParamSample outSample = { 0.0f, 0.0f, 0.0f };
    if (areaM2 <= 1e-6f) return outSample;
    outSample.fParam = areaM2 * fArea;
    outSample.targetParam = areaM2 * targetArea;
    outSample.pdfParam = areaM2 * pdfArea;
    return outSample;
}

float ConvertAreaWeightToParam(float wArea, float srcAreaM2)
{
    return (srcAreaM2 > 1e-6f && isfinite(wArea)) ? (wArea / srcAreaM2) : 0.0f;
}
```

## 蓄水池合并与目标重评估

单像素抽样既然只需要一个乘数，多个像素的蓄水池就能用同一套规则拼起来。来源蓄水池 $j$ 保存样本 $y_j$、乘数 $W_j$ 和候选数 $M_j$。合并到像素 $x$ 时，用当前表面的几何与材质重新评价这个采样点，按下式计算权重。

$$w_j=\hat p_x(y_j)W_jM_j$$

将这些权重送进同一替换过程，累计候选数为 $M=\sum_jM_j$，最终仍按 $W=S/[M\hat p_x(y)]$ 归一化。这条以总计数归一化的形式要求各源覆盖相同支持。跨表面背向、可见性筛除或光源集合变化会改变支持。先把这种失配补进归一化，再把完整合并过程用于每帧的数据流。

下面先给出统一参数测度 `y=(lightId, u, v)` 下的蓄水池结构体与流式替换核心（输入权重 `weight` 为有限非负值，`rand01` 位于 $[0,1)$）。

*蓄水池参数测度数据结构与流式替换更新（HLSL 片段）*

```hlsl
struct Reservoir {
    uint   lightId;        // 稳定光源 ID（0xFFFFFFFF 表示空样本）
    float2 uv;             // 单位平方参数坐标 [0, 1)^2
    float  weightSum;      // 流式阶段局部权重和 S
    float  W;              // 归一化后的参数域贡献乘数 W_param
    uint   M;              // 累计候选计数
    int    selectedSource; // 记录选中来源索引，供第二遍 MIS 归一化使用
};

bool StreamUpdate(inout Reservoir dst, uint lightId, float2 uv,
                  float weight, int sourceIndex, float rand01)
{
    dst.weightSum += weight;
    if (weight > 0.0f && rand01 * dst.weightSum < weight) {
        dst.lightId = lightId;
        dst.uv = uv;
        dst.selectedSource = sourceIndex;
        return true;
    }
    return false;
}
```

先累计预先分配给该来源的计数 `effectiveM`，即使它这次没有有效代表也要保留计数。再用当前表面的 `targetAtCurrent` 和来源乘数 `src.W` 计算权重，交给 `StreamUpdate`。

*跨源蓄水池重评估权重计算与合并（HLSL 片段）*

```hlsl
void CombineSourceReservoir(inout Reservoir dst, Reservoir src, uint effectiveM,
                            float targetAtCurrent, int sourceIndex, float rand01)
{
    dst.M += effectiveM;
    if (src.lightId == 0xFFFFFFFFu || effectiveM == 0u)
        return;

    // 在目标像素表面重新评价源样本的重要性，输入 W 为已归一化的参数域乘数
    float mergeWeight = targetAtCurrent * src.W * (float)effectiveM;
    StreamUpdate(dst, src.lightId, src.uv, mergeWeight, sourceIndex, rand01);
}
```

一个离散算例可以检查“换像素就重算”的必要性。光域只有两点，提议概率各为 1/2，两个源池各生成一个候选，因而 $W_j=2$。假设这次两个源池恰好分别保留这两点。目标像素的目标值为 4 和 1，合并权重为 8 和 2。实际贡献为 2 和 5。选择概率为 0.8 和 0.2，归一化后的输出分别为 2.5 和 25，期望为 7，恰好等于两点贡献之和。较大的单次输出属于低概率样本的权重补偿，符合无偏估计的正常数值范围。

## 支持域修正与归一化

合并规则写好了，可它默认了一件很强的假设：所有来源覆盖同一片候选空间。现实中并不是。墙角两侧的像素可能只共享一部分光源。若某盏灯在邻居处永远不会被选中，就不能把邻居的候选全算进这盏灯的分母。先看 [[12_光线追踪/ReSTIR支持域与归一化#支持失配的能量损失|两盏灯的反例]]，再看 [[12_光线追踪/ReSTIR支持域与归一化#两遍合并实现|两遍合并]] 如何修正亮度。

下文用连续目标值分配贡献。第一遍按 `a_j=targetCurrent(Yj)*Wj*M_j` 选择代表，保存权重和 S 与选中来源 s。第二遍把同一个入选样本 Y 放回各来源，用来源目标 `h_j(Y)` 计算 `W=S*h_s(Y)/(targetCurrent(Y)*sum_j(M_j*h_j(Y)))`。来源无法产生 Y 时，对应的 h 为零。两遍使用相同的来源和计数。

## 一帧的时空复用

归一化修正之后，剩下的问题就变成数据流：一帧之内，这些池子按什么顺序读写。当前像素先把本帧候选写入 A，再与上一帧的 H 合并成 B。等整张 B 写完，空间复用才能从邻居读到同一阶段的结果。最终着色读取空间输出 C，并把 C 留作下一帧的 H。

跨阶段保存稳定光源 ID、能还原采样点的参数、参数域目标值、归一化乘数 W 和计数 M。重算来源目标还要能找到当时的表面和光源数据。流式选择用的权重和 S 只在合并期间有效。

```mermaid
flowchart LR
    Init["初始候选池 A\n(单像素 K 次提议, 存 W_param)"]
    Hist["历史快照 H\n(前帧池 + 前帧 GBuffer / 光源表)"]
    Temp["时域复用池 B\n(重投影检验 + m=min(M,20K) + 两遍 MIS)"]
    Barrier["显式内存屏障\n(冻结 B 只读 / C 只写)"]
    Spat["空间复用池 C\n(邻域目标重评估 + 两遍 MIS)"]
    Shade["最终着色\n(单条当前阴影射线 x C.W)"]

    Init -->|"当前新鲜覆盖"| Temp
    Hist -->|"运动向量查询与版本校验"| Temp
    Temp --> Barrier
    Barrier --> Spat
    Spat --> Shade
    Spat -->|"帧末不可变版本发布"| Hist
```
*图 1　单帧内初始池 A、时域池 B、空间池 C 与历史快照 H 的流转边界、显式内存屏障及版本发布依赖。*

### 历史数据的联合寿命

历史H与评价它的前帧GBuffer、材质参数、光源表和变换组成同一份不可变版本。版本号只能识别数据，不能代替保存数据。若H仍指向前帧而光源表已被原地写成本帧，第二遍计算的源h就改变了，归一化将使用错误的支持与面积。发布历史时一起发布这些资源引用。当前调度在两遍评价结束前持续持有它们，直到最后一个读者所在队列完成才回收。

A、B、C采用分别可读写的资源版本，各阶段通过写后读依赖连接。C成为下一帧H后，其存储也不能立即作为当前新帧的C覆盖。帧环需要按实际在途读者完成条件取得可写槽位。图形与计算队列交错执行时，保存全部最后读取条件或汇合到一个完成点。场景变化先生成新版本，再决定历史来源是否可映射。整份版本无法保留时，在来源选择前按版本规则使相关历史失效，并由覆盖当前支持的本帧候选接续估计。

### 当前候选与历史接受

每个像素 x 都从当前光源分布抽取 K 个候选，得到 A[x]。用运动向量找到上一帧的对应位置，从 H 读取最近像素的完整记录。若对光源 ID 做线性插值，可能会得到根本没被选过的灯。

重投影落在图内后，检查表面标识，把前帧表面变换到当前空间，比较位置距离和法线点积。若相机切换、表面不匹配，或整份材质与光源参数已经无法还原，就直接用 `B[x]=A[x]`。

对应关系成立时，将历史灯号映射到当前光源表，重建采样点并重新计算目标值。若只是选中的那盏灯被删除，将它本帧的目标置零，仍为第二遍保留来源的计数和历史支持。法线相近的表面也可能隔着一堵墙，几何检查通过后仍要做支持修正。

下面的代码片段先完成时域重投影坐标裁剪与最近邻有效槽位定位（屏幕坐标采用归一化 UV，`motionUv` 为当前像素指向前帧的 UV 偏移，禁止对离散表面槽位做线性插值）。

*时域重投影边界检查与最近邻历史槽位定位（HLSL 片段）*

```hlsl
struct TemporalSurface {
    float3 posWS;         // 当前帧重构的世界位置（米）
    float3 normalWS;      // 单位世界法线
    uint   surfaceId;     // 稳定表面身份 ID
    uint   lightParamVer; // 产生该池时的光源参数化版本号
};

bool LookupTemporalSlot(float2 curUv, float2 motionUv, Texture2D<uint> histValidTex,
                        uint2 texSize, out uint histFlatIdx)
{
    histFlatIdx = 0u;
    float2 prevUv = curUv + motionUv;
    if (any(prevUv < 0.0f) || any(prevUv >= 1.0f)) return false;

    uint2 prevPx = min(uint2(prevUv * float2(texSize)), texSize - 1u); // 最近邻读取
    if (histValidTex[prevPx] == 0u) return false;
    histFlatIdx = prevPx.y * texSize.x + prevPx.x;
    return true;
}
```

定位到有效历史槽位后，再从 `histSurfBuf` 读取前帧表面上下文，核对表面身份、世界位置距离阈值（米）、单位法线点积以及光源参数化版本是否全部一致。

*时域历史表面几何一致性与光源版本核验（HLSL 片段）*

```hlsl
bool AcceptTemporalHistory(float2 curUv, float2 motionUv, TemporalSurface curSurf,
                           Texture2D<uint> histValidTex,
                           StructuredBuffer<TemporalSurface> histSurfBuf,
                           uint2 texSize, float posThreshMeters, float normalDotMin,
                           out uint histFlatIdx)
{
    if (!LookupTemporalSlot(curUv, motionUv, histValidTex, texSize, histFlatIdx))
        return false;

    TemporalSurface h = histSurfBuf[histFlatIdx];
    return (h.surfaceId == curSurf.surfaceId)
        && (length(h.posWS - curSurf.posWS) <= posThreshMeters)
        && (dot(h.normalWS, curSurf.normalWS) >= normalDotMin)
        && (h.lightParamVer == curSurf.lightParamVer);
}
```

### 历史计数与时域输出

以下数例始终采用连续目标归一化。当前目标在a、b上为4、1，历史源目标在两点均为1。两源支持相同，但来源目标数值不同，第二遍仍分别评价。

历史经过多轮复用，计数 M 可能远大于本帧的候选数 K。这里选用上限 `m=min(M历史,20K)`，保持归一化后的历史乘数 W 不变。选样权重用 `目标当前(y历史)·W历史·m`，第二遍也用同一个 m。经过支持修正的 W 还包含来源目标信息，单凭旧的权重和 S 与总 M 无法还原。

取K=2，当前池代表a、W=2。历史代表b、W=1、M=100。本像素的目标值为目标(a)=4、目标(b)=1。历史限为40以后，两项权重分别为16和40，总计数42。第二项进入时以40/56的概率替换当前代表。若随机数0.6令历史替换当前代表，则B选b，S=56，W=56/(42·1)=4/3。若保存的 M限为40，候选权重却仍按100计算，历史在选择阶段会被错误放大2.5倍，第二遍分母也与之失配。

限制后的 M 调整历史在这次合并中的占比。相邻像素可能反复借用同一个样本，所以 M 不能直接当作独立样本数。上限由预设预算决定，若看到代表亮度后才改变计数，需重新检查 [[12_光线追踪/ReSTIR支持域与归一化#递归合并的成立条件|ReSTIR支持域与归一化 · 递归合并的成立条件]]。

### 空间读取与最终着色

空间阶段从只读的 B 中取出本地池和邻居池，把结果写到 C。沿用上例，本地保留 b，`M=42, W=4/3`。邻居保留 a，`M=2, W=2`。在当前像素重新评估后，两项权重为 56 和 16，总计数为 44。

假设邻居对 a 和 b 的目标值都为 1。选中 a 时，来源是邻居，来源目标为 1，本地目标为 4。第二遍加权分母为 `42×4+2×1=170`，得到 `C.W=72/(4×170)=9/85`。若选中 b，两边目标均为 1，分母才与总计数相同，得到 `C.W=72/44=18/11`。

原地写回会改变后续像素的输入。假设像素0先把像素1合入自己，像素1随后又读取更新后的像素0，就会间接拿回自己的候选。反过来执行则是另一个结果，单轮采样模型已经改变。因此B在整个空间调度中只读，C只写。多轮空间传播每轮交换两份缓冲，并按轮数记录额外相关性。GPU端在阶段之间须通过显式内存屏障建立写后读可见性，确保前一调度写入对后续读取可见。

最终在当前表面重建选中的光源点，计算完整BRDF、几何项、辐射和当前可见性，再乘C.W。只有代表样本发阴影射线时，未遮挡目标负责选择、当前可见性负责最终贡献，两者职责明确。若墙在这一帧移到光源前，继续使用历史可见值1就会输出亮光。重新追踪得到0才会形成当前阴影。历史可见性缓存是额外质量取舍，需要另设年龄和距离限制。

最终着色阶段先把空间池 `C` 中的样本按当前光源表重建为世界坐标与有效几何因子（坐标单位为米，先拦截背面与零距离退化样本，避免发射无效阴影射线）。

*重建最终选中光源样本并校验两端朝向几何项（HLSL 片段）*

```hlsl
struct FinalLightGeom {
    float3 dirToLight, emission; // 单位光照方向与光源出射辐亮度 Le
    float  distMeters, geomFactor; // 距离（米）与面积几何因子
};

bool BuildFinalLightGeometry(Reservoir spatialC, float3 surfPosWS, float3 surfNormalWS,
                             StructuredBuffer<EmissiveTriangle> curLights, uint lightCount,
                             out FinalLightGeom outGeom)
{
    outGeom = (FinalLightGeom)0;
    if (spatialC.lightId >= lightCount || spatialC.W <= 0.0f || !isfinite(spatialC.W)) return false;
    EmissiveTriangle tri = curLights[spatialC.lightId];
    float3 lightPosWS, lightNormalWS; float areaM2;
    if (!ReconstructTriangleSample(tri, spatialC.uv, lightPosWS, lightNormalWS, areaM2)) return false;
    float3 toLight = lightPosWS - surfPosWS;
    float distSq = dot(toLight, toLight);
    if (distSq <= 1e-8f) return false;
    outGeom.distMeters = sqrt(distSq);
    outGeom.dirToLight = toLight / outGeom.distMeters;
    float cosSurf = max(dot(surfNormalWS, outGeom.dirToLight), 0.0f);
    float cosLight = max(dot(lightNormalWS, -outGeom.dirToLight), 0.0f);
    if (cosSurf <= 0.0f || cosLight <= 0.0f) return false;
    outGeom.geomFactor = areaM2 * (cosSurf * cosLight / distSq);
    outGeom.emission = tri.emission;
    return true;
}
```

几何朝向校验通过后，再发射单条受 `rayOriginBiasMeters` 约束的有界阴影射线，并将线性 BRDF、出射辐亮度与参数域乘数 `spatialC.W` 相乘（输出为线性 HDR 辐亮度）。

*发射有界阴影射线并输出最终直接光贡献（HLSL 片段）*

```hlsl
float3 EvaluateFinalReservoirShading(Reservoir spatialC, float3 surfPosWS,
                                     float3 surfNormalWS, float3 viewDirWS,
                                     StructuredBuffer<EmissiveTriangle> curLights,
                                     uint lightCount, float rayOriginBiasMeters)
{
    FinalLightGeom lg;
    if (!BuildFinalLightGeometry(spatialC, surfPosWS, surfNormalWS, curLights, lightCount, lg))
        return 0.0f;

    float maxShadowDist = max(lg.distMeters - rayOriginBiasMeters, 0.0f);
    float3 rayOrigin = surfPosWS + surfNormalWS * rayOriginBiasMeters;
    float vis = TraceShadowVisibility(rayOrigin, lg.dirToLight, maxShadowDist);
    float3 brdf = EvalSurfaceBrdf(surfNormalWS, viewDirWS, lg.dirToLight);

    // 参数域完整贡献 f_param = A * f_area，再乘参数域无偏乘数 C.W
    float3 fParam = lg.emission * brdf * lg.geomFactor * vis;
    return fParam * spatialC.W;
}
```

### 动态支持的跨帧例子

设前帧表面只能接收a，历史H的支持是{a}。当前表面转向后可以接收a和新加入的b。本帧A均匀采样{a,b}，K=1、W=2，H始终选a、W=1，本次分配给两源的m都为1。取当前目标在a、b上均为1，历史目标在a为1、b为0。

如果A选a，两项流式权重为2和1。最终样本只能是a，第二遍分母为2、来源分子均为1，所以B.W=3/2。如果A选b，权重仍是2和1，以2/3选b，分母为1，W=3。以1/3选a，分母为2，W=3/2。合并两种等概率的A结果，B在a上的加权质量为1，在b上的加权质量也为1。因此B登记当前支持{a,b}与当前h后直接进入空间阶段，以当前表面上下文替换历史支持{a}。

空间邻居若仍只支持a，就再次执行相同的源目标评价和分配，不会把缺失的b算进它的分母。帧末C保存当前表面上下文。下一帧删除a时，代表恰好为a的池产生零选择权重，但它的调度计数和旧支持上下文保留。本帧初始池覆盖仍存在的b。把“本次选到已删除光”改成“删除整个来源”，会形成前述样本驱动的接受，不能再用这条递归推导。

## 可见性与成本

每个候选都发阴影射线，成本随候选数增加。先按未遮挡贡献重采样、只对最后代表发射线，可以把昂贵的可见性查询集中到少数样本。运动遮挡物出现时，重新求可见性仍有必要。直接沿用历史遮挡会使阴影滞后。

ReSTIR 额外保存池数据，执行重投影、邻域读取与目标重评估。复杂 BRDF 或大量邻居会让这些成本超过节省的射线工作。比较时分别记录候选生成、时域、空间、最终阴影和命中着色，使用未降噪结果检查估计均值，再检查降噪后的稳定性。

## 实现与验证

先用 [单像素参考程序](../examples/revision_09_15/reference.py) 穷举候选组合和最终选择。把每种结果乘以发生概率再求和，检查是否等于直接对所有灯求和得到的光照。

再用 [共同支持的示例](../examples/retained_review/restir/check.py) 验证所有来源都能采到每盏灯时，按总 M 归一化能恢复完整光照。用 [支持修正示例](../examples/mechanism_chain/restir/reference.py) 让某个来源采不到其中一盏灯，观察分母如何变化，再核对期望。

这些标量计算无法显示跨帧拖影。观察动态场景时，单独显示选中的光源 ID、来源像素和最终可见性，区分候选选错与遮挡变化。

下面用一句自测把这一节的关键判断收紧。

**试一试**　四块灯板各贡献 `[6,2,2,2]`，只有第四块可见，每帧均匀抽一块板做流式重采样。单帧估计的方差是多少？它比均匀抽一块直接补偿更高还是更低？

> [!question]- 展开看推理
> 枚举四次独立抽样的 256 种序列，再对最后一次替换按概率求和，得到二阶矩与均值的平方之差为 18。均匀抽一块、抽中即按 1/4 概率写 8 的做法方差只有 12，所以流式重采样在这里反而更抖。原因是它按无遮挡亮度筛选，把代表名额更多分给了藏在栏杆后面的亮板；要压低噪声得对四个候选都查遮挡，代价是四条阴影射线。

## 相关主题

**接着读**　[[12_光线追踪/ReSTIR支持域与归一化|ReSTIR 的支持域与归一化]]　·　[[00_知识库说明/知识地图#实时光线追踪|回到专题自测]]

- [[01_数学与采样/Monte Carlo采样|Monte Carlo采样]]
- [[12_光线追踪/实时光追采样|实时光追采样]]
- [[12_光线追踪/光追降噪|光追降噪]]

## 参考资料

- Bitterli 等，[Spatiotemporal Reservoir Resampling](https://research.nvidia.com/labs/rtr/publication/bitterli2020spatiotemporal/)，SIGGRAPH 2020，直接光候选和时空复用的原始研究。
- NVIDIA，[RTXDI Reservoir.hlsli](https://github.com/NVIDIA-RTX/RTXDI-Library/blob/main/Include/Rtxdi/DI/Reservoir.hlsli)，`RTXDI_DIReservoir`、`RTXDI_CombineDIReservoirs`、`RTXDI_FinalizeResampling`。

- [原论文补充材料](https://benedikt-bitterli.me/restir/bitterli20restir-supplemental.pdf)，第1节与Algorithm 1，来源目标、可见性与两遍MIS归一化。
- [RTXDI SpatialResampling.hlsli](https://github.com/NVIDIA-RTX/RTXDI-Library/blob/main/Include/Rtxdi/DI/SpatialResampling.hlsli)，`RTXDI_DISpatialResampling`的来源记录与第二遍目标重评估。

- Lin 等，[Generalized Resampled Importance Sampling](https://cwyman.org/papers/sig22_foundationsOfReSTIR.pdf)，SIGGRAPH 2022，第4.2—4.3节、公式8与16—18，第4.4—5节，贡献乘数、相关输入、分区条件与收敛的区别。
- 剖析虚幻渲染体系：实时光线追踪与 ReSTIR，《[知乎专栏](https://zhuanlan.zhihu.com/p/563715055)》（蓄水池结构、时空复用通道与工程接入顺序）。
- 降噪学习：SVGF (Spatiotemporal Variance-Guided Filter)，《[知乎专栏](https://zhuanlan.zhihu.com/p/5640210712)》（与 ReSTIR 配合的时域降噪与矩估计）。
