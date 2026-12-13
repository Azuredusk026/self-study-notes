# Nanite几何选择与流送

相机靠近石墙，细节页面还在加载。此时隐藏粗层会在墙上留下空洞。Nanite 需要同时检查屏幕误差和页面驻留状态，才能确定本帧绘制哪些几何簇。

假设一组细节需要 3 页数据，目前只有 2 页驻留。还差 1 页时，即使粗层误差已经超过阈值，本帧也要保留它来覆盖墙面。
等第 3 页安装完成，整组细节才具备替换条件。若相机此时已经后退，粗层误差重新达标，渲染器仍可选择粗层。

## 版本与证据范围

层级构建和流送依据Epic的2021年Nanite公开演讲，功能约束采用UE5.4官方Nanite文档；2026-10-22核读。演讲描述当时实现，本文参考算法只模拟覆盖关系，不作为UE5.4或更新版本源码的逐行实现。

## Nanite的几何预算

Nanite 是 Unreal 的虚拟化几何系统。核心思想是把高密度三角形预处理成 Cluster 层级，根据当前视点选择满足屏幕空间误差的局部几何，并按需流送所需 Page。

可用细节受导入几何、磁盘、内存、流送、材质和像素预算共同约束。相机靠近时能够请求更细数据，前提是这些细节已由构建阶段生成。

## 簇组与简化层级

### 锁定组边界并简化内部几何

若独立简化每个簇，要么边界裂开，要么永久锁住边界导致高层 LOD 仍保留大量三角形。

Nanite 的公开设计以簇组为简化单元：

1. 把一组簇合成簇组；
2. 锁住簇组外边界；
3. 对簇组内部整体简化；
4. 把简化结果重新聚类；
5. 在更高层重复。

不同层的组边界会重新划分，父子关系由一对一树扩展为局部多对多的 DAG。这样能在保持某次简化边界水密的同时，避免同一边永久被锁住。

具体簇数量、三角形上限和内部布局会随引擎版本变化，理解时应关注职责，不把示例数字当接口保证。

### 向父级传递误差和包围范围

下面是一段 C++ 参考实现，输入子簇在物体空间（米）下的 LOD 包围球与简化几何误差，展示簇组节点布局以及构建期保证误差单调递减与包围球严格嵌套的父级传播逻辑：

```cpp
// @title: 定义簇组节点并处理空子节点集合 | C++ 机制片段
struct Vec3 { float x, y, z; };

struct alignas(16) ClusterDagNode {
    Vec3     lodBoundCenterOS; // 物体空间 LOD 包围球中心 (米)
    float    lodBoundRadiusOS; // 物体空间 LOD 包围球半径 (米)
    float    lodErrorOS;       // 物体空间几何误差上界 (米)
    uint32_t groupId, pageIndex, childCount;
};

void FinalizeGroupParentBoundsAndError(
    ClusterDagNode& parent, float simplifyErrorOS,
    const std::vector<ClusterDagNode>& children)
{
    if (children.empty()) { parent.lodErrorOS = std::max(simplifyErrorOS, 0.0f); return; }
    Vec3 sum{0.0f, 0.0f, 0.0f};
```

存在子节点时，先用各球心的平均位置确定父球心。半径需要覆盖最远的子球边界，父级误差还要覆盖最大的子级误差。

```cpp
// @title: 计算父级包围球和几何误差上界 | C++ 机制片段
    float maxChildError = 0.0f;
    for (const auto& c : children) {
        sum.x += c.lodBoundCenterOS.x; sum.y += c.lodBoundCenterOS.y; sum.z += c.lodBoundCenterOS.z;
        maxChildError = std::max(maxChildError, c.lodErrorOS);
    }
    float invN = 1.0f / static_cast<float>(children.size());
    Vec3 center{sum.x * invN, sum.y * invN, sum.z * invN};
    float radius = 0.0f;
    for (const auto& c : children) {
        float dx = center.x - c.lodBoundCenterOS.x;
        float dy = center.y - c.lodBoundCenterOS.y;
        float dz = center.z - c.lodBoundCenterOS.z;
        radius = std::max(radius, std::sqrt(dx * dx + dy * dy + dz * dz) + c.lodBoundRadiusOS);
    }
    parent.lodBoundCenterOS = center;
    parent.lodBoundRadiusOS = radius;
    parent.lodErrorOS       = std::max(simplifyErrorOS, maxChildError); // 保持父误差上界单调覆盖子级
}
```

## 屏幕误差与层级切面

### 估算投影误差

每个节点记录简化误差和包围范围。对透视相机，一个便于理解的近似是`errorPixels ≈ errorWorld * H / (2*z*tan(fovY/2))`：`H`为像素高度，`z`为沿相机前向轴测得的正视空间深度，`fovY`为竖直视场角。这个公式假定误差相对距离很小；保守实现要用误差包围体、最近距离与近裁剪条件，不能仅用中心点距离作为保证。

例如竖直视场角90度、高度1080像素，世界误差0.01米，距离10米时投影约为0.54像素；靠近到5米就变成1.08像素。阈值为1像素时，同一粗层在远处可用，近处需要细分。若包围体最近点距离只有2米，使用中心10米会明显低估误差，因此这个中心数值例只能说明尺度，不能替代保守选择。

### 选择覆盖表面的节点

选择出的节点集合形成层级切面（Cut）：覆盖需要绘制的表面，并避免父子重复绘制。设屏幕阈值为τ，公开演讲中的局部选择条件为`parentError > τ && clusterError <= τ`。父级误差大到不能使用，当前簇又足够精细时，选择就在两者之间切开。

该条件要求沿层级从粗到细误差不增加。如果父误差为2、子误差为4，阈值为3，父级已经满足而子级反而不满足，局部判断可能产生空洞或重叠。构建阶段需要同时保证误差沿层级单调递减，并使投影误差所用的包围范围满足相应嵌套关系，才能保持不同视点下的选择一致。公开演讲第65—70页区分了LOD关系DAG与用于加速候选查询的包围层级。

相邻区域可选不同细节层，产生视点相关LOD。过渡稳定性受误差度量、边界构造、时间滞后和像素覆盖共同制约，细节切换时仍可能存在细微突跳。

## Nanite剔除与光栅化

### 排除不可见的簇

运行时先用层级包围体减少需要检查的簇，再做实例与簇的视锥、背面和遮挡剔除。

### 按投影尺寸选择光栅化路径

大三角形适合硬件 Rasterizer。极小三角形在固定 Rasterizer 中会受 Quad/Setup 效率影响，Compute Software Raster 可能更合适。实现可以按投影三角形尺寸选择路径，最终写入统一 Visibility/Depth 表示。

路径成本取决于三角形尺寸、覆盖、原子写、硬件和具体实现；选择阈值需要在目标设备上测量。

下面是一段 HLSL 机制片段，输入屏幕像素空间三角形顶点 `v0/v1/v2`（`xy` 为像素坐标、`z` 为 Reverse-Z 深度 `[0, 1]`）与软件光栅跨度阈值 `swMaxSpanPx`，展示光栅路径分流判定以及通过 64 位原子最大值将深度与 `(clusterIdx, triIdx)` 打包写入统一可见性缓冲的过程：

```hlsl
// @title: 按屏幕跨度选择光栅路径并排除退化三角形 | HLSL 机制片段
RWTexture2D<uint64_t> gVisDepthBuffer; // 高32位 Reverse-Z 深度，低32位可见性载荷

bool ShouldUseSoftwareRaster(float2 v0, float2 v1, float2 v2, float swMaxSpanPx)
{
    float2 span = max(v0, max(v1, v2)) - min(v0, min(v1, v2));
    return max(span.x, span.y) <= swMaxSpanPx;
}

float EdgeFn(float2 a, float2 b, float2 p) { return (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x); }

void SoftwareRasterWriteTri(
    float3 v0, float3 v1, float3 v2, uint2 viewportPx, uint clusterIdx, uint triIdx)
{
    float area2 = EdgeFn(v0.xy, v1.xy, v2.xy);
    if (area2 <= 1e-6f || viewportPx.x == 0u || viewportPx.y == 0u) return; // 背面与退化保护
```

进入软件光栅化后，先把包围矩形裁到视口内。对通过边函数测试的像素，把反向深度放在高位，簇号和三角形号放在低位。

```hlsl
// @title: 逐像素测试覆盖并原子写入深度与可见性 | HLSL 机制片段
    int2 pMin = max(int2(0, 0), (int2)floor(min(v0.xy, min(v1.xy, v2.xy))));
    int2 pMax = min(int2(viewportPx) - 1, (int2)ceil(max(v0.xy, max(v1.xy, v2.xy))));
    uint visPayload = (clusterIdx << 7u) | (triIdx & 0x7Fu); // 单簇编码最多 128 个三角形
    for (int y = pMin.y; y <= pMax.y; ++y) {
        for (int x = pMin.x; x <= pMax.x; ++x) {
            float2 p = float2(x + 0.5f, y + 0.5f);
            float e0 = EdgeFn(v1.xy, v2.xy, p), e1 = EdgeFn(v2.xy, v0.xy, p), e2 = EdgeFn(v0.xy, v1.xy, p);
            if (min(e0, min(e1, e2)) < 0.0f) continue;
            float depth = saturate((e0 * v0.z + e1 * v1.z + e2 * v2.z) / area2);
            uint64_t packed = (uint64_t(asuint(depth)) << 32u) | uint64_t(visPayload);
            InterlockedMax(gVisDepthBuffer[uint2(x, y)], packed);
        }
    }
}
```

## 页面流送与虚拟化

### 调度页面请求

精细簇数据按页面存储。粗层级常驻，细节按视图请求流送。请求从 GPU 可见性产生，经 CPU/IO 调度加载到 GPU 页面池。

需要处理：

- 页面驻留与逐出；
- 请求去重与优先级；
- 相机瞬移的峰值；
- 缺页时回退父级；
- 压缩与 GPU 解码；
- 多视图、阴影和反射带来的额外需求。

页面池有固定驻留预算，新增请求会与已有内容竞争。粗层常驻让缺页时仍有可绘制结果，细层则按优先级进入预算。

### 转码与安装顺序

2021 年公开实现用当前页或父页引用消除重复顶点，并对磁盘数据使用适合字节压缩的编码；GPU转码在安装时还原渲染表示。压缩率、随机访问粒度和解压吞吐需要一起设计：页面太大增加无效传输，页面太小会放大请求、元数据和 IO 开销。

页面完成读取以后还需要安装、转码并修补GPU侧索引。2021年公开实现把磁盘表示与渲染内存表示分开：前者针对压缩体积，后者针对随机访问和快速解码。父页面引用必须在子页面解码以前可用。具体存储API和解压路径属于目标平台实现，不能从“GPU转码”推定一定使用DirectStorage。

观察几何选择中的两个判断。屏幕误差决定需要多细的几何，整组页面的驻留状态决定本帧能画到哪一层。

```mermaid
flowchart TD
    Build["离线构建\n簇组锁边简化 + 交替重划分 DAG\n单调误差与嵌套包围体"] --> Trav["运行时层级遍历\n视锥、背面锥与 Hi-Z 剔除"]
    Trav --> Cut{"局部切面判定\nparentError 大于 τ 且 clusterError ≤ τ"}
    Cut -->|"父级已达标"| Stop["停止细分并跳过子节点"]
    Cut -->|"满足切面或叶节点"| Emit["发射可见簇"]
    Cut -->|"需更细层"| Res{"目标簇组整组页面\n是否已全部驻留"}
    Res -->|"全部驻留"| Child["继续遍历子簇"]
    Res -->|"存在缺页"| Fall["保留父级绘制并提交缺页请求\n(防空洞与重复覆盖)"]
    Fall --> Stream["CPU / IO 请求去重与优先级调度"]
    Stream --> Install["页面池驻留与 GPU 转码安装\n保证父页先于子页可用"]
    Install -.->|"下一帧更新驻留表"| Trav
    Emit --> Rast{"按投影三角形尺寸分流"}
    Rast -->|"大三角形"| HW["硬件光栅化"]
    Rast -->|"微三角形"| SW["Compute 软件光栅化"]
    HW --> Vis["统一 Visibility / Depth 缓冲"]
    SW --> Vis
```

*Fig. 01 · 流程图：细节缺页时保留可绘制的父级并提交页面请求，后续遍历根据更新后的驻留表重新选择几何。*

### 组完整性与缺页回退

细簇与父簇可能交叠，替换单位因此是完整组。假设父级覆盖左、右两部分，左子簇已驻留、右子簇未驻留：只画左子簇并隐藏父级会漏掉右半；同时画左子簇和完整父级又会重复覆盖左半。合法选择是暂时画父级，并请求右子簇所在页面，等整组可用后一起替换。

2021年演讲第122—127页据此要求流送切面也保持合法，页面安装和逐出都可能改变组完整性。请求队列还会更新已经驻留页面的优先级，避免把当前仍重要的数据当作冷数据逐出。相机瞬移先改变请求集合，细节到达仍有反馈、IO和安装延迟，粗层回退承担这段时间的表面覆盖。

下面是一段 C++ 参考实现，输入 GPU 反馈的页面请求 `(pageId, priority)`（无量纲屏幕误差权重）与簇组依赖表，展示请求去重与热页优先级刷新、父页前置驻留检查，以及整组页面齐备后的状态切换逻辑：

```cpp
// @title: 合并同页请求并保留最高优先级 | C++ 机制片段
struct PageState {
    uint32_t parentPageId;     // 根页无父页依赖时记为 UINT32_MAX
    uint64_t lastTouchedFrame;
    float    priority;
    bool     resident;
};
struct ClusterGroupResidency { std::vector<uint32_t> requiredPages; bool groupReady = false; };

void SubmitOrRefreshPageRequest(
    std::vector<PageState>& pages, std::unordered_map<uint32_t, float>& pendingIO,
    uint32_t pageId, float priority, uint64_t frameIndex)
{
    if (pageId >= pages.size()) return;
    PageState& st = pages[pageId];
    st.lastTouchedFrame = frameIndex;
    st.priority         = std::max(st.priority, priority); // 刷新已驻留热页优先级，避免冷数据逐出
    if (!st.resident) {
        float& queued = pendingIO[pageId]; // 同页多视图请求按最大优先级去重合并
        queued = std::max(queued, priority);
    }
}
```

页面到达后先核对父页是否驻留。完成当前页安装后，还要逐页检查所属簇组的依赖。

```cpp
// @title: 检查父页并更新整组就绪状态 | C++ 机制片段
bool TryInstallPageAndUpdateGroup(
    std::vector<PageState>& pages, ClusterGroupResidency& group, uint32_t pageId)
{
    if (pageId >= pages.size()) return false;
    uint32_t parentId = pages[pageId].parentPageId;
    if (parentId != UINT32_MAX && (parentId >= pages.size() || !pages[parentId].resident)) return false;
    pages[pageId].resident = true; // 父页驻留后才允许子页解码安装并刷新整组就绪位
    group.groupReady = std::all_of(group.requiredPages.begin(), group.requiredPages.end(),
        [&](uint32_t pid) { return pid < pages.size() && pages[pid].resident; });
    return group.groupReady;
}
```

### 层级选择的算法轮廓

以下通用层级切面选择伪代码用于说明覆盖和细节选择逻辑，与 Nanite 源码逐行实现相互独立。输入节点保存屏幕误差、子节点和驻留信息，输出是互不重复的绘制集合。

```text
// @title: 按屏幕误差和驻留状态选择绘制节点 | 伪代码
Select(node, view):
    if ConservativelyInvisible(node.bounds, view): return
    error = ProjectError(node.error, node.bounds, view)
    if error <= threshold or node.hasNoChildren:
        Emit(node)
        return
    if AllRequiredChildrenResident(node):
        for child in node.children:
            Select(child, view)
    else:
        RequestMissingPages(node)
        EmitResidentFallback(node)
```

真实 DAG 选择还需处理组边界、父子误差一致性和多视图请求。缺页时保留可绘制粗层，不能直接省略表面。用逐级阈值变化检验覆盖完整，并检查父子不会同时重叠绘制。

下面是一段 C++ 最小参考实现，输入世界误差与包围球半径（单位：米）、沿相机前向轴为正的包围球中心深度 `boundCenterZ`、近裁剪面深度 `nearPlaneZ` 与视口像素高度，先用包围球最近深度保守估算屏幕像素误差，再依据单调切面与整组驻留状态返回选择决策：

```cpp
// @title: 用包围球最近深度估计像素误差 | C++ 机制片段
struct ClusterCutInput {
    float clusterErrorWS, parentErrorWS;
    float boundCenterZ, boundRadiusWS;
    bool  allChildrenResident, isLeaf;
};

enum class CutDecision { Skip, EmitCluster, TraverseChildren, RequestAndEmitFallback };

float ProjectErrorPixelsConservative(
    float errorWS, float centerZ, float radiusWS,
    float nearZ, float viewportHeightPx, float tanHalfFovY)
{
    // 采用包围球最近深度，防止以球心距离低估近处屏幕误差
    float nearestZ = (centerZ - radiusWS > nearZ) ? (centerZ - radiusWS) : nearZ;
    return errorWS * viewportHeightPx / (2.0f * nearestZ * tanHalfFovY);
}
```

父级和当前簇都要换算到像素单位。若当前簇仍然过粗，只有子级全部驻留时才继续遍历，否则保留粗层并请求缺页。

```cpp
// @title: 比较两级误差并决定绘制或继续细分 | C++ 机制片段
CutDecision EvaluateClusterCut(
    const ClusterCutInput& n, float nearZ,
    float viewportHeightPx, float tanHalfFovY, float thresholdPx)
{
    float parentErr = ProjectErrorPixelsConservative(
        n.parentErrorWS, n.boundCenterZ, n.boundRadiusWS, nearZ, viewportHeightPx, tanHalfFovY);
    float clusterErr = ProjectErrorPixelsConservative(
        n.clusterErrorWS, n.boundCenterZ, n.boundRadiusWS, nearZ, viewportHeightPx, tanHalfFovY);

    if (parentErr <= thresholdPx) return CutDecision::Skip; // 父级已满足精度
    if (clusterErr <= thresholdPx || n.isLeaf) return CutDecision::EmitCluster;
    return n.allChildrenResident ? CutDecision::TraverseChildren
                                 : CutDecision::RequestAndEmitFallback;
}
```

## 材质、透明与动态几何

高密度可见性管线对不透明/Masked 几何最自然。透明排序、像素深度偏移、任意顶点位移和复杂变形会破坏预计算包围体、层级与可见性假设。

UE5.4文档的Materials节支持Opaque与Masked，并规定不支持的混合类型有替代材质和日志提示；Geometry节把WPO列为有限支持，要求控制位移范围，骨骼动画与Morph Target另列为不支持。这里是5.4文档范围，其他版本按对应文档与项目验证，不能沿用为永久限制。

传统 LOD、Skeletal Mesh、Impostor 和普通 Raster Pipeline 仍然需要，与虚拟化几何混合存在。

| 对比维度 | Nanite 虚拟化几何 | 传统离散 LOD 与常规光栅管线 | 核心约束与工程选型依据 |
|---|---|---|---|
| 细节选择粒度 | 局部簇组 DAG 切面，按像素误差逐区选层 | 整对象切换离散网格层 | Nanite 要求构建期误差单调递减与包围体嵌套，确保切面水密 |
| 数据驻留与流送 | 粗层常驻 + 细层按页异步流送与 GPU 转码 | 按对象整级 LOD 加载驻留 | Nanite 以完整簇组替换，缺页回退父级并保证父页先于子页安装 |
| 光栅化分流 | 大三角走硬件光栅，微三角走 Compute 软件光栅 | 统一走硬件光栅化管线 | 均写入统一深度或可见性表示，分流阈值须在目标设备实测 |
| 材质与动态形变 (UE5.4) | 支持 Opaque 与 Masked；WPO 属有限支持 | 完整支持半透明排序、骨骼蒙皮、Morph 与任意位移 | UE5.4 中半透明、骨骼动画与 Morph Target 由传统管线承担，二者混合共存 |

## 验证方法

- 使用 Nanite 可视化查看层级选择、实例与 cluster 数量。
- 固定镜头记录 流送请求，再瞬移检查粗层回退和细节恢复。
- 对 Masked、位移、动态几何和阴影分别按目标 UE 版本验证。
- 记录 GPU剔除、光栅化、材质和页面池 成本。

下面是一段 HLSL 机制片段，以帧级无符号计数缓冲 `gDiagStats`（单位：簇/请求个数）与请求队列容量 `reqCap` 为输入，用于采集硬件与软件光栅分流数、缺页回退次数及队列溢出诊断指标：

```hlsl
// @title: 定义光栅化计数器和缺页请求队列 | HLSL 机制片段
struct NaniteDiagStats {
    uint traversedNodes;    // 层级遍历访问节点总数
    uint culledClusters;    // 视锥、背面锥与 Hi-Z 拒绝簇数
    uint hwRasterClusters;  // 分流至硬件光栅器的簇数
    uint swRasterClusters;  // 分流至软件光栅器的簇数
    uint fallbackEmits;     // 因整组缺页触发父级回退的次数
    uint streamReqCursor;   // 原子申请游标（提交前钳位至 reqCap）
    uint streamReqDropped;  // 超出请求队列容量的溢出次数
};

RWStructuredBuffer<NaniteDiagStats> gDiagStats;
RWStructuredBuffer<uint>            gPageRequestQueue;
```

每个簇按所走的光栅路径累加计数。发生缺页回退时再申请请求槽位，超出容量的请求另行计数。

```hlsl
// @title: 统计光栅分流、缺页回退与请求溢出 | HLSL 机制片段
void RecordClusterOutcome(bool useSwRaster, bool isFallback, uint missingPageId, uint reqCap)
{
    if (useSwRaster) InterlockedAdd(gDiagStats[0].swRasterClusters, 1u);
    else             InterlockedAdd(gDiagStats[0].hwRasterClusters, 1u);

    if (!isFallback) return;
    InterlockedAdd(gDiagStats[0].fallbackEmits, 1u);

    uint slot;
    InterlockedAdd(gDiagStats[0].streamReqCursor, 1u, slot);
    if (slot < reqCap) {
        gPageRequestQueue[slot] = missingPageId;
    } else {
        InterlockedAdd(gDiagStats[0].streamReqDropped, 1u);
    }
}
```

## 参考实验与证据

[CPU参考模型](../examples/revision_22_26/reference.py)的`select_cut`用树模拟完整组替换：子项全驻留时取子项，缺一项时保留父项并发出请求，阈值相等时保留当前项。2026-10-22执行`python 知识库/examples/revision_22_26/test_reference.py`，21项通过，其中3项属于切面覆盖。真实DAG、多视图、误差传播、压缩页安装与Nanite运行均未包含，完整引擎运行和GPU性能尚未验证。

## 相关主题

- [[02_GPU与光栅化管线/Geometry Shader]]、[[02_GPU与光栅化管线/Stream Output]]
- [[08_几何与网格/网格数据与GPU访问]]
- [[08_几何与网格/LOD选择]]、[[08_几何与网格/Heightfield地形]]、[[15_资产与工具管线/程序化资产生成]]、[[08_几何与网格/植被包裹法线]]、[[15_资产与工具管线/WFC]]
- [[13_渲染架构/Draw Call与合批]]
- [[14_性能分析与优化/帧瓶颈诊断]]

- [[26_GPU驱动与虚拟几何/GPU-Driven Rendering]]

## 参考资料

- Brian Karis、Rune Stubbe、Graham Wihlidal，[Nanite: A Deep Dive](https://advances.realtimerendering.com/s2021/Karis_Nanite_SIGGRAPH_Advances_2021_final.pdf)，SIGGRAPH 2021。PDF第30页流送切面，第34—35页交替组边界，第65—70页单调误差与局部LOD选择，第122—127页组完整性与请求，第129、138、140页双表示、GPU转码和父页引用；2026-10-22读取原PDF对应页。
- Epic Games，[UE5.4 Nanite Virtualized Geometry](https://dev.epicgames.com/documentation/en-us/unreal-engine/nanite-virtualized-geometry-in-unreal-engine?application_version=5.4)，Supported Features、Nanite Stats Command、Controlling Nanite Streaming Pool Size；2026-10-22核读。功能限制、观察入口和预算范围由此核对。
