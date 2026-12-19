# Unreal RDG Pass实现

*[[00_知识库说明/知识地图#在引擎中加入效果|在引擎中加入效果专题]]　·　入门读 [[22_渲染引擎实现/引擎渲染扩展导读|引擎渲染扩展导读]]*

在 Unreal 里给场景颜色做一次亮度调整，**计算着色器**读入纹理 A，把结果写到 B。后面的合成通道如果仍然读取 A，画面就不会改变。若 B 只是临时纹理，写入也没有其他可观察结果，这次计算甚至可能被剔除。RDG 的整套设计就围绕这一点：它不看你写了什么代码，只看你在参数结构里声明了哪些资源。

渲染依赖图（RDG）根据通道参数追踪读写。声明 A 为输入、B 为可写资源，图就能知道这次计算依赖谁。让合成通道读取 B，图才知道结果要留到什么时候。

下文采用 UE 5.4 的 `AddPass` 和着色器参数接口。代码片段位于渲染器内部，项目需要提供模块依赖和着色器类型注册。沿图从合成回查 B，再找到生成它的计算通道。

顺着实现往下推，让"改了没效果"或"边缘画成了花边"的四个关节是：

1. **输入输出没有进参数结构**：资源藏在全局状态里，图看不到访问，依赖与回收判断都会错。
2. **17×9 这种非 8 整除尺寸**：`ceil(17/8)×ceil(9/8)=3×2` 组共 384 个线程，其中 153 个在有效像素内，剩下 231 个要靠边界判断退出。
3. **回调抓错了捕获方式**：按引用捕获局部变量会在执行前失效，两眼共用可变对象会互相覆盖强度。
4. **写回正在读的输入**：描边时像素 3 要查像素 2 的旧遮罩，若线程直接写回输入，结果就随线程先后变化。

下面从计算通道示例开始。

```mermaid
flowchart LR
    R["资源来源\n(图内创建 / RegisterExternalTexture)"] --> P["参数结构与声明\n(AllocParameters + SRV/UAV 宏)"]
    P --> A["AddPass 记录\n(按值捕获参数 + 绑定回调)"]
    A --> C["RDG 编译阶段\n(依赖推导 / 自动 Barrier / 剔除 / 别名)"]
    C --> E["执行回调\n(解析 RHI 资源 + Dispatch / Draw)"]
    E --> O["输出出口\n(后续 Pass 消费 / QueueTextureExtraction)"]
```

*图 1　RDG 通过参数识别输入输出，编译后运行回调，结果由后续通道读取或提取到图外。*

## 从调亮整幅画面到只画角色边缘

先让下方示例逐像素读 A、写 B。把亮度乘数设为 1，逐点核对相同格式下的输入输出。再把乘数改为 0.5，确认下游读到变暗的 B。这样就能先查清结果交给了谁，再引入 [[22_渲染引擎实现/引擎渲染扩展导读|描边需要的遮罩]]。

换成描边时，给参数结构再加一个只读的遮罩纹理参数，绑定本视图的遮罩 M，让计算着色器读取中心和邻居。若每个线程把结果直接写回正在读取邻域的 M，后启动的线程可能读到已经改过的邻居。保留 M 只读，把颜色写进 B，就能让所有线程看到同一条边。用七格遮罩 `0 0 1 1 1 0 0` 验证，按从 1 开始的编号，水平外轮廓应只改动第 2、6 格。测试时让上下相邻行重复这份遮罩，并在有效视口内取样。

## 计算通道示例

输入与输出是 RDG 纹理，计算 Shader 的参数结构已声明对应 SRV/UAV。输出需要被后续通道读取或按引擎接口导出。

*绑定 RDG 纹理视图并调度计算通道（C++ 片段）*

```cpp
// @title: 计算通道记录 | 参数结构声明输入纹理与输出 UAV
FExampleCS::FParameters* parameters =
    graphBuilder.AllocParameters<FExampleCS::FParameters>();
parameters->InputTexture = inputTexture;
parameters->OutputTexture =
    graphBuilder.CreateUAV(FRDGTextureUAVDesc(outputTexture));
TShaderMapRef<FExampleCS> shader(view.ShaderMap);
FComputeShaderUtils::AddPass(
    graphBuilder,
    RDG_EVENT_NAME("ExampleCompute"),
    shader,
    parameters,
    groupCount);
```

输出参数需使用 RDG UAV 宏声明，输入使用对应纹理或 SRV 宏。宏中的资源类型决定图看到的访问。把资源藏在不受图跟踪的全局状态里，可能使依赖和回收判断错误。

## 参数布局与线程覆盖

### 着色器参数声明

以下是 UE5.4 风格的参数结构片段，放在`FGlobalShader`派生类型中。输入为单采样二维纹理，输出为支持UAV的浮点RGBA纹理。`Extent`使用像素单位，二者尺寸一致。模块、生成Shader类型与虚拟Shader路径注册仍由宿主提供。

*声明纹理参数并计算线程组数（C++ 片段）*

```cpp
// @title: 参数结构与线程组数 | 8×8 向上取整覆盖整张纹理
// 输出宽高以纹素为单位。
BEGIN_SHADER_PARAMETER_STRUCT(FParameters, )
    SHADER_PARAMETER(FIntPoint, Extent)
    SHADER_PARAMETER_RDG_TEXTURE(Texture2D, InputTexture)
    SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D<float4>, OutputTexture)
END_SHADER_PARAMETER_STRUCT()
// 每组8×8线程，向上取整覆盖完整纹理。
parameters->Extent = outputTexture->Desc.Extent;
FIntVector groupCount = FComputeShaderUtils::GetGroupCount(
    parameters->Extent, FIntPoint(8, 8));
```

### 线程组与有效像素

与之对应的 HLSL 代码片段直接展开一次读写。它假设输入含有效颜色，输出每个像素只有一个写者，坐标不涉及滤波和UV缩放。

*排除越界线程并写入缩放后的颜色（HLSL 片段）*

```hlsl
// @title: 计算着色器入口 | SV_DispatchThreadID 越界即返回
Texture2D<float4> InputTexture;
RWTexture2D<float4> OutputTexture;
int2 Extent;
[numthreads(8, 8, 1)]
void MainCS(uint3 tid : SV_DispatchThreadID)
{
    if (any(tid.xy >= uint2(Extent))) return;
    float4 value = InputTexture.Load(int3(tid.xy, 0));
    OutputTexture[tid.xy] = float4(value.rgb * 0.5, value.a);
}
```

17×9输出需要`ceil(17/8)×ceil(9/8)=3×2`组，共384个线程，其中153个在有效像素内，231个通过边界判断退出。宽度为17时，需要3组线程，最后一组只有一个有效横坐标。没有边界判断就会访问目标外区域。组数向下取整则会漏掉最后一列。先用17×9输入验证边缘，再用逐像素编号图检查映射，能把dispatch范围错误与颜色算法错误分开。

这里把RGB乘0.5只是便于辨认输出的数值操作，尚未定义曝光与色调映射阶段。真正的相机效果要把输出交给后续颜色通道，离线测试则用`QueueTextureExtraction`保存结果。提取指针的存储位置必须活到图执行完毕。

把同一段计算扩展到描边时，多了一个容易忽略的读者。像素 3 要查像素 2 的旧遮罩。若让每个线程把轮廓直接写回输入，结果会随线程先后变化。

```text
旧遮罩             1 0 0
各自读取旧遮罩     0 1 0
先把第 1 格写成 0  0 0 0    第 2 格再也找不到原先的邻居
```

这里按一维外轮廓规则计算，越界视为零。即使每个输出只有一个写者，它也可能覆盖其他线程尚未读取的输入。让 RDG 分别声明只读遮罩和可写结果，可以保留整张旧图。若改用组共享内存缓存邻域，还要加载组边界外的纹素。组内同步不能约束另一组何时覆盖输入，带组同步的版本也要重审上面的越界提前返回。

## 参数、引用与执行回调

### 回调捕获与对象寿命

假设左眼记录通道时把 `strength` 设为 0.5。若回调按引用捕获局部变量，等它执行时记录函数可能已经返回。若改成两眼共用的可变对象，右眼随后把强度设成 0.8，又会覆盖左眼要读的值。

为每个视图用 `GraphBuilder.AllocParameters` 分配参数，把强度写进各自的结构。其他短小数据可以按值捕获，需要长期引用的对象则要保证活到图执行完成。底层 RHI 资源在 RDG 允许的执行范围内解析。

### 执行类型与队列

`ERDGPassFlags::Compute`、Raster、Copy 与 AsyncCompute 表示执行类型。异步标记能否带来性能收益取决于实际资源依赖图是否允许重叠以及目标平台硬件支持。GPU 资源与 CPU 对象寿命仍要分别管理。

## 导入与导出

已有历史或外部纹理可以注册为 external resource，使图知道访问关系。导出结果需使用对应提取接口，在图执行后获得外部所有者可保存的引用。下一帧再导入，并检查描述变化与历史有效性。

外部资源、显式副作用和提取结果均可构成有效输出，RDG 在判定剔除时会综合检查所有可供外部读取的结果，即使没有后续通道直接采样也可能保留该通道。调试时先检查图对输出的可观察性，再考虑禁用剔除定位。

## 光栅通道

Raster 通道参数声明颜色与深度附件及 load/store，回调设置 viewport 并执行绘制。参数结构中无实际使用的资源应按引擎工具清理，避免假依赖阻止剔除、合并或内存回收。

网格通道与全屏通道共享附件，但网格处理器的筛选、排序和 Shader 选择属于另一个层次。RDG 严格依据参数结构中的显式声明管理资源依赖与屏障，未在参数中声明的隐式访问无法被图自动追踪。

## 成本和故障

资源声明过宽会延长寿命，阻止复用并增加屏障。声明不足会导致数据竞争或未初始化读取。人为用所有阶段屏障掩盖错误，可能让输出正确但关键路径串行。

图内别名、异步和剔除应分别开关测试。模式变化时输出不同，优先查初始化、捕获对象寿命、读写范围和外部副作用。

| 常见故障现象 | 典型根因 | RDG 诊断开关与验证手段 | 修正方法 |
|---|---|---|---|
| 通道在 GPU 捕获中完全消失 | 输出无后续通道消费，且未注册外部出口或提取 | 检查图依赖图谱，临时关闭 RDG 剔除对照 | 接入真实消费者或 `QueueTextureExtraction`，保持外部指针存活至执行完毕 |
| 纹理右侧或底边漏写 / 越界 | 线程组数量向下取整，或 HLSL 缺少边界裁剪 | 用 17×9 等非 8 整除尺寸及逐像素编号图测试 | 使用 `GetGroupCount` 向上取整并在核函数入口执行 `any(tid.xy >= Extent)` 返回 |
| 回调读到悬空值或混用其他视图的参数 | Lambda 按引用捕获局部栈变量或读取共享可变对象 | 审查 Lambda 捕获列表与 `AllocParameters` 分配 | 参数统一由图分配器持有，标量与状态快照按值捕获 |
| 画面闪烁、脏数据或竞态撕裂 | 隐式访问未声明入参数结构，或跨帧历史未注册 | 分别关闭资源别名与 `AsyncCompute` 定位差异 | 所有 SRV/UAV/附件显式声明，跨帧历史用 `RegisterExternalTexture` 导入 |
| 关键路径串行或显存峰值过高 | 参数声明过宽或残余无用资源延长寿命与屏障 | 观察 RDG Viewer 资源寿命条与自动 Barrier 分布 | 清理未使用的绑定字段，按实际读写阶段收窄访问声明 |

## 验证方法

- 为每帧输入写入编号，输出可视化编号和 Shader 结果。
- 将输出接入明确消费者，再通过图调试工具检查依赖。
- 关闭剔除、别名和异步分别复现，记录哪个开关改变错误。
- 在图外提取历史，连续切换相机尺寸并检查重建。
- 查看 UAV 写后读、资源格式、group count 与边界裁剪。

### 单独检查计算着色器

[编译脚本](../examples/revision_22_26/verify.py) 会提取 `MainCS`，用 DXC 按 `cs_6_0` 编译。[结果记录](../examples/revision_22_26/results.json) 中可查工具版本。这个步骤只检查 HLSL 入口。若着色器能编译但画面不变，仍要在 UE 中核对参数绑定、线程组数和合成通道的输入。

## 相关主题

**试一试**　计算通道把结果写进新纹理，后续合成却还在读旧纹理。为什么抓帧里可能找不到这次计算？

> [!question]- 展开看推理
> 新结果没有被使用。没有导出或其他副作用时，渲染依赖图可能把这次计算剔除。

[[00_知识库说明/知识地图#在引擎中加入效果|返回专题，选择其他读法]]

- [[22_渲染引擎实现/Unreal渲染帧组织|Unreal渲染帧组织]]
- [[13_渲染架构/Render Graph|Render Graph]]
- [[13_渲染架构/GPU同步与屏障|GPU同步与屏障]]

## 参考资料

- [Epic Render Dependency Graph](https://dev.epicgames.com/documentation/en-us/unreal-engine/render-dependency-graph-in-unreal-engine?application_version=5.4)，Shader Parameter Structs、Resource Lifetimes和External Resources章节，参数、通道、外部资源与调试。
- UE5 源码，`RenderGraphBuilder.h`、`RenderGraphResources.h`、`RenderGraphUtils.h`。使用项目相同版本核对。
- [Unreal引擎 RenderGraph 源码剖析](https://zhuanlan.zhihu.com/p/702354878)　RDG 通道注册、依赖构建与资源分配的源码侧说明。
- [UE5 Render Dependency Graph 实用指南](https://zhuanlan.zhihu.com/p/831482785)　参数宏、UAV/SRV 声明与通道接入的实战用法。
