# URP Render Graph自定义Pass

*[[00_知识库说明/知识地图#在引擎中加入效果|在引擎中加入效果专题]]　·　入门读 [[22_渲染引擎实现/引擎渲染扩展导读|引擎渲染扩展导读]]*

要把相机画面调暗，可以让全屏材质采样当前颜色 A，写出较暗的颜色 B。即使这次绘制完全正确，如果后处理仍读取 A，屏幕也不会变暗。在 Unity 6.0 的 URP 17 Render Graph 路径里，这句话背后是两套完全分离的记录：一套决定"哪些相机要跑这个通道"，另一套决定"这个通道读写的纹理句柄指向谁"。任何一套没接好，画面都不会变。

为了术语一致，下文把三件事分开称呼：**通道声明**（记录读写与回调，`RecordRenderGraph` 的职责）、**通道执行**（回调里真正下发绘制）、**颜色交接**（把 `cameraColor` 指向新纹理，让后续消费者读到新结果）。这三者分别出错时，现象分别是"通道被剔除""画面花或过暗""最终画面没变"。

在 Unity 6.0 的 URP 17 Render Graph 路径中，**Renderer Feature** 决定给哪些相机加入通道，`ScriptableRenderPass` 说明这次绘制要读写哪些资源。写出 B 以后，还要让接下来的相机处理从 B 取色。

先按 [[22_渲染引擎实现/Unity渲染帧组织|Unity渲染帧组织]] 找到颜色已经可供采样的阶段。下面的 C# 片段分别放在 Feature 和 Pass 类中，材质与生命周期管理由项目提供。

顺着实现往下推，会让效果"变暗没生效"的四个关节是：

1. **谁给这个通道入队**：`CameraType.Game` 同时命中 Base 和 Overlay，两次 0.5 乘法会得到 0.25，参数正确也会显得过暗。
2. **输出句柄要交回相机资源**：B 写完之后若不把 `cameraColor` 指向 B，后续通道仍然沿句柄读到 A。
3. **输入要能采样**：`isActiveTargetBackBuffer` 为 true 时颜色还指向交换链，早退分支意味着这一帧没有效果，必须能区分这两种情况。
4. **逐视图参数要快照**：录制与执行之间另一台相机改了材质参数，回调就会用到不属于本次视图的值。

先保留调暗材质，找一块线性颜色为 0.8 的灰片，设材质把 RGB 乘以 0.5。在通道前后直接查看纹理，忽略显示变换，A 中的 0.8 应在 B 中变成 0.4。若在相机堆栈末尾读到 0.2，检查基础相机和叠加相机是否对同一份颜色各处理了一次。

回到 [[22_渲染引擎实现/引擎渲染扩展导读|角色描边]] 时，保留这条从 A 到 B 的颜色传递，换掉调暗运算。材质还要读遮罩 M。下面的单输入 Blit 只演示颜色传递，接入 M 时可以改用自定义光栅通道，记录时显式声明 A 和 M 的读取以及 B 的附件写入，执行时把两张输入纹理分别绑定给材质。检查图查看器中生成 M 的绘制是否连到了合成通道。

## 从登记绘制命令到更新相机颜色

沿相机入队、图记录和执行三个时刻看。记录阶段只声明访问与回调，编译后才知道哪些回调会执行。

```mermaid
flowchart TD
    U1["Renderer Feature.Create：建立材质和通道"] --> U2["AddRenderPasses：按相机条件入队"]
    U2 --> U3["RecordRenderGraph：声明输入、输出和回调"]
    U3 --> U4["图编译：剔除、分配、同步与合并"]
    U4 --> U5["回调：读取 PassData，记录实际绘制"]
```

*图 1　Renderer Feature 选择相机，Render Graph 根据资源依赖保留通道，再调用回调记录绘制。*

Feature 的 `Create` 可能因编辑器重建多次调用，需处理已有资源。长期对象在 Dispose 时释放。图内纹理由图管理。Render Graph 路径需通过 `SetRenderFunc` 注册回调，与旧式 `Execute` 路径分别适配。

## Feature与相机入口

Unity 6.0 / URP17的Feature在Create建立Pass，在AddRenderPasses按相机类型入队。图路径把资源声明放在RecordRenderGraph，避免在Feature长期保存帧内TextureHandle。兼容路径的SetupRenderPasses与RTHandle访问按目标包接口核对。

`Create` 已初始化 `m_pass`。下面的 `AddRenderPasses` 在处理每台相机时执行，筛选通过才加入它的绘制队列。

*创建渲染通道并按相机条件入队（C# 片段）*

```csharp
// @title: Feature 生命周期 | Create 建通道，AddRenderPasses 按相机入队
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

`CameraType.Game` 仅区分游戏相机与其他视图类型，仍会同时命中 Base 和 Overlay 相机。若Base和Overlay都入队并各做一次强度0.5的颜色乘法，共享最终画面可能被处理成0.25。效果参数正确也会显得过暗。先明确设计为每个相机运行，还是仅在选定堆栈阶段运行，再按包版本提供的相机角色或最终解析标记筛选。记录相机ID、角色和输出颜色版本，才能把重复处理与材质公式错误分开。XR与动态分辨率由图资源描述接入。

## 最小材质 Blit

输入是当前**相机颜色**，输出是图内的新颜色纹理。输出句柄交回相机资源，使后续通道消费它。所选注入点需位于可采样颜色可用的阶段。

*读取相机颜色并创建独立输出纹理（C# 片段）*

```csharp
// @title: 记录阶段拆源与目标 | 从相机颜色复制描述再建独立纹理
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

*让后续通道读取全屏绘制的结果（C# 片段）*

```csharp
// @title: 声明采样与附件写入 | 最后把 cameraColor 指向新纹理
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

颜色格式与样本数继承输入，MSAA 输入是否可以直接采样需按资源状态和算法确认。回调中的缩放向量示例适用于完整区域。RTHandle 缩放、XR 和动态尺寸用官方 Blitter 约定核对。

## 资源描述与最小复现条件

### 单相机基线

先在单相机、非 XR、关闭 MSAA 和动态分辨率的Unity 6000.0 / URP17项目中接入。选择`BeforeRenderingPostProcessing`作为测试事件，给通道声明颜色需求，确保`isActiveTargetBackBuffer`为false。若仍为true，检查Renderer的中间纹理配置。返回分支只是防止错误采样，它也意味着本帧没有运行效果，诊断日志必须能区分这两种情况。

`TextureDesc`复制输入的尺寸和格式，但普通`Texture2D`采样示例只适用于单采样源。开启MSAA时先确认输入已经resolve，再建立单采样目标。直接把多采样附件当作普通采样纹理会违反数据类型约定。XR增加数组切片，动态分辨率增加有效viewport与分配尺寸的差异，扩展时按所用包的Blitter采样宏与缩放规则分别验证。

### 后续通道怎样读到新的相机颜色

通道已经写完 B，后续通道为什么还在读 A？图内句柄指向这一帧的逻辑资源。相机颜色最初指向 A，当前通道读取 A、完整写入独立资源 B。此时后续消费者沿 `cameraColor` 取到的仍是 A。

在后续通道声明读取依赖之前，把 `cameraColor` 设为 B。这样后续读取就依赖 B，省去把 B 复制回 A 的开销。交接示例见 [Blit 文档的 Avoid blitting back 一节](https://docs.unity3d.com/6000.0/Documentation/Manual/urp/render-graph-blit.html#avoid-blitting-back)。

先用恒等材质让 B 保持 A 的颜色，检查纹理尺寸、方向和采样。再临时去掉 `cameraColor` 的赋值，观察图中谁还在读 B。恢复交接并换成调暗材质后，若捕获里 B 已经变暗而最终颜色没变，沿后续通道查找第一次重新读到 A 的位置。

再串一个通道，先把颜色乘 0.5，再加 0.1。给输入纹理 A 的一个线性通道填 0.8，忽略量化和其他后处理。记录第二个通道时，若它从更新后的相机资源获取 B，就能观察到下面第一条路径。

```text
A 0.8 → 调暗 → B 0.4 → 加亮 → C 0.5
A 0.8 ─────────────────→ 加亮 → C 0.9
```

若第二个通道提前保存了 A 的句柄，稍后改写 `resources.cameraColor` 也不会改变那份副本。第二条路径里 B 没有消费者且没有其他副作用时，图编译器还可能剔除调暗通道。先核对第二个 `UseTexture` 拿到的句柄，再看调暗通道是否保留。强制保留只能让它执行，无法把 0.9 改为 0.5。

## 常见错误

### 输出丢失与读写冲突

只创建和写出纹理，却没有后续读者或相机资源交接，通道可能被剔除。诊断时可以暂时禁用剔除，正式路径应建立消费者。

把同一颜色同时作为采样源和附件写入可能构成反馈回路。通常分配不同输出或采用明确支持的 local read 路径。外部全局纹理发布还涉及依赖跟踪，优先使用明确的传递和引擎支持的全局声明接口。

### 多相机参数隔离

材质参数在记录后、执行前被其他相机修改，会让回调读到不符合该相机的状态。逐视图数据保存在 PassData 或受控参数缓冲中。

下方 C# 代码片段面向 Unity 6.0 / URP 17，输入当前帧 `UniversalCameraData` 与单采样源纹理，演示在录制期按相机角色过滤并将逐视图参数快照至 `PassData`，再在执行回调通过 `MaterialPropertyBlock` 绑定，防止多相机录制相互覆盖共享材质属性。

*筛选目标相机并准备逐视图参数（C# 片段）*

```csharp
// @title: 逐视图通道数据 | 相机角色过滤 + 单采样校验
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

*在回调中绑定独立的视图参数（C# 片段）*

```csharp
// @title: 回调只用快照参数 | MaterialPropertyBlock + DrawProcedural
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

| 典型异常现象 | 根因与机制解释 | 定位工具与排查手段 | 修正方法 |
|---|---|---|---|
| 通道在捕获中完全不可见 | 相机筛选未命中、`isActiveTargetBackBuffer` 早退或输出无消费者被剔除 | Render Graph Viewer 查看入队与剔除标记，核对早退诊断日志 | 确认中间纹理配置，并通过 `resources.cameraColor = destination` 完成交接 |
| 画面过暗或效果重复叠加 | `CameraType.Game` 同时命中 Base 与 Overlay 相机重复执行 | 记录相机 ID、角色与颜色版本，用恒等材质核对单次增益 | 按相机堆栈角色或最终解析标记精确限制入队范围 |
| 边缘黑带、画面拉伸或单眼缺失 | RTHandle 分配尺寸大于有效视口，或 XR 切片 / MSAA 采样不匹配 | Frame Debugger 检查输入尺寸、样本数、数组切片与缩放向量 | 采用官方 Blitter 路径与缩放约定，MSAA 源先 Resolve 再普通采样 |
| 读写同纹理报错或出现花屏 | 同一 `TextureHandle` 同时声明为采样输入与写入附件构成反馈环 | Render Graph Viewer 检查单个 Pass 的读写句柄集合 | 分配独立输出纹理写入后切换 `cameraColor`，或走明确支持的 Local Read |
| 不同相机误用同一组参数 | 录制与执行之间共享修改了同一材质属性 | 构建双相机场景对比两次执行回调绑定的参数值 | 将逐视图参数写入 `PassData` 或独立受控参数缓冲 |

## Frame Debugger 与图查看器

Frame Debugger 展示绘制、附件和结果，图查看器展示逻辑通道、资源寿命及合并。看不到通道时先确认相机筛选、入队、消费者和剔除。合并可能改变捕获中看到的 API 通道边界，应结合图名称定位。

## 验证方法

- 用纯色材质确认注入位置，再换成采样原输入的材质。
- 故意去掉输出交接，检查通道剔除。恢复后检查资源依赖。
- 添加两个相机与 Overlay，确认每个视图的数据独立。
- 切换 MSAA、render scale 与 XR，查看实际尺寸、切片和 resolve。
- 检查图内新纹理数量与峰值，确认没有每帧常驻资源泄漏。

## 相关主题

**试一试**　自定义通道写完一张新颜色纹理，下一步却还显示原画面。先查什么？

> [!question]- 展开看推理
> 确认写入后的句柄已经成为后续使用的相机颜色，并检查当前相机和渲染阶段的选择。

[[00_知识库说明/知识地图#在引擎中加入效果|返回专题，选择其他读法]]

- [[22_渲染引擎实现/Unity渲染帧组织|Unity渲染帧组织]]
- [[13_渲染架构/Render Graph|Render Graph]]
- [[13_渲染架构/GPU资源绑定|GPU资源绑定]]

## 参考资料

- [Unity 6 Write a Render Pass](https://docs.unity3d.com/6000.0/Documentation/Manual/urp/render-graph-write-render-pass.html)。
- [Unity 6 Render Graph](https://docs.unity3d.com/6000.0/Documentation/Manual/urp/render-graph.html)。
- [Unity 6 URP Blit](https://docs.unity3d.com/6000.0/Documentation/Manual/urp/render-graph-blit.html)　含 Avoid blitting back 一节，说明写完新纹理后怎样交接相机颜色。
- Unity Graphics 包源码，`ScriptableRenderPass.cs`、`UniversalResourceData.cs`、`DrawObjectsPass.cs`。复现时锁定 URP 17 源码。
- [理解 FrameGraph](https://zhuanlan.zhihu.com/p/639001043)　逻辑资源句柄与消费者依赖，解释通道为何会被剔除。
