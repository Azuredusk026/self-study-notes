# Command Buffer与帧提交

*[[00_知识库说明/知识地图#绘制命令和状态切换|绘制命令和状态切换专题]]　·　入门读 [[13_渲染架构/渲染命令的组织方式|渲染命令的组织方式]]*

画一辆行驶的车时，CPU 先把车身变换写进上传缓冲，再记录绑定缓冲和绘制网格的**命令**。**Command Buffer** 保存这些操作，提交后由 GPU 队列执行。命令引用的内存还得保留到 GPU 读完。

全文以 D3D12 风格的显式 API 为例，约定如下：完成值用单调递增的 `uint64_t` 计数器表达，`UINT64_MAX` 是设备移除的哨兵值而非合法完成值；一条命令列表绑定一个分配器，分配器重置会回收它发出的所有命令内存，因此必须在这些命令全部完成后才能重置；上传区间、描述符页与材质版本都由某个完成值保护；交换链图像索引与 CPU 帧资源槽位是两套独立编号，互不通用。

如果 CPU 已经开始准备下一帧，直接写回同一地址，上一帧的车就可能跳到新位置。**帧槽**把一起复用的命令存储、上传区间和描述符放在一起管理。顺着实现往下推，会依次遇到四个必须处理的关节：

1. **帧号轮换不等于「这个槽可以重写」**：帧号只能告诉你该查哪个槽，真正决定能不能写的是上次提交时登记的完成值。
2. **失败路径比成功路径长得多**：`Reset` 失败、`Close` 失败、`Signal` 失败、设备移除，这四种情况各自该不该销毁列表、能不能复用槽位？
3. **多线程录制怎么保证提交顺序**：阴影线程比主光照线程晚录完，凭什么保证主光照不会先提交、读到上一帧的深度？
4. **CPU 该等多久才算等到**：等待会截断 CPU/GPU 并行，但不等就只能延迟几帧读回——延迟读回的结果怎么和原始帧号对齐？

## 命令记录与完成

### 一帧的所有权

以两个帧槽轮换为例，第 2 帧会重新选中第 0 帧的槽。帧号只能告诉 CPU 去查哪一个槽。沿图找到上次提交发出的信号，才能判断这个槽是否可写。

```mermaid
flowchart LR
    A["游戏状态快照"] --> B["渲染线程组织通道"]
    B --> C["记录命令"]
    C --> D["队列提交并 Signal"]
    D --> E["GPU 执行完成"]
    E --> F["帧资源可复用"]
```

*图 1　一帧从状态快照到命令提交的过程，以及帧资源可以复用的时点。*

每个尚未执行完的帧各自持有命令分配器、上传区间和临时描述符。把最后提交的完成值记在槽位里，下次复用先检查这个值，就能知道旧GPU工作是否仍在使用它。交换链图像索引仅标识本次取得的显示图像，与CPU帧资源槽位属于两套独立索引，分别管理。

### D3D12 的安全复用

以下是 D3D12 调用顺序轮廓，输入为一组帧资源。完成事件已创建为自动复位事件，由当前等待者独占。交换链获取由宿主提供。`RecordFrame`在记录端验证输入，API记录错误还会由Close返回。同一队列由提交协调者串行执行Execute、分配完成值与Signal，`nextFence`在这个串行区间递增。`HandleSubmissionFailure`按下节规则停止正常帧循环并处理提交故障。

*检查帧槽完成值并等待事件（C++ 片段）*

```cpp
Frame& frame = frames[frameSlot];
UINT64 completed = fence->GetCompletedValue();
if (completed == UINT64_MAX) {
    HandleSubmissionFailure(DXGI_ERROR_DEVICE_REMOVED);
    return;
}
while (completed < frame.completionValue) {
    HRESULT eventResult = fence->SetEventOnCompletion(
        frame.completionValue, completionEvent);
    if (FAILED(eventResult)) {
        HandleSubmissionFailure(eventResult);
        return;
    }
    DWORD waitResult = WaitForSingleObject(completionEvent, INFINITE);
    if (waitResult != WAIT_OBJECT_0) {
        HRESULT error = waitResult == WAIT_FAILED
            ? HRESULT_FROM_WIN32(GetLastError()) : E_FAIL;
        HandleSubmissionFailure(error);
        return;
    }
```

事件唤醒后，循环仍需重新读取完成值并检查设备状态。只有旧命令执行完毕，才能重置分配器。

*复查完成值并重置命令列表（C++ 片段）*

```cpp
    completed = fence->GetCompletedValue();
    if (completed == UINT64_MAX) {
        HandleSubmissionFailure(DXGI_ERROR_DEVICE_REMOVED);
        return;
    }
}
HRESULT resetResult = frame.allocator->Reset();
if (FAILED(resetResult)) {
    HandleSubmissionFailure(resetResult);
    return;
}
resetResult = commandList->Reset(frame.allocator.Get(), initialPipeline);
if (FAILED(resetResult)) {
    HandleSubmissionFailure(resetResult);
    return;
}
```

重置成功后才开始录制新帧。命令列表关闭且提交成功后，还要确认队列已接受信号请求，才能更新槽位的完成值。

*提交帧命令并登记下次复用条件（C++ 片段）*

```cpp
RecordFrame(commandList.Get(), frame);
HRESULT closeResult = commandList->Close();
if (FAILED(closeResult)) {
    HandleSubmissionFailure(closeResult);
    return; // 此列表没有提交，不能继续Execute
}
ID3D12CommandList* lists[] = {commandList.Get()};
queue->ExecuteCommandLists(1, lists);
const UINT64 submittedValue = nextFence++;
HRESULT signalResult = queue->Signal(fence.Get(), submittedValue);
if (FAILED(signalResult)) {
    HandleSubmissionFailure(signalResult); // 停止复用，进入下节故障路径
    return;
}
frame.completionValue = submittedValue;
```

示例在同一队列提交后signal，完成值覆盖它之前的工作。多队列共同使用同一资源时，回收还要覆盖所有相关队列的最后访问。allocator重置会回收命令内存，所以它分配的命令都完成后才能重置。上传区间和描述符回收采用相同的完成条件。命令列表对象复用与 allocator 内存重置各自遵循独立的 API 限制，须分别校验完成条件。

槽位 0 记录的目标值为 17，图形队列只完成到 16，就算交换链已经返回图像 0，也要等到 17 才能重写该槽。如果复制队列还在用这段内存，就再查复制队列自己的完成值，或让两条队列汇合后发出一个覆盖全部访问的信号。

### 提交失败与资源状态

帧槽位从可复用进入记录中，提交后要等 GPU 完成才能复用。出错时先查命令是否已交给队列。`Reset` 失败就停止录制，`Close` 失败就停止提交。这两种情况下都可以保存诊断并清理未提交记录。D3D12 中 `Close` 失败的命令列表无法再次 `Reset`，后续帧需要销毁并重建该列表。

若已调用 `ExecuteCommandLists`，随后的 `Signal` 失败时 GPU 仍可能正在执行命令。此时缺少能证明执行完成的信号。保留槽位和所有依赖该完成值的资源，进入提交或设备故障处理，确认队列或设备已终止后再销毁。

`GetCompletedValue`在设备移除时返回UINT64_MAX作为设备故障哨兵值，与正常命令完成信号含义截然不同。若只比较数值大小，设备故障会被误判为可以重置所有帧槽位。示例在等待前后都先识别这个哨兵值并转入故障路径。事件注册失败直接离开等待路径。事件唤醒仅表示通知到达，唤醒后仍须重新查询完成值确认满足本槽位条件后再继续。完成值计数不分配UINT64_MAX，并在接近回绕时排空与重建该计数纪元。

下表汇总命令录制与提交各阶段发生异常或取消时的资源所有权与恢复动作。

| 阶段 / 异常事件 | GPU 执行可能性 | 槽位与资源持有规则 | 恢复与清理动作 |
| --- | --- | --- | --- |
| `allocator->Reset` 或 `list->Reset` 失败 | 无 | 保持槽位空闲，未写入新提交引用 | 中止本帧录制并记录错误诊断 |
| `commandList->Close` 失败 | 无 | 命令尚未入队，释放未提交批次引用 | 禁止提交。销毁并重建损坏的命令列表 |
| 已 Close 待提交批次被取消 | 无 | 通知录制线程退出后收回录制期引用 | 直接销毁列表与临时提交计划 |
| `Execute` 后 `queue->Signal` 失败 | GPU 可能已消费 | 槽位保持不可覆盖，禁止复用依赖资源 | 转入设备/提交故障路径，待队列终止后销毁 |
| `GetCompletedValue == UINT64_MAX` | 设备已移除 | 视为故障哨兵值，停止全部槽位复用 | 跳过常规等待与重置，进入设备重建或退出流程 |

正常路径可以提前给本帧预留唯一完成值，Signal成功后将它登记为槽位的回收条件。上传、描述符和allocator都挂到这个条件。只供CPU组织命令的场景快照可以在所有记录任务结束后回收，但写进命令的资源、描述符页和材质版本必须由记录结果继续持有。列表已Close、尚在协调者队列里等待提交期间，该批次尚未进入GPU队列，资源引用寿命须由提交协调者持续持有直至完成提交并绑定完成值。

协调者把记录结果从Recorded切换到Submitting时，将整批引用交给提交记录，再释放录制持有，交接期间始终有人持有资源。提交成功后，引用等到覆盖所有消费者队列的完成条件成立才释放。取消只能取得尚未提交的记录结果。先通知记录任务停止并等待它们退出，再销毁列表及其引用。取消与提交竞争同一个状态转换，已经进入Submitting的批次由提交或故障路径处理。具体描述符、材质版本和纹理的联合持有见 [[13_渲染架构/GPU资源绑定|GPU资源绑定]]。

下面的代码演示批次状态机在提交与取消竞争下的原子所有权交接（`BatchState` 标识命令批次生命周期，资源引用在交接至 `SubmissionRecord` 后才释放录制端持有）。

*记录批次状态与录制期间持有的资源（C++ 片段）*

```cpp
enum class BatchState : uint32_t { Recording, Recorded, Submitting, Submitted, Cancelled };

struct RecordedBatch {
    std::atomic<BatchState> state{BatchState::Recording};
    ID3D12GraphicsCommandList* cmdList = nullptr;
    std::vector<ResourceRef> retainedRefs; // 录制期持有的纹理、描述符页与材质版本
    uint64_t completionFence = 0;
};

bool TryClaimForSubmit(RecordedBatch& batch, std::vector<ResourceRef>& outSubmitRefs)
{
    BatchState expected = BatchState::Recorded;
```

提交和取消都以已录制状态为起点。只有原子操作成功的一方能接管资源引用。

*在提交与取消之间确定引用归属（C++ 片段）*

```cpp
    if (!batch.state.compare_exchange_strong(expected, BatchState::Submitting))
        return false; // 已被取消或尚未录制完成
    outSubmitRefs = batch.retainedRefs; // 先复制到提交记录，保持交接期引用不断裂
    batch.retainedRefs.clear();
    return true;
}

bool TryCancelBeforeSubmit(RecordedBatch& batch)
{
    BatchState expected = BatchState::Recorded;
    if (!batch.state.compare_exchange_strong(expected, BatchState::Cancelled))
        return false; // 已进入 Submitting 或 Submitted，交由提交/故障路径退休
    batch.retainedRefs.clear();
    SafeRelease(batch.cmdList);
    return true;
}
```

两个函数都以 `expected = Recorded` 做一次 CAS，只有一个能把它推离 `Recorded`：抢到 `Submitting` 的那方负责提交并在之后释放引用，抢到 `Cancelled` 的那方负责销毁列表。注意 `outSubmitRefs = batch.retainedRefs` 是先复制再清空——如果反过来先清空再复制，交接窗口里就会出现一段无人持有的空档。

## 记录与排队策略

### 多线程记录

不同线程可以记录相互独立的命令列表。每条列表使用满足 API 线程约束的分配器或命令池，并共享只读的场景快照。录制顺序在 CPU 上无关，提交顺序与资源依赖仍需统一组织。

渲染线程和 RHI 线程是引擎的软件分工，GPU graphics/compute/copy queue 是硬件提交接口，两者不一一对应。线程数更多可能降低记录耗时，也可能增加小任务调度与锁竞争。

假设阴影和主光照的命令分别要录 3 ms 和 5 ms，两个线程同时起步，队列起初空闲。阴影在 GPU 上用 4 ms，主光照用 2 ms，后者依赖前者。忽略提交开销，比较两种时间表。

```text
等齐再交    0 ── 录制 ── 5 ── 阴影 ── 9 ── 主光照 ── 11
分别提交    0 ─ 录制 ─ 3 ── 阴影 ── 7 ── 主光照 ── 9
                         主光照命令在 5 就绪，仍需等到 7
```

第二行主光照最早从 `max(5, 3+4)` 开始。若前一帧已经占用队列到第 6 ms，两种安排都要等到第 6 ms 才能开始画阴影，最终同在第 12 ms 结束。拆分提交能填补队列空闲，也增加提交次数，判断时要把前一帧一起展开。

### 记录结果与提交顺序

假设阴影列表S写深度D，主列表L读取D。CPU线程先录完L、后录完S属于正常并行录制顺序，因为记录阶段仅序列化命令。提交阶段由协调线程按S、依赖转换、L的顺序统一提交。若按线程完成顺序提交L、S，L就可能读到上一帧的D。单条命令列表自身合法仅保证局部有效，跨列表数据依赖须由协调者根据读写关系生成提交顺序和屏障，具体访问规则见 [[13_渲染架构/GPU同步与屏障|GPU同步与屏障]]。

协调者还要处理前驱取消。若S在提交前失败，依赖S的新版本D的L一并取消并释放其录制引用。只有重新录制L并显式选择仍有效的旧D，才可继续提交。若S已经进入队列，后续L取消只停止消费，S及其资源仍按实际提交完成条件退休。提交计划同时保存资源版本与依赖批次，所以取消不会留下“命令合法但生产者不存在”的消费者。

下面的代码演示提交协调者对多线程录制批次执行依赖排序与前驱失败级联取消（输入 `batches` 为并行录制完成的无序批次列表，每个批次声明依赖的 `predecessorId`，`UINT32_MAX` 表示无前驱）。

*记录并行批次的前驱关系（C++ 片段）*

```cpp
struct SubmitNode {
    uint32_t batchId;
    uint32_t predecessorId; // UINT32_MAX 表示无前驱依赖
    bool     recordOk;      // Close 成功且未被上游取消
    ID3D12CommandList* list;
};

std::vector<ID3D12CommandList*> BuildOrderedSubmitPlan(std::vector<SubmitNode>& nodes)
{
    std::unordered_map<uint32_t, SubmitNode*> byId;
    for (auto& n : nodes) byId[n.batchId] = &n;

    // 级联取消：前驱录制失败或缺失时，同步作废下游消费者批次
    bool changed = true;
```

从已知的失败批次出发，沿前驱关系传播取消状态。剩余批次只有在前驱条件满足时才能提交。

*传播前驱失败并按依赖提交批次（C++ 片段）*

```cpp
    while (changed) {
        changed = false;
        for (auto& n : nodes) {
            if (!n.recordOk || n.predecessorId == UINT32_MAX) continue;
            auto it = byId.find(n.predecessorId);
            if (it == byId.end() || !it->second->recordOk) {
                n.recordOk = false;
                changed = true;
            }
        }
    }

    std::vector<ID3D12CommandList*> ordered;
    std::unordered_set<uint32_t> emitted;
    auto emitRecursive = [&](auto&& self, SubmitNode* n) -> void {
        if (!n || !n->recordOk || emitted.count(n->batchId)) return;
        if (n->predecessorId != UINT32_MAX) self(self, byId[n->predecessorId]);
        emitted.insert(n->batchId);
        ordered.push_back(n->list);
    };
    for (auto& n : nodes) emitRecursive(emitRecursive, &n);
    return ordered;
}
```

`while (changed)` 的收敛轮数上限等于依赖链长度，配置里出现环路时会在这里自旋——上线前应加一次性环检测，或给迭代次数封顶并把环当作配置错误上报。后半段的前序遍历同时起「去重」和「拓扑排序」两个作用：`emitted` 保证每个批次只入队一次，递归先发前驱再发自己，才得到满足依赖的提交顺序。

### 在途帧数量

更多在途帧能让 CPU 和 GPU 重叠，也增加未呈现工作的排队量、内存和潜在输入延迟。实际输入延迟由帧资源环大小、交换链缓冲数、present 模式和引擎限帧策略共同决定，单凭“缓冲数为三”无法直接换算为三帧输入延迟。

CPU 读回需要确认复制完成。每帧立即等待会截断 CPU/GPU 并行。非实时决策可采用延迟几帧读取，结果附原始帧号。

以下 C++ 代码片段演示附带原始帧号的延迟异步读回环，输入复制队列围栏 `copyFence` 与固定容量读回槽位数组，每帧非阻塞轮询 `GetCompletedValue()` 并先校验 `UINT64_MAX` 设备移除哨兵，仅消费已完成的槽位并按原始 `sourceFrameId` 交付结果，避免同步等待截断 CPU 与 GPU 并行流水。

*为读回槽位保存来源帧号和完成条件（C++ 片段）*

```cpp
// 机制片段：带原始帧号标记的非阻塞延迟读回环（独立于交换链图像索引）
struct ReadbackSlot {
    uint64_t    sourceFrameId  = 0;
    uint64_t    copyFenceValue = 0;
    const void* mappedCpuData  = nullptr;
    size_t      byteSize       = 0;
    bool        pending        = false;
};

struct ReadbackResult {
    uint64_t             sourceFrameId = 0;
    std::vector<uint8_t> payload;
};
```

轮询复制队列时，先检查设备状态。结果就绪后按槽位记录的原始帧号交付，保持数据与采样时刻一致。

*按完成值提取已就绪的读回结果（C++ 片段）*

```cpp
bool PollCompletedReadback(ID3D12Fence* copyFence, std::vector<ReadbackSlot>& ring,
                           ReadbackResult& outResult, bool& outDeviceRemoved)
{
    const uint64_t completed = copyFence->GetCompletedValue();
    if (completed == UINT64_MAX) {
        outDeviceRemoved = true; // 设备移除哨兵，停止复用并交由故障路径处理
        return false;
    }
    for (ReadbackSlot& slot : ring) {
        if (!slot.pending || completed < slot.copyFenceValue) continue;
        outResult.sourceFrameId = slot.sourceFrameId;
        outResult.payload.assign(static_cast<const uint8_t*>(slot.mappedCpuData),
                                 static_cast<const uint8_t*>(slot.mappedCpuData) + slot.byteSize);
        slot.pending = false; // 读回拷贝完成后释放槽位供后续帧复用
        return true;
    }
    return false;
}
```

这里每次轮询只取一个就绪槽位，其余留在环里等下一次；如果改成一次性清空所有就绪槽位，调用方就分不清哪份结果对应哪一帧，所以必须随结果一起交出 `sourceFrameId`。

## 引擎的提交入口

Unity `ScriptableRenderContext.Submit` 提交已组织的渲染工作，资源释放应交给对应生命周期接口。Unreal 渲染线程和 RHI 命令列表将平台无关请求转交后端。两者的 CPU 标记时间需与 GPU 时间区分。

## 验证方法

- 增加 GPU 负载，让 CPU 快速循环。检查上传数据是否跨帧串色或命令 allocator 重置时报错。
- 改变在途帧数量，记录 CPU 等待、GPU 空闲、内存峰值和输入到显示延迟。
- 用不同帧标记做异步回读，确认返回帧号与提交记录一致。
- 暂时单线程录制，再对比多线程版本输出与记录开销，排除共享可变状态问题。

## 相关主题

**试一试**　CPU 已经把绘制提交到队列，可以立刻把上传内存改写成下一帧内容吗？

> [!question]- 展开看推理
> 提交只表示工作进入队列。等使用这段内存的命令完成，或换到一段没有在途读取的区域。

[[00_知识库说明/知识地图#绘制命令和状态切换|返回专题，选择其他读法]]

- [[02_GPU与光栅化管线/渲染帧流程|渲染帧流程]]
- [[13_渲染架构/GPU同步与屏障|GPU同步与屏障]]
- [[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]]

## 参考资料

- [Microsoft，ID3D12GraphicsCommandList::Reset](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/nf-d3d12-id3d12graphicscommandlist-reset)、[Close](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/nf-d3d12-id3d12graphicscommandlist-close) 说明 HRESULT 失败路径及 Close 失败后的列表状态。
- [Microsoft，ID3D12Fence::GetCompletedValue](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/nf-d3d12-id3d12fence-getcompletedvalue) 规定设备移除时返回 `UINT64_MAX`。

- [Microsoft，SetEventOnCompletion](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/nf-d3d12-id3d12fence-seteventoncompletion)　事件注册具有HRESULT失败路径。
- [D3D12 Command Queues and Lists](https://learn.microsoft.com/en-us/windows/win32/direct3d12/command-queues-and-command-lists)。
- [Vulkan Command Buffers](https://docs.vulkan.org/spec/latest/chapters/cmdbuffers.html)，pending 状态与重用限制。
- [Vulkan Frames in Flight](https://docs.vulkan.org/tutorial/latest/03_Drawing_a_triangle/03_Drawing/03_Frames_in_flight.html)。

- [理解 FrameGraph](https://zhuanlan.zhihu.com/p/639001043)　命令批次、依赖排序与资源回收在渲染图层中的组织方式。
- [剖析虚幻渲染体系（11）- RDG](https://zhuanlan.zhihu.com/p/101149903)　引擎侧多队列提交、完成值追踪与资源回收的工程实现。
