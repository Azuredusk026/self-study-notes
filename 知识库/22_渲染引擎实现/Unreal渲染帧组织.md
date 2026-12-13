# Unreal渲染帧组织

游戏组件已经换色，画面还停在上一种颜色。先沿渲染命令追踪场景代理实际收到的状态，再检查哪些绘制使用了这份数据。

假设同一个组件先发出版本 7 的红色更新，再发出版本 8 的绿色更新。渲染线程处理第一条命令时，组件本身已经是绿色。
若命令到执行时才读取组件，2 次读取都可能得到绿色。提交时按值保存颜色与版本号，才能区分这两次更新。

## 版本与证据范围

本篇按 UE5.4 官方 Renderer、RDG 与 Mesh Drawing Pipeline 文档中的稳定概念组织。具体方法签名、源码行号、GPUScene 和 Nanite 路径以项目 checkout 为准。文档核对日期为 2026-10-22，未将未运行的示例标记为引擎实验。

## 数据与线程边界

沿场景代理向下追踪，看哪一步组织视图和网格、哪一步安排资源访问，以及命令最终由哪个队列执行。

```mermaid
flowchart TD
    G["游戏线程：Component 与游戏状态"] --> P["SceneProxy / 场景更新"]
    P --> RT["渲染线程及任务：可见性、MeshBatch、通道组织"]
    RT --> RDG["RDG 声明与编译"]
    RDG --> RHI["RHI 命令列表：资源、绘制与同步请求"]
    RHI --> BE["D3D12 / Vulkan / Metal 后端"]
    BE --> GPU["GPU 队列：执行与完成"]
```

*Fig. 01 · 架构图：游戏线程向场景代理交付数据，Renderer 组织可见性与绘制，RDG 安排资源依赖，RHI 将命令交给后端。*

SceneProxy 是渲染侧持有的独立数据快照，通过引擎跨线程消息与游戏组件按帧同步，资源更新严格遵循跨线程生命周期。RHI 线程是软件任务分工，实际后端队列由平台能力决定。

## 状态快照与延迟销毁

假设游戏线程把对象颜色从红色改为蓝色。渲染命令应携带蓝色这个值，渲染侧再写入自己的场景表示；若命令只保存组件指针，并在稍后读取其颜色，这时组件可能又变成绿色，甚至已经销毁。按值提交让本次更新对应一个确定状态，对象所有权则保证命令执行期间目标代理仍有效。

对照两条路径中代理身份的校验和注销时机。已有更新结束之前，销毁路径仍要保留命令需要的对象。

```mermaid
flowchart TD
    subgraph UP["跨线程更新路径"]
        U1["游戏线程：构造更新包 (proxyId, generation, color, transform)"] --> U2["提交队列：按引擎契约传递并保留资源"]
        U2 --> U3["渲染侧：校验代理身份"]
        U3 --> U4["应用快照并构建本帧命令"]
    end
    subgraph DN["延迟销毁路径"]
        D1["销毁侧：停止新更新"] --> D2["注销代理"]
        D2 --> D3["等待对应渲染工作完成"]
        D3 --> D4["释放资源"]
    end
```

*Fig. 02 · 机制示意图：更新按快照传递，销毁先停止接收新更新，再等待已有渲染工作结束。*

上图为所有权机制示意，其中 `generation` 用于说明防止槽位复用的代次设计（UE 内部不同代理的具体字段命名以引擎源码为准）。UE5.4官方[Threaded Rendering](https://dev.epicgames.com/documentation/en-us/unreal-engine/threaded-rendering-in-unreal-engine?application_version=5.4)的线程数据结构与资源释放章节支持线程分属及延迟释放原则。CPU渲染任务结束与GPU使用资源结束是两种事件，涉及GPU资源回收时还要满足后端完成条件。

下方 C++ 机制片段展示游戏线程向渲染线程提交状态快照与延迟注销代理的跨线程契约：输入为游戏线程当前颜色值（线性空间 `FLinearColor`）与单调递增版本号 `UpdateVersion`，按值捕获快照并通过渲染命令队列交付，销毁阶段待渲染线程解绑后再释放代理：

```cpp
// @title: 按值提交带版本号的代理颜色更新 | C++ 机制片段
struct FProxyColorSnapshot {
    uint64       Version;
    FLinearColor LinearColor;
};

// 游戏线程：按值拷贝颜色与版本号入队，避免渲染线程解引用可变组件指针
void PushColorUpdateToRenderThread(FMySceneProxy* Proxy, FLinearColor NewColor, uint64 Version) {
    if (!Proxy) return;
    const FProxyColorSnapshot Snapshot{ Version, NewColor };
    ENQUEUE_RENDER_COMMAND(UpdateProxyColorCmd)(
        [Proxy, Snapshot](FRHICommandListImmediate& RHICmdList) {
            if (Proxy->IsRegistered_RenderThread() && Snapshot.Version > Proxy->AppliedVersion) {
                Proxy->AppliedColor   = Snapshot.LinearColor;
                Proxy->AppliedVersion = Snapshot.Version;
            }
        });
}
```

渲染线程接受颜色后同步记录版本号。销毁时先阻止新命令引用旧代理，再将注销和释放安排在已有更新之后。

```cpp
// @title: 延迟注销并销毁代理 | C++ 机制片段
// 游戏线程销毁组件时：先切断新更新，再将注销与释放投递至渲染线程队尾
void BeginDeferredDestroyProxy(FMySceneProxy*& ProxyPtr) {
    FMySceneProxy* ProxyToRelease = ProxyPtr;
    ProxyPtr = nullptr; // 阻止游戏线程继续向旧代理投递更新
    if (!ProxyToRelease) return;
    ENQUEUE_RENDER_COMMAND(DestroyProxyCmd)(
        [ProxyToRelease](FRHICommandListImmediate& RHICmdList) {
            ProxyToRelease->Unregister_RenderThread();
            delete ProxyToRelease; // GPU 资源的释放另需满足 RHI 延迟回收栅栏
        });
}
```

排查一帧滞后时记录游戏状态版本、代理应用版本与捕获帧号。版本连续而固定落后一帧可能是流水化结果；更新丢号或销毁后继续消费则是所有权问题。每帧强制等待渲染线程会压缩流水线，先用这些记录确认需求，再决定是否存在必须等待的边界。

## 网格与全屏功能

网格通道常经过 MeshBatch、PassProcessor、MeshDrawCommand，再提交排序和缓存后的命令。后处理或计算功能常直接以 RDG 全屏或计算通道表达，两者可以使用同一帧的资源。

`EMeshPass` 类型注册仅声明通道标识，实际运行时顺序由场景渲染器显式调度决定。源码改动应记录注册、处理器、Shader 类型、资源、消费者和执行位置。

## Shader 与参数

Global Shader 适合独立的全屏或计算功能。Material Shader 与 VertexFactory 组合表达不同几何输入及材质逻辑。Permutation 控制编译组合，`ShouldCompilePermutation` 根据平台能力排除无效组合。

参数结构让引擎生成绑定信息，RDG 参数还提供资源访问声明。静态开关会影响 Shader 组合，附件格式和深度混合状态进一步影响 PSO。减少组合需要同时检查构建日志、包体、运行内存和首用卡顿。

下方 UE5.4 风格 C++ 机制片段演示全屏 `FGlobalShader` 的 RDG 参数结构体声明与 `ShouldCompilePermutation` 平台变体过滤，在编译阶段裁剪无效着色器组合。

```cpp
// @title: 声明全屏着色器参数并筛选平台变体 | C++ 机制片段
class FCustomCompositePS : public FGlobalShader
{
public:
    DECLARE_GLOBAL_SHADER(FCustomCompositePS);
    SHADER_USE_PARAMETER_STRUCT(FCustomCompositePS, FGlobalShader);

    class FUseCustomMask : SHADER_PERMUTATION_BOOL("USE_CUSTOM_MASK");
    using FPermutationDomain = TShaderPermutationDomain<FUseCustomMask>;

    BEGIN_SHADER_PARAMETER_STRUCT(FParameters, )
        SHADER_PARAMETER(float, BlendStrength)
        SHADER_PARAMETER_RDG_TEXTURE(Texture2D, SceneColorTexture)
        SHADER_PARAMETER_RDG_TEXTURE(Texture2D, CustomMaskTexture)
        SHADER_PARAMETER_SAMPLER(SamplerState, LinearClampSampler)
        RENDER_TARGET_BINDING_SLOTS()
    END_SHADER_PARAMETER_STRUCT()

    static bool ShouldCompilePermutation(const FGlobalShaderPermutationParameters& Params)
    {
        // 仅在满足 SM5 及以上特性的平台编译，减少包体与 PSO 变体数量
        return IsFeatureLevelSupported(Params.Platform, ERHIFeatureLevel::SM5);
    }
};
```

## 自定义功能的定位

一个原型先确认输入和输出：后处理颜色、独立对象 buffer，还是参与 GBuffer 和光照。可用项目插件或现有扩展入口表达时，按该版本接口接入；涉及核心材质编码、网格通道注册与布局时，需要对照引擎源码。

从效果需要的输入输出向下读，确认选定入口能同时取得输入并将结果交给后续绘制。

```mermaid
flowchart TD
    C1["定义输入/输出"] --> C2["选择 Material / View Extension / RDG / Mesh Pass 入口"]
    C2 --> C3["注册 Shader 与参数"]
    C3 --> C4["声明资源消费者"]
    C4 --> C5["捕获通道、参数和输出"]
```

*Fig. 03 · 流程图：根据资源需求选择扩展入口，最后在捕获中核对参数与输出。*

具体入口的适用范围与类名需按项目锁定的 UE5 版本源码核对。

### 材质生成与绘制

Material Graph 生成目标 Shading Model 和 Pass 所需 Shader。Material Domain、Blend Mode、Shading Model、Two Sided 等设置会影响生成哪些变体和管线路径。

Unlit Material 仅跳过常规受光模型计算，仍会产生 Base Pass、Depth、Translucency 与后处理等管线成本。

### 对象遮罩与后处理

Unreal 可以让选定对象写 Custom Depth/Stencil，再在 Post Process Material 中读取，用于描边、遮挡显示和分类效果。

先确认选中对象是否写入Custom Depth，再用Stencil区分类别。若目标是只显示可见部分，把该对象深度与场景最近深度在相同投影约定下比较；若要透墙显示，则单独定义遮挡分支。透明是否参与写入由材质与版本配置核对。最后检查TAA前后位置及上采样分辨率，否则遮罩与颜色可能来自不同像素网格，静态正确、移动时却出现错边。

### 后处理颜色阶段

通过 Blendable Location 插入后处理。不同位置提供不同 Scene Color 状态：HDR、Tone Mapping 前后、Translucency 前后可能不同。

例如场景线性值4在色调映射以后已被压到显示范围。在后处理材质里读取不同位置的Scene Color，再套同一亮度阈值，会选择不同的像素。先用恒等输出核对输入含义，再添加运算；若效果依赖 HDR 亮度，应直接接入保留线性 HDR 信息的后处理阶段（色调映射前）。材质必须明确读取的Scene Texture是否在当前路径可用。

### CPU反馈与GPU完成

渲染功能若需要把GPU统计交回Gameplay，记录命令时还没有统计结果。读取必须等待对应GPU工作及回读传输完成，再以帧号或请求ID交付。游戏线程用当前帧状态解释迟到的上一帧计数，可能把已经删除对象的结果应用到新对象，因此交付还需核对对象身份与结果年龄。

每帧同步等待回读会把GPU延迟直接加到游戏线程关键路径；可延迟消费的调试与统计应采用在途请求与完成查询。必须同帧获得的权威结果则需要重新评估是否适合由GPU异步功能产生。粒子内部模拟与透明成本由 [[10_VFX与模拟/GPU粒子系统]] 解释，本页关注帧之间的数据交接。

下方 UE5.4 风格 C++ 参考实现以在途回读请求槽位（含提交帧号、对象 ID 与生成代数）为输入，演示经由 `FRHIGPUBufferReadback::IsReady()` 非阻塞轮询并在交付前核验对象身份与结果年龄。

```cpp
// @title: 记录覆盖率查询来源并轮询读回状态 | C++ 机制片段
struct FGpuCoverageStat { uint32 VisiblePixels; uint32 TotalPixels; };
struct FPendingReadbackSlot {
    TUniquePtr<FRHIGPUBufferReadback> Readback;
    uint64 FrameSubmitted = 0;
    uint32 ObjectId = 0, ObjectGen = 0;
};

// 渲染线程每帧轮询已就绪的回读请求，校验年龄后投递回游戏线程
void PollReadyReadbacks_RenderThread(TArray<FPendingReadbackSlot>& InFlight,
                                     uint64 CurrentFrame, uint64 MaxAgeFrames,
                                     TFunctionRef<void(uint32, uint32, FGpuCoverageStat)> DeliverToGame)
{
    for (int32 i = InFlight.Num() - 1; i >= 0; --i) {
        FPendingReadbackSlot& Slot = InFlight[i];
        if (!Slot.Readback || !Slot.Readback->IsReady()) continue; // GPU 未完成则下一帧再查
```

读回就绪后复制统计值并释放映射。交付前还要核对对象身份和提交帧，防止旧结果被复用后的对象接收。

```cpp
// @title: 校验对象代次和结果年龄再交付覆盖率 | C++ 机制片段
        const void* Mapped = Slot.Readback->Lock(sizeof(FGpuCoverageStat));
        FGpuCoverageStat Stat = *static_cast<const FGpuCoverageStat*>(Mapped);
        Slot.Readback->Unlock();

        const uint64 Age = CurrentFrame - Slot.FrameSubmitted;
        if (Age <= MaxAgeFrames) {
            DeliverToGame(Slot.ObjectId, Slot.ObjectGen, Stat); // 游戏线程侧再核对对象代次
        }
        InFlight.RemoveAtSwap(i);
    }
}
```

## 配置与观测

| 配置或工具 | 用途 | 核验 |
|---|---|---|
| `r.ShaderDevelopmentMode` | 开发期 Shader 诊断 | 发布配置关闭，记录编译日志 |
| `r.RDG.*` 调试变量 | 图执行、资源与剔除诊断 | 用控制台帮助或源码核对当前版本 |
| stat GPU / GPU profiler | 通道耗时 | 与捕获负载、构建类型配对 |
| Unreal Insights | CPU 任务、线程等待与加载 | 看关键路径和事件关联 |
| RenderDoc / 平台工具 | 实际资源与 GPU 命令 | 检查目标后端是否支持捕获 |

变量名和默认值由版本决定；参数表应记录项目实际值、来源和预期通道变化。编辑器和 Shipping 性能要分别记录。

## 验证方法

- 给新通道唯一事件名，在 GPU 捕获中确认实际位置与资源格式。
- 停用输出消费者，检查通道和资源是否按图语义变化。
- 在双视图、阴影、透明和不同画质下检查 Shader 组合。
- 捕获游戏线程、渲染线程与 GPU，判断卡顿是编译、记录、等待还是执行。
- 升级引擎时重新检查类型注册、参数结构、消费者和平台实现。


## 相关主题

- [[22_渲染引擎实现/Unreal RDG Pass实现]]
- [[22_渲染引擎实现/Unreal自定义Mesh Pass]]
- [[14_性能分析与优化/PSO首次使用卡顿]]

示例与验证范围：代码按文中前提解释机制，完整类型、资源和项目状态需由接入工程补齐。完整目标引擎运行与GPU性能尚未验证；正文给出的机制与实际实验范围分别记录。

## 参考资料

- [Unreal RDG](https://dev.epicgames.com/documentation/en-us/unreal-engine/render-dependency-graph-in-unreal-engine?application_version=5.4)，Shader Parameter Structs与Resource Lifetimes。
- [Unreal Mesh Drawing Pipeline](https://dev.epicgames.com/documentation/en-us/unreal-engine/mesh-drawing-pipeline-in-unreal-engine?application_version=5.4)，Cached and Dynamic Mesh Batches与FMeshPassProcessor。
- Epic Games，Shader Development、Unreal Insights 与 Graphics Programming 官方文档。
- 源码定位：`Renderer/Private`、`RenderGraphBuilder.h`、`RHICommandList.h`、`MeshPassProcessor.h`。
