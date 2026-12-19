# GPU执行与访存

*[[00_知识库说明/知识地图#着色器与绘制状态|着色器与绘制状态专题]]　·　入门读 [[03_Shader编程/Shader接口与数据流|着色器接口与数据流]]*

给一百万个粒子更新位置，两段着色器都只读一个位置、一个速度，再写回结果。把粒子的访问顺序打乱以后，算式一点没变，耗时却可能增加。要理解这个差异，得把一起执行的线程和它们访问的地址放到一起看。

GPU 同时处理很多线程。线程等数据时，调度器可以改做别的计算。相邻线程需要的数据挨在一起时，硬件还有机会用一次内存访问满足多个请求。这两件事分别叫**延迟隐藏**与**访问合并**，它们解释了绝大多数"改了循环顺序帧率就变"的现场。本文的测算都建立在一组显式参数上：一个 Wave 的宽度（32 或 64 个 Lane）、单个计算单元的 32 位寄存器总量与分配粒度、共享内存容量、每个内存事务的粒度（算例取 32 字节、首地址按 32 字节对齐）。这些数字随微架构与架构代次变化，文中的取值只用于算例，实测前需查对应设备的手册。

顺着"线程怎么排—数据怎么摆—流量怎么算"这条线，全文依次拆解四个问题：

1. **同一批里一半线程闲着**：四颗活火花和四颗死火花落在同一 Wave 时，两条分支都要走一遍，为什么把活着的挪到最左边也省不下时间。
2. **寄存器多加一个就掉了一个常驻 Wave**：65536 个寄存器、每线程 64 个、每 Wave 32 线程对应的 32 这个上界，是怎样被分配粒度一点点吃掉的。
3. **32 个地址乱序发出去仍然只碰 4 个事务段**：为什么"打乱"有时候完全免费，有时候代价翻八倍。
4. **一行数据按列读时的存储体冲突**：行跨度 32 与 33 在存储体编号上差在哪一步，多花的 128 字节值不值。

## Wave、延迟隐藏与占用率

硬件把一批线程一起调度，称作 wave 或 warp。其中每条执行通道叫 lane。遇到分支时，只有部分通道参与某条路径，其他通道可能暂时闲置。

假设 wave A 读一次内存要等 100 个周期，下一条指令又必须用到读取结果。调度器可以趁这段时间执行 B 和 C 的算术指令。这就是**延迟隐藏**。若所有 wave 都在等同一条已经满载的内存总线，多安排几个 wave 也无法提升带宽。

**占用率**（Occupancy）描述实际驻留的 wave 数相对于硬件上限的比例。寄存器和共享内存有限，单组用得越多，同时驻留的组就可能越少。

占用率也受离散资源分配限制。假设某计算单元有65536个32位寄存器，每线程用64个、每wave32线程，仅按寄存器上限可驻留32个wave；增加到65个后，上界降为31，实际分配粒度还可能进一步降低。减少寄存器若造成溢出访存，总耗时反而可能增加，因此观察编译统计后还需测关键路径。

### 八个线程都在更新火花吗

先在纸上画八个位置，假设它们一起执行。四颗火花还活着，要更新速度和位置，另外四颗只需写一个结束标记。若两条路径都作为分支执行，先更新时有四个位置闲着，写标记时换另四个位置闲着。把同一批内活着的四颗挪到最左边，两条路径仍然都要走。

再拿一批同样的数据，合起来重新分组。第一批八颗全活，第二批八颗全灭。这样每批都只需走一条路径。代价是提前分类、搬运记录，还可能打乱相邻地址。只有后面省下的工作足够多，分类才划算。[[03_Shader编程/GPU归约与前缀和|前缀和]] 能为保留的火花算出连续位置。

这里的八个位置只用来观察分支。写 [[03_Shader编程/Compute Shader|计算着色器]] 时，程序声明的线程组可以包含多个这样的硬件批次。组内共享数据的范围和一起发射指令的范围要分开考虑。

### 硬件资源约束与占用率估算

先列出单个计算单元的资源总量和分配粒度。

```cpp
// @title: 计算单元硬件上限与占用率结果 | 纯数据结构，用于估算常驻 Wave
struct CuHardwareLimits {
    uint32_t waveSize;            // 单 Wave 的 lane 数 (如 32 或 64)
    uint32_t maxWavesPerCu;       // 单计算单元最大驻留 Wave 数
    uint32_t maxGroupsPerCu;      // 单计算单元最大驻留线程组数
    uint32_t totalRegs32PerCu;    // 32 位寄存器总数
    uint32_t regAllocGranularity; // 寄存器分配对齐粒度
    uint32_t sharedMemBytesPerCu; // 片上共享内存容量 (字节)
};

struct OccupancyEstimate {
    uint32_t residentWaves;
    float occupancyRatio;
    const char* limiter;
};
```

下面分别算出各项资源允许的线程组数，取其中最小值。这个上界只描述能同时容纳多少工作。即使容得下更多 wave，也可能因为寄存器溢出或带宽饱和而变慢。

```cpp
// @title: 占用率上界估算 | 对 wave/寄存器/共享内存三项取最小，并报告瓶颈
OccupancyEstimate EstimateCuOccupancy(
    const CuHardwareLimits& hw, uint32_t threadsPerGroup,
    uint32_t regsPerThread, uint32_t sharedBytesPerGroup)
{
    uint32_t wavesPerGroup = (threadsPerGroup + hw.waveSize - 1u) / hw.waveSize;
    uint32_t gran = std::max(hw.regAllocGranularity, 1u);
    uint32_t alignedRegs = ((regsPerThread + gran - 1u) / gran) * gran;
    uint32_t regsPerGroup = alignedRegs * wavesPerGroup * hw.waveSize;

    uint32_t byWave  = (wavesPerGroup > 0u) ? (hw.maxWavesPerCu / wavesPerGroup) : 0u;
    uint32_t byReg   = (regsPerGroup > 0u) ? (hw.totalRegs32PerCu / regsPerGroup) : hw.maxGroupsPerCu;
    uint32_t byLds   = (sharedBytesPerGroup > 0u) ? (hw.sharedMemBytesPerCu / sharedBytesPerGroup) : hw.maxGroupsPerCu;
    uint32_t groups = std::min({ hw.maxGroupsPerCu, byWave, byReg, byLds });
    const char* lim = (groups == byReg) ? "registers" : (groups == byLds ? "shared_memory" : "wave_or_group_slots");
    uint32_t waves = groups * wavesPerGroup;
    return { waves, (float)waves / (float)std::max(hw.maxWavesPerCu, 1u), lim };
}
```

## 缓存与访问模式

连续线程访问连续地址有利于合并事务。每线程访问不同纹理、随机索引或跨大 stride，会增加事务或降低缓存命中。压缩纹理减少部分带宽，仍需解码与过滤。

可先用地址分布建立假设。设一个32线程批次每线程读4字节，事务粒度暂按32字节、首地址按32字节对齐。连续地址覆盖128字节，落在4段中；每线程跨128字节则落在32段中。读取的有效数据仍是128字节，但后者需要触及更多事务段。这里的32线程和32字节仅用于算例，目标设备的wave宽度、缓存行、广播及合并规则需查手册。

把 32 个连续地址写在卡片上，只打乱这 32 张卡，再发给同一批线程。按刚才的分段算法数一遍，仍然只碰到原来的 4 段。若从一百万颗粒子里随机发 32 张卡，才很容易碰到 32 个不同的段。比较这两种打乱方式时，保持输出顺序不变，分别记录读事务数和耗时。这样能看出性能变化有多少来自一次读指令所涉及的地址范围。

### 共享内存邻域复用

如果每个粒子还要读取左右邻居，64 个线程可以一起读入 64 个位置，再由首尾线程各补一个边界位置。假设至少有一个粒子，数组末端不足一组时用末尾值补齐。

```hlsl
// @title: 共享内存 Tile + Halo | 首尾线程各补一个边界位置
cbuffer DispatchParams : register(b0) { uint g_Count; float g_Dt; };
StructuredBuffer<float4>   g_PosIn  : register(t0); // SoA: 连续 float4 位置(世界空间, m)
StructuredBuffer<float4>   g_VelIn  : register(t1); // SoA: 连续 float4 速度(m/s)
RWStructuredBuffer<float4> g_PosOut : register(u0);

groupshared float4 s_PosTile[64 + 2]; // 64 个位置加左右两个邻居

void LoadPosTileWithHalo(uint tidX, uint gtid, uint last)
{
    s_PosTile[gtid + 1] = g_PosIn[min(tidX, last)]; // 连续 lane 命中连续地址，利于事务合并
    if (gtid == 0)
        s_PosTile[0] = g_PosIn[tidX > 0 ? tidX - 1 : 0];
    if (gtid == 63)
        s_PosTile[65] = g_PosIn[min(tidX + 1, last)];
    GroupMemoryBarrierWithGroupSync();
}
```

所有线程都到达组内屏障后，每个有效线程就可以从共享内存读取左、中、右三个位置。这样减少了重复读取，也增加了一次同步。如果缓存本来就能满足大部分请求，这笔交换未必划算。

```hlsl
// @title: 合并访存的粒子积分 | 从共享内存读左右邻居，避免重复全局读
[numthreads(64, 1, 1)]
void IntegrateCoalescedCS(uint3 tid : SV_DispatchThreadID, uint gtid : SV_GroupIndex)
{
    if (g_Count == 0) return;
    LoadPosTileWithHalo(tid.x, gtid, g_Count - 1);
    if (tid.x >= g_Count) return;

    float3 avgNeighbor = 0.5f * (s_PosTile[gtid].xyz + s_PosTile[gtid + 2].xyz);
    float3 vel = g_VelIn[tid.x].xyz;
    float3 nextPos = lerp(s_PosTile[gtid + 1].xyz, avgNeighbor, 0.1f) + vel * g_Dt;
    g_PosOut[tid.x] = float4(nextPos, s_PosTile[gtid + 1].w);
}
```

回到最初的问题。若更新后的火花直接作为顶点继续画，[[02_GPU与光栅化管线/Stream Output|流输出]] 可以把顶点记录留给下一次绘制。若每颗火花只存一个中心点，还要在屏幕上占一小片面积，可以在 [[02_GPU与光栅化管线/Geometry Shader|几何着色器]] 里把点展开成四边形。前一种操作增加要保存的顶点数据，后一种操作还可能增加要着色的像素。想分开量两笔开销，先固定火花数量，只改四边形的屏幕大小。

把一块数据先按行写进共享内存，再按列读出来做转置。假设共享内存分成 32 个可并行访问的存储体，每个 32 位字按地址依次分配。同一轮里多个线程向同一存储体索取不同的字，就产生**存储体冲突**。按字编号，线程 $i$ 读取第 $i$ 行第 0 列，行跨度为 $S$，存储体编号就是 $(iS)\bmod32$，这里让首地址落在 0 号。

```text
线程号        0    1    2    3   …   31
跨度 32       0    0    0    0   …    0
跨度 33       0    1    2    3   …   31
```

*图中数字是存储体编号。给每行末尾留一个空字，下一行的起点就错开一格。*

32 行只多用 128 字节。验证时保持全局内存的读写顺序不变，比较两版的共享内存冲突计数，同时看增加的空间有没有挤掉一个常驻线程组。

## 直接与分块渲染

立即模式 GPU 和分块 GPU 的前端、遮挡处理、附件驻留不同。Tile GPU 常在片上处理颜色、深度与 MSAA，减少附件主存访问。过多 MRT、大格式或样本数会增加片上压力，切换通道或采样完整图像可能产生存储与加载。

API render pass 有助于表达附件使用范围，但是否保留片上、如何合并由实现决定。某一厂商的隐面消除能力属于特定微架构特性，跨平台分析时需按具体移动 GPU 手册核对。

```mermaid
flowchart TD
    Res["硬件资源上限<br/>(寄存器 / 共享内存 / 线程组规模)"] -->|"限定驻留上限"| Pool["计算单元驻留 Wave 池<br/>(Wave A / Wave B / Wave C)"]
    Pool -->|"Wave A 发射访存并等待"| Mem["访存事务与缓存层<br/>(连续地址合并 vs 跨步分散)"]
    Pool -->|"调度器切换至就绪 Wave B/C"| ALU["ALU 算术单元执行<br/>(覆盖访存延迟窗口)"]
    Mem -->|"数据返回唤醒挂起 Wave"| Pool
    Mem -->|"附件读写通路"| Arch{"GPU 渲染架构"}
    Arch -->|"立即模式 (IMR)"| DRAM["直接读写外部显存附件"]
    Arch -->|"分块渲染 (TBR)"| Tile["片上 Tile Memory 驻留<br/>(颜色 / 深度 / MSAA)"]
    Tile -->|"通道结束或中途切换时"| DRAM
```

## 逻辑流量估算

以 1920×1080 的 RGBA16F 图像为例，每个像素 8 字节。全屏读一次再写一次，每秒重复 60 次，先算一遍程序要求读写的字节数。

```python
# @title: 全屏 RGBA16F 逻辑流量 | 1920×1080×8B×2 次×60 fps
width, height = 1920, 1080
bytes_per_pixel = 8
read_bytes = width * height * bytes_per_pixel
write_bytes = width * height * bytes_per_pixel
traffic_per_frame = read_bytes + write_bytes
traffic_per_second = traffic_per_frame * 60
print(traffic_per_frame / 1_000_000)
print(traffic_per_second / 1_000_000_000)
```

结果约为每帧 33.18 MB，每秒 1.99 GB。压缩和片上复用可以减少外部流量，额外采样和格式转换又可能增加流量。

## 控制变量实验

| 变化 | 观察 | 可支持的假设 |
|---|---|---|
| 降低分辨率 | GPU 时间明显下降 | 像素、采样或附件成本较高 |
| 简化像素 Shader | 时间下降且覆盖相同 | 着色或纹理路径受限 |
| 降低几何密度 | 几何阶段与整帧下降 | 顶点、装配或微三角形受限 |
| 改访问顺序 | 事务与耗时下降 | 局部性或访问合并问题 |
| 开关异步队列 | 关键路径变化 | 重叠收益或资源竞争 |

回到粒子例子，固定数量、分支和线程组大小，只改变索引次序。若访存事务增加且时间一起上升，就有理由继续研究布局。读计数器时还要分清分母是活跃周期还是整个采样窗口。

## 相关主题

**按问题选读**　[[02_GPU与光栅化管线/OpenGL对象与状态|检查绘制时绑定的对象]] · [[03_Shader编程/Shader Variant管理|管理材质关键字]] · [[02_GPU与光栅化管线/Geometry Shader|按三角形生成数据并留给下一帧]]　·　[[00_知识库说明/知识地图#着色器与绘制状态|专题自测]]

- [[03_Shader编程/Compute Shader|Compute Shader]]、[[03_Shader编程/GPU归约与前缀和|GPU归约与前缀和]]、[[03_Shader编程/GPU异步回读|GPU异步回读]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]
- [[13_渲染架构/Render Pass与附件|Render Pass 与附件]]

**试一试**　把 32 个连续地址打乱了顺序发给 32 个线程，事务数为什么不变？什么样的"打乱"才会变贵？

> [!question]- 展开看推理
> 只要这批线程读到的地址集合仍是同一段 128 字节，落入的事务段就是那 4 段，硬件合并的是地址集合而非顺序。只有把取值来源换成百万级数组里的随机索引，才会让 32 个请求落到 32 个不同事务段。

## 参考资料

- [Arm Tile-based GPUs](https://developer.arm.com/documentation/102546/latest)，分块渲染和带宽。
- NVIDIA Nsight Graphics 与 AMD Radeon GPU Profiler 官方计数器文档。
- [Vulkan GPU Memory](https://docs.vulkan.org/spec/latest/chapters/memory.html)。
- [NVIDIA CUDA Best Practices 13.4](https://docs.nvidia.com/cuda/cuda-c-best-practices-guide/index.html)
- [深入探索GPU图形架构笔记](https://zhuanlan.zhihu.com/p/545569145) 从微架构角度补充 Warp 调度、寄存器文件与共享内存存储体的硬件细节。
