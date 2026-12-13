# ReSTIR

多光源下每像素只采少量候选会丢失亮光；仅传回代表颜色也会放大高频亮部。ReSTIR 用蓄水池压缩候选集并跨帧、跨像素重评估，同时按选择概率与来源支持计数还原无偏亮度。

## 单像素的重要性重采样

先讨论固定像素的直接光积分 $I=\int f(y)\,dy$。$y$ 表示光源及光源表面位置，$f$ 包含颜色贡献与最终可见性。候选按密度 $p(y)$ 产生，所有密度使用相同测度，例如光源面积与光源选择概率的联合测度。若改用立体角密度，需要同时转换几何项，不能混用数值。

以N个非退化发光三角形为一条可实现的候选路线：先以1/N选光源ID，再取两个独立均匀随机数u、v，令a=√u，重心坐标为`(1-a,a*(1-v),a*v)`。这在三角形面积上均匀，面积为Ai时，联合密度是`p(y)=1/(N*Ai)`。光源ID与重心坐标一起保存，时空重用按光源参数身份重建当帧位置，绕开移动后失效的旧世界坐标。退化三角形在建立光列表时排除，其ID版本同步保存；面积不同却一律填1/N，只包含选灯概率、遗漏了面内面积密度。

面积测度下，RGB贡献为`Le * BRDF * max(Nx·L,0) * max(Nlight·(-L),0) / distance² * visibility`，距离以米计；光源出射辐亮度Le、两端余弦和面积密度配套使用。重采样目标可以取这份未遮挡RGB的非负线性亮度，最终乘数才作用到含当前可见性的完整RGB。相交、自发光几何与有限距离阴影射线按[[12_光线追踪/实时光追采样]]的起点偏移和最大距离处理。点光等离散光类型采用带类型标签的独立测度，选择概率与其离散贡献成套计算，与三角形面积密度分别核算。

下表概括单像素重采样与跨帧复用中核心统计量的测度契约与常见错配后果：

| 符号 / 量 | 所在测度与定义 | 核心职责 | 典型失配后果 |
| --- | --- | --- | --- |
| 提议密度 $p(y)$ | 面积测度 `1/(N*Ai)` 或参数测度 `1/N` | 补偿候选生成概率 | 漏乘面积项导致大光小光能量失真 |
| 目标函数 $\hat p(y)$ | 非负标量（如未遮挡亮度），与 $p(y)$ 同测度 | 引导重采样偏向高贡献候选 | 支持域小于真实贡献时丢失能量 |
| 流式权重和 $S$ | $\sum w_i$，仅在单轮合并内累加 | 驱动流式替换概率 $w_i/S$ | 误当最终乘数写出导致跨阶段重复缩放 |
| 贡献乘数 $W$ | 归一化后的无偏权重，时空池统一存 `W_param` | 还原选中样本的无偏期望 | 跨帧变形时沿用旧 `W_area` 保留错误面积 |
| 候选计数 $M$ | 记账权重与来源份额，时域限幅 `m=min(M,20K)` | 控制各来源在合并与归一化中的占比 | 选样计数与归一化分母不一致引发偏差 |

为便宜地比较候选，选取非负标量目标函数 $\hat p(y)$，例如未遮挡贡献的亮度。它不必归一化，但应在实际贡献非零的位置为正。每个候选的重采样权重是 $w_i=\hat p(y_i)/p(y_i)$。依次累计 $S=\sum_iw_i$，第 $i$ 个候选以 $w_i/S$ 的概率替换当前代表，最终样本的选择概率就与其权重成正比。

以下是算法伪代码。`random01`给出独立的$[0,1)$随机数；实际抽到的候选提议密度为正，输入权重非负，权重和、计数与最终乘数必须在工作精度下可表示为有限值。宿主按预算和动态范围验证这些前提，数值失效时报告错误；任意截断大权重会改变估计，不能以稳定数值为由宣称仍无偏。零权重仍计入候选总数；全零流保持无有效样本。

```text
// @title: 单像素流式重要性重采样（RIS）主循环 | 算法伪代码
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

$W$ 是最终贡献的乘数，与更新期间的权重和 $S$ 不同。若只输出代表样本的颜色，亮光因为更常被选中，会被重复放大。条件在已生成候选集合上，最后估计的期望为：

$$\sum_i\frac{w_i}{S}\frac{f(y_i)S}{M\hat p(y_i)} = \frac1M\sum_i\frac{f(y_i)}{p(y_i)}$$

右侧正是原候选的 Monte Carlo 估计。因此固定像素、有效支持和正确密度下，选择一个代表仍能保持期望。目标函数忽略遮挡时，最终着色阶段按真实可见性重算完整贡献仍保持无偏；若所选代表频繁被遮挡，则表现为方差升高。

### 面积测度与参数测度的交接

前面的单像素推导可以直接使用世界面积测度。跨帧面光源会变形时，本页的时空数据流统一存成`y=(稳定光ID,u,v)`参数测度，其中u、v是生成重心坐标时的两个[0,1)均匀随机数。这个平方参数域经过`a=√u`映射到三角形，面积雅可比恰好是该帧三角形面积A；单位平方参数域直接对应A平方米，与重心二维单纯形上的常量缩放区分开。

进入初始蓄水池以前，面积域的贡献、目标和提议密度全部转换为参数域：`f_param=A*f_area`、`target_param=A*target_area`、`p_param=A*p_area=1/N`。于是候选权重`target/p`保持不变，而已归一化的贡献乘数变为`W_param=W_area/A`。若已有实现先建面积域池，就在写出初始A缓冲之前按该代表样本的源面积转换W，确保写入历史的乘数与最终贡献采用同一测度。下文A、B、C、H的W、当前目标与源h全部采用这份参数测度，池记录的面积版本用于重新评价来源目标。

只有一个光源、面积2平方米、面积域贡献恒为1时，均匀候选密度为1/2，单样本W_area为2。转成参数域后f为2、密度为1、W为1，估计仍为2。下一帧面积变为6平方米且对应各点贡献仍为1，当前参数贡献为6，历史参数W仍为1，得到6；直接拿旧W_area=2乘当前面积域贡献1，只会得到2，错误地保留旧面积。若光源仅发生刚体移动且面积恒定，距离与两端余弦仍会随位置改变，因此每帧仍需按当前几何位置重算贡献。

来源h同样使用来源时刻面积与几何，当前目标和最终f则使用当前面积与几何。动态光源变更按以下规则分流，保证测度转换、动态支持与池合并使用同一份样本身份：

- **版本整体失效**：整份光源ID被不兼容地重新编号、或来源的参数化规则整体失效时，按预定版本规则拒绝该来源。
- **单灯删除或退化**：单个光被删除或当前退化时，将其当前目标置零，该代表退出选择，同时保留来源集合、M和历史支持评价，防止因随机选中的单个代表失效而误删整池。
- **面积变化与新增光源**：面积变化且仍非退化时正常映射；新增ID位于旧来源支持外，其h为零，由本帧新鲜候选补足。

下面的最小参考实现先完成参数测度下发光三角形的几何重建与退化保护（顶点位于世界空间且单位为米，`uv` 位于 $[0,1)^2$，输出面积单位为平方米）：

```hlsl
// @title: 参数测度下发光三角形采样点重建与退化保护 | HLSL 机制片段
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

几何位置与三角形面积确立后，初始蓄水池写出前须把面积测度下的提议密度、目标值与乘数统一换算到参数测度，使跨帧变形时历史乘数保持与几何面积解耦（输入面积单位为平方米，`wArea` 为面积域贡献乘数）：

```hlsl
// @title: 面积测度贡献、目标与乘数到参数测度的交接 | HLSL 机制片段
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

源蓄水池 $j$ 保存样本 $y_j$、乘数 $W_j$ 和代表的候选数 $M_j$。拿到目标像素 $x$ 时，需按目标表面的几何与材质重新计算该光样本的重要性，以目标像素的真实目标函数替换邻居亮度。基础合并权重为：

$$w_j=\hat p_x(y_j)W_jM_j$$

将这些权重送进同一替换过程，累计候选数为 $M=\sum_jM_j$，最终仍按 $W=S/[M\hat p_x(y)]$ 归一化。这条以总计数归一化的形式要求各源覆盖相同支持。跨表面背向、可见性筛除或光源集合变化会改变支持。先把这种失配补进归一化，再把完整合并过程用于每帧的数据流。

下面先给出统一参数测度 `y=(lightId, u, v)` 下的蓄水池结构体与流式替换核心（输入权重 `weight` 为有限非负值，`rand01` 位于 $[0,1)$）：

```hlsl
// @title: 蓄水池参数测度数据结构与流式替换更新 | HLSL 机制片段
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

跨源合并阶段先累计外生计数 `effectiveM` 保持分母记账完整，再按当前表面目标值 `targetAtCurrent` 与源乘数 `src.W` 构造合并权重并送入 `StreamUpdate`：

```hlsl
// @title: 跨源蓄水池重评估权重计算与合并 | HLSL 机制片段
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

一个离散算例可以检查“换像素就重算”的必要性。光域只有两点，提议概率各为 1/2，两个源池各生成一个候选，因而 $W_j=2$。假设这次两个源池恰好分别保留这两点。目标像素的目标值为 4 和 1，合并权重为 8 和 2；实际贡献为 2 和 5。选择概率为 0.8 和 0.2，归一化后的输出分别为 2.5 和 25，期望为 7，恰好等于两点贡献之和。较大的单次输出属于低概率样本的权重补偿，符合无偏估计的正常数值范围。

## 支持域修正与归一化

同支持时可按总M归一化；支持不同则分别评价源函数h_j：它在来源可贡献的区域为正，在域外为零。本页帧流程采用连续目标权重，先以`a_j=targetCurrent(Yj)*Wj*M_j`选样，记权重和S和真正被选中的来源s，再计算`W=S*h_s(Y)/(targetCurrent(Y)*sum_j(M_j*h_j(Y)))`。源集合、计数与h的定义由候选之外的场景与调度条件确定。完整推导、两遍实现及自适应取舍的反例见[[12_光线追踪/ReSTIR支持域与归一化]]。

详见[[12_光线追踪/ReSTIR支持域与归一化#支持域修正与归一化]]。

### 支持失配的能量损失

详见[[12_光线追踪/ReSTIR支持域与归一化#支持失配的能量损失]]。

### 支持分区归一化

详见[[12_光线追踪/ReSTIR支持域与归一化#支持分区归一化]]。

### 连续目标权重与来源身份

详见[[12_光线追踪/ReSTIR支持域与归一化#连续目标权重与来源身份]]。

### 两遍合并实现

详见[[12_光线追踪/ReSTIR支持域与归一化#两遍合并实现]]。

### 递归合并的成立条件

详见[[12_光线追踪/ReSTIR支持域与归一化#递归合并的成立条件]]。

### 自适应取舍的偏差

详见[[12_光线追踪/ReSTIR支持域与归一化#自适应取舍的偏差]]。

### 历史支持与场景版本

详见[[12_光线追踪/ReSTIR支持域与归一化#历史支持与场景版本]]。

## 一帧的时空复用

合并的计算、支持和递归条件确定以后，下一步是把它们接到一帧的数据流。下面采用一轮时域加一轮空间的完整数据流：当前候选写入A，时域结果写入B，空间结果写入C，最终着色读取C，帧结束后把C保存为下一帧的历史H。每次读取的池保存光源稳定ID、平方参数u/v（也可保存能还原它们的重心坐标）、选中参数域目标值、W_param和M，并关联产生该池的表面与目标函数版本；流式更新期间另用局部S。S和W职责不同，序列化时不能混为同一个尚未归一化的值。

下面的流程图展示单帧内 A、B、C、H 四个蓄水池的读写边界，重点核对显式内存屏障冻结 B、两遍 MIS 归一化以及帧末不可变历史快照的发布顺序。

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
*Fig. 01 · 流程图：单帧内初始池 A、时域池 B、空间池 C 与历史快照 H 的流转边界、显式内存屏障及版本发布依赖。*

### 历史数据的联合寿命

历史H与评价它的前帧GBuffer、材质参数、光源表和变换组成同一份不可变版本。版本号只能识别数据，不能代替保存数据：若H仍指向前帧而光源表已被原地写成本帧，第二遍计算的源h就改变了，归一化将使用错误的支持与面积。发布历史时一起发布这些资源引用；当前调度在两遍评价结束前持续持有它们，直到最后一个读者所在队列完成才回收。

A、B、C采用分别可读写的资源版本，各阶段通过写后读依赖连接。C成为下一帧H后，其存储也不能立即作为当前新帧的C覆盖。帧环需要按实际在途读者完成条件取得可写槽位；图形与计算队列交错执行时，保存全部最后读取条件或汇合到一个完成点。场景变化先生成新版本，再决定历史来源是否可映射；整份版本无法保留时，在来源选择前按版本规则使相关历史失效，并由覆盖当前支持的新鲜候选接续估计。

### 当前候选与历史接受

像素x先从当前光源提议分布产生K个候选，按单像素重采样得到A[x]。即使历史被拒绝，这条路径也提供当前帧的估计。时域查询使用当前表面的运动向量定位H中的对应像素。教学实现采用最近像素读取并禁止线性插值池字段：光源ID与代表样本属于离散身份和参数，与可连续混合的颜色量具有不同语义。

历史接受可以写成明确的条件链：重投影坐标在图内；对应位置保存相同的稳定表面身份；前帧表面重建到当前空间后，与当前位置相差不超过场景长度阈值；法线点积高于阈值；源材质和光源参数化版本仍可重建并映射。失败任一项，B[x]=A[x]。通过时，先把历史光源ID映射到当前光源，再由表面参数重建当前光源位置，重新计算当前像素的目标值。若某历史代表的光源已删除，本帧目标置零，该候选不参与替换，但来源的M与可评价支持仍保留在第二遍归一化，避免因随机选中的单个代表失效而误删整份历史来源。整个参数化版本无法重建时，才按预先确定的版本规则拒绝该来源。相机切换使所有历史失效，物体运动则通过对象变换和运动向量跟踪对应表面。

这些条件仅用于检验表面对应关系，支持域是否一致仍受遮挡与光照范围影响（例如法线相近的两个表面之间可能隔着遮挡墙），因此通过几何接受后仍须执行前述两遍归一化。阈值以场景尺度和法线误差设定，各工程依据自身输入契约确定具体取值。

下面的机制片段先完成时域重投影坐标裁剪与最近邻有效槽位定位（屏幕坐标采用归一化 UV，`motionUv` 为当前像素指向前帧的 UV 偏移，禁止对离散表面槽位做线性插值）：

```hlsl
// @title: 时域重投影边界检查与最近邻历史槽位定位 | HLSL 机制片段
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

定位到有效历史槽位后，再从 `histSurfBuf` 读取前帧表面上下文，核对表面身份、世界位置距离阈值（米）、单位法线点积以及光源参数化版本是否全部一致：

```hlsl
// @title: 时域历史表面几何一致性与光源版本核验 | HLSL 机制片段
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

以下数例始终采用连续目标归一化。当前目标在a、b上为4、1，历史源目标在两点均为1；两源支持相同，但来源目标数值不同，第二遍仍分别评价。

历史多次复用以后，M可能远大于当前K，过时统计会压过新候选。这里明确选择一种计数限制：先令m=min(M历史,20K)，将它作为本次分配给历史来源的计数，已归一化的W历史保持不变。接收历史时使用权重目标当前(y历史)·W历史·m，第二遍归一化也用同一个m；当前池使用目标当前(y当前)·W当前·K。旧池内部流式S不作为本次输入，经过支持修正的W须直接作为归一化乘数参与合并，无法从旧S与总M反推。在共同支持的基础池中，S与M同比缩放能保持W，这只是上述处理的一种特例。

取K=2，当前池代表a、W=2；历史代表b、W=1、M=100。本像素的目标值为目标(a)=4、目标(b)=1。历史限为40以后，两项权重分别为16和40，总计数42。第二项进入时以40/56的概率替换当前代表；若随机数0.6令历史替换当前代表，则B选b，S=56，W=56/(42·1)=4/3。若登记的M限为40，候选权重却仍按100计算，历史在选择阶段会被错误放大2.5倍，第二遍分母也与之失配。

限制后的M充当重采样质量的记账量，与独立样本数含义不同。按外生规则执行的截断用于抑制旧信息支配程度，并满足[[12_光线追踪/ReSTIR支持域与归一化#递归合并的成立条件]]，样本间的相关性仍然存在。动态光源仍要采用参数映射与支持修正，样本驱动的自适应计数属于独立分析范畴。

### 空间读取与最终着色

空间阶段读取冻结的B[x]和相容邻居B[n]，重复目标重评估与池合并，输出到C[x]。假设上例B[x]保留b、M=42、W=4/3，另一个邻居B[n]保留a、M=2、W=2，则当前像素收到的权重仍是56和16，总M=44。设邻居的源目标在a、b上都为1。最终若选a，选中来源是邻居，第二遍分子为1；本地B所属表面在a的目标为4，因此分母为42×4+2×1=170，C.W=72/(4×170)=9/85。若选b，来源是本地B，分子为1、分母为44，C.W=72/44=18/11。这里总M仍登记44，实际归一化分母由各源目标加权求和给出。每个数字都来自源池的W、分配计数以及本次代表在各源表面的目标。

使用两个空间输出位置演示原地写回的问题：像素0先把像素1合入自己，像素1随后又读取更新后的像素0，就会间接拿回自己的候选。反过来执行则是另一个结果，单轮采样模型已经改变。因此B在整个空间调度中只读，C只写；多轮空间传播每轮交换两份缓冲，并按轮数记录额外相关性。GPU端在阶段之间须通过显式内存屏障建立写后读可见性，确保前一调度写入对后续读取可见。

最终在当前表面重建选中的光源点，计算完整BRDF、几何项、辐射和当前可见性，再乘C.W。只有代表样本发阴影射线时，未遮挡目标负责选择、当前可见性负责最终贡献，两者职责明确。若墙在这一帧移到光源前，继续使用历史可见值1就会输出亮光；重新追踪得到0才会形成当前阴影。历史可见性缓存是额外质量取舍，需要另设年龄和距离限制。

最终着色阶段先把空间池 `C` 中的样本按当前光源表重建为世界坐标与有效几何因子（坐标单位为米，先拦截背面与零距离退化样本，避免发射无效阴影射线）：

```hlsl
// @title: 重建最终选中光源样本并校验两端朝向几何项 | HLSL 机制片段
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

几何朝向校验通过后，再发射单条受 `rayOriginBiasMeters` 约束的有界阴影射线，并将线性 BRDF、出射辐亮度与参数域乘数 `spatialC.W` 相乘（输出为线性 HDR 辐亮度）：

```hlsl
// @title: 发射有界阴影射线并输出最终直接光贡献 | HLSL 机制片段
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

设前帧表面只能接收a，历史H的支持是{a}；当前表面转向后可以接收a和新加入的b。本帧A均匀采样{a,b}，K=1、W=2，H始终选a、W=1，本次分配给两源的m都为1。取当前目标在a、b上均为1，历史目标在a为1、b为0。

如果A选a，两项流式权重为2和1。最终样本只能是a，第二遍分母为2、来源分子均为1，所以B.W=3/2。如果A选b，权重仍是2和1：以2/3选b，分母为1，W=3；以1/3选a，分母为2，W=3/2。合并两种等概率的A结果，B在a上的加权质量为1，在b上的加权质量也为1。因此B登记当前支持{a,b}与当前h后直接进入空间阶段，以当前表面上下文替换历史支持{a}。

空间邻居若仍只支持a，就再次执行相同的源目标评价和分配，不会把缺失的b算进它的分母。帧末C保存当前表面上下文。下一帧删除a时，代表恰好为a的池产生零选择权重，但它的调度计数和旧支持上下文保留；本帧新鲜池覆盖仍存在的b。把“本次选到已删除光”改成“删除整个来源”，会形成前述样本驱动的接受，不能再用这条递归推导。

## 可见性与成本

每个候选都发阴影射线，成本随候选数增加。先按未遮挡贡献重采样、只对最后代表发射线，可以把昂贵的可见性查询集中到少数样本。运动遮挡物出现时，重新求可见性仍有必要；直接沿用历史遮挡会使阴影滞后。

ReSTIR 额外保存池数据，执行重投影、邻域读取与目标重评估。复杂 BRDF 或大量邻居会让这些成本超过节省的射线工作。比较时分别记录候选生成、时域、空间、最终阴影和命中着色，使用未降噪结果检查估计均值，再检查降噪后的稳定性。

## 实现与验证

基础标量检查见 [retained_review/restir/check.py](../examples/retained_review/restir/check.py)，运行 `python -B 知识库/examples/retained_review/restir/check.py`。它保留共同支持且按总M归一化的基线计算，包括空间乘数9/22、支持失配的期望和保守回退。本文连续h路线的空间数例按来源分子与加权分母得到9/85，不能用基线空间结果代替。缓冲顺序和表面接受按正文的数据流推演，尚未执行图像级GPU实现。

[CPU参考程序](../examples/revision_09_15/reference.py)保留 `ris_estimate` 和 `merge_weight` 的独立标量实现。运行 `python 知识库/examples/revision_09_15/test_reference.py`，2026-10-22 的 14 项检查通过，其中四项覆盖离散域期望、全零池、合并权重和目标改变。有限域测试穷举提议组合与最终选择概率，不以随机碰巧接近均值作为通过依据。

[支持修正参考](../examples/mechanism_chain/restir/reference.py)实际枚举来源、选择概率和最终乘数；`python -B 知识库/examples/mechanism_chain/restir/test_reference.py`的10项检查覆盖支持缺失、零候选源、不同M、来源分子与面积/参数测度转换。它既复现朴素估计的1.5，也验证两种归一化恢复2。完整图像管线的GPU运行、捕获与计时尚未执行；这些运行状态与正文的完整计算规则分别记录。

## 相关主题

- [[01_数学与采样/Monte Carlo采样]]
- [[12_光线追踪/实时光追采样]]
- [[12_光线追踪/光追降噪]]

## 参考资料

- Bitterli 等，[Spatiotemporal Reservoir Resampling](https://research.nvidia.com/labs/rtr/publication/bitterli2020spatiotemporal/)，SIGGRAPH 2020：直接光候选和时空复用的原始研究；性能数字属于论文场景，不移作本库测试结果。
- NVIDIA，[RTXDI Reservoir.hlsli](https://github.com/NVIDIA-RTX/RTXDI-Library/blob/main/Include/Rtxdi/DI/Reservoir.hlsli)，`RTXDI_DIReservoir`、`RTXDI_CombineDIReservoirs`、`RTXDI_FinalizeResampling`：2026-10-22 核对字段与合并、归一化职责；可变分支仅作核对入口，本文代码为独立推导的算法伪代码。

- [原论文补充材料](https://benedikt-bitterli.me/restir/bitterli20restir-supplemental.pdf)，第1节与Algorithm 1：来源目标、可见性与两遍MIS归一化；2026-10-23核读。
- [RTXDI SpatialResampling.hlsli](https://github.com/NVIDIA-RTX/RTXDI-Library/blob/main/Include/Rtxdi/DI/SpatialResampling.hlsli)，`RTXDI_DISpatialResampling`的来源记录与第二遍目标重评估；2026-10-23核读可变分支，实际接入锁定提交与修正模式。

- Lin 等，[Generalized Resampled Importance Sampling](https://cwyman.org/papers/sig22_foundationsOfReSTIR.pdf)，SIGGRAPH 2022，第4.2—4.3节、公式8与16—18，第4.4—5节：贡献乘数、相关输入、分区条件与收敛的区别；2026-10-23核读。本文外生调度和动态直接光的递归说明是这些条件下的具体构造。
