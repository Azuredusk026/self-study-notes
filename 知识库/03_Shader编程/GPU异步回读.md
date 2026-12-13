# GPU异步回读

CPU立即读取刚算出的GPU结果，会等待前面整条队列。异步回读先安排复制，后续再使用已完成请求；它把等待转成数据年龄，因此完成值、容量与失效策略是同一条实现链。

## 异步回读与延迟数据

结果需要回到 CPU 时（例如 CPU 侧执行剔除），同步回读会让 CPU 硬等 GPU，形成流水线停顿。异步回读把等待从当前CPU调用移到请求完成之后，仍占用复制与带宽，完成延迟由队列负载决定。

工程做法是维护一个环形队列：本帧使用最新已完成的回读结果，同时提交本帧的新请求。队列长度受请求频率、完成延迟与内存预算共同约束。所有槽仍在途时，可以跳过本帧请求，不能覆盖GPU尚在写的回读区。

### 延迟消费与保守失效判断

旧数据可能因相机或场景变化失效，因此消费前检查年龄与产生条件。以下 Unity C# 片段以当前与记录帧的世界空间相机位置 `currentCameraPosWS`/`recordCameraPosWS`（单位：m）、前向向量 `currentCameraForwardWS`/`recordCameraForwardWS`、帧龄 `frameAge`（单位：帧）及对应阈值为输入，判定结果失效时调用 `SkipCullingThisFrame()` 保守回退：

```csharp
// @title: 基于相机位移、朝向与帧龄的回读失效判定 | Unity C# 机制片段
var isTooFarAway = Vector3.Distance(currentCameraPosWS, recordCameraPosWS) >= maxCameraDistance;
var isDifferentDir = Vector3.Dot(currentCameraForwardWS, recordCameraForwardWS) <= minDirectionCosine;
var isStale = frameAge > maxResultAge;

// 任一失效条件触发时放弃旧剔除结果，保守回退为全量提交
if (isTooFarAway || isDifferentDir || isStale)
{
    SkipCullingThisFrame();
}
```

这是Unity风格C#条件片段，阈值来自项目空间与延迟预算；相机变化检查不能保证场景遮挡未变，还要检查场景版本或对象变化。实际Unity运行UNVERIFIED。失效策略的方向必须是保守的：剔除失效时宁可多提交绘制，也不能漏画；多画只是掉帧，漏画是可见的画面错误。

## 请求完成与发布

### 环形槽位状态机与乱序过滤

下面的时序图追踪一次异步回读从申请槽位、GPU 复制到乱序过滤与保守消费的完整交互，重点关注逻辑发布资格（`epoch` 与 `sequence`）与物理槽位回收的分离：

```mermaid
sequenceDiagram
    participant CPU as CPU逻辑与提交
    participant Slot as 环形队列槽位
    participant GPU as GPU复制队列

    CPU->>Slot: 申请空闲槽，记录 sequence 与 sceneEpoch
    Slot->>GPU: 调度异步 Readback 复制命令
    Note over CPU,GPU: CPU继续推进后续帧，消费上一份已发布结果
    GPU-->>Slot: 复制完成并触发回调或 done 标志
    CPU->>Slot: 检查 hasError，在有效帧寿命内拷贝数据
    alt epoch 一致且 sequence 大于已发布序号
        Slot-->>CPU: 发布为最新可读结果，随后释放槽位为空闲
    else 乱序迟到或 sceneEpoch 已过期
        Slot-->>CPU: 丢弃发布，仅回收物理槽位为空闲
    end
    Note over CPU: 消费前校验相机距离、朝向与数据年龄，超限走保守回退
```
*Fig. 01 · 流程图：环形队列槽位调度异步 GPU 回读、乱序与代次过期过滤以及物理槽位回收时序。*

每条请求保存生产序号、场景代次、相机条件和状态。状态至少包括空闲、在途和可消费；CPU读取回调数据后复制到自己持有的结果缓冲，再释放槽位。取消业务消费只增加场景代次，已经提交的GPU复制仍按其完成事件回收资源。以下五阶段状态流转契约规定了提交、完成、发布、回收与消费的边界条件：

```text
// @title: 异步回读五阶段状态流转契约 | 状态机伪代码
提交：找到空闲槽，保存(sequence, sceneEpoch)，发出请求；满队列则跳过
完成：先检查错误；成功时在API允许的数据寿命内复制结果
发布：请求epoch等于当前epoch，且sequence大于已发布序号时替换结果
回收：无论是否发布，都在复制完成后把槽标为空闲
消费：检查数据年龄、相机条件和场景变化；不满足时使用保守结果
```

例如序号9先完成并发布，序号8随后完成，8只回收槽位，不覆盖9。这可以避免完成顺序把“最新结果”退回过去。场景卸载后即使旧请求成功，也因代次不同而丢弃发布；其源资源和回读内存仍须保留到复制完成。

以下是环形回读队列槽位轮询、乱序过滤与代次失效回收的 C# 最小参考实现：每个槽位保存提交序号 `sequence` 与场景代次 `epoch`，在 `done` 置位后检查 `hasError`，仅当 `epoch` 一致且 `sequence` 严格递增时将一帧有效视图复制至 `latestCopy` 并发布，全部已完成槽位统一释放复用。

```csharp
// @title: 环形槽位轮询、乱序过滤与过期回收 | C# 最小参考实现
struct ReadbackSlot {
    public bool inFlight; public ulong sequence; public uint epoch;
    public AsyncGPUReadbackRequest request;
}

void PollAndPublishSlots(
    ReadbackSlot[] ring, uint activeEpoch, ref ulong publishedSeq, byte[] latestCopy) {
    for (int i = 0; i < ring.Length; ++i) {
        if (!ring[i].inFlight || !ring[i].request.done) continue;
        bool validData = !ring[i].request.hasError
                      && ring[i].epoch == activeEpoch
                      && ring[i].sequence > publishedSeq;
        if (validData) {
            var view = ring[i].request.GetData<byte>();
            if (view.Length == latestCopy.Length) {
                view.CopyTo(latestCopy);
                publishedSeq = ring[i].sequence;
            }
        }
        // 无论发布、过期或失败，物理复制结束后均回收槽位
        ring[i].inFlight = false;
    }
}
```

Unity 6000.0的`AsyncGPUReadbackRequest`结果只在成功完成后的一帧内可访问，随后请求由内部释放。轮询时同时检查`done`与`hasError`，需要长期保留的数据及时复制；即使长期持有请求结构体，`GetData`返回视图的底层数据仍会在一帧后被内部回收。`WaitForCompletion`会引入等待，应只用于明确接受阻塞的关闭或工具流程。

### 三槽位时序与代次切换算例

三个槽的状态可以按提交与完成事件逐项追踪。帧10提交请求10到槽0，帧11提交11到槽1，帧12提交12到槽2；在任何请求完成前，帧13没有空槽，跳过新请求。若12先完成，复制并发布12后释放槽2；10随后完成只释放槽0，不把已发布序号降到10。帧14可把新请求14写入槽0，前提是10的复制已经物理完成。

若此时场景代次从4改为5，仍在途的11携带代次4，完成后仅触发槽位回收；新请求同时携带代次5。业务取消只撤销该请求的发布资格，GPU仍会按已提交命令写完旧槽。逐槽保存代次和序号可清晰区分“结果已过期丢弃”与“物理存储可安全复用”两种状态。

### 运行边界与回退策略

| 运行边界场景 | 发布与序号处理 | 槽位与源资源回收规则 | CPU 消费侧策略 |
| :--- | :--- | :--- | :--- |
| 环形队列满槽 | 跳过本帧新请求，维持既有已发布结果 | 保持在途槽位独占，禁止覆盖 GPU 写入区 | 继续使用上一份有效结果，超龄后回退 |
| 乱序完成（旧序号晚于新序号） | 比较 `sequence` 后跳过发布，保留新序号结果 | 物理复制完成后正常将旧槽标为空闲 | 始终读取最高已发布序号的数据 |
| 场景切换或业务取消 | 递增 `sceneEpoch`，撤销旧代次发布资格 | 保持源资源与回读内存存活，待 GPU 写完再回收 | 新代次首份结果就绪前走保守全量路径 |
| 请求失败 (`hasError`) | 丢弃该次输出并记录诊断状态 | 释放对应槽位供后续帧复用 | 回退至保守策略（如跳过剔除全量绘制） |
| 数据过龄或相机位移/旋转超阈 | 保留已发布缓存，当前帧跳过业务应用 | 与槽位回收解耦，按正常周期轮转 | 宁可多提交绘制，确保画面零漏画 |

## 验证方法

用递增帧编号写入请求，CPU同时显示生产帧、完成帧与使用帧。测试取消、场景卸载、请求失败和环容量耗尽。结果过期时采用保守行为，源资源必须活到复制结束。

### 回读提交与源资源安全释放

以下 C# 机制片段展示回读请求提交、满槽跳过统计与安全释放检查逻辑：输入为待回读的 `GraphicsBuffer`、当前帧号 `frameIndex` 与环形槽位数组 `ring`，队列满槽时跳过本帧请求并累计 `skippedSubmits`，且仅当全部在途槽位完成后才允许释放源缓冲。

```csharp
// @title: 回读请求入队、满槽跳过与源缓冲释放守卫 | C# 机制片段
struct ReadbackDiagnostics { public ulong submittedFrame, publishedFrame, skippedSubmits; }

bool TryEnqueueReadback(GraphicsBuffer source, ReadbackSlot[] ring, uint activeEpoch,
    ulong frameIndex, ref ulong nextSequence, ref ReadbackDiagnostics diag) {
    for (int i = 0; i < ring.Length; ++i) {
        if (ring[i].inFlight) continue;
        ring[i].inFlight = true;
        ring[i].sequence = ++nextSequence;
        ring[i].epoch = activeEpoch;
        ring[i].request = AsyncGPUReadback.Request(source);
        diag.submittedFrame = frameIndex;
        return true;
    }
    // 环形队列满槽时跳过本帧请求，保护 GPU 正在写入的在途槽位
    diag.skippedSubmits++;
    return false;
}

bool CanReleaseSourceBuffer(ReadbackSlot[] ring) {
    for (int i = 0; i < ring.Length; ++i)
        if (ring[i].inFlight) return false;
    return true;
}
```

实现状态：[shader_models.py](../examples/revision/shader_models.py)与[test_shader.py](../examples/revision/test_shader.py)检查满队列、乱序完成、请求失败和代次失效后的回收。它是CPU状态模型，不模拟实际GPU复制；Unity回调、资源释放和帧内数据寿命需在目标工程验证。

## 相关主题

- [[13_渲染架构/GPU资源生命周期]]
- [[02_GPU与光栅化管线/基于深度的可见性优化]]
- [[03_Shader编程/Compute Shader]]
- [[03_Shader编程/GPU归约与前缀和]]

## 参考资料

- [Unity 6000.0 AsyncGPUReadbackRequest](https://docs.unity3d.com/6000.0/Documentation/ScriptReference/Rendering.AsyncGPUReadbackRequest.html)：2026-10-22核读Description，支持done/hasError检查与结果只保持一帧的生命周期。
- 状态模型以逻辑取消和物理完成分离为前提，运行 `python -B 知识库/examples/revision/test_shader.py`。
