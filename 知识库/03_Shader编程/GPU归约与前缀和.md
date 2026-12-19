# GPU归约与前缀和

*[[00_知识库说明/知识地图#GPU 并行计算|GPU 并行计算专题]]　·　入门读 [[03_Shader编程/Compute Shader|计算着色器]]*

一排七盏路灯，只有第 1、3、4、6、7 盏出现在镜头里。GPU 已经给每盏灯写下 0 或 1。绘制时需要两个结果，一共画几盏，以及每盏可见的灯该写进列表的哪个位置。

**归约**把多个值合成一个结果。七个标记相加得到 5，适合填写间接绘制的实例数。**前缀和**为每一项保留累计值。第六盏灯之前有三盏可见，所以它写到从零开始的第 3 号位置。即使线程完成的顺序不同，列表也能保留原来的灯光顺序。

| 并行原语 | 输出语义 | 越界线程使用的值 | 跨组协作与同步方式 | 典型图形学场景 |
| :--- | :--- | :--- | :--- | :--- |
| 求和归约 (Sum Reduction) | 全局单一累加值 | 填充 0 | 组内树形折半 + 多轮 Dispatch 聚合组结果 | 亮度直方图汇总、有效图元计数 |
| 极值归约 (Min/Max Reduction) | 全局最小值或最大值 | 最小填 `+inf`，最大填 `-inf` | 组内树形折半 + 多轮 Dispatch 聚合组结果 | Tile 深度边界、Hi-Z 层级极值 |
| 分块排他前缀和 (Exclusive Scan) | 每项之前累计偏移（保持原序） | 填充 0 | 组内上扫/下扫 → API 屏障 → 组和扫描 → 回加 | 稳定顺序 GPU 剔除压紧与间接绘制列表 |
| 全局原子计数 (Atomic Counter) | 无序紧凑输出与全局总数 | 仅有效项执行原子加 | 单次 Dispatch 竞争全局原子计数器 | 允许乱序的轻量粒子发射或实例追加 |

## 从一组数得到一个结果

每组线程各读一个值，再两两合并。64 项先缩成 32 项，接着是 16、8、4、2、1。把加法换成最小值和最大值，就能求出这一组的取值范围。下面用 `float2` 保存两端。

```hlsl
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

`idx` 是组内编号 `SV_GroupIndex`，`groupIndex` 是整个组的编号 `SV_GroupID.x`。`_TileResults` 给每组留一个元素。假设有效输入都是有限数，末组多出的线程不读取数组，在求最小值时填正无穷，求最大值时填负无穷。若都填零，正数数组的最小值就可能变成零。

每轮合并后，下一轮会读取其他线程的结果，所以全组都要到达屏障。屏障只能协调本组。要对整张图求范围，先让每组写一个结果，再把这些结果交给下一次 Dispatch。

层级深度生成也可以复用组内归约，具体多级写入见 [[02_GPU与光栅化管线/基于深度的可见性优化|基于深度的可见性优化]]。

### 让中间结果交替读写

假设每组归约 64 项，4097 项会依次缩成 65、2、1 项。下面让两块中间缓冲交替充当输入和输出。输入和中间结果采用相同的记录布局。

```cpp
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

## 排他前缀和

**排他前缀和**只统计当前位置之前的值。可见标记限定为 0 或 1 时，每个保留项只写一次。若标记换成每项要生成的三角形数量，前缀和给出的就是一整段输出的起点。

```text

// 输入 0/1 标记数组 flag[0..count-1]，输出偏移 offset 与压紧数组 compacted
running = 0
for i in 0..count-1:
    offset[i] = running
    running += flag[i]
for i in 0..count-1:
    if flag[i] != 0: compacted[offset[i]] = input[i]
```

把开头的七盏灯分成前四、后三两组。先遮住左组，右组三盏的标记为 `[0,1,1]`，只看本组，后两盏会写入位置 0 和 1。揭开左组，那里已经有三盏灯占了位置，所以右组的两个位置都要加 3。即使右组先算完，它也得知道左组一共留下多少盏。

把第 3 盏灯关掉再算一次。右组的局部结果完全不变，起点却从 3 移到 2。若最终列表里右组两盏可见灯的位置没有跟着移动，先查组总数和跨组偏移。下面先学如何在一组内并行地算出这些数。

### 组内上扫与下扫

排他扫描需要每个叶子之前的总量。先向上累加得到各子树的和，再从根传递“本子树之前已有多少”。左子树继承父节点偏移，右子树再加左子树的和。以四项 $[1,0,1,1]$ 为例，上扫根为3；根偏移置0后，下扫得到 $[0,1,1,2]$。

下面让 64 个线程各处理一项。尾部不足 64 项时填零，所有线程仍参加上扫和下扫。计数总和要能装进一个 `uint`。

```hlsl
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

宿主按 `ceil(Count/64)` 调度，Count为0时直接返回空结果。组和数组再做排他扫描，获得每组基址；回加通道计算 `GlobalOffset[i]=LocalOffsets[i]+GroupBase[i/64]`。组和超过64项时继续递归分块，再从上层向下回加。每次调度写完后，用 API 屏障保证下一次调度能读到结果，组内屏障无法替代它。

扫描还能给每盏灯分配长度不同的区间。把输入换成四盏灯各自影响的网格数 `[2,0,3,1]`，每盏灯写一段网格编号。沿着[分块扫描参考](../examples/revision/shader_models.py)中 `blocked_scan` 的 `scratch` 看一次，取组大小 4。

```text
输入             2  0  3  1
相邻两项相加     2  2  3  4
根保存总量       2  2  3  6
取走总量清根     2  2  3  0
分给两棵子树     2  0  3  2
分给四个叶子     0  2  2  5
```

*下扫先把左子树的和暂存在 `left`，再把父偏移写给左边。右边用父偏移加 `left`，刚被覆盖的数仍能用上。*

在结果末尾补上总量 6，相邻两项就给出一段左闭右开的**写入区间**。第二盏灯得到 $[2,2)$，第三盏得到 $[2,5)$。两盏灯起点相同，前者写零项，后者正好写三项。

### 跨组偏移的合成

用每组4项代替代码中的64项，输入`[1,0,1,1, 0,1,1]`。第一组局部排他结果为`[0,1,1,2]`、组和3；第二组补零后为`[0,0,1,2]`、组和2。对组和`[3,2]`扫描得到基址`[0,3]`。回加后有效七项的全局偏移是`[0,1,1,2,3,3,4]`，保留项索引0、2、3、5、6分别写输出0、1、2、3、4。

只写局部偏移会让第二组覆盖第一组输出0和1；把组和本身当作基址又会从3和2开始写。最终总数为最后组基址加最后组和，即3+2=5，输出容量至少为5。

```mermaid
flowchart LR
    In["输入标记数组 flag[0..N-1]<br/>越界线程补零参与同步"] --> P1["Pass 1: ScanGroups<br/>组内上扫求和 + 下扫得 LocalOffsets"]
    P1 -->|"UAV Barrier"| Loc["局部偏移 LocalOffsets<br/>与每组总和 GroupTotals"]
    Loc --> P2["Pass 2: 扫描 GroupTotals<br/>递归分块求每组基址 GroupBase"]
    P2 -->|"UAV Barrier"| Base["组基址 GroupBase<br/>最终总数 = 末组基址 + 末组和"]
    Loc --> P3["Pass 3: 偏移回加与压紧<br/>GlobalOffset = Local + GroupBase"]
    Base --> P3
    P3 --> Out["紧凑输出数组 compacted<br/>保留原始输入相对顺序"]
```

最后把组的起点加回局部偏移，得到全局位置。对于有效标记，只需写入对应的原始索引。

```hlsl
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

## 从边界输入看结果

输入为空时，宿主应把总数清零并跳过调度。全零输入不写列表，全一输入应保留每一项。再试 63、64 和 65 项，观察跨组后第一项的位置。整数求和要留意溢出，浮点归约则会因加法顺序不同产生舍入差异。

## 相关主题

**接着读**　[[03_Shader编程/GPU异步回读|GPU 异步回读]]　·　[[00_知识库说明/知识地图#GPU 并行计算|回到专题自测]]

- [[03_Shader编程/Compute Shader|Compute Shader]]
- [[26_GPU驱动与虚拟几何/GPU-Driven Rendering|GPU-Driven Rendering]]
- [[03_Shader编程/GPU异步回读|GPU异步回读]]

## 参考资料

- [Harris、Sengupta与Owens，GPU Gems 3第39章](https://developer.nvidia.com/gpugems/gpugems3/part-vi-gpu-computing/chapter-39-parallel-prefix-sum-scan-cuda)
- [Microsoft GroupMemoryBarrierWithGroupSync](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/groupmemorybarrierwithgroupsync)，组内一致到达约束。
- [compile_shader.py](../examples/revision/compile_shader.py)：正文计算入口编译与常量布局检查。

- [计算示例](../examples/revision/shader_models.py)和[对应数例](../examples/revision/test_shader.py)
