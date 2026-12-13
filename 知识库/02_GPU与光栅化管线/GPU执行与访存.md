# GPU执行与访存

同一段 Shader 在不同 GPU 上会受纹理带宽、寄存器或算力等不同资源限制，仅看指令行数会误判瓶颈。先对齐线程组织、访存合并与硬件上限，再做可控对照实验定位计数器。

## Wave、延迟隐藏与占用率

### 延迟隐藏时间线

一个 wave/warp 内的线程按硬件执行模型处理指令，分支可能屏蔽部分 lane。较高占用率能提供更多候选 wave 来隐藏内存等待，而最优耗时取决于延迟隐藏与单线程执行效率的综合平衡；寄存器、共享内存、线程组大小和执行单元共同限制驻留。

GPU 计数器的单位和归一化方法由工具决定。解读“百分比低”时须结合分母定义、采样窗口以及同期并存的限制条件，仅凭单一百分比难以判定资源闲置。

延迟隐藏可以用一条简化时间线理解：wave A在时刻0发出访存，结果要到时刻100才就绪；若它下一条指令依赖该值，A会等待。wave B此时有独立算术指令，调度器可以执行B，随后再选C。足够多的就绪工作可以填满这段空隙，但若A、B、C都等待同一类带宽饱和的请求，增加驻留wave不能增加总线吞吐。这里的100是教学时间单位，调度粒度与实际延迟由目标硬件决定。

### 硬件资源约束与占用率估算

以下 C++ 结构体与输出描述符按计算单元粒度定义硬件限制，输入包括单 Wave 的 lane 数、计算单元最大驻留 Wave/线程组上限、32 位寄存器总数、寄存器分配对齐粒度及共享内存字节数：

```cpp
// @title: 定义计算单元硬件资源上限与占用率输出结构 | C++ 最小参考实现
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

将固定硬件规格描述符与单个内核的占用率求值拆开，便于对同一设备配置横向比对不同线程组大小或寄存器消耗。以下求解函数输入 `CuHardwareLimits` 与内核配置（每组线程数 `threadsPerGroup`、单线程寄存器数 `regsPerThread`、每组共享内存 `sharedBytesPerGroup`，单位：字节），输出理论最大驻留 Wave 数、占用率比例与主要限制维度：

```cpp
// @title: 按对齐寄存器、共享内存与槽位计算理论 Wave 占用率 | C++ 最小参考实现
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

### 合并访存与离散资源分配

连续线程访问连续地址有利于合并事务。每线程访问不同纹理、随机索引或跨大 stride，会增加事务或降低缓存命中。压缩纹理减少部分带宽，仍需解码与过滤。

可先用地址分布建立假设。设一个32线程批次每线程读4字节，事务粒度暂按32字节、首地址按32字节对齐。连续地址覆盖128字节，落在4段中；每线程跨128字节则落在32段中。读取的有效数据仍是128字节，但后者需要触及更多事务段。这里的32线程和32字节仅用于算例，目标设备的wave宽度、缓存行、广播及合并规则需查手册。

占用率也受离散资源分配限制。假设某计算单元有65536个32位寄存器，每线程用64个、每wave32线程，仅按寄存器上限可驻留32个wave；增加到65个后，上界降为31，实际分配粒度还可能进一步降低。减少寄存器若造成溢出访存，总耗时反而可能增加，因此观察编译统计后还需测关键路径。

统一内存设备减少部分复制路径，CPU/GPU 的可见性、缓存和执行同步仍然存在。回读等待的主要代价往往来自整条流水线的停顿，评估开销时需计入同步等待时间，单按字节数估算会低估实际成本。

### 共享内存邻域复用

以下 HLSL 资源声明与辅助加载函数以世界空间位置缓冲 `g_PosIn`（单位：m）和速度缓冲 `g_VelIn`（单位：m/s）为输入，将 64 个连续主段线程与左右各 1 个光环槽合并加载到片上 `groupshared` 内存并执行组内同步：

```hlsl
// @title: 合并读取位置缓冲与左右光环槽至共享内存 | HLSL 机制片段
cbuffer DispatchParams : register(b0) { uint g_Count; float g_Dt; };
StructuredBuffer<float4>   g_PosIn  : register(t0); // SoA: 连续 float4 位置(世界空间, m)
StructuredBuffer<float4>   g_VelIn  : register(t1); // SoA: 连续 float4 速度(m/s)
RWStructuredBuffer<float4> g_PosOut : register(u0);

groupshared float4 s_PosTile[64 + 2]; // 64 线程主段 + 左右各 1 个光环槽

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

在 `GroupMemoryBarrierWithGroupSync()` 确保全组共享数据就绪后，主计算内核直接从片上 `s_PosTile` 读取左、中、右三个邻域位置并按步长 `g_Dt`（单位：s）积分更新，输出写回 `g_PosOut`，避免每个线程重复发起跨步全局访存：

```hlsl
// @title: 从片上共享内存完成邻域混合与速度积分写回 | HLSL 机制片段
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

## 直接与分块渲染

### IMR 与 TBR 的附件驻留差异

立即模式 GPU 和分块 GPU 的前端、遮挡处理、附件驻留不同。Tile GPU 常在片上处理颜色、深度与 MSAA，减少附件主存访问。过多 MRT、大格式或样本数会增加片上压力，切换通道或采样完整图像可能产生存储与加载。

API render pass 有助于表达附件使用范围，但是否保留片上、如何合并由实现决定。某一厂商的隐面消除能力属于特定微架构特性，跨平台分析时需按具体移动 GPU 手册核对。

下面的架构图串联了资源上限、Wave 调度、访存合并以及立即模式与分块渲染的外部显存通路，请重点对比数据停留在片上缓存还是回写外部 DRAM 的分叉条件。

```mermaid
flowchart TD
    Res["硬件资源上限\n(寄存器 / 共享内存 / 线程组规模)"] -->|"限定驻留上限"| Pool["计算单元驻留 Wave 池\n(Wave A / Wave B / Wave C)"]
    Pool -->|"Wave A 发射访存并等待"| Mem["访存事务与缓存层\n(连续地址合并 vs 跨步分散)"]
    Pool -->|"调度器切换至就绪 Wave B/C"| ALU["ALU 算术单元执行\n(覆盖访存延迟窗口)"]
    Mem -->|"数据返回唤醒挂起 Wave"| Pool
    Mem -->|"附件读写通路"| Arch{"GPU 渲染架构"}
    Arch -->|"立即模式 (IMR)"| DRAM["直接读写外部显存附件"]
    Arch -->|"分块渲染 (TBR)"| Tile["片上 Tile Memory 驻留\n(颜色 / 深度 / MSAA)"]
    Tile -->|"通道结束或中途切换时"| DRAM
```
*Fig. 01 · 架构图：计算单元资源上限、Wave 延迟隐藏调度与 IMR/TBR 附件访存通路对照。*

## 逻辑流量估算

下面估算 RGBA16F 全屏读写，输入是分辨率尺寸（1920×1080 像素）、每像素 8 字节与 60 Hz 帧率，输出为每帧 MB 与每秒 GB/s 理论逻辑字节数。它不包含缓存、压缩、额外采样和深度访问。

```python
# @title: 估算 1080p 60fps RGBA16F 全屏读写理论流量 | Python 计算脚本
width, height = 1920, 1080
bytes_per_pixel = 8
read_bytes = width * height * bytes_per_pixel
write_bytes = width * height * bytes_per_pixel
traffic_per_frame = read_bytes + write_bytes
traffic_per_second = traffic_per_frame * 60
print(traffic_per_frame / 1_000_000)
print(traffic_per_second / 1_000_000_000)
```

理论完整读写约 33.18 MB/帧、1.99 GB/s，该数值表示附件逻辑读写量，实际外部总线流量需以硬件计数器确认；片上复用和压缩可能降低外部流量，多次采样或存储转换可能增加它。该算式用于建立量级与实验假设。

## 控制变量实验

| 变化 | 观察 | 可支持的假设 |
|---|---|---|
| 降低分辨率 | GPU 时间明显下降 | 像素、采样或附件成本较高 |
| 简化像素 Shader | 时间下降且覆盖相同 | 着色或纹理路径受限 |
| 降低几何密度 | 几何阶段与整帧下降 | 顶点、装配或微三角形受限 |
| 改访问顺序 | 事务与耗时下降 | 局部性或访问合并问题 |
| 开关异步队列 | 关键路径变化 | 重叠收益或资源竞争 |

多种成本可以同时存在。实验改变一个因素后，应检查实际资源和执行路径未被设置联动改变。

## API 差异的影响

D3D12、Vulkan 和 Metal 都允许显式表达资源与提交，但绑定、同步、内存和附件模型不同。OpenGL 的状态机与驱动隐式管理可能掩盖这些步骤。跨平台设计要统一工程职责，保留后端语义的精确表达。

## 验证方法

记录设备型号、驱动、API、分辨率与构建配置。预热后取稳定窗口和多次样本，结合 GPU 阶段时间、外部流量、纹理事务与占用率。计数器说明来自目标工具手册；无法取得计数器时以可控实验支持较窄的结论。

## 相关主题

- [[03_Shader编程/Compute Shader]]、[[03_Shader编程/GPU归约与前缀和]]、[[03_Shader编程/GPU异步回读]]
- [[14_性能分析与优化/帧瓶颈诊断]]
- [[13_渲染架构/Render Pass与附件]]

实现与验证：Python流量算式可独立执行，结果为33.1776MB/帧和1.990656GB/s；事务与寄存器示例采用文中假定的粒度，仅用于解释计数关系。没有目标GPU计数器或性能结果。

## 参考资料

- [Arm Tile-based GPUs](https://developer.arm.com/documentation/102546/latest)，分块渲染和带宽。
- NVIDIA Nsight Graphics 与 AMD Radeon GPU Profiler 官方计数器文档。
- [Vulkan GPU Memory](https://docs.vulkan.org/spec/latest/chapters/memory.html)。
- [NVIDIA CUDA Best Practices 13.4](https://docs.nvidia.com/cuda/cuda-c-best-practices-guide/index.html)：2026-10-22核读§10.2.1访问合并与§11.1占用率；事务算例对应文中明确的粒度，跨厂商使用时重新核对。
