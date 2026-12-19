# Nanite几何选择与流送

*[[00_知识库说明/知识地图#网格与远景细节|网格与远景细节专题]]　·　入门读 [[08_几何与网格/网格数据与GPU访问|网格数据与 GPU 访问]]*

高模资产一旦真的拿到运行时，就碰到一个两难：整块资产只能按一个精度画。远看一面石墙，只要轮廓和大的凹凸正确，刻出每一道石缝的三角形就几乎不会改变画面。走到墙边，同一道缝会占据许多像素。若整面墙一起切换细节等级，镜头旁边的一小块就可能让远处也画出大量细节。

Nanite 是 Unreal 的**虚拟化几何系统**。它预先把高密度网格分成小块，称为簇（Cluster），再为同一片表面准备不同精度的表示。运行时依据视图选择要画的簇，细节数据按页载入。[[26_GPU驱动与虚拟几何/GPU-Driven Rendering|GPU-Driven Rendering]] 介绍 GPU 如何筛选可见几何并生成绘制工作。为了让后面的数字能互相比对，先约定度量：误差与包围体一律在物体空间以米记录，屏幕误差统一按像素计；投影近似式沿用竖直视场角 90°、视口高 1080 px；下面所有"帧 1／帧 2／帧 3"都指同一机位的连续三帧。顺着一次挂墙近看的过程，会依次出现五个问题：

1. **简化后的两块石头沿共享边裂开**：簇边界被锁死，远处反而留着大量本可删除的三角形。
2. **父级被判为足够精细，子层却还要求细分**：父子误差沿层级不单调，切面出现空洞或重叠。
3. **近处需要细簇，但那一页还没装进来**：只能退回粗层并回退父级，否则画面缺一块。
4. **粗层和细层同时被画出来**：替换以"整组页面"为单位，组内缺一页就不能替换。
5. **微三角形在硬件光栅器上大量浪费**：按投影尺寸分流到 Compute 软件光栅化，并用 64 位原子写同时更新深度与图元号。

## Nanite的几何预算

先看几何简化会让轮廓偏移多远。把偏移投影到屏幕，就能判断当前距离下能否看出差别。误差太大时才需要更精细的几何。接着还要查所需数据是否已经驻留，最后才决定本帧画哪一层。

细节受源网格、磁盘读取、显存和绘制时间共同限制。即使只画很少的三角形，昂贵的材质仍可能占去大部分 GPU 时间。下文用 Epic 在 2021 年公开的设计解释层级和流送，材质支持范围按 UE 5.4 说明。示例用简化模型演示选择条件。

## 簇组与简化层级

### 锁定组边界并简化内部几何

假设左右两块石头共享一条边。左边简化时删掉了边上的顶点，右边仍沿着原来的折线绘制，两侧就可能裂开。若每一条簇边界都永久保留，远处石墙又会留下大量本可删除的三角形。

把相邻簇放在同一组内简化，原来的接缝就成了组内边，可以一起调整。只需在这次简化期间保护整组的外轮廓。

1. 把一组簇合成簇组。
2. 锁住簇组外边界。
3. 对簇组内部整体简化。
4. 把简化结果重新聚类。
5. 在更高层重复。

简化后的三角形会重新划分到多个簇里，一个粗簇可能对应多个细簇，一个细簇也可能与多个粗簇相关。这样的层级可以表示成有向无环图（DAG）。

对石墙而言，第一次分组时保留的那条边，下一层可能正好落进组内。这样既能在当前层拼接相邻区域，也给更粗的层级留下继续简化的空间。

### 向父级传递误差和包围范围

层级建起来后，父节点必须忠实地覆盖子节点，否则运行时判断会互相打架。

父级包围球必须包住所有子球，父级记录的简化误差也要大于或等于子级误差。否则父级可能被判为足够精细，细层却仍要求继续细分。下面的 C++ 示例在物体空间计算，两种长度都用米表示。

*定义簇组节点并处理空子节点集合（C++ 片段）*

```cpp
// @title: 簇组节点 | 物体空间记录包围球、误差上界与页面索引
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

*计算父级包围球和几何误差上界（C++ 片段）*

```cpp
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

层级对了，接下来决定"画到哪一层"。这是整个系统里最容易被近似式坑到的一步。

### 估算投影误差

每个节点记录简化误差和包围范围。对透视相机，一个便于理解的近似是`errorPixels ≈ errorWorld * H / (2*z*tan(fovY/2))`，`H`为像素高度，`z`为沿相机前向轴测得的正视空间深度，`fovY`为竖直视场角。这个公式假定误差相对距离很小。保守实现要用误差包围体、最近距离与近裁剪条件，不能仅用中心点距离作为保证。

例如竖直视场角90度、高度1080像素，世界误差0.01米，距离10米时投影约为0.54像素。靠近到5米就变成1.08像素。阈值为1像素时，同一粗层在远处可用，近处需要细分。若包围体最近点距离只有2米，使用中心10米会明显低估误差，因此这个中心数值例只能说明尺度，不能替代保守选择。

### 选择覆盖表面的节点

选择出的节点集合形成**层级切面**（Cut），覆盖需要绘制的表面，并避免父子重复绘制。设屏幕阈值为τ，公开演讲中的局部选择条件为`parentError > τ && clusterError <= τ`。父级误差大到不能使用，当前簇又足够精细时，选择就在两者之间切开。

该条件要求沿层级从粗到细误差不增加。如果父误差为2、子误差为4，阈值为3，父级已经满足而子级反而不满足，局部判断可能产生空洞或重叠。构建阶段需要同时保证误差沿层级单调递减，并使投影误差所用的包围范围满足相应嵌套关系，才能保持不同视点下的选择一致。公开演讲第65—70页区分了LOD关系DAG与用于加速候选查询的包围层级。

相邻区域可选不同细节层，产生视点相关LOD。过渡稳定性受误差度量、边界构造、时间滞后和像素覆盖共同制约，细节切换时仍可能存在细微突跳。

在街角停下，沿墙挑两处同样深的石缝。用上面的参数，近处在 5 m，远处在 10 m。假设两处可以独立替换，各有一组常驻粗簇，换成细簇后误差都降到 0.002 m。此时只有近处超出 1 像素的预算，细化后近处的误差约为 `0.002×540/5=0.216` 像素。

跟踪近处石缝连续三帧的选择。假设细簇分在两页里，替换时两页缺一不可。

| 帧 | 已安装的细页 | 希望画的层级 | 实际画的层级 | 屏幕误差 |
|---|---|---|---|---|
| 1 | 无 | 细 | 粗 | 1.08 像素 |
| 2 | 第一页 | 细 | 粗 | 1.08 像素 |
| 3 | 两页 | 细 | 细 | 0.216 像素 |

再试一次，在第三帧前退到 10 m。即使两页都到了，粗簇也只差 0.54 像素，可以继续画粗层。这样就能区分两种看似相同的远景墙面。前一次第二帧还在等数据，后一次第三帧已经满足画面要求。调试时把目标层级、缺页和实际绘制的簇分开显示，能看出细节究竟在哪一步被舍去了。

## Nanite剔除与光栅化

选层决定"画多细"，剔除决定"画哪些簇"，光栅化路径决定"用什么画"。三者串在同一条管线上。

### 排除不可见的簇

运行时先用层级包围体减少需要检查的簇，再做实例与簇的视锥、背面和遮挡剔除。

### 按投影尺寸选择光栅化路径

大三角形适合硬件 Rasterizer。极小三角形在固定 Rasterizer 中会受 Quad/Setup 效率影响，Compute Software Raster 可能更合适。实现可以按投影三角形尺寸选择路径，最终写入统一 Visibility/Depth 表示。

路径成本取决于三角形尺寸、覆盖、原子写、硬件和具体实现。选择阈值需要在目标设备上测量。

下面的 HLSL 示例用三角形在屏幕上的跨度与阈值 `swMaxSpanPx` 比较，决定是否走软件光栅化。顶点 `v0/v1/v2` 的 xy 是像素坐标，z 使用 `[0,1]` 范围的反向深度。把深度放在高位，与 `(clusterIdx, triIdx)` 打包后，就能用一次 64 位原子最大值操作同时更新深度和可见图元编号。

*按屏幕跨度选择光栅路径并排除退化三角形（HLSL 片段）*

```hlsl
// @title: 光栅路径分流 | 屏幕跨度不超过阈值就走软件光栅化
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

*逐像素测试覆盖并原子写入深度与可见性（HLSL 片段）*

```hlsl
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

到这里，选层、剔除、光栅化都是纯计算；真正的困难在于数据不一定在手边。

### 调度页面请求

精细簇数据按页面存储。粗层级常驻，细节按视图请求流送。请求从 GPU 可见性产生，经 CPU/IO 调度加载到 GPU 页面池。

主视图、阴影和反射可能同时请求同一页。先按页号去重，再按优先级安排读取。相机突然移近石墙时，细节请求会集中到达。页面池装不下所有内容，就要决定哪些旧页可以逐出，并保留足以覆盖表面的粗层。

### 转码与安装顺序

磁盘上的页面优先考虑压缩体积，绘制时则要快速随机读取。2021 年公开的实现允许引用当前页或父页中的顶点来避免重复存储。读取完成后，先确保被引用的父页可用，再由 GPU 转码并修补索引。只有安装完成，绘制才能安全访问这些簇。

大页面可能带入用不到的几何，小页面会增加请求和元数据开销。具体存储接口取决于平台，仅凭 GPU 转码无法判断是否使用 DirectStorage。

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

*图 1　细节缺页时保留可绘制的父级并提交页面请求，后续遍历根据更新后的驻留表重新选择几何。*

### 组完整性与缺页回退

假设父级覆盖整块石头，左半边的细簇已经驻留，右半边还在加载。只画左边会漏掉右边，同时保留整个父级又会重复覆盖左边。需要等替换组依赖的页面全部安装完成，再一起替换。等待期间若相机已经后退，父级误差重新达标，即使细页到齐也可以继续画父级。

2021年演讲第122—127页据此要求流送切面也保持合法，页面安装和逐出都可能改变组完整性。请求队列还会更新已经驻留页面的优先级，避免把当前仍重要的数据当作冷数据逐出。相机瞬移先改变请求集合，细节到达仍有反馈、IO和安装延迟，粗层回退承担这段时间的表面覆盖。

GPU 反馈的每条请求包含页号 `pageId` 和由屏幕误差决定的优先级 `priority`。下面的 C++ 代码先合并重复请求并更新优先级，再查父页和簇组依赖。只有整组数据都可用，才允许替换原来的几何。

*合并同页请求并保留最高优先级（C++ 片段）*

```cpp
// @title: 请求去重与优先级刷新 | 同页多视图按最大优先级合并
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

*检查父页并更新整组就绪状态（C++ 片段）*

```cpp
// @title: 安装页面并刷新组就绪位 | 父页未驻留时拒绝安装子页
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

### 一次缺页会让多少细节退回去

把石头表面分四块，用 [select_cut](../examples/revision_22_26/reference.py) 追一次递归。每个节点后面写投影误差，单位为像素。叶子误差都取 0。阈值取 1，根始终驻留，每个子节点独占一页。

```text
                R  6
             /        \
          L  3         D  2
        /     \       /    \
       A       B     C      E
```

假设只有 B 缺页。R 检查直接孩子 L、D，两者齐全，继续递归。到 L 时 `missing` 为 `[B]`，`return [root], missing` 中的 `root` 此刻就是 L。D 能换成 C 和 E。两次 `extend` 分别合并本帧绘制项和请求项，输出 `[L,C,E]` 和 `[B]`。按叶子所占区域计数，四块都只画一次。

```python
nodes = {k: (0, []) for k in 'ABCE'}
nodes.update(R=(6, ['L','D']), L=(3, ['A','B']), D=(2, ['C','E']))
draw, request = select_cut(nodes, 'R', set(nodes) - {'B'}, 1)
```

再让 D 缺页，即使 C、E 还在内存，R 也会直接返回 `[R]` 和 `[D]`，这一轮甚至不会访问 L。若把递归中的 `root` 固定写成 R，第一次测试会得到 `[R,C,E]`，右侧就画了两遍。这个树模型便于逐块检查覆盖。真实簇组还会跨页、共享依赖，必须按实际替换组判断完整性。

### 层级选择的算法轮廓

以下通用层级切面选择伪代码用于说明覆盖和细节选择逻辑，与 Nanite 源码逐行实现相互独立。输入节点保存屏幕误差、子节点和驻留信息，输出是互不重复的绘制集合。

*按屏幕误差和驻留状态选择绘制节点（伪代码）*

```text
// @title: 层级切面选择 | 缺页时保留粗层回退，绝不省略表面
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

下面是一段 C++ 示例代码，输入世界误差与包围球半径（单位为米）、沿相机前向轴为正的包围球中心深度 `boundCenterZ`、近裁剪面深度 `nearPlaneZ` 与视口像素高度，先用包围球最近深度保守估算屏幕像素误差，再依据单调切面与整组驻留状态返回选择决策。

*用包围球最近深度估计像素误差（C++ 片段）*

```cpp
// @title: 保守像素误差 | 用包围球最近深度，避免用球心低估近处误差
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

*比较两级误差并决定绘制或继续细分（C++ 片段）*

```cpp
// @title: 切面决策 | 父级已达标就跳过，子级未齐就回退父级并请求缺页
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

数据与层级都安排好了，最后要交代这套系统画不了什么。

高密度可见性管线对不透明/Masked 几何最自然。透明排序、像素深度偏移、任意顶点位移和复杂变形会破坏预计算包围体、层级与可见性假设。

UE5.4文档的Materials节支持Opaque与Masked，并规定不支持的混合类型有替代材质和日志提示。Geometry节把WPO列为有限支持，要求控制位移范围，骨骼动画与Morph Target另列为不支持。这里是5.4文档范围，其他版本按对应文档与项目验证，不能沿用为永久限制。

传统 LOD、Skeletal Mesh、Impostor 和普通 Raster Pipeline 仍然需要，与虚拟化几何混合存在。

| 对比维度 | Nanite 虚拟化几何 | 传统离散 LOD 与常规光栅管线 | 核心约束与工程选型依据 |
|---|---|---|---|
| 细节选择粒度 | 局部簇组 DAG 切面，按像素误差逐区选层 | 整对象切换离散网格层 | Nanite 要求构建期误差单调递减与包围体嵌套，确保切面水密 |
| 数据驻留与流送 | 粗层常驻 + 细层按页异步流送与 GPU 转码 | 按对象整级 LOD 加载驻留 | Nanite 以完整簇组替换，缺页回退父级并保证父页先于子页安装 |
| 光栅化分流 | 大三角走硬件光栅，微三角走 Compute 软件光栅 | 统一走硬件光栅化管线 | 均写入统一深度或可见性表示，分流阈值须在目标设备实测 |
| 材质与动态形变 (UE5.4) | 支持 Opaque 与 Masked。WPO 属有限支持 | 完整支持半透明排序、骨骼蒙皮、Morph 与任意位移 | UE5.4 中半透明、骨骼动画与 Morph Target 由传统管线承担，二者混合共存 |

## 验证方法

- 使用 Nanite 可视化查看层级选择、实例与 cluster 数量。
- 固定镜头记录 流送请求，再瞬移检查粗层回退和细节恢复。
- 对 Masked、位移、动态几何和阴影分别按目标 UE 版本验证。
- 记录 GPU剔除、光栅化、材质和页面池 成本。

下面的 HLSL 示例用 `gDiagStats` 逐帧统计走硬件和软件光栅化的簇数。缺页时还要记录回退次数，以及超过请求队列容量 `reqCap` 的请求数。这样就能区分页面尚未到达和请求根本没排进去两种情况。

*定义光栅化计数器和缺页请求队列（HLSL 片段）*

```hlsl
// @title: 诊断计数器 | 分开统计光栅分流、缺页回退与请求溢出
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

*统计光栅分流、缺页回退与请求溢出（HLSL 片段）*

```hlsl
// @title: 记录簇结局 | 回退时申请请求槽位，超容量另计一次溢出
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

### 用缺页场景检查表面覆盖

[CPU 参考模型](../examples/revision_22_26/reference.py) 的 `select_cut` 用树模拟整组替换。用 `python 知识库/examples/revision_22_26/test_reference.py` 对照三种情况。子项全部可用且需要细化时选择子项，缺一项时保留父项并请求缺页，误差刚好满足阈值时保留当前项。真实簇组还可能共享父节点，多视图、页面安装与逐出需要在引擎里观察。

## 相关主题

**试一试**　相机靠近石墙，需要的精细几何还未加载时，为什么不能直接丢掉父层网格？

> [!question]- 展开看推理
> 子层没有全部就绪就隐藏父层可能留下孔洞。先保留能完整覆盖该区域的较粗几何，等细节到齐再替换。

[[00_知识库说明/知识地图#网格与远景细节|返回专题，选择其他读法]]

- [[02_GPU与光栅化管线/Geometry Shader|Geometry Shader]]、[[02_GPU与光栅化管线/Stream Output|Stream Output]]
- [[08_几何与网格/网格数据与GPU访问|网格数据与GPU访问]]
- [[08_几何与网格/LOD选择|LOD选择]]、[[08_几何与网格/Heightfield地形|高度场地形]]、[[15_资产与工具管线/程序化资产生成|程序化资产生成]]、[[08_几何与网格/植被包裹法线|植被包裹法线]]、[[15_资产与工具管线/WFC|WFC]]
- [[13_渲染架构/Draw Call与合批|Draw Call与合批]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]

- [[26_GPU驱动与虚拟几何/GPU-Driven Rendering|GPU-Driven Rendering]]

## 参考资料

- Brian Karis、Rune Stubbe、Graham Wihlidal，[Nanite: A Deep Dive](https://advances.realtimerendering.com/s2021/Karis_Nanite_SIGGRAPH_Advances_2021_final.pdf)，SIGGRAPH 2021。PDF第30页流送切面，第34—35页交替组边界，第65—70页单调误差与局部LOD选择，第122—127页组完整性与请求，第129、138、140页双表示、GPU转码和父页引用。
- Epic Games，[UE5.4 Nanite Virtualized Geometry](https://dev.epicgames.com/documentation/en-us/unreal-engine/nanite-virtualized-geometry-in-unreal-engine?application_version=5.4)，Supported Features、Nanite Stats Command、Controlling Nanite Streaming Pool Size。
- [UE5渲染技术简介：Nanite篇](https://zhuanlan.zhihu.com/p/382687738)：簇层级、切面选择与虚拟化几何的中文梳理。
- [从零开始的 GPU Driven 管线——GPU Culling篇](https://zhuanlan.zhihu.com/p/2047974403409983425)：簇剔除与间接绘制的实现细节，可与本文的层级遍历对照。
