# Unreal渲染帧组织

*[[00_知识库说明/知识地图#在引擎中加入效果|在引擎中加入效果专题]]　·　入门读 [[22_渲染引擎实现/引擎渲染扩展导读|引擎渲染扩展导读]]*

一辆车从红色换成蓝色，游戏逻辑立刻知道新颜色，屏幕却要等**渲染线程**准备好绘制、GPU 执行并呈现才能变化。游戏线程已经在更新下一帧时，渲染线程仍可能处理上一次的状态。UE5 把一帧切成游戏线程、渲染线程（含并行任务）与 RHI 命令行三段时间线，这些段彼此流水化，正是"颜色迟到一帧"这类现象的来源。

为了让后文用词一致，先把三样东西分开说明：**场景代理**（SceneProxy）是渲染侧持有的数据快照，与游戏组件按帧同步；**命令列表**（RHICommandList）是渲染线程记下的一段待提交操作，它只认记下来的值，不认还活着的组件指针；**完成栅栏**（Fence）则回答"这段命令什么时候 GPU 真的执行完"，它的粒度与应用对象生命周期无关。

Unreal 用场景代理保存渲染需要的对象数据。每个视图据此选择可见网格，渲染器安排网格绘制和全屏处理，再经渲染硬件接口（RHI）交给图形后端。排查颜色迟到时，可以跟着同一次更新走完这条路径。

下文以 UE 5.4 的常规网格路径为例。GPU Scene、Nanite 和不同平台后端的具体调用位置要结合项目源码查看。

顺着实现往下推，会让同一辆车显示旧颜色的四个关节是：

1. **命令记的是指针还是值**：命令只保存组件指针、等执行时再读，两次更新可能都取到最终值，组件也可能已经销毁。
2. **代理槽位会被复用**：命令排队时原代理的槽位可能已经分给新代理，需要校验代次并处理延迟注销。
3. **两条相邻更新能不能合并**：绝对值颜色可以只应用最后一条，相对位移不行——先加 2 米再减 1 米，只留最后一条算出的结果与依次处理不同。
4. **CPU 回读会被 GPU 完成时间拖住**：统计结果必须以帧号或请求 ID 交付，还要核对对象身份与结果年龄。

下面从数据与线程边界开始。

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

*图 1　游戏线程向场景代理交付数据，Renderer 组织可见性与绘制，RDG 安排资源依赖，RHI 将命令交给后端。*

SceneProxy 是渲染侧持有的独立数据快照，通过引擎跨线程消息与游戏组件按帧同步，资源更新严格遵循跨线程生命周期。RHI 线程是软件任务分工，实际后端队列由平台能力决定。

## 状态快照与延迟销毁

现在连续发出两次更新，第 7 版是蓝色，第 8 版是绿色。若命令只保存组件指针，等到执行时再读，两次都可能取到绿色，组件也可能已经销毁。提交时按值保存颜色和版本，渲染侧就能知道每次更新对应哪份状态。还要保证命令执行期间目标代理仍然有效。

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

*图 2　更新按快照传递，销毁先停止接收新更新，再等待已有渲染工作结束。*

渲染命令排队时，原代理的槽位可能已分给新代理。图中用 `generation` 表示槽位代次，旧命令携带的代次与当前代次不符时就丢弃更新。具体代理使用的字段名以 UE 源码为准。

CPU 渲染任务结束后，GPU 可能仍在读取资源。回收前须满足图形后端的完成条件。线程归属和延迟释放流程见 UE 5.4 官方文档 [Threaded Rendering](https://dev.epicgames.com/documentation/en-us/unreal-engine/threaded-rendering-in-unreal-engine?application_version=5.4) 中关于线程数据结构和资源释放的章节。

下方 C++ 代码片段展示游戏线程向渲染线程提交状态快照与延迟注销代理的跨线程操作，输入为游戏线程当前颜色值（线性空间 `FLinearColor`）与单调递增版本号 `UpdateVersion`，按值捕获快照并通过渲染命令队列交付，销毁阶段待渲染线程解绑后再释放代理。

*按值提交带版本号的代理颜色更新（C++ 片段）*

```cpp
// @title: 颜色更新快照 | 按值拷贝，渲染侧只认版本号更大的更新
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

*延迟注销并销毁代理（C++ 片段）*

```cpp
// @title: 延迟销毁代理 | 先切断新更新，注销与释放投递到队尾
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

排查一帧滞后时记录游戏状态版本、代理应用版本与捕获帧号。版本连续而固定落后一帧可能是流水化结果。更新丢号或销毁后继续消费则是所有权问题。每帧强制等待渲染线程会压缩流水线，先用这些记录确认需求，再决定是否存在必须等待的边界。

把两份完整颜色快照放在渲染侧的同一批里。若代理身份相同、两次更新之间没有绘制读取，也没有需要逐次执行的副作用，只应用第 8 版绿色就能得到相同的下一帧。现在把更新内容换成两次相对位移，先加 2 米，再减 1 米，初始位置为 10 米。只保留最后一条会得到 9 米，依次处理才是 11 米。

这种合并取决于命令含义。绝对值允许在没有中间读者的区间里覆盖，增量则要按运算规则合并或按序执行。遇到代理注销和重建就结束这一批，避免跨代合并。这里讨论项目侧提交策略，具体命令是否合并要查目标版本的实现。

## 网格与全屏功能

车身需要顶点、材质和当前视图的深度测试。沿 [[22_渲染引擎实现/Unreal自定义Mesh Pass|Unreal自定义Mesh Pass]] 可以看到场景代理如何提供 `FMeshBatch`，处理器如何为特定通道生成绘制命令。若只想调整整张画面的色彩，输入已经是一张纹理，通常可以直接用 [[22_渲染引擎实现/Unreal RDG Pass实现|Unreal RDG Pass实现]] 里的全屏或计算通道处理。

`EMeshPass` 类型注册仅声明通道标识，实际运行时顺序由场景渲染器显式调度决定。源码改动应记录注册、处理器、Shader 类型、资源、消费者和执行位置。

## Shader 与参数

Global Shader 适合独立的全屏或计算功能。Material Shader 与 VertexFactory 组合表达不同几何输入及材质逻辑。Permutation 控制编译组合，`ShouldCompilePermutation` 根据平台能力排除无效组合。

参数结构让引擎生成绑定信息，RDG 参数还提供资源访问声明。静态开关会影响 Shader 组合，附件格式和深度混合状态进一步影响 PSO。减少组合需要同时检查构建日志、包体、运行内存和首用卡顿。

下方 UE5.4 风格 C++ 代码片段演示全屏 `FGlobalShader` 的 RDG 参数结构体声明与 `ShouldCompilePermutation` 平台变体过滤，在编译阶段裁剪无效着色器组合。

*声明全屏着色器参数并筛选平台变体（C++ 片段）*

```cpp
// @title: 全屏着色器参数结构 | 排列维度控制变体，SM5 以下平台直接排除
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

一个原型先确认输入和输出，后处理颜色、独立对象 buffer，还是参与 GBuffer 和光照。可用项目插件或现有扩展入口表达时，按该版本接口接入。涉及核心材质编码、网格通道注册与布局时，需要对照引擎源码。

从效果需要的输入输出向下读，确认选定入口能同时取得输入并将结果交给后续绘制。

```mermaid
flowchart TD
    C1["定义输入/输出"] --> C2["选择 Material / View Extension / RDG / Mesh Pass 入口"]
    C2 --> C3["注册 Shader 与参数"]
    C3 --> C4["声明资源消费者"]
    C4 --> C5["捕获通道、参数和输出"]
```

*图 3　根据资源需求选择扩展入口，最后在捕获中核对参数与输出。*

具体入口的适用范围与类名需按项目锁定的 UE5 版本源码核对。

### 材质生成与绘制

Material Graph 生成目标 Shading Model 和 Pass 所需 Shader。Material Domain、Blend Mode、Shading Model、Two Sided 等设置会影响生成哪些变体和管线路径。

Unlit Material 仅跳过常规受光模型计算，仍会产生 Base Pass、Depth、Translucency 与后处理等管线成本。

### 对象遮罩与后处理

Unreal 可以让选定对象写 Custom Depth/Stencil，再在 Post Process Material 中读取，用于描边、遮挡显示和分类效果。

先确认选中对象是否写入Custom Depth，再用Stencil区分类别。若目标是只显示可见部分，把该对象深度与场景最近深度在相同投影约定下比较。若要透墙显示，则单独定义遮挡分支。透明是否参与写入由材质与版本配置核对。最后检查TAA前后位置及上采样分辨率，否则遮罩与颜色可能来自不同像素网格，静态正确、移动时却出现错边。

### 后处理颜色阶段

通过 Blendable Location 插入后处理。不同位置提供不同 Scene Color 状态，HDR、Tone Mapping 前后、Translucency 前后可能不同。

例如场景线性值4在色调映射以后已被压到显示范围。在后处理材质里读取不同位置的Scene Color，再套同一亮度阈值，会选择不同的像素。先用恒等输出核对输入含义，再添加运算。若效果依赖 HDR 亮度，应直接接入保留线性 HDR 信息的后处理阶段（色调映射前）。材质必须明确读取的Scene Texture是否在当前路径可用。

### CPU反馈与GPU完成

渲染功能若需要把GPU统计交回Gameplay，记录命令时还没有统计结果。读取必须等待对应GPU工作及回读传输完成，再以帧号或请求ID交付。游戏线程用当前帧状态解释迟到的上一帧计数，可能把已经删除对象的结果应用到新对象，因此交付还需核对对象身份与结果年龄。

每帧同步等待回读会把GPU延迟直接加到游戏线程关键路径。可延迟消费的调试与统计应采用在途请求与完成查询。必须同帧获得的权威结果则需要重新评估是否适合由GPU异步功能产生。粒子内部模拟与透明成本由 [[10_VFX与模拟/GPU粒子系统|GPU粒子系统]] 解释，这里关注帧之间的数据交接。

下方 UE5.4 风格 C++ 参考实现以在途回读请求槽位（含提交帧号、对象 ID 与版本号）为输入，演示经由 `FRHIGPUBufferReadback::IsReady()` 非阻塞轮询并在交付前核验对象身份与结果年龄。

*记录覆盖率查询来源并轮询读回状态（C++ 片段）*

```cpp
// @title: 在途回读槽位 | 提交帧号与对象身份随回读请求一起保存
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

*检查覆盖率是否属于当前对象、测量结果是否已过期（C++ 片段）*

```cpp
// @title: 交付前校验年龄 | 过期结果直接丢弃，不投递给游戏线程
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

变量名和默认值由版本决定。参数表应记录项目实际值、来源和预期通道变化。编辑器和 Shipping 性能要分别记录。

## 验证方法

- 给新通道唯一事件名，在 GPU 捕获中确认实际位置与资源格式。
- 停用输出消费者，检查通道和资源是否按图语义变化。
- 在双视图、阴影、透明和不同画质下检查 Shader 组合。
- 捕获游戏线程、渲染线程与 GPU，判断卡顿是编译、记录、等待还是执行。
- 升级引擎时重新检查类型注册、参数结构、消费者和平台实现。

**试一试**　游戏线程连发两次颜色更新（蓝色、绿色），渲染线程执行时该应用哪一次？

> [!question]- 展开看推理
> 按版本号应用较新的绿色，前提是两次之间没有绘制读取、也没有必须逐次执行的副作用；若代理已注销或槽位代次不符，就丢弃这条更新。

## 相关主题

**按问题选读**　[[22_渲染引擎实现/Unreal RDG Pass实现|Unreal RDG 中的渲染通道]] · [[22_渲染引擎实现/Unreal自定义Mesh Pass|自定义网格绘制]]　·　[[00_知识库说明/知识地图#在引擎中加入效果|专题自测]]

- [[22_渲染引擎实现/Unreal RDG Pass实现|Unreal RDG Pass实现]]
- [[22_渲染引擎实现/Unreal自定义Mesh Pass|Unreal自定义Mesh Pass]]
- [[14_性能分析与优化/PSO首次使用卡顿|首次创建管线时的卡顿]]

## 参考资料

- [Unreal RDG](https://dev.epicgames.com/documentation/en-us/unreal-engine/render-dependency-graph-in-unreal-engine?application_version=5.4)，Shader Parameter Structs与Resource Lifetimes。
- [Unreal Mesh Drawing Pipeline](https://dev.epicgames.com/documentation/en-us/unreal-engine/mesh-drawing-pipeline-in-unreal-engine?application_version=5.4)，Cached and Dynamic Mesh Batches与FMeshPassProcessor。
- [Threaded Rendering](https://dev.epicgames.com/documentation/en-us/unreal-engine/threaded-rendering-in-unreal-engine?application_version=5.4)，线程数据结构与资源释放章节。
- Epic Games，Shader Development、Unreal Insights 与 Graphics Programming 官方文档。
- 源码定位，`Renderer/Private`、`RenderGraphBuilder.h`、`RHICommandList.h`、`MeshPassProcessor.h`。
- [剖析虚幻渲染体系（11）- RDG](https://zhuanlan.zhihu.com/p/101149903)　渲染线程与 RDG 的组织方式，配合源码定位阅读。
