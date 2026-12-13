# PSO首次使用卡顿

特效只在首次出现时卡顿。把资源加载、管线创建和首次绘制放在同一时间轴上，才能区分漏掉的管线组合和来不及完成的编译。

例如场景需要 4 种管线配置，预热列表覆盖全部 4 种。第一次绘制时却只有 3 种创建完毕。
覆盖率是 100%，就绪率只有 75%。还需确认缺少的那一种是否正是当前绘制要用的配置。缓存键的组成见 [[13_渲染架构/Pipeline State Object]]。

## 卡顿证据与缓存层次

### 绘制配置与缓存层次

同一着色器配上不同附件格式、样本数或顶点布局，会形成不同的完整管线状态。只预热材质名称无法证明这些组合都已准备。驱动还可能在创建或首次使用时完成设备相关工作，因此打包着色器字节码仅完成前端编译，无卡顿仍取决于完整状态组合与驱动侧准备是否就绪。

缓存要分层观察：

| 数据 | 保存内容 | 兼容与成本 |
|---|---|---|
| 组合描述列表 | 程序身份和渲染状态 | 可按目标配置随包发布，覆盖率取决于收集规则 |
| 驱动二进制缓存 | 特定实现准备的管线数据 | 按 API、设备与驱动兼容规则读取，更新后可能失效 |
| 内存管线对象 | 当前设备可使用的对象 | 占运行内存，回收后再次获取可能有成本 |

冷启动需要建立哪些层，决定启动工作量；热缓存减少对应层的准备工作，取用阶段仍可能产生查询、反序列化或对象构造耗时。发布新着色器、修改状态或升级驱动，都可能再次触发准备。测试报告应写清清除了应用列表、驱动缓存还是内存对象，避免把不同条件都叫作“清缓存”。

### 缓存键与设备兼容性

下方 C++ 机制片段定义包含完整渲染状态与驱动兼容信息的 PSO 缓存键布局（着色器与顶点布局以 64 位稳定指纹表示，样本数与附件格式显式参与比较）：

```cpp
// @title: 定义驱动兼容标记和管线状态键 | C++ 机制片段
struct alignas(8) DriverCompatTag {
    uint32_t vendorId;
    uint32_t deviceId;
    uint32_t driverVersion;
    uint32_t rhiBackendId;
};

struct PsoStateKey {
    uint64_t shaderBuildHash;       // 稳定着色器构建身份
    uint64_t vertexLayoutHash;      // 顶点属性语义与步长哈希
    uint32_t colorFormats[8];       // 各 MRT 颜色附件格式（Dxgi/VkFormat）
    uint32_t depthStencilFormat;
    uint16_t colorAttachmentCount;
    uint16_t sampleCount;           // 例如 1 与 4 对应独立缓存项
    uint32_t rasterBlendDepthBits;  // 光栅化、深度模板与混合状态位掩码
```

把同一设备环境下的管线请求放在一起后，逐项核对参与管线创建的字段，避免仅凭着色器标识判断命中。

```cpp
// @title: 按静态状态字段比较管线配置 | C++ 机制片段
    bool operator==(const PsoStateKey& rhs) const {
        if (shaderBuildHash != rhs.shaderBuildHash || vertexLayoutHash != rhs.vertexLayoutHash ||
            depthStencilFormat != rhs.depthStencilFormat || colorAttachmentCount != rhs.colorAttachmentCount ||
            sampleCount != rhs.sampleCount || rasterBlendDepthBits != rhs.rasterBlendDepthBits)
            return false;
        for (uint16_t i = 0; i < colorAttachmentCount && i < 8; ++i)
            if (colorFormats[i] != rhs.colorFormats[i]) return false;
        return true;
    }
};
```

## 组合收集与覆盖

运行记录捕获实际遇到的组合，适合沿功能用例、角色、特效、画质和渲染路径建立覆盖集合。收集路线需要触发低频材质、不同阴影通道和附件设置；仅遍历地图路径往往漏掉低频状态组合，需要用针对性用例补充覆盖。把组合键与首次出现的内容事件一起记录，才能补出缺失用例。

构建阶段把记录与稳定着色器身份合并，再生成目标平台可读的列表。稳定身份解决源码变化后的映射问题，实际工具参数与文件格式由锁定的引擎版本决定。日志至少保留原构建、目标平台、质量档位、记录数量、去重数量和无法映射的键。失去对应着色器的旧条目应明确丢弃或报错，并从有效覆盖统计中移除。

下方 Python 参考实现演示构建期如何将运行采集的组合记录与当前构建的稳定着色器表合并、去重并剔除失效条目，同时输出覆盖审计统计：

```python
# @title: 读取采集记录并准备构建期索引 | Python 机制片段
from typing import Any

def merge_pso_collections(captured_records: list[dict[str, Any]],
                          valid_shader_ids: set[str],
                          target_profile: str) -> tuple[list[dict[str, Any]], dict[str, int]]:
    dedup_map: dict[tuple[Any, ...], dict[str, Any]] = {}
    unmapped_count = 0
    profile_filtered = 0

    for rec in captured_records:
        if rec.get("profile") != target_profile:
            profile_filtered += 1
            continue
        shader_id = rec.get("shader_stable_id", "")
```

对照当前构建的有效着色器集合过滤记录。只有仍可解析的组合才参与去重和覆盖统计。

```python
# @title: 剔除失效组合并统计预热覆盖 | Python 机制片段
        if shader_id not in valid_shader_ids:
            unmapped_count += 1
            continue
        state_sig = (
            shader_id, rec["vertex_layout_hash"], tuple(rec["rt_formats"]),
            rec["dsv_format"], rec["sample_count"], rec["state_bits"]
        )
        dedup_map.setdefault(state_sig, rec)

    stats = {
        "raw_records": len(captured_records), "profile_filtered": profile_filtered,
        "unmapped_dropped": unmapped_count, "valid_unique_keys": len(dedup_map),
    }
    return list(dedup_map.values()), stats
```

准备过程本身会改变线程负载和缓存状态。收集运行用于发现组合，计时运行使用冻结列表并关闭记录，再按同一路线测量首次使用尖峰。

## 提前准备与加载边界

运行时可以从即将加载的材质、顶点工厂和组件状态推导候选组合。候选准备得足够早，编译就有机会与其他加载工作重叠；准备过晚，首次绘制仍要等待。自动推导与运行记录可以共同使用，覆盖范围由实际组件、全局着色器和 RHI 支持决定。

Epic 的 PSO Precaching 文档区分组件与资源收集：资源自身仅掌握局部状态，需要结合组件信息才能补齐完整的渲染状态。引擎还提供代理创建延迟等策略，用于处理管线尚未完成的情况。2026-10-22 核对的网页为 UE 5.8 文档；具体项目应锁定自身引擎版本及 `GRHISupportsPSOPrecaching` 能力，按实测配置为准。

下面是应用层算法伪代码。两种准备系统的进度来自各自接口，工作总量在内容加载期间可能增长，因此界面不应把一个瞬时计数当作永久总量。

```text
// @title: 在必需管线就绪后进入场景 | 伪代码
// 加载中仍可能发现新组合。
request required content and pipeline combinations
while loading:
    update content loading progress
    collect newly requested pipeline work
    // 进入场景前还要保证对象仍被持有。
    poll completion of required pipeline requests
    keep loading UI responsive
    if discoveryClosed and contentReady and allRequiredRequestsReadyAndRetained:
        enter target scene
```

循环中的discoveryClosed由首屏内容发现阶段封闭必需键集合后置位；allRequiredRequestsReadyAndRetained要求每个键都已就绪并取得保留引用，Failed不满足该条件。这里的“完成”只覆盖已发现且被列为必需的请求。UE 5.8 文档说明 `FShaderPipelineCache::NumPrecompilesRemaining()` 可以查询组合缓存与 PSO Precaching 当前未完成的编译请求。计数归零仅表示当前已入队请求清空，后续内容加载仍可能新增请求，最终验证应在首次绘制时关联请求键与完成时间。

若等待时间超过产品预算，可以优先准备首屏组合，把其余工作限制在受控后台预算内。跳过对象、默认材质和现场同步创建分别牺牲画面完整性、外观或流畅度，策略必须按项目目标定义并记录触发次数。

### 请求时间与首用期限

设必需组合K在加载开始后的20毫秒被请求，创建在80毫秒完成，首个绘制在60毫秒需要它；即使列表覆盖了K，仍有20毫秒缺口。把请求提前到0毫秒且创建耗时不变，可在60毫秒完成，但并发争用也可能延长创建，必须比较实际完成时刻。若首用时查询不到K，先比对完整状态键；同一材质的四倍 MSAA 版本与单样本版本对应不同的完整状态键，会分别作为独立缓存项处理。

记录请求、完成、回收和首用四类事件，分别定位覆盖缺失、准备过晚与回收重建。下文用K说明就绪以后怎样保持到首用。

### 请求状态与首次使用

应用为每个完整PSO键维护一条请求记录，状态按`Missing→Queued→Creating→Ready`推进；创建错误进入`Failed`并保存错误码。再次请求同一键时，Queued或Creating返回同一请求，避免多个加载线程重复创建；Ready返回持有所有权的对象，使用者按GPU完成条件释放引用；Failed 按明确重试次数或回退策略处理，并与正常完成请求严格区分。缓存键的程序与状态字段见[[13_渲染架构/Pipeline State Object]]，记录里同时保存构建和目标设备兼容身份。

沿排队和创建两个状态分别检查取消条件，再看已经就绪的管线在什么条件下会重新变成缺失。

```mermaid
stateDiagram-v2
    [*] --> Missing
    state "缺失态 - 未登记完整 PSO 键" as Missing
    state "排队态 - 等待工作线程领取" as Queued
    state "编译态 - 后台构建管线对象" as Creating
    state "就绪态 - 可签发强引用保留令牌" as Ready
    state "失败态 - 记录错误码并走回退策略" as Failed
    state "取消态 - 释放请求并隔离过期回调" as Cancelled

    Missing --> Queued : 首次请求入队
    Queued --> Creating : 锁内领取任务
    Queued --> Cancelled : 最后等待者退出
    Creating --> Ready : 编译成功且设备与请求代次一致
    Creating --> Failed : 驱动或构建校验失败
    Creating --> Cancelled : 代次过期或无等待者丢弃
    Ready --> Missing : 无保留引用且被 LRU 回收
```

*Fig. 01 · 机制示意图：管线创建成功后还要匹配设备和请求代次，最后一个保留引用释放后才允许淘汰。*

首屏所需键集合在对应内容完成发现后封闭。进入场景的条件是这组键全部Ready，并且对应内容可用；只检查全局剩余数为零，可能把尚未发现的请求或已失败的请求误当作准备完成。需要在预算到期后继续时，渲染端对每次首用显式选择等待、占位或暂缓绘制，并记下键与发生时刻；后台创建完成后再在帧边界发布真实对象，避免记录命令期间替换仍在使用的对象。

首屏集合还绑定内容发现代次、着色器构建身份和目标渲染配置。加载期间更换画质或热更新内容时，在加载入口递增发现代次，重新枚举必需键；进入场景的门控仅认当前代次集合的 Ready 状态。已经发出的旧任务按自己的键和设备引用结清，新集合只消费匹配自身版本的请求。集合封闭与进入场景的比较经过同一入口，避免检查全部就绪后才发现目标配置已经变化。

### 就绪对象的保留与发布

首屏集合封闭时，加载器取得各请求的强引用或保留令牌。就绪状态和取得引用在同一缓存锁内检查：Ready必须同时有当前设备代次的可用对象，才能把引用交给调用方。LRU只移除没有保留者的缓存项；已经返回给加载器或录制任务的对象免受缓存淘汰影响。若预算不足以保留首屏集合，加载器按前述占位或暂缓策略重新安排内容，记录未满足的键，并在未满足项处理完毕前阻断正常首屏放行。

录制开始时，把请求引用转成该批命令的资源引用。录制结果在等待提交期间继续持有引用。取消请求先等待记录线程退出，再通过状态转换取得尚未提交的批次，随后释放引用；提交者取得同一批次后，将引用转入提交记录并挂到覆盖该批命令的完成值，GPU完成才释放。取消与提交只能有一方取得所有权，提交期间发生故障的批次按队列故障流程保留资源。加载器自己的保留持续到首屏录制者取得引用以后，两个阶段连续交接，中间保持强引用覆盖。假设K在80毫秒就绪、100毫秒成为LRU候选、200毫秒首次绘制，首屏保留使100毫秒的淘汰跳过K；只保存一个Ready布尔值会在200毫秒重新创建。

后台创建结果也携带设备代次和请求代次。设备重建后，完成回调在锁内比对设备代次与请求代次；代次不符时直接释放旧结果并保留当前请求，新设备缓存仅接纳同代次对象。设备代次变化会使首屏保留集合重新进入准备流程，新场景的加载门也仅响应当前代次的完成通知。

下方 C++ 机制片段展示缓存锁内如何通过设备代次（`deviceGen`）、请求代次（`requestGen`）与保留引用计数（`retainCount`）协调就绪对象发布、强引用签发与 LRU 淘汰保护：

```cpp
// @title: 校验编译回调的设备与请求代次 | C++ 机制片段
enum class PsoState { Missing, Queued, Creating, Ready, Failed, Cancelled };

struct PsoEntry {
    PsoState state = PsoState::Missing;
    uint64_t deviceGen = 0;
    uint64_t requestGen = 0;
    uint32_t waiters = 0;
    uint32_t retainCount = 0;
    std::shared_ptr<RhiPipeline> pipeline;
};

// 后台编译线程返回时在缓存锁内校验双代次并发布对象
bool PublishPso(PsoCache& cache, const PsoKey& key, uint64_t devGen,
                uint64_t reqGen, std::shared_ptr<RhiPipeline> compiled) {
    std::lock_guard<std::mutex> lock(cache.mutex);
    auto it = cache.entries.find(key);
    if (it == cache.entries.end() || devGen != cache.currentDeviceGen) return false;
    PsoEntry& e = it->second;
    if (e.state != PsoState::Creating || e.requestGen != reqGen) return false;
    if (e.waiters == 0) { e.state = PsoState::Cancelled; return false; }
```

回调仍属于当前请求且有等待者时，才把创建结果移入缓存。后续读取就绪对象时同步登记保留引用。

```cpp
// @title: 发布就绪对象并检查淘汰条件 | C++ 机制片段
    e.pipeline = std::move(compiled);
    e.deviceGen = devGen;
    e.state = PsoState::Ready;
    return true;
}

// 首屏加载器或录制线程在锁内原子检查 Ready 并递增保留计数
std::shared_ptr<RhiPipeline> TryRetainReady(PsoCache& cache, const PsoKey& key) {
    std::lock_guard<std::mutex> lock(cache.mutex);
    auto it = cache.entries.find(key);
    if (it == cache.entries.end()) return nullptr;
    PsoEntry& e = it->second;
    if (e.state != PsoState::Ready || e.deviceGen != cache.currentDeviceGen || !e.pipeline)
        return nullptr;
    ++e.retainCount; // LRU 淘汰仅扫描 retainCount == 0 的条目
    return e.pipeline;
}
```

同一键的请求可以被两个场景共同持有。场景A退出时只撤销A的等待者和保留引用，场景B仍需要的Creating任务继续。最后一个等待者离开时，可以撤销尚未开始的任务；已经进入驱动创建的任务保留输入与设备引用直到调用返回，再依据请求代次决定缓存结果或丢弃。重新进入场景的请求取得新的等待者身份，取消回调严格按等待者身份生效。这样退出加载界面时后台仍在读取的输入保持存活，另一场景的首屏准备也继续推进。

等待者加入、退出和工作线程领取Queued任务都经过同一缓存锁。设A是K的最后一个等待者，A退出与B请求竞争：若B先登记，A只移除自身；若A先把Queued改成Cancelled，B创建新请求代次，旧队列项领取时检查代次与状态后退出。若工作线程先取得Creating所有权，A只留下无人等待标记，输入仍由创建任务持有。创建返回时在锁内核对请求仍为当前代次，再发布Ready或丢弃结果。旧回调按完整请求身份（含请求代次）定位目标，确保同名键的新请求继续有效。这个仲裁把“最后一个等待者”从瞬时计数变成可执行的取消条件。

## 内存与编译预算

并行编译占用 CPU 和临时内存，过多工作线程会引入争用并拉长整体耗时。测量编译墙钟时间、峰值内存、加载界面帧时间和关键请求的等待时间，再设并发上限。帧数预算或毫秒预算限制的是调度策略，驱动的一次调用可能仍然耗时较长。

按质量档位或内容集合筛选候选，可以只准备当前配置启用的组合。LRU 回收内存对象则减少常驻量，但对象再次使用时仍可能重建；驱动缓存是否保留以及重建成本需要实测。关卡卸载时管线对象的销毁与保留周期由缓存策略与引用所有权统一决定。

## 图形接口与实现范围

Vulkan 提供管线缓存接口，缓存数据具有实现相关的兼容条件。D3D12 有缓存 PSO 与管线库等路径。Metal 提供 `MTLBinaryArchive`，可收集并序列化兼容管线的编译数据。OpenGL 的主要准备对象是 Program，程序二进制与并行编译能力分别由版本、扩展和驱动支持决定。

底层 API 提供的缓存能力需要结合具体引擎后端的实现核实是否已启用。是否保存运行中新发现的数据、什么时候写盘、如何处理不兼容缓存，都属于具体实现。查目标版本的缓存写入与加载入口，再用实际文件变化和冷暖运行确认。

## 冷启动复现与验证

### 固定设备和触发路线

先冻结构建、设备、驱动、画质和路线。在可控测试环境清除指定缓存，记录冷启动准备时间、峰值内存和首次使用事件；同样条件重复运行，记录暖缓存差异。内容路线至少包含首次特效、画质切换、新阴影组合与场景切换。

### 首次绘制前的事件归因

每个尖峰对应一个假设：若请求在使用前从未出现，是覆盖问题；已请求但未完成，是时机或编译预算问题；已完成仍卡顿，则继续检查对象回收、驱动工作和资源加载。主线程或渲染线程出现等待只是现象，需要时间线指向具体工作。

下方 C++ 机制片段按请求、编译完成、LRU 回收与首次绘制四类单调时间戳（单位：毫秒，负值表示未发生）对首用卡顿样本执行归因分类：

```cpp
// @title: 记录首次绘制相关的时间戳与故障类型 | C++ 机制片段
enum class HitchRootCause {
    CoverageMiss,           // 首次绘制前从未请求该完整键
    LatePrecompile,         // 已提前请求，但绘制发生时仍未完成
    EvictedBeforeFirstUse,  // 就绪后在首次绘制前被 LRU 回收
    CompileFailedFallback,  // 编译失败并触发回退路径
    PostReadyOverhead       // 就绪且保留，继续排查驱动延迟编译或资源加载
};

struct PsoEventTimelineMs {
    double requestedMs = -1.0;
    double completedMs = -1.0;
    double evictedMs   = -1.0;
    double firstDrawMs = -1.0;
    bool   compileFailed = false;
};
```

将请求、完成与淘汰时刻都对齐到首次绘制。先单独处理编译失败，再根据事件顺序定位卡顿原因。

```cpp
// @title: 按事件先后区分预热缺失、迟到与淘汰 | C++ 机制片段
HitchRootCause ClassifyFirstUseHitch(const PsoEventTimelineMs& ev) {
    if (ev.compileFailed)
        return HitchRootCause::CompileFailedFallback;
    if (ev.requestedMs < 0.0 || ev.requestedMs > ev.firstDrawMs)
        return HitchRootCause::CoverageMiss;
    if (ev.completedMs < 0.0 || ev.completedMs > ev.firstDrawMs)
        return HitchRootCause::LatePrecompile;
    if (ev.evictedMs >= ev.completedMs && ev.evictedMs <= ev.firstDrawMs)
        return HitchRootCause::EvictedBeforeFirstUse;
    return HitchRootCause::PostReadyOverhead;
}
```

本文给出调查流程与已核对的接口职责，未运行 Unreal 构建、设备编译或冷暖缓存性能实验。没有项目测量时，预热时长、内存收益和运行时卡顿率均保持未验证。

## 相关主题

- [[13_渲染架构/Pipeline State Object]]
- [[03_Shader编程/Shader Variant管理]]
- [[14_性能分析与优化/帧瓶颈诊断]]
- [[14_性能分析与优化/性能对照实验]]

## 参考资料

- Epic Games，[PSO Precaching](https://dev.epicgames.com/documentation/en-us/unreal-engine/pso-precaching-for-unreal-engine)，Component/Resource Precaching、编译等待与对象保留，2026-10-22 核对，网页标记 UE 5.8。
- Apple，[MTLBinaryArchive](https://developer.apple.com/documentation/metal/mtlbinaryarchive)，管线二进制归档接口。
- Khronos，[Vulkan Pipelines](https://docs.vulkan.org/spec/latest/chapters/pipelines.html)，Pipeline Cache：缓存数据的兼容与读取规则。
- Microsoft，[Managing Graphics Pipeline State](https://learn.microsoft.com/en-us/windows/win32/direct3d12/managing-graphics-pipeline-state-in-direct3d-12)，PSO 与动态状态的边界。
