# Unity渲染帧组织

*[[00_知识库说明/知识地图#在引擎中加入效果|在引擎中加入效果专题]]　·　入门读 [[22_渲染引擎实现/引擎渲染扩展导读|引擎渲染扩展导读]]*

Unity 里的一帧可以由多台相机共同画成。主相机先画场景，另一台相机叠上武器或界面，编辑器还可能单独绘制场景视图。给管线加一个全屏效果，就要先确定它属于其中哪一步。URP 的相机堆栈、Renderer Feature 与 Render Graph 三层结构把这件本该清楚的事拆成了三个独立的决策点，走错任何一层，效果不是重复执行一次，就是被后处理覆盖。

为后文统一用词，先把三层分开：**相机**（Camera）决定这一帧有哪些视图、每个视图用哪套参数；**渲染器**（Renderer）决定每个视图依次要跑哪些阶段，以及各阶段需要哪些输入；**通道**（Pass）决定某一步具体读什么写什么。下文以 Unity 6.0（6000.0）和 URP 17 为版本前提，查看源码时用项目锁定的包版本定位相应实现。

在 URP 的**相机堆栈**里，Base 和 Overlay 都可能是游戏相机。只按相机类型筛选，同一个 Renderer Feature 就可能为两台相机各加入一次通道。若效果只该作用于场景，就要进一步按相机角色筛选。

顺着实现往下推，会让"编辑器里能看到、真机上却不对"的四个关节是：

1. **可见不等于被绘制**：`Cull` 只完成视锥与遮挡剔除，是否真的进绘制列表还由 Layer Mask、Render Queue 与 LightMode 标签共同决定。
2. **颜色输入还没被生产**：前向和延迟路径产生深度、颜色和法线的时间不同，`ConfigureInput` 声明需求后，渲染器才可能触发预通道或拷贝。
3. **注入时机决定颜色含义**：同一请求放在后处理之前和之后，0.5 这个数值代表的亮度完全不同。
4. **有效视口比分配尺寸小**：动态分辨率下 RTHandle 宽度 1920 而只写了前 1536 列，横向 UV 扫到 1 就会把未写入的填充列采样进来。

下面从资产与相机渲染的整体链路开始。

## 资产与相机渲染

从管线资产追到具体的相机列表，区分创建管线实例和为每台相机筛选、记录绘制的时机。

```mermaid
flowchart TD
    S1["RenderPipelineAsset.CreatePipeline"] --> S2["RenderPipeline 实例"]
    S2 --> S3["相机列表与剔除参数"]
    S3 --> S4["ScriptableRenderContext.Cull"]
    S4 --> S5["Renderer 组织阴影、深度、场景绘制和后处理"]
    S5 --> S6["记录图通道或兼容路径命令"]
    S6 --> S7["ScriptableRenderContext.Submit"]
    S7 --> S8["底层提交与 GPU 执行"]
```

*图 1　管线实例按相机组织剔除和绘制，渲染上下文提交命令后由底层执行。*

### 管线实例与相机配置

管线资产保存配置，运行时实例保存执行逻辑。URP 的 renderer data 选择具体 renderer 与 features。相机数据包括尺寸、render scale、HDR、MSAA、目标切片和堆栈角色。这些字段会改变实际通道和资源创建。

### 可见性与命令提交

`Cull` 返回剔除结果。绘制路径消费结果和过滤设置，再组织提交。`Submit` 返回后 GPU 仍可能处于执行中，资源复用需以 GPU 完成同步点为准。

## 绘制筛选与管线入口

### 层、队列和着色器标签

对象通过 Cull 仅表示满足视锥与遮挡可见性，每个 Shader Pass 是否真正绘制仍由当前阶段的 Layer Mask、Render Queue 与 LightMode 共同筛选。例如不透明阶段只收录其过滤范围内的队列，透明材质即使可见也可能由后面的透明阶段处理。诊断对象缺失时先确认剔除结果包含它，再查当前通道过滤，最后检查材质Pass是否具有该通道接受的标签。

渲染层进一步限制对象、灯光与Feature的作用范围。Volume则为相机当前位置求出后处理参数，不会自动把不匹配的Shader Pass插入绘制列表。把“对象入选”和“效果参数生效”分别显示，可以避免把两类故障归为材质没有执行。

下方 C# 代码片段展示 SRP 自定义相机绘制的核心筛选链，输入为当前 `ScriptableRenderContext`、目标 `Camera` 与不透明 `ShaderTagId`，演示视锥剔除（`Cull`）如何与 `RenderQueueRange`、`LayerMask` 和 `LightMode` 共同决定最终提交给 GPU 的绘制集合。

*根据相机参数剔除不可见对象（C# 片段）*

```csharp
// @title: 视锥剔除入口 | 取得剔除结果并设置相机属性
using UnityEngine;
using UnityEngine.Rendering;

static void RenderOpaqueSubset(ScriptableRenderContext context, Camera camera,
                               int layerMask, uint renderingLayerMask)
{
    if (!camera.TryGetCullingParameters(out ScriptableCullingParameters cullParams))
        return;

    CullingResults cullingResults = context.Cull(ref cullParams);
    context.SetupCameraProperties(camera);

    // 只有同时满足 LightMode 标签、队列区间与层级掩码的 Shader Pass 才会进入绘制列表
    var sortingSettings   = new SortingSettings(camera) { criteria = SortingCriteria.CommonOpaque };
```

剔除结果只给出候选对象。再指定着色器标签、队列范围与图层掩码，才能确定这次绘制包含哪些对象。

*筛选着色器通道与可绘制对象（C# 片段）*

```csharp
// @title: 组装绘制列表 | LightMode + 队列区间 + 图层掩码三重过滤
    var drawingSettings   = new DrawingSettings(new ShaderTagId("UniversalForward"), sortingSettings);
    var filteringSettings = new FilteringSettings(RenderQueueRange.opaque, layerMask, renderingLayerMask);

    var renderListParams = new RendererListParams(cullingResults, drawingSettings, filteringSettings);
    RendererList rendererList = context.CreateRendererList(ref renderListParams);

    var cmd = CommandBufferPool.Get("OpaqueSubset");
    cmd.DrawRendererList(rendererList);
    context.ExecuteCommandBuffer(cmd);
    CommandBufferPool.Release(cmd);
    context.Submit();
}
```

### 不同管线的扩展入口

Built-in 通过 Camera Event 与 CommandBuffer 等入口组织相机工作，`OnRenderImage`用于其对应图像效果路径。URP使用Renderer Feature，HDRP使用Custom Pass。选入口先确认项目实际管线，再确认输入产生与消费者所在阶段。Built-in 中的 GrabPass 会触发真实的屏幕颜色拷贝，评估成本时需同时计入单次拷贝开销与触发次数。

## URP 前向与延迟路径

前向路径将材质与局部光照一起求值，Forward+ 提前建立灯光列表。延迟路径先写 GBuffer 再消费材质信息。透明通常仍需要专门的前向处理。具体 MRT 数量、渲染层、阴影遮罩和准确格式由包版本及配置决定。

前向和延迟路径产生深度、颜色和法线的时间不同。`ConfigureInput` 声明通道需要什么，渲染器可能复用已有纹理，也可能增加预通道或拷贝。若活动目标是无法直接采样的后备缓冲，还需要合适的中间颜色纹理。

确定了所需输入和相机之后，可按 [[22_渲染引擎实现/URP Render Graph自定义Pass|URP Render Graph自定义Pass]] 记录读写。先确认下一次绘制能读到新颜色，再增加材质逻辑。

## 颜色输入的生产与消费

### 注入时机与颜色空间

假设通道放在不透明绘制之后、透明绘制之前，效果要读取已经画好的不透明颜色。渲染器必须先生产可采样输入，再执行该通道。若此时颜色仍是交换链后缓冲，需先在所用 URP 接口中声明颜色需求并触发拷贝或中间目标转换，再用 Frame Debugger 确认实际拷贝或中间目标。

相同请求放在后处理之后时，输入可能已经过色调映射，屏幕上的0.5与线性HDR场景中的0.5含义不同。因此先做恒等拷贝，输出应与关闭效果一致，再添加曝光或颜色运算。恒等拷贝即出现变暗时，应优先排查注入点位置、纹理色彩格式以及采样与写入的色彩空间转换。

| 观察对象 | 需要记录的值 | 可解释的错误 |
|---|---|---|
| 相机 | 实例ID、类型、Base/Overlay角色 | 同一效果重复运行或历史串相机 |
| 输入 | 颜色句柄、尺寸、样本数、切片 | 黑屏、拉伸、XR单眼缺失 |
| 输出 | 附件、消费者、清除与覆盖范围 | 通道剔除或未写区域闪烁 |
| 提交 | 图事件与GPU完成事件 | 资源过早复用与等待 |

在 URP 中沿 Renderer 与 Render Graph 找到表中对应的颜色资源。换到 HDRP，要看 Custom Pass 注入点提供的缓冲。Built-in 则从相机事件确定可用输入。

### 颜色纹理的可用性检查

下方 C# 代码片段面向 Unity 6.0 / URP 17，输入当前帧 `RenderGraph` 与 `ContextContainer`，演示在不透明后阶段声明颜色/深度输入、校验后缓冲边界并记录相机与纹理信息。

*声明不透明阶段所需的颜色和深度（C# 片段）*

```csharp
// @title: 声明颜色/深度需求 | 让渲染器在消费前产出可采样目标
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Rendering.RenderGraphModule;
using UnityEngine.Rendering.Universal;

class OpaqueColorContractPass : ScriptableRenderPass
{
    public OpaqueColorContractPass()
    {
        renderPassEvent = RenderPassEvent.AfterRenderingOpaques;
        // 声明颜色与深度需求，促使渲染器在消费前产出可采样目标
        ConfigureInput(ScriptableRenderPassInput.Color | ScriptableRenderPassInput.Depth);
    }
```

记录图通道时检查当前活动目标和不透明纹理句柄，再结合相机身份核对纹理尺寸与切片数。

*校验当前相机的颜色纹理（C# 片段）*

```csharp
// @title: 记录期核对输入契约 | 后缓冲或未产出时直接早退
    public override void RecordRenderGraph(RenderGraph graph, ContextContainer frameData)
    {
        var camData = frameData.Get<UniversalCameraData>();
        var resData = frameData.Get<UniversalResourceData>();
        if (resData.isActiveTargetBackBuffer || !resData.cameraOpaqueTexture.IsValid())
            return; // 此时仍指向交换链或尚未产出不透明拷贝，记录诊断并跳过

        TextureDesc desc = graph.GetTextureDesc(resData.cameraOpaqueTexture);
        // 按通道数据契约采集诊断信息，供排查重复执行、拉伸或 XR 切片错配
        int camId = camData.camera.GetInstanceID();
        CameraRenderType role = camData.renderType;
        Debug.Assert(desc.width > 0 && desc.height > 0 && desc.slices >= 1,
            $"Cam {camId} ({role}) invalid input: {desc.width}x{desc.height} msaa={desc.msaaSamples}");
    }
}
```

## HDRP 的扩展边界

HDRP Custom Pass 使用固定注入点和对应的颜色、深度及 custom buffer。Volume 与曝光体系会影响输入内容。URP 的 renderer feature 代码需按 HDRP 资源与生命周期重新组织。

Custom Pass 前后读取的 scene color 可能分别处于不同曝光或后处理阶段。测试时先输出原输入，再逐项添加效果，确认颜色空间和预曝光关系。

## 相机堆栈与分辨率

### 相机角色过滤

Base/Overlay、反射、预览和 Scene View 相机可能重复触发 feature。每个通道应明确接受哪些相机，历史按相机或视图保存。XR 单通道实例化还要求正确的数组切片和屏幕坐标宏。

### 有效视口与纹理尺寸

动态分辨率降低后，画面右侧为什么会混入旧像素？假设 RTHandle 分配宽度为 1920，当前视口左对齐，只写入前 1536 列。横向 UV 从 0 扫到 1 会读到右侧未写入的 384 列。有效宽度占比为 `1536/1920=0.8`，源图采样坐标要映射到这段范围内。

实际映射还要考虑视口原点、XR 切片和缩放约定。使用对应的 Blitter 路径时，先确认接口已应用哪些视口变换。若传入的 UV 已经缩放，再乘一次 0.8 就会裁掉部分有效画面。

动态分辨率还会改变逻辑输出尺寸。分别检查 TAA 和超分通道的输入、输出分辨率，根据各自算法和资源描述决定是否重建历史。

下方 HLSL 代码片段以 Blitter 传入的归一化纹理坐标 `uv`、纹理纹素尺寸 `_BlitTexture_TexelSize` 与有效视口比例 `_ValidViewportScale`（例如 `1536/1920 = 0.8`）为输入，演示在 XR 单通道数组纹理下对有效视口半像素内收钳位采样，防止未写入的填充列在双线性过滤时渗入画面。

*将 XR 颜色采样限制在有效视口内（HLSL 片段）*

```hlsl
// @title: 有效视口内收钳位 | 避免未写入填充列被双线性采样渗入
#include "Packages/com.unity.render-pipelines.universal/ShaderLibrary/Core.hlsl"
#include "Packages/com.unity.render-pipelines.core/Runtime/Utilities/Blit.hlsl"

float2 _ValidViewportScale; // 有效视口宽/高与 RTHandle 分配宽/高之比，如 (0.8, 1.0)

half4 FragSampleActiveViewport(Varyings input) : SV_Target
{
    UNITY_SETUP_STEREO_EYE_INDEX_POST_VERTEX(input);
    // Blitter 顶点阶段已应用单次视口缩放，片元阶段仅做半纹素内收边界钳位
    float2 halfTexel = 0.5 * _BlitTexture_TexelSize.xy;
    float2 uvMin = halfTexel;
    float2 uvMax = max(uvMin, _ValidViewportScale - halfTexel);
    float2 safeUV = clamp(input.texcoord, uvMin, uvMax);

    half4 sceneColor = SAMPLE_TEXTURE2D_X(_BlitTexture, sampler_LinearClamp, safeUV);
    return sceneColor;
}
```

为什么要向内收半个纹素？仍取宽 1920 的纹理，采样器在第 i 个纹素中心的横坐标为 `(i+0.5)/1920`。最后一个有效中心在 `1535.5/1920`。若把上限直接设成 0.8，换算到以中心为整数的坐标就是 `0.8×1920−0.5 = 1535.5`，恰好落在有效列 1535 和无效列 1536 的中点。假设前者为白、后者为黑，双线性采样可能读到半灰。

视口若从第 100 列开始，同样宽 1536，首尾中心就要改为 `100.5/1920` 和 `1635.5/1920`。上面代码假定左上角为原点。只修缩放而不加偏移，会让整幅画面错开 100 列。

## 设置与构建

| 配置 | 影响 | 核验方式 |
|---|---|---|
| Renderer 路径 | 前向、Forward+、延迟及资源需求 | 检查实际 renderer data 和捕获通道 |
| HDR / MSAA | 颜色格式、样本数、resolve | 查看相机目标与实际附件 |
| Depth / Opaque texture | 预通道或拷贝 | 查 Frame Debugger 生成和消费者 |
| Render Graph / Compatibility | 记录 API 与资源管理 | 在两种路径分别回归 |
| 关键字与 stripping | 可用变体和首次使用 | 构建日志、真机材质及 PSO 记录 |

若编辑器中能看到效果，构建后却消失，先核对当前质量档实际选用的管线资产和 Renderer Data。确认通道已入队后，再检查材质关键字对应的着色器变体是否在构建时被剥离。

## 验证方法

建立一个不透明网格、透明网格、主光与一盏附加光的场景。分别切换渲染路径、深度纹理、MSAA 和后处理，记录 Frame Debugger 通道与资源。再加入 Overlay、反射相机和动态分辨率，检查通道重复和历史串相机。

Development 构建用于定位，发布配置用于最终成本测量。记录包版本、图形 API、设备、画质和捕获日期。

**试一试**　动态分辨率把宽度降到 1536，但 RTHandle 仍按 1920 分配，为什么直接把 UV 从 0 扫到 1 会出现右边缘脏边？

> [!question]- 展开看推理
> 右侧 384 列没有被写入，双线性采样在 0.8 附近会同时取到有效列 1535 和无效列 1536 的中点值，需要把采样范围钳到有效视口并再内收半个纹素。

## 相关主题

**接着读**　[[22_渲染引擎实现/URP Render Graph自定义Pass|URP 渲染图的自定义通道]]　·　[[00_知识库说明/知识地图#在引擎中加入效果|回到专题自测]]

- [[22_渲染引擎实现/引擎渲染扩展导读|引擎渲染扩展导读]]
- [[22_渲染引擎实现/URP Render Graph自定义Pass|URP Render Graph自定义Pass]]
- [[13_渲染架构/Forward Rendering与Forward+|Forward Rendering与Forward+]]
- [[13_渲染架构/Deferred Rendering|Deferred Rendering]]

## 参考资料

- [Unity 6 URP](https://docs.unity3d.com/6000.0/Documentation/Manual/urp/urp-introduction.html)，管线配置与资源。
- [Unity ScriptableRenderContext](https://docs.unity3d.com/6000.0/Documentation/ScriptReference/Rendering.ScriptableRenderContext.html)。
- [Unity 6000.0 Render Graph通道声明](https://docs.unity3d.com/6000.0/Documentation/Manual/urp/render-graph-write-render-pass.html)，`UseTexture`、`SetRenderAttachment`与执行回调。
- Unity Graphics 包源码，`UniversalRenderPipeline.cs`、`UniversalRenderer.cs`、`ScriptableRenderer.cs`。
- [Unity 6 URP Render Graph](https://docs.unity3d.com/6000.0/Documentation/Manual/urp/render-graph.html)　记录与执行模型、相机资源的交接方式。
