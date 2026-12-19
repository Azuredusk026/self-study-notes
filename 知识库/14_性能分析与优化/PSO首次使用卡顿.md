# PSO首次使用卡顿

*[[00_知识库说明/知识地图#帧时间与性能优化|帧时间与性能优化专题]]　·　入门读 [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]*

第一次释放技能，火焰出现前画面停了一下。再放一次却很顺畅。第一次要加载纹理、创建粒子，还可能要为这次绘制创建**图形管线**（Graphics Pipeline）。要判断哪一步造成停顿，先找出绘制开始等资源的时刻。这是性能工作里最反复出现的困惑之一：同样的游戏逻辑、同样的资源包、同样的着色器，为什么唯独“第一次”要卡 200 ms，之后就再也不卡了？答案通常不在逻辑代码里，而在**管线状态对象**（Pipeline State Object, PSO）的准备链路上——真实的固定管线状态组合、驱动侧的准备、以及缓存里那个组合究竟有没有被提前造出来。

本篇按“**缓存键 + 事件时刻**”两条轴组织讨论：缓存键回答“缺的是哪一条组合”，事件时刻回答“它什么时候被需要、什么时候被造好”。因此全文的度量单位是毫秒制的单调时间戳，每个尖峰样本必须带四类时刻——请求（`requestedMs`）、创建完成（`completedMs`）、缓存回收（`evictedMs`）与首次绘制需求（`firstDrawMs`），负值表示该事件未发生。内容发现上有一个前提必须先固定：**采集运行与计时运行分列**，前者可以开记录、跑遍分支，后者用冻结的列表、关掉记录、按同一路线复现。

顺着“定位哪一个组合 → 保证被收集 → 算准提前量 → 保住就绪对象 → 归因与验证”的顺序，会依次撞上五个问题：

1. **预热列表里有火焰材质，为什么还要卡**：一个着色器配上不同附件格式、样本数和顶点布局，会变成多少条独立的完整管线？
2. **跑遍地图了，组合到底齐不齐**：怎样用稳定着色器标识把采集记录映射到当前版本、去重并按画质档过滤？
3. **列表齐了还是卡，缺的是什么**：K 在 20 ms 请求、60 ms 首用、80 ms 才创建完——20 ms 的缺口是怎么算出来的？
4. **就绪之后为什么还要重建**：80 ms 就绪、100 ms 被 LRU 淘汰、200 ms 才首用，靠什么防止它被提前回收？
5. **冷启动的尖峰怎么分类**：覆盖缺失、准备过晚、回收重建、编译失败回退、就绪后额外开销，各自长什么样？

## 从首次绘制回查缓存

[[13_渲染架构/Pipeline State Object|Pipeline State Object]] 把着色器与顶点布局、附件格式等状态组合成可绑定的管线。预热列表里有火焰材质，只说明引擎知道一部分候选。首次绘制需要的那个组合，必须在使用前创建完成，并且仍能从当前设备的缓存里取到。

### 绘制配置与缓存层次

同一着色器配上不同附件格式、样本数或顶点布局，会形成不同的完整管线状态。只预热材质名称无法证明这些组合都已准备。驱动还可能在创建或首次使用时完成设备相关工作，因此打包着色器字节码仅完成前端编译，无卡顿仍取决于完整状态组合与驱动侧准备是否就绪。

从构建到首次绘制，下面几类缓存分别省去不同的准备工作。

| 数据 | 保存内容 | 兼容与成本 |
|---|---|---|
| 组合描述列表 | 程序身份和渲染状态 | 可按目标配置随包发布，覆盖率取决于收集规则 |
| 驱动二进制缓存 | 特定实现准备的管线数据 | 按 API、设备与驱动兼容规则读取，更新后可能失效 |
| 内存管线对象 | 当前设备可使用的对象 | 占运行内存，回收后再次获取可能有成本 |

冷启动需要建立哪些层，决定启动工作量。热缓存减少对应层的准备工作，取用阶段仍可能产生查询、反序列化或对象构造耗时。发布新着色器、修改状态或升级驱动，都可能再次触发准备。测试报告应写清清除了应用列表、驱动缓存还是内存对象，避免把不同条件都叫作“清缓存”。

### 缓存键与设备兼容性

要把“哪条组合缺了”说清楚，先得定义什么叫“同一条组合”。下方 C++ 代码片段定义包含完整渲染状态与驱动兼容信息的 PSO 缓存键布局（着色器与顶点布局以 64 位稳定指纹表示，样本数与附件格式显式参与比较）。

*定义驱动兼容标记和管线状态键（C++ 片段）*

```cpp
// @title: PSO 缓存键 | 程序/顶点布局/附件/样本/光栅深度混合状态全参与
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

*按静态状态字段比较管线配置（C++ 片段）*

```cpp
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

有了完整的键，下一步就是把这把钥匙实际用到多少次数清楚：一条完整状态键对应一次真实的创建请求，漏掉一条就等于漏掉一次卡顿。

沿角色、技能和画质配置记录实际使用的组合，同时记下各自的首次触发事件。跑遍地图也可能漏掉只在释放技能时出现的阴影绘制。复现时要让同一个技能在目标画质和渲染路径下真正画出来。

构建时用稳定的着色器标识把记录映射到当前版本，按完整状态键合并重复请求。无法匹配的旧记录单独列出，回到相应技能重新采集。否则列表看起来很全，真正需要的组合仍可能缺失。

*读取采集记录并准备构建期索引（Python 片段）*

```python
# @title: 采集记录筛选 | 先按目标画质档过滤，再做完整键去重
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

*剔除失效组合并统计预热覆盖（Python 片段）*

```python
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

列表齐了，只说明引擎“知道”需要这些组合；要让它们在首用之前真的造好，还要回答时机问题。

运行时可以从即将加载的材质、顶点工厂和组件状态推导候选组合。候选准备得足够早，编译就有机会与其他加载工作重叠。准备过晚，首次绘制仍要等待。自动推导与运行记录可以共同使用，覆盖范围由实际组件、全局着色器和 RHI 支持决定。

UE 5.8 的 PSO Precaching 区分组件与资源收集。资源只掌握局部状态，需要结合组件信息才能补齐完整的渲染状态。若管线仍在创建，可以延迟创建渲染代理。使用前检查引擎版本、后端的 `GRHISupportsPSOPrecaching` 和运行配置。

下面是应用层算法伪代码。两种准备系统的进度来自各自接口，工作总量在内容加载期间可能增长，因此界面不应把一个瞬时计数当作永久总量。

*在必需管线就绪后进入场景（伪代码）*

```text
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

预编译计数归零后，首屏为什么还会卡？按 UE 5.8 文档，`FShaderPipelineCache::NumPrecompilesRemaining()` 统计组合缓存和 PSO Precaching 当前尚未完成的编译请求。后续加载的内容仍可能带来新请求。

加载器枚举完首屏必需的 PSO 键后，将 `discoveryClosed` 置为真。每个必需键都已就绪，且加载器已取得对应对象的保留引用，`allRequiredRequestsReadyAndRetained` 才成立。任何必需请求处于 `Failed` 都会阻止正常放行。验证时在首次绘制处记录实际使用的键，查出对应请求的完成时间，检查它是否赶上首用。

若等待时间超过产品预算，可以优先准备首屏组合，把其余工作限制在受控后台预算内。跳过对象、默认材质和现场同步创建分别牺牲画面完整性、外观或流畅度，策略必须按项目目标定义并记录触发次数。

### 请求时间与首用期限

设必需组合 K 在加载开始后的 20 毫秒被请求，创建在 80 毫秒完成，首个绘制在 60 毫秒需要它。即使列表覆盖了 K，仍有 20 毫秒缺口。把请求提前到 0 毫秒且创建耗时不变，可在 60 毫秒完成，但并发争用也可能延长创建，必须比较实际完成时刻。若首用时查询不到 K，先比对完整状态键。同一材质的四倍 MSAA 版本与单样本版本对应不同的完整状态键，会分别作为独立缓存项处理。

记录请求、完成、回收和首用四类事件，分别定位覆盖缺失、准备过晚与回收重建。下文用 K 说明就绪以后怎样保持到首用。

把准备工作放进一个串行编译线程。假设 K 在 20 ms 请求，实际编译需要 60 ms。另一项不急用的 J 已从 0 开始，占用线程到 45 ms，运行中不能抢占。K 的完成时刻是 `max(20,45)+60 = 105`，相对 60 ms 的首用点晚了 45 ms。

即使把 K 提前到 10 ms 请求，仍会等到 45 ms。若加载前就知道两个请求，可以先编 K，再编 J。K 会在 60 ms 就绪，J 则到 105 ms 才完成。只有 J 的首用足够晚，这样调整才合算。记录请求与完成之间的实际开工时刻，才能区分队列积压和单项编译过慢。

### 请求状态与首次使用

算清了时间缺口，接下来要把“谁在等这条请求、什么时候可以取消”管理起来。两个加载线程同时请求同一份 PSO 时，按完整键查找同一条记录。键中的程序与状态字段见 [[13_渲染架构/Pipeline State Object|Pipeline State Object]]。记录还要注明构建版本和目标设备的兼容信息，以便判断对象能否复用。

首次请求沿 `Missing→Queued→Creating→Ready` 推进。排队或创建期间，后来的线程加入已有请求。就绪后，每个使用者都取得对象的强引用，已提交的绘制要等 GPU 完成后才能释放引用。

创建出错时将状态记为 `Failed` 并保存错误码。再次请求时按预设次数重试，或执行回退策略。首屏检查仍将该键列为未就绪。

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

*图 1　管线创建成功后还要匹配设备和请求代次，最后一个保留引用释放后才允许淘汰。*

首屏所需键集合在对应内容完成发现后封闭。进入场景的条件是这组键全部 Ready，并且对应内容可用。只检查全局剩余数为零，可能把尚未发现的请求或已失败的请求误当作准备完成。需要在预算到期后继续时，渲染端对每次首用显式选择等待、占位或暂缓绘制，并记下键与发生时刻。后台创建完成后再在帧边界发布真实对象，避免记录命令期间替换仍在使用的对象。

首屏集合还绑定内容发现代次、着色器构建身份和目标渲染配置。加载期间更换画质或热更新内容时，在加载入口递增发现代次，重新枚举必需键。进入场景的门控仅认当前代次集合的 Ready 状态。已经发出的旧任务按自己的键和设备引用结清，新集合只消费匹配自身版本的请求。集合封闭与进入场景的比较经过同一入口，避免检查全部就绪后才发现目标配置已经变化。

### 就绪对象的保留与发布

状态机里有一条容易忽略的边：`Ready --> Missing`，触发器是“无保留引用且被 LRU 回收”。它就是“就绪了却还是卡”的典型成因，下面用一组具体时刻说明。

首屏集合封闭时，加载器取得各请求的强引用或保留令牌。就绪状态和取得引用在同一缓存锁内检查，Ready 必须同时有当前设备代次的可用对象，才能把引用交给调用方。LRU 只移除没有保留者的缓存项。已经返回给加载器或录制任务的对象免受缓存淘汰影响。若预算不足以保留首屏集合，加载器按前述占位或暂缓策略重新安排内容，记录未满足的键，并在未满足项处理完毕前阻断正常首屏放行。

假设 PSO 键 K 对应的对象在 80 毫秒时就绪，100 毫秒时成为 LRU 淘汰候选，首次绘制要等到 200 毫秒。加载器持有强引用，缓存就会在 100 毫秒时跳过 K。若只保存 `Ready` 标记，对象一旦被淘汰，首用时就得重新创建。

首屏录制线程先为这批命令取得对象引用，加载器随后才能释放自己的引用。命令录完后，批次在等待提交期间继续持有对象。取消和提交通过同一次状态检查与更新决定谁接管批次，只有一方能成功。

取消方先等录制线程退出，取得尚未提交的批次后释放引用。提交方接管时，把引用移入提交记录，登记覆盖这批命令的队列完成值，等 GPU 执行完再释放。提交期间若发生故障，按队列故障流程保留资源。

后台创建结果也携带设备代次和请求代次。设备重建后，完成回调在锁内比对设备代次与请求代次。代次不符时直接释放旧结果并保留当前请求，新设备缓存仅接纳同代次对象。设备代次变化会使首屏保留集合重新进入准备流程，新场景的加载门也仅响应当前代次的完成通知。

下方 C++ 代码片段展示缓存锁内如何通过设备代次（`deviceGen`）、请求代次（`requestGen`）与保留引用计数（`retainCount`）协调就绪对象发布、强引用签发与 LRU 淘汰保护。

*确认编译结果仍属于当前设备和请求（C++ 片段）*

```cpp
// @title: 管线条目 | 双代次 + 等待者计数 + 保留引用计数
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

*发布就绪对象并检查淘汰条件（C++ 片段）*

```cpp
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

同一键的请求可以被两个场景共同持有。场景 A 退出时只撤销 A 的等待者和保留引用，场景 B 仍需要的 Creating 任务继续。最后一个等待者离开时，可以撤销尚未开始的任务。已经进入驱动创建的任务保留输入与设备引用直到调用返回，再依据请求代次决定缓存结果或丢弃。重新进入场景的请求取得新的等待者身份，取消回调严格按等待者身份生效。这样退出加载界面时后台仍在读取的输入保持存活，另一场景的首屏准备也继续推进。

场景 A 是键 K 的最后一个等待者。A 退出时，场景 B 恰好也请求 K，后台线程正要取走排队任务。三方都要先取得同一把缓存锁，谁先取得锁决定这次请求能否取消。

若 B 先登记，A 退出只移除自己的等待记录。若 A 先将 `Queued` 改为 `Cancelled`，B 就为 K 发起新一代请求。后台线程取到旧队列项时，核对代次和状态后跳过它。

若后台线程已将任务改为 `Creating`，A 退出时只能标记无人等待。创建任务继续持有输入，直到驱动返回。回调在锁内按完整键和请求代次查找原请求，核对它是否仍有效，再决定发布 `Ready` 或丢弃结果。这样旧回调就不会取消 B 的新请求。

## 内存与编译预算

处理完对象生命周期，最后还要面对资源上限的约束。并行编译占用 CPU 和临时内存，过多工作线程会引入争用并拉长整体耗时。测量编译墙钟时间、峰值内存、加载界面帧时间和关键请求的等待时间，再设并发上限。帧数预算或毫秒预算限制的是调度策略，驱动的一次调用可能仍然耗时较长。

按质量档位或内容集合筛选候选，可以只准备当前配置启用的组合。LRU 回收内存对象则减少常驻量，但对象再次使用时仍可能重建。驱动缓存是否保留以及重建成本需要实测。关卡卸载时管线对象的销毁与保留周期由缓存策略与引用所有权统一决定。

## 图形接口与实现范围

预算与缓存策略最终要落到具体的 API 能力上。Vulkan 提供管线缓存接口，缓存数据具有实现相关的兼容条件。D3D12 有缓存 PSO 与管线库等路径。Metal 提供 `MTLBinaryArchive`，可收集并序列化兼容管线的编译数据。OpenGL 的主要准备对象是 Program，程序二进制与并行编译能力分别由版本、扩展和驱动支持决定。

底层 API 提供的缓存能力需要结合具体引擎后端的实现核实是否已启用。是否保存运行中新发现的数据、什么时候写盘、如何处理不兼容缓存，都属于具体实现。查目标版本的缓存写入与加载入口，再用实际文件变化和冷暖运行确认。

## 冷启动复现与验证

所有这些机制最终要用可复现的测量来验证。

### 固定设备和触发路线

先冻结构建、设备、驱动、画质和路线。在可控测试环境清除指定缓存，记录冷启动准备时间、峰值内存和首次使用事件。同样条件重复运行，记录暖缓存差异。内容路线至少包含首次特效、画质切换、新阴影组合与场景切换。

### 首次绘制前的事件归因

每个尖峰对应一个假设。若请求在使用前从未出现，是覆盖问题。已请求但未完成，是时机或编译预算问题。已完成仍卡顿，则继续检查对象回收、驱动工作和资源加载。主线程或渲染线程出现等待只是现象，需要时间线指向具体工作。

下方 C++ 代码片段按请求、编译完成、LRU 回收与首次绘制四类单调时间戳（单位为毫秒，负值表示未发生）对首用卡顿样本分类。

*记录首次绘制相关的时间戳与故障类型（C++ 片段）*

```cpp
// @title: 首用尖峰分类 | 六类根因覆盖覆盖缺失到就绪后开销
enum class HitchRootCause {
    MissingDraw,            // 窗口内没有首次绘制，无法确定等待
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

按同一缓存键、同一次创建的时间线分类。`firstDrawMs` 记录首次需要该对象的时刻，`compileFailed` 只表示截至该时刻已经确认的失败。缺少首次使用事件时保留缺失状态。

*按事件先后区分预热缺失、迟到与淘汰（C++ 片段）*

```cpp
// @title: 时间线归因 | 依次排除缺失、覆盖、失败、迟到、淘汰
HitchRootCause ClassifyFirstUseHitch(const PsoEventTimelineMs& ev) {
    if (ev.firstDrawMs < 0.0)
        return HitchRootCause::MissingDraw;
    if (ev.requestedMs < 0.0 || ev.requestedMs > ev.firstDrawMs)
        return HitchRootCause::CoverageMiss;
    if (ev.compileFailed)
        return HitchRootCause::CompileFailedFallback;
    if (ev.completedMs < 0.0 || ev.completedMs > ev.firstDrawMs)
        return HitchRootCause::LatePrecompile;
    if (ev.evictedMs >= ev.completedMs && ev.evictedMs <= ev.firstDrawMs)
        return HitchRootCause::EvictedBeforeFirstUse;
    return HitchRootCause::PostReadyOverhead;
}
```

回到首次使用的例子。如果等创建结束、真正发出绘制命令时才打点，就会把之前的等待全部漏掉。把首次需求标记放在查缓存之前，另记命令发出的时刻。若追踪在首次需求前结束，就无法据此判断准备是否及时。

## 相关主题

**试一试**　第一次进入房间卡顿，第二次顺畅，怎样验证和管线创建是否有关？

> [!question]- 展开看推理
> 记录冷启动的首次用时和管线创建事件，再在相同条件下做有针对性的预热对照。同时排查纹理加载等其他首次开销。

**试一试**　某条 PSO 的 `requestedMs = 20`、`completedMs = 80`、`evictedMs = 100`、`firstDrawMs = 200`，`compileFailed = false`。这属于哪一类根因？如果只加一行 `e.state = PsoState::Ready` 而不动 `retainCount`，分类会变成什么？

> [!question]- 展开看推理
> 四类时刻里 `requestedMs < firstDrawMs`，排除了覆盖缺失；已完成且未失败，排除了迟到与失败；`evictedMs` 落在 `[80, 200]` 区间内，所以分类是 `EvictedBeforeFirstUse`。这正是 `Ready --> Missing` 那条边的后果。
>
> 若只保存 `Ready` 标记而不在加载器侧递增 `retainCount`，LRU 扫描时会认为该条目无保留者，照样在 100 ms 把它回收。此时 `evictedMs` 仍落在区间内，分类不变；但如果没有打回收时间戳，就会误判成 `PostReadyOverhead`，转头去查驱动延迟编译，方向完全偏掉。
>
> 修法在 `TryRetainReady`：在缓存锁内同时校验 `state == Ready`、`deviceGen == currentDeviceGen` 与对象非空，然后 `++retainCount`；LRU 只扫 `retainCount == 0` 的条目。加载器与录制线程在命令录完、批次被提交记录接管之后才能释放引用。

[[00_知识库说明/知识地图#帧时间与性能优化|返回专题，选择其他读法]]

- [[13_渲染架构/Pipeline State Object|Pipeline State Object]]
- [[03_Shader编程/Shader Variant管理|Shader Variant管理]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]
- [[14_性能分析与优化/性能对照实验|性能对照实验]]

## 参考资料

- Epic Games，[PSO Precaching](https://dev.epicgames.com/documentation/en-us/unreal-engine/pso-precaching-for-unreal-engine)，UE 5.8 的组件与资源预缓存、编译等待和对象保留。
- Apple，[MTLBinaryArchive](https://developer.apple.com/documentation/metal/mtlbinaryarchive)，管线二进制归档接口。
- Khronos，[Vulkan Pipelines](https://docs.vulkan.org/spec/latest/chapters/pipelines.html)，Pipeline Cache，缓存数据的兼容与读取规则。
- Microsoft，[Managing Graphics Pipeline State](https://learn.microsoft.com/en-us/windows/win32/direct3d12/managing-graphics-pipeline-state-in-direct3d-12)，PSO 与动态状态的边界。
- [优化UE5的PSO卡顿：FileCache，PreCache和异步PSO](https://zhuanlan.zhihu.com/p/1898646962561094034)　FileCache 与异步 PSO 在工程侧的配合方式。
