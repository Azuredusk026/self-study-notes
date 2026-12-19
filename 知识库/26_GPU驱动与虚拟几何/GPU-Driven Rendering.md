# GPU-Driven Rendering

*[[00_知识库说明/知识地图#网格与远景细节|网格与远景细节专题]]　·　入门读 [[08_几何与网格/网格数据与GPU访问|网格数据与 GPU 访问]]*

开放世界里出现几千个路边物件、整面延伸出去的墙、成片的碎石子，绘制瓶颈很快就从"画了什么"转到"谁来筛"。镜头沿街移动，路边几千棵树只有一小部分进入画面。网格可以共用，哪些树要画、每棵树用哪一级细节，却会随相机变化。即使 [[13_渲染架构/Draw Call与合批|Draw Call与合批]] 已经减少了绘制次数，CPU 仍可能把大量时间花在逐个筛选和整理实例上。

**GPU 驱动渲染**把实例数据留在设备上，让计算着色器挑出可见实例并填写间接绘制参数。CPU 预先安排剔除和绘制，GPU 根据本帧生成的数量继续执行，省去等待可见数量读回的过程。为了让后续每一步都可复现，先把示例场景定死：街口放四棵树，场景编号依次为 10、11、12、13，其中 11 一直在石墙后面；实例表用稳定 ID 加版本号管理槽位；深度统一按反向 Z（近端为 1）讨论，除特别说明外长度单位为米。顺着这条街走三帧，会依次遇到五个问题：

1. **两帧实例数都是 3，左右两侧的树却对不上**：列表顺序变了，历史变换没跟着场景编号走，墙边拉出一条错误运动向量。
2. **实例数报 3，实画只画到 2，或者同一棵树被画两遍**：可见列表容量溢出或指针起点没跟着切换。
3. **树上画了，树下也画了，或者整棵树消失**：Hi-Z 遮挡的比较方向和采样范围错了一半。
4. **整面远处的墙都进了绘制，只因为墙角一个像素露出来**：剔除粒度停在实例级别，没下沉到簇。
5. **可见性缓冲里只剩一个 32 位 ID，UV 却对不上**：重心坐标的透视校正与退化三角形保护没做。

## CPU提交与批次规模

先看未经优化的做法，才知道 GPU 端省下来的到底是什么。

### 逐对象提交

在逐对象提交的路径里，CPU 遍历场景，按视锥、遮挡和细节层级（LOD）选出网格，再按材质和深度排序，设置资源与状态，发出绘制命令。树的数量增加后，即使最后只画很少一部分，前面的检查也会随候选数量增加。

### 按批次提交

GPU 驱动流程让 CPU 提交场景缓冲、相机和少量计算调度与间接绘制。GPU并行生成本帧可见工作集，后续绘制直接读取这个结果。省下的是逐对象提交和结果读回，剔除、压紧与同步则成为GPU上的新增工作。

留意剔除阶段写出的两份数据。间接命令读取实例数，着色器读取实例编号，两次读取都必须等各自的写入完成。

```mermaid
flowchart LR
    CPU["CPU 侧\n增量上传变化实例槽位\n提交相机与少量间接调度"] --> Scene["持久场景缓冲 (GPUScene)\n稳定 ID、当前/历史变换与包围体"]
    Scene --> Cull1["Pass 1 计算剔除\n视锥 + 背面锥 + 上一帧 Hi-Z\nLOD 滞回与缺页回退"]
    Cull1 --> Compact["列表压紧 (原子追加 / 前缀和)\n输出 VisibleInstances 与 IndirectArgs"]
    Compact --> Barrier["同步间接命令和着色器的读取\nINDIRECT_COMMAND_READ + SHADER_READ"]
    Barrier --> Draw1["间接绘制 / Mesh Shader\n写入主深度并归约本帧 Hi-Z"]
    Draw1 --> Cull2["Pass 2 复查\n以本帧 Hi-Z 复查遮挡结果并补绘新出现的实例"]
    Cull2 --> Shade["材质着色\n分桶 / Bindless 或 Visibility Buffer 延迟重建"]
```

*图 1　GPU 生成可见实例列表与间接参数，首轮绘制建立本帧深度，第二轮据此复查遮挡结果。*

## 场景数据

流程里第一个要长期驻留的是场景表。它同时承担"物体在哪"和"上一帧在哪"两种职责，这两件事必须分开看待。

### 实例标识与缓冲布局

一棵树的位置和朝向可以跨帧保存，本帧是否可见则要按视图重新判断。把数据按这两种用途分开，静止的树就无须随着相机移动反复上传。

场景表保存当前与上一帧的变换、包围体、网格、LOD 和材质标识。网格标识指向共享的顶点、索引或几何簇。各视图另存可见性与 LOD 历史，并为本帧可见列表、绘制和计算调度参数预留空间。

每个场景条目使用稳定标识，缓冲槽位由空闲列表和版本号管理。玩法对象地址属于CPU地址空间，不能直接承担GPU索引和跨帧身份的职责。

### 场景更新与剔除批次

持久场景缓冲允许上传变化的实例区间，避免静止对象每帧重复传输。删除实例时先标记失效，待所有在途帧全部完成并释放该槽位引用后才复用。否则上一帧的可见索引可能突然指向新对象。更新频繁的世界仍可能产生大量上传，增量更新的收益取决于变化比例和区间碎片。

主相机和阴影通道可以读取同一份实例表。若视图、几何布局和输出格式兼容，可以集中调度剔除任务。各自的视锥和投影误差仍然不同，主相机看不到的树也可能投下阴影，所以要按视图分别保存结果。在 Unreal 中可以从 GPU Scene 追踪这些场景数据。

下面的 C++ 示例用世界空间变换和包围球描述实例，长度单位为米。删除树木后，即使场景表中出现空位，也要等 `frameFence` 达到最后使用该槽位的提交值才能复用。版本号让旧句柄无法访问后来种在同一槽位的树。

*定义场景实例布局和待回收槽位（C++ 片段）*

```cpp
// @title: 场景实例布局 | 当前/上一帧变换并存，槽位用代数校验
struct alignas(16) GpuSceneInstance {
    float curWorldMat[16];     // 当前帧物体到世界矩阵 (米)
    float prevWorldMat[16];    // 上一帧变换，用于速度向量与历史重投影
    float sphereCenterWS[3];   // 世界空间包围球中心 (米)
    float sphereRadiusWS;      // 世界空间包围球半径 (米)
    uint32_t meshId, materialId, generation, flags;
};

struct InstanceHandle { uint32_t slot; uint32_t generation; };
struct RetiredSlot    { uint32_t slot; uint64_t retireFence; };
```

删除实例时先让旧句柄失效，再记下最后一次使用对应的栅栏值。GPU 达到该值后，槽位才可分给新实例。

*按代数校验实例并延迟复用槽位（C++ 片段）*

```cpp
// @title: 代数校验与延迟回收 | 旧句柄立刻失效，槽位等栅栏到点再分
class GpuSceneSlotPool {
    std::vector<uint32_t> generations_, freeSlots_;
    std::vector<RetiredSlot> retiredQueue_;
public:
    bool IsValid(InstanceHandle h) const {
        return h.slot < generations_.size() && generations_[h.slot] == h.generation;
    }
    void MarkDestroy(InstanceHandle h, uint64_t currentFence) {
        if (!IsValid(h)) return;
        ++generations_[h.slot]; // 立即递增代数使旧句柄与历史查询失效
        retiredQueue_.push_back({h.slot, currentFence});
    }
    void ReclaimCompleted(uint64_t completedGpuFence) {
        size_t keep = 0;
        for (const RetiredSlot& item : retiredQueue_) {
            if (item.retireFence <= completedGpuFence) freeSlots_.push_back(item.slot);
            else retiredQueue_[keep++] = item;
        }
        retiredQueue_.resize(keep);
    }
};
```

## 可见工作集

场景表就位，接下来是剔除。这里决定"画什么"，也决定"错了会怎么错"。

### 视锥与屏幕误差

计算着色器先测试包围球或轴对齐包围盒与视锥是否相交，再根据距离、投影尺寸或屏幕空间误差选择LOD。

LOD选择通常为进入和退出设置不同阈值，形成滞回区间，避免对象在边界附近来回切换。若精细LOD尚未驻留，就选择已经可用的粗层并发出请求，让本帧绘制继续执行。

### 背面锥剔除

一簇三角形可以预计算法线锥（Normal Cone），用锥轴和最大偏转角包住各面的法线。如果从相机方向判断，整个锥内的法线都背向视线，就能在光栅化前拒绝这簇三角形。透视视线在簇内会变化，保守测试还需要包围体和相机距离。

双面材质需要两侧可见，负缩放会翻转绕序，变形可能改变预计算法线范围。构建工具需要记录剔除适用条件，运行时根据实例变换和变形范围决定是否启用。条件不满足时保留几何。

下面的 HLSL 示例把簇包围球和相机放在同一世界空间，长度单位为米。法线锥由单位轴和 `coneCutoff = sin(halfAngle)` 描述。先查材质和变换标记。若锥轴为零，或相机已经进入包围球，就保留这组几何。

*定义法线锥和允许背面剔除的条件（HLSL 片段）*

```hlsl
// @title: 法线锥与剔除许可 | 双面/负缩放/形变一律保留几何
static const uint CLUSTER_FLAG_CONE_CULL_OK = 1u << 0;
static const uint CLUSTER_FLAG_DOUBLE_SIDED = 1u << 1;
static const uint CLUSTER_FLAG_NEG_SCALE    = 1u << 2;
static const uint CLUSTER_FLAG_DEFORMED     = 1u << 3;

struct ClusterNormalConeWS {
    float3 sphereCenterWS; // 世界空间包围球中心 (米)
    float  sphereRadiusWS; // 世界空间包围球半径 (米)
    float3 coneAxisWS;     // 经世界法线矩阵变换后的锥轴
    float  coneCutoff;     // sin(coneHalfAngle)，退化时构建期置为 >= 1.0
    uint   flags;
};
```

双面材质、负缩放和形变都会影响法线锥的适用性。确认标志后，还要检查锥轴长度和相机与包围球的距离。

*用相机位置与法线锥判断整簇背面（HLSL 片段）*

```hlsl
// @title: 整簇背面判定 | 先查标志，再查锥轴长度与相机距离
bool IsClusterBackfacing(ClusterNormalConeWS c, float3 cameraPosWS)
{
    uint blockMask = CLUSTER_FLAG_DOUBLE_SIDED | CLUSTER_FLAG_NEG_SCALE | CLUSTER_FLAG_DEFORMED;
    if ((c.flags & CLUSTER_FLAG_CONE_CULL_OK) == 0u || (c.flags & blockMask) != 0u) return false;
    if (c.coneCutoff >= 1.0f) return false;

    float axisLenSq = dot(c.coneAxisWS, c.coneAxisWS);
    if (axisLenSq < 1e-12f) return false; // 零向量保护：轴退化时保留几何
    float3 unitAxis = c.coneAxisWS * rsqrt(axisLenSq);

    float3 camToCenter = c.sphereCenterWS - cameraPosWS;
    float  distSq      = dot(camToCenter, camToCenter);
    float  minSafeDist = max(c.sphereRadiusWS, 0.0f) + 1e-4f;
    if (distSq <= minSafeDist * minSafeDist) return false; // 相机落入包围球内部

    float dist = sqrt(distSq);
    return dot(camToCenter, unitAxis) > c.coneCutoff * dist + c.sphereRadiusWS;
}
```

### Hi-Z遮挡剔除

深度金字塔的每级保存一块区域的保守深度。把包围体投影到屏幕后，选择对应的层级，并比较对象最近可能深度与所覆盖区域的Hi-Z值。

设正向深度近端为0、远端为1。一个投影矩形里的所有像素都比对象最近深度更近，才能确信对象被完全遮住。因此每级保存子区域的最大深度，只有`objectNearest > tileMax + epsilon`才拒绝。反向Z近端为1、远端为0，对应保存最小深度，并检查`objectNearest < tileMin - epsilon`。

例如正向深度区域为`[0.2,0.7]`，对象最近深度0.6不能拒绝，因为深度0.7处仍可能看见它。最近深度0.9才满足完整遮挡。区域含背景1时，保守最大值为1，阻止误剔除。反向Z用背景0和最小值得到同样结论。`epsilon`按深度精度与投影误差设置，比较时偏向保留。

测试矩形要覆盖包围体投影的全部范围。选择某一级后，枚举或保守覆盖所有相交texel并归约，避免仅采样中心纹素。包围体穿过近裁剪面时，直接投影角点可能产生无界或翻转矩形，应保留可见或先进行保守裁剪。

Hi-Z 也称层级深度缓冲（HZB）。上帧墙挡住了一棵树，这一帧转过墙角，旧深度仍会把树判为不可见。相机切换、新实例进入和遮挡物移动时，都要考虑这种历史失效。

一种做法是先画根据历史判断可见的对象，用这批绘制生成当前视图的深度金字塔，再测试第一轮排除的候选并补画。运动范围可用来扩张包围体。对新实例或切镜时无法可靠重投影的对象，保守地跳过历史剔除。

调试时让相机绕过墙角，对比关闭遮挡剔除的画面。先找本应出现却消失的树，再看两轮筛选共省下多少绘制工作。

### 遮挡归约与列表发布

遮挡判断的核心输入是保守投影矩形、对象最近深度和对应Hi-Z层，输出是能否确信对象完全被遮住。以下伪代码假定投影矩形已经裁到视口内，采用左上闭、右下开的像素边界。穿近裁剪面的对象由调用方直接保留。选定层级的每个纹素覆盖`2^mip`个基础像素，层内深度已经按前述正反Z规则归约。

*归约投影范围内的深度并判断完全遮挡（伪代码）*

```text
// @title: 遮挡归约 | 向下取整起点、向上取整终点，所有相交纹素都参与
IsFullyOccluded(pixelRect, nearestDepth, mip, reverseZ):
    scale = 2^mip
    first = floor(pixelRect.min / scale)
    end = ceil(pixelRect.max / scale)
    first、end分别夹到这一层的有效纹素边界
    if first.x >= end.x or first.y >= end.y: return false
    limit = 1 if reverseZ else 0
    for y from first.y to end.y - 1:
        for x from first.x to end.x - 1:
            d = HiZ[mip][x, y]       // 点读取，不做双线性过滤
            limit = min(limit, d) if reverseZ else max(limit, d)
    return nearestDepth < limit - epsilon if reverseZ
           else nearestDepth > limit + epsilon
```

向下取整起点、向上取整终点保证所有相交纹素都参与。较粗层可能连带覆盖矩形以外的像素，这只会减弱剔除，不应增加错误拒绝。Hi-Z生成器必须保证层级覆盖与边界一致。非二次幂尺寸可补齐到规定大小并用背景深度填充，或逐层保守处理边缘，不能在降采样时漏掉最后一行或一列。

### 窗缝只有一像素，树为什么还要画

取一行 8 个像素的正向深度。每合并一对相邻值就保留较远者。树的投影横跨像素区间 `[3,6)`，最近深度为 0.60，暂取零偏差。

```text
像素号       0    1    2    3    4    5    6    7
原深度      .2   .2   .2   .9   .2   .2   .2   .2
第 1 级        .2        .9        .2        .2
第 2 级              .9                  .2
```

第 1 级的 `first=floor(3/2)=1`，`end=ceil(6/2)=3`，要读下标 1 和 2。把这两项传给 [occluded](../examples/revision_22_26/reference.py)，`0.60 > max(0.90,0.20)` 为假，树仍有机会从像素 3 露出来。若只取矩形中心 4.5 对应的下标 2，判定变成 `0.60 > 0.20`，整棵树消失。

用 `1−深度` 将这个例子改成反向 Z，树最近值为 0.40，两个纹素为 0.10 和 0.80。`0.40 < min(0.10,0.80)` 仍为假。把窗缝也填成墙再试，两个方向都应剔除。这个检查能分开定位坐标范围错误和比较方向错误。

遮挡测试只为每个候选产生可见标记。绘制还需要知道哪些实例留下了，以及它们在列表里的位置。把分散的标记变成连续编号，才能直接交给下一次绘制。

## 可见列表与绘制参数

从标记到列表，这一步决定了后续着色器能不能正确反查对象。

### 列表压紧与前缀和

每个线程判断可见后，需要把结果紧凑写入可见列表。原子追加通过共享计数器取得槽位，流程简单，但大量线程同时追加时会争用计数器。另一种方法先写0/1标记，再计算前缀和得到输出偏移，最后按偏移散写。

例如可见标记为`[1,0,1,1]`，排他前缀和为`[0,1,1,2]`。仅在标记为1的位置写入，因此实例0、2、3分别进入输出槽0、1、2，总数等于最后的前缀值加最后标记。分组实现先求组内前缀和与组总数，再对组总数扫描，最后把组偏移加到组内偏移。

原子追加不保证跨工作组的顺序，前缀扫描可保持输入顺序。后续需要透明排序时，稳定压紧仍不能替代按视图深度排序。它只避免压紧自己引入额外乱序。

在下面的 HLSL 示例中，`visibleFlags` 用 0 和 1 标记候选实例。`groupBaseOffsets` 保存跨组扫描得到的起点。线程组只需在共享内存里算出组内偏移，再加上这一起点，就能按原顺序写出可见实例。

*将可见标记写入线程组共享内存（HLSL 片段）*

```hlsl
// @title: 可见标记入共享内存 | 越界线程写 0，仍参与组内同步
static const uint GROUP_SIZE = 64u;
StructuredBuffer<uint>   candidateSceneIds;
StructuredBuffer<uint>   visibleFlags;      // 0 或 1 的可见性标记
StructuredBuffer<uint>   groupBaseOffsets;  // 上游对各组总数扫描得到的基址偏移
RWStructuredBuffer<uint> visibleInstanceIds;
groupshared uint         gsScan[GROUP_SIZE];

[numthreads(GROUP_SIZE, 1, 1)]
void CompactByPrefixSumCS(
    uint3 dtid : SV_DispatchThreadID,
    uint  gtid : SV_GroupThreadID,
    uint3 gid  : SV_GroupID)
{
    uint idx  = dtid.x;
    uint flag = (idx < candidateCount) ? (visibleFlags[idx] & 1u) : 0u;
    gsScan[gtid] = flag;
    GroupMemoryBarrierWithGroupSync();
```

越过候选范围的线程写入 0，仍参与组内同步。组内前缀和减去自身标记，得到当前实例之前的可见实例数。

*叠加组基址与局部偏移并按序写出实例（HLSL 片段）*

```hlsl
    [unroll]
    for (uint stride = 1u; stride < GROUP_SIZE; stride <<= 1u) {
        uint addVal = (gtid >= stride) ? gsScan[gtid - stride] : 0u;
        GroupMemoryBarrierWithGroupSync();
        gsScan[gtid] += addVal;
        GroupMemoryBarrierWithGroupSync();
    }

    // 包含式前缀和减自身标记得到排他偏移，保持输入先后顺序
    uint localOffset = gsScan[gtid] - flag;
    uint dstSlot     = groupBaseOffsets[gid.x] + localOffset;
    if (flag != 0u && dstSlot < maxVisibleCapacity) {
        visibleInstanceIds[dstSlot] = candidateSceneIds[idx];
    }
}
```

### 间接绘制

GPU把可见数量和绘制参数写入间接参数缓冲，随后执行`DrawIndexedIndirect`、`ExecuteIndirect`或对应API。命令处理阶段直接读取缓冲中的参数，省去 CPU 为获得可见数量而等待 GPU 与发起读回的同步开销。

若每种网格和材质组合仍要一条间接命令，提交数量就取决于批次数量。多重间接绘制允许一次调用消费多条命令。无绑定资源（Bindless）则让Shader按索引选择资源，减少因绑定差异产生的批次。两者解决的是不同层面的开销。

间接参数从Shader写入切换为命令读取，需要相应屏障。计数溢出和缓冲容量不足也必须产生可观察的诊断，否则渲染错误可能只在场景规模扩大后出现。

### 绘制参数与两类消费者

例如场景实例ID为[10,11,12,13]，标记[1,0,1,1]压紧后保存[10,12,13]。间接命令的实例数为3。顶点阶段收到局部实例序号1时，先查可见列表得到12，再访问实例12的变换。直接访问场景实例1会画到另一个对象的位置，即使计数和顶点数都完全正确。

单网格批次的索引参数可写成`{indexCount, visibleCount, firstIndex, vertexOffset, firstInstance}`。GPU生成的`visibleCount`对应实例数，索引数量仍来自该网格。顶点阶段按实例索引读取`VisibleInstances`，再查真正的场景变换。如果把压紧后的槽位直接当场景ID，对象位置就会错乱。

写完参数以后存在两类读取，间接命令阶段读取参数缓冲，顶点或网格阶段读取可见列表。以Vulkan同步2术语表示，Compute Shader写入需要分别对`DRAW_INDIRECT / INDIRECT_COMMAND_READ`和实际Shader阶段的`SHADER_READ`建立可见性。只给参数缓冲屏障，不能保证列表已经可读。跨队列时还涉及信号、等待与必要的所有权转移。

上例需要保存三个编号。若列表容量只有两个，按计数三去画会越界，只画两个又会丢掉一棵树。可以按候选上界预留容量，或在溢出时让整个批次改用未剔除的实例表。回退时要同时切换计数和编号来源，避免同一实例被画两遍。

原子追加也可以生成同样的列表。下面的 HLSL 示例采用反向深度，从 `candidateSceneIds` 取出本批的 `candidateCount` 个候选。通过剔除的实例申请槽位，若槽位超出 `maxVisibleCapacity`，就记录溢出，避免写到缓冲之外。

*声明间接绘制参数和可见实例缓冲（HLSL 片段）*

```hlsl
// @title: 间接参数与可见列表 | instanceCount 由 GPU 生成，场景 ID 单独存
struct DrawIndexedIndirectArgs {
    uint indexCount;
    uint instanceCount;
    uint firstIndex;
    int  vertexOffset;
    uint firstInstance;
};

StructuredBuffer<uint>                      candidateSceneIds;
RWStructuredBuffer<uint>                    visibleInstanceIds;
RWStructuredBuffer<DrawIndexedIndirectArgs> indirectArgs;
RWByteAddressBuffer                         overflowCounter;

bool TestFrustumAndHiZReverseZ(uint sceneId);
```

剔除通过的线程用原子加申请槽位。只有槽位在容量内时才写入编号，发生溢出后还需在绘制前限制计数并启用备用绘制路径。

*追加可见实例并统计越界请求（HLSL 片段）*

```hlsl
// @title: 原子追加可见实例 | 溢出必须登记，否则会写到缓冲之外
[numthreads(64, 1, 1)]
void CullAndAppendCS(uint3 dtid : SV_DispatchThreadID)
{
    uint idx = dtid.x;
    if (idx >= candidateCount) return;

    uint sceneId = candidateSceneIds[idx];
    if (!TestFrustumAndHiZReverseZ(sceneId)) return;

    uint slot;
    InterlockedAdd(indirectArgs[0].instanceCount, 1, slot);
    if (slot < maxVisibleCapacity) {
        visibleInstanceIds[slot] = sceneId; // 顶点阶段按槽位反查真实 sceneId
    } else {
        // 登记溢出；后续调度须将 instanceCount 钳位至容量并切换保守回退
        overflowCounter.InterlockedAdd(0, 1);
    }
}
```

### 材质分类与排序

即使实例都可见，绘制管线和材质仍可能不同。可以在生成命令时分组，也可以先记录可见性，稍后再按材质着色。

- 每种材质使用独立分桶和计数器。
- 对材质键做基数排序。
- 可见性缓冲先记录图元标识，后续集中执行材质着色。
- 无绑定描述符允许Shader根据材质标识访问资源。

例如可见实例[10,12,13]的材质键为[B,A,B]，不透明路径可建立A桶[12]和B桶[10,13]，分别生成实例数1和2的命令。桶内仍保存场景ID，不能因排序改用桶下标定位变换。若三者半透明且深度顺序为10、12、13，按材质改成12、10、13可能改变混合结果，此时深度顺序优先，或使用另行定义的透明算法。

无绑定访问降低了绑定次数，也让资源索引的有效期成为需要显式管理的条件。随机读取增加缓存压力，同一线程束中材质差异大时，不同分支还会降低执行效率。

## 细粒度几何处理

实例级剔除把远处整面墙当真，这是粒度问题；更细的几何组织方式能直接改变这个前提。

### 几何簇与网格簇

几何簇（Cluster）和网格簇（Meshlet）把网格分成小块，并限制三角形与唯一顶点数量。每块保存包围体、法线锥、材质范围和局部索引。具体术语和上限由构建器与消费管线约定。

若一整面山壁只有一角进入画面，按实例剔除会保留整面山。把它拆成簇，就可以在内部继续做视锥、背面和遮挡测试，也可以按簇安排网格着色任务。簇越小，能跳过的几何越精细，需要管理的包围体和调度记录也越多。

如果近处石块需要精细几何，远处山壁只要粗略轮廓，还要处理相邻簇的接缝和数据尚未到达的情况。[[26_GPU驱动与虚拟几何/Nanite几何选择与流送|Nanite几何选择与流送]] 继续解释简化层级、屏幕误差与缺页回退。

### Mesh Shader

网格着色管线可先由Task Shader或Amplification Shader产生工作组，再由Mesh Shader输出一组顶点和图元。前一级是否存在取决于API和具体管线。簇剔除、LOD选择与解码可以放在这些阶段内，几何数据由Shader主动读取。

Mesh Shader输出的图元仍交给硬件光栅器处理。软件光栅化则由计算着色器自行计算像素覆盖，并写入可见性与深度。两条路径需要分别评估成本。

平台不支持Mesh Shader时，可使用计算着色器剔除，再通过间接索引绘制消费结果。

### 可见性缓冲

剔除粒度细化到簇以后，像素里通常只剩一个标识。下面的问题是：怎么把它还原成表面属性。

可见性缓冲里只存表面标识，后续着色怎样找回 UV？假设某像素属于实例 12 的三角形 5。计算着色器或像素着色器先用这两个 ID 查索引、顶点和材质，读到三个顶点的 UV 分别为 `(0,0)`、`(1,0)`、`(0,1)`。

若透视正确的重心权重为 `(0.2,0.3,0.5)`，插值得到 `0.2×(0,0)+0.3×(1,0)+0.5×(0,1)=(0.3,0.5)`。若拿到的是屏幕线性权重，先将每项除以对应顶点的 `clip.w`，再归一化。推导见 [[02_GPU与光栅化管线/光栅化与属性插值|光栅化与属性插值]]。

用同样的方法重建其他表面属性后即可着色。可见性通道至少要写入定位表面所需的数据，重心坐标可以随标识保存，也可以在着色时重算，具体取决于重建开销、精度和缓冲格式。

这样可以等遮挡确定以后再为可见像素计算材质，也方便按材质或屏幕分块组织计算。代价是根据标识重新读取索引、顶点和材质，还要恢复纹理坐标及其导数，才能选对纹理层级。

在几何边缘，MSAA 的不同样本可能对应不同三角形，需要决定标识按像素还是按样本保存。透明表面还要混合多层颜色，仅保留最近的标识就会失去后面的层。

像素里只有一个 32 位标识，怎样找回贴图坐标？先解包标识，取出三角形的三个裁剪空间顶点 `clipPos[3]`。下面的 HLSL 代码使用范围为 `[-1,1]` 的像素中心 NDC 坐标求重心权重，排除退化三角形后做透视校正，再插值 UV。

*解包实例编号和三角形编号（HLSL 片段）*

```hlsl
// @title: 解包可见性 ID | 高 20 位实例，低 12 位三角形
struct VisibilityKey { uint instanceId; uint triangleId; };

VisibilityKey UnpackVisibilityId(uint packedVis)
{
    VisibilityKey k = { packedVis >> 12u, packedVis & 0xFFFu }; // 高20位实例，低12位三角形
    return k;
}

float Cross2D(float2 a, float2 b) { return a.x * b.y - a.y * b.x; }

bool ReconstructUVFromVisibility(
    float4 clipPos[3], float2 vertUV[3], float2 pixelNdc, out float2 outUV)
{
    outUV = 0.0f;
```

调用方按编号取回三角形顶点。先检查齐次坐标和投影面积，再用各顶点的齐次分量校正屏幕重心权重。

*用透视校正权重重建像素纹理坐标（HLSL 片段）*

```hlsl
    if (min(clipPos[0].w, min(clipPos[1].w, clipPos[2].w)) <= 1e-5f) return false;
    float3 invW = rcp(float3(clipPos[0].w, clipPos[1].w, clipPos[2].w));
    float2 p0 = clipPos[0].xy * invW.x, p1 = clipPos[1].xy * invW.y, p2 = clipPos[2].xy * invW.z;
    float area2 = Cross2D(p1 - p0, p2 - p0);
    if (abs(area2) < 1e-8f) return false; // 屏幕退化三角形保护

    // 由屏幕线性重心乘 1/clip.w 并归一化得到透视校正权重
    float3 screenBary = float3(
        Cross2D(p2 - p1, pixelNdc - p1),
        Cross2D(p0 - p2, pixelNdc - p2),
        Cross2D(p1 - p0, pixelNdc - p0)) / area2;
    float3 perspNum = screenBary * invW;
    float  denom    = dot(perspNum, float3(1.0f, 1.0f, 1.0f));
    if (abs(denom) < 1e-8f) return false;
    float3 b = perspNum / denom;
    outUV = vertUV[0] * b.x + vertUV[1] * b.y + vertUV[2] * b.z;
    return true;
}
```

| GPU 驱动几何路径 | 基本处理与剔除单元 | 核心优势 | 主要代价与平台约束 |
|---|---|---|---|
| Compute 剔除 + 间接索引绘制 | 实例或预分批次网格 | 跨平台兼容面广，复用常规光栅化与材质链路 | 批次拆分仍受材质绑定约束，常配合多间接绘制或 Bindless |
| Task / Mesh Shader 管线 | 网格簇 (Meshlet / Cluster) | 簇内完成视锥、背面锥与 LOD 裁剪，着色器主动拉取几何 | 依赖支持 Mesh Shader 的硬件。簇过小会抬高调度与元数据开销 |
| 软件光栅 + 可见性缓冲 | 微三角形簇 + 像素图元 ID | 消除被遮盖片元的冗余材质计算，适配亚像素级高密度几何 | 着色阶段随机读取索引与顶点，导数、纹理 LOD、MSAA 与透明路径复杂度更高 |

## 验证方法

- 统计输入实例与簇数量、各级剔除后的数量和最终绘制或计算调度规模。
- 输出视锥、背面、遮挡和LOD的拒绝原因。
- 测试相机切换、快速移动、新生对象和遮挡物移走。
- 检查间接参数、屏障、可见列表容量和溢出处理。
- 分别记录CPU渲染线程，以及GPU剔除、光栅化、着色与流送的时间。
- 改变三角形的屏幕尺寸，区分图元建立、覆盖计算、像素着色和原子写入成本。
- 对缺页回退、LOD突跳、裂缝、遮罩材质和运动向量做回归。

### 用深度样本检查遮挡方向

[CPU 参考模型](../examples/revision_22_26/reference.py) 中的 `occluded` 可以检查正向和反向深度、背景与深度相等的情况。运行 `python 知识库/examples/revision_22_26/test_reference.py` 后，再在画面上显示投影矩形和选中的层级。标量比较假定样本已经收集完整，无法发现漏采了矩形边缘。

---

**试一试**　可见列表里存的是压紧后的槽位号，顶点阶段直接拿它当场景 ID 去查变换，画面错在哪？

> [!question]- 展开看推理
> 压紧只保证列表连续，不保证槽位与场景编号一一对应。必须按槽位读出真实 `sceneId`，再访问该场景的变换；否则计数和顶点数都对，对象却跑到别人的位置上。

## 相关主题

**接着读**　[[26_GPU驱动与虚拟几何/Nanite几何选择与流送|Nanite 的几何选择与流送]]　·　[[00_知识库说明/知识地图#网格与远景细节|回到专题自测]]

- [[02_GPU与光栅化管线/Geometry Shader|Geometry Shader]]、[[02_GPU与光栅化管线/Stream Output|Stream Output]]
- [[08_几何与网格/网格数据与GPU访问|网格数据与GPU访问]]
- [[08_几何与网格/LOD选择|LOD选择]]、[[08_几何与网格/Heightfield地形|高度场地形]]、[[15_资产与工具管线/程序化资产生成|程序化资产生成]]、[[08_几何与网格/植被包裹法线|植被包裹法线]]、[[15_资产与工具管线/WFC|WFC]]
- [[13_渲染架构/Draw Call与合批|Draw Call与合批]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]

## 参考资料

- Khronos，[VkDrawIndexedIndirectCommand](https://docs.vulkan.org/refpages/latest/refpages/source/VkDrawIndexedIndirectCommand.html)，Members与Valid Usage。
- Brian Karis、Rune Stubbe、Graham Wihlidal，[Nanite: A Deep Dive](https://advances.realtimerendering.com/s2021/Karis_Nanite_SIGGRAPH_Advances_2021_final.pdf)，PDF第75页Two-Pass Occlusion Culling。
- [从零开始的 GPU Driven 管线——GPU Culling篇](https://zhuanlan.zhihu.com/p/2047974403409983425)：GPU 剔除管线的实现步骤与调试经验，可与本文的压紧、间接绘制对照。
- [UE5渲染技术简介：Nanite篇](https://zhuanlan.zhihu.com/p/382687738)：簇层级与可见性缓冲的工程落地说明。
- 通用同步语义见[[13_渲染架构/GPU同步与屏障|GPU同步与屏障]]。Nanite的组层级和流送条件见[[26_GPU驱动与虚拟几何/Nanite几何选择与流送|Nanite几何选择与流送]]。
