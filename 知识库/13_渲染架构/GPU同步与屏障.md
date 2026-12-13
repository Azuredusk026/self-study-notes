# GPU同步与屏障

计算着色器刚写完缓冲，顶点着色器却读到了旧值。要让写入对后续读取可见，必须把资源范围和实际读写阶段一起写进同步依赖。

例如一个缓冲保存 8 个位置，计算着色器只更新后 4 个。同步若只覆盖下标 0 到 3，刚更新的 4 项就全部落在范围外。
先圈定下标 4 到 7 的字节区间，再核对写入来自计算阶段、读取发生在顶点阶段。两项都吻合才覆盖了这次访问。

## GPU访问依赖

### 执行与内存依赖

同一队列接收的命令有规定顺序，不同流水线阶段仍可能重叠。计算写完缓冲以后，顶点阶段读取它，既要等相关写入发生，也要让结果可见。直接等待整次提交结束能建立更强边界，却把本可重叠的工作也停住了。

先分清数据关系。写后读关注新结果是否可见，读后写关注旧结果是否已读完；两次只读通常没有写入可见性问题。布局转换与队列所有权转移属于独立约束，即使连续两次操作均为读取，涉及布局或队列归属变化时仍须插入相应状态屏障。

Vulkan 的 stage mask 选择相关执行阶段，access mask 选择读写类型，layout 描述图像使用布局。D3D12 传统屏障用资源状态组合表达访问，增强屏障进一步区分同步、访问和布局。两者在同步粒度与模型划分上存在差异，跨后端封装时需按各自原生语义映射。

### Vulkan 写后读示例

以下使用 Vulkan 1.3 `synchronization2`，缓冲由计算着色器写入，再作为顶点存储缓冲读取。示例省略命令池与资源创建，缓冲在同一队列使用。

```cpp
// @title: 让计算写入对顶点着色器读取可见 | C++ 机制片段
VkBufferMemoryBarrier2 barrier{};
barrier.sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER_2;
barrier.srcStageMask = VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT;
barrier.srcAccessMask = VK_ACCESS_2_SHADER_STORAGE_WRITE_BIT;
barrier.dstStageMask = VK_PIPELINE_STAGE_2_VERTEX_SHADER_BIT;
barrier.dstAccessMask = VK_ACCESS_2_SHADER_STORAGE_READ_BIT;
barrier.srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
barrier.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
barrier.buffer = particleBuffer;
barrier.offset = 0;
barrier.size = VK_WHOLE_SIZE;
VkDependencyInfo dependency{};
dependency.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO;
dependency.bufferMemoryBarrierCount = 1;
dependency.pBufferMemoryBarriers = &barrier;
vkCmdPipelineBarrier2(commandBuffer, &dependency);
```

若后续用同一缓冲作为顶点输入，目标应改为顶点属性输入阶段和相应 access；作为间接参数时则使用 draw-indirect 和 indirect-command-read。同步对象应对应真实使用方式。

阶段范围还决定等待会挡住多少工作。计算写粒子位置后，若消费者只在顶点着色阶段读取，屏障可围绕计算写和顶点读表达；把目标范围扩大到所有命令虽可能正确，却让更早的无关工作也等待。收窄访问范围带来的重叠收益需通过真实 GPU 时间线确认，同时屏障必须完整覆盖所有仍活跃的消费者阶段（包括间接参数读取与顶点属性输入）。

### 图像布局与子资源

颜色附件写完再采样，需要从颜色附件布局转为合适的着色读取布局。屏障的 mip、数组层和 aspect 范围必须覆盖实际访问。深度模板、多个 mip 和 Cube 数组尤其容易出现范围遗漏。

把旧布局写成`UNDEFINED`就是允许丢弃旧内容。历史、部分更新或load还要读取原数据时，这个前提不成立。保留真实旧布局后，再让屏障覆盖布局转换和实际访问，才能解释读者读到了什么。

下面的最小参考实现演示 Vulkan 1.3 下将颜色附件的指定 Mip 与数组层安全转换到片元着色采样布局（输入 `discardOldContents` 显式区分整图丢弃与保留原内容，`mipCount` 与 `layerCount` 须完整覆盖后续采样器访问的子资源范围）：

```cpp
// @title: 根据内容保留需求填写图像源状态 | C++ 机制片段
void TransitionColorAttachmentToSampled(VkCommandBuffer cmd, VkImage image,
                                        uint32_t baseMip, uint32_t mipCount,
                                        uint32_t baseLayer, uint32_t layerCount,
                                        bool discardOldContents)
{
    VkImageMemoryBarrier2 imgBarrier{};
    imgBarrier.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2;
    imgBarrier.srcStageMask = VK_PIPELINE_STAGE_2_COLOR_ATTACHMENT_OUTPUT_BIT;
    imgBarrier.srcAccessMask = discardOldContents ? 0 : VK_ACCESS_2_COLOR_ATTACHMENT_WRITE_BIT;
    imgBarrier.dstStageMask = VK_PIPELINE_STAGE_2_FRAGMENT_SHADER_BIT;
    imgBarrier.dstAccessMask = VK_ACCESS_2_SHADER_SAMPLED_READ_BIT;
    imgBarrier.oldLayout = discardOldContents
        ? VK_IMAGE_LAYOUT_UNDEFINED
        : VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
```

目标访问为着色器采样。屏障还要指定实际读取的各级纹理与数组层，才能覆盖采样范围。

```cpp
// @title: 设置只读布局并提交图像屏障 | C++ 机制片段
    imgBarrier.newLayout = VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL;
    imgBarrier.srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
    imgBarrier.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
    imgBarrier.image = image;
    imgBarrier.subresourceRange = {
        VK_IMAGE_ASPECT_COLOR_BIT, baseMip, mipCount, baseLayer, layerCount
    };

    VkDependencyInfo dep{};
    dep.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO;
    dep.imageMemoryBarrierCount = 1;
    dep.pImageMemoryBarriers = &imgBarrier;
    vkCmdPipelineBarrier2(cmd, &dep);
}
```

## 提交与队列

### 队列同步

沿计算队列、图形队列、CPU 三条路径分别追踪等待条件。图形队列取得数据与 CPU 允许回收内存发生在不同的时刻。

```mermaid
flowchart TD
    subgraph Compute["计算队列"]
        A["写入缓冲结果"] --> B["Signal 完成值"]
    end
    subgraph Graphics["图形队列"]
        C["Wait 完成值"] --> D["读取结果并提交本帧"]
    end
    subgraph Host["CPU 宿主"]
        E["等待本帧完成值"] --> F["安全回收帧资源"]
    end
    B -->|"队列间依赖 (Semaphore/Fence)"| C
    D -->|"帧完成信号 (Fence)"| E
```

*Fig. 01 · 机制示意图：计算队列通知图形队列读取，图形队列完成后再向 CPU 发出帧完成信号。*

Vulkan semaphore 用于 GPU 提交间依赖；fence 通常用于 CPU 查询或等待提交完成。Timeline semaphore 可以用递增值管理多个依赖。D3D12 fence 同时支持队列 signal、队列 wait 与 CPU 等待，其语义更接近 Vulkan Timeline Semaphore，与同名 Vulkan fence 的职责范围有所不同。

Vulkan 独占资源跨 queue family 使用时，通常还需要匹配的 release/acquire 所有权转移。并发共享模式与同 family 队列有不同规则；semaphore 等待仅建立跨提交的执行先后顺序，图像布局转换与独占资源的队列族所有权转移仍须通过配套屏障显式完成。

下表汇总常见 GPU 访问依赖场景在 Vulkan 1.3（`synchronization2`）与 D3D12 中的同步映射：

| 典型场景 | 依赖与冒险类型 | Vulkan 1.3 对应配置 | D3D12 对应配置 |
| --- | --- | --- | --- |
| Compute 写缓冲 -> 顶点着色读取 | 写后读（RAW），保证缓存可见 | `COMPUTE_SHADER/STORAGE_WRITE` 到 `VERTEX_SHADER/STORAGE_READ` | `UAV Barrier` 或 `UNORDERED_ACCESS -> NON_PIXEL_SHADER_RESOURCE` |
| Compute 写间接参数 -> 间接绘制 | 写后读（RAW），覆盖命令读取阶段 | 目标阶段包含 `DRAW_INDIRECT` 与 `INDIRECT_COMMAND_READ` | `UNORDERED_ACCESS -> INDIRECT_ARGUMENT` |
| 颜色附件写入 -> 片元纹理采样 | RAW + 图像布局转换（覆盖 mip/层） | `COLOR_ATTACHMENT_OUTPUT` 到 `FRAGMENT_SHADER/SAMPLED_READ` + 布局转 `SHADER_READ_ONLY` | `RENDER_TARGET -> PIXEL_SHADER_RESOURCE` |
| 纹理只读完成 -> 后续通道覆写 | 读后写（WAR），保证旧读取结束 | 仅执行依赖（无布局变化时访问掩码可置 0） | 资源状态切回写目标或增强屏障执行依赖 |
| 计算队列提交 -> 图形队列消费 -> CPU 回收 | 跨队列顺序 + 宿主回收判定 | 队列间用 `Timeline Semaphore`（独占资源另配 release/acquire），宿主等 `Fence` / `Timeline` | `ID3D12Fence` 统一承担队列 Signal/Wait 与 CPU 等待 |

下面的机制片段展示计算队列通过 Timeline Semaphore 向图形队列发布缓冲结果的 `vkQueueSubmit2` 调用配对（`timelineVal` 为单调递增完成值；图形队列将等待阶段精确限定到消费该缓冲的 `VERTEX_SHADER` 阶段，跨不同队列族的独占资源须在两端命令缓冲内配套录制 release/acquire 屏障）：

```cpp
// @title: 提交计算命令并发出时间线信号 | C++ 机制片段
VkResult SubmitComputeThenGraphics(VkQueue computeQueue, VkCommandBuffer computeCmd,
                                   VkQueue graphicsQueue, VkCommandBuffer graphicsCmd,
                                   VkSemaphore timelineSem, uint64_t computeDoneVal,
                                   uint64_t graphicsDoneVal)
{
    VkCommandBufferSubmitInfo computeCmdInfo{ VK_STRUCTURE_TYPE_COMMAND_BUFFER_SUBMIT_INFO, nullptr, computeCmd, 0 };
    VkSemaphoreSubmitInfo computeSignal{};
    computeSignal.sType = VK_STRUCTURE_TYPE_SEMAPHORE_SUBMIT_INFO;
    computeSignal.semaphore = timelineSem;
    computeSignal.value = computeDoneVal;
    computeSignal.stageMask = VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT;

    VkSubmitInfo2 computeSubmit{ VK_STRUCTURE_TYPE_SUBMIT_INFO_2 };
    computeSubmit.commandBufferInfoCount = 1;
    computeSubmit.pCommandBufferInfos = &computeCmdInfo;
    computeSubmit.signalSemaphoreInfoCount = 1;
    computeSubmit.pSignalSemaphoreInfos = &computeSignal;
    VkResult r = vkQueueSubmit2(computeQueue, 1, &computeSubmit, VK_NULL_HANDLE);
    if (r != VK_SUCCESS) return r;
```

计算提交成功后，图形队列使用同一个信号值作为等待条件，等待阶段对准读取缓冲的顶点着色器。

```cpp
// @title: 让图形提交在读取前等待计算结果 | C++ 机制片段
    VkSemaphoreSubmitInfo gfxWait = computeSignal;
    gfxWait.stageMask = VK_PIPELINE_STAGE_2_VERTEX_SHADER_BIT;
    VkSemaphoreSubmitInfo gfxSignal = computeSignal;
    gfxSignal.value = graphicsDoneVal;
    gfxSignal.stageMask = VK_PIPELINE_STAGE_2_ALL_GRAPHICS_BIT;
    VkCommandBufferSubmitInfo gfxCmdInfo{ VK_STRUCTURE_TYPE_COMMAND_BUFFER_SUBMIT_INFO, nullptr, graphicsCmd, 0 };

    VkSubmitInfo2 gfxSubmit{ VK_STRUCTURE_TYPE_SUBMIT_INFO_2 };
    gfxSubmit.waitSemaphoreInfoCount = 1;    gfxSubmit.pWaitSemaphoreInfos = &gfxWait;
    gfxSubmit.commandBufferInfoCount = 1;    gfxSubmit.pCommandBufferInfos = &gfxCmdInfo;
    gfxSubmit.signalSemaphoreInfoCount = 1;  gfxSubmit.pSignalSemaphoreInfos = &gfxSignal;
    return vkQueueSubmit2(graphicsQueue, 1, &gfxSubmit, VK_NULL_HANDLE);
}
```

### 异步计算的条件

异步计算适合填补图形路径未用满的执行资源。两条队列都饱和于带宽或同类运算时，竞争可能延长总帧时间。评估异步计算收益应以整帧关键路径总耗时为准，综合衡量计算通道自身时间与对图形队列的竞争影响。

过早等待会把可重叠工作串起来，过晚等待则可能读未完成结果。渲染图可以推导依赖，但应用必须正确声明读写和跨帧资源。

以粒子缓冲第0项为例，计算阶段写入帧号42，顶点阶段据此选择颜色。缺少可见性依赖时，GPU可能读到上一帧的41；重复提交相同Draw只会再次读取旧值，唯有插入计算写到顶点读的显式屏障才能建立正确的跨阶段可见性。若缓冲同时保存间接参数，顶点读屏障只覆盖位置消费者，还需覆盖间接命令读取，才能保证本帧画出正确数量。

下面的参考实现演示 Vulkan 1.3 下独占缓冲由计算队列移交图形队列的 Release / Acquire 所有权转移与多消费者屏障配置（输入 `offset` 与 `size` 单位为字节；当 `computeFamily == graphicsFamily` 且同队列串联录制时退化为单次队列族内屏障，跨队列族时则分别在两端命令缓冲录制配对屏障并配合前文 Timeline Semaphore 建立队列顺序）：

```cpp
// @title: 确定缓冲传输两端的访问阶段 | C++ 机制片段
void RecordExclusiveBufferTransfer(VkCommandBuffer computeCmd, VkCommandBuffer graphicsCmd,
                                   VkBuffer buffer, VkDeviceSize offset, VkDeviceSize size,
                                   uint32_t computeFamily, uint32_t graphicsFamily)
{
    auto emit = [](VkCommandBuffer cmd, const VkBufferMemoryBarrier2& b) {
        VkDependencyInfo dep{ VK_STRUCTURE_TYPE_DEPENDENCY_INFO };
        dep.bufferMemoryBarrierCount = 1;
        dep.pBufferMemoryBarriers = &b;
        vkCmdPipelineBarrier2(cmd, &dep);
    };
    const VkPipelineStageFlags2 dstStages =
        VK_PIPELINE_STAGE_2_VERTEX_SHADER_BIT | VK_PIPELINE_STAGE_2_DRAW_INDIRECT_BIT;
    const VkAccessFlags2 dstAccess =
        VK_ACCESS_2_SHADER_STORAGE_READ_BIT | VK_ACCESS_2_INDIRECT_COMMAND_READ_BIT;
```

根据队列族关系选择屏障形式。跨族使用独占缓冲时，释放和获取操作必须指向相同的缓冲范围。

```cpp
// @title: 记录同队列屏障或配对的所有权转移 | C++ 机制片段
    VkBufferMemoryBarrier2 b{ VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER_2 };
    b.srcStageMask = VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT;
    b.srcAccessMask = VK_ACCESS_2_SHADER_STORAGE_WRITE_BIT;
    b.buffer = buffer; b.offset = offset; b.size = size;
    if (computeFamily == graphicsFamily) {
        b.dstStageMask = dstStages; b.dstAccessMask = dstAccess;
        b.srcQueueFamilyIndex = b.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
        emit(graphicsCmd, b);
        return;
    }
    b.dstStageMask = VK_PIPELINE_STAGE_2_NONE; b.dstAccessMask = VK_ACCESS_2_NONE;
    b.srcQueueFamilyIndex = computeFamily;     b.dstQueueFamilyIndex = graphicsFamily;
    emit(computeCmd, b); // 释放端：计算队列完成写入后交出所有权
    b.srcStageMask = VK_PIPELINE_STAGE_2_NONE; b.srcAccessMask = VK_ACCESS_2_NONE;
    b.dstStageMask = dstStages;                b.dstAccessMask = dstAccess;
    emit(graphicsCmd, b); // 获取端：图形队列同步后同时覆盖顶点读与间接参数读
}
```

## 验证方法

- 开启 Vulkan validation 的同步检查，或目标 D3D12 调试层，解决真实报告的读写冲突。
- 将相关任务暂时串行化，若伪影消失，再检查访问范围、布局与完成值。
- 在 GPU 队列时间线上检查 signal/wait 的位置，比较异步开关后的整帧耗时。
- 用每帧不同的标记写入缓冲，在读者输出中检查是否读到旧帧或未初始化值。

调试层未报告错误仅表示当前捕获路径未触发已知校验规则，完整的同步正确性仍需结合执行检查、资源可视化与目标硬件压力测试共同验证。

## 相关主题

- [[13_渲染架构/Render Graph]]
- [[13_渲染架构/Command Buffer与帧提交]]
- [[03_Shader编程/Compute Shader]]、[[03_Shader编程/GPU归约与前缀和]]、[[03_Shader编程/GPU异步回读]]

示例状态：本页代码用于解释对应的数据和调用约束，完整资源创建、类型与调用环境由项目提供。除文中另列的实际实验外，本页未执行目标引擎编译、GPU捕获或性能计时。

## 参考资料

- [Vulkan Synchronization](https://docs.vulkan.org/spec/latest/chapters/synchronization.html)，执行、内存、semaphore 与 fence。
- [Khronos Synchronization Examples](https://github.com/KhronosGroup/Vulkan-Docs/wiki/Synchronization-Examples)，实际访问的屏障对应。
- [D3D12 Resource Barriers](https://learn.microsoft.com/en-us/windows/win32/direct3d12/using-resource-barriers-to-synchronize-resource-states-in-direct3d-12)。
