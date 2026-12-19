# GPU异步回读

*[[00_知识库说明/知识地图#GPU 并行计算|GPU 并行计算专题]]　·　入门读 [[03_Shader编程/Compute Shader|计算着色器]]*

屏幕角落只想显示一个数字，统计 GPU 刚筛出了多少个可见物体。读回四个字节，帧时间却突然变长。因为要拿到这个数字，CPU 可能得等前面排队的绘制和计算全部完成——本来可以并行推进的两条流水线，被这一次等待强行对齐到了同一时刻。

如果统计面板可以晚几帧更新，CPU 就能先安排一次复制，继续处理本帧工作，等 GPU 完成再读。**异步回读**（Async Readback）把"发起复制"和"读取结果"分开了。它仍要占用带宽，也意味着读到的结果来自过去：你拿到的永远是若干帧之前的世界状态，因此凡是拿它当"当前帧"用就会出问题。本文的约定是：每次请求占一个**槽位**，槽位里记提交序号 `sequence`（从 1 起递增）和所属场景的**版本号** `epoch`；"在途"指请求已提交、GPU 还没完成；"已发布"指结果已通过校验并复制进 CPU 侧长期保留的副本；帧号只是标记，所有判断用的都是这几个字段。

顺着"提交—完成—发布—回收—消费"这条生命周期，全文依次拆解四个陷阱：

1. **只想读四个字节，帧时间却增加**：同步读回会把 CPU 侧等待点推到 GPU 全部前置工作之后，这条依赖究竟从哪来。
2. **三个槽位够不够用**：容量 2、提交 41 与 42 之后再调用 `invalidate()`，刚清空结果为什么仍然"队列已满"。
3. **错误的完成顺序会让容量悄悄变少**：`pending.pop(sequence)` 如果放在错误判断之后，每失败一次就永久损失一个位置。
4. **把旧统计拿去剔除**：相机大幅移动、场景切换、门被打开时，落后两帧的遮挡结果会漏掉刚露出的物体，什么条件下必须保守回退。

## 一个请求从提交到完成

给每次请求留一块存储，记录提交序号 `sequence` 和所属场景的**版本号** `epoch`。CPU 每帧查看已完成的请求，把需要保留的内容复制出来，再把空位用于新请求。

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
        Slot-->>CPU: 忽略旧结果，释放槽位
    end
    Note over CPU: 消费前校验相机距离、朝向与已经过去的帧数，超限走保守回退
```

先用 [[03_Shader编程/Compute Shader|计算着色器]] 的四个候选位置做实验。第 10 帧有两个亮点，第 11 帧全灭。把计数留给间接绘制，同时复制一份给调试面板。第 11 帧画面应当立即变黑。若面板这时才收到第 10 帧的 2，显示"第 10 帧有 2 个"仍然准确。

现在故意让绘制也读取面板的数字。若沿用旧计数，就可能读到列表中残留的两个旧位置，画出多余的光点。若等到新计数抵达，CPU 又会停下来。先确认哪一步必须使用同一帧的结果，才能决定哪些工作适合下面的排队方式。

## 三个位置够用吗

假设每帧提交一次。第 10、11、12 帧分别占用三个位置。如果到第 13 帧还没有一个完成，就跳过这次统计。覆盖最早的请求可能恰好撞上 GPU 还在写的内存。

假如先收到 12 的结果，再收到 10，就保留 12，释放 10 占用的位置。此时若切换了场景，清除已缓存的旧结果并更新 `epoch`。请求 11 完成时，虽然复制成功，它的数字也已与新场景无关。

```text
# @title: 回读请求生命周期 | 提交/完成/发布/回收/消费五条规则
提交：找到空闲槽，保存(sequence, sceneEpoch)，发出请求；满队列则跳过
完成：先检查错误；成功时在API允许的数据寿命内复制结果
发布：请求epoch等于当前epoch，且sequence大于已发布序号时替换结果
回收：无论是否发布，都在复制完成后把槽标为空闲
消费：检查已经过去的帧数、相机条件和场景变化；不满足时使用保守结果
```

场景切换后马上提交新请求，为什么明明清空了结果，还会显示队列已满？在[回读参考模型](../examples/revision/shader_models.py)中，把容量设成 2，依次提交 41、42，再调用 `invalidate()`。它只递增 `epoch` 并清掉 `latest`。两次传输仍在占用存储，提交 43 会返回 `False`。

让 42 带着错误完成。`complete` 先执行 `pending.pop(sequence)`，随后才判断错误和版本，所以立刻就能重试 43。等 43 发布后再让 41 成功返回，最后应当同时看到 `latest` 指向 43，`pending` 为空。这组顺序可以查出一种很隐蔽的泄漏，错误回调若在释放位置前就退出，每失败一次，可用容量就少一个。

## 在 Unity 中保存结果

下面用 `ReadbackSlot` 记录每个位置，序号从 1 开始递增，`publishedSeq` 初值为 0。只有请求成功、场景匹配、序号更新且数据长度一致，才会替换 `latestCopy`。

```csharp
// @title: 轮询并发布回读结果 | 成功+场景一致+序号更新+长度一致才替换副本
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
        // 无论发布、过期或失败，复制结束后均回收槽位
        ring[i].inFlight = false;
    }
}
```

Unity 6000.0 的 `AsyncGPUReadbackRequest` 在成功完成后只保留一帧结果。`GetData` 返回的视图跟随请求失效，长期保存时需要及时复制。`WaitForCompletion` 会阻塞调用线程，适合允许等待的退出或离线处理。

### 提交请求和释放源缓冲

新请求只使用空位。场景卸载时先停止提交，等所有引用源缓冲的 GPU 工作都完成后再释放它。

```csharp
// @title: 提交新请求与源缓冲释放判定 | 满槽跳过，在途未清空不许释放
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

## 回读结果还能用于剔除吗

统计数字落后两帧通常可以接受。用旧的遮挡结果决定本帧画什么，转动镜头时却可能漏掉刚露出的物体。下面根据相机移动距离和经过的帧数决定是否暂停剔除。

```csharp
// @title: 旧剔除结果的失效判定 | 距离/方向/帧龄任一超限即保守回退
var isTooFarAway = Vector3.Distance(currentCameraPosWS, recordCameraPosWS) >= maxCameraDistance;
var isDifferentDir = Vector3.Dot(currentCameraForwardWS, recordCameraForwardWS) <= minDirectionCosine;
var isStale = frameAge > maxResultAge;

// 任一失效条件触发时放弃旧剔除结果，保守回退为全量提交
if (isTooFarAway || isDifferentDir || isStale)
{
    SkipCullingThisFrame();
}
```

相机没有动，门也可能已经打开。对会改变遮挡关系的物体，还要记录场景变化或重新测试。无法确认遮挡仍成立时，保留可能可见的对象。

| 遇到的情况 | 怎么处理结果 | 什么时候能再用这块内存 |
|---|---|---|
| 请求全部在执行 | 暂停提交，继续显示最近的有效统计 | 任意一个请求完成后 |
| 旧请求晚于新请求完成 | 保留序号较大的结果 | 旧请求完成后 |
| 切换场景 | 旧结果作废，新数据到来前暂停遮挡剔除 | 对应的复制完成后 |
| 请求失败 | 不读取失败请求的数据 | 收到完成通知后 |
| 相机已大幅移动 | 暂停使用旧的遮挡结果 | 仍按请求的完成时间回收 |

显示提交帧、完成帧和实际使用帧，就能区分复制等待和结果过旧。若频繁跳过统计，可根据可接受的延迟降低请求频率，或增加可并行保存的请求数。

## 相关主题

**试一试**　三个回读位置都还在等待 GPU 完成，第四个请求来了，能直接覆盖最早的那个吗？

> [!question]- 展开看推理
> 先检查完成信号和 CPU 是否仍在读取。没有可用位置时，根据业务需要延后请求、跳过采样或扩充容量。

[[00_知识库说明/知识地图#GPU 并行计算|返回专题，选择其他读法]]

- [[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]]
- [[02_GPU与光栅化管线/基于深度的可见性优化|基于深度的可见性优化]]
- [[03_Shader编程/Compute Shader|Compute Shader]]
- [[03_Shader编程/GPU归约与前缀和|GPU归约与前缀和]]

## 参考资料

- [Unity 6000.0 AsyncGPUReadbackRequest](https://docs.unity3d.com/6000.0/Documentation/ScriptReference/Rendering.AsyncGPUReadbackRequest.html)
- [计算示例](../examples/revision/shader_models.py)和[对应数例](../examples/revision/test_shader.py)
- [NVIDIA CUDA Best Practices 13.4](https://docs.nvidia.com/cuda/cuda-c-best-practices-guide/index.html) 关于异步拷贝与流式重叠的章节，可与本文的复制/使用分离原则对照。
- [FrameGraph与Render Graph 的异步资源管理（理解 FrameGraph）](https://zhuanlan.zhihu.com/p/639001043) 说明回读与其他 GPU 工作的资源依赖如何在帧图上表达。
