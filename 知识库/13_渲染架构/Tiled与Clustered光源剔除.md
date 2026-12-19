# Tiled与Clustered光源剔除

*[[00_知识库说明/知识地图#前向与延迟渲染|前向与延迟渲染专题]]　·　入门读 [[13_渲染架构/渲染路径与光源组织|渲染路径与光源组织]]*

路灯的照明范围只覆盖街道的一小段。若每个片元都检查整条街的灯，多数计算只会得到零。可以让空间上靠近的片元先共享一份**候选列表**，再由每个片元精确计算距离、方向和阴影。

全文统一这几条前提：所有距离单位为米，`viewZ` 是沿相机前向轴测得的正视空间深度，满足 `near > 0` 且 `far > near`；位置在右手世界空间、矩阵按列向量计算；灯表在一帧开始时冻结，两种掩码/列表都只存灯号，不存灯的参数；任何相交测试都取**保守**方向——宁可多留一盏，不可错删一盏，错删的后果是亮斑凭空消失且无法在结果里回溯。场景仍是那条街：近处橱窗旁两盏灯，远处墙边三盏。

从最朴素的「每个片元遍历全部灯」起步，会依次撞上三个明确的关节：一张二维列表在深度断层处撑不住、三维簇表的存储成本又太高，需要在 XY 与 Z 之间做一次拆分；拆出来的掩码求交虽然快，却会带进假阳性灯光；列表填好之后还要保证索引号与灯号不串位。下面按这个顺序逐层拆开。

## 从屏幕分块到深度分层

**Tiled 光源剔除**把屏幕切成矩形块（Tile）。从相机穿过块的边界得到一个小视锥，点光源的影响球若完全落在某个侧平面外，就能从整块排除。其他灯先留下，多留一盏只增加检查，错删一盏会让亮斑消失。

同一块里，近处橱窗旁有两盏灯，远处墙边还有三盏。若两层都要着色，一张二维列表需要容纳这五盏灯。Clustered 把小视锥沿深度再分成簇，近处片元就可以只看近灯。跨过分界的灯必须同时进入两边。

顺着实现往下推，有三个穿帮现象要逐个拆掉：

1. **一张二维列表装不下近远两层**：深度不连续时 Tile 的深度盒被拉得又松又长，候选灯数量逼近全场景，这时该按什么维度再切一刀？
2. **掩码结构选哪一种最省**：完整三维簇表要占 `Nx × Ny × Nz` 份，拆分 XY 与 Z 两份掩码只剩 `Nx × Ny + Nz` 份，可是求交会带来假阳性，账怎么算？
3. **索引写对了但灯照错了颜色**：前缀和给出的 `offset` 只是数组下标，局部灯号还要加上方向光数量才是场景数组下标，混用两者的症状是什么？

### 二维 Tile 与 Z Bin 分离

Clustered 的一种轻量实现方式是把 XY 屏幕分块与 Z 深度分箱**分开预计算**，省去直接构建完整三维 Cluster 列表的存储与遍历开销。

屏幕切成若干 Tile，深度范围切成若干 Bin，分别计算各自影响的灯光集合并存为位掩码。着色时取当前像素所在 Tile 的掩码与所在 Bin 的掩码求交。

$$
\text{lights} = \text{mask}_{XY} \;\&\; \text{mask}_{Z}
$$

若每个单元都使用相同长度的固定位掩码，这种分离将掩码个数从 $N_x \times N_y \times N_z$ 降到 $N_x \times N_y + N_z$。每份掩码占 $4\lceil L/32\rceil$ 字节，其中 L 是灯光总数。可变长度列表的内存占用取决于实际落入各单元的候选光源总数，需结合场景光源分布单独核算。代价是求交结果偏保守。某盏灯可能同时命中某个 Tile 和某个 Bin，实际却不在两者的交叉区域内。

分离能减少掩码的存储与构建工作，同时增加着色阶段的假阳性灯光。收益取决于灯数、覆盖范围、深度分布和每盏灯的着色成本，需要分别计时构建与最终着色。

XY 测试用穿过分块边界的侧平面排除灯，Z 测试用深度分箱的前后平面排除灯。只测试角点射线会漏掉完全落在块内的小灯，因此要用角点构造侧平面，再测试灯的影响体积。两项都通过，着色器才需要读取这盏灯。

若大灯横跨很多簇，加密分块会反复写入同一灯号。可把覆盖很广的灯单独处理，局部灯保留在列表里。贴花和反射探针也可按影响范围筛选，但要各自定义相交条件和容量上限。

| 剔除方案 | 空间划分与存储结构 | 深度跨度与透明物体支持 | 假阳性率与构建特点 |
| --- | --- | --- | --- |
| 2D Tiled（依赖不透明深度） | 屏幕 `Nx * Ny` 块 + 偏移/计数索引表 | 依赖不透明 min/max 深度。前景与远景断层时列表变松，透明需独立策略 | 需前置 Depth Prepass，深度连续区域剔除紧密 |
| 2D Tile + Z Bin 分离位掩码 | `Nx * Ny` 份 XY 掩码 + `Nz` 份 Z 掩码，着色按位与 | 覆盖完整视锥深度，透明与不透明可直接共用 | 掩码总数降至 `Nx*Ny + Nz`，构建轻量。交叉区存在假阳性，超 32 灯需多字扩展 |
| 完整 3D Clustered 紧凑列表 | `Nx * Ny * Nz` 对数切片簇 + 独占前缀和紧凑索引 | 直接按片元视空间深度索引，天然覆盖多层透明 | 假阳性低。需管理大灯扩散、固定上限或两阶段构建与溢出回退 |

以下 HLSL 按字求两组掩码的交集，再遍历留下的灯。`pixel` 是屏幕像素坐标，`viewZ` 是正的视空间深度，与相机近远平面距离一样以米为单位。

*从像素位置与观察深度定位两组光源掩码（HLSL 片段）*

```hlsl
StructuredBuffer<uint> _XYTileMasks; // [tileLinearIdx * wordCount + word]
StructuredBuffer<uint> _ZBinMasks;   // [binIdx * wordCount + word]

uint ComputeZBin(float viewZ, float nearZ, float farZ, uint binCount)
{
    float span = max(farZ - nearZ, 1e-4f);
    float t = saturate((viewZ - nearZ) / span);
    return min((uint)(t * binCount), binCount - 1u);
}

float3 ShadeWithSplitBitmasks(uint2 pixel, float viewZ, uint2 tileSize,
                              uint2 tileCount, uint binCount, uint wordCount,
                              float nearZ, float farZ)
{
    uint2 tile = min(pixel / tileSize, tileCount - 1u);
    uint tileIdx = tile.y * tileCount.x + tile.x;
    uint binIdx = ComputeZBin(viewZ, nearZ, farZ, binCount);
    float3 radiance = 0.0f;
```

注意 `ComputeZBin` 用的是**线性**划分而不是对数切片：这里只有 Z 方向的 Bin 与屏幕无关，线性划让同一盏灯在近处的 Bin 更密、远处的 Bin 更稀，代价是远处一盏小灯的半径可能跨过好几个 Bin，宽容度不如投影式切片，但好处是与屏幕掩码完全解耦，两组掩码可以各自构建。

两组掩码必须使用相同的灯光编号。按字求交后，逐位取出同时命中平面分块与深度分箱的灯。

*遍历掩码交集并累加局部光照（HLSL 片段）*

```hlsl
    for (uint w = 0u; w < wordCount; ++w)
    {
        uint mask = _XYTileMasks[tileIdx * wordCount + w] & _ZBinMasks[binIdx * wordCount + w];
        while (mask != 0u)
        {
            uint bit = firstbitlow(mask);
            mask &= (mask - 1u); // 清除最低置位比特
            radiance += EvaluateLocalLight(w * 32u + bit);
        }
    }
    return radiance;
}
```

### 灯光集合的位掩码实现

把前面的多字实现缩到一个 `uint`，就能看清交集怎样形成。若屏幕块含灯 0、2，深度分箱含灯 1、2，两份掩码相与只剩第 2 位。每次取出最低有效位，清掉它，直到掩码为空。

*将屏幕分块的候选灯写入位掩码（HLSL 片段）*

```hlsl
RWTexture2D<uint> _XYLightMaskMap; // 资源格式为 R32_UINT

// 下列主体位于每个 Tile 对应的计算着色器调用中。
uint tileLightMask = 0u;
for (uint j = 0; j < lightCount; ++j)
{
    if (ConservativeSphereFrustumTest(tileFrustum, lights[j]))
        tileLightMask |= (1u << j);
}
_XYLightMaskMap[globalId.xy] = tileLightMask;
```

一个 Tile 的灯光列表被压成四字节。超过 32 盏灯时用多个 `uint` 扩展，求交仍是几条指令。

这类 Kernel 常有共享计算的机会，$4\times4$ 个 Tile 需要 $5\times5$ 个角点，若工作组有 16 个线程，可让线程 i 依次处理索引 `i, i+16` 中小于 25 的角点，再执行工作组内存同步屏障。25 个角点全部就绪后，每个线程读取自己 Tile 的四角，避免相邻 Tile 重复计算。

## 簇索引与列表构建

### 屏幕坐标与深度切片

透视相机可以用对数深度切片，输入是沿相机前向轴测得的正视空间深度和相机 near/far。均匀屏幕分块决定 XY，深度切片决定 Z，三者组成列表索引。

*按对数深度切片计算三维簇索引（HLSL 片段）*

```hlsl
uint DepthSlice(float viewDistance)
{
    float safeDistance = clamp(viewDistance, nearPlane, farPlane);
    float fraction = log(safeDistance / nearPlane)
                   / log(farPlane / nearPlane);
    return min((uint)(fraction * sliceCount), sliceCount - 1);
}
uint ClusterIndex(uint2 pixel, float viewDistance)
{
    uint2 tile = min(pixel / tileSize, tileCount - 1);
    uint slice = DepthSlice(viewDistance);
    return (slice * tileCount.y + tile.y) * tileCount.x + tile.x;
}
```

对数切片的用意在于：透视投影下屏幕上一个 Tile 覆盖的空间截面随深度线性放大，深度用线性划分会让近处簇又扁又小、远处簇又胖又大；改用对数后每层在屏幕空间占据的立体体素大致均匀，剔除紧度和簇数可以同时收敛。

前提是 `nearPlane > 0`、`farPlane > nearPlane`、tileSize、分块和切片数量非零，输入深度及平面参数有限，比例与对数运算处于有效浮点范围。sliceCount不超过2的24次方，簇总数及线性索引可用32位无符号整数表示，索引缓冲容量覆盖实际总数。构建端与读取端使用相同的索引规则。灯光与簇相交测试要保守，列表溢出要有显式回退。只有不透明深度范围的分块列表可能漏掉透明表面的灯，需要单独处理其范围。

### 列表分配与溢出处理

例如三个簇的候选数为[2,0,3]，独占前缀和得到起点[0,2,2]，总索引数为5。第三簇写区间[2,5)，第二簇为空，不占位置。若第三簇计数后场景又新增灯，填充端写4项就越过预分配范围。计数和填充必须使用同一冻结光源快照，或重新分配。

两阶段列表构建可以先计数，再做前缀和分配区间，最后写灯索引。固定上限方案更简单，但灯光集中时容易溢出。算法选择应记录最大列表长度、构建时间和内存峰值。

先比较计数和填充使用的光源快照，再看容量不足时着色器如何取得完整候选集。

```mermaid
flowchart LR
    Snap["冻结当帧光源快照\n(位置 / 半径 / 锥角参数)"]
    Count["阶段 1: 逐簇保守相交计数\n(6 平面点积剔除, 写出每簇计数)"]
    Scan["阶段 2: 独占前缀和 (Prefix Sum)\n(计算每簇 offset 与总索引数)"]
    Fill["阶段 3: 填充紧凑光源索引\n(写入 LightIndices 缓冲, 超限置溢出位)"]
    Bar["显式写后读屏障\n(Compute 写 -> Shader 读)"]
    Shade["着色消费阶段\n(算 ClusterIndex -> 遍历 offset..offset+count)"]
    Fall["溢出回退路径\n(超限簇回退遍历完整光源表)"]

    Snap --> Count --> Scan --> Fill --> Bar --> Shade
    Snap -.->|"同快照防止计数与填充失配"| Fill
    Fill -->|"容量超限"| Fall --> Shade
```

*图 1　逐簇计数后由前缀和分配索引区间，超出容量的簇改查完整光源表。*

还要约定索引从哪盏灯开始数。Filament `30c80ec479ab` 的 `filament/src/Froxelizer.cpp` 中，`froxelizeLights` 先调用 `froxelizeLoop`，再压缩记录。前者用局部灯编号 i 加上 `FScene::DIRECTIONAL_LIGHTS_COUNT` 得到场景数组下标 j。调试检查则分两次，先查 `offset + i` 能否读记录，再查记录中的灯号是否小于扣掉方向光后的灯数。

假定总表依次放方向光、红灯、蓝灯。局部灯记录 `[1]` 选中蓝灯，直接拿 1 去读总表却会照出红光。验证时让两盏灯的颜色明显不同，再交换它们的位置。记录范围合法只能排除第一类越界，颜色才能帮助定位编号空间用错的问题。上面的前缀和是独立的教学算法。

### 光源与簇的相交判定

球形点光源的保守测试可以逐平面执行。平面法线指向簇内部且已归一化，球心 c 的有符号距离为 `dot(n,c)+d`。任一平面的距离小于 `-radius` 就可拒绝，全部通过则保留候选。通过只表示未被平面排除，允许边角假阳性。聚光灯可以先用保守包围球，再做可选锥体测试。

单字版本要求 `lightCount <= 32`。多字版本先用 `word=j/32` 定位，再用 `bit=j%32` 选择该字中的位。灯号达到 32 后，直接用 `1u << j` 就无法在一个字里表示它。

## 验证方法

- 可视化每簇灯光数，对边界灯逐个检查。
- 测试近远平面和对数切片边界，排除漏灯。
- 记录列表构建、原子竞争、溢出回退和最终着色时间。

## 相关主题

**试一试**　两盏灯在屏幕上重叠，一盏靠近相机，另一盏在远墙旁。增加深度分组有什么用？

> [!question]- 展开看推理
> 按深度分簇后，近处表面可以跳过只照到远墙的灯。额外的列表构建成本也要计入比较。

[[00_知识库说明/知识地图#前向与延迟渲染|返回专题，选择其他读法]]

- [[02_GPU与光栅化管线/渲染帧流程|渲染帧流程]]
- [[05_光照阴影与GI/直接光照|直接光照]]
- [[13_渲染架构/GBuffer布局|GBuffer布局]]
- [[13_渲染架构/渲染命令的组织方式|渲染命令的组织方式]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]
- [[13_渲染架构/渲染路径与光源组织|渲染路径与光源组织]]
- [[13_渲染架构/延迟光照的主光与附加光拆分|延迟光照的主光与附加光拆分]] 讨论如何在提交光体积之前排除没有角色命中的绘制。

## 参考资料

- [Olsson 等，Clustered Deferred and Forward Shading](https://diglib7.eg.org/items/6342d4d6-5220-4376-a5c6-a153058f4a3c/full)　论文元数据与摘要，按三维位置或法线分簇。本文规则网格和位掩码是限定场景下的实现。
- [AMD，ForwardPlus11](https://github.com/GPUOpen-LibrariesAndSDKs/ForwardPlus11/)　README，按屏幕块构造光源列表的官方样例入口。
- [剖析虚幻渲染体系（14）- 现代渲染引擎演变史 (Clustered/Deferred)](https://zhuanlan.zhihu.com/p/559759058)　引擎侧的 Froxel/Cluster 划分与光源列表实现讨论。
- [理解 FrameGraph](https://zhuanlan.zhihu.com/p/639001043)　列表构建与着色消费之间的资源依赖声明。
