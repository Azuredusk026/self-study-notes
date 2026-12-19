# Monte Carlo采样

*[[00_知识库说明/知识地图#采样、混叠与噪声|采样、混叠与噪声专题]]　·　入门读 [[01_数学与采样/采样与混叠|采样与混叠]]*

用几条随机射线估算桌面收到的光，窗外只有一小块天空很亮。大多数像素的射线都打到暗处，偶尔有一条穿过窗户，那个像素就格外亮。相邻像素明明处在同样的光照下，画面却像撒了一层亮点。亮窗对积分贡献很大，随机射线碰到它的机会却很少。

可以让更多射线朝窗户发出。可一旦改变抽样比例，直接平均就会把窗户当成比实际更大的一片天空。**Monte Carlo 积分**要同时处理两个问题：怎样给每个样本合适的权重，怎样让有限次估计少一些波动。前者靠除以抽样概率密度 $p$，后者靠让 $p$ 贴近被积函数的形状；整篇文章的每一次推导都围绕这两句话展开。

约定几条读图规则：积分域 $D$ 一律取需要积分的那片参数空间（方向则为立体角、面积则为平方米），$p$ 是概率**密度**，单位是 $1/$域单位，带 $\mathrm{sr}^{-1}$ 的密度按立体角计算，按面积算的则写成 $p_A$，两者用 $\mathrm{sr}\leftrightarrow \mathrm{m}^2$ 的雅可比相互换算；视角方向统一在法线朝局部 $+Z$ 的坐标系里描述，极角 $\theta$ 从法线量起，方位角 $\phi$ 绕法线旋转；随机数 $u$ 一律取 $[0,1)$ 上的均匀分布。

顺着一次"抽样—加权—累加"的完整流程，全文依次拆解这五个容易算错的位置：

1. **纸签里白签放三份之后平均为什么会变成 0.75**：抽样机会与样本权重不匹配，$f/p$ 这个除法究竟在修正什么。
2. **半球上极角均匀取样为什么顶部挤成一团**：$d\omega=\sin\theta\,d\theta\,d\phi$ 里的 $\sin\theta$ 怎样决定了余弦加权的 $z=\sqrt{1-u}$ 反解。
3. **多盏灯里只发一条阴影射线**：离散概率质量、前缀和查找、恰好跳过零宽区间的二分规则会怎样写错。
4. **面积密度换成立体角密度**：漏掉距离平方与投影余弦会让估计量系统性偏小 4 倍，联合密度 $p_A=P(i)/S$ 从哪里来。
5. **两种抽样策略相加为什么亮度翻倍**：多重重要性采样的平衡启发式如果不除以 2，积分会被重复计一次。

## 抽样概率和积分权重

### 先把一排棋格的平均数算对

从 [[01_数学与采样/采样与混叠|棋盘实验]] 里截下 4 个黑纹素和 4 个白纹素。把每个纹素的亮度除以 8 再相加，结果是 0.5。假如每次只能看一格，可以把八个编号写在纸签上，抽完放回。每个编号都有八分之一的机会被抽中，直接记下亮度，许多次的平均就会接近 0.5。

现在每张白签放三份，黑签仍各放一份。白色占了 12 张，直接记亮度会得到接近 0.75 的平均。想让一张白签代表原来的面积，先算某个白纹素被选中的概率 $3/16$。它对目标平均的贡献是 $1/8$，所以命中它时只记 $(1/8)/(3/16)=2/3$。连同抽到黑色时记的零，期望正好回到 $(3/4)\times(2/3)=0.5$。

少抽几次会怎样？四次都没抽到白色的概率从 $1/16$ 降到 $1/256$。把纸签换成方向，窗户只占很小一片天空，漏掉它的概率会高得多。先算亮区有多大，再看选择它的机会，后面的密度和权重就各有了来处。

### 一块亮区的贡献

把积分区间缩到 $[0,1]$，前 1% 的函数值为 100，其余为零。精确积分是 $0.01\times100=1$。均匀地独立抽 16 次，一次都没碰到亮区的概率为 $0.99^{16}\approx85.1\%$。若只命中一次，这一批的平均值就是 6.25。许多批平均起来会接近 1，单批却经常偏得很远。

改为一半机会选亮区，一半选暗区，再在所选区间里均匀取点。亮区宽度只有 0.01，概率密度为 $0.5/0.01=50$。密度可以超过 1，它乘区间宽度才得到概率。亮区样本按 $100/50=2$ 计入，暗区仍为零。于是单次估计一半得 2，一半得 0，期望为 1。单次方差从 $0.01\times100^2-1^2=99$ 降到 $0.5\times2^2-1^2=1$。

### 除以密度的原因

设要算的积分为 $I=\int_D f(x)\,dx$，按密度 $p$ 取样。$p$ 非负、积分为 1，在有贡献的区域几乎处处为正。单个样本的期望为

$$
\mathbb E\left[\frac{f(X)}{p(X)}\right]
=\int_{p(x)>0}\frac{f(x)}{p(x)}p(x)\,dx=I.
$$

将 $N$ 个这样的结果平均，得到估计量 $\widehat I=\frac1N\sum_i f(X_i)/p(X_i)$。若样本独立同分布且单次方差为有限的 $\sigma^2$，平均值的标准差就是 $\sigma/\sqrt N$。从 16 条射线增到 64 条，标准差减半。让密度接近 $|f|$ 的形状可以直接减小 $\sigma$，这种办法叫**重要性采样**（Importance Sampling）。

若窗外突然多了一盏灯，仍然只从原来的窗户取样，灯的贡献就会永久漏掉。给其他方向留少量机会可以保留覆盖，但大贡献除以极小的密度仍会产生亮点。选择分布时还要考虑评估材质、光源和可见性的开销。

## 从均匀随机数生成入射方向

### 均匀半球和余弦加权半球

在表面法线朝局部 $+Z$ 的坐标系里，用极角 $\theta$ 和方位角 $\phi$ 描述方向。立体角元为 $d\omega=\sin\theta\,d\theta\,d\phi$。同样宽的一圈极角，靠近顶点时覆盖的球面面积更小。直接让极角均匀会在顶部挤进太多样本。令 $z=\cos\theta$，便有 $|dz|=\sin\theta\,d\theta$，均匀取高度就能均匀覆盖半球。

给定两个独立均匀数 $u,v\in[0,1)$，取 $\phi=2\pi v$，方向写成 $(r\cos\phi,r\sin\phi,z)$。下表的密度都按立体角计算，单位是 $\mathrm{sr}^{-1}$。

| 分布 | 水平半径 $r$ | 高度 $z$ | 密度 |
|---|---|---|---|
| 均匀半球 | $\sqrt{1-u^2}$ | $u$ | $1/(2\pi)$ |
| 余弦加权半球 | $\sqrt u$ | $\sqrt{1-u}$ | $z/\pi$ |

第二行先在单位圆盘上均匀取点。半径小于 $r$ 的面积占比为 $r^2$，所以对 $u$ 开方。把圆盘上的点抬到上半球，一小块球面的投影面积为 $z\,d\omega$，再除以圆盘面积 $\pi$，就得到余弦密度。

取常量入射辐亮度 2、Lambert 反照率 0.6，被积函数为 $f=1.2z/\pi$。均匀半球样本贡献 $2.4z$，余弦样本贡献恒为 1.2。这里余弦因子已经约去，若再乘一次 $z$，斜入射的光就被削弱了两次。换成有亮窗的环境，入射辐亮度随方向变化，余弦采样也会重新出现方差。

### 把方向转到世界空间

用单位法线 `n` 构造两根互相垂直的切向量 `t`、`b`。下列 HLSL 片段按法线 Z 分量的符号选择分母，使 `abs(s + n.z)` 至少为 1，靠近负 Z 轴时也能计算。

*构建表面切线空间正交基（HLSL 片段）*

```hlsl
// @title: Duff 正交基 | 按 n.z 符号翻分母，避免 -Z 附近的奇异
void BuildOrthonormalBasis(float3 n, out float3 t, out float3 b)
{
    // 按半球选择符号，输入法线 n 需预先单位化
    float s = (n.z >= 0.0f) ? 1.0f : -1.0f;
    float a = -1.0f / (s + n.z); // n.z < 0 时翻转符号避开奇异分母
    float c = n.x * n.y * a;
    t = float3(1.0f + s * n.x * n.x * a, s * c, -s * n.x);
    b = float3(c, s + n.y * n.y * a, -n.y);
}
```

以 `t,b,n` 为三根轴组合局部方向，正交变换保持立体角，因此返回的密度仍可用局部高度计算。输入 `u` 的两个分量均在 `[0,1)` 内。让法线转到世界 X 轴，样本应改为朝 X 轴聚集，密度仍是世界方向与法线点积除以 $\pi$。

*生成局部余弦加权方向并映射至世界空间（HLSL 片段）*

```hlsl
// @title: 余弦加权半球采样 | r=√u, z=√(1-u), pdf=z/π
struct DirectionSample
{
    float3 dirWS;
    float  pdf; // 单位: 1/sr
};

DirectionSample SampleCosineHemisphere(float2 u, float3 normalWS)
{
    float u0 = min(u.x, 0.99999994f);
    float r = sqrt(u0);
    float phi = 6.2831853f * u.y;
    float3 localDir = float3(r * cos(phi), r * sin(phi), sqrt(max(0.0f, 1.0f - u0)));

    float3 tangent, bitangent;
    BuildOrthonormalBasis(normalWS, tangent, bitangent);
    DirectionSample s;
    s.dirWS = normalize(tangent * localDir.x + bitangent * localDir.y + normalWS * localDir.z);
    s.pdf = localDir.z * 0.31830989f; // cos(theta) / pi
    return s;
}
```

把桌上的棋盘换成两颗相同的白球，先关掉遮挡，让它们接收同一片远处环境。第一颗球上朝窗的点和第二颗球上法线相同的点，求的积分也相同。沿球面挪一点，法线只转了一小角度，大部分入射方向仍有贡献，只是余弦权重稍变。若要反复求许多朝向的漫反射，可以先把环境随方向的变化存成少数系数。[[01_数学与采样/球谐光照|球谐光照]] 解释能省掉哪些细节。若两颗球之间多了一堵墙，使它们能看到的灯不同，就得分别处理可见性。接下来先看一次只负担得起一盏灯的计算时，该选哪盏。

## 从多盏灯中选择一盏

### 离散概率与累积分布

直接瞄准灯时，先从灯列表选一个编号，再在它的发光面上选一点。选中第 $i$ 盏灯的概率质量 $P(i)$ 是无单位的数。给定非负权重 $w_i$，把总长度为 $\sum_i w_i$ 的线段按权重分段，均匀落点就能以 $P(i)=w_i/\sum_j w_j$ 选灯。

权重 `[0,1,0,3,0]` 的前缀和为 `[0,1,1,4,4]`。从零编号，区间 `[0,1)` 属于灯 1，`[1,4)` 属于灯 3。随机数 `u=0.25` 对应位置 1，应该选灯 3。查找首个**严格大于**目标的前缀，恰好跳过所有零宽区间。除以总和后的前缀就是累积分布函数（CDF）。

以下 C++ 片段由调用者提供等长且分开的 `weights` 和 `cdf`，权重须有限且非负，`u` 在 `[0,1)` 内，数组长度可用 `int` 表示。`UpperBound` 返回上述索引，`Sample` 默认构造时索引无效。全零时均匀选灯，空数组则没有可选的灯。

*构造离散 CDF 前缀和并执行严格大于逆映射（C++ 片段）*

```cpp
// @title: 离散 CDF 逆映射 | 严格大于目标的前缀，跳过零宽区间
Sample DrawFromCdf(Span<float> weights, Span<float> cdf, float u)
{
    if (weights.empty()) return {};
    cdf[0] = weights[0];
    for (int i = 1; i < weights.size(); ++i) {
        cdf[i] = cdf[i - 1] + weights[i];
        if (!std::isfinite(cdf[i]) ||
            (weights[i] > 0.0f && cdf[i] <= cdf[i - 1]))
            throw std::range_error("CDF interval is not representable");
    }
    float total = cdf.back();
    if (total <= 0.0f) {
        int index = Min((int)(u * weights.size()), weights.size() - 1);
        return { index, 1.0f / weights.size() };
    }
    for (int i = 0; i < weights.size(); ++i)
        if (weights[i] > 0.0f && weights[i] / total == 0.0f)
            throw std::range_error("sample probability underflow");
    float target = Min(u * total, std::nextafter(total, 0.0f));
    int index = UpperBound(cdf, target);
    return { index, weights[index] / total };
}
```

乘法舍入可能把目标推到区间右端，`std::nextafter` 把它限制在总和之前。还有一种错误发生在构造前缀时。单精度浮点数累加 `[16777216,1]`，第二个前缀可能仍是 16777216，第二盏灯就没有可选区间。可以用更高精度或分层选灯，同时检查随机数本身能否落进最窄的区间。重复抽同一张表时，先花 $O(n)$ 构造前缀，后续每次二分查找只需 $O(\log n)$。

### 四块灯板只发一条阴影射线

假设四块灯板各用一个固定采样点代表，忽略遮挡时，每块对同一像素的贡献都是 1。现在只有编号 2 的灯板可见。**阴影射线**（Shadow Ray）从表面朝选中的采样点发出，检查这段路上有没有遮挡物。把表面自相交排除后，灯板后面的物体也要排除，否则远处的墙会把灯挡黑。

```text
编号           0       1       2       3
可见性         0       0       1       0
均匀抽一次     0       0       4       0     平均为 1
四次都没抽到 2 的概率    (3/4)^4 = 81/256
```

下面在 `知识库/examples/revision` 目录运行 Python。用已知可见性代替求交，枚举四次独立均匀抽样的所有结果。每个区间只取中点，因为这一题在区间内部选到的灯和权重都相同。

```python
# @title: 枚举 4 次独立抽样 | 统计全黑批次数与平均值
from itertools import product
from math_models import draw_cdf

visible = [0, 0, 1, 0]
values = []
for k in range(4):
    i, p = draw_cdf([1, 1, 1, 1], (k + 0.5) / 4)
    values.append(visible[i] / p)
means = [sum(xs) / 4 for xs in product(values, repeat=4)]
print(means.count(0), len(means), sum(means) / len(means))
```

[选灯函数](../examples/revision/math_models.py)返回编号和抽中它的概率。四次中命中 $k$ 次，平均值就是 $4k/4=k$。256 种等可能结果中有 81 种全黑，全部结果的平均仍为 1。若把选灯权重改成 `[1,1,3,1]`，灯 2 有一半机会被选中，每次命中的贡献降到 2，全黑概率降至 $1/16$。复算时只把 `range(4)` 换成 `range(6)`，并将传给 `draw_cdf` 的随机数改为 `(k + 0.5) / 6`，让灯 2 占三个等宽格。每组仍然抽四次，平均时仍除以 4。函数先把权重除以最大值 3 再累加，浮点数无法精确表示三分之一，最后打印的总平均值可能是 `0.9999999999999998`。用 `math.isclose` 和理论值 1 比较即可。

这里用可见性真值方便核算。实际发射前往往只有上一帧的估计。若直接把上帧被挡住的灯权重设为零，门一打开，刚露出的灯就没有被抽到的机会。[[12_光线追踪/实时光追采样|实时光追采样]] 继续讨论怎样分配射线预算。

### 从灯面面积换成立体角

设选中一盏面积为 $S$ 的灯后在灯面均匀取点，联合面积密度为 $p_A=P(i)/S$。从着色点看去，距离 $d$ 越远、灯面越斜，同一小块面积 $dA$ 占据的方向范围就越小。设 $L$ 从着色点指向灯，$n_L$ 是灯面单位法线，则

$$
d\omega=\frac{|n_L\cdot(-L)|}{d^2}dA,\qquad
p_\omega=p_A\frac{d^2}{|n_L\cdot(-L)|}.
$$

概率满足 $p_A dA=p_\omega d\omega$。若选灯概率为 0.25，灯面 2 平方米，距离 4 米，投影余弦 0.5，换算结果为 $0.125\times16/0.5=4\,\mathrm{sr}^{-1}$。漏掉选灯概率会算成 16，样本贡献只剩四分之一。绝对值用于面积转换，单面灯是否向着色点发光还要检查法线朝向。

## 多重重要性采样

小灯适合直接采灯面，光滑表面的窄高光适合按双向反射分布函数（BRDF）采方向。两者都在估计同一份光照，若各算一份完整结果再相加，就会重复计算。**多重重要性采样**（MIS）让两种策略按方向分担积分。

```mermaid
flowchart TD
    A["选灯并取灯面点"] --> C["乘入选灯概率并换成立体角密度"]
    C --> X["在灯样本方向评估两种密度"]
    B["按材质取方向并求交"] --> Y["在材质样本方向评估两种密度"]
    X --> P["灯样本乘灯策略权重"]
    Y --> Q["材质样本乘材质策略权重"]
    P --> Sum["两项相加"]
    Q --> Sum
```

*每个方向上都要问另一种策略选到这里的密度。两次抽到的方向通常不同。*

设两种策略各取一个样本。平衡启发式取 $w_A(x)=p_A(x)/(p_A(x)+p_B(x))$、$w_B(x)=1-w_A(x)$，这里 A、B 都表示按立体角计算的策略。若在同一方向上两种密度为 0.8 和 0.2，两份权重就是 0.8 和 0.2。第一项的期望积分为 $\int w_Af$，第二项为 $\int w_Bf$，相加刚好得到原积分。再除以 2 会让结果变暗一半。

若各取 $n_A,n_B$ 个样本，权重改用 $n_Ap_A$ 和 $n_Bp_B$ 的比例，先在各策略内部取均值再相加。某一策略无法到达的方向由另一策略承担。两者都到不了的亮区仍会漏掉。理想镜面反射和点光源含离散事件，需要单独处理。

下面的 HLSL 片段假定每种策略各抽一次，`pdfB_A` 表示在 A 产生的方向上求 B 的密度。`fA` 和 `fB` 已包含可见性、入射光、材质与表面余弦。面积转换使用米和单位方向，假设对应可见灯面点唯一。距离和投影余弦的阈值用于剔除退化输入，若截掉实际有贡献的方向也会引入偏差。

*转换面积光测度并累加双策略 MIS 估计（HLSL 片段）*

```hlsl
// @title: 面积→立体角测度转换 + 平衡启发式双策略累加
float AreaPdfToSolidAnglePdf(float pdfArea, float dist, float3 lightNormalWS, float3 dirWS)
{
    float cosLight = abs(dot(lightNormalWS, -dirWS));
    if (cosLight <= 1e-6f || dist <= 1e-6f)
        return 0.0f;
    return pdfArea * (dist * dist) / cosLight;
}

float BalanceHeuristic(float nA, float pdfA, float nB, float pdfB)
{
    float denom = nA * pdfA + nB * pdfB;
    return (denom > 0.0f) ? (nA * pdfA) / denom : 0.0f;
}

float3 AccumulateMisPair(
    float3 fA, float pdfA_A, float pdfB_A,
    float3 fB, float pdfA_B, float pdfB_B)
{
    float3 est = 0.0f;
    if (pdfA_A > 0.0f)
        est += BalanceHeuristic(1.0f, pdfA_A, 1.0f, pdfB_A) * (fA / pdfA_A);
    if (pdfB_B > 0.0f)
        est += BalanceHeuristic(1.0f, pdfB_B, 1.0f, pdfA_B) * (fB / pdfB_B);
    return est;
}
```

## 有限样本的分布

独立随机点可能挤成一团。**Hammersley 点集**把第一维分成 $N$ 段，每段放一个点，第二维按二进制位反转生成。取四点时，第一维为 0.125、0.375、0.625、0.875，第二维为 0、0.5、0.25、0.75。把这些点交给同一个半球映射，就能减少输入平面上的空洞。

若每个像素都用相同的点，误差也容易排成图案。以下 HLSL 用像素位置和帧种子生成平移量，整组点共享同一个偏移，越过单位正方形就按周期绕回。这是 **Cranley–Patterson 旋转**。调用时 `sampleCount` 为正，`sampleIndex` 从零到 `sampleCount-1`。

*生成带逐像素 Cranley-Patterson 旋转的二维 Hammersley 样本（HLSL 片段）*

```hlsl
// @title: 逐像素旋转的 Hammersley 点集 | 同组共享偏移，误差不排成图案
float RadicalInverseVdC(uint bits)
{
    bits = (bits << 16u) | (bits >> 16u);
    bits = ((bits & 0x55555555u) << 1u) | ((bits & 0xAAAAAAAAu) >> 1u);
    bits = ((bits & 0x33333333u) << 2u) | ((bits & 0xCCCCCCCCu) >> 2u);
    bits = ((bits & 0x0F0F0F0Fu) << 4u) | ((bits & 0xF0F0F0F0u) >> 4u);
    bits = ((bits & 0x00FF00FFu) << 8u) | ((bits & 0xFF00FF00u) >> 8u);
    return (float)bits * 2.3283064365386963e-10f; // 1 / 2^32
}

float2 PixelCranleyPattersonOffset(uint2 pixelCoord, uint frameSeed)
{
    uint h0 = pixelCoord.x * 1664525u + pixelCoord.y * 1013904223u + frameSeed * 374761393u;
    h0 = (h0 ^ (h0 >> 13u)) * 1274126177u;
    uint h1 = (h0 ^ (h0 >> 16u)) * 2246822519u;
    return float2((h0 >> 8u) & 0xFFFFFFu, (h1 >> 8u) & 0xFFFFFFu) * (1.0f / 16777216.0f);
}

float2 SampleRotatedHammersley2D(uint2 pixelCoord, uint sampleIndex, uint sampleCount, uint frameSeed)
{
    float invCount = 1.0f / (float)max(sampleCount, 1u);
    float2 baseSample = float2(((float)sampleIndex + 0.5f) * invCount, RadicalInverseVdC(sampleIndex));
    float2 shifted = frac(baseSample + PixelCranleyPattersonOffset(pixelCoord, frameSeed));
    return min(shifted, float2(0.99999994f, 0.99999994f)); // 严格保持在 [0, 1) 内
}
```

同组样本共享偏移，相互之间有关联。估计误差时可以换多组独立随机偏移，比较各组均值。把独立样本的方差公式直接套到同一组确定性点上，会忽略这种关联。相机使用的 Halton 抖动见 [[01_数学与采样/采样与混叠|采样与混叠]]。

## 延伸阅读

**试一试**　一个像素只发一条阴影射线，四盏灯里只有一盏可见。单帧结果全是黑的概率是多少，怎样用权重把它救回来？

> [!question]- 展开看推理
> 四盏灯等概率抽样，四次都没抽到可见灯的概率为 $(3/4)^4=81/256$，单帧结果确实会全黑。只要在命中时除以 1/4 的抽样概率（贡献记为 4），多次平均的期望仍是 1，画面偏噪但不偏暗。

**接着读**　[[01_数学与采样/球谐光照|用球谐函数表示光照]]　·　[[00_知识库说明/知识地图#采样、混叠与噪声|回到专题自测]]

- [[04_光照模型与PBR/BRDF与微表面模型|BRDF与微表面模型]] 解释材质怎样改变各方向的反射贡献。
- [[12_光线追踪/光线求交与BVH|光线求交与BVH]] 介绍如何判断样本到光源的路径是否被挡住。
- [[01_数学与采样/球谐光照|球谐光照]] 展示怎样把方向样本累加成光照系数。
- [PBRT 第四版，逆变换采样](https://pbr-book.org/4ed/Monte_Carlo_Integration/Sampling_Using_the_Inversion_Method) 与 [离散抽样算例](../examples/revision/test_math.py) 可用于比较区间端点的选择。
- [PBRT 第四版，Sampling and Reconstruction](https://pbr-book.org/4ed/Sampling_and_Reconstruction) 讨论分层点集与低差异序列为何能压低方差。
