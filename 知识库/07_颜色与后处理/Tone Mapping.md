# Tone Mapping

场景亮度可以远大于显示白色，直接Clamp会把亮部层次全部截掉。Tone Mapping用曲线压缩动态范围，再按明确色域和输出变换显示。曝光决定输入落在哪里，曲线决定这些值怎样分配对比。

## Tone Mapping

Tone Mapping 通过非线性曲线将场景 HDR 映射到显示设备能表达的范围，在有限动态范围内保留高光过渡与对比层次。

### Reinhard

简单形式：

$$
C_{out}=\frac{C}{1+C}
$$

对非负标量，曲线满足 $T(0)=0$、$T(1)=0.5$、$T(10)=10/11$，导数 $T'(C)=1/(1+C)^2>0$。高亮仍可区分，只是对比逐渐压缩。是否显得发灰还取决于曝光、中灰位置和显示编码，不能单由曲线名称判断。

### Filmic Curve

Filmic 曲线通常分为 Toe、Linear Section 和 Shoulder：

- Toe 控制暗部压缩；
- 中段保持主要对比；
- Shoulder 平滑压缩高亮，避免硬截断。

ACES 相关实时曲线通常是对 ACES 流程的近似或拟合，仅覆盖曲线映射环节；完整 ACES 色彩管理还包含输入色域转换与输出变换。使用时需要确认输入色域、输出变换和引擎实现。

### 亮度与颜色比例

逐通道映射会让三个通道以不同倍率压缩。例如 `(10,2,1)` 变为约 `(0.909,0.667,0.5)`，红绿比例由5变为约1.36。另一种演示模型先计算亮度 $Y$，再统一缩放 $C'=C\,T(Y)/Y$；对于Reinhard可简化为 $C'=C/(1+Y)$，在零亮度处直接避免除法。

统一缩放保持RGB比例，却不能保证每个通道都不超过1。饱和高亮仍需色域映射，直接逐通道裁剪会再次改变颜色。因此Tone Mapping、色域映射与输出编码有不同职责；实际流程需说明工作原色、显示峰值和目标编码。PQ或HLG显示输出遵循各自的目标传递函数与显示峰值约定，区别于“RGB限制到0—1再套sRGB”的SDR输出链路。

以下 HLSL 机制片段以非负线性 sRGB 颜色 `sceneLinear` 为输入，分别给出按相对亮度缩放的 Reinhard 映射与近似 Filmic（ACES 拟合）映射，并在入口处截断负值输入：

```hlsl
// @title: 按亮度缩放的 Reinhard 与 ACES 近似拟合映射 | HLSL 机制片段
float3 ToneMapReinhardLuminance(float3 sceneLinear)
{
    float3 c = max(sceneLinear, 0.0);
    float luma = dot(c, float3(0.2126, 0.7152, 0.0722));
    // 化简自 c * (luma / (1 + luma)) / luma，在零亮度处直接避免除零
    return c / (1.0 + luma);
}

float3 ToneMapACESFittedApprox(float3 sceneLinear)
{
    // 仅覆盖曲线压缩阶段；生产管线需先对齐输入工作色域并在末端执行显示输出变换
    float3 x = max(sceneLinear, 0.0);
    const float a = 2.51, b = 0.03, c = 2.43, d = 0.59, e = 0.14;
    return saturate((x * (a * x + b)) / (x * (c * x + d) + e));
}
```

## Color Grading 和 LUT

Color Grading 调整曝光、对比、白平衡、饱和度、色调和局部颜色。

3D LUT 把输入 RGB 映射到输出 RGB。引擎也可以把多组调色参数烘焙进 LUT，运行时一次采样。

注意：

- LUT 的输入输出色域必须明确；
- 低分辨率 LUT 会产生量化；
- LUT 之前或之后的 Tone Mapping 顺序不同；
- LUT 不能恢复已经 Clamp 掉的信息。

若三维LUT在输入参数0和1处分别保存首尾格点，边长为 $N$，纹理坐标应为 `uv=(parameter*(N-1)+0.5)/N`，使端点落在纹素中心。三线性采样会混合相邻8点。HDR输入常先经对数等整形映射进入有限域；直接把大于1的场景值钳到1会让全部高光查询同一个边界。LUT的输入域、整形函数与生成时的处理顺序必须一同发布。

### LUT整形的明确示例

一种教学整形可把场景非负值x限制到[0,15]后映射为`p=log2(1+x)/4`。x=0、1、3、15分别对应p=0、0.25、0.5、1。16³ LUT中，p=0与1采样坐标分别为0.5/16和15.5/16，p=0.5落在相邻格点之间，由三线性混合。

制表时先用逆整形`x=2^(4p)−1`恢复场景值，再执行约定调色与显示变换，运行时才与该表含义一致。超过15的输入在此模型中全部映射到边界，亮部变化已经丢失；扩大范围需要重建表。这个固定模型展示查找链，生产色彩流程仍需定义色域与完整输出变换。

以下 HLSL 机制片段实现正文所述的对数整形 `p = log2(1 + x) / 4`、制表用逆整形以及 3D LUT 半纹素中心对齐的三线性查询（`lutSize` 为单边格点数 $N$）：

```hlsl
// @title: 对数输入整形、逆整形与 3D LUT 半纹素中心采样 | HLSL 机制片段
float3 ForwardLogShaper(float3 sceneLinear, float maxSceneValue)
{
    float3 clamped = clamp(sceneLinear, 0.0, maxSceneValue);
    return log2(1.0 + clamped) / log2(1.0 + maxSceneValue);
}

float3 InverseLogShaper(float3 lutParam, float maxSceneValue)
{
    float3 p = saturate(lutParam);
    return exp2(p * log2(1.0 + maxSceneValue)) - 1.0;
}

float3 SampleShapedLUT3D(
    Texture3D<float3> lutTex, SamplerState trilinearClamp,
    float3 sceneLinear, float maxSceneValue, float lutSize)
{
    float3 p = ForwardLogShaper(sceneLinear, maxSceneValue);
    // 将 [0, 1] 端点对齐至首尾纹素中心，避免边界外推误差
    float3 uvw = (p * (lutSize - 1.0) + 0.5) / lutSize;
    return lutTex.SampleLevel(trilinearClamp, uvw, 0.0);
}
```

下面的流程图对比了 Tone Mapping 的解析曲线路径与整形 3D LUT 路径，请重点观察两条路径在色域对齐、查表顺序与末端单次显示输出编码处的汇合关系。

```mermaid
flowchart TD
    HDR["场景线性 HDR 颜色\n(经曝光定位亮度区间)"] --> Path{"映射实现路径"}
    Path -->|"解析曲线路径"| Curve["Tone Mapping 曲线\nReinhard / Filmic / ACES 拟合"]
    Curve --> Gamut["色域映射与原色对齐\n处理饱和高亮超界"]
    Path -->|"3D LUT 路径"| Shaper["输入域整形\n如 p = log2(1 + x) / 4"]
    Shaper --> LUT["3D LUT 三线性采样\nuv = (p * (N - 1) + 0.5) / N\n内置约定调色与显示变换"]
    Gamut --> Encode["显示输出编码 (单次)\nsRGB / PQ / HLG"]
    LUT --> Encode
```
*Fig. 01 · 流程图：场景线性 HDR 颜色经解析曲线与色域映射路径或对数整形 3D LUT 路径汇合至单次显示输出编码的执行流程。*

## 最小映射

HLSL片段对非负线性输入做逐通道Reinhard，输出尚未做显示编码。逐通道形式会改变饱和度，正式色彩流程另核对色域与亮度保持策略。

```hlsl
// @title: 逐通道 Reinhard 最小映射表达式 | HLSL 片段
float3 mapped = sceneLinear / (1.0 + sceneLinear);
```

## 验证方法

下表对比了常见动态范围压缩曲线、3D LUT 路径与输出编码环节的职责及数值边界：

| 映射方案 / 环节 | 核心数学或数据机制 | 高光与色彩表现 | 关键边界与前置条件 |
|---|---|---|---|
| 逐通道 Reinhard | $C_{out} = C / (1 + C)$，单调递增且上界为 1 | 各通道按不同倍率压缩，高光自然向白色去饱和 | 观感同时取决于曝光、中灰位置与最终显示编码 |
| 亮度缩放 Reinhard | $C' = C / (1 + Y)$，按相对亮度统一缩放 | 严格保持输入 RGB 比例与原始色相 | 饱和高亮可能残留大于 1 的单通道，需配合色域映射 |
| Filmic / ACES 拟合曲线 | 分段设计 Toe、Linear 中段与 Shoulder | 暗部平滑收敛、中段保持对比、高光柔和压缩 | 实时拟合仅覆盖曲线阶段，需对齐输入原色与输出变换 |
| 整形 + 3D LUT | 对数整形如 $p=\log_2(1+x)/4$ 后按半纹素中心查表 | 单次三线性采样合并多组调色与显示变换 | 超出整形上限的亮度全部落至边界丢失细节，受格点数 $N$ 限制 |
| 输出编码（sRGB / PQ / HLG） | 显示链末端执行对应显示峰值的传递函数 | 把显示参照线性值转为显示设备编码信号 | 全链路仅执行一次编码，负责表示转换与曲线压缩分工独立 |

输入0、1、10及更高亮度，检查曲线单调、有界和高光层次。固定曝光后对照灰阶、饱和色与LUT边界，确认输出编码只执行一次。

[test_post.py](../examples/revision/test_post.py) 检查按亮度缩放保持RGB比例，并用饱和色反例说明其仍可能出色域；既有机制检查覆盖Reinhard单调与极值。完整显示变换、LUT资产与目标显示器尚未验证。

## 相关主题

- [[07_颜色与后处理/HDR与曝光]]
- [[07_颜色与后处理/颜色空间]]
- [[07_颜色与后处理/Bloom]]
- [[07_颜色与后处理/屏幕空间AO]]
- [[07_颜色与后处理/景深与运动模糊]]

## 参考资料

- [Filament：Imaging pipeline](https://google.github.io/filament/main/filament.html#imagingpipeline)，场景颜色、曝光和显示链路。
- [W3C CSS Color 4：色彩转换代码](https://www.w3.org/TR/css-color-4/#color-conversion-code)，RGB原色变换与输出传递函数。
- John Hable, *Filmic Tonemapping Operators*，电影式曲线的进一步阅读；本页Reinhard关系由显式公式与数值检查验证。
