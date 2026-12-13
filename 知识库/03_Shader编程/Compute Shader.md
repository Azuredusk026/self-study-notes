# Compute Shader

逐像素复制可以让每个线程写自己的位置，但共享结果需要明确同步范围。Compute Shader用Dispatch与线程组组织工作，我们先界定每个索引读写哪份数据，再让组内共享和API依赖分别处理不同层次的协作。

## 线程定位与协作

### Dispatch 和线程索引

HLSL 用 `[numthreads(x,y,z)]` 声明每个 Thread Group 的线程数。CPU 调用 `Dispatch(gx,gy,gz)` 提交 Group 数量。

全局线程网格的三个维度是：

$$
(gx\cdot x,\ gy\cdot y,\ gz\cdot z)
$$

线程总数是这三个维度的乘积。

常见系统值：

- Group ID：当前 Group 在 Dispatch 网格中的位置；
- Group Thread ID：线程在 Group 内的位置；
- Dispatch Thread ID：整个 Dispatch 中的全局位置；
- Group Index：把 Group 内三维索引压成一维。

例如组大小为 (8, 8, 1)、组坐标为 (2, 1, 0)、组内坐标为 (3, 4, 0) 时，全局坐标就是 (19, 12, 0)；对应的组内一维索引为 $3 + 8 \times 4 = 35$，与全局纹理行跨度无关。把 Group Index 当作全局地址，会让不同组写入同一批像素。

计算纹理时通常要做边界判断，因为 Dispatch 尺寸经常向上取整到 Group 大小。

CPU 侧的 Group 数通常按上取整计算：

$$
groupCount=\left\lceil\frac{elementCount}{threadCountPerGroup}\right\rceil
$$

`numthreads` 决定编译后 Kernel 的组内线程布局，运行时不能直接修改。不同 Kernel 可以使用不同 Group Size。选择 64、128、256 或二维 8×8 只是候选起点，需要结合目标 GPU 的 Wave 宽度、寄存器、共享内存和访问模式实测。

#### 最小 Dispatch

以下 HLSL 机制片段以只读纹理 `InputTexture`（`t0`）与常量尺寸 `OutputSize`（`b0`，单位：像素）为输入，向 `OutputTexture`（`u0`）写出逐像素复制结果；CPU 按组尺寸向上取整提交，边缘越界线程须提前返回：

```hlsl
// @title: 带越界保护的二维纹理复制核 | HLSL 机制片段
Texture2D<float4> InputTexture : register(t0);
RWTexture2D<float4> OutputTexture : register(u0);

cbuffer DispatchParams : register(b0)
{
    uint2 OutputSize;
    uint2 _Padding;
};

[numthreads(8, 8, 1)]
void CopyKernel(uint3 id : SV_DispatchThreadID)
{
    // CPU 向上取整提交组数，越界线程直接返回
    if (any(id.xy >= OutputSize))
        return;

    OutputTexture[id.xy] = InputTexture.Load(int3(id.xy, 0));
}
```

CPU 宿主侧以纹理宽高 `width`、`height`（单位：像素）为输入，按每组 8×8 线程计算向上取整的组数并提交二维 `Dispatch`：

```cpp
// @title: 按 8×8 线程组向上取整提交二维 Dispatch | C++ 宿主片段
// 采用商与余数做上取整，避免 width + 7 整数溢出
uint groupsX = width / 8 + (width % 8 != 0);
uint groupsY = height / 8 + (height % 8 != 0);
commandList.Dispatch(groupsX, groupsY, 1);
```

此HLSL Kernel的输入纹理尺寸至少为OutputSize，输出必须支持对应float4的UAV访问，CPU上传b0的16字节参数。输入和输出使用不同资源，避免同一次 Dispatch 中相邻线程读到正在被改写的数据。上取整使用商和余数，避免 `width + 7` 的整数溢出；提交前还要检查 API 的组数上限。逐线程原地更新时，应保证每个线程只访问自己拥有且尚未改写的值，并使用支持读取的合法 UAV 视图及资源格式。同一重叠子资源同时绑定为 SRV 与 UAV 还受独立的 API 绑定规则约束，算法层的无冲突分析须与 API 状态规则共同满足。涉及相邻线程旧值时，可以先把本组所需旧值完整加载到共享存储，经组屏障后再写回，前提是没有跨组读写重叠；存在跨组依赖时，应使用分开的输入输出，或按依赖拆阶段并建立资源屏障。

### Thread Group

同一 Group 的线程可以：

- 使用 `groupshared` 内存；
- 执行 Group Barrier；
- 合作加载 Tile、做 Reduction 或 Prefix Sum。

不同 Group 的执行顺序没有保证。普通 Dispatch 内不能用 Group Barrier 同步整个 Dispatch。需要全局阶段同步时，应拆成多个 Dispatch，并在 API/Render Graph 中建立资源依赖。

### Wave 和 Warp

GPU 会把线程分成硬件执行批次。NVIDIA 常称 Warp，DirectX 常称 Wave，AMD 文档也使用 Wavefront。

Wave 宽度可能是 32、64 或其他值，不能在跨平台 Shader 中写死，除非目标和 Feature 明确保证。

同一 Wave 通常按 SIMT 方式执行相同指令。遇到不同分支时，硬件可能分别执行各路径，再用 Mask 关闭不参与的 Lane。这就是 Branch Divergence。

### 分支与执行发散

按像素随机变化的条件容易让同一 Wave 发散。按整个 Dispatch、材质或大块 Tile 一致的条件可能不会严重发散。

分支代价还取决于：

- 两侧工作量；
- 编译器是否展开或改写；
- 是否能提前退出大量昂贵循环；
- 发散持续多少条指令；
- 分支后的内存访问是否仍连续。

## 资源访问与同步

### `groupshared` 内存

Group Shared Memory 位于 Compute Unit/SM 附近，延迟低、带宽高，适合复用一个 Tile 数据。

典型模式：

1. 每个线程从全局资源加载一个元素；
2. 写入 `groupshared`；
3. 执行 Group Barrier；
4. 多个线程重复读取共享数据完成卷积或归约。

共享内存容量有限。每个 Group 用得越多，可同时驻留的 Group 可能越少。

### Barrier

Barrier 要区分两件事：

- 等待同组线程到达；
- 保证某类内存写入对其他线程可见。

不同 Barrier 的作用域与同步语义各有侧重，执行同步与内存可见性需分开核对，选用与目标内存范围匹配的语言或 API 原语。

如果只有部分线程进入 Barrier，其他线程走了不同分支，可能死锁或产生未定义结果。Barrier 应位于 Group 内一致控制流中。

### UAV 和原子操作

UAV/Storage Resource 支持无序读写。多个线程写同一地址会产生 Race Condition。

解决方法包括：

- 让每个线程写唯一位置；
- 使用原子操作；
- 先在 Group 内归约，再少量写回；
- 使用前缀和分配唯一索引；
- 拆分为多个阶段。

对同一目标的原子更新可保证该地址的读改写完整性；相邻普通写入的可见性与跨阶段执行顺序仍须由内存屏障和阶段屏障显式建立。大量线程竞争同一地址还会限制吞吐。

以下是“组内共享原子聚合 + 组首线程单次全局原子分配”的 HLSL 机制片段：输入线程全局编号 `dtid.x`，各线程在 `groupshared` 内完成局部槽位分配，再由 `lane == 0` 统一向间接绘制参数缓冲 `DrawArgs`（偏移 4 字节对应 `InstanceCount`）申请基址，降低全局 UAV 竞争次数。

```hlsl
// @title: 组内共享原子聚合与组首全局偏移分配 | HLSL 机制片段
RWStructuredBuffer<uint> VisibleInstances : register(u0);
RWByteAddressBuffer DrawArgs : register(u1); // [0]=IndexCount, [4]=InstanceCount
groupshared uint s_GroupCount;
groupshared uint s_GroupBaseOffset;

[numthreads(64, 1, 1)]
void AppendVisibleBatched(uint3 dtid : SV_DispatchThreadID, uint lane : SV_GroupIndex)
{
    if (lane == 0u)
        s_GroupCount = 0u;
    GroupMemoryBarrierWithGroupSync();

    bool keep = IsInstanceVisible(dtid.x);
    uint localSlot = 0u;
    if (keep)
        InterlockedAdd(s_GroupCount, 1u, localSlot);
    GroupMemoryBarrierWithGroupSync();

    if (lane == 0u && s_GroupCount > 0u)
        DrawArgs.InterlockedAdd(4u, s_GroupCount, s_GroupBaseOffset);
    GroupMemoryBarrierWithGroupSync();

    if (keep)
        VisibleInstances[s_GroupBaseOffset + localSlot] = dtid.x;
}
```

### 资源类型与计数器

常见 Compute 资源包括：

- `Texture2D`、`StructuredBuffer<T>`：只读资源；
- `RWTexture2D<T>`、`RWStructuredBuffer<T>`：随机读写资源；
- `ByteAddressBuffer`、`RWByteAddressBuffer`：按字节寻址，适合自定义布局；
- `AppendStructuredBuffer<T>`、`ConsumeStructuredBuffer<T>`：带隐藏计数器的追加与消费队列。

RW Texture 通常使用整数坐标直接读写。普通采样器提供过滤、寻址和 LOD，RW 访问表达的是精确元素地址，两者的访问语义不同。

Append/Consume Buffer 的计数器属于资源状态，不会因新一帧自动归零。CPU 或前置 Pass 必须显式设置计数器初值。后续 Indirect Draw 可以通过 `CopyCount` 或 API 对应操作把计数复制到 Argument Buffer，避免把数量同步回 CPU。

结构化 Buffer 的 CPU 结构和 Shader 结构必须具有相同步长、对齐和字段顺序。`bool`、混合精度和编译器 Padding 容易造成跨边界布局错误，交换结构优先使用固定宽度标量并显式核对 Stride。

### 内存访问和合并

相邻 Lane 访问连续地址时，硬件更容易合并内存事务并利用 Cache。随机跳跃访问会浪费带宽。

数据布局需要结合访问方式：

- AoS 适合一次读取一个对象的全部属性；
- SoA 适合大量线程只读取同一属性；
- 对齐和步长会影响事务数量；
- 纹理缓存适合具有空间局部性的采样。

### CPU、GPU 与资源生命周期

完整调用链通常是：

1. CPU 创建 Buffer/Texture，并确定容量、格式和访问标志；
2. 绑定 Kernel、常量和 SRV/UAV；
3. 记录 Dispatch；
4. 建立后续 Pass 所需的资源状态与 Barrier；
5. GPU 执行；
6. 结果留在 GPU 继续消费，或按需要异步回读；
7. Fence 确认 GPU 执行完毕且解除占用后，才能复用或释放资源。

下面的流程图串联了从资源创建、组内同步、跨阶段屏障到异步回读与 Fence 回收的完整生命周期，观察其中 Shader 组内屏障与 API 跨阶段屏障的职责边界：

```mermaid
flowchart LR
    Create["CPU 创建 Buffer / Texture\n(容量、格式、访问标志)"] --> Bind["绑定 Kernel、常量\n与 SRV / UAV"]
    Bind --> Dispatch["记录并提交 Dispatch"]
    Dispatch --> Group["GPU 线程组执行\n(组内 groupshared + Group Barrier)"]
    Group --> Barrier["跨阶段 API Barrier\n与资源状态转换"]
    Barrier --> NextPass["后续 GPU Pass 消费\n(SRV / Indirect Argument)"]
    Barrier --> Readback["异步回读至 CPU\n(AsyncGPUReadback / Staging)"]
    NextPass --> Fence["Fence 确认 GPU 释放占用\n安全复用或销毁资源"]
    Readback --> Fence
```
*Fig. 01 · 流程图：Compute Shader 从 CPU 资源创建、线程组执行、跨阶段 API Barrier 到异步回读与 Fence 回收的生命周期。*

同一资源先被 UAV 写入、再作为 SRV、Indirect Argument 或 Copy Source 使用时，需要匹配 API 的状态转换和内存可见性。Shader 内的 Group Barrier 作用域仅覆盖单个 Thread Group，Dispatch 之间的跨组依赖须由 API Barrier 协调。

同步 Readback 会让 CPU 等待 GPU 完成前面的工作，容易形成流水线停顿。`AsyncGPUReadback` 或 Staging Buffer 把结果延迟到后续帧取得，避免当前帧硬等待，但调用方必须接受延迟、处理请求失败，并保证源资源在复制完成前有效。

### 共享加载的最小协作

考虑每组4线程处理互不重叠的四项块，输出每项与块内右邻的平均值，末项与自身平均。组0读取全局输入[2,4,8,10]，每线程把自己的项写入shared[0..3]，全部到达组屏障后，线程0读shared[0]与shared[1]写3，线程1写6，线程2写9，线程3写10。

若线程0在屏障前读取shared[1]，线程1可能尚未加载，因此读值没有保证。若场景为全局连续滤波（区别于互不重叠的分块），线程3还需要下一组首项；跨组直接访问对方 `groupshared` 在硬件上不可行，须由本组额外加载 halo，或从独立只读输入获取。共享存储节省重复读取的前提是多项计算复用同一批值；本例用于演示组内同步，单次两项平均的性能收益需以实际平台剖析为准。

以下 HLSL 机制片段演示带 1 项右侧 Halo 的一维分块共享内存加载与同步流程：输入为一维只读标量数组 `InputData`（元素总数 `ElementCount`），每组 64 个线程在一致控制流中先装入本组数据及右邻 Halo 并执行组屏障，再统一读取 `s_Tile[lane]` 与 `s_Tile[lane + 1]` 写出相邻均值。

```hlsl
// @title: 带右侧 Halo 的一维共享内存均值滤波 | HLSL 机制片段
StructuredBuffer<float>   InputData  : register(t0);
RWStructuredBuffer<float> OutputData : register(u0);
cbuffer FilterParams : register(b0) { uint ElementCount; uint3 _FilterPad; };
groupshared float s_Tile[65]; // 64 个本组元素 + 1 个右邻 Halo 槽位

[numthreads(64, 1, 1)]
void AverageWithHalo(uint3 gid : SV_GroupID, uint lane : SV_GroupIndex)
{
    uint globalIdx = gid.x * 64u + lane;
    uint lastIdx = (ElementCount > 0u) ? (ElementCount - 1u) : 0u;
    s_Tile[lane] = (ElementCount > 0u) ? InputData[min(globalIdx, lastIdx)] : 0.0;

    // 组内末线程额外加载跨组右邻 Halo，数组尾部夹取至末元素
    if (lane == 63u)
        s_Tile[64] = (ElementCount > 0u) ? InputData[min(globalIdx + 1u, lastIdx)] : 0.0;

    // 组内全部线程（含越界线程）统一到达屏障，保证执行与共享内存同步
    GroupMemoryBarrierWithGroupSync();

    if (globalIdx < ElementCount)
        OutputData[globalIdx] = 0.5 * (s_Tile[lane] + s_Tile[lane + 1u]);
}
```

## 编译与执行的代价

### Occupancy

GPU 通过同时驻留多个 Wave 隐藏访存延迟。Occupancy 受以下资源限制：

- 每线程寄存器；
- 每 Group 共享内存；
- Group 线程数；
- 硬件最大 Wave/Group 数。

Occupancy 仅衡量可同时驻留的 Wave 比例，属于性能分析的一个维度；当算法主要受显存带宽、指令吞吐或同步等待制约时，单纯提高 Occupancy 无法缩短总耗时。

寄存器压力过高时，编译器可能把线程私有临时数据 Spill 到 Local Memory。这里的 Local 仍位于高延迟显存层级，与片上低延迟的 `groupshared` 分属不同存储介质。Spill增加访存；编译器也可能通过溢出来降低寄存器分配并提高驻留数。最终收益应结合编译统计、ISA和性能计数器确认。

Wave Intrinsic 可以直接做 Lane 间求和、投票、广播和前缀操作，省去部分共享内存与 Barrier。它的作用范围是当前 Wave，不能假设整个 Group 只有一个 Wave；跨平台代码还要检查 Shader Model、Subgroup 支持和 Wave Size 约束。

### 平台编译与执行边界

寄存器活跃区间与分支执行都可能限制吞吐，影响程度按设备与工作负载比较。

#### 寄存器分配

编译器根据活跃区间、分支和目标寄存器规则分配空间。未执行分支仍可能延长寄存器活跃区间，实际寄存器用量须直接检查编译产物、Spill 统计与 GPU 耗时。

静态变体可以让编译器移除未使用路径，可能减少寄存器和指令需求。运行时分支仍可能影响寄存器分配，但具体结果取决于活跃区间和编译器优化。应比较编译产物、寄存器占用和 GPU 时间，再决定哪些功能需要静态切分。

#### 分支执行成本

轻量分支可能被编译器转成选择指令，重量分支则可能通过跳过昂贵路径降低成本。实际执行成本由目标编译器、指令序列和运行条件共同决定，须结合目标机型实测。

这正是 `UNITY_FLATTEN` 一类提示的用途。判断依据是两侧工作量：轻量分支倾向压平，重量分支仍应保留跳转以跳过昂贵计算。

### 一份源码编译多个 Kernel

同一套逻辑常需要多个变体：首级与后续级采样来源不同、输出到 Buffer 还是 Texture、是否启用某项功能。编译期Kernel变体可以移除未启用的分支路径，运行时分支则减少变体管理，两种策略应结合编译产物、实测执行成本与变体预算综合选型。

输出目标保留两条路径有实际意义：Buffer 与 Texture 的回读路径可能随 GPU、驱动和格式变化，保留开关便于按机型测量并选择。

### 运行时与编辑器工具的差异

同样是 Compute Shader，两种场景的工程要求差别很大：

下表列出采用 Render Graph 的运行时管线与独立编辑器工具的一种接入方式。调度框架由工程选择，编辑器也可以使用 Render Graph。

| | 运行时管线 | 编辑器工具 |
|---|---|---|
| 调度 | Render Graph Pass 内记录命令 | 直接调用 Dispatch |
| 资源 | 由 Render Graph 托管生命周期 | 手动创建并显式释放 |
| 取结果 | 按延迟预算异步回读 | 交互长任务异步，离线批处理可明确等待 |
| 优化重点 | 帧预算、正确性与设备成本 | 交互响应、吞吐、峰值与可恢复性 |

编辑器工具中手动创建的 Buffer 必须显式释放，遗漏会造成显存泄漏，且在编辑器长时间运行下不断累积。

编辑器工具还有一个验证优势：可以同时保留一份逻辑相同的 CPU 实现，直接比对两者结果。对照时采用独立的CPU算法，并明确浮点容差和归约顺序。它能发现数值差异，GPU竞态还需边界尺寸、重复运行及同步检查。

## 验证方法

使用不能整除线程组的尺寸核对边界，用小输入比较CPU参考。共享内存barrier必须由组内一致路径到达；跨组阶段由额外Dispatch和API依赖协调。实测记录资源stride与编译后寄存器占用，作为调优依据。

实现状态：CopyKernel已由DXC编译探针检查，CPU调度为宿主片段；线程索引算例可直接复算。groupshared、原子发布与跨Dispatch依赖分别按其作用域解释，目标GPU输出及性能未运行。

编译记录：[compile_completion.py](../examples/mechanisms/compile_completion.py)从正文片段补最小入口，以DXC编译CopyKernel通过。编译检查不包含完整引擎或GPU输出。

## 相关主题

- [[02_GPU与光栅化管线/GPU执行与访存]]
- [[13_渲染架构/GPU同步与屏障]]
- [[03_Shader编程/GPU归约与前缀和]]
- [[03_Shader编程/GPU异步回读]]

## 参考资料

- [Microsoft GroupMemoryBarrierWithGroupSync](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/groupmemorybarrierwithgroupsync)：2026-10-22核读组内共享访问完成与发散分支未定义行为。
- [CUDA Best Practices 13.4 §11.1](https://docs.nvidia.com/cuda/cuda-c-best-practices-guide/index.html#occupancy)：核读寄存器分配粒度及占用率约束，具体CUDA参数不直接套用于所有Shader后端。
- [Microsoft：Typed UAV loads](https://learn.microsoft.com/en-us/windows/win32/direct3d12/typed-unordered-access-view-loads)，按格式查询 UAV 读取支持。
- [Microsoft：Resource barriers](https://learn.microsoft.com/en-us/windows/win32/direct3d12/using-resource-barriers-to-synchronize-resource-states-in-direct3d-12)，Read/write resource state restrictions 小节规定读写状态与只读状态的组合限制。
- DXC语法探针入口见正文编译记录。
