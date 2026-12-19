# Draw Call与合批

*[[00_知识库说明/知识地图#绘制命令和状态切换|绘制命令和状态切换专题]]　·　入门读 [[13_渲染架构/渲染命令的组织方式|渲染命令的组织方式]]*

一排路灯共用同一个网格，只有位置和颜色不同。逐盏绘制时，CPU 反复设置状态、绑定数据并发出绘制命令。一次 Draw Call 指定这一批要画哪些顶点或索引，以及要画多少个实例。

全文沿用 [[13_渲染架构/渲染命令的组织方式|渲染命令的组织方式]] 的约定：几何与材质按场景编号索引、实例号从零开始、世界空间长度单位为米、四元数按 `(x, y, z, w)` 排列且带零长度保护；所有缓存的实例属性紧凑连续存储，不按实例分散在多个缓冲里。除特别说明外，讨论的都是 Unity 风格渲染路径（自动 Renderer 与显式实例化两条入口并存），结论对其他引擎同样成立，仅接口名不同。

如果把每盏灯的变换和颜色写进**实例缓冲**，CPU 可以一次提交整排路灯。GPU 仍要处理每个可见实例。遇到绘制次数下降、帧时间不变的情况，先分清省下的是状态准备、命令提交，还是实际参与绘制的几何。顺着实现往下推，有四个关节需要逐个拆开：

1. **合批到底省了哪一段**：省 CPU 的状态准备、省 CPU-GPU 交互、还是省 GPU 的几何处理？为什么「Draw 数从 3200 降到 1800，帧时间却一动不动」？
2. **静态合批的隐性代价**：把顶点提前变换到统一空间，拐过街角只剩一盏灯也要整批通过剔除，这笔账怎么权衡？
3. **同一批路灯，为什么开了 Instancing 还在逐盏画**：引擎的合批优先级让哪些路径先命中？Frame Debugger 里该看哪一栏？
4. **实例数据本身也吃带宽**：每实例 4x4 矩阵要 64 字节，改成 32 字节 TRS 之后，省下的与多出来的解码该怎么算？

## 绘制状态

绘制之前，CPU 选择 [[13_渲染架构/Pipeline State Object|Pipeline State Object]]，绑定顶点与索引缓冲，再通过 [[13_渲染架构/GPU资源绑定|GPU资源绑定]] 指定材质贴图、常量和实例数据。最后的 Draw 参数选定缓冲里的有效范围。

如果两盏灯只差一个变换，可以把差异放进实例记录。若其中一盏要用透明混合，它们的绘制状态和先后顺序就可能不同。决定如何合批之前，先找出相邻绘制改了什么。

## 状态切换成本

### 状态复用与排序

连续 Draw 如果共享着色器、材质状态和资源布局，CPU 和 GPU 更容易复用状态。频繁切换管线、渲染目标、Descriptor 和纹理会增加验证、缓存失效或管线空泡。

要确定谁先画，通常要同时考虑遮挡、状态切换和混合顺序。

- 不透明物体从前向后，提高 Early-Z。
- 按管线/材质分组，减少状态切换。
- 透明物体从后向前，保证混合近似正确。

这些目标可能冲突，需要按场景权衡。

### 排序键的字段分配

下面的代码演示 64 位渲染排序键的位域打包（输入 `viewDepthNorm` 为归一化线性视图深度 $[0, 1]$，`psoId` 与 `materialId` 为 16 位索引，不透明物体优先按 PSO 与材质聚合后再由近到远排序，透明物体优先由远到近排序以保障混合顺序）。

*定义绘制排序字段并编码公共高位（C++ 片段）*

```cpp
struct DrawSortInput {
    uint8_t  passId;        // 渲染通道编号（高 4 位）
    bool     transparent;   // 透明通道标记
    uint16_t psoId;         // 管线状态对象索引
    uint16_t materialId;    // 材质实例索引
    float    viewDepthNorm; // 归一化线性深度 [0, 1]
};

uint64_t BuildDrawSortKey(const DrawSortInput& in)
{
    uint32_t qDepth = static_cast<uint32_t>(std::clamp(in.viewDepthNorm, 0.0f, 1.0f) * 65535.0f);
    uint64_t key = (static_cast<uint64_t>(in.passId & 0x0Fu) << 60)
                 | (static_cast<uint64_t>(in.transparent ? 1u : 0u) << 59);
```

余下的位数由混合顺序决定。不透明绘制优先聚合同类状态，透明绘制优先按深度从远到近排列。

*按表面类型打包材质与深度排序键（C++ 片段）*

```cpp
    if (!in.transparent) {
        // 不透明：PSO -> 材质 -> 近到远深度（兼顾状态复用与 Early-Z）
        key |= (static_cast<uint64_t>(in.psoId) << 43)
            |  (static_cast<uint64_t>(in.materialId) << 27)
            |  (static_cast<uint64_t>(qDepth) << 11);
    } else {
        // 透明：远到近深度优先 -> PSO -> 材质
        uint32_t invDepth = 65535u - qDepth;
        key |= (static_cast<uint64_t>(invDepth) << 43)
            |  (static_cast<uint64_t>(in.psoId) << 27)
            |  (static_cast<uint64_t>(in.materialId) << 11);
    }
    return key;
}
```

位域从左到右按「先区分、后细分」排布：不透明段把 `psoId` 放在最高位，让相同的管线先聚到一起，状态切换才最少；透明段把深度放在最高位，哪怕打断状态聚合也要先保证混合顺序正确。两段共用同一个 64 位键，只是字段偏移不同，排序器不必分两条路径。

## 静态合批

把静态网格变换到统一空间并合并缓冲，可以减少缓冲绑定操作。实际绘制次数还取决于材质、可见性与引擎的批次组织。

静态合批可以提前把顶点变换到共同空间，减少运行时的小网格提交。代价是同一网格的多个摆放位置可能各存一份顶点。若整批只剩一个包围盒，拐过街角只看见一盏灯时，整排灯仍可能通过剔除。需要单独移动的对象应留在批次之外，材质和光照贴图也要满足合并条件。

## 动态合批

CPU 每帧把少量动态网格转换并合并。它只适合很小的网格和有限属性。

现代平台上，CPU 变换和拷贝成本可能高于节省的 Draw 开销。动态合批在不同 Unity 版本和 SRP 中的支持度与收益差异较大，需针对具体场景实测后再决定是否启用。

## SRP Batcher

Unity SRP Batcher 的重点是减少相同着色器 Variant 间材质常量设置和 CPU 状态准备。它把引擎内置数据和材质数据按稳定布局组织，让 Draw 间只更新必要内容。

它通常**保持原有 Draw Call 数量不变**。Profiler 中 Draw 数往往持平，但 CPU 渲染线程的状态准备时间下降。

材质着色器的 Constant 缓冲布局、兼容 Pass 和 Keyword 会影响是否进入 SRP Batcher。

在同一着色器变体下，不同材质可以复用管线状态。材质常量缓冲保留各自的参数，连续绘制切换到对应记录即可。切换关键字导致变体改变时，这段连续提交就会中断。

### 与 GPU Instancing 的取舍

如果网格不同，实例化的条件可能很难满足。先比较两种方案各自能省掉哪部分准备工作。

| | 减少的对象 | 前提 | 典型场景 |
|---|---|---|---|
| SRP Batcher | 材质常量与状态准备开销 | 相同着色器 Variant | 材质多样、网格各异的普通场景 |
| GPU Instancing | Draw Call | 相同网格与材质 | 同屏大量相同网格 |

同屏有大量相同网格时，GPU Instancing 能减少 Draw Call 数量，可能比只减少状态准备更有价值，结果由网格、实例、材质与设备计时决定。

在 Unity 6000.0 的自动 Renderer 路径中，兼容的对象可能优先使用 SRP Batcher。同一批路灯即使开启材质实例化，也可能仍然逐盏绘制。用 Frame Debugger 选中连续几盏灯，先看批次类型，再看每次绘制的实例数。

沿着静态网格、着色器兼容性和逐实例数据三个条件走一遍，找出哪条路径合并了绘制，哪条路径复用了材质状态。

```mermaid
flowchart TD
    Obj["待绘制渲染对象集合"]
    Static{"静态网格且允许合并顶点缓冲?"}
    SB["静态合批 (Static Batching)\n合并网格缓冲, 省去逐对象世界变换"]
    SRP{"着色器兼容 SRP Batcher\n且位于自动 Renderer 路径?"}
    SRPB["SRP Batcher\n保持 Draw 数, 降低 CPU 材质与状态准备开销"]
    Inst{"同屏大量相同网格与材质\n且具备逐实例数据?"}
    GPUC{"实例规模庞大且需省去 CPU 回读?"}
    Ind["GPU Culling + 间接绘制\n(Compute 剔除写入 Indirect Argument)"]
    InstDraw["GPU Instancing\n(单次 Draw 提交多实例, 按 SV_InstanceID 索引)"]
    Dyn{"极小动态网格且平台实测有效?"}
    DynB["动态合批 (Dynamic Batching)"]
    Single["独立 Draw Call\n(按 PSO / 材质与深度排序减少状态切换)"]

    Obj --> Static
    Static -->|"是"| SB
    Static -->|"否"| SRP
    SRP -->|"是 (自动路径优先)"| SRPB
    SRP -->|"否或使用显式实例化入口"| Inst
    Inst -->|"是"| GPUC
    GPUC -->|"是"| Ind
    GPUC -->|"否"| InstDraw
    Inst -->|"否"| Dyn
    Dyn -->|"是"| DynB
    Dyn -->|"否"| Single
```

*图 1　按网格、材质和可见性数据选择合批与实例化方案，实际路径由对应引擎版本和渲染配置决定。*

若要单独测实例化，可以用 `Graphics.RenderMeshInstanced` 显式提交相同的可见对象集合。显式绘制和间接绘制各有调度规则。比较时要把剔除、实例数据上传和 CPU 提交时间一起计入。

## GPU Instancing

多个对象共享网格和材质/着色器 Variant，只为每个实例提供不同数据。

- 变换。
- 颜色。
- 动画帧。
- LOD/可见性。
- 自定义属性。

CPU 可以用一次 Instanced Draw 提交多个实例，主要收益体现在减少 Draw Call 数量与 CPU-GPU 命令交互开销。GPU 侧仍会为每个实例独立执行顶点处理与片元着色，几何工作量通常随实例数增加，像素工作量还取决于覆盖面积与遮挡。

顶点着色器可以使用系统提供的实例ID 索引实例缓冲。下面的例子让一个网格共享顶点数据，只为每个实例读取一份变换和颜色。

*按实例编号读取变换矩阵和颜色（HLSL 片段）*

```hlsl
StructuredBuffer<float4x4> ObjectToWorld : register(t0);
StructuredBuffer<float4> InstanceColor : register(t1);

VSOutput VSMain(VSInput input, uint instanceID : SV_InstanceID)
{
    VSOutput output;
    float4 positionWS = mul(ObjectToWorld[instanceID],
                            float4(input.positionOS, 1.0));
    output.positionCS = mul(ViewProjection, positionWS);
    output.color = InstanceColor[instanceID];
    return output;
}
```

Draw 的 `startInstance`、缓冲中的基址和 `SV_InstanceID` 语义需要按 API 对齐。实例矩阵的行列主序也必须与 CPU 上传格式一致。

Filament 的 `filament/src/RenderPass.cpp` 在提交 `30c80ec479ab` 中给出一种具体做法。`RenderPass::instanceify` 扫描排好序的命令。`equivalent` 先排除蒙皮、变形等情况，再比较材质实例、几何句柄、索引起点和数量、光栅状态与着色器变体等字段。即使实例数为 1，混合实例化命令也被排除，因为它的 `index` 指向另一组槽位。

假设连续三条可合并命令的 `index` 为 9、2、7。`processor` 把这三个数依次存进 `instancedIndices`，再从场景的 `uboData` 按这个顺序拷出三份 `PerRenderableData`。若前一组已经占了 4 项，这组的起点就写 4，实例数写 3。第二个实例应读紧凑数组第 5 项，来源是场景第 2 项。少了两条绘制，仍要为三份数据付出收集和上传成本。这里的排除条件只描述这版自动合批实现。

## 实例数据成本

每实例完整 4x4 矩阵需要 64 字节。大量实例时可以保存位置、四元数、缩放，或使用压缩格式减少带宽，但会增加着色器解码。

实例属性应连续存储，避免每实例随机访问多个缓冲。

下面的代码演示以 32 字节紧凑 TRS 结构替代 64 字节 4x4 矩阵的实例数据布局与着色器解码（输入 `posOS` 为模型空间坐标，单位为米，`posScale.xyz` 为世界空间平移、`posScale.w` 为统一正缩放，`rotQuat` 为 `(x, y, z, w)` 旋转四元数并带零长度归一化保护）。

*定义紧凑实例布局与四元数旋转（HLSL 片段）*

```hlsl
struct CompactInstanceTRS
{
    float4 posScale; // xyz: 世界空间位置（米）, w: 统一正缩放系数
    float4 rotQuat;  // xyzw: 模型到世界旋转四元数
}; // 共 32 字节，连续存储以减少实例缓冲带宽

StructuredBuffer<CompactInstanceTRS> CompactInstances : register(t0);

float4 SafeNormalizeQuat(float4 q)
{
    float lenSq = dot(q, q);
    // 零长度四元数保护，避免异常实例数据产生 NaN
    return (lenSq > 1e-8) ? (q * rsqrt(lenSq)) : float4(0.0, 0.0, 0.0, 1.0);
}
```

从实例记录读取统一缩放、旋转和平移。顶点位置需要平移，方向向量只取旋转部分。

*将实例局部顶点变换到世界空间（HLSL 片段）*

```hlsl
float3 TransformPositionByTRS(float3 posOS, CompactInstanceTRS inst)
{
    float4 q = SafeNormalizeQuat(inst.rotQuat);
    float3 scaled = posOS * inst.posScale.w;
    float3 t = 2.0 * cross(q.xyz, scaled);
    float3 rotated = scaled + q.w * t + cross(q.xyz, t);
    return rotated + inst.posScale.xyz;
}

float3 TransformNormalByTRS(float3 normalOS, CompactInstanceTRS inst)
{
    float4 q = SafeNormalizeQuat(inst.rotQuat);
    float3 t = 2.0 * cross(q.xyz, normalOS);
    float3 n = normalOS + q.w * t + cross(q.xyz, t);
    return (dot(n, n) > 1e-8) ? normalize(n) : float3(0.0, 1.0, 0.0);
}
```

这里用到的四元数旋转公式 `v' = v + 2w(q.xyz × v) + 2(q.xyz × (q.xyz × v))`，好处是只需要三次叉乘、不构造矩阵；代价是统一缩放只能取一个标量（`posScale.w`），非均匀缩放无法用单向四元数表示，必须另存缩放并在着色器里先缩放再旋转。

## GPU 动画纹理

把每帧骨骼矩阵或变换烘焙到纹理/缓冲。每个实例保存动画 ID、时间和混合权重，顶点着色器采样骨骼数据完成蒙皮。

两段动画之间的过渡可以在蒙皮之前完成。

1. 分别采样动画 A/B 的骨骼变换。
2. 平移做 Lerp，旋转做 Nlerp/Slerp。
3. 重新组合变换后蒙皮。

直接线性混合矩阵可能破坏正交性并产生缩放。双采样也会增加纹理带宽和顶点成本。

## MaterialPropertyBlock

Unity MPB 可以为 Renderer 提供每对象参数而不克隆材质。它是否与 SRP Batcher、GPU Instancing 兼容取决于属性声明、管线和 Unity 版本。

评估 MPB 效果时，除确认未生成材质克隆外，还需在 Frame Debugger/Profiler 检查实际的 Batcher 归属与打断原因。

## 间接绘制

GPU Culling 后把可见实例数量和参数直接写入 Indirect Argument 缓冲，再由 GPU 发起 Draw，省去了 CPU 侧的可见列表回读与同步。

一片森林里有一千棵树，镜头只看见一百棵。直接发出一千实例的绘制，仍可能处理全部树木的顶点。可以先在 GPU 上做可见性和 LOD 判断，紧凑写出可见实例编号，用实际写入数量生成间接绘制参数。

从计算写入到绘制读取之间，需要同时同步实例列表和命令参数。这样数量留在 GPU 上，CPU 无须等待读回。多批次如何分配区间见 [[26_GPU驱动与虚拟几何/GPU-Driven Rendering|GPU-Driven Rendering]]。

下面的代码片段展示 GPU 视锥剔除并紧凑写入间接绘制参数的 Compute 阶段（输入包围球位于世界空间且半径单位为米，6 个视锥平面法线朝向视锥内部，调用前须在 CPU 或前置 Clear Pass 中将 `IndirectArgs[0].instanceCount` 归零，调用后须插入 `UAV -> IndirectArgument` 屏障）。

*绑定实例包围球、可见列表与间接绘制参数（HLSL 片段）*

```hlsl
struct InstanceBounds { float3 centerWS; float radius; };
struct DrawIndexedIndirectArgs {
    uint indexCountPerInstance;
    uint instanceCount;
    uint startIndexLocation;
    int  baseVertexLocation;
    uint startInstanceLocation;
};

cbuffer CullParams : register(b0) { float4 FrustumPlanes[6]; uint TotalInstances; };
StructuredBuffer<InstanceBounds>      AllBounds          : register(t0);
RWStructuredBuffer<uint>              VisibleInstanceIds : register(u0);
RWStructuredBuffer<DrawIndexedIndirectArgs> IndirectArgs : register(u1);
```

先将实例计数清零。每个通过六个视锥面测试的实例以原子加法取得唯一写入位置。

*剔除视锥外实例并紧凑写入可见编号（HLSL 片段）*

```hlsl
[numthreads(64, 1, 1)]
void CSCullAndCompact(uint3 tid : SV_DispatchThreadID)
{
    uint id = tid.x;
    if (id >= TotalInstances) return;
    InstanceBounds b = AllBounds[id];
    [unroll] for (uint p = 0; p < 6; ++p) {
        if (dot(FrustumPlanes[p].xyz, b.centerWS) + FrustumPlanes[p].w < -b.radius)
            return; // 位于视锥外侧，跳过该实例
    }
    uint slot = 0;
    InterlockedAdd(IndirectArgs[0].instanceCount, 1u, slot);
    VisibleInstanceIds[slot] = id;
}
```

`InterlockedAdd` 保证每个通过测试的实例拿到唯一槽位，但这也意味着 slot 顺序是不确定的。后续批次读取 `VisibleInstanceIds` 时不能假设它按场景顺序排列，也不能把第一个写入项当成「最近的实例」。要稳定排序，只能在剔除之后再加一趟分离式排序，或接受乱序并在片元阶段用深度排序。

## 合批中断条件

- 材质/着色器 Variant 不同。
- 渲染状态或 Pass 不同。
- 网格不同且方案要求相同网格。
- Lightmap、Probe、阴影状态不同。
- Per-object 数据没有放入兼容实例通道。
- 排序或透明顺序不能合并。
- 负缩放、特殊渲染层或 Renderer Feature 分开绘制。

此外还需核查实际命中的合批路径，Frame Debugger 会标明每个批次采用的策略。当对象进入 SRP Batcher 却未走 Instancing 时，根因往往在于内置优先级高于 Instancing，应先排查优先级规则再检查兼容性。

## 验证方法

- CPU Profiler 查看渲染线程、Batch 构建和提交时间。
- Frame Debugger 查看为什么一个对象没有进入目标 Batcher。
- RenderDoc 检查一次 Draw 的实例 Count。
- 分别统计 Draw、SetPass/PSO Switch、顶点和像素成本。
- 综合对比合批前后的内存占用、剔除粒度、Draw 数与 GPU 耗时。

## 相关主题

**接着读**　[[13_渲染架构/Pipeline State Object|管线状态对象]]　·　[[00_知识库说明/知识地图#绘制命令和状态切换|回到专题自测]]

**试一试**　一排 200 盏路灯，开启材质实例化后 Frame Debugger 里 Draw 数仍是 200。可能的原因有哪几个？你会先看哪一栏参数？

> [!question]- 展开看推理
> 最常见的是对象被自动路径上的 SRP Batcher 先接走了，实例化没有机会生效；其次是每盏灯的材质/关键字不同，变体不一致导致批次中断；还有可能是逐实例数据没走 Instance Data 通道（例如被 MPB 覆盖），使实例化条件不满足。Frame Debugger 里先看批次类型（Batch Type），再看单次绘制的实例数（Instances），最后看关键字和属性块。

- [[03_Shader编程/Shader Variant管理|Shader Variant管理]]
- [[09_动画系统/骨骼动画与蒙皮|骨骼动画与蒙皮]]
- [[26_GPU驱动与虚拟几何/GPU-Driven Rendering|GPU-Driven Rendering]]
- [[25_UI与文本/UI绘制|UI绘制]]、[[25_UI与文本/文字渲染|文字渲染]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]
- [[14_性能分析与优化/待机热点与跨线程归因|待机热点与跨线程归因]] 说明逐渲染项变体查询为何会在合批后继续发生。

## 参考资料

- [Unity 6000.0，GPU Instancing](https://docs.unity3d.com/6000.0/Documentation/Manual/GPUInstancing.html)　SRP Batcher 相容性与显式 Graphics.RenderMeshInstanced 路径。
- [Microsoft D3D12 Indirect Drawing](https://learn.microsoft.com/en-us/windows/win32/direct3d12/indirect-drawing)　间接绘制参数缓冲的结构与使用前提。
- [从零开始的 GPU Driven 管线——GPU Culling篇](https://zhuanlan.zhihu.com/p/2047974403409983425)　GPU 剔除与紧凑写入实例列表的完整实现思路。
- [剖析虚幻渲染体系（11）- RDG](https://zhuanlan.zhihu.com/p/101149903)　实例化与批次组织在引擎渲染图层的对应位置。
