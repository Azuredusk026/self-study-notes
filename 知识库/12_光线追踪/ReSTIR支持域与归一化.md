# ReSTIR支持域与归一化

*[[00_知识库说明/知识地图#实时光线追踪|实时光线追踪专题]]　·　入门读 [[12_光线追踪/光线求交与BVH|光线求交与包围体层次结构]]*

墙面转过一个拐角，两侧各有一盏灯。当前像素能收到两盏灯的光，邻居的法线却让其中一盏落到了背面。把邻居加入 [[12_光线追踪/ReSTIR|ReSTIR]] 后，画面为什么反而变暗？

一个来源有机会产生的全部有效样本构成它的**支持域**。某次碰巧没抽中一盏灯，和无论抽多少次都抽不到它，需要不同的处理。归一化要看每个来源能覆盖哪些位置。

顺着这个差别往下推，几处关键判断值得逐个核一遍：

1. **谁的分母里该算上谁**：两盏灯各贡献 1，当前池均匀选一盏、邻居池只能选 a，按总计数平均只得 1.5。缺的那半份 b，来自分母里一次根本不可能抽到 b 的尝试。
2. **支持域能不能从留下的样本倒推**：只看 BRDF 是否为正，会把实际被删掉的遮挡候选误当成“能生成”，$D$ 偏大，画面就偏暗；判定必须在源表面上重新评价。
3. **分子该用哪个来源的目标值**：同一个光 a，当前池 $h_0=1$、邻居 $h_1=4$，由不同来源选出时分子分别是 1 和 4。写死成当前目标就丢掉了来源身份，各源份额相加为 1 的关系随之失效。
4. **计数能不能按亮度临时改**：历史选 a 就令 $m=1$、选 b 就令 $m=3$，两类历史各占一半时均值变成 4.25，超过真实积分 4——固定分区函数一旦被样本驱动，无偏性就没了。

## 支持域修正与归一化

下文源池 $j$ 保存代表 $Y_j$、乘数 $W_j$、计数 $M_j$ 及源表面。当前目标为非负函数 `targetCurrent`，当前完整贡献为 $f$，所有量采用同一光样本测度。单像素 RIS、面积到参数测度转换和 A/B/C/H 帧调度见[[12_光线追踪/ReSTIR|ReSTIR]]。

### 支持失配的能量损失

设灯 a 和 b 在当前像素各贡献 1。当前池均匀选一盏，邻居池只能选 a，两池各有一个候选。按总计数平均，相当于把完整估计的期望 2 和只包含 a 的期望 1 平均，得到 1.5。缺少的半份 b 来自分母里那次根本不可能选到 b 的尝试。

把当前池抽到的灯固定下来，就能逐行检查[参考实现](../examples/mechanism_chain/restir/reference.py)的 `merge_outcomes`。输入元组依次装灯名、乘数、候选数。当前池在两盏灯中均匀抽一次，乘数为 2。邻居必选 a，乘数为 1。当前目标对两盏灯都取 1，选来源时的权重恒为 2 和 1。

```text
当前抽 a（1/2） → 选谁都输出 a → 分母 2 → 写 3/2
当前抽 b（1/2） → 选当前 2/3   → 分母 1 → 写 3
                 → 选邻居 1/3   → 分母 2 → 写 3/2
```

第二条分支选中 b 时，邻居无法产生它。第三条分支选中 a 时，即使当前池这次恰巧存了 b，它仍有能力产生 a，分母要算上当前池。于是第二种输入的条件均值为 `2/3×3 + 1/3×1.5 = 2.5`，与第一种输入的 1.5 等权平均才得到 2。代码里 `h[y] > 0` 查的是来源对所选灯的目标值。这里特意让目标为正的位置与实际能抽到的位置一致。

因此，选出代表以后还要反过来问每个来源能否产生它。先按能与不能分组，再把这种二值判断推广为连续权重。

### 支持分区归一化

把“能与不能”写成集合语言就能得到通用公式。设来源 $j$ 可以产生的样本组成集合 $S_j$。要用一个代表 $Y_j$ 代替整个来源，乘数 $W_j$ 需要保证对任意可积函数 $g$ 都有

$$
\mathbb E[g(Y_j)W_j]=\int_{S_j}g(y)\,dy.
$$

两盏灯的例子里，当前池有一半机会选中 a。只看 a 的贡献时，选中它就乘 2，平均得到一整份 a。邻居必选 a，乘 1 就够了。这个关系让我们可以直接计算代表样本的平均贡献，省去求最终选样密度的步骤。[[12_光线追踪/ReSTIR#单像素的重要性重采样|ReSTIR · 单像素的重要性重采样]] 解释初始池为什么满足这个关系。合并后的池也要继续满足它。

在当前像素按 `aj=Mj*Wj*目标当前(Yj)` 选择代表 Y，累加权重和 S。把所有能覆盖 Y 的来源计数相加，记为 D(Y)。

$$D(Y)=\sum_j M_j\,1[Y\in S_j].$$

用 D(Y) 代替总候选数 M，得到修正后的乘数。

$$W=\frac{S}{\hat p_x(Y)D(Y)}.$$

先固定各来源的计数和支持域，假定当前目标在贡献非零处为正。对一组已有代表，若 $S>0$，来源 j 被选中的概率为 $a_j/S$。把概率、贡献和乘数相乘，每个正权重来源对条件均值贡献一项

$$
\frac{a_j}{S}f(Y_j)\frac{S}{\hat p_x(Y_j)D(Y_j)}
=\frac{M_j W_j f(Y_j)}{D(Y_j)}.
$$

若所有权重都为零，这轮输出零。再让各个来源重新抽样。取 $g(y)=f(y)/D(y)$，只在 $D(y)>0$ 的位置计算，其他位置令 g 为零。只要在上述固定条件下各来源仍满足前面的期望关系，第 j 项的均值就是 $M_j\int_{S_j}g(y)\,dy$。把各项积分放到同一片区域，位置 y 上的系数恰好是能覆盖它的来源计数之和。

$$\int f(y)\frac{\sum_jM_j1[y\in S_j]}{D(y)}dy=\int f(y)dy.$$

这要求以下两项前提同时成立。

- **当前支持完整覆盖**　当前贡献非零的位置至少由一个源覆盖。每像素的初始池采用覆盖全部有效光源的提议，因此即使历史漏掉某盏光，当前池仍为它提供支持。若当前提议本身没有这盏光，归一化无法补出缺失的候选。
- **保留所有已接受源记录**　支持修正要求保留所有已接受源的M和支持评价信息。某源本轮全部候选权重为零且无代表样本时，其有效支持域仍可能非空，仍须完整保留该源记录。

再做一次两盏灯的实验，只改变邻居生成候选的方式。刚才邻居必选 a，现在让它和当前池一样，在 a、b 中均匀抽一次。邻居仍然只有 a 的目标值为 1，b 的目标值为零，所以 `D(a)=2`，`D(b)=1`。邻居抽到 b 时，池中没有有效代表，计数仍为 1。抽到 a 时，它的乘数从 1 变成 2，用来补偿只有一半的抽中机会。

例如当前抽到 b、邻居抽到 a，两者的流式权重都是 2。选到 b 时只由当前来源覆盖，最终 W 为 4。选到 a 时有两个来源覆盖，W 为 2。这个组合下平均得到 3。把两次抽样的四种等概率组合 `(a,a)`、`(a,b)`、`(b,a)`、`(b,b)` 一起平均，条件均值依次为 2、1、3、2，总期望恢复到 2。

支持不能从保留下来的光样本倒推。评价`Y属于Sj`时，要取得源表面位置、几何/着色法线、材质参数和当时采用的光源集合，按源的目标函数重新评价Y。如果源在重采样前把遮挡样本清零，还要在该源表面检查可见性。只看BRDF为正会把实际被删除的候选误当成可生成，D便偏大，图像变暗。

下面的代码片段先定义单个来源表面对指定参数样本 `(lightId, uv)` 的支持域判定接口（统一采用参数测度，若源池在采样阶段清零了遮挡样本，则需在源表面同步复核可见性）。

*判定选中光样本是否落在源表面有效支持域内（HLSL 片段）*

```hlsl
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

支持判定就绪后，支持分区归一化遍历冻结的 `acceptedCount` 来源数组累加支持计数 `supportM`，并在分母退化时回退到当前像素的初始池 `sources[0].pool`。

*基于支持覆盖计数 D(Y) 的分区归一化与退化回退（HLSL 片段）*

```hlsl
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

支持只判断零与非零，这在离散的两灯例子里够用，连续分布里却不够。源目标非常接近零但仍为正时，它偶尔产生的样本可能携带很大W，二值支持仍允许它与主要来源获得相同份额，方差可能很大。可以给每个源选取非负函数hj(y)，在Sj内为正、域外为零，再让各源份额相加为1。

可以取来源表面的重采样目标作为 hj(y)。若来源在选择时删除了被遮挡的样本，就把相同的可见性判断乘进去。记最终代表来自 s，按下式计算连续权重。

$$W=\frac{S}{\hat p_x(Y)}\frac{h_s(Y)}{\sum_jM_jh_j(Y)}.$$

分子必须使用真正被选中的来源s。每次池替换代表时，同时保存来源索引。流式选择仍用`Mj*Wj*目标当前`，连续权重只在最终选择后计算。对选择过程取期望再应用源池关系，各源积分的系数为`Mj*hj(y)/sum_k Mk*hk(y)`，求和为1，因此同样恢复积分。取hj为支持指示函数就退化成上一节公式。

具体地，若a处当前h0=1、邻居h1=4，两池M均为1，分母为5，同一个光a由当前池选出时分子是1，由邻居选出时分子是4，二者得到不同贡献乘数。把分子写死为当前目标，就会丢掉来源身份，前述相加为1的关系也随之失效。这种按候选来源分摊的权重充当多源归一化分配函数，与蓄水池的精确选样密度属于不同概念。

原论文补充材料的Algorithm 1展开了第二遍源表面评价。RTXDI的`RTXDI_DISpatialResampling`保存选中邻居索引，再累加源目标乘源M，最后以选中源目标作为分子调用归一化。源码提供不同偏差修正模式，不能把所有模式笼统叫作同一个无偏实现。有限域参考按上述公式枚举选择过程。

### 两遍合并实现

连续权重公式里同时出现了“选谁”和“每个来源能给它多少”两件事，一次遍历无法同时知道。第一遍只需知道每个代表在当前像素的价值。第二遍才知道应该把哪个样本带回各个来源重算。伪代码中的两种归一化方式共享这两步，差别在于来源只返回支持标记，还是返回连续目标值。

*连续目标权重两遍合并主流程（伪代码）*

```text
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

选中来源在 Y 处的目标应为正，因此分母也应为正。分母为零、数值溢出或来源索引丢失时，先回退到保留的本帧初始池，再检查两遍使用的来源、计数和目标版本是否一致。

下面的代码片段先执行第一遍流式选样（`sources[0]` 固定为当前像素的本帧候选池，统一采用参数测度与外生计数 `effectiveM`，输出保留了 `selectedSource` 的未归一化蓄水池）。

*两遍合并第一遍——当前表面流式选样与来源记录（HLSL 片段）*

```hlsl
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

拿到唯一最终代表与 `selectedSource` 后，第二遍遍历完全相同的 `acceptedCount` 列表在各源表面重新评价 $h_j(Y)$，并在分母退化时安全回退到当前像素的初始池 `sources[0].pool`。

*两遍合并第二遍——源表面重评估与 MIS 乘数归一化（HLSL 片段）*

```hlsl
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

两遍合并对一帧成立还不够，历史会把同一个池子反复喂回来。下一帧还要把合并结果当作输入。要让同一套规则反复成立，对输出表面的支持域 Sx 和任意可积函数 g，都应满足 `E[g(Y)*W]=积分_Sx g`。这里的期望涵盖历次候选生成和代表替换，包括产生历史池的随机过程。下一帧光照变化时，就可以把新的贡献函数代入 g。

时域输出 B 和空间输出 C 都要反复参与合并。要沿用上面的期望关系，先确定哪些池参与、各占多少计数。预先给当前像素分配 K 个候选。每个池即使没选出代表也累计候选数 M，历史池参与合并的计数取 `m=min(M,20K)`。

用场景几何、表面对应关系、材质和光源版本判断能否接受历史，并按来源表面和版本确定目标函数 h。邻居地址可按固定模板选取。随机选邻居时，地址使用的随机数须独立于生成候选和替换代表所用的随机数。

这样，选中的灯、样本亮度、W 和随机阴影测试结果都不会改变 M、参与合并的来源集合或 h 的定义。若根据这些结果调整后续预算或挑选来源，就要重新推导这些条件下的期望。

把这些场景和调度数据合称 G。固定 G 后，每个来源分到的计数 m 已经确定，来源的份额函数 `c_j(y)=m_j*h_j(y)/sum_k(m_k*h_k(y))` 也随之确定。池里究竟选到哪盏灯仍然是随机的，两个池甚至可能沿用同一个历史样本。把来源池的期望关系代入，就能得到下面的等式。

$$E[g(Y)W\mid G]=\sum_j\int_{S_j\cap S_x}g(y)c_j(y)\,dy=\int_{S_x}g(y)\,dy.$$

图中的 G 包括几何、版本和独立选出的邻居地址。选样开始前就确定哪些来源参与、各自分到多少计数。两遍都沿用这份列表，当前池 A 则覆盖完整的 $S_x$。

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
*图 1　外生调度 G 冻结来源集合后，经第一遍当前表面流式选样与第二遍各源表面重评估维护无偏乘数 W。*

等号先消去本次替换的选择概率，再逐项使用源池的条件估计关系。求和的线性性对各源相关性保持兼容。每帧的本帧初始池覆盖Sx，保证Sx上各来源份额之和为1。初始池满足这个关系，因此时域输出、空间输出和下一帧历史可以依次归纳。再次平均独立的调度随机性G，结论仍成立。上述推导固定的对象是外生调度G，历史采样内容仍保持随机变量身份。若将某次已实现的历史内容当作已知常量代入，原有的无偏期望关系即告失效。

这也说明中间池应如何登记支持。B或C的支持是它所属表面的当前目标为正的区域，因为本地候选提供完整覆盖，合并又只选择当前目标为正的样本。它保存当前表面和当前目标版本即可充当下一阶段的h上下文，避免递归存储历代祖先表面。若删除本地候选，输出支持可能只是来源支持的并集与当前目标的交集，此时仅登记当前表面就可能高估支持，下一轮归一化会变暗。

为什么 M 增长了，噪声还很明显？两个像素的空间池可能沿用同一个历史代表。合并时两个池都贡献计数，重复使用同一份信息会让样本相关，噪声未必按独立采样时的速度下降。

只要每个池的贡献乘数仍满足上面的期望关系，合并有限次仍然无偏。要预测帧数持续增加时噪声下降的速度，还需要分析方差和收敛性。[GRIS原论文](https://cwyman.org/papers/sig22_foundationsOfReSTIR.pdf) 第 4.2—4.3 节给出贡献乘数和分区条件，第 4.4—5 节讨论方差与收敛。

### 自适应取舍的偏差

来源集合与计数一旦依据代表样本改变，上面的固定分区函数就可能失效。取两个光a、b，贡献分别为1和3，当前池和历史池各有一个均匀候选，乘数均为2、目标处处为1。若历史选a就令m=1，选b就令m=3，当前池始终m=1。给定历史选a，本次估计对当前候选和替换取期望为`(4+2)/2=3`。历史选b时为`(4+3*6)/4=5.5`。两种历史各占一半，最终均值4.25，超过真实积分4。

将同一个m同时用于选择和归一化，仍不能消除这项偏差，因为m已经由被重用的随机样本决定。若只接受选中b的历史，选中a时直接使用当前池，均值又会成为`(4+5)/2=4.5`。亮度驱动的邻居挑选、基于随机阴影命中的历史拒绝，具有同样需要重新分析的接口。

一条便宜的工程变体可以继续采用总M归一化、历史可见性缓存或亮度截断，但各项误差要能单独解释，总M会把不支持当前光源的来源也算入分母。过时可见性改变最终被积函数。亮度截断删去尾部贡献。样本驱动的接受改变来源分布。最终重新追踪一条阴影射线只能修正当前可见性，无法补回其他三种偏差。需要保持本文递归关系时，使用前述外生调度、完整当前支持和两遍归一化。采用自适应调度时，必须针对实际选择分布重新构造贡献分配函数，单靠调整M无法修正由此引入的偏差。

下表对比四种多源归一化及工程变体的公式、无偏前提与主要误差来源。

| 方案 | 归一化规则 | 成立前提 | 偏差或方差表现 |
| --- | --- | --- | --- |
| 朴素总 $M$ 归一化 | $W = S / (\hat p_x(Y)\sum M_j)$ | 所有已接受来源具有相同支持域 | 支持失配时分母偏大，局部画面偏暗 |
| 支持分区归一化 | $W = S / (\hat p_x(Y)\sum M_j 1[Y \in S_j])$ | 外生调度 + 当前池覆盖完整 $S_x$ | 无偏，但极低目标来源偶尔带入高 $W$ 尖峰 |
| 连续目标 MIS 归一化 | $W = \frac{S}{\hat p_x(Y)} \frac{h_s(Y)}{\sum M_j h_j(Y)}$ | 同上，且分子严格使用选中来源 $s$ | 保持无偏，同时按源目标平滑分配权重降噪 |
| 样本驱动 / 截断变体 | 按代表亮度改 $m$、筛来源或截断大 $W$ | 须针对实际选择分布重构分配函数 | 破坏固定分区和为 1 的条件，引入偏亮或能量截断误差 |

下面的代码片段用于输出归一化诊断视图，把朴素总 $M$ 归一化与连续 MIS 归一化的比值偏差、异常高权重尖峰以及分母异常时的回退映射为屏幕 RGB 伪彩色（输入乘数均位于统一参数测度，`spikeThreshold` 为工程设定的高权重警戒阈值）。

*支持失配与高权重尖峰诊断伪彩色编码（HLSL 片段）*

```hlsl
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

历史池还要能评价历史支持。工程保存前帧GBuffer、材质/光源采样版本和所需变换。源目标在前帧定义，当前目标在本帧定义，两者分别求值。可见性若参与源h，需要前帧可查询的几何状态或与之匹配的可见性证据，用当前墙体替代旧墙体会改变可见性集合并导致支持域失配。只在最终着色查询可见性、重采样阶段保留遮挡候选，可免除历史可见性几何的保存开销，背面和材质目标的零值则仍由两遍归一化修正。

面光源变形后，用稳定光源 ID 和单位正方形内的参数 u、v 找回采样点，换算方法见 [[12_光线追踪/ReSTIR#面光源变形后怎样换算采样权重|ReSTIR · 面光源变形后怎样换算采样权重]]。当前贡献乘以本帧的面积雅可比，判断历史池能采到哪些点时用当时的几何和面积。初始池已存 `W_param`。若接口传入 `W_area`，先除以来源帧的面积再合并。

若整批光源 ID 重新分配，或整套参数映射发生改变，旧记录就无法唯一确定采样点，需要重建受影响的历史。

单盏灯删除时，按 [[12_光线追踪/ReSTIR#面光源变形后怎样换算采样权重|ReSTIR · 面光源变形后怎样换算采样权重]] 将该灯的当前目标置零，保留来源池和计数。新增的灯由本帧初始池覆盖。历史池对新灯的目标 h 为零，计算其他灯的贡献时仍可参与合并。

下面的示例代码先定义跨帧光源版本头与参数化纪元检查接口（纪元号 `prevParamEpoch != curParamEpoch` 时整份历史参数化规则失效，按版本规则拒绝该来源）。

*光源参数化纪元版本校验与重映射状态定义（HLSL 片段）*

```hlsl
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

纪元号一致后，再通过映射表 `prevToCurIdTable` 将前帧光源索引转换为当前光源 ID。遇到单灯删除或越界时返回 `REMAP_LIGHT_DELETED`，上层仅将该样本本帧目标置零并保留来源计数与历史支持。

*跨帧单灯稳定 ID 重映射与删除分流（HLSL 片段）*

```hlsl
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

运行 `python -B 知识库/examples/mechanism_chain/restir/test_reference.py`，可对照两光源反例、零权重来源、不同候选计数与面积变换。若共同支持的 [[12_光线追踪/ReSTIR#实现与验证|基准计算]] 正确，改变邻居法线后才变暗，优先检查第二遍是否仍按全部来源计数，以及选中样本的来源索引是否随替换更新。

## 相关主题

**试一试**　邻居完全不可能选中当前可见的某盏灯，把它的样本数也直接计入分母会怎样？

> [!question]- 展开看推理
> 这盏灯没有来自邻居的对应贡献，直接扩大分母可能压暗结果。归一化需要考虑各来源能采到哪些候选。

[[00_知识库说明/知识地图#实时光线追踪|返回专题，选择其他读法]]

**接着读**　[[12_光线追踪/光追降噪|光追降噪]]　·　[[12_光线追踪/ReSTIR|ReSTIR]]　·　[[00_知识库说明/知识地图#实时光线追踪|回到专题自测]]

- [[12_光线追踪/ReSTIR|ReSTIR]]

## 参考资料

原始论文、补充材料与 RTXDI 实现见 [[12_光线追踪/ReSTIR#参考资料|ReSTIR的参考资料]]。

- Lin 等，[Generalized Resampled Importance Sampling](https://cwyman.org/papers/sig22_foundationsOfReSTIR.pdf)，SIGGRAPH 2022，第 4.2—4.3 节给出贡献乘数与分区条件，第 4.4—5 节讨论方差与收敛。
- [Bitterli 等，Spatiotemporal Reservoir Resampling 补充材料](https://benedikt-bitterli.me/restir/bitterli20restir-supplemental.pdf)　Algorithm 1 展开第二遍的源表面评价与可见性修正。
- 剖析虚幻渲染体系：实时光线追踪与 ReSTIR，《[知乎专栏](https://zhuanlan.zhihu.com/p/563715055)》（两遍归一化与来源记录的工程实现）。
- 降噪学习：SVGF (Spatiotemporal Variance-Guided Filter)，《[知乎专栏](https://zhuanlan.zhihu.com/p/5640210712)》（归一化后的样本相关性如何影响最终噪声与降噪）。
