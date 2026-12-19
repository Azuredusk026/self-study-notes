# Unreal自定义Mesh Pass

*[[00_知识库说明/知识地图#在引擎中加入效果|在引擎中加入效果专题]]　·　入门读 [[22_渲染引擎实现/引擎渲染扩展导读|引擎渲染扩展导读]]*

要给选中的角色画轮廓，后处理需要一张能把角色从场景中分出来的**遮罩**。若 Custom Depth 和 Stencil 已经能表达选择条件，就可以直接读取它们。若还要按材质挑选网格、采用不同的深度规则或单独写一张纹理，才需要考虑独立的 Mesh Pass。UE5 的常规网格路径之所以能扛住成千上万个批次，靠的是把"描述几何"和"消费几何"拆成两层，而这个拆分一旦理解，缺头发、PC 与真机表现不同、选中的对象画不出来，这些现象都能对上具体位置。

为后文描述一致，先把对象链路上四个角色固定下来：**场景代理**（`FPrimitiveSceneProxy`）是组件在渲染线程的镜像快照；**网格批次**（`FMeshBatch`）是它与处理器之间的中间描述；**全部绘制命令**（`FMeshDrawCommand`）是无状态、可排序可缓存的产物；**处理器**（`FMeshPassProcessor`）负责把批次翻译成命令。下面很多坑都落在"这四个角色各管什么、谁该被缓存"上。

在 [[22_渲染引擎实现/Unreal渲染帧组织|Unreal渲染帧组织]] 中，场景代理向渲染器提供网格批次。**Mesh Pass** 从这些批次里挑出要画的部分，为它们选择着色器和状态，生成绘制命令。如果遮罩缺了角色的头发，先看代理有没有提供这批几何，再查处理器是否接受它的材质。

顺着实现往下推，会让一个遮罩 Pass 白写或画错的四个关节是：

1. **筛选条件写宽写窄都是错**：甲乙丙三个批次里，只有甲该出命令；筛选放宽会引入无关对象，收紧则效果缺失。
2. **顶点属性契约错位**：位置、法线各三个浮点、UV 两个浮点，共 32 字节；法线偏移写成 16，绑定仍合法但光照全错。
3. **两条顶点通路要都覆盖**：平台支持 `MANUAL_VERTEX_FETCH` 时顶点从 SRV 主动拉取，否则走固定 Input Assembler，只修一条就会出现"部分平台正常、另一些平台数据全零"。
4. **命令缓存与选择状态不同步**：第 2 帧选择反转，两个对象的几何和材质都没变，沿用上一帧筛过的命令就再也画不出乙。

下面沿 UE 5.4 的常规网格绘制路径追踪一次遮罩绘制。代码展示数据如何传递，处理器签名、Vertex Factory 字段和调度位置取决于项目所用源码。

## 组件与绘制命令

从组件出发，观察可变状态何时交给渲染线程、网格批次何时被处理器转成绘制命令。

```mermaid
flowchart TD
    M1["UPrimitiveComponent\n(游戏线程，可变状态)"] --> M2["FPrimitiveSceneProxy\n(渲染侧表示)"]
    M2 --> M3["FMeshBatch\n(解耦 Pass 与 Proxy 的中间描述)"]
    M3 --> M4["FMeshDrawCommand\n(无状态，可排序、缓存、合并)"]
    M4 --> M5["RHICommandList\n(图形 API 命令)"]
```

*图 1　组件经场景代理提供网格批次，处理器为匹配的批次生成可提交的绘制命令。*

### FPrimitiveSceneProxy

Proxy 是组件在渲染线程的镜像。游戏线程随时改变组件属性，渲染线程需要一份稳定快照，Proxy 承担这个职责。

它通过两个回调向渲染器提交几何，`DrawStaticElements` 用于静态、可长期缓存的网格。`GetDynamicMeshElements` 用于每帧重新收集的动态网格。

场景渲染器先做可见性剔除，再调用 `GatherDynamicMeshElements` 遍历可见 Proxy。各 Proxy 子类在 `GetDynamicMeshElements` 中构造 `FMeshBatch` 并投递给 `FMeshElementCollector`。收集器保存这次收集所需的临时网格，具体分配和并行任务归属以项目源码为准。

### FMeshBatch

`FMeshBatch` 的存在意义是**解耦 Pass 与 Proxy**。Proxy 专注描述几何与材质内容，Pass 专注消费统一的 MeshBatch 接口，两者通过中间描述彻底解耦，同一 Pass 可统一处理静态网格、骨骼网格与程序化组件。

一个 MeshBatch 持有一组 `FMeshBatchElement`（通常只用一个），它们共享同一材质与同一 Vertex Factory。Element 保存单次绘制所需的 Index Buffer、图元数量与逐实例的 Shader 参数。

### FMeshDrawCommand

`FMeshDrawCommand` 保存绘制所需的着色器、资源绑定和绘制参数。渲染器可以在满足通道顺序的前提下排序，对状态和绑定兼容的命令尝试合并。跨帧缓存还要求被引用的资源持续有效。若换掉了顶点缓冲，引用旧缓冲的命令也要更新。

`FSceneRenderer` 通过 `SetupMeshPass` 为每个 Pass 创建 `FMeshPassProcessor`，由它把 MeshBatch 转换为 MeshDrawCommand。转换在 `FMeshDrawCommandPassSetupTask` 中并行完成，最后由 `SubmitMeshDrawCommands` 翻译为 RHI 命令。

Pass 类型在 `MeshPassProcessor.h` 的 `EMeshPass` 枚举中集中声明。枚举用于标识通道类型。类型注册、处理器创建与渲染器执行调度需要分别核对。实际运行时顺序取决于渲染器中的显式调度，与枚举声明顺序相互独立。

### 排序键

MeshDrawCommand 使用对应通道的排序键组织绘制。具体位字段与优先级随通道和引擎版本变化，应核对 `FMeshDrawCommandSortKey` 和处理器生成逻辑。各通道的排序字段优先级独立定义，需分别查阅对应处理器的生成逻辑。

高位字段决定粗粒度顺序，低位字段可让状态相近的命令彼此相邻。排序使状态相近的命令相邻排列，实际合并仍取决于 Shader 绑定、绘制参数与实例化条件是否兼容。半透明 Pass 的排序键需要把深度编码进去，因为混合结果依赖顺序。

排序键设计直接影响合批效率。相同材质的物体在场景中散布时，按状态排序可以减少状态切换，收益由实际命令序列确认。但对半透明而言，正确顺序优先于合批。

## Vertex Factory

Vertex Factory 把网格的顶点存储方式交给着色器，让材质能取得它需要的位置、法线和纹理坐标。

静态网格、骨骼网格、GPU 蒙皮、实例化静态网格、地形和粒子的顶点数据组织方式完全不同，但都要能配合同一批材质。Vertex Factory 就是这个适配层，材质定义“表面长什么样”，Vertex Factory 定义“顶点从哪来”，两者的组合决定实际编译哪些 Shader 变体。

这个笛卡尔积是 Unreal Shader 数量庞大的根源之一，也是 `ShouldCompilePermutation` 存在的原因。它逐一过滤掉无意义的组合。

### 三套顶点流

`FVertexFactory` 为不同 Pass 准备了不同精简程度的顶点声明。

- 完整流提供位置、切线、纹理坐标和颜色等属性。
- `PositionOnly` 只提供位置，适合仅依赖位置的深度绘制。
- `PositionAndNormal` 同时提供位置和法线，供需要法线的深度通道使用。

不透明且没有位移的深度绘制可以使用仅位置流。Masked 材质还要 UV 和 Alpha 测试，世界位置偏移也需要对应输入，处理器应按材质与 Vertex Factory 能力选择精简流。这是引擎层面对深度 Pass 的针对性优化。

### 顶点属性契约

顶点声明把缓冲中的字节解释为位置、法线和UV。每个元素必须同时给出缓冲流、字节偏移、步长、格式与Shader属性槽位。`FLocalVertexFactory`的具体槽位由该版本的`.ush`输入与C++声明共同约定。自定义工厂按相同规则建立自己的输入。

以一条交错顶点流为例，位置和法线各占三个 32 位浮点数，UV 占两个。流 0 的步长为 32 字节。属性 0 从偏移 0 读取位置，属性 1 从偏移 12 读取法线，属性 2 从偏移 24 读取 UV。若第三个属性仍从 12 开始，贴图就会随法线变化。

该示例展示一份自定义顶点流布局（实际 `FLocalVertexFactory` 的槽位以对应引擎版本声明为准）。若把法线偏移写成16，Shader会把法线后两项和UV第一项拼成一个向量。资源绑定本身仍合法，模型却会出现错误光照。用纯轴向法线和规则UV网格输入，检查顶点输入及顶点Shader输出，能够直接定位字节解释错误。

下方 UE5.4 风格 C++ 代码片段对应上述 32 字节交错顶点流，输入流 0 的 `FVertexBuffer`，通过编译期结构体大小与偏移校验构造 `FVertexDeclarationElementList`，保障字节布局与着色器槽位一致。

*由交错顶点布局构造顶点属性声明（C++ 片段）*

```cpp
// @title: 32 字节交错顶点声明 | 编译期断言和运行时声明用同一份常量
struct FCustomInterleavedVertex
{
    FVector3f Position; // offset 0,  attribute 0
    FVector3f Normal;   // offset 12, attribute 1
    FVector2f UV;       // offset 24, attribute 2
};
static_assert(sizeof(FCustomInterleavedVertex) == 32, "Vertex stride must stay 32 bytes");
static_assert(offsetof(FCustomInterleavedVertex, Normal) == 12, "Normal offset mismatch");

void FCustomVertexFactory::InitRHI(FRHICommandListBase& RHICmdList)
{
    FVertexDeclarationElementList Elements;
    constexpr uint16 Stride = sizeof(FCustomInterleavedVertex);
    Elements.Add(AccessStreamComponent(
        FVertexStreamComponent(VertexBuffer, offsetof(FCustomInterleavedVertex, Position), Stride, VET_Float3), 0));
    Elements.Add(AccessStreamComponent(
        FVertexStreamComponent(VertexBuffer, offsetof(FCustomInterleavedVertex, Normal),   Stride, VET_Float3), 1));
    Elements.Add(AccessStreamComponent(
        FVertexStreamComponent(VertexBuffer, offsetof(FCustomInterleavedVertex, UV),       Stride, VET_Float2), 2));
    InitDeclaration(Elements);
}
```

### 初始化与引用寿命

Vertex Factory创建声明之前，缓冲和数据描述必须已经建立。初始化读取尚未填充的描述，会生成空绑定。缓存绘制命令引用的缓冲如果提前释放，则会在后续帧使用失效资源。建立、更新、注销和释放都要落在目标版本允许的渲染线程或命令入口。

更新常量缓冲中的内容可以保留原绑定。替换缓冲对象或材质Shader会改变缓存命令引用的对象，必须触发相应缓存失效。判断“只改一个参数”是否安全，要看参数改变的是已绑定内存的值，还是绑定对象本身。

### Manual Vertex Fetch

平台支持时，Vertex Factory 会定义 `MANUAL_VERTEX_FETCH`，顶点数据直接通过 SRV 由 Shader 主动拉取，绕开固定的 Input Assembler 阶段。这能支持GPU根据索引随机读取顶点。是否采用它由Vertex Factory和平台路径决定。

由此产生了两条数据通路，扩展 Vertex Factory 时两条都要覆盖，否则会出现“在部分平台正常、另一些平台数据全零”的现象。

下方 HLSL（UE `.ush` 风格）代码片段以对象空间顶点流或 `VertexId` 为输入，演示 `MANUAL_VERTEX_FETCH` 开关控制下 SRV 主动拉取与固定 Input Assembler 双通路的统一解码。

*统一解码主动读取和固定输入的顶点属性（HLSL 片段）*

```hlsl
// @title: 双通路顶点解码 | 手动取顶点与固定输入走同一份解码逻辑
struct FCustomVFInput
{
    float3 Position : ATTRIBUTE0;
#if MANUAL_VERTEX_FETCH
    uint VertexId : SV_VertexID;
#else
    float3 Normal : ATTRIBUTE1;
    float2 UV     : ATTRIBUTE2;
#endif
};

void DecodeCustomVertex(FCustomVFInput Input, out float3 OutLocalPos, out float3 OutNormal, out float2 OutUV)
{
#if MANUAL_VERTEX_FETCH
    uint base = Input.VertexId * 3u;
    OutLocalPos = float3(VertexFetch_PosSRV[base], VertexFetch_PosSRV[base + 1u], VertexFetch_PosSRV[base + 2u]);
    float3 rawN = VertexFetch_NormalSRV[Input.VertexId].xyz;
    OutUV       = VertexFetch_UVSRV[Input.VertexId].xy;
#else
    OutLocalPos = Input.Position;
    float3 rawN = Input.Normal;
    OutUV       = Input.UV;
#endif
    OutNormal = rawN * rsqrt(max(dot(rawN, rawN), 1e-8)); // 零法线保护，避免 NaN 传播
}
```

## 材质数据与附件边界

独立Mesh Pass可以把选中对象的遮罩写入单独纹理，后续全屏通道再消费它。这种需求只涉及本通道的输出格式。若数据需要参与已有延迟光照，就要检查GBuffer编解码和所有消费者，问题的维护范围会扩大到材质系统。

以1920×1080、单采样RGBA8附件为例，逻辑存储量为`1920×1080×4 = 8,294,400`字节，约7.91 MiB。实际分配还受对齐、压缩、分块与别名影响。读写带宽需结合写入、后续读取和片上驻留情况，在目标后端捕获中实测评估。多增加一个附件，会影响写入、后续读取与可能的片上驻留，需结合目标后端捕获验证。

Shading Model ID的位宽属于具体材质路径的编码约定。扩展前逐项查明写入格式、字段掩码、相邻位偏移、解码分支和平台消费者，再用ID往返测试确认。UE5不同版本、传统GBuffer与Substrate使用的表示存在差异。新 ID 能否正确传输需通过全链路编码与解码往返测试确认。布局的通用机制见[[13_渲染架构/GBuffer布局|GBuffer布局]]。

## 自定义 Mesh Pass

当现有通道无法同时满足对象筛选、专属缓冲写入和渲染状态要求时，可以新增独立的 Mesh Pass。

接入时先注册通道类型与处理器创建函数，再由 `FMeshPassProcessor` 筛选 MeshBatch，并选择 Shader 和渲染状态。场景渲染器显式调度通道，资源消费者和同步决定合法位置。枚举注册与实际执行顺序是两项工作。

处理器的筛选逻辑通常基于材质的 Shading Model、Blend Mode 或 Primitive 上的自定义标记。筛选条件写得过宽会让无关对象进入 Pass 造成浪费，过窄则效果缺失。

### 从选中标记到遮罩绘制

以“只画不透明选中对象到遮罩”为例，处理器先读取项目持有的选择标志，再检查材质混合模式。通过筛选的MeshBatch才进入Shader选择，Shader再与该批次的Vertex Factory配对。以下伪代码展开决策。`BuildMeshDrawCommands`对应UE处理器接口，参数细节由目标版本提供。

*按网格批次选择着色器和绘制状态（伪代码）*

```text
// @title: 处理器筛选决策 | 选择标志 → 混合模式 → 着色器配对 → 绘制状态
AddMeshBatch(batch, primitive):
    if primitive.selectionFlag == false: return
    if batch.material.blendMode != Opaque: return
    shaderPair = permutation[batch.vertexFactoryType, MaskPass]
    if shaderPair missing: report material/factory/platform; return
    state = {depthTest: sceneDepthConvention, depthWrite: false,
             blend: replace, rasterCull: materialCullMode}
    bindings = {view: currentView, geometry: batch.buffers,
                primitive: primitive.uniforms}
    BuildMeshDrawCommands(batch, shaderPair, state, bindings)
```

设输入为三个批次，甲是选中不透明网格，乙是不透明未选中网格，丙是选中透明网格。筛选后只有甲产生命令，乙在选择标志处退出，丙在混合模式处退出。若甲仍未显示，就沿Shader配对、顶点输入、深度测试和输出消费者继续查。此时增加筛选范围只会引入无关对象。

下方 UE5.4 风格 C++ 代码片段对应上述筛选路径，输入为渲染侧 `FMeshBatch`、`FPrimitiveSceneProxy` 与已配置深度/混合状态的 `PassDrawRenderState`，演示在 `FMeshPassProcessor::AddMeshBatch` 中按选中标志与混合模式过滤、配对 Vertex Factory 着色器并构建 `FMeshDrawCommand`。

*过滤选中网格并匹配着色器组合（C++ 片段）*

```cpp
// @title: 处理器筛选入口 | 未选中与半透明各自在这里退出
void FSelectionMaskMeshProcessor::AddMeshBatch(
    const FMeshBatch& RESTRICT MeshBatch,
    uint64 BatchElementMask,
    const FPrimitiveSceneProxy* RESTRICT PrimitiveSceneProxy,
    int32 StaticMeshId)
{
    if (!PrimitiveSceneProxy || !PrimitiveSceneProxy->IsSelected())
        return; // 乙（未选中）在此退出

    const FMaterialRenderProxy* FallbackProxy = nullptr;
    const FMaterial& Material = MeshBatch.MaterialRenderProxy->GetMaterialWithFallback(
        FeatureLevel, FallbackProxy);
    if (Material.GetBlendMode() != BLEND_Opaque)
        return; // 丙（半透明）在此退出

    TMeshProcessorShaders<FSelectionMaskVS, FSelectionMaskPS> PassShaders;
    if (!TryGetSelectionMaskShaders(Material, MeshBatch.VertexFactory->GetType(), PassShaders))
        return;
```

通过筛选的批次仍需使用与场景深度一致的测试规则。补齐材质参数和排序键后，处理器才能生成绘制命令。

*设置只读深度测试并构建遮罩绘制命令（C++ 片段）*

```cpp
// @title: 只读深度 + 构建命令 | 深度规则必须与场景约定一致
    FMeshPassProcessorRenderState DrawState(PassDrawRenderState);
    DrawState.SetDepthStencilState(
        TStaticDepthStencilState<false, CF_DepthNearOrEqual>::GetRHI()); // 只读场景深度，遵循引擎深度约定

    FMeshMaterialShaderElementData ShaderElementData;
    ShaderElementData.InitializeMeshMaterialData(ViewIfDynamicMeshCommand, PrimitiveSceneProxy,
                                                 MeshBatch, StaticMeshId, false);
    const FMeshDrawCommandSortKey SortKey = CalculateMeshStaticSortKey(
        PassShaders.VertexShader, PassShaders.PixelShader);

    BuildMeshDrawCommands(MeshBatch, BatchElementMask, PrimitiveSceneProxy,
                          *MeshBatch.MaterialRenderProxy, Material, DrawState,
                          PassShaders, FM_Solid, CM_CW, SortKey,
                          EMeshPassFeatures::Default, ShaderElementData);
}
```

通道绑定的遮罩必须先清零，否则未覆盖像素可能保留其他内容。使用场景深度测试得到可见部分遮罩。要显示被遮挡对象，则另定义深度规则。排查对象缺失时应按目标视觉语义核对深度规则，避免用关闭深度测试掩盖配置错误。

缓存命令还要求`selectionFlag`变化能触发重建，或把选择信息放在可更新的实例数据并在Shader中处理。前者增加CPU重建，后者可能提交最终不产生有效像素的网格。固定同一选中集合比较处理器输入数、命令数与实际Draw，才能量化两者成本。

对静态网格还要问一次选择条件在哪个时刻求值。假设第 1 帧甲被选中、乙未选中，构建命令时只留下甲。第 2 帧选择反转，两个对象的几何和材质都没变。若沿用原先筛过的命令，乙根本没有可提交的命令，即使给它上传新的选择标记也画不出来。

可以在选择变化时让受影响的缓存失效，或事先为两者建立候选命令，逐视图决定提交哪条。前者把开销集中在选择变化时，后者增加常驻命令和每帧筛选。片段中的 `IsSelected()` 只表示代理提供的选择状态，项目中的玩法选择还需明确数据来源和更新路径。检查时固定相机，只交换甲乙的选择，先看提交集合，再看遮罩。

### 与 RDG 的配合

新 Pass 的资源应当通过 Render Dependency Graph 声明。RDG 依据声明的读写关系自动插入 Barrier、管理 Transient 资源、剔除无人消费的 Pass。

跨帧资源可以由外部所有者创建，再通过RDG的注册入口导入。图在声明的使用范围内追踪访问和转换，外部所有者负责图外寿命。导入资源通常不能像图内临时资源一样自由缩短分配寿命。真正需要避免的是未向图声明的读写，以及绕过图状态追踪的手工屏障，前者会让依赖和剔除失真，后者可能与图生成的转换冲突。接入通道时，先确认资源的所有者、导入方式与最终访问状态。

没有可观察输出或外部副作用的通道可以被 RDG 剔除。记录代码已经运行，执行回调却可能被省略。捕获中找不到通道时，检查后续消费者、外部资源及导出声明。

下方 UE5.4 风格 C++ 参考实现以 `FRDGBuilder`、视图区域与只读场景深度 `SceneDepthTexture` 为输入，演示遮罩临时纹理声明、清空与深度只读绑定以及返回 `FRDGTextureRef` 供下游消费的 RDG 接入结构。

*为选中遮罩创建图内颜色附件（C++ 片段）*

```cpp
// @title: 遮罩附件声明 | R8 目标 + 可着色读取
BEGIN_SHADER_PARAMETER_STRUCT(FSelectionMaskPassParameters, )
    SHADER_PARAMETER_STRUCT_REF(FViewUniformShaderParameters, View)
    SHADER_PARAMETER_RDG_UNIFORM_BUFFER(FSceneUniformParameters, Scene)
    RENDER_TARGET_BINDING_SLOTS()
END_SHADER_PARAMETER_STRUCT()

FRDGTextureRef AddSelectionMaskPass(FRDGBuilder& GraphBuilder, const FViewInfo& View,
                                    FRDGTextureRef SceneDepthTexture, const FIntPoint& Extent)
{
    FRDGTextureDesc MaskDesc = FRDGTextureDesc::Create2D(
        Extent, PF_R8, FClearValueBinding::Black, TexCreate_RenderTargetable | TexCreate_ShaderResource);
    FRDGTextureRef MaskTexture = GraphBuilder.CreateTexture(MaskDesc, TEXT("SelectionMask"));
```

将遮罩设为清空后写入的颜色目标，同时保留场景深度供只读测试。下游通道通过返回的纹理句柄读取遮罩。

*绑定场景深度并注册遮罩光栅通道（C++ 片段）*

```cpp
// @title: 光栅通道注册 | 深度只读，返回句柄交下游消费
    auto* Params = GraphBuilder.AllocParameters<FSelectionMaskPassParameters>();
    Params->View = View.ViewUniformBuffer;
    Params->RenderTargets[0] = FRenderTargetBinding(MaskTexture, ERenderTargetLoadAction::EClear);
    Params->RenderTargets.DepthStencil = FDepthStencilBinding(
        SceneDepthTexture, ERenderTargetLoadAction::ELoad, ERenderTargetLoadAction::ENoAction,
        FExclusiveDepthStencil::DepthRead_StencilNop);

    GraphBuilder.AddPass(
        RDG_EVENT_NAME("SelectionMaskPass"), Params, ERDGPassFlags::Raster,
        [&View](FRHICommandList& RHICmdList) {
            RHICmdList.SetViewport(View.ViewRect.Min.X, View.ViewRect.Min.Y, 0.0f,
                                   View.ViewRect.Max.X, View.ViewRect.Max.Y, 1.0f);
            View.ParallelMeshDrawCommandPasses[EMeshPass::SelectionMask].DispatchDraw(nullptr, RHICmdList);
        });
    return MaskTexture; // 交由后续全屏合成 Pass 声明读取，使图编译期保留该通道
}
```

## 实现层次的选择

| 层次 | 能参与 | 升级成本 | 适用 |
|---|---|---|---|
| 材质 / Unlit | 自身着色 | 受材质接口变化影响 | 原型、局部风格化 |
| Post Process Material | 屏幕空间后处理 | 低 | 描边、屏幕效果 |
| Custom Depth / Stencil | 对象分类与遮罩 | 低 | 选中高亮、遮挡显示 |
| 扩展 GBuffer | 延迟光照的额外数据 | 中 | 自定义光照参数 |
| 自定义 Shading Model | 完整光照管线 | 高 | 皮肤、卡通等专用光照 |
| 自定义 Mesh Pass | 独立绘制批次 | 高 | 专用 Buffer、特殊状态 |

新增内置`EMeshPass`并接入核心调度涉及引擎源码。通过现有动态绘制入口组织通道，修改范围主要落在提交入口，能力与缓存方式以该版本接口为准。材质与后处理通常由项目资产维护。选择时先列出所需输入、输出附件和绘制对象，再确定需要触及哪一层。

需要修改光照模型时，可由自定义 Shading Model 处理主体着色，用 GBuffer 携带附加参数。描边等屏幕效果可以单独放在后处理。选择依据是各部分需要的数据与执行阶段。

### 材质与通道的职责

屏幕描边读取深度和法线时，后处理入口已经具备主要输入。需要独立对象遮罩时，先建立对象绘制通道，再把遮罩交给全屏合成。若效果改变每个表面的光照响应，则要检查材质与光照阶段是否能传递所需参数。

若角色和场景只在光照响应上不同，先看 GBuffer 中的材质分类能否区分它们。主光阴影和附加光要分别确认读取位置、累加顺序与曝光阶段。[[13_渲染架构/延迟光照的主光与附加光拆分|延迟光照的主光与附加光拆分]] 说明为何增加一次全屏绘制和给每盏局部灯多画一次，会有不同的成本。

## 引擎改动的工程管理

源码级改动的长期维护成本远高于首次实现，需要以下工程管理措施。

- 把改动集中在尽量少的文件，并用统一的注释标记包裹，便于升级时定位。
- 记录改动清单，标明每处改动的目的与对应的引擎版本。
- 新增 Shading Model 时同步检查所有分支该 ID 的代码路径，遗漏处会走到默认分支。
- 开启 `r.ShaderDevelopmentMode=1` 便于 Shader 调试，在发布配置中保持关闭。

## 验证方法

- 用 RenderDoc 确认新 Pass 出现在预期位置，检查其输入输出资源与渲染状态。
- 检查 Input Assembler 的顶点布局，确认属性槽位与 Shader 输入结构对应。
- 直接查看扩展的 GBuffer Target 内容，判断问题在写入侧还是读取侧。
- 统计 MeshDrawCommand 数量与合并后的实际绘制数，评估排序键的合批效果。
- 切换 Manual Vertex Fetch 的开关，两条通路都要验证。
- Pass 在 RenderDoc 中完全消失时，先检查其输出资源是否被后续 Pass 消费。
- 在移动端与桌面端分别验证，两者的 GBuffer 布局与可用 Pass 不同。

## 相关主题

**试一试**　只需给选中角色画轮廓，已有的自定义深度和模板能表达选择条件，还需要新增网格绘制吗？

> [!question]- 展开看推理
> 可以先复用已有遮罩。只有需要额外的材质筛选或顶点处理时，再评估新增绘制的成本。

[[00_知识库说明/知识地图#在引擎中加入效果|返回专题，选择其他读法]]

- [[13_渲染架构/渲染命令的组织方式|渲染命令的组织方式]]
- [[13_渲染架构/渲染路径与光源组织|渲染路径与光源组织]]
- [[22_渲染引擎实现/引擎渲染扩展导读|引擎渲染扩展导读]]
- [[13_渲染架构/GBuffer布局|GBuffer布局]]
- [[13_渲染架构/Draw Call与合批|Draw Call与合批]]
- [[03_Shader编程/Shader Variant管理|Shader Variant管理]]
- [[11_NPR与风格化渲染/NPR材质与分层光照|风格化材质与分层光照]]

## 参考资料

- Epic Games，[UE5.4 Mesh Drawing Pipeline](https://dev.epicgames.com/documentation/en-us/unreal-engine/mesh-drawing-pipeline-in-unreal-engine?application_version=5.4)，Cached and Dynamic Mesh Batches、FMeshPassProcessor、Shader Bindings、Cached Mesh Draw Commands。
- Epic Games，[UE5.4 Render Dependency Graph](https://dev.epicgames.com/documentation/en-us/unreal-engine/render-dependency-graph-in-unreal-engine?application_version=5.4)，Shader Parameter Structs、Resource Lifetimes和Raster Passes。
- 在项目源码中对照 `MeshPassProcessor.h`、`MeshBatch.h`、当前 Vertex Factory 和目标通道处理器。
- [Unreal引擎 RenderGraph 源码剖析](https://zhuanlan.zhihu.com/p/702354878)　RDG 通道注册与资源寿命的源码侧说明。
