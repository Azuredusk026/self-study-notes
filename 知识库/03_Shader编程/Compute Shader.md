# Compute Shader

*[[00_知识库说明/知识地图#GPU 并行计算|专题与自测 · GPU 并行计算]]*

要把一张图片缩小，先得让许多像素各自读取一小块原图。要找出整张图最亮的地方，这些像素又得把各自找到的亮度合起来。GPU 怎样把工作分出去，又怎样让不同线程交换结果？在传统光栅管线里，这一切都得由"顶点—三角形—片元"的固定流程牵着走；一旦想把工作摊到任意大小的二维网格上、并且让线程之间直接交换中间结果，光栅化就不再合适了。

**计算着色器**（Compute Shader）让程序直接指定要启动多少组线程。每个线程根据自己的编号找到负责的数据。同组线程可以共享一块内存，跨组合作则要安排好结果的写入和读取顺序。它脱离了固定光栅管线：没有顶点输入、没有图元装配、没有光栅化，只有一个由 `Dispatch` 定尺寸的三维线程网格，以及组内共享内存和组屏障这套协作工具。先从最简单的图像复制开始。

先把三层层级定清楚，后文所有名字都按它来：**线程**（Thread）是独立执行单元；**线程组**（Thread Group）是 `Dispatch` 的最小提交单位，尺寸由 `[numthreads(x,y,z)]` 在编译期固定、运行时改不了，组内可共享 `groupshared` 内存并参与组屏障；**硬件执行批次**（Wave/Warp，DirectX 称 Wave、NVIDIA 称 Warp、AMD 文档也用 Wavefront）是真正一起发射指令的一层，宽度可能是 32、64 或其他值，一个线程组可以横跨多个 Wave。三者不是同一件事，混淆它们会算错索引、算错同步、也算错性能模型。

顺着"派发—取数—协作—同步"这条路径，全文依次拆解五个环节：

1. **17×9 的图派发 3×2 组之后，153 个线程里有 384 个**：越界线程必须判掉，`SV_GroupIndex` 与 `SV_DispatchThreadID` 混用则会让不同组写同一批像素。
2. **边界那一项要的是邻居不是零**：组内右邻与跨组的 halo 怎么补，为什么越界线程在有屏障的内核里仍要走到 `GroupMemoryBarrierWithGroupSync()`。
3. **预览图平均出来是 1/45 而不是 1/153**：输出代表的面积不均是怎样被一个全局总和 + 一次除法修正的。
4. **多个线程往同一个数组追加**：原子加只保证位置不冲突，不保证输入顺序，组内聚合申请与全局原子各自的取舍。
5. **组大小从 64 改成 128 之后可能更慢**：Wave 宽度、占用率、访存合并与寄存器溢出共同决定了速度，而不是线程数本身。

## Dispatch 和线程索引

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

### 让一个线程复制一个像素

例如要复制 17×9 的图像，每组 8×8 个线程，需要 3×2 组。实际启动 384 个线程，其中 153 个有对应像素。这个内核没有组内同步，越界线程可以直接退出。

```hlsl
// @title: 逐像素复制内核 | 8×8 组，越界直接返回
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

CPU 分别对宽高向上取整，传给 `Dispatch` 的是组数。

```cpp
// @title: 商与余数上取整 | 避免 width + 7 的整数溢出
// 采用商与余数做上取整，避免 width + 7 整数溢出
uint groupsX = width / 8 + (width % 8 != 0);
uint groupsY = height / 8 + (height % 8 != 0);
commandList.Dispatch(groupsX, groupsY, 1);
```

输入纹理至少要和输出区域一样大。输出纹理要支持 `float4` 的 UAV 写入，常量缓冲 b0 占 16 字节。使用不同的输入和输出资源，可以避免写入时覆盖其他线程还要读取的内容。

## 把棋盘缩小，再找出最亮的一格

### 输出尺寸决定需要多少线程

把刚才复制的 17 × 9 图换成一块黑白棋盘的局部。现在要做一张预览图，每 2 × 2 个输入合成一个输出，边缘不够时只平均有效的纹素。为保留最右一列和最下一行，预览图取 9 × 5。这里特意保留了零头，常规纹理 Mip 的尺寸规则另算。

先在纸上圈出输出 $(3,1)$。它对应原图的左上角是 $(6,2)$，右下角是 $(7,3)$。四个线性亮度若为 0、1、1、1，线程就写 0.75。旁边的线程从 $(8,2)$ 开始读，谁也不必等谁。只要输入和输出分开，四次读取完全可以由一个线程完成。

仍用 8 × 8 的组，横向两组、纵向一组就够了。128 个线程里只有 45 个需要写入。最后一个有效线程 $(8,4)$ 从 $(16,8)$ 开始，只能读到一个纹素。把原图全填成白色，预览图应该连角落都白。若右下角是 0.25，就知道程序把唯一的有效值也除以了 4。

### 同一张预览图能拿来算整幅图的平均亮度吗

这次只让原图右下角那个纹素的亮度为 1，其余全黑。预览图里仍只有右下角是 1。平均预览图的 45 个数得到 $1/45$，原图却应是 $1/153$。问题出在每个输出代表的面积不同。让线程同时留下亮度总和和有效个数，下一轮分别相加，最后只除一次，便能得到正确的平均数。

若目标是找原图最亮的点，把每组的操作改成取最大值，并让坐标跟着胜出的亮度一起传下去。可以规定同样亮时取行优先编号较小的点。把亮点从右下角移到左上角再测。总和不变，最高亮度仍为 1，坐标却要跟着变。若先做普通平均再找最大值，左上角只能剩下 0.25。

现在许多线程要交出一个共同答案了。先让它们在组内交换数据，再让每组留下一个结果。下一次派发要等这些结果可读，才能在 [[03_Shader编程/GPU归约与前缀和|GPU 归约与前缀和]] 里继续合并。下面先看相邻的两个线程怎样互相借一个值。

## 从独立写入到组内协作

考虑每组4线程处理互不重叠的四项块，输出每项与块内右邻的平均值，末项与自身平均。组0读取全局输入[2,4,8,10]，每线程把自己的项写入shared[0..3]，全部到达组屏障后，线程0读shared[0]与shared[1]写3，线程1写6，线程2写9，线程3写10。

若要跨越分组边界连续滤波，组末线程还需要下一组的第一项。各组执行顺序不固定，一个组也不能读另一个组的共享内存。解决办法是让每组从全局数组额外读一个右邻元素。

```hlsl
// @title: 组内 Tile + 跨组 Halo | 末线程多读一个右邻，全员先过屏障再写回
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

### 为什么屏障前不能随意退出

`GroupMemoryBarrierWithGroupSync()` 让同组线程等到彼此都到达，并保证先前对组共享内存的写入可见。若线程 0 提前读取右邻，线程 1 可能还没写完。若只有部分线程走到屏障，行为未定义。因此在有屏障的内核中，末组越界线程也要参与同步，最后再跳过输出。

让 `ElementCount=65`，输入取 `InputData[i]=i`，派发两组。第 0 组额外读入的右邻叫**边界区**（halo），让线程 63 在本组就能取到下一块的首项。第 1 组只有线程 0 能写回。先看它需要哪两个槽位。

```text
组号   共享槽位 0     1     …    62    63    64
 0             0     1     …    62    63    64   → 输出末项 63.5
 1            64    64     …    64    64    64   → 输出首项 64
              └──取平均──┘
```

第 1 组线程 1 算得全局下标 65，`min(65,64)` 使它读入末元素。线程 0 越过屏障后才能用这个值算出 $(64+64)/2=64$。若把越界线程的输入填零，会得到 32。零适用于求和，这里要按"复制边缘"补齐。空数组可以由调用端跳过派发，输入和输出要用不同缓冲，防止另一组提前改写正在读取的值。

碰到别的算法，先问补进去的值会不会改变答案。[归约例程](../examples/revision/shader_models.py)的 `blocked_minmax` 把同一批数据分成两份，求最小时补正无穷，求最大时补负无穷。把第 65 项改为 −3，其余 64 项都改为 −5。用零补齐会凭空冒出最大值 0，补负无穷才能留下 −3。

### UAV 和原子操作

多个线程同时把可见物体追加到同一数组时，读计数、加一、写回这三步可能相互覆盖。原子加法把它们合成不可分割的更新，并返回旧计数作为写入位置。

下面先在组内分配位置，每个非空组只向全局计数器申请一次连续空间。调用前将 `DrawArgs` 偏移 4 字节处的实例数清零，输出数组至少能容纳全部候选。`IsInstanceVisible` 要先排除超出实例数的索引。

```hlsl
// @title: 组内聚合后全局原子追加 | 每组只向全局计数器申请一次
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

原子加法保证位置不冲突，却不能保证输入顺序。若后续绘制要求稳定顺序，可用 [[03_Shader编程/GPU归约与前缀和|GPU归约与前缀和]]。在绘制读取列表之前，还要通过 API 建立对列表和间接参数的访问依赖。

## 资源类型与计数器

常见 Compute 资源包括：

- `Texture2D`、`StructuredBuffer<T>`：只读资源；
- `RWTexture2D<T>`、`RWStructuredBuffer<T>`：随机读写资源；
- `ByteAddressBuffer`、`RWByteAddressBuffer`：按字节寻址，适合自定义布局；
- `AppendStructuredBuffer<T>`、`ConsumeStructuredBuffer<T>`：带隐藏计数器的追加与消费队列。

RW Texture 通常使用整数坐标直接读写。普通采样器提供过滤、寻址和 LOD，RW 访问表达的是精确元素地址，两者的访问语义不同。

Append/Consume Buffer 的计数器属于资源状态，不会因新一帧自动归零。CPU 或前置 Pass 必须显式设置计数器初值。后续 Indirect Draw 可以通过 `CopyCount` 或 API 对应操作把计数复制到 Argument Buffer，避免把数量同步回 CPU。

结构化 Buffer 的 CPU 结构和 Shader 结构必须具有相同步长、对齐和字段顺序。`bool`、混合精度和编译器 Padding 容易造成跨边界布局错误，交换结构优先使用固定宽度标量并显式核对 Stride。

```mermaid
flowchart LR
    Create["CPU 创建 Buffer / Texture<br/>(容量、格式、访问标志)"] --> Bind["绑定 Kernel、常量<br/>与 SRV / UAV"]
    Bind --> Dispatch["记录并提交 Dispatch"]
    Dispatch --> Group["GPU 线程组执行<br/>(组内 groupshared + Group Barrier)"]
    Group --> Barrier["跨阶段 API Barrier<br/>与资源状态转换"]
    Barrier --> NextPass["后续 GPU Pass 读取<br/>(SRV / Indirect Argument)"]
    Barrier --> Readback["异步回读至 CPU<br/>(AsyncGPUReadback / Staging)"]
    NextPass --> Fence["Fence 确认 GPU 释放占用<br/>安全复用或销毁资源"]
    Readback --> Fence
```

同一资源先被 UAV 写入、再作为 SRV、Indirect Argument 或 Copy Source 使用时，需要匹配 API 的状态转换和内存可见性。Shader 内的 Group Barrier 作用域仅覆盖单个 Thread Group，Dispatch 之间的跨组依赖须由 API Barrier 协调。

同步 Readback 会让 CPU 等待 GPU 完成前面的工作，容易形成流水线停顿。`AsyncGPUReadback` 或 Staging Buffer 把结果延迟到后续帧取得，避免当前帧硬等待，但调用方必须接受延迟、处理请求失败，并保证源资源在复制完成前有效。

### 谁需要知道统计结果

假设在预览图上给所有亮度超过 0.5 的位置画一个光点。先用四个亮度 `[0.75, 0, 1, 0.25]` 做检查。四个线程分别留下 `[1, 0, 1, 0]`。相加得到 2，GPU 用它决定画两个光点。若还要按原顺序给出坐标，就数每项前面有几个 1，得到 `[0, 1, 1, 2]`。只让命中的两项写入，它们刚好占据第 0 和第 1 个位置。

把两个位置和数量留在 GPU 上，下一次间接绘制就能使用它们。只有调试面板也要显示这个 2，才需要把计数复制回来。[[03_Shader编程/GPU异步回读|GPU 异步回读]] 会给数字带上帧号，避免把上次的统计当成本帧结果。结果正确以后，再用 [[02_GPU与光栅化管线/GPU执行与访存|GPU 执行与访存]] 的地址实验比较横向连续读取和跨行读取。

## 哪些因素会改变执行速度

把同一个内核的线程组从 64 改成 128，执行时间可能变长，也可能缩短。差别来自硬件怎样调度线程、读取数据以及分配片上资源。

### Wave 和 Warp

GPU 会把线程分成硬件执行批次。NVIDIA 常称 Warp，DirectX 常称 Wave，AMD 文档也使用 Wavefront。

Wave 宽度可能是 32、64 或其他值，不能在跨平台 Shader 中写死，除非目标和 Feature 明确保证。

同一 Wave 通常按 SIMT 方式执行相同指令。遇到不同分支时，硬件可能分别执行各路径，再用 Mask 关闭不参与的 Lane。这就是 Branch Divergence。

同一组线程可能横跨多个 wave。随机分散的像素条件会让同一 wave 的线程走不同路径，按整块图像决定的条件更容易保持一致。很短的分支可能被编译成选择指令，耗时较大的路径则可能值得跳过。

### 内存访问和合并

相邻 Lane 访问连续地址时，硬件更容易合并内存事务并利用 Cache。随机跳跃访问会浪费带宽。

数据布局需要结合访问方式：

- AoS 适合一次读取一个对象的全部属性；
- SoA 适合大量线程只读取同一属性；
- 对齐和步长会影响事务数量；
- 纹理缓存适合具有空间局部性的采样。

### Occupancy

GPU 通过同时驻留多个 Wave 隐藏访存延迟。Occupancy 受以下资源限制：

- 每线程寄存器；
- 每 Group 共享内存；
- Group 线程数；
- 硬件最大 Wave/Group 数。

Occupancy 仅衡量可同时驻留的 Wave 比例，属于性能分析的一个维度；当算法主要受显存带宽、指令吞吐或同步等待制约时，单纯提高 Occupancy 无法缩短总耗时。

寄存器压力过高时，编译器可能把线程私有临时数据 Spill 到 Local Memory。这里的 Local 仍位于高延迟显存层级，与片上低延迟的 `groupshared` 分属不同存储介质。Spill增加访存；编译器也可能通过溢出来降低寄存器分配并提高驻留数。最终收益应结合编译统计、ISA和性能计数器确认。

Wave Intrinsic 可以直接做 Lane 间求和、投票、广播和前缀操作，省去部分共享内存与 Barrier。它的作用范围是当前 Wave，不能假设整个 Group 只有一个 Wave；跨平台代码还要检查 Shader Model、Subgroup 支持和 Wave Size 约束。

### 同一份源码的不同入口

图像缩小的第一轮从纹理读取颜色，后续几轮可以从中间缓冲读取部分和。为两种输入各编译一个入口，能让编译器去掉另一条路径。若功能很多，还要考虑 [[03_Shader编程/Shader Variant管理|Shader Variant管理]] 中的组合数量。

### 运行时与编辑器工具的差异

实时渲染通常希望结果继续留在 GPU 上，编辑器工具则经常需要把数据带回 CPU 保存。下表以一种常见的组织方式为例。

| | 运行时管线 | 编辑器工具 |
|---|---|---|
| 调度 | Render Graph Pass 内记录命令 | 直接调用 Dispatch |
| 资源 | 由 Render Graph 托管生命周期 | 手动创建并显式释放 |
| 取结果 | 按延迟预算异步回读 | 交互长任务异步，离线批处理可明确等待 |
| 优化重点 | 帧预算、正确性与设备成本 | 交互响应、吞吐、峰值与可恢复性 |

编辑器工具中手动创建的 Buffer 必须显式释放，遗漏会造成显存泄漏，且在编辑器长时间运行下不断累积。

用 17×9 的测试图查看最后一行和最后一列，再用递增数组检查组边界两侧的平均值。前者能发现组数漏算，后者能发现跨组读取错位。

## 相关主题

**接着读**　[[03_Shader编程/GPU归约与前缀和|GPU 归约与前缀和]]　·　[[00_知识库说明/知识地图#GPU 并行计算|回到专题自测]]

- [[02_GPU与光栅化管线/GPU执行与访存|GPU执行与访存]]
- [[13_渲染架构/GPU同步与屏障|GPU同步与屏障]]
- [[03_Shader编程/GPU归约与前缀和|GPU归约与前缀和]]
- [[03_Shader编程/GPU异步回读|GPU异步回读]]

**试一试**　`ElementCount=65`、组大小 64 的内核里，第 1 组的线程 1 越界了，它为什么不能直接 `return`？

> [!question]- 展开看推理
> 因为组内有 `GroupMemoryBarrierWithGroupSync()`，要求全组线程一致到达。越界线程提前退出会让屏障只有部分线程参与，行为未定义。正确写法是参与同步、跳过共享内存与输出的读写，最后再统一退出。

## 参考资料

- [Microsoft GroupMemoryBarrierWithGroupSync](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/groupmemorybarrierwithgroupsync)
- [CUDA Best Practices 13.4 §11.1](https://docs.nvidia.com/cuda/cuda-c-best-practices-guide/index.html#occupancy)
- [Microsoft：Typed UAV loads](https://learn.microsoft.com/en-us/windows/win32/direct3d12/typed-unordered-access-view-loads)，按格式查询 UAV 读取支持。
- [Microsoft：Resource barriers](https://learn.microsoft.com/en-us/windows/win32/direct3d12/using-resource-barriers-to-synchronize-resource-states-in-direct3d-12)，Read/write resource state restrictions 小节规定读写状态与只读状态的组合限制。
- [在Compute Shader上手搓一个Reduce算子](https://zhuanlan.zhihu.com/p/1886373627806605933) 用可运行的内核演示线程组协作与 Occupancy 取舍。
- [Microsoft HLSL Wave Intrinsics](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/hlsl-shader-model-6-0-features-for-direct3d-12) 说明 Wave 级内建的适用范围与 Shader Model 约束。
