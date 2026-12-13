# Unreal RDG Pass实现

计算着色器写出了纹理，画面却没有变化。先查 RDG 参数里声明了哪些读写，再确认输出能否沿依赖传到最终颜色。

假设有 2 个通道，计算通道把颜色从 A 写到 B，合成通道仍读取 A。此时 B 有 1 个写入者、0 个读取者。
若 B 只在图内使用，写入也没有其他副作用，计算通道就可能被剔除。让合成通道读取 B，图中才出现这条依赖。

## 适用范围

采用 UE5.4 RDG 官方文档的参数和 AddPass 模型，核对日期为 2026-10-22。示例为 Renderer 内部通道片段，Shader 类型注册、模块依赖和实际组数由项目提供。完整编译需对应版本源码环境。

先从输出端反查哪些步骤使用了计算结果，再对照参数结构和执行回调，确认每次资源访问都已声明。

```mermaid
flowchart LR
    R["资源来源\n(图内创建 / RegisterExternalTexture)"] --> P["参数结构与声明\n(AllocParameters + SRV/UAV 宏)"]
    P --> A["AddPass 记录\n(按值捕获参数 + 绑定回调)"]
    A --> C["RDG 编译阶段\n(依赖推导 / 自动 Barrier / 剔除 / 别名)"]
    C --> E["执行回调\n(解析 RHI 资源 + Dispatch / Draw)"]
    E --> O["输出出口\n(后续 Pass 消费 / QueueTextureExtraction)"]
```

*Fig. 01 · 流程图：RDG 通过参数识别输入输出，编译后运行回调，结果由后续通道读取或提取到图外。*

## 计算通道示例

输入与输出是 RDG 纹理，计算 Shader 的参数结构已声明对应 SRV/UAV。输出需要被后续通道读取或按引擎接口导出。

```cpp
// @title: 绑定 RDG 纹理视图并调度计算通道 | C++ 机制片段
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

输出参数需使用 RDG UAV 宏声明，输入使用对应纹理或 SRV 宏。宏中的资源类型决定图看到的访问；把资源藏在不受图跟踪的全局状态里，可能使依赖和回收判断错误。

## 参数布局与线程覆盖

### 着色器参数声明

以下是 UE5.4 风格的参数结构片段，放在`FGlobalShader`派生类型中。输入为单采样二维纹理，输出为支持UAV的浮点RGBA纹理；`Extent`使用像素单位，二者尺寸一致。模块、生成Shader类型与虚拟Shader路径注册仍由宿主提供。

```cpp
// @title: 声明纹理参数并计算线程组数 | C++ 机制片段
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

与之对应的 HLSL 机制片段直接展开一次读写。它假设输入含有效颜色，输出每个像素只有一个写者，坐标不涉及滤波和UV缩放：

```hlsl
// @title: 排除越界线程并写入缩放后的颜色 | HLSL 机制片段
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

17×9输出需要`ceil(17/8)×ceil(9/8)=3×2`组，共384个线程，其中153个在有效像素内，231个通过边界判断退出。宽度为17时，需要3组线程，最后一组只有一个有效横坐标。没有边界判断就会访问目标外区域；组数向下取整则会漏掉最后一列。先用17×9输入验证边缘，再用逐像素编号图检查映射，能把dispatch范围错误与颜色算法错误分开。

这里把RGB乘0.5只是便于辨认输出的数值操作，尚未定义曝光与色调映射阶段。真正的相机效果要把输出交给后续颜色通道，离线测试则用`QueueTextureExtraction`保存结果；提取指针的存储位置必须活到图执行完毕。

## 参数、引用与执行回调

### 回调捕获与对象寿命

设记录函数在 CPU 时刻0建立局部参数`strength=0.5`，时刻1返回，图在时刻2才执行回调。按引用捕获strength就指向已结束寿命的栈存储；按值把0.5放进图分配的参数，才使回调读取这次记录的值。长期共享对象同样存在并发写覆盖风险：若另一视图在时刻 1.5 将其改写为 0.8，本视图在时刻 2 执行时会读到串味参数。

记录通道的函数返回以后，回调可能还没执行。若它按引用捕获了局部栈对象，执行时引用就可能失效。参数使用graph allocator，让内存覆盖图执行；其他数据按值捕获或交给明确的长期所有者。RHI资源也在RDG允许的执行范围解析。

### 执行类型与队列

`ERDGPassFlags::Compute`、Raster、Copy 与 AsyncCompute 表示执行类型。异步标记能否带来性能收益取决于实际资源依赖图是否允许重叠以及目标平台硬件支持。GPU 资源与 CPU 对象寿命仍要分别管理。

## 导入与导出

已有历史或外部纹理可以注册为 external resource，使图知道访问关系。导出结果需使用对应提取接口，在图执行后获得外部所有者可保存的引用。下一帧再导入，并检查描述变化与历史有效性。

外部资源、显式副作用和提取结果均可构成有效输出，RDG 在判定剔除时会综合检查所有可观察出口，即使没有后续通道直接采样也可能保留该通道。调试时先检查图对输出的可观察性，再考虑禁用剔除定位。

## 光栅通道

Raster 通道参数声明颜色与深度附件及 load/store，回调设置 viewport 并执行绘制。参数结构中无实际使用的资源应按引擎工具清理，避免假依赖阻止剔除、合并或内存回收。

网格通道与全屏通道共享附件，但网格处理器的筛选、排序和 Shader 选择属于另一个层次。RDG 严格依据参数结构中的显式声明管理资源依赖与屏障，未在参数中声明的隐式访问无法被图自动追踪。

## 成本和故障

资源声明过宽会延长寿命，阻止复用并增加屏障。声明不足会导致数据竞争或未初始化读取。人为用所有阶段屏障掩盖错误，可能让输出正确但关键路径串行。

图内别名、异步和剔除应分别开关测试。模式变化时输出不同，优先查初始化、捕获对象寿命、读写范围和外部副作用。

| 常见故障现象 | 典型根因 | RDG 诊断开关与验证手段 | 修复边界与契约要求 |
|---|---|---|---|
| 通道在 GPU 捕获中完全消失 | 输出无后续通道消费，且未注册外部出口或提取 | 检查图依赖图谱，临时关闭 RDG 剔除对照 | 接入真实消费者或 `QueueTextureExtraction`，保持外部指针存活至执行完毕 |
| 纹理右侧或底边漏写 / 越界 | 线程组数量向下取整，或 HLSL 缺少边界裁剪 | 用 17×9 等非 8 整除尺寸及逐像素编号图测试 | 使用 `GetGroupCount` 向上取整并在核函数入口执行 `any(tid.xy >= Extent)` 返回 |
| 回调读到悬空值或跨视图串味 | Lambda 按引用捕获局部栈变量或读取共享可变对象 | 审查 Lambda 捕获列表与 `AllocParameters` 分配 | 参数统一由图分配器持有，标量与状态快照按值捕获 |
| 画面闪烁、脏数据或竞态撕裂 | 隐式访问未声明入参数结构，或跨帧历史未注册 | 分别关闭资源别名与 `AsyncCompute` 定位差异 | 所有 SRV/UAV/附件显式声明，跨帧历史用 `RegisterExternalTexture` 导入 |
| 关键路径串行或显存峰值过高 | 参数声明过宽或残余无用资源延长寿命与屏障 | 观察 RDG Viewer 资源寿命条与自动 Barrier 分布 | 清理未使用的绑定字段，按实际读写阶段收窄访问声明 |

## 验证方法

- 为每帧输入写入编号，输出可视化编号和 Shader 结果。
- 将输出接入明确消费者，再通过图调试工具检查依赖。
- 关闭剔除、别名和异步分别复现，记录哪个开关改变错误。
- 在图外提取历史，连续切换相机尺寸并检查重建。
- 查看 UAV 写后读、资源格式、group count 与边界裁剪。

## 编译证据

2026-10-22运行[verify.py](../examples/revision_22_26/verify.py)，从本页提取`MainCS`，DXC以`cs_6_0`编译通过；[结果记录](../examples/revision_22_26/results.json)包含工具版本。命令为`python 知识库/examples/revision_22_26/verify.py`。此检查只证明HLSL语法与入口可编译，UE参数绑定、模块编译、dispatch与输出消费尚未运行。

## 相关主题

- [[22_渲染引擎实现/Unreal渲染帧组织]]
- [[13_渲染架构/Render Graph]]
- [[13_渲染架构/GPU同步与屏障]]

## 参考资料

- [Epic Render Dependency Graph](https://dev.epicgames.com/documentation/en-us/unreal-engine/render-dependency-graph-in-unreal-engine?application_version=5.4)，Shader Parameter Structs、Resource Lifetimes和External Resources章节，参数、通道、外部资源与调试。
- UE5 源码：`RenderGraphBuilder.h`、`RenderGraphResources.h`、`RenderGraphUtils.h`；使用项目相同版本核对。
