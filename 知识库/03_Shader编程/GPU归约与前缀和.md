# GPU归约与前缀和

可见标记是一组零和一，间接绘制却要一个紧凑列表。归约计算总数，前缀和给每个保留元素分配不冲突的输出位置。两者共享分阶段协作模型，但输出语义不同，不能拿原子计数的无序结果当稳定顺序。

## 输出语义

### Reduction

把一组值求和、最小值或最大值。通常先在 Group Shared 中做树形归约，再写一个 Group 结果，继续下一阶段。

以下 C++ 机制片段展示多轮归约的宿主端 Ping-Pong 调度循环：输入为初始只读缓冲 `initialInput`、两块交替中间缓冲 `pingBuf`/`pongBuf` 与元素总数 `elementCount`，每轮以 64 线程向上取整计算组数并在 Dispatch 之间插入状态转换与 UAV 屏障，直至剩余计数收敛为 1。

```cpp
// @title: 多轮归约的宿主端 Ping-Pong 调度循环 | C++ 机制片段
GpuBuffer* DispatchMultiPassReduction(
    CommandList& cmd, ComputePipeline& reducePso,
    GpuBuffer& initialInput, GpuBuffer& pingBuf, GpuBuffer& pongBuf,
    uint32_t elementCount) {
    if (elementCount == 0u) return nullptr;
    GpuBuffer* src = &initialInput;
    GpuBuffer* dst = &pingBuf;
    uint32_t remaining = elementCount;
    while (remaining > 1u) {
        uint32_t groups = remaining / 64u + (remaining % 64u != 0u);
        cmd.TransitionBarrier(*src, ResourceState::Srv);
        cmd.TransitionBarrier(*dst, ResourceState::Uav);
        cmd.SetPipeline(reducePso);
        cmd.SetConstants(remaining);
        cmd.BindSrv(0, *src);
        cmd.BindUav(0, *dst);
        cmd.Dispatch(groups, 1u, 1u);
        cmd.UavBarrier(*dst); // 跨 Dispatch 同步，使下轮可读本轮归约结果
        remaining = groups;
        src = dst;
        dst = (dst == &pingBuf) ? &pongBuf : &pingBuf;
    }
    return src;
}
```

### Prefix Sum

计算每个元素之前的累计值。GPU Culling 中可以用它把“可见/不可见”标记转换成紧凑输出索引。

| 并行原语 | 输出语义 | 越界线程身份元 | 跨组协作与同步方式 | 典型图形学场景 |
| :--- | :--- | :--- | :--- | :--- |
| 求和归约 (Sum Reduction) | 全局单一累加值 | 填充 0 | 组内树形折半 + 多轮 Dispatch 聚合组结果 | 亮度直方图汇总、有效图元计数 |
| 极值归约 (Min/Max Reduction) | 全局最小值或最大值 | 最小填 `+inf`，最大填 `-inf` | 组内树形折半 + 多轮 Dispatch 聚合组结果 | Tile 深度边界、Hi-Z 层级极值 |
| 分块排他前缀和 (Exclusive Scan) | 每项之前累计偏移（保持原序） | 填充 0 | 组内上扫/下扫 → API 屏障 → 组和扫描 → 回加 | 稳定顺序 GPU 剔除压紧与间接绘制列表 |
| 全局原子计数 (Atomic Counter) | 无序紧凑输出与全局总数 | 仅有效项执行原子加 | 单次 Dispatch 竞争全局原子计数器 | 允许乱序的轻量粒子发射或实例追加 |

## 归约的标准范式

归约（多个输入求出一个值）与逐像素处理（一对一）是两类完全不同的问题。以下 HLSL 机制片段采用“组内 64 线程树形折半 + 多次 Dispatch 收尾”方案：以有效标记 `valid`、有限标量输入 `value`、组内索引 `idx`（`SV_GroupIndex`）与一维组号 `groupIndex`（`SV_GroupID.x`）为输入，将每组极值写入 `_TileResults[groupIndex]`（`float2` 存最小/最大值）：

```hlsl
// @title: 组内 64 线程树形折半 Min/Max 归约 | HLSL 机制片段
groupshared float s_Min[64];
groupshared float s_Max[64];

// 阶段一：每线程读一个元素写入共享内存
float infinity = asfloat(0x7F800000u);
s_Min[idx] = valid ? value : infinity;
s_Max[idx] = valid ? value : -infinity;
GroupMemoryBarrierWithGroupSync();

// 阶段二：树形折半，log2(64) = 6 轮
for (int offset = 32; offset > 0; offset /= 2)
{
    if (idx < offset)
    {
        s_Min[idx] = min(s_Min[idx], s_Min[idx + offset]);
        s_Max[idx] = max(s_Max[idx], s_Max[idx + offset]);
    }
    GroupMemoryBarrierWithGroupSync();   // 每轮之后都必须同步
}

if (idx == 0) _TileResults[groupIndex] = float2(s_Min[0], s_Max[0]);
```

这段 HLSL 机制片段中，`idx` 是 `SV_GroupIndex`，`groupIndex` 是一维调度的 `SV_GroupID.x`，两者不能互换。每组固定 64 个线程，`valid` 表示全局索引小于输入元素数，`value` 只在有效索引处读取，输入值约定有限且不含 NaN。`_TileResults` 至少分配调度组数个元素。空输入由宿主直接返回空结果。越界线程仍参加屏障，最小值归约以正无穷填充，最大值归约以负无穷填充；不能用零同时填充两种归约。

三个容易出错的地方：

- **每轮都要同步**。少一个 Barrier 就是竞态，表现为结果随机波动且难以复现；
- **组屏障只在组内有效**。本方案在一次 Dispatch 中输出每组一个值，再由后续 Dispatch 归约组结果。全局原子操作或其他单次调度算法需要额外的内存发布与前向进展证明，跨组同步无法由组屏障实现；
- **收尾靠多次 Dispatch**。第一次把每个 Tile 归约成一个值，之后反复对上一轮结果归约，直到剩下一个。CPU 侧循环 Dispatch 直到计数为 1。

层级深度生成也可以复用组内归约，具体多级写入见 [[02_GPU与光栅化管线/基于深度的可见性优化]]。

## 排他前缀和

输入0或1的flag，输出第i项之前的总和。一般非负计数也能扫描，但每个输入需写出对应数量的元素，不能套用只写一项的压紧循环。这里给CPU参考伪代码，GPU分块实现先做组内scan，再扫描组和并回加块偏移。

```text
// @title: 排他前缀和与稳定压紧的串行参考逻辑 | CPU 伪代码
// 输入 0/1 标记数组 flag[0..count-1]，输出偏移 offset 与压紧数组 compacted
running = 0
for i in 0..count-1:
    offset[i] = running
    running += flag[i]
for i in 0..count-1:
    if flag[i] != 0: compacted[offset[i]] = input[i]
```

边缘线程以求和零、最小值正无穷或最大值负无穷参与，仍要到达组内barrier。全局结果在前一阶段完成后消费。

### 组内上扫与下扫

排他扫描需要每个叶子之前的总量。先向上累加得到各子树的和，再从根传递“本子树之前已有多少”。左子树继承父节点偏移，右子树再加左子树的和。以四项 $[1,0,1,1]$ 为例，上扫根为3；根偏移置0后，下扫得到 $[0,1,1,2]$。

下面HLSL提供64项一组的完整计算入口。输入和局部输出按uint存储，Count与缓冲容量由宿主设置；和必须能装入32位无符号整数。组尾越界线程装入0并参与全部屏障。

```hlsl
// @title: 64 线程组内 Blelloch 上扫与下扫排他前缀和 | HLSL 机制片段
StructuredBuffer<uint> ScanInput : register(t0);
RWStructuredBuffer<uint> LocalOffsets : register(u0);
RWStructuredBuffer<uint> GroupTotals : register(u1);
cbuffer ScanParams : register(b0) { uint Count; uint3 ScanPadding; };
groupshared uint scratch[64];
[numthreads(64, 1, 1)]
void ScanGroups(uint3 group : SV_GroupID, uint lane : SV_GroupIndex) {
    uint index = group.x * 64 + lane;
    scratch[lane] = index < Count ? ScanInput[index] : 0; // 越界线程补 0 并参与同步
    GroupMemoryBarrierWithGroupSync();
    for (uint step = 1; step < 64; step *= 2) {
        uint right = (lane + 1) * 2 * step - 1;
        if (right < 64) scratch[right] += scratch[right - step];
        GroupMemoryBarrierWithGroupSync();
    }
    if (lane == 0) { GroupTotals[group.x] = scratch[63]; scratch[63] = 0; }
    GroupMemoryBarrierWithGroupSync();
    for (uint step = 32; step > 0; step /= 2) {
        uint right = (lane + 1) * 2 * step - 1;
        if (right < 64) { uint leftSum = scratch[right - step]; scratch[right - step] = scratch[right]; scratch[right] += leftSum; }
        GroupMemoryBarrierWithGroupSync();
    }
    if (index < Count) LocalOffsets[index] = scratch[lane];
}
```

宿主按 `ceil(Count/64)` 调度，Count为0时直接返回空结果。组和数组再做排他扫描，获得每组基址；回加通道计算 `GlobalOffset[i]=LocalOffsets[i]+GroupBase[i/64]`。组和超过64项时继续递归分块，再从上层向下回加。每次生产到消费之间建立API资源依赖，组内屏障无法替代它。

算法每层的目标索引互不重叠，上扫与下扫共进行线性数量的加法。此实现用于说明正确的索引与同步，未加入wave优化或共享内存bank布局优化。并行浮点求和还会因结合顺序变化引入舍入差异，整数校验通过仅说明索引与累加逻辑正确，浮点归约结果须按误差容差单独验证。

### 跨组偏移的合成

下面的流程图展示了三阶段分块排他前缀和的数据流转，重点观察 Pass 1 与 Pass 2 之间如何通过 UAV Barrier 衔接，以及组基址与局部偏移相加后如何生成稳定压紧列表：

```mermaid
flowchart LR
    In["输入标记数组 flag[0..N-1]\n越界线程补零参与同步"] --> P1["Pass 1: ScanGroups\n组内上扫求和 + 下扫得 LocalOffsets"]
    P1 -->|"UAV Barrier"| Loc["局部偏移 LocalOffsets\n与每组总和 GroupTotals"]
    Loc --> P2["Pass 2: 扫描 GroupTotals\n递归分块求每组基址 GroupBase"]
    P2 -->|"UAV Barrier"| Base["组基址 GroupBase\n最终总数 = 末组基址 + 末组和"]
    Loc --> P3["Pass 3: 偏移回加与压紧\nGlobalOffset = Local + GroupBase"]
    Base --> P3
    P3 --> Out["紧凑输出数组 compacted\n保留原始输入相对顺序"]
```
*Fig. 01 · 流程图：三阶段分块排他前缀和（组内扫描、组和扫描、基址回加压紧）的数据与屏障依赖链。*

用每组4项代替代码中的64项，输入`[1,0,1,1, 0,1,1]`。第一组局部排他结果为`[0,1,1,2]`、组和3；第二组补零后为`[0,0,1,2]`、组和2。对组和`[3,2]`扫描得到基址`[0,3]`。回加后有效七项的全局偏移是`[0,1,1,2,3,3,4]`，保留项索引0、2、3、5、6分别写输出0、1、2、3、4。

只写局部偏移会让第二组覆盖第一组输出0和1；把组和本身当作基址又会从3和2开始写。最终总数为最后组基址加最后组和，即3+2=5，输出容量至少为5。这个例子把组内扫描、组和扫描、回加与压紧放在同一份数据上。

以下是分块排他前缀和第三阶段（跨组基址回加与稳定压紧）的 HLSL 机制片段：输入保留标记 `Flags`、Pass 1 输出的 `LocalOffsets`、Pass 2 扫描得到的 `GroupBase` 与 `GroupTotals`，按原始相对顺序写入 `CompactedIndices` 并由末组首线程写出总计数 `TotalCountOut[0]`。

```hlsl
// @title: 跨组基址回加与稳定压紧输出 | HLSL 机制片段
StructuredBuffer<uint> Flags : register(t0);
StructuredBuffer<uint> LocalOffsets : register(t1);
StructuredBuffer<uint> GroupBase : register(t2);
StructuredBuffer<uint> GroupTotals : register(t3);
RWStructuredBuffer<uint> CompactedIndices : register(u0);
RWStructuredBuffer<uint> TotalCountOut : register(u1);
cbuffer CompactParams : register(b0) { uint Count; uint GroupCount; uint2 _Pad; };

[numthreads(64, 1, 1)]
void CompactWithGroupBase(uint3 gid : SV_GroupID, uint lane : SV_GroupIndex)
{
    uint index = gid.x * 64u + lane;
    if (index < Count && Flags[index] != 0u) {
        uint globalOffset = LocalOffsets[index] + GroupBase[gid.x];
        CompactedIndices[globalOffset] = index;
    }

    // 末组首线程写出全局保留总数，供后续 Indirect Draw 消费
    if (gid.x + 1u == GroupCount && lane == 0u) {
        TotalCountOut[0] = (GroupCount > 0u)
            ? (GroupBase[GroupCount - 1u] + GroupTotals[GroupCount - 1u])
            : 0u;
    }
}
```

## 验证方法

空数组、全零、全一与不能整除组大小的输入分别比较总数和偏移。保留元素的输出偏移应唯一且稳定，组和回加后不能遗漏块边界。整数累计还要检查溢出与输出容量。

实现状态：[shader_models.py](../examples/revision/shader_models.py)用分块上扫/下扫与独立顺序和对照，[test_shader.py](../examples/revision/test_shader.py)覆盖空数组、部分组、多个组及稳定压紧，也用全正与全负输入检查最小值/最大值的填充。ScanGroups与补齐入口的最小值/最大值归约片段通过本文提取的DXC探针检查，完整多Dispatch调度及GPU竞态尚未运行。

本机CPU验证：排他前缀和与压紧由 [completion_reference.py](../examples/mechanisms/completion_reference.py) 检查，运行 `python 知识库/examples/mechanisms/completion_reference.py`。这些检查验证CPU模型，不包含GPU执行。

## 相关主题

- [[03_Shader编程/Compute Shader]]
- [[26_GPU驱动与虚拟几何/GPU-Driven Rendering]]
- [[03_Shader编程/GPU异步回读]]

## 参考资料

- [Harris、Sengupta与Owens，GPU Gems 3第39章](https://developer.nvidia.com/gpugems/gpugems3/part-vi-gpu-computing/chapter-39-parallel-prefix-sum-scan-cuda)：2026-10-22核读§39.2.2上扫/下扫及§39.2.4分块回加；本文用独立HLSL实现，不沿用旧硬件性能结论。
- [Microsoft GroupMemoryBarrierWithGroupSync](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/groupmemorybarrierwithgroupsync)：组内一致到达约束。
- [compile_shader.py](../examples/revision/compile_shader.py)：正文计算入口编译与常量布局检查。
