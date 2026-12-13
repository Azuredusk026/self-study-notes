# Draw Call与合批

Frame Debugger 中的绘制次数减少，GPU 耗时却没变。合批能减少 CPU 提交工作，顶点处理和像素覆盖仍取决于画面里实际绘制的几何。

例如 8 个物体共享一份含 100 个顶点的网格。每个物体独立提交一次需要 8 次绘制，实例化可以把它们放进 1 次绘制。
在每个实例都可见、每个顶点处理一次的假设下，两条路径都要处理 800 个顶点。排查收益时应分开计量 CPU 提交和 GPU 着色。

## 绘制状态

CPU 需要确定：

- 管线状态；
- 顶点/索引缓冲；
- Descriptor/Resource；
- Constant 和实例数据；
- Draw 参数。

GPU 执行后，还要处理顶点、光栅化、像素着色器、深度和混合。减少 Draw 只解决其中一部分成本。

## 状态切换成本

### 状态复用与排序

连续 Draw 如果共享着色器、材质状态和资源布局，CPU 和 GPU 更容易复用状态。频繁切换管线、渲染目标、Descriptor 和纹理会增加验证、缓存失效或管线空泡。

渲染排序经常同时考虑：

- 不透明物体从前向后，提高 Early-Z；
- 按管线/材质分组，减少状态切换；
- 透明物体从后向前，保证混合近似正确。

这些目标可能冲突，需要按场景权衡。

### 排序键的字段分配

下面的最小参考实现演示 64 位渲染排序键的位域打包（输入 `viewDepthNorm` 为归一化线性视图深度 $[0, 1]$，`psoId` 与 `materialId` 为 16 位索引；不透明物体优先按 PSO 与材质聚合后再由近到远排序，透明物体优先由远到近排序以保障混合顺序）：

```cpp
// @title: 定义绘制排序字段并编码公共高位 | C++ 机制片段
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

```cpp
// @title: 按表面类型打包材质与深度排序键 | C++ 机制片段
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

## 静态合批

把静态网格变换到统一空间并合并缓冲，可以减少缓冲绑定操作。实际绘制次数还取决于材质、可见性与引擎的批次组织。

优点：

- 运行时省去逐对象的顶点世界变换计算；
- 可以减少小网格 Draw。

代价：

- 合并后的顶点会复制，增加内存；
- 大合并网格可能降低剔除粒度；
- 不能单独移动；
- Lightmap、材质和平台限制影响能否合并。

## 动态合批

CPU 每帧把少量动态网格转换并合并。它只适合很小的网格和有限属性。

现代平台上，CPU 变换和拷贝成本可能高于节省的 Draw 开销。动态合批在不同 Unity 版本和 SRP 中的支持度与收益差异较大，需针对具体场景实测后再决定是否启用。

## SRP Batcher

Unity SRP Batcher 的重点是减少相同着色器 Variant 间材质常量设置和 CPU 状态准备。它把引擎内置数据和材质数据按稳定布局组织，让 Draw 间只更新必要内容。

它通常**保持原有 Draw Call 数量不变**。Profiler 中 Draw 数往往持平，但 CPU 渲染线程的状态准备时间下降。

材质着色器的 Constant 缓冲布局、兼容 Pass 和 Keyword 会影响是否进入 SRP Batcher。

它的前提是**相同着色器 Variant**（跨材质兼容）。同一着色器的不同材质可以进入同一批：材质数据被组织成稳定布局的常量缓冲，切换材质时只需更新绑定偏移，省去整套渲染状态的重复设置。

### 与 GPU Instancing 的取舍

两者优化的是不同环节，因此存在选择问题：

| | 减少的对象 | 前提 | 典型场景 |
|---|---|---|---|
| SRP Batcher | 材质常量与状态准备开销 | 相同着色器 Variant | 材质多样、网格各异的普通场景 |
| GPU Instancing | Draw Call | 相同网格与材质 | 同屏大量相同网格 |

同屏有大量相同网格时，GPU Instancing 能减少 Draw Call 数量，可能比只减少状态准备更有价值，结果由网格、实例、材质与设备计时决定。

关键在于两者**不能同时作用于同一对象**，且在特定Unity/SRP版本与Renderer路径中存在优先关系，示意为：

在这里讨论的渲染路径下，先检查 SRP Batcher 的适用条件，再检查 GPU Instancing，最后检查动态合批。

在上述自动选择路径中，即使有几千个相同网格，兼容的 Renderer 也可能优先进入 SRP Batcher。若要测试该路径下的实例化，可让目标着色器退出 SRP Batcher 的兼容范围，再复查实际绘制命令。

测试时，在 Frame Debugger 中选中连续的重复物体，核对它们各自的绘制类型与实例数。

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

*Fig. 01 · 流程图：按网格、材质和可见性数据选择合批与实例化方案，实际路径由对应引擎版本和渲染配置决定。*

可先检查目标 URP 版本中所用着色器的 SRP Batcher 兼容状态，再比较 CPU 提交时间。大量同网格、同材质对象适合评估实例化，但最终选择取决于可见实例数、材质变体、剔除粒度和数据上传成本。

本节自动 Renderer 路径的优先关系以 Unity 6000.0 的 GPU Instancing 文档为范围。显式 `Graphics.RenderMeshInstanced`、间接绘制及其他批渲染入口各自遵循独立的调度规则，需与自动 Renderer 路径的优先关系分别评估。验证时保留实际调用入口、渲染管线与着色器兼容原因，再解释 Draw 数量。

## GPU Instancing

多个对象共享网格和材质/着色器 Variant，只为每个实例提供不同数据：

- 变换；
- 颜色；
- 动画帧；
- LOD/可见性；
- 自定义属性。

CPU 可以用一次 Instanced Draw 提交多个实例，主要收益体现在减少 Draw Call 数量与 CPU-GPU 命令交互开销。GPU 侧仍会为每个实例独立执行顶点处理与片元着色，几何与像素计算量保持与实例数成正比。

顶点着色器可以使用系统提供的实例ID 索引实例缓冲。下面的例子让一个网格共享顶点数据，只为每个实例读取一份变换和颜色：

```hlsl
// @title: 按实例编号读取变换矩阵和颜色 | HLSL 机制片段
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

## 实例数据成本

每实例完整 4x4 矩阵需要 64 字节。大量实例时可以保存位置、四元数、缩放，或使用压缩格式减少带宽，但会增加着色器解码。

实例属性应连续存储，避免每实例随机访问多个缓冲。

下面的机制片段演示以 32 字节紧凑 TRS 结构替代 64 字节 4x4 矩阵的实例数据布局与着色器解码（输入 `posOS` 为模型空间坐标，单位为米；`posScale.xyz` 为世界空间平移、`posScale.w` 为统一正缩放，`rotQuat` 为 `(x, y, z, w)` 旋转四元数并带零长度归一化保护）：

```hlsl
// @title: 定义紧凑实例布局与四元数旋转 | HLSL 机制片段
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

```hlsl
// @title: 将实例局部顶点变换到世界空间 | HLSL 机制片段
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

## GPU 动画纹理

把每帧骨骼矩阵或变换烘焙到纹理/缓冲。每个实例保存动画 ID、时间和混合权重，顶点着色器采样骨骼数据完成蒙皮。

动画混合可以：

1. 分别采样动画 A/B 的骨骼变换；
2. 平移做 Lerp，旋转做 Nlerp/Slerp；
3. 重新组合变换后蒙皮。

直接线性混合矩阵可能破坏正交性并产生缩放。双采样也会增加纹理带宽和顶点成本。

## MaterialPropertyBlock

Unity MPB 可以为 Renderer 提供每对象参数而不克隆材质。它是否与 SRP Batcher、GPU Instancing 兼容取决于属性声明、管线和 Unity 版本。

评估 MPB 效果时，除确认未生成材质克隆外，还需在 Frame Debugger/Profiler 检查实际的 Batcher 归属与打断原因。

## 间接绘制

GPU Culling 后把可见实例数量和参数直接写入 Indirect Argument 缓冲，再由 GPU 发起 Draw，省去了 CPU 侧的可见列表回读与同步。

这能进一步减少大量实例的 CPU 工作，但需要：

- GPU 可见性和 LOD；
- Prefix Sum/Compaction；
- Indirect Argument；
- 资源屏障；
- 避免读回同步。

以1000棵相同网格的树为例，每棵100个顶点，合为一次1000实例Draw后，理想情况下顶点工作仍约为10万次，减少的是命令与状态准备。若把整片森林作为一个无法细分剔除的批次，只有100棵可见时仍可能处理更多隐藏实例；实例化需配合可见性剔除列表使用，Draw 数量从 1000 降至 1 仅代表提交次数下降，GPU 顶点与片元工作量仍取决于实际提交的实例总数。

下面的机制片段展示 GPU 视锥剔除并紧凑写入间接绘制参数的 Compute 阶段（输入包围球位于世界空间且半径单位为米，6 个视锥平面法线朝向视锥内部；调用前须在 CPU 或前置 Clear Pass 中将 `IndirectArgs[0].instanceCount` 归零，调用后须插入 `UAV -> IndirectArgument` 屏障）：

```hlsl
// @title: 绑定实例包围球、可见列表与间接绘制参数 | HLSL 机制片段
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

```hlsl
// @title: 剔除视锥外实例并紧凑写入可见编号 | HLSL 机制片段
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

## 合批中断条件

- 材质/着色器 Variant 不同；
- 渲染状态或 Pass 不同；
- 网格不同且方案要求相同网格；
- Lightmap、Probe、阴影状态不同；
- Per-object 数据没有放入兼容实例通道；
- 排序或透明顺序不能合并；
- 负缩放、特殊渲染层或 Renderer Feature 分开绘制。

此外还需核查实际命中的合批路径：Frame Debugger 会标明每个批次采用的策略；当对象进入 SRP Batcher 却未走 Instancing 时，根因往往在于内置优先级高于 Instancing，应先排查优先级规则再检查兼容性。

## 验证方法

- CPU Profiler 查看渲染线程、Batch 构建和提交时间。
- Frame Debugger 查看为什么一个对象没有进入目标 Batcher。
- RenderDoc 检查一次 Draw 的实例 Count。
- 分别统计 Draw、SetPass/PSO Switch、顶点和像素成本。
- 综合对比合批前后的内存占用、剔除粒度、Draw 数与 GPU 耗时。

## 相关主题

- [[03_Shader编程/Shader Variant管理]]
- [[09_动画系统/骨骼动画与蒙皮]]
- [[26_GPU驱动与虚拟几何/GPU-Driven Rendering]]
- [[25_UI与文本/UI绘制]]、[[25_UI与文本/文字渲染]]
- [[14_性能分析与优化/帧瓶颈诊断]]

示例与验证范围：代码按文中前提解释机制，完整类型、资源和项目状态需由接入工程补齐。完整目标引擎运行与GPU性能为UNVERIFIED；正文给出的机制与实际实验范围分别记录。

## 参考资料

- [Unity 6000.0：GPU Instancing](https://docs.unity3d.com/6000.0/Documentation/Manual/GPUInstancing.html)：SRP Batcher 相容性与显式 Graphics.RenderMeshInstanced 路径。
