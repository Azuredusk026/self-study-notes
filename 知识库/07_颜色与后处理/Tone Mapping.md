# Tone Mapping

*[[00_知识库说明/知识地图#曝光、颜色与后处理|曝光、颜色与后处理专题]]　·　入门读 [[07_颜色与后处理/后处理链|后处理链]]*

夜景里，车漆反光和车灯灯芯都能亮到超过屏幕白色。把数值直接截到 1，两处就连成白块。降低曝光能找回灯芯细节，却可能让暗处的车身轮廓消失。色调映射（Tone Mapping）用一条非线性曲线，把有限的显示对比分给不同亮度的区域。

沿着 [[07_颜色与后处理/后处理链|后处理链]] 看，先由曝光决定场景亮度落在曲线的哪一段，曲线再决定相邻亮度到了屏幕上还能差多少。比较曲线时先锁定 [[07_颜色与后处理/HDR与曝光|HDR 与曝光]] 中的显示曝光倍率，否则自动测光会同时改变输入。

## 一条曲线怎样留住高光层次

以非负的曝光后线性值 $x$ 为输入，简单 Reinhard 曲线为

$$
T(x)=\frac{x}{1+x},\qquad T'(x)=\frac{1}{(1+x)^2}.
$$

| 输入 $x$ | 直接截到 1 | Reinhard 输出 | 这段曲线对画面的影响 |
|---|---|---|---|
| 0 | 0 | 0 | 黑色仍为黑色 |
| 1 | 1 | 0.5 | 为更亮的像素留出显示范围 |
| 4 | 1 | 0.8 | 车漆高光仍低于灯芯 |
| 10 | 1 | 约 0.909 | 相邻亮度之间的差距变小 |
| 16 | 1 | 约 0.941 | 继续变亮时逐渐靠近白色 |

导数始终为正，所以输入越亮，理想输出也越亮。高光端斜率越来越小，实际输出经过量化后，相邻的高亮值仍可能落在同一个码值。检查灯芯细节时可以同时看浮点映射结果和最终图像。

电影式曲线（Filmic）给不同亮度段更多调整空间。暗部的趾部（Toe）控制黑位附近的过渡，中段斜率决定主体对比，肩部（Shoulder）控制高光从哪里开始变平。画面发灰时，先看中灰落点和中段斜率，再看显示编码是否正确。

## 红色车灯为什么越亮越淡

### 分别压缩三个通道

把前面的公式分别用于 RGB，只需一行 HLSL。这里 `sceneLinear` 已经乘过显示曝光，结果尚未做输出编码。

*逐通道 Reinhard 最小映射表达式（HLSL 片段）*

```hlsl
float3 mapped = sceneLinear / (1.0 + sceneLinear);
```

暖红色 `(10,2,1)` 映成约 `(0.909,0.667,0.5)`。红绿比从 5 降到约 1.36，颜色变淡。继续提高曝光，三个正分量都会逐渐趋近 1。纯红 `(10,0,0)` 却会得到 `(10/11,0,0)`，原来为零的通道始终为零。

### 按亮度给三个通道乘同一个数

若希望保留原来的 RGB 比例，可以先算相对亮度 $Y$，再用 $T(Y)/Y$ 统一缩放颜色。对 Reinhard 曲线，式子化简为 $C'=C/(1+Y)$，黑色也可以直接代入。

在线性 sRGB 下，`(10,2,1)` 的 $Y$ 约为 3.63。统一缩放后约为 `(2.16,0.432,0.216)`。红绿比仍为 5，但红色分量超过了本例 SDR 目标的上限。若再把红色硬截到 1，刚保住的比例又会改变。色域映射要处理的正是目标无法表达的这些颜色。

下面两个函数分别展示按亮度缩放与逐通道电影式拟合。输入限定为非负线性 sRGB，负分量在入口截断。宽色域中间结果可能需要保留负值，不能直接沿用这个简化假设。

*按亮度缩放的 Reinhard 与 ACES 近似拟合映射（HLSL 片段）*

```hlsl
float3 ToneMapReinhardLuminance(float3 sceneLinear)
{
    float3 c = max(sceneLinear, 0.0);
    float luma = dot(c, float3(0.2126, 0.7152, 0.0722));
    return c / (1.0 + luma);
}

float3 ToneMapACESFittedApprox(float3 sceneLinear)
{
    float3 x = max(sceneLinear, 0.0);
    const float a = 2.51, b = 0.03, c = 2.43, d = 0.59, e = 0.14;
    return saturate((x * (a * x + b)) / (x * (c * x + d) + e));
}
```

第二个函数末尾的 `saturate` 会让足够亮的输入到达平台。名称里的 ACES 指这里近似拟合的曲线。完整 ACES 流程还规定如何转换输入色彩空间、处理场景颜色并变换到目标显示设备，仅凭这组系数无法复现整套流程。

## 调色和查表放在曲线哪一侧

调色（Color Grading）可以调整白平衡、对比度、饱和度和色调。相同的操作放在曲线两侧，得到的图像会不同。以输入 4 为例，先把亮度减半再映射，得到 $T(2)≈0.667$。先映射再减半，得到 $T(4)/2=0.4$。前者改变了高光进入曲线的位置，后者直接压低了显示结果。

一组三维查找表（3D LUT）以 RGB 为坐标，存放处理后的 RGB。只要变换取决于输入颜色，就可以把多步调色和映射合并进一张表。使用前要知道制表时的工作原色、亮度范围、操作顺序，以及表内是否已经包含色调映射或输出编码。

```mermaid
flowchart TD
    HDR["已应用曝光的线性 HDR 颜色"] --> Path{"本例采用哪种实现"}
    Path -->|直接计算| Curve["按约定顺序调色与压缩亮度"]
    Curve --> Gamut["目标原色转换与色域映射"]
    Path -->|预先制表| Shaper["把 HDR 输入映到查表坐标"]
    Shaper --> LUT["三线性采样 3D LUT<br/>表中已包含同一组调色与映射"]
    Gamut --> Linear["目标显示的线性颜色"]
    LUT --> Linear
    Linear --> Encode["执行一次目标输出编码"]
```
*图 1　两条路径生成相同含义的线性结果。若实际 LUT 已存编码值，后续步骤要相应调整。*

### 让一张有限的表区分大于 1 的高光

直接用场景值作归一化坐标，4 和 16 都会查到边界。可以先用输入整形函数把较宽的亮度范围压入 $[0,1]$。本例取 $0\le x\le15$，正向为 $p=\log_2(1+x)/4$，反向为 $x=2^{4p}-1$。

| 线性输入 $x$ | 0 | 1 | 3 | 15 |
|---|---|---|---|---|
| 查表参数 $p$ | 0 | 0.25 | 0.5 | 1 |

制表时从每个格点的 $p$ 反算 $x$，依次执行调色、色调映射与色域转换，把线性结果存入表中。运行时才从 $x$ 正向算出 $p$。超过 15 的值仍会落到同一个边界。扩大范围需要按新的整形函数重新制表。

### 把首尾格点对准纹素中心

若边长为 $N$ 的 LUT 把参数 0 和 1 存在首尾格点，纹理坐标应为 `uvw=(p*(N-1)+0.5)/N`。在 $16^3$ 的表中，两端分别为 `0.5/16` 和 `15.5/16`。参数 0.5 落在中间两个格点之间，三个轴都位于格点之间时，三线性采样会混合周围八点。

*对数输入整形、逆整形与 3D LUT 半纹素中心采样（HLSL 片段）*

```hlsl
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
    float3 uvw = (p * (lutSize - 1.0) + 0.5) / lutSize;
    return lutTex.SampleLevel(trilinearClamp, uvw, 0.0);
}
```

`maxSceneValue` 必须为正，`lutSize` 是每轴格点数。格点过疏时，曲线弯曲较大的地方插值误差更明显。可用渐变图并排比较直接计算和查表结果，先确认端点与操作顺序，再判断是否需要增加格点。

## 验证方法

1. **看灰阶**　固定曝光，依次输入 0、1、4、10、16。检查亮度是否单调，第一次出现平台的位置在曲线、查表边界还是写入目标时。
2. **看饱和色**　用暖红和纯红区分逐通道压缩与统一缩放。[test_post.py](../examples/revision/test_post.py) 可复算统一缩放后的通道比例与红色越界。
3. **看最终输出**　对照 [[07_颜色与后处理/颜色空间|颜色空间]] 检查目标原色和传递函数。SDR 的 sRGB 输出和 HDR 的 PQ、HLG 输出各有亮度与信号约定。核对参考白、峰值和实际编码位置，避免重复编码。

如果灯芯层次正确，只有周围光晕偏弱，先查看 [[07_颜色与后处理/Bloom|Bloom]] 读到的高光是否已经被压缩。

---

**按问题选读**　[[07_颜色与后处理/Bloom|灯光周围的光晕]] · [[07_颜色与后处理/景深与运动模糊|焦点与运动造成的模糊]]　·　[[00_知识库说明/知识地图#曝光、颜色与后处理|专题自测]]

## 参考资料

- [Filament 的 Imaging pipeline](https://google.github.io/filament/main/filament.html#imagingpipeline) 说明场景颜色、曝光和显示变换的关系。
- [W3C CSS Color 4 的颜色转换代码](https://www.w3.org/TR/css-color-4/#color-conversion-code) 可核对 RGB 原色变换和输出传递函数。
- John Hable 的 *Filmic Tonemapping Operators* 介绍电影式曲线。本文的 Reinhard 算例可以直接代入公式复算。
