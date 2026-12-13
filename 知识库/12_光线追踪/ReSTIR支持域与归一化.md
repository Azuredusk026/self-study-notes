# ReSTIR支持域与归一化

跨表面合并时，邻域与历史蓄水池常照不到当前像素的光源，直接按总计数 M 归一化会让画面偏暗。按外生支持集执行两遍重评估与连续目标权重分配，才能维持无偏贡献乘数 W。

## 支持域修正与归一化

下文源池 $j$ 保存代表 $Y_j$、乘数 $W_j$、计数 $M_j$ 及源表面；当前目标为非负函数 `targetCurrent`，当前完整贡献为 $f$，所有量采用同一光样本测度。单像素 RIS、面积到参数测度转换和 A/B/C/H 帧调度见[[12_光线追踪/ReSTIR]]。

### 支持失配的能量损失

几何相容仅保证表面局部属性接近，各源的采样支持域仍可能存在差异。一个表面的法线把光源b放在背面，它生成的池就可能永远没有b；另一个表面却能受到b照明。用光域a、b在当前像素各贡献1作反例：当前池均匀提议两点，K=1；源池只支持a。两池按总计数2合并，期望相当于把积分2和积分1平均，得到1.5。多加邻居只会增加这类不完整估计的份数，无法补回b。

下面先给支持分区形式，再给用连续目标值分配的MIS形式。两者都保留“在当前表面选择代表，再到源表面重新评价这个代表”的两遍结构；区别在最后如何分配各源的归一化份额。

### 支持分区归一化

设源池j的有效支持为Sj，已保存的Wj满足：对任意函数g，`E[g(Yj)*Wj]=积分_Sj g(y)dy`。该恒等式直接刻画Wj作为源支持上贡献乘数的性质，推导过程只依赖该期望关系，省去求解蓄水池最终选样精确密度的步骤。[[12_光线追踪/ReSTIR#单像素的重要性重采样]]证明初始RIS满足这条关系；后续池要通过同样正确的归一化继续维护它。

在当前像素用`aj=Mj*Wj*目标当前(Yj)`选择代表Y，累加S。定义选中位置被多少源覆盖：

$$D(Y)=\sum_j M_j\,1[Y\in S_j].$$

最后把总M换成D(Y)，得到：

$$W=\frac{S}{\hat p_x(Y)D(Y)}.$$

条件在输入源池上，对选择过程取期望，选中源j的概率为aj/S，故估计期望先变成`sum_j f(Yj)*Mj*Wj/D(Yj)`。再对各源池取期望，就得到：

$$\int f(y)\frac{\sum_jM_j1[y\in S_j]}{D(y)}dy=\int f(y)dy.$$

这要求以下两项前提同时成立：

- **当前支持完整覆盖**：当前贡献非零的位置至少由一个源覆盖。每像素的新鲜池采用覆盖全部有效光源的提议，因此即使历史漏掉某盏光，当前池仍为它提供支持。若当前提议本身没有这盏光，归一化无法凭空产生候选。
- **保留所有已接受源记录**：支持修正要求保留所有已接受源的M和支持评价信息；某源本轮全部候选权重为零且无代表样本时，其有效支持域仍可能非空，仍须完整保留该源记录。

上述两光反例中，当前支持为{a,b}、源支持为{a}，两池M均为1。于是D(a)=2、D(b)=1。假设这次当前池保留b、W=2，源池保留a、W=2，流式权重为2和2：选b时最终W=4，选a时W=2，条件均值为3。该条件均值针对单一固定候选组合算出，允许偏离真实积分；把两个均匀初始候选的四种组合全部列出，条件均值依次为2、1、3、2，总期望恰好为2。朴素总M归一化对应2、1、2、1，期望为1.5。

支持不能从保留下来的光样本倒推。评价`Y属于Sj`时，要取得源表面位置、几何/着色法线、材质参数和当时采用的光源集合，按源的目标函数重新评价Y。如果源在重采样前把遮挡样本清零，还要在该源表面检查可见性；只看BRDF为正会把实际被删除的候选误当成可生成，D便偏大，图像变暗。

下面的机制片段先定义单个来源表面对指定参数样本 `(lightId, uv)` 的支持域判定接口（统一采用参数测度，若源池在采样阶段清零了遮挡样本，则需在源表面同步复核可见性）：

```hlsl
// @title: 判定选中光样本是否落在源表面有效支持域内 | HLSL 机制片段
bool IsInSourceSupport(SurfaceCtx srcSurf, uint lightId, float2 uv, bool srcUsesVisibility)
{
    // 源表面参数域目标值为零即代表该光处于背面或零贡献区
    float srcTarget = EvalTargetParam(srcSurf, lightId, uv);
    if (srcTarget <= 0.0f)
        return false;

    if (srcUsesVisibility)
        return TraceSourceVisibility(srcSurf, lightId, uv) > 0.5f;

    return true;
}
```

支持判定就绪后，支持分区归一化遍历冻结的 `acceptedCount` 来源数组累加支持计数 `supportM`，并在分母退化时回退到本地新鲜池 `sources[0].pool`：

```hlsl
// @title: 基于支持覆盖计数 D(Y) 的分区归一化与退化回退 | HLSL 机制片段
Reservoir FinalizePartitionNormalization(Reservoir merged, SourceEntry sources[MAX_SRC],
                                         uint acceptedCount, SurfaceCtx curSurf,
                                         bool srcUsesVisibility)
{
    if (!HasValidSample(merged)) {
        merged.W = 0.0f;
        return merged;
    }
    uint supportM = 0u;
    for (uint j = 0u; j < acceptedCount; ++j) {
        if (IsInSourceSupport(sources[j].surf, merged.lightId, merged.uv, srcUsesVisibility))
            supportM += sources[j].effectiveM;
    }
    float curTarget = EvalTargetParam(curSurf, merged.lightId, merged.uv);
    float denom = curTarget * (float)supportM;
    if (supportM == 0u || denom <= 0.0f || !isfinite(merged.weightSum / denom))
        return sources[0].pool; // 契约异常时回退到当前新鲜池
    merged.W = merged.weightSum / denom;
    return merged;
}
```

### 连续目标权重与来源身份

支持只判断零与非零。源目标非常接近零但仍为正时，它偶尔产生的样本可能携带很大W，二值支持仍允许它与主要来源获得相同份额，方差可能很大。可以给每个源选取非负函数hj(y)，在Sj内为正、域外为零，再让各源份额相加为1。

一个实际选择是hj(y)取该源表面的重采样目标；若源阶段删除遮挡样本，就采用目标乘相同规则的可见性。记最终代表由源s贡献，连续权重归一化为：

$$W=\frac{S}{\hat p_x(Y)}\frac{h_s(Y)}{\sum_jM_jh_j(Y)}.$$

分子必须使用真正被选中的来源s；每次池替换代表时，同时保存来源索引。流式选择仍用`Mj*Wj*目标当前`，连续权重只在最终选择后计算。对选择过程取期望再应用源池关系，各源积分的系数为`Mj*hj(y)/sum_k Mk*hk(y)`，求和为1，因此同样恢复积分。取hj为支持指示函数就退化成上一节公式。

具体地，若a处当前h0=1、邻居h1=4，两池M均为1，分母为5：同一个光a由当前池选出时分子是1，由邻居选出时分子是4，二者得到不同贡献乘数。把分子写死为当前目标，就会丢掉来源身份，前述相加为1的关系也随之失效。这种按候选来源分摊的权重充当多源归一化分配函数，与蓄水池的精确选样密度属于不同概念。

原论文补充材料的Algorithm 1展开了第二遍源表面评价；RTXDI的`RTXDI_DISpatialResampling`保存选中邻居索引，再累加源目标乘源M，最后以选中源目标作为分子调用归一化。源码提供不同偏差修正模式，不能把所有模式笼统叫作同一个无偏实现。有限域参考按上述公式枚举选择过程。

### 两遍合并实现

本页采用连续目标权重作为时空复用的计算路线，二值支持形式用于解释和诊断。以下伪代码把两者用同一函数h表达。`accepted`由表面对应、版本和邻域规则先确定，两遍使用完全相同的源集合；每项保留池、源表面和源目标评价上下文。`targetCurrent`与h均采用同一光样本测度。

```text
// @title: 连续目标权重两遍合并主流程 | 算法伪代码
S = 0; selected = invalid; selectedSource = invalid
for j in accepted:
    if reservoir[j].hasSample:
        a = targetCurrent(Yj) * Wj * Mj
        S += a
        if a > 0 and random01() * S < a:
            selected = Yj
            selectedSource = j
if selected is valid:
    denominator = 0
    for j in accepted:
        denominator += Mj * h(sourceSurface[j], selected)
    numerator = h(sourceSurface[selectedSource], selected)
    W = S * numerator / (targetCurrent(selected) * denominator)
    M = sum(Mj for j in accepted)
else:
    W = 0; M = sum(Mj for j in accepted)
```

源目标和支持约定正确时，选中源自身应贡献正分母。若分母为零、数值非有限或选中来源无法复原，本次复用发生契约错误：记录诊断，使用仍完整保留的当前新鲜池；分母检查失败时保留当前池的有效估计，并修复来源目标与支持记录。

下面的机制片段先执行第一遍流式选样（`sources[0]` 固定为当前像素的新鲜候选池，统一采用参数测度与外生计数 `effectiveM`，输出保留了 `selectedSource` 的未归一化蓄水池）：

```hlsl
// @title: 两遍合并第一遍——当前表面流式选样与来源记录 | HLSL 机制片段
struct SourceEntry {
    Reservoir  pool;       // 已归一化的源池（含 lightId, uv, W, M）
    SurfaceCtx surf;       // 源表面几何、材质与版本上下文
    uint       effectiveM; // 外生调度分配的计数 m_j
};

Reservoir SelectMergedSamplePass1(SourceEntry sources[MAX_SRC], uint acceptedCount,
                                  SurfaceCtx curSurf, inout uint rngState)
{
    Reservoir outPool = EmptyReservoir();
    for (uint i = 0u; i < acceptedCount; ++i) {
        outPool.M += sources[i].effectiveM;
        if (!HasValidSample(sources[i].pool)) continue;
        float targetCur = EvalTargetParam(curSurf, sources[i].pool.lightId, sources[i].pool.uv);
        float a = targetCur * sources[i].pool.W * (float)sources[i].effectiveM;
        outPool.weightSum += a;
        if (a > 0.0f && NextRand01(rngState) * outPool.weightSum < a) {
            outPool.lightId = sources[i].pool.lightId;
            outPool.uv = sources[i].pool.uv;
            outPool.selectedSource = (int)i;
        }
    }
    return outPool;
}
```

拿到唯一最终代表与 `selectedSource` 后，第二遍遍历完全相同的 `acceptedCount` 列表在各源表面重新评价 $h_j(Y)$，并在分母退化时安全回退到本地新鲜池 `sources[0].pool`：

```hlsl
// @title: 两遍合并第二遍——源表面重评估与 MIS 乘数归一化 | HLSL 机制片段
Reservoir MergeTwoPassMIS(SourceEntry sources[MAX_SRC], uint acceptedCount,
                          SurfaceCtx curSurf, inout uint rngState)
{
    Reservoir outPool = SelectMergedSamplePass1(sources, acceptedCount, curSurf, rngState);
    if (!HasValidSample(outPool)) { outPool.W = 0.0f; return outPool; }

    float denom = 0.0f, numer = 0.0f;
    for (uint j = 0u; j < acceptedCount; ++j) {
        float h = EvalSourceTargetH(sources[j].surf, outPool.lightId, outPool.uv);
        denom += (float)sources[j].effectiveM * h;
        if ((int)j == outPool.selectedSource) numer = h;
    }
    float curTarget = EvalTargetParam(curSurf, outPool.lightId, outPool.uv);
    float w = (outPool.weightSum * numer) / (curTarget * denom);
    if (!(denom > 0.0f && curTarget > 0.0f && isfinite(w)))
        return sources[0].pool; // 契约异常时回退到当前新鲜池
    outPool.W = w;
    return outPool;
}
```

### 递归合并的成立条件

合并结果下一帧还会被当作输入，所以证明需覆盖整个跨帧迭代过程。需要维护的量是：对输出表面的支持域Sx和任意可积函数g，`E[g(Y)*W]=积分_Sx g`。这里的期望对此前所有候选生成和池替换的随机性共同求平均，涵盖历史样本自身的随机分布，区别于固定已实现历史样本后的条件期望。下一帧即使改了光照，仍能把新的贡献函数放进g。

本页用B表示时域输出、C表示空间输出，K为当前像素的候选预算。采用以下可实现的调度规则。场景、材质、光源版本和表面对应关系由本帧几何确定；邻居地址采用固定模板，或由独立于所有候选与替换随机数的地址随机流产生。历史是否接受只读取这些几何与版本数据。每个池的M即使没有代表也照常累计，历史权重采用`m=min(M,20K)`，K由预先设置的预算确定。M、接受集合和源目标h均只依赖外生几何与版本状态，与选中光源、亮度、W及随机阴影结果解耦。渲染采样结果若反过来控制后续候选预算或来源选择，就需要另作条件分析。

把这些场景和调度数据合称G，并先固定G。池本身仍是随机的：一个源可能选a，也可能选b，两个源甚至可能来自同一个祖先。对固定G，每一项来源及m已确定，函数`c_j(y)=m_j*h_j(y)/sum_k(m_k*h_k(y))`也确定。由源池关系，对任意g有：

$$E[g(Y)W\mid G]=\sum_j\int_{S_j\cap S_x}g(y)c_j(y)\,dy=\int_{S_x}g(y)\,dy.$$

下面的流程图展示外生调度状态 $G$ 在两遍合并中的约束边界：重点观察 $G$ 如何冻结同一份接受来源集合与 $m_j$，以及当前新鲜池 $A$ 必须先提供完整支持覆盖 $S_x$。

```mermaid
flowchart TD
    G["外生调度状态 G\n(几何 / 光源版本 / 独立地址流 / m=min(M,20K))"]
    Fresh["当前新鲜池 A\n(完整覆盖当前支持 Sx)"]
    Hist["已接受来源池\n(历史 H 或冻结空间池 B)"]
    P1["第一遍: 当前表面流式选样\n(按 a_j = targetCurrent x W_j x m_j 选出 Y 与来源 s)"]
    P2["第二遍: 各源表面重评估 h_j(Y)\n(按相同外生来源集合计算分母与分子 h_s)"]
    Norm["输出贡献乘数 W\n(维护条件期望等于 Sx 积分)"]
    Next["登记当前支持 Sx 与上下文\n(进入下一阶段或帧末历史)"]

    G -->|"确定接受集合与 m_j"| P1
    G -->|"冻结同一来源集合"| P2
    Fresh --> P1
    Hist --> P1
    P1 --> P2
    P2 --> Norm
    Norm --> Next
```
*Fig. 01 · 流程图：外生调度 G 冻结来源集合后，经第一遍当前表面流式选样与第二遍各源表面重评估维护无偏乘数 W。*

等号先消去本次替换的选择概率，再逐项使用源池的条件估计关系；求和的线性性对各源相关性保持兼容。每帧的当前新鲜池覆盖Sx，保证Sx上各来源份额之和为1。初始池满足这个关系，因此时域输出、空间输出和下一帧历史可以依次归纳。再次平均独立的调度随机性G，结论仍成立。上述推导固定的对象是外生调度G，历史采样内容仍保持随机变量身份；若将某次已实现的历史内容当作已知常量代入，原有的无偏期望关系即告失效。

这也说明中间池应如何登记支持。B或C的支持是它所属表面的当前目标为正的区域，因为本地新鲜候选提供完整覆盖，合并又只选择当前目标为正的样本。它保存当前表面和当前目标版本即可充当下一阶段的h上下文，避免递归存储历代祖先表面。若删除本地新鲜候选，输出支持可能只是来源支持的并集与当前目标的交集，此时仅登记当前表面就可能高估支持，下一轮归一化会变暗。

例如两个像素的空间池都沿用同一个历史代表，这两个输入显然相关。只要各自的贡献乘数仍满足上述关系，把它们一起合并仍保持期望；但它们没有提供两份独立信息，M增长也不能保证噪声按独立样本数下降。GRIS区分无偏贡献乘数与渐近收敛条件，本页的有限次递归证明聚焦于有限步无偏性，未推导无限帧收敛速度。[GRIS原论文](https://cwyman.org/papers/sig22_foundationsOfReSTIR.pdf)第4.2—4.3节给出贡献乘数和分区条件，第4.4—5节另行讨论方差与收敛。

### 自适应取舍的偏差

来源集合与计数一旦依据代表样本改变，上面的固定分区函数就可能失效。取两个光a、b，贡献分别为1和3，当前池和历史池各有一个均匀候选，乘数均为2、目标处处为1。若历史选a就令m=1，选b就令m=3，当前池始终m=1。给定历史选a，本次估计对当前候选和替换取期望为`(4+2)/2=3`；历史选b时为`(4+3*6)/4=5.5`。两种历史各占一半，最终均值4.25，超过真实积分4。

将同一个m同时用于选择和归一化，仍不能消除这项偏差，因为m已经由被重用的随机样本决定。若只接受选中b的历史，选中a时直接使用当前池，均值又会成为`(4+5)/2=4.5`。亮度驱动的邻居挑选、基于随机阴影命中的历史拒绝，具有同样需要重新分析的接口。

一条便宜的工程变体可以继续采用总M归一化、历史可见性缓存或亮度截断，但各项误差要能单独解释：总M会把不支持当前光源的来源也算入分母；过时可见性改变最终被积函数；亮度截断删去尾部贡献；样本驱动的接受改变来源分布。最终重新追踪一条阴影射线只能修正当前可见性，无法补回其他三种偏差。需要保持本文递归关系时，使用前述外生调度、完整当前支持和两遍归一化；采用自适应调度时，必须针对实际选择分布重新构造贡献分配函数，单靠调整M无法修正由此引入的偏差。

下表对比四种多源归一化及工程变体的公式、无偏前提与主要误差来源：

| 方案 | 归一化规则 | 成立前提 | 偏差或方差表现 |
| --- | --- | --- | --- |
| 朴素总 $M$ 归一化 | $W = S / (\hat p_x(Y)\sum M_j)$ | 所有已接受来源具有相同支持域 | 支持失配时分母偏大，局部画面偏暗 |
| 支持分区归一化 | $W = S / (\hat p_x(Y)\sum M_j 1[Y \in S_j])$ | 外生调度 + 当前池覆盖完整 $S_x$ | 无偏，但极低目标来源偶尔带入高 $W$ 尖峰 |
| 连续目标 MIS 归一化 | $W = \frac{S}{\hat p_x(Y)} \frac{h_s(Y)}{\sum M_j h_j(Y)}$ | 同上，且分子严格使用选中来源 $s$ | 保持无偏，同时按源目标平滑分配权重降噪 |
| 样本驱动 / 截断变体 | 按代表亮度改 $m$、筛来源或截断大 $W$ | 须针对实际选择分布重构分配函数 | 破坏固定分区和为 1 的条件，引入偏亮或能量截断误差 |

下面的机制片段用于输出归一化诊断视图，把朴素总 $M$ 归一化与连续 MIS 归一化的比值偏差、异常高权重尖峰以及契约回退事件映射为屏幕 RGB 伪彩色（输入乘数均位于统一参数测度，`spikeThreshold` 为工程设定的高权重警戒阈值）：

```hlsl
// @title: 支持失配与高权重尖峰诊断伪彩色编码 | HLSL 机制片段
float3 EncodeNormalizationDiagnostic(float wNaive, float wMis,
                                     bool fallbackTriggered, float spikeThreshold)
{
    if (fallbackTriggered)
        return float3(1.0f, 0.0f, 1.0f); // 品红：第二遍分母退化或契约异常回退

    if (wMis <= 0.0f && wNaive <= 0.0f)
        return float3(0.05f, 0.05f, 0.08f); // 深灰：空样本像素

    if (wMis > spikeThreshold)
        return float3(1.0f, 0.85f, 0.0f); // 明黄：低目标源引发的高 W 尖峰

    // 对比朴素总 M 与 MIS 的相对能量缩放：比值偏离 1 表示支持域失配
    float ratio = (wMis > 1e-6f) ? (wNaive / wMis) : 0.0f;
    float darkenErr = saturate(1.0f - ratio);       // 支持失配导致的偏暗幅度
    float brightenErr = saturate((ratio - 1.0f) * 0.5f); // 异常偏亮幅度
    return float3(brightenErr, 1.0f - max(darkenErr, brightenErr), darkenErr);
}
```

### 历史支持与场景版本

历史池还要能评价历史支持。工程保存前帧GBuffer、材质/光源采样版本和所需变换；源目标在前帧定义，当前目标在本帧定义，两者分别求值。可见性若参与源h，需要前帧可查询的几何状态或与之匹配的可见性证据，用当前墙体替代旧墙体会改变可见性集合并导致支持域失配。只在最终着色查询可见性、重采样阶段保留遮挡候选，可免除历史可见性几何的保存开销，背面和材质目标的零值则仍由两遍归一化修正。

动态面光源按[[12_光线追踪/ReSTIR#面积测度与参数测度的交接]]统一的“稳定光ID、平方参数u/v”测度表示样本，当前贡献含当前面积雅可比，历史乘数已在初始写池时转换为W_param，源支持按当时的光几何和面积评价。若接口输入仍是世界面积域的W_area，先按源面积转换再合并；整份光ID版本重新分配或参数化整体改变时，旧样本已无法唯一映射，按版本规则重建该段历史；单个光删除仍采用[[12_光线追踪/ReSTIR#面积测度与参数测度的交接]]中的目标置零与保留来源规则。新增光源由当前新鲜池覆盖，旧池在新增光域上的h为零，仅在其余光域继续参与贡献，使得动态场景可在异质支持域下正常运行。

下面的最小参考实现先定义跨帧光源版本头与参数化纪元检查接口（纪元号 `prevParamEpoch != curParamEpoch` 时整份历史参数化规则失效，按版本规则拒绝该来源）：

```hlsl
// @title: 光源参数化纪元版本校验与重映射状态定义 | HLSL 机制片段
static const uint INVALID_LIGHT_ID = 0xFFFFFFFFu;

struct LightVersionHeader {
    uint prevParamEpoch;  // 前帧光源参数化纪元号
    uint curParamEpoch;   // 当前帧光源参数化纪元号
    uint prevLightCount;  // 前帧光源表长度
    uint curLightCount;   // 当前帧光源表长度
};

enum HistoryRemapStatus { REMAP_OK = 0, REMAP_LIGHT_DELETED = 1, REMAP_EPOCH_INVALID = 2 };

bool IsLightEpochCompatible(LightVersionHeader hdr)
{
    return (hdr.prevParamEpoch == hdr.curParamEpoch);
}
```

纪元号一致后，再通过映射表 `prevToCurIdTable` 将前帧光源索引转换为当前光源 ID；遇到单灯删除或越界时返回 `REMAP_LIGHT_DELETED`，上层仅将该样本本帧目标置零并保留来源计数与历史支持：

```hlsl
// @title: 跨帧单灯稳定 ID 重映射与删除分流 | HLSL 机制片段
HistoryRemapStatus RemapHistoryLightId(LightVersionHeader hdr,
                                       StructuredBuffer<uint> prevToCurIdTable,
                                       uint prevLightId,
                                       out uint curLightId)
{
    curLightId = INVALID_LIGHT_ID;
    if (!IsLightEpochCompatible(hdr))
        return REMAP_EPOCH_INVALID; // 参数化整体失效，按版本规则拒绝该来源
    if (prevLightId >= hdr.prevLightCount)
        return REMAP_LIGHT_DELETED;

    uint mapped = prevToCurIdTable[prevLightId];
    if (mapped == INVALID_LIGHT_ID || mapped >= hdr.curLightCount)
        return REMAP_LIGHT_DELETED; // 单灯删除：本帧目标置零，仍保留来源 M 与历史 h

    curLightId = mapped;
    return REMAP_OK;
}
```

## 实现与验证

运行`python -B 知识库/examples/mechanism_chain/restir/test_reference.py`，10项有限域检查覆盖支持失配、零候选来源、不同计数、来源分子和面积到参数测度转换。共同支持基线另见[[12_光线追踪/ReSTIR#实现与验证]]；本页递归条件通过符号推导与反例核对，完整图像级GPU实现、方差收敛和性能尚未运行。

## 相关主题

- [[12_光线追踪/ReSTIR]]

## 参考资料

完整来源与本机实验入口见[[12_光线追踪/ReSTIR#参考资料]]。
