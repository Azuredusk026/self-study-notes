# Shader Variant管理

*[[00_知识库说明/知识地图#着色器与绘制状态|着色器与绘制状态专题]]　·　入门读 [[03_Shader编程/Shader接口与数据流|着色器接口与数据流]]*

角色平时穿普通外套，进入剧情才开启湿润高光。编辑器里切换正常，打包后高光却消失了。另一台设备上，高光能显示，第一次出现时画面却卡了一下。这两个现象对应着色程序从构建到运行的不同阶段：前者是**变体在构建期被剥掉了**，后者是**变体还在，但第一次绘制要现造管线**。把这两件事混在一起查，往往查一天也查不出结论——先分清是哪一段丢了东西，排查范围立刻缩到一半。

同一份 Shader 源码可以根据编译时开关生成多个程序，每种组合叫一个**变体**（Variant）。构建时要保留剧情会用到的组合。运行时还要把程序与顶点布局、渲染目标格式等状态组合成可用的管线对象（PSO）。本文约定：$n$ 个互相独立的二元 Feature 产生 $2^n$ 个理论组合，多个 Pass、多个平台、多个质量档位都作为乘积因子；"变体"指编译产物，"变体键"指用来标识某一组合的元组，两者不要混用。

顺着"为什么会缺、怎么补回来"这条主线，全文依次拆解四个环节：

1. **六个开关怎么长到 768 份**：$2^6=64$ 再乘 4 个 Pass 与 3 个平台后的候选规模，以及哪些功能其实没必要在阴影通道里区分。
2. **剧情会打开、材质默认关闭的开关会被谁剥掉**：`multi_compile` 与 `shader_feature` 的剥离依据不同，脚本启用的关键字可能根本没有打过包。
3. **包里恰好四个组合仍可能配错**：合法组合共四种、产物也是四项，为什么低画质带线性雾这种错配能骗过只比关键字集合的检查。
4. **字节码有了仍会卡第一次**：Warmup 能提前触发管线准备，却分属驱动层与引擎层两个独立的缓存。

## 着色程序构建

```mermaid
flowchart LR
    Src["Shader 源码"] --> Pre["预处理与宏展开"]
    Pre --> Gen["引擎生成 Pass / 平台代码"]
    Gen --> IR["前端编译至中间表示"]
    IR --> ISA["平台后端或驱动<br/>生成 GPU 指令"]
    ISA --> PSO["创建 Pipeline State"]
```

## Variant 和 Permutation

假设有 6 个互相独立的二元 Feature，理论组合数是 $2^6 = 64$；若再乘上 4 个 Pass 与 3 个平台，就会扩展到 768 个候选变体。如果每组 Keyword 有不同选项，组合数是各组数量的乘积。

变体组合仅由参与编译期 Keyword/Permutation 的条件展开；源码中普通的运行时 `if` 分支保留在同一程序内部，十个运行时 `if` 只对应单个编译变体。

这里假设六个功能对所有 Pass 和平台都有效。若湿润高光只影响颜色，阴影通道就不必区分开关状态。把两种互斥的雾模式连同无雾放在同一组选项里，也能避免生成两种雾同时开启的组合。

## 动态分支与编译变体

| 选择 | 优点 | 代价 |
|---|---|---|
| 编译变体 | 当前程序没有未选功能代码，可做更强编译优化 | 编译、包体、内存和预热压力 |
| 运行时分支 | 减少程序数量，功能组合简单 | 可能增加指令、寄存器和 Wave 发散 |
| 分拆 Shader | 责任清楚，变体更少 | 材质和管线管理更复杂，可能破坏共享 |

把许多功能写进统一的 Ubershader 后，仍然可以按功能编译静态变体，或者让同一个程序按参数分支。选择时要看条件在一次绘制中是否一致、两条路径各要做多少工作，以及静态展开后程序一共有多少份。

拿 [[03_Shader编程/Shader接口与数据流|棋盘的 UV 调试开关]] 做一次小构建。假设颜色通道有"显示 UV"和"正常着色"两种编译选项，湿润高光也有开关。完整组合有四种。显示 UV 时根本不会求高光，若把两个调试组合合并成同一个程序，颜色通道只需三种。阴影通道只画不透明轮廓，两种开关都用不到，再加一种即可。

先给这四种程序各列一条会触发它的绘制。若调试只在编辑器开放，发布版还可以去掉显示 UV 的程序。若剧情会打开湿润高光，就要让构建过程看见这条需求。复现时先验证发布包能选中高光程序，再分开记录第一次和第二次绘制的耗时，才能判断是否还要预热。

## Unity 中的 `multi_compile`

`multi_compile` 用于运行时可能出现的 Keyword 组合。构建时通常先生成声明的全部组合，再由构建剥离规则删除确认未使用的组合。

全局光照或玩法脚本可能随时切换的选项，通常要覆盖材质当前状态之外的组合。构建剥离仍然能移除这些变体。

## Unity 中的 `shader_feature`

`shader_feature` 更适合由材质决定的功能。构建系统可以根据项目中使用该 Shader 的材质剥离未使用组合。

风险：运行时通过脚本启用一个构建时没有被任何已收集材质使用的 Keyword，目标变体可能已经被剥离。

下面分别用全局编译选项、材质局部关键字和运行时标志控制功能。`local` 限制关键字作用范围，组合是否进入构建还取决于使用情况和剥离规则。

```hlsl
// @title: 三类开关并列 | multi_compile 全局 / shader_feature_local 材质 / 运行时标志位
// 全局引擎状态：运行时按场景灯光切换，构建阶段保留对应组合
#pragma multi_compile _ _MAIN_LIGHT_SHADOWS _MAIN_LIGHT_SHADOWS_CASCADE
// 材质静态特性：按材质实际引用剥离，并限制在 Shader 本地关键字空间
#pragma shader_feature_local _NORMALMAP
#pragma shader_feature_local_fragment _ALPHATEST_ON

cbuffer UnityPerMaterial
{
    float4 _BaseColor;
    float  _Cutoff;
    uint   _MaterialFlags; // 位 0: 细节法线，位 1: 自发光（规避变体数翻倍）
};

float3 ApplyOptionalSurfaceFlags(float3 color, float3 emission)
{
    if ((_MaterialFlags & 2u) != 0u)
        color += emission;
    return color;
}
```

## Unreal 的变体构成

在 Unreal 中可以先按平台、材质静态参数、顶点工厂和着色器类型估算候选数量。

```text
# @title: Unreal 材质变体候选上界 | 四个维度相乘给出估计值
材质相关候选组合上界 =
  ShaderPlatform 数
  × (母材质数 × 每个母材质的静态开关组合 × 材质质量级别数)
  × (VertexFactory 数 × 其静态开关组合)
  × (ShaderType 数 × 其静态开关组合)
```

乘积给出候选上界。引擎会先过滤不适用的组合，Shader Library 还可以对相同编译结果去重。全局 Shader 有各自的置换条件。

- **ShaderPlatform**：引擎的目标着色平台枚举，综合图形后端与目标能力。Cook 时为所有支持平台各生成一份，运行时由 RHI 决定用哪一份；
- **材质静态开关与质量级别**：美术在材质图中设置，Cook时按实际材质静态参数集合与编译策略生成所需组合；
- **VertexFactory**：决定顶点数据如何进入 Shader。VF类型与其编译条件共同影响可用Shader组合；
- **ShaderType**：Base Pass、Shadow Depth 等不同 Pass 使用不同 Shader 类，同样支持静态开关。

调节外套颜色或粗糙度这类动态参数通常只会更新输入。若增加一个两种状态都要用的静态开关，受它影响的程序数可能翻倍。

### 内存与包体构成

| 占用项 | 性质 | 说明 |
|---|---|---|
| ShaderMap 与Shader元数据 | CPU内存 | 按加载范围、对象数量和序列化结构测量 |
| Shader字节码与压缩库 | 包体及加载内存 | 格式与解压驻留依赖平台和构建配置 |
| 反射与资源绑定信息 | CPU内存 | 使用生成映射还是运行时反射由后端决定 |
| PSO及驱动对象 | CPU/驱动内存 | 缓存创建、保留和淘汰策略分别统计 |

精简静态开关和材质 Usage 可以减少编译工作。压缩 Shader Library 主要节省磁盘空间，加载后仍有解压成本。按机型拆包和按场景加载则能减少设备实际拿到或同时驻留的程序。

## 变体收集范围

扫描当前打开场景的材质，只能覆盖静态可见的一部分。还可能遗漏：

- Addressables、AssetBundle 或 DLC 中的材质；
- 运行时实例化的 Prefab；
- 脚本动态开启的 Keyword；
- 粒子、UI、后处理和引擎内部 Pass；
- 不同 Quality、Lightmap、Fog、Shadow、XR 组合；
- 编辑器没直接引用，但运行时按名称加载的 Shader。

## 剥离流程

回到剧情里的外套。若 `_EXPENSIVE_FEATURE` 由脚本开启，材质采集只能看到默认关闭的状态。把剧情脚本可能切换的两个状态和适用平台、质量档位一起列出来。只有某个平台的所有内容都禁用这个功能时，才能按该条件删掉开启态。

### Unity 构建时怎样删除变体

`IPreprocessShaders` 按 Shader 和 Pass 提供可修改的列表。下面的 `targetFeatureDisabled` 由目标构建配置提供，示例使用本地关键字，倒序删除避免遗漏相邻项。

```csharp
// @title: IPreprocessShaders 变体剥离 | 倒序删除避免漏掉相邻项
// Unity Editor接口片段；项目提供已验证的targetFeatureDisabled配置
class VariantStripper : IPreprocessShaders
{
    public int callbackOrder => 0;

    public void OnProcessShader(Shader shader, ShaderSnippetData snippet,
                                IList<ShaderCompilerData> data)
    {
        var keyword = new ShaderKeyword(shader, "_EXPENSIVE_FEATURE");
        for (int i = data.Count - 1; i >= 0; i--)
        {
            if (!data[i].shaderKeywordSet.IsEnabled(keyword)) continue;
            if (targetFeatureDisabled)
                data.RemoveAt(i);
        }
    }
}
```

### 留下四个组合就够了吗

一个 Pass 有阴影开关和三种雾模式，共有六种组合。假设只有在无雾时才能关闭阴影，合法组合有四种。开启阴影时保留全部三种雾模式，关闭阴影时只保留无雾。即使包里刚好有四项，也可能多留了一个带雾的关闭态，漏掉剧情需要的开启态。

比较玩法要求的集合和构建产物，可以找出具体缺少的组合。下面把关键字排序，避免同一组合因排列顺序不同而被重复计数。示例按单个着色阶段比较，合并多阶段时还应把阶段加入键。

```python
# @title: 变体键规范化 | 排序关键字消除集合顺序差异
from dataclasses import dataclass

@dataclass(frozen=True)
class VariantKey:
    shader: str
    pass_name: str
    platform: str
    quality: str
    keywords: tuple[str, ...]

def normalize_key(shader: str, pass_name: str, platform: str,
                  quality: str, keywords: set[str]) -> VariantKey:
    # 规范化关键字顺序，消除集合顺序差异造成的假阴性
    return VariantKey(shader, pass_name, platform, quality, tuple(sorted(keywords)))
```

`required` 记录每个组合对应的玩法或材质，`shipped` 来自构建结果。缺失项能指回受影响的内容。多出的项可能属于还没收集到的玩法，需要先查明来源。

```python
# @title: 集合差集检查 | 缺失集合 R-S 与多余候选 S-R
def verify_variant_coverage(
    required: dict[VariantKey, str],
    shipped: set[VariantKey],
) -> tuple[list[tuple[VariantKey, str]], set[VariantKey]]:
    # 计算缺失集合 R - S 与多余体积候选项 S - R
    missing = [(key, owner) for key, owner in required.items() if key not in shipped]
    extra = shipped - set(required.keys())
    return missing, extra

def assert_build_variants(required: dict[VariantKey, str], shipped: set[VariantKey]) -> dict:
    missing, extra = verify_variant_coverage(required, shipped)
    return {
        "passed": len(missing) == 0,
        "missing_count": len(missing),
        "missing_owners": [owner for _, owner in missing],
        "extra_candidates": len(extra),
    }
```

给 `normalize_key` 喂一组容易漏查的输入。固定 Shader、Pass 和平台，低画质需要无雾，高画质需要线性雾。若包里恰好是低画质带线性雾、高画质无雾，只比关键字集合，两边都有空集和 `FOG_LINEAR`，检查会通过。把画质也放进标识每个组合的**变体键**，两项需求就都匹配失败。

`verify_variant_coverage` 里的 `key not in shipped` 会带回两个受影响的内容名，反向做差也会留下两项。若两处场景共用同一个键，收集阶段可以给键关联一组场景名，再把它们合并成 `owner` 字符串。直接给字典里的同一项赋值两次，报表就只能指向最后出现的场景。

## ShaderVariantCollection 和 Warmup

Unity 的 Shader Variant Collection 可以记录一组 Shader、Pass 和 Keyword 组合，并请求 Warmup。

Warmup 的作用是提前触发部分 Shader/平台对象准备，减少第一次出现时的卡顿。但它有几个限制：

- 收集内容不完整仍会漏变体；
- 预热太多会增加启动时间和内存；
- 驱动层 Pipeline Cache 与引擎层 Shader 缓存分属两个独立层次；
- 不同 API、驱动和 Unity 版本的实际编译时机不同。

如果已经找到剧情所需的字节码，首次绘制仍可能需要创建 PSO。可以按场景分批调用预热，并分别计时加载期的预热和角色第一次出现时的绘制。每帧限制变体数量并不能保证固定的毫秒预算。

```csharp
// @title: 分批预热并计时 | WarmUpProgressively 控制单帧尖峰
using System.Diagnostics;
using UnityEngine;

struct WarmupTelemetry {
    public int warmedCount, frameSteps;
    public double shaderWarmupMs;
    public bool completed;
}

void StepVariantWarmup(
    ShaderVariantCollection collection, int variantsPerFrame, ref WarmupTelemetry telemetry) {
    if (collection == null || telemetry.completed) return;

    long startTick = Stopwatch.GetTimestamp();
    // 按单帧变体上限分批预热，控制加载阶段的单帧尖峰
    bool done = collection.WarmUpProgressively(Mathf.Max(1, variantsPerFrame));
    double elapsedMs = (Stopwatch.GetTimestamp() - startTick) * 1000.0 / Stopwatch.Frequency;

    telemetry.shaderWarmupMs += elapsedMs;
    telemetry.warmedCount = collection.warmedUpVariantCount;
    telemetry.frameSteps++;
    telemetry.completed = done;
}
```

再次播放剧情时，先看角色是否使用预期的关键字组合。缺少精确匹配时，Unity 可能选中相似变体，材质仍能正常着色。再比较冷启动和重复播放的帧时间，结合管线创建事件定位首次卡顿。

## 相关主题

**试一试**　湿润效果在发行包里一直不出现，另一台设备却只在第一次开启时卡顿。两者分别从哪里查？

> [!question]- 展开看推理
> 先检查发行包有没有保留对应变体，再查第一次绘制时是否创建管线。预热能提前承担创建开销，无法恢复已被裁掉的变体。

[[00_知识库说明/知识地图#着色器与绘制状态|返回专题，选择其他读法]]

- [[03_Shader编程/Shader接口与数据流|Shader接口与数据流]]
- [[22_渲染引擎实现/引擎渲染扩展导读|引擎渲染扩展导读]]
- [[23_引擎运行系统/资源依赖与异步加载|资源依赖与异步加载]]
- [[14_性能分析与优化/移动端渲染优化|移动端渲染优化]]
- [[14_性能分析与优化/PSO首次使用卡顿|首次创建管线时的卡顿]]
- [[22_渲染引擎实现/Unreal自定义Mesh Pass|Unreal自定义Mesh Pass]]

## 参考资料

- [Unity 6000.0 Introduction to shader variants](https://docs.unity3d.com/6000.0/Documentation/Manual/shader-variants.html)
- [Unity 6000.0 Strip shader variants](https://docs.unity3d.com/6000.0/Documentation/Manual/shader-variant-stripping.html)
- [Unity Shader变体管理最佳实践](https://zhuanlan.zhihu.com/p/1954851574976349034) 工程落地视角的关键字分组、剥离清单与预热策略。
- [优化UE5的PSO卡顿：FileCache，PreCache和异步PSO](https://zhuanlan.zhihu.com/p/1898646962561094034) 同一思路在 Unreal 管线状态缓存上的实现。
