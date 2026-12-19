# 光线求交与BVH

*[[00_知识库说明/知识地图#实时光线追踪|专题与自测 · 实时光线追踪]]*

从路面向路灯发射一条射线。碰到灯后方的墙，地面仍能收到光。碰到灯前的树叶，还要看交点落在叶片上还是透明的空隙里。射线的有效区间和材质共同决定一次求交是否能挡光。

反射还要找出离路面最近的有效交点。可以逐个测试三角形得到参考答案，再用包围体层次结构（BVH）成组跳过射线碰不到的三角形。两种算法应当在相同的查询条件下得到相同结果。

把这两种算法摆在一起对照，会碰到下面几处最容易被漏掉的细节：

1. **射线从表面出发就命中了它自己**：起点偏移量给小了反复自相交，给大了把近处薄几何漏掉；查询区间 $t_{min}$、$t_{max}$ 要把这段空白一起管住。
2. **命中三角形却放行了后面的遮挡**：裁剪贴图让交点落进透明空隙，若提前用这次命中缩短查询区间，后面的叶片就被跳过，阴影错误地漏光。
3. **盒子的平行轴算出 `0 * infinity`**：AABB 平板测试对方向分量为零的轴必须单独判断，否则盒面上的起点会得到 NaN，整条射线被误判。
4. **划分越细反而更慢**：4 个图元放进 `6×1×1` 的父盒，紧凑摆放切开要花 25/13，重叠摆放却涨到 57/13——表面积启发式就是用来判断这一刻该停手的。

## 射线

用参数 $t$ 表示射线从起点出发后到达的位置，射线上任意一点满足

$$
\mathbf{r}(t)=\mathbf{o}+t\mathbf{d},\qquad t\ge 0
$$

$\mathbf{o}$ 是起点，$\mathbf{d}$ 是方向。方向是否归一化会影响 $t$ 能否解释为世界距离。

实际查询通常给出 $t_{min}$ 和 $t_{max}$。$t_{min}$ 可避开起点表面的自相交，$t_{max}$ 可限制阴影射线到光源距离内。

过大的起点 Bias 会漏掉近处薄几何。过小会因浮点误差再次命中当前表面。稳健实现需结合场景尺度、法线方向与浮点误差动态计算偏移量，以适配不同尺度的几何表面。

## 平面与球体求交

对平面 $\mathbf{n}\cdot\mathbf{x}+d=0$，把射线上的点代入平面方程，解出交点参数

$$
t=-\frac{\mathbf{n}\cdot\mathbf{o}+d}{\mathbf{n}\cdot\mathbf{d}}
$$

分母接近 0 时射线与平面近似平行。

球体中心 $\mathbf{c}$、半径 $R$，代入 $\|\mathbf{r}(t)-\mathbf{c}\|^2=R^2$ 得到一元二次方程。判别式小于 0 表示不相交，两个根中选择区间内最小正值。

这些解析求交适合图元 Collider、调试和特殊体积。复杂场景最终主要处理三角形。

## 图元求交

### 射线与三角形

以一个顶点为起点，沿两条边分别走 $u$ 和 $v$ 倍的边向量，就得到三角形所在平面上的点

$$
\mathbf{p}=\mathbf{v}_0+u(\mathbf{v}_1-\mathbf{v}_0)+v(\mathbf{v}_2-\mathbf{v}_0)
$$

有效交点满足 $u\ge0$、$v\ge0$、$u+v\le1$。Möller-Trumbore 直接联立射线与三角形边向量求解 $t,u,v$，省去了预存平面方程的存储开销。

重心权重 为 $(1-u-v,u,v)$，可用于插值 UV、法线、切线和其他顶点属性。几何法线来自边叉积，Shading 法线来自顶点插值。二者用途不能混淆。

交换顶点顺序会翻转几何法线，启用背面剔除时尤其要统一绕序。射线接近平行或正好落在共用边上时，还要检查浮点误差是否让相邻三角形都拒绝了交点。

遇到裁剪贴图时，用重心坐标插值 UV，再做透明度测试。落入空隙的交点应当放行，继续找后方的遮挡物。如果提前用这次命中缩短查询区间，后面的叶片也会被跳过。

下面的示例代码先在三角形所在平面完成 Möller-Trumbore 行列式求解、背面/共面保护与重心坐标 $(u,v)$ 裁剪（输入射线与三角形顶点位于同一坐标系，返回是否落入三角形面内及原始射线分母倒数 `invDet`）。

*Möller-Trumbore 平面行列式求解与重心边界裁剪（HLSL 片段）*

```hlsl
bool IntersectTrianglePlaneUV(float3 origin, float3 dir, float3 v0, float3 v1, float3 v2,
                              bool cullBackface, out float outU, out float outV,
                              out float outInvDet, out float3 outQvec)
{
    outU = 0.0f; outV = 0.0f; outInvDet = 0.0f; outQvec = 0.0f;
    float3 e1 = v1 - v0, e2 = v2 - v0;
    float3 pvec = cross(dir, e2);
    float det = dot(e1, pvec);
    if (cullBackface ? (det <= 1e-7f) : (abs(det) <= 1e-7f))
        return false; // 背面或射线与三角形平面近似平行保护

    outInvDet = 1.0f / det;
    float3 tvec = origin - v0;
    outU = dot(tvec, pvec) * outInvDet;
    if (outU < 0.0f || outU > 1.0f) return false;

    outQvec = cross(tvec, e1);
    outV = dot(dir, outQvec) * outInvDet;
    return (outV >= 0.0f && (outU + outV) <= 1.0f);
}
```

确认命中落在三角形边界内之后，再沿 `e2` 计算射线参数 `t` 并执行查询区间 `[tMin, tMax]` 裁剪（输出的 `outT` 与射线方向尺度一致，`outBary` 为重心权重 $(1-u-v, u, v)$）。

*三角形命中距离 t 求解与区间裁剪（HLSL 片段）*

```hlsl
bool IntersectTriangleMT(float3 origin, float3 dir, float tMin, float tMax,
                         float3 v0, float3 v1, float3 v2, bool cullBackface,
                         out float outT, out float3 outBary)
{
    outT = tMax;
    outBary = 0.0f;
    float u, v, invDet;
    float3 qvec;
    if (!IntersectTrianglePlaneUV(origin, dir, v0, v1, v2, cullBackface, u, v, invDet, qvec))
        return false;

    float t = dot(v2 - v0, qvec) * invDet;
    if (t < tMin || t > tMax) return false;

    outT = t;
    outBary = float3(1.0f - u - v, u, v);
    return true;
}
```

### AABB 平板测试

轴对齐包围盒（AABB）由各轴的最小值和最大值定义。对方向分量非零的轴，先求射线穿过两个边界平面的参数

$$
t_0=\frac{b_{min}-o}{d},\qquad t_1=\frac{b_{max}-o}{d}
$$

交换方向为负时的两个值，最终取三轴进入值的最大值和退出值的最小值。若 $t_{entry}\le t_{exit}$ 且与查询区间重叠，则相交。

工程实现常预计算 `invDir` 和方向符号。方向分量为 0、NaN、Inf 和起点在盒内都要测试。

AABB 求交便宜、合并容易，适合 BVH 节点。物体旋转后 世界空间包围盒 会变松，但遍历仍简单。

#### AABB求交实现

射线与盒子处于同一空间，`boxMin`、`boxMax` 定义轴对齐边界。逐轴区间相交得到进入和离开距离。

*射线与包围盒求交时，单独处理平行于盒面的方向（HLSL 片段）*

```hlsl
bool IntersectAabb(float3 origin, float3 direction,
                   float3 boxMin, float3 boxMax,
                   out float tEnter, out float tExit)
{
    tEnter = -3.402823466e+38F;
    tExit = 3.402823466e+38F;
    [unroll] for (uint axis = 0; axis < 3; ++axis)
    {
        if (direction[axis] == 0.0)
        {
            if (origin[axis] < boxMin[axis] || origin[axis] > boxMax[axis])
                return false;
            continue;
        }
        float a = (boxMin[axis] - origin[axis]) / direction[axis];
        float b = (boxMax[axis] - origin[axis]) / direction[axis];
        tEnter = max(tEnter, min(a, b));
        tExit = min(tExit, max(a, b));
        if (tExit < max(tEnter, 0.0)) return false;
    }
    return true;
}
```

输入必须有限，盒子满足 `boxMin <= boxMax`，方向至少一维非零。片段对平行轴单独判断，原点在该轴区间外就拒绝，在区间内则不收紧参数区间。显式分支避免盒面起点产生 `0 * infinity`。这里只把精确零方向视为平行。极小非零方向的除法仍可能溢出，生产遍历需结合有效查询区间、场景尺度和浮点误差选择保守策略。BVH 遍历使用 `tEnter` 做近节点优先，并用当前最近命中距离裁剪远节点。用从盒内出发、平行盒面和负方向三组射线测试区间符号。

可用 [CPU 参考实现](../examples/mechanisms/reference.py) 对照两条平行于盒面的射线。把起点从盒面移到盒外，只有后者应被平行轴测试直接排除。[着色器编译说明](../examples/revision_09_15/README.md) 给出 `ps_6_0` 的独立检查方式。

### OBB

有向包围盒更贴合旋转物体，但直接求交更贵。常见做法是用 OBB 的逆变换把射线变到包围盒局部空间，再做 AABB 平板测试。

若变换含非均匀缩放，变换射线方向后需保留 $t$ 的参数含义。碰撞系统也可能使用 SAT 等方法，而射线查询只需局部空间 Slab。

## 空间加速结构

### 逐三角形扫描的成本

$N$ 个三角形逐个测试是 $O(N)$。阴影、反射、GI 每像素可能发多条射线，分辨率与弹射次数又继续放大次数。

空间结构先用便宜包围体排除大量几何，再只对少量候选做精确三角形测试。评估实际性能需综合节点访问次数、内存局部性、包围体重叠度与射线 Coherence，结合硬件访问特征与渐进复杂度共同分析。

### 均匀网格、Octree 与 KD-Tree

均匀网格构建和查询简单，适合分布较均匀的场景。密度差异大时，空单元和拥挤单元都会浪费。

Octree 每次把三维空间分成八块。稀疏八叉树只存非空区域，适合体素、SDF 和空间占用。大三角形跨多个单元时需要复制引用或存到父层，层级深度也受场景边界影响。

KD-Tree 用轴对齐平面递归切空间，可为静态射线追踪 建高质量结构，但动态更新和构建较重。

### BVH

包围体层次结构（BVH）按几何对象分组。每个内部节点保存包住子节点的包围范围，叶节点保存少量图元。

BVH 按对象集合构建层级，大三角形通常只归属单一叶节点，避免了均匀网格中跨格图元重复引用的开销。

理想情况下，查询沿树访问少量节点，接近 $O(\log N+k)$，其中$k$ 是命中候选数。高度失衡或包围范围大量重叠时，最坏仍可能退化到 $O(N)$。

### BVH 构建

最简单方法按图元质心的最长轴做中位数分割，树较平衡且构建快，但未计入包围盒表面积与重叠程度，遍历访问数可能依然偏高。

**表面积启发式**（SAH）用子盒与父盒的表面积比近似进入该子盒的概率。把访问节点和测试图元的成本加起来，可以估算一次划分的代价。

$$
C=C_t+\frac{A_L}{A_P}N_LC_i+\frac{A_R}{A_P}N_RC_i
$$

$A_P/A_L/A_R$ 是父、左右包围范围表面积，$N_L/N_R$ 是图元数，$C_t$ 和 $C_i$ 是遍历与求交成本估计。它倾向选择重叠少、面积小的子节点。

完整 SAH 枚举较慢，常把质心分桶近似。离线静态场景可花更多时间建高质量 BVH。实时动态内容更重视构建速度。

LBVH 用 Morton 编码把空间位置编码排序，再并行生成层级。它适合 GPU 快速构建，但树质量通常低于精细 SAH。工程中可先 LBVH，再局部优化或重建上层。

下面的示例代码先通过前后缀扫描汇总每个候选切分点左右两侧的包围盒与图元计数（输入 `bins` 为沿候选分割轴统计的质心桶，包围盒坐标与半表面积采用世界空间单位）。

*统计 SAH 分桶左右前缀与后缀包围盒（C++ 示例）*

```cpp
struct Aabb { float3 minPt, maxPt; };
struct SahBin { Aabb bounds; uint32_t primCount = 0; };

float AabbHalfArea(const Aabb& b) {
    float3 e = max(b.maxPt - b.minPt, float3(0.0f));
    return e.x * e.y + e.y * e.z + e.z * e.x;
}

void BuildSahPrefixSuffix(const SahBin* bins, int binCount,
                          Aabb* leftBox, uint32_t* leftCnt,
                          Aabb* rightBox, uint32_t* rightCnt) {
    Aabb runL = EmptyAabb(), runR = EmptyAabb();
    uint32_t accL = 0, accR = 0;
    for (int i = 0; i < binCount - 1; ++i) {
        runL = UnionAabb(runL, bins[i].bounds);
        accL += bins[i].primCount;
        leftBox[i] = runL; leftCnt[i] = accL;

        int r = binCount - 1 - i;
        runR = UnionAabb(runR, bins[r].bounds);
        accR += bins[r].primCount;
        rightBox[r - 1] = runR; rightCnt[r - 1] = accR;
    }
}
```

前缀与后缀区间准备就绪后，单次线性遍历所有有效非空分割面，按 `parentHalfArea` 与图元数量评估 SAH 代价并选出最低代价切分点。

*线性扫描分桶前缀后缀选择最优 SAH 切分点（C++ 示例）*

```cpp
int FindBestSahSplit(const SahBin* bins, int binCount, float parentHalfArea,
                     float costTraverse, float costIntersect, float& outBestCost)
{
    constexpr int kMaxBins = 16;
    Aabb leftBox[kMaxBins], rightBox[kMaxBins];
    uint32_t leftCnt[kMaxBins], rightCnt[kMaxBins];
    BuildSahPrefixSuffix(bins, binCount, leftBox, leftCnt, rightBox, rightCnt);

    int bestSplit = -1;
    outBestCost = FLT_MAX;
    float invParent = (parentHalfArea > 1e-8f) ? (1.0f / parentHalfArea) : 0.0f;
    for (int s = 0; s < binCount - 1; ++s) {
        if (leftCnt[s] == 0 || rightCnt[s] == 0) continue;
        float cost = costTraverse
                   + (AabbHalfArea(leftBox[s]) * leftCnt[s]
                    + AabbHalfArea(rightBox[s]) * rightCnt[s]) * invParent * costIntersect;
        if (cost < outBestCost) { outBestCost = cost; bestSplit = s; }
    }
    return bestSplit;
}
```

选到代价最低的切面，还要决定值不值得切。把 4 个图元放进尺寸为 `6 × 1 × 1` 的父盒。下图只画长轴，左右两组各有两个图元，另外两轴都占满。先假定访问一次内部节点和测一次图元的代价都是 1。

```text
父盒    0 ─────────────────── 6
紧凑    0 ── 1           5 ── 6
重叠    0 ────────────── 5
             1 ────────────── 6
```

尺寸为 `x × 1 × 1` 的盒有两块面积为 1 的端面，另有四块面积为 x 的侧面。上下同时除以 2，代码里的半表面积就是 `1 + 2x`。父盒为 13。紧凑时两子盒各为 3，切开花 `1 + (2×3 + 2×3)/13 = 25/13`，低于直接测 4 次。重叠时各为 11，代价变成 `57/13`，保留叶子更划算。两个面积比之和能超过 1，因为同一条射线可能访问两边。

```python
def choose_leaf(left, right):
    split = 1 + (2*left + 2*right) / 13
    return split >= 4

assert not choose_leaf(3, 3)
assert choose_leaf(11, 11)
```

调用上面的 C++ 片段前要限制桶数在 2 到 16 之间，并让空桶的包围盒参与合并时不改变结果。若父盒半表面积小到触发 `invParent = 0`，算出的代价就只剩遍历项。应先单独处理退化盒。允许大叶子时停止分割，有叶容量硬限制时可按数量平分，保证递归规模缩小。这里估算的是访问次数，硬件追踪单元的实际构建策略另由实现决定。

### BVH 遍历

从根节点开始，先判断整组几何有没有可能被命中。

1. 射线不命中节点包围范围，跳过整棵子树。
2. 命中内部节点，继续测试子节点。
3. 命中叶节点，做精确图元测试。
4. 更新当前最近 $t$，后续更远节点可以裁掉。

例如根有左右两子盒，进入参数分别为2和8，先访问左盒并在t=5命中三角形。最近距离随即收紧为5，右盒最早也要到8才进入，整棵右子树可跳过。若左盒内图元实际未命中，当前上界没有收紧，仍需访问右盒。包围盒命中仅代表存在相交候选，精确表面交点仍须由叶节点图元求交确认。

最近命中查询宜优先访问进入距离更近的子节点。任意命中或遮挡查询找到第一个有效遮挡就可以退出。

下面的流程图跟踪一条世界空间射线穿过 TLAS 与 BLAS 节点的遍历路径，重点关注按 `tEnter` 近节点优先排序以及叶节点命中后实时收紧 `tMax` 裁剪远端子树的过程。

```mermaid
flowchart TD
    Start["输入世界射线\n(origin, dir, tMin, tMax)"]
    TLAS["TLAS 实例求交\n(逆变换到局部空间, 保持参数 t)"]
    Node["BLAS 节点 AABB 平板测试\n(计算 tEnter 与 tExit)"]
    Skip["跳过整棵子树"]
    Sort["按 tEnter 排序子节点\n(近节点先访问, 远节点入栈)"]
    Leaf["叶节点三角形精确求交\n(Möller-Trumbore + Alpha 检测)"]
    Tight["收紧最近距离上界 tMax = t\n(裁剪栈中更远节点)"]
    Done["返回最近命中记录\n(t, u, v, instanceId, primId)"]

    Start --> TLAS
    TLAS -->|"命中实例包围盒"| Node
    Node -->|"未命中或 tEnter > tMax"| Skip
    Node -->|"命中内部节点"| Sort
    Sort --> Node
    Node -->|"命中叶节点"| Leaf
    Leaf -->|"找到更近有效交点"| Tight
    Tight --> Node
    Leaf -->|"遍历栈为空"| Done
    Skip -->|"遍历栈为空"| Done
```
*图 1　TLAS 实例逆变换至 BLAS 局部空间，按 tEnter 近节点优先遍历并实时收紧 tMax 裁剪远子树。*

实现可使用显式栈、跳转或父节点指针的无栈遍历，或宽 BVH 一次测试多个子节点。GPU 上还要考虑 Wave 内射线访问不同节点造成的执行分歧。

下面的代码片段先定义紧凑的 32 字节 `BvhNode` 布局与双子节点测试入栈函数（输入射线与节点包围盒处于同一局部空间，命中双子节点时把远节点先压入栈底、近节点置于栈顶）。

*紧凑 BVH2 节点布局与近节点优先入栈排序（HLSL 片段）*

```hlsl
struct BvhNode {
    float3 boxMin;    uint leftFirst; // 内部节点为左子索引，叶节点为首图元偏移
    float3 boxMax;    uint primCount; // 0 表示内部节点，>0 表示叶节点图元数
};

void PushOrderedBvhChildren(StructuredBuffer<BvhNode> nodes, uint leftIdx,
                            float3 origin, float3 dir, float tMin, float closestT,
                            inout uint stack[32], inout int sp)
{
    uint c0 = leftIdx, c1 = leftIdx + 1u;
    float tEn0, tEx0, tEn1, tEx1;
    bool h0 = IntersectAabb(origin, dir, nodes[c0].boxMin, nodes[c0].boxMax, tEn0, tEx0)
           && tEn0 <= closestT && tEx0 >= tMin;
    bool h1 = IntersectAabb(origin, dir, nodes[c1].boxMin, nodes[c1].boxMax, tEn1, tEx1)
           && tEn1 <= closestT && tEx1 >= tMin;
    if (h0 && h1 && sp + 2 <= 32) {
        bool swapOrder = tEn0 > tEn1; // 远节点先入栈，近节点居栈顶优先弹出
        stack[sp++] = swapOrder ? c0 : c1; stack[sp++] = swapOrder ? c1 : c0;
    } else if ((h0 || h1) && sp + 1 <= 32) {
        stack[sp++] = h0 ? c0 : c1;
    }
}
```

节点排序入栈封装之后，主遍历循环持续弹出栈顶节点、执行叶节点图元求交并在命中更近表面后即时收紧 `closestT`，同时累计 `visitedNodes` 供访问热度诊断。

*显式栈 BVH2 最近命中遍历与热度统计（HLSL 片段）*

```hlsl
bool TraverseBvhClosestHit(StructuredBuffer<BvhNode> nodes, float3 origin, float3 dir,
                           float tMin, inout float closestT, out uint visitedNodes)
{
    uint stack[32];
    int sp = 0;
    stack[sp++] = 0u;
    visitedNodes = 0u;
    bool hitAny = false;

    while (sp > 0) {
        uint idx = stack[--sp];
        ++visitedNodes;
        BvhNode node = nodes[idx];
        if (node.primCount > 0u) {
            hitAny = IntersectLeafPrimitives(node.leftFirst, node.primCount,
                                             origin, dir, tMin, closestT) || hitAny;
            continue;
        }
        PushOrderedBvhChildren(nodes, node.leftFirst, origin, dir, tMin, closestT, stack, sp);
    }
    return hitAny;
}
```

### BVH2、BVH4 与 BVH8

二叉 BVH 节点简单、树较深。更宽的 BVH 减少层数，并适合 SIMD/SIMT 一次测试多个包围范围，但每节点数据更大，也可能测试更多空分支。

硬件和 API 的内部布局通常不可见。应用侧更重要的是提供合适的几何、构建 Flag 和更新策略。

## 硬件追踪的场景接入

### BLAS 与 TLAS

现代硬件光追通常使用两级结构。

- **BLAS**（底层加速结构）组织一个网格或一组 Geometry 的图元。
- **TLAS**（顶层加速结构）组织实例，保存变换、遮罩、实例ID 和 BLAS 引用。

多个实例可以共享同一 BLAS，只在 TLAS 保存不同变换。遍历先命中实例包围范围，再把射线变到实例局部空间访问 BLAS。

TLAS 隔离了实例变换与底层几何，刚体实例移动时仅需更新顶层实例变换，底层三角形结构保持复用。蒙皮/Deformed 网格的顶点变化会影响 BLAS，需要 Refit/更新或重建。

### 构建、Refit 与 Rebuild

Refit 只根据变化后的叶节点重新合并上层包围范围，速度快，拓扑不变。物体长期大幅变形后，Sibling 包围范围可能严重重叠，遍历质量下降。

重建（Rebuild）允许重新分组。角色伸开双臂后，如果原来相邻的图元分散到身体两侧，沿用旧分组会让包围盒覆盖大片空白。此时可对照更新和重建后的节点访问量，再决定重建频率。拓扑变化超出接口允许的更新范围时，需要在追踪新几何前完成重建。

下表区分自建 BVH 和硬件接口能控制的操作。硬件加速结构通常只能指定构建偏好和更新选项，具体划分算法由实现决定。还要为临时缓冲留出空间，并在追踪前同步构建写入。

| 几何与运动类型 | 推荐构建 / 更新策略 | 帧内构建开销 | 遍历质量与工程注意点 |
| --- | --- | --- | --- |
| 静态场景网格 | 自建结构可用 SAH，硬件 BLAS 可优先追踪效率 | 构建集中在加载期 | 几何不变时可复用，支持压缩时可减少常驻内存 |
| 刚体移动实例 | 复用 BLAS，每帧仅更新或重建 TLAS | 很低 | 逆变换局部射线须保持 `t` 尺度一致，重点校验非均匀缩放 |
| 轻度变形 / 蒙皮网格 | 保持拓扑，逐帧执行 BLAS Refit | 较低 | 长期大幅拉伸会放大兄弟节点重叠，需配合质量监控 |
| 剧烈变形 / 拓扑增删 | 周期性或分帧异步 BLAS Rebuild | 中高 | 需预留 Scratch 临时缓冲与构建到追踪间的 UAV 屏障 |
| GPU 实时海量动态图元 | Morton 码排序并行构建 LBVH | 低至中 | 构建吞吐高，上层常结合局部优化缓解重叠 |

### 光追管线

以 DXR 或 Vulkan RT 的光追管线为例，一条射线会按图元类型和命中情况进入不同的着色器。

- 射线生成产生射线。
- Intersection 处理自定义图元。
- 任意命中处理 Alpha Test、透明或提前终止。
- 最近命中计算最近命中的材质/光照。
- Miss 处理环境。
- Callable 复用函数。

射线载荷携带辐亮度、路径权重、深度、随机状态等数据。Payload 越大，寄存器和内存压力越高。复杂材质和不同射线路径还会造成执行分歧。

内联射线查询在普通 Compute/像素着色器中主动遍历，控制流更直接，适合阴影/AO 等简单查询。完整管线更适合复杂 Hit 着色器和递归材质，但调度成本更高。

比较多个实例的最近命中时，所有交点都要用同一个射线参数 t。把世界射线的原点做逆变换，方向只乘逆变换的线性部分。保留变换后方向的长度，`localOrigin + t*localDirection` 就对应世界射线上参数为 t 的点。

让实例只沿 X 轴放大 2 倍，从世界原点沿正 X 轴发射单位射线。局部方向的 x 分量为 0.5，命中局部平面 `x=2` 时 `t=2/0.5=4`。若求交函数要求单位方向，就把查询区间两端都乘以 0.5，再把返回的局部参数 2 除以 0.5，得到可与其他实例比较的 4。

## 验证方法

- 用已知图元和解析结果测试 $t$、Barycentric 与法线。
- 测试平行射线、盒内起点、负方向、边界命中和极端场景尺度。
- 可视化 BVH 深度、叶节点图元数量、包围盒重叠率 和访问热度。
- 比较 Median、SAH、LBVH 的构建时间、内存、节点访问次数 与射线时间。
- 分开统计 BLAS/TLAS 构建、更新、Trace 和着色器成本。
- 对 Alpha Test、负缩放实例、蒙皮网格和起点 Bias 做回归。

## 相关主题

**试一试**　4 个图元装在 `6×1×1` 的父盒里。两子盒半表面积都是 11 时，把这次划分做下去合算吗？

> [!question]- 展开看推理
> 不划算。父盒半表面积 13，划分代价为 $1+(2×11+2×11)/13=57/13≈4.38$，高于直接测 4 个图元的代价 4。原因是两个子盒高度重叠，同一条射线可能两边都要访问，两个面积比之和也因此超过 1。此时应停止分割、保留叶子。

**接着读**　[[12_光线追踪/实时光追采样|实时光追采样]]　·　[[00_知识库说明/知识地图#实时光线追踪|回到专题自测]]

- [[01_数学与采样/空间变换|空间变换]]
- [[12_光线追踪/实时光追采样|实时光追采样]]、[[12_光线追踪/光追降噪|光追降噪]]、[[12_光线追踪/ReSTIR|ReSTIR]]
- [[16_编程与数据结构/算法与数据结构导读|算法与数据结构导读]]

## 参考资料

- [PBRT 4e §7.3，Bounding Volume Hierarchies](https://www.pbr-book.org/4ed/Primitives_and_Intersection_Acceleration/Bounding_Volume_Hierarchies)　BVH 分区、构建和遍历。实例空间射线参数按仿射变换推导。
- GAMES 101 深度解析：BVH 与 SAH，《[知乎专栏](https://zhuanlan.zhihu.com/p/475966001)》（表面积启发式的代价比较与分桶加速）。
- 剖析虚幻渲染体系：实时光线追踪与 ReSTIR，《[知乎专栏](https://zhuanlan.zhihu.com/p/563715055)》（TLAS/BLAS 两级加速结构与遍历接入）。
