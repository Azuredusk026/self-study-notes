# URP Render Graph自定义Pass

URP 中的全屏效果没有出现在帧捕获里。先确认当前相机是否将通道加入队列，再检查新颜色纹理能否被后续通道读取。

例如相机原来指向纹理 A，效果通道读取 A、写入 B。后续 2 个通道若仍从 A 取色，B 的读取次数就是 0。
把相机颜色句柄更新为 B 后，后续从该句柄取色的通道才会使用效果结果。检查图依赖时，追踪这个句柄比只看材质更直接。

## 适用环境

接口范围为 Unity 6.0 / URP 17 的 Render Graph 路径，核对日期 2026-10-22。以下代码为自定义 `ScriptableRenderPass` 内的方法片段，使用官方记录模式；类壳、材质资产和 feature 入队代码由项目提供。完整Unity工程编译与运行尚未验证。

## 记录、执行与输出交接

沿相机入队、图记录和执行三个时刻看。记录阶段只声明访问与回调，编译后才知道哪些回调会执行。

```mermaid
flowchart TD
    U1["Renderer Feature.Create：建立材质和通道"] --> U2["AddRenderPasses：按相机条件入队"]
    U2 --> U3["RecordRenderGraph：声明输入、输出和回调"]
    U3 --> U4["图编译：剔除、分配、同步与合并"]
    U4 --> U5["回调：读取 PassData，记录实际绘制"]
```

*Fig. 01 · 流程图：Renderer Feature 选择相机，Render Graph 根据资源依赖保留通道，再调用回调记录绘制。*

Feature 的 `Create` 可能因编辑器重建多次调用，需处理已有资源。长期对象在 Dispose 时释放；图内纹理由图管理。Render Graph 路径需通过 `SetRenderFunc` 注册回调，与旧式 `Execute` 路径分别适配。

## Feature与相机入口

Unity 6.0 / URP17的Feature在Create建立Pass，在AddRenderPasses按相机类型入队。图路径把资源声明放在RecordRenderGraph，避免在Feature长期保存帧内TextureHandle。兼容路径的SetupRenderPasses与RTHandle访问按目标包接口核对。

下面是Feature类中的C#方法片段，m_pass由Create初始化，输出是本相机Pass队列。它不包含完整类、资源释放或图声明，完整Unity编译运行尚未验证。

```csharp
// @title: 创建渲染通道并按相机条件入队 | C# 机制片段
/// <summary>Creates the pass owned by this feature.</summary>
public override void Create()
{
    m_pass = new ColorEffectPass();
}

/// <summary>Queues the pass for game cameras.</summary>
public override void AddRenderPasses(
    ScriptableRenderer renderer, ref RenderingData renderingData)
{
    if (renderingData.cameraData.cameraType != CameraType.Game)
    {
        return;
    }
    renderer.EnqueuePass(m_pass);
}
```

`CameraType.Game` 仅区分游戏相机与其他视图类型，仍会同时命中 Base 和 Overlay 相机。若Base和Overlay都入队并各做一次强度0.5的颜色乘法，共享最终画面可能被处理成0.25；效果参数正确也会显得过暗。先明确设计为每个相机运行，还是仅在选定堆栈阶段运行，再按包版本提供的相机角色或最终解析标记筛选。记录相机ID、角色和输出颜色版本，才能把重复处理与材质公式错误分开。XR与动态分辨率由图资源描述接入。

## 最小材质 Blit

输入是当前相机颜色，输出是图内的新颜色纹理。输出句柄交回相机资源，使后续通道消费它。所选注入点需位于可采样颜色可用的阶段。

```csharp
// @title: 读取相机颜色并创建独立输出纹理 | C# 机制片段
public override void RecordRenderGraph(RenderGraph graph, ContextContainer frameData)
{
    UniversalResourceData resources = frameData.Get<UniversalResourceData>();
    if (resources.isActiveTargetBackBuffer)
    {
        return;
    }
    TextureHandle source = resources.activeColorTexture;
    TextureDesc descriptor = graph.GetTextureDesc(source);
    descriptor.name = "CustomColor";
    descriptor.clearBuffer = false;
    TextureHandle destination = graph.CreateTexture(descriptor);
```

源和目标分开后，声明采样与附件写入。把目标句柄交回相机资源，后续取色才能读到材质处理的结果。

```csharp
// @title: 记录全屏绘制并交接相机颜色 | C# 机制片段
    using (IRasterRenderGraphBuilder builder =
        graph.AddRasterRenderPass<PassData>("CustomColor", out PassData data))
    {
        data.source = source;
        data.material = m_material;
        builder.UseTexture(source, AccessFlags.Read);
        builder.SetRenderAttachment(destination, 0, AccessFlags.Write);
        builder.SetRenderFunc((PassData passData, RasterGraphContext context) =>
        {
            Blitter.BlitTexture(context.cmd, passData.source,
                new Vector4(1, 1, 0, 0), passData.material, 0);
        });
    }
    resources.cameraColor = destination;
}
```

`PassData` 包含 `TextureHandle source` 与 `Material material`，`m_material` 是该通道已创建并持有的材质字段。方法省略命名空间，主要来自 Rendering、RenderGraphModule 与 Universal。材质需兼容 URP Blitter 和 XR 采样路径。完整覆盖才允许不清除目标，片元丢弃或局部 viewport 时应处理未写区域。

颜色格式与样本数继承输入，MSAA 输入是否可以直接采样需按资源状态和算法确认。回调中的缩放向量示例适用于完整区域；RTHandle 缩放、XR 和动态尺寸用官方 Blitter 约定核对。

## 资源描述与最小复现条件

### 单相机基线

先在单相机、非 XR、关闭 MSAA 和动态分辨率的Unity 6000.0 / URP17项目中接入。选择`BeforeRenderingPostProcessing`作为测试事件，给通道声明颜色需求，确保`isActiveTargetBackBuffer`为false；若仍为true，检查Renderer的中间纹理配置。返回分支只是防止错误采样，它也意味着本帧没有运行效果，诊断日志必须能区分这两种情况。

`TextureDesc`复制输入的尺寸和格式，但普通`Texture2D`采样示例只适用于单采样源。开启MSAA时先确认输入已经resolve，再建立单采样目标；直接把多采样附件当作普通采样纹理会违反数据类型约定。XR增加数组切片，动态分辨率增加有效viewport与分配尺寸的差异，扩展时按所用包的Blitter采样宏与缩放规则分别验证。

### 相机颜色的交接

图内句柄表示这一帧的逻辑资源。相机颜色原先指向A，通道读取A、完整写B，然后把`cameraColor`设为B，后续消费者才沿B建立依赖。A 与 B 是两份独立资源，将 `cameraColor` 指向 B 即可完成输出交接，省去将 B 复制回 A 的额外拷贝。输出交接方式在[Blit文档的Avoid blitting back节](https://docs.unity3d.com/6000.0/Documentation/Manual/urp/render-graph-blit.html#avoid-blitting-back)有明确示例；2026-10-22核读。

验收时先用恒等材质让B等于A，再去掉`cameraColor`交接观察剔除，最后恢复交接并加入效果，按此顺序可将采样、图依赖和材质算法拆开独立验证。

## 常见错误

### 输出丢失与读写冲突

只创建和写出纹理，却没有后续读者或相机资源交接，通道可能被剔除。诊断时可以暂时禁用剔除，正式路径应建立消费者。

把同一颜色同时作为采样源和附件写入可能构成反馈回路。通常分配不同输出或采用明确支持的 local read 路径。外部全局纹理发布还涉及依赖跟踪，优先使用明确的传递和引擎支持的全局声明接口。

### 多相机参数隔离

材质参数在记录后、执行前被其他相机修改，会让回调读到不符合该相机的状态。逐视图数据保存在 PassData 或受控参数缓冲中。

下方 C# 机制片段面向 Unity 6.0 / URP 17，输入当前帧 `UniversalCameraData` 与单采样源纹理，演示在录制期按相机角色过滤并将逐视图参数快照至 `PassData`，再在执行回调通过 `MaterialPropertyBlock` 绑定，防止多相机录制相互覆盖共享材质属性。

```csharp
// @title: 筛选目标相机并准备逐视图参数 | C# 机制片段
class PerViewPassData {
    public TextureHandle Source;
    public Material Material;
    public MaterialPropertyBlock Props;
    public float ViewIntensity;
}

public override void RecordRenderGraph(RenderGraph graph, ContextContainer frameData) {
    var camData = frameData.Get<UniversalCameraData>();
    var resData = frameData.Get<UniversalResourceData>();
    if (!camData.resolveFinalTarget || resData.isActiveTargetBackBuffer) return; // 限定最终解析相机
    TextureDesc desc = graph.GetTextureDesc(resData.activeColorTexture);
    if (desc.msaaSamples != MSAASamples.None) return; // 单采样校验，避免误采 MSAA 附件
    desc.name = "IsolatedPerViewColor";
    desc.clearBuffer = false;
    TextureHandle dst = graph.CreateTexture(desc);
```

记录时把当前视图的参数保存到通道数据中。执行回调只从这份数据取值，避免另一台相机改变本次绘制。

```csharp
// @title: 在回调中绑定独立的视图参数 | C# 机制片段
    using (var builder = graph.AddRasterRenderPass<PerViewPassData>("PerViewColor", out var data)) {
        data.Source = resData.activeColorTexture;
        data.Material = m_material;
        data.Props = m_propertyBlock;
        data.ViewIntensity = ComputeCameraIntensity(camData.camera); // 录制期快照逐视图标量
        builder.UseTexture(data.Source, AccessFlags.Read);
        builder.SetRenderAttachment(dst, 0, AccessFlags.Write);
        builder.SetRenderFunc((PerViewPassData d, RasterGraphContext ctx) => {
            d.Props.SetTexture(kBlitTextureId, d.Source);
            d.Props.SetVector(kBlitScaleBiasId, new Vector4(1, 1, 0, 0));
            d.Props.SetFloat(kIntensityId, d.ViewIntensity);
            ctx.cmd.DrawProcedural(Matrix4x4.identity, d.Material, 0, MeshTopology.Triangles, 3, 1, d.Props);
        });
    }
    resData.cameraColor = dst;
}
```

| 典型异常现象 | 根因与机制解释 | 定位工具与排查手段 | 契约修复方式 |
|---|---|---|---|
| 通道在捕获中完全不可见 | 相机筛选未命中、`isActiveTargetBackBuffer` 早退或输出无消费者被剔除 | Render Graph Viewer 查看入队与剔除标记，核对早退诊断日志 | 确认中间纹理配置，并通过 `resources.cameraColor = destination` 完成交接 |
| 画面过暗或效果重复叠加 | `CameraType.Game` 同时命中 Base 与 Overlay 相机重复执行 | 记录相机 ID、角色与颜色版本，用恒等材质核对单次增益 | 按相机堆栈角色或最终解析标记精确限制入队范围 |
| 边缘黑带、画面拉伸或单眼缺失 | RTHandle 分配尺寸大于有效视口，或 XR 切片 / MSAA 采样不匹配 | Frame Debugger 检查输入尺寸、样本数、数组切片与缩放向量 | 采用官方 Blitter 路径与缩放约定，MSAA 源先 Resolve 再普通采样 |
| 读写同纹理报错或出现花屏 | 同一 `TextureHandle` 同时声明为采样输入与写入附件构成反馈环 | Render Graph Viewer 检查单个 Pass 的读写句柄集合 | 分配独立输出纹理写入后切换 `cameraColor`，或走明确支持的 Local Read |
| 多相机场景下参数串味 | 录制与执行之间共享修改了同一材质属性 | 构建双相机场景对比两次执行回调绑定的参数值 | 将逐视图参数写入 `PassData` 或独立受控参数缓冲 |

## Frame Debugger 与图查看器

Frame Debugger 展示绘制、附件和结果，图查看器展示逻辑通道、资源寿命及合并。看不到通道时先确认相机筛选、入队、消费者和剔除。合并可能改变捕获中看到的 API 通道边界，应结合图名称定位。

## 验证方法

- 用纯色材质确认注入位置，再换成采样原输入的材质。
- 故意去掉输出交接，检查通道剔除；恢复后检查资源依赖。
- 添加两个相机与 Overlay，确认每个视图的数据独立。
- 切换 MSAA、render scale 与 XR，查看实际尺寸、切片和 resolve。
- 检查图内新纹理数量与峰值，确认没有每帧常驻资源泄漏。


## 相关主题

- [[22_渲染引擎实现/Unity渲染帧组织]]
- [[13_渲染架构/Render Graph]]
- [[13_渲染架构/GPU资源绑定]]

## 参考资料

- [Unity 6 Write a Render Pass](https://docs.unity3d.com/6000.0/Documentation/Manual/urp/render-graph-write-render-pass.html)。
- [Unity 6 Render Graph](https://docs.unity3d.com/6000.0/Documentation/Manual/urp/render-graph.html)。
- Unity Graphics 包源码：`ScriptableRenderPass.cs`、`UniversalResourceData.cs`、`DrawObjectsPass.cs`；复现时锁定 URP 17 源码。
