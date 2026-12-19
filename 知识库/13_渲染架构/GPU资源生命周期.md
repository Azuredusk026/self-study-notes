# GPU资源生命周期

*[[00_知识库说明/知识地图#渲染资源与同步|渲染资源与同步专题]]　·　入门读 [[13_渲染架构/Render Pass与附件|渲染通道与附件]]*

一帧结束时，模糊用的临时纹理已经没有读者，时间抗锯齿的**历史纹理**却要留给下一帧。相机突然切换又会让历史颜色失去意义，即使纹理的尺寸和格式都没有变化。在 DX12 与 Vulkan 这种由应用自己管显存的 API 里，没有任何运行时替你做这件事：显存什么时候可以重用、CPU 写入的字节什么时候真正被 GPU 看见、一张纹理什么时候才能真的销毁，全都要靠完成的记录链说清楚。

为了后文定义一致，先把生命周期拆成两个互不替代的判定。**内容有效性**（Content Validity）回答"后续画面还需要这份内容吗"，它由分辨率、格式、相机身份和帧连续性共同决定；**完成边界**（Completion Boundary）回答"已经录制或提交的命令还会访问这块内存吗"，它只能由队列完成值或栅栏表达。前者错了画面会糊或跳，后者错了会让正在被 GPU 读写的内存被覆盖。

顺着实现往下推，会让画面出现脏数据或卡顿的四个关节是：

1. **历史纹理的换与被换**：分辨率变化、格式变化、相机切换时，旧分配要延迟回收，新分配要重新创建；采样历史前还得判断内容是否仍然可信。
2. **上传内存的三个原点**：非一致内存按 `nonCoherentAtomSize` 对齐刷新，描述符偏移、内存偏移和映射指针偏移各有各的起点，错一个就会写进别人的记录。
3. **环形上传区间什么时候能回绕**：区间在分配时就要保留、提交时附完成值、完成时才释放；只看读写游标会让两个记录线程拿到同一块位置。
4. **池复用与堆别名的回收前提**：CPU 侧没有持有者不等于 GPU 已经用完；别名还要证明寿命不重叠并处理首用初始化。

下面按"内容与完成边界 → 数据传输 → 分配与复用"的顺序展开。

## 内容与完成边界

### 帧内与跨帧资源

帧内模糊中间纹理只服务于少数通道，可以由渲染图管理。TAA 历史、阴影缓存和常驻材质纹理跨帧使用，需要外部所有者管理创建、重建和回收。动态分辨率、格式变化或相机切换可能使历史失效，应在采样前检测描述变化并清除。

### 历史失效与延迟回收

切镜时让新相机跳过历史混合。假设旧相机还有两次读取排在同一条队列上，保留旧分配直到覆盖这两次读取的完成值到达。若新相机需要不同的分辨率，就另外申请匹配的纹理。下面的代码把历史是否有效与旧分配何时回收分开处理。

*保存历史纹理的描述、帧号和完成值（C++ 片段）*

```cpp
// @title: 历史纹理所有者 | 描述、帧号与 GPU 完成值分开记
struct HistoryDesc {
    uint32_t width = 0, height = 0, format = 0, cameraId = 0;
    bool operator==(const HistoryDesc& rhs) const = default;
};

struct HistoryTextureOwner {
    HistoryDesc      desc{};
    GpuTextureHandle handle{};
    uint64_t         lastFrameIndex  = 0;
    uint64_t         lastGpuFence    = 0;
    bool             hasValidContent = false;
```

下一帧传入新的纹理需求和切镜标记。描述变化时延迟回收旧分配，帧号中断或切镜时停止读取旧内容。

*判定历史纹理能否继续采样（C++ 片段）*

```cpp
// @title: 逐帧准备历史纹理 | 描述变化才重建，帧不连续或切镜就停读
    GpuTextureHandle PrepareForFrame(const HistoryDesc& req, uint64_t frameIndex,
                                     bool cameraCut, DeferredDestroyQueue& retireQueue,
                                     bool& outCanSampleHistory)
    {
        if (handle.id == 0 || !(desc == req)) {
            if (handle.id != 0) retireQueue.DeferDestroy(handle, lastGpuFence);
            handle = CreateGpuTexture(req);
            desc = req;
            hasValidContent = false;
        }
        bool contiguous = (frameIndex == lastFrameIndex + 1);
        outCanSampleHistory = hasValidContent && contiguous && !cameraCut;
        lastFrameIndex = frameIndex;
        return handle;
    }

    void MarkWritten(uint64_t submitFence) {
        lastGpuFence = submitFence;
        hasValidContent = true;
    }
};
```

关注最后一次读取和物理回收之间的时间差。记录完读取命令时，设备可能还未开始执行它。

```mermaid
flowchart LR
    A["逻辑资源创建"] --> B["首次完整写入"]
    B --> C["后续读取"]
    C --> D["最后访问"]
    D --> E["GPU 完成后物理回收"]
```

*图 1　逻辑资源经过首次写入和后续读取，CPU 在确认最后一次 GPU 访问完成后回收分配。*

内容是否还能用、内存何时能回收，这两个判定分开之后，下一个问题是数据怎样进入这块内存。

## 数据传输

### 上传与回读

D3D12 upload heap、Vulkan host-visible 内存适合 CPU 写入，再交 GPU 使用。不同 host-visible 内存类型的读写带宽与缓存属性存在差异。即使 CPU 与 GPU 共享同一块物理内存，双方访存仍须通过显式同步保证顺序与可见性。

Vulkan 非 coherent 内存的 CPU 写入需按规范 flush，对齐范围涉及 `nonCoherentAtomSize`。GPU 写入后的 CPU 读取需先确认执行完成，再按需要 invalidate。coherent 内存免除显式 flush/invalidate 缓存维护，跨阶段执行先后顺序仍须依赖同步原语建立。

离散 GPU 常把频繁使用的数据复制到 device-local 内存。统一内存设备要按平台缓存和存储模式选择。回读可先复制到 readback/staging 资源，再在完成值满足后读取。

下面的代码演示 Vulkan 非一致 host-visible 内存的 `nonCoherentAtomSize` 范围对齐与 Flush/Invalidate 封装（`offset`、`size`、`totalMemSize` 与 `atomSize` 单位均为字节，末段按 `VK_WHOLE_SIZE` 或 `totalMemSize` 截断以满足规范约束）。

*按非一致性原子大小对齐映射范围（C++ 片段）*

```cpp
// @title: 非一致内存范围对齐 | 起点向下取整，终点向上取整并截断
VkMappedMemoryRange MakeAlignedMemoryRange(VkDeviceMemory memory,
                                           VkDeviceSize offset, VkDeviceSize size,
                                           VkDeviceSize totalMemSize, VkDeviceSize atomSize)
{
    VkDeviceSize alignedStart = (offset / atomSize) * atomSize;
    VkDeviceSize rawEnd = offset + size;
    VkDeviceSize alignedEnd = ((rawEnd + atomSize - 1) / atomSize) * atomSize;
    if (alignedEnd > totalMemSize) alignedEnd = totalMemSize;

    VkMappedMemoryRange range{};
    range.sType = VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE;
    range.memory = memory;
    range.offset = alignedStart;
    range.size = (alignedEnd == totalMemSize) ? VK_WHOLE_SIZE : (alignedEnd - alignedStart);
    return range;
}
```

将对齐后的字节范围传给缓存管理接口。CPU 写完上传区间后刷新，读取设备结果前则先等待完成并使对应缓存失效。

*处理非一致性映射的上传与读回（C++ 片段）*

```cpp
// @title: 刷新区间与失效区间 | 写后 flush，读前 invalidate
VkResult FlushNonCoherentUpload(VkDevice dev, VkDeviceMemory mem, VkDeviceSize offset,
                                VkDeviceSize size, VkDeviceSize totalSize, VkDeviceSize atomSize)
{
    VkMappedMemoryRange range = MakeAlignedMemoryRange(mem, offset, size, totalSize, atomSize);
    return vkFlushMappedMemoryRanges(dev, 1, &range);
}

VkResult InvalidateNonCoherentReadback(VkDevice dev, VkDeviceMemory mem, VkDeviceSize offset,
                                       VkDeviceSize size, VkDeviceSize totalSize, VkDeviceSize atomSize)
{
    VkMappedMemoryRange range = MakeAlignedMemoryRange(mem, offset, size, totalSize, atomSize);
    return vkInvalidateMappedMemoryRanges(dev, 1, &range);
}
```

### 环形上传区间

下面是数据结构伪代码。分配器记录每段最后使用的提交完成值，只有已完成段可以复用。

*按完成顺序回收环形上传区间（伪代码）*

```text
// @title: 环形上传三态流程 | 保留 → 提交 → 完成才释放
Allocate(bytes, alignment):
    begin = AlignUp(writeCursor, alignment)
    region = FindFreeRange(begin, bytes)
    if region overlaps an in-flight range:
        grow the ring or wait for its completion value
    Reserve(region)  // 立即占用，提交前也参与冲突检查
    writeCursor = region.end
    return region

Submit(region, value):
    inFlight.push(region, value)

Collect(completedValue):
    while inFlight is not empty and inFlight.front.value <= completedValue:
        oldest = inFlight.pop_front()
        free(oldest.region)
```

分配与提交可能由多个线程执行，需要统一排序或锁。这里的 `inFlight` 按同一队列递增的提交完成值排序。环回时不能跨越未完成区间。等待会限制吞吐，扩容会增加峰值内存，选择依据是预算与可接受等待。

例如环容量1024字节，区间[0,512)被提交7使用，完成值仍为6。写游标走到末尾后回绕，新的256字节请求不能覆盖[0,256)，即使CPU已经释放对应对象。完成值到7以后才可复用。分配器可以等待或扩容，但必须保留同一不重叠条件。

环形分配器必须在分配成功时就保留区间，提交时再给它附完成值。假设两个记录线程都在提交前申请上传数据，若只把已提交区间放入冲突表，两次申请可能返回同一位置。可将区间分成“已保留、已提交、已完成”三个状态，取消未提交命令时释放其保留，GPU 完成后释放已提交区间。

下面给出单队列递增完成值下的三态环形上传分配器示例代码（`capacity` 与 `alignment` 单位为字节，且 `alignment` 为 2 的幂，多线程调用由外部互斥锁序列化）。

*在环形缓冲中预留对齐的上传区间（C++ 片段）*

```cpp
// @title: 环形上传预留 | 窗口不足就环回，与在途区间重叠则拒绝
struct RingRange { size_t offset; size_t size; uint64_t fenceValue; bool submitted; };

class RingUploadAllocator {
    size_t capacity_ = 0, writeCursor_ = 0;
    std::deque<RingRange> active_; // 同时登记已保留与已提交区间
public:
    explicit RingUploadAllocator(size_t capacity) : capacity_(capacity) {}

    bool TryAllocate(size_t bytes, size_t alignment, size_t& outOffset) {
        size_t aligned = (writeCursor_ + alignment - 1) & ~(alignment - 1);
        if (aligned + bytes > capacity_) aligned = 0; // 尾部不足则环回起点
        if (bytes > capacity_) return false;
        for (const auto& r : active_) {
            if (aligned < r.offset + r.size && aligned + bytes > r.offset)
                return false; // 与已保留或在途区间重叠，调用者选择等待或扩容
        }
        active_.push_back({aligned, bytes, UINT64_MAX, false});
        writeCursor_ = aligned + bytes;
        outOffset = aligned;
        return true;
    }
```

预留期间还没有 GPU 完成值。提交成功后再为区间绑定实际完成值，回收时用它判断设备是否已结束访问。

*登记上传区间的提交状态与完成条件（C++ 片段）*

```cpp
// @title: 提交后附完成值 | 只有已提交且完成值达标才可弹出
    void MarkSubmitted(size_t offset, uint64_t fenceValue) {
        for (auto& r : active_)
            if (!r.submitted && r.offset == offset) { r.submitted = true; r.fenceValue = fenceValue; break; }
    }

    void Reclaim(uint64_t completedFence) {
        while (!active_.empty() && active_.front().submitted && active_.front().fenceValue <= completedFence)
            active_.pop_front();
    }
};
```

设缓冲共 256 字节，游标在 224，开头 `[0,64)` 还在被读取，`[64,224)` 也已占用。末尾只剩 32 字节。现在请求连续 48 字节，按 16 字节对齐。绕回零点后落在 `[0,48)`，仍与第一段相交。

```python
# @title: 区间重叠判定 | 半开区间相交即冲突
def overlaps(a, b):
    return a[0] < b[1] and b[0] < a[1]

assert overlaps((0, 48), (0, 64))
assert not overlaps((0, 48), (64, 224))
```

第一段完成后即可从零开始，不必等第二段。若管理器只用读写两个游标顺序回收，绕回时还要记住末尾跳过的 32 字节，读游标走到那里才能跳回起点。否则下一圈可能把空隙误算成尚未完成的上传。

数据能安全地进出了，剩下的问题是这些内存本身怎么被重复利用。

## 分配与复用

### 池复用与堆别名

资源池重用一个已创建纹理对象，可以减少频繁创建。堆别名让不同资源对象共享物理内存，要求寿命不重叠、分配兼容并处理别名屏障。池中资源当前无 CPU 持有者仅表示应用层暂时空闲，GPU 上一帧可能仍在访问该资源，因此池复用命中时仍须校验完成值。

渲染图资源导入可以表达外部纹理的读写，是否参与具体分配优化由引擎决定。CPU 引用计数归零仅代表宿主侧已经释放句柄，资源物理销毁必须等待关联队列的 GPU 完成值达成。

下表总结四类常见 GPU 资源的生命周期归属、复用手段与安全回收条件。

| 资源类别 | 存活跨度与归属 | 常见复用与传输策略 | 安全复用 / 回收条件 |
| --- | --- | --- | --- |
| 帧内瞬态纹理 / 中间缓冲 | 单帧局部通道，由渲染图管理 | 堆别名（Heap Aliasing）或资源池 | 确认区间不相交、跨队列依赖完成，并在首用前清零或完整写入 |
| 动态上传环形缓冲 | 单次提交或单在途帧 | Host-visible 环形分配器（保留/提交/完成三态） | 非一致内存按 `nonCoherentAtomSize` 刷新。等待提交 Fence 达标后回绕复用 |
| 跨帧历史纹理 / 阴影缓存 | 跨帧外部所有者持有，每帧导入图 | 外部持久纹理对象，按描述符变化重建 | 分辨率、格式或相机切换时先失效清理。销毁前等待所有消费队列完成 |
| 常驻几何 / 材质纹理与回读缓冲 | 长期常驻或延迟多帧回读 | 经 Staging 上传至 Device-local。回读先拷贝至 Readback | 物理销毁等待最后一次引用的队列完成值。回读数据附原帧号并按需 invalidate |

下面的代码片段展示瞬态纹理池复用与 Fence 驱动的延迟销毁队列（输入 `completedFence` 为当前关联队列已确认完成的最新值，池命中与物理销毁均以 `lastUsedFence <= completedFence` 为前提，并按当前帧分辨率/格式匹配描述符）。

*从池中选择描述匹配且已空闲的纹理（C++ 片段）*

```cpp
// @title: 瞬态纹理池申请 | 描述匹配且 GPU 已完成后才复用
struct TextureDesc { uint32_t width, height, format, usageFlags; };
struct PooledTexture { TextureDesc desc; GpuTextureHandle handle; uint64_t lastUsedFence; bool inUse; };

class TransientTexturePool {
    std::vector<PooledTexture> pool_;
    std::deque<std::pair<GpuTextureHandle, uint64_t>> pendingDestroy_;
public:
    GpuTextureHandle AcquireOrCreate(const TextureDesc& req, uint64_t completedFence) {
        for (auto& e : pool_) {
            if (!e.inUse && e.lastUsedFence <= completedFence && e.desc == req) {
                e.inUse = true;
                return e.handle; // 描述符一致且 GPU 已完成旧访问才允许复用
            }
        }
        GpuTextureHandle created = CreateGpuTexture(req);
        pool_.push_back({req, created, 0, true});
        return created;
    }
```

提交后将最后一次使用的完成值写回池项。待销毁列表也要等到设备达到对应值，才能释放纹理。

*归还纹理并清理已完成的销毁请求（C++ 片段）*

```cpp
// @title: 归还与延迟销毁 | 提交后回写完成值，达标才 Destroy
    void ReleaseAfterSubmit(GpuTextureHandle handle, uint64_t submitFence) {
        for (auto& e : pool_)
            if (e.handle == handle) { e.inUse = false; e.lastUsedFence = submitFence; return; }
    }

    void DeferDestroy(GpuTextureHandle handle, uint64_t lastFence) {
        pendingDestroy_.emplace_back(handle, lastFence);
    }

    void FlushDestroyed(uint64_t completedFence) {
        while (!pendingDestroy_.empty() && pendingDestroy_.front().second <= completedFence) {
            DestroyGpuTexture(pendingDestroy_.front().first);
            pendingDestroy_.pop_front();
        }
    }
};
```

### 驻留与内存预算

资源池里一张空闲纹理随时可以再用，保留它仍可能占用设备本地内存。场景切换后若显存持续偏高，先区分等待 GPU 完成的分配和池中可释放的空闲项。前者要查在途提交，后者可以按预算回收。再把堆分配量与实际驻留量对照，判断卡顿是否伴随内存迁移。

## 验证方法

- 将 GPU 负载拉长，快速循环上传和销毁，确认旧帧内容不会被覆盖。
- 记录资源创建数、池命中、待回收字节和完成值。停止提交后待回收量应逐步下降。
- 开关图内别名，检查图像一致性和内存峰值。
- 改变分辨率、相机数量和历史格式，检查旧历史是否被安全替换。
- 异步回读附帧号，确认 CPU 不把延迟结果用于错误的当前帧。

**试一试**　一张纹理的 CPU 引用计数已经归零，能不能立刻调用销毁？

> [!question]- 展开看推理
> 不能。引用计数归零只表示宿主侧释放了句柄，资源物理销毁必须等关联队列的 GPU 完成值达成，否则可能释放掉 GPU 仍在读写的内存。

## 相关主题

**接着读**　[[13_渲染架构/GPU同步与屏障|GPU 同步与屏障]]　·　[[00_知识库说明/知识地图#渲染资源与同步|回到专题自测]]

- [[13_渲染架构/Command Buffer与帧提交|Command Buffer与帧提交]]
- [[13_渲染架构/Render Graph|Render Graph]]
- [[16_编程与数据结构/内存布局与分配|内存布局与分配]]、[[16_编程与数据结构/对象生命周期|对象生命周期]]、[[23_引擎运行系统/Unreal对象生命周期|Unreal对象生命周期]]、[[23_引擎运行系统/Unity对象生命周期|Unity对象生命周期]]、[[16_编程与数据结构/对象池|对象池]]
- [[07_颜色与后处理/HDR与曝光|HDR 与曝光]] 说明测光跳过帧为什么要保留最新纹理并暂停双缓冲翻转。

## 参考资料

- [Khronos，Memory Allocation](https://docs.vulkan.org/spec/latest/chapters/memory.html)　Host Access to Device Memory 与 VkMappedMemoryRange，映射、flush/invalidate 和 nonCoherentAtomSize 对齐。
- [Vulkan Synchronization](https://docs.vulkan.org/spec/latest/chapters/synchronization.html)　完成值、栅栏与跨提交依赖，决定资源何时可以回收。
- [理解 FrameGraph](https://zhuanlan.zhihu.com/p/639001043)　渲染图如何统计资源寿命并在编译期安排分配。
