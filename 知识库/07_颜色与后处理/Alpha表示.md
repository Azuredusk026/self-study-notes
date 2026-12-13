# Alpha表示

透明边缘出现黑线，常是RGB填充、预乘方式和Blend State不一致。Alpha可以是覆盖，也可以是项目数据，首先要确定含义。Straight与Premultiplied保存颜色的方式不同，过滤与合成必须沿同一表示。

## 覆盖与合成

### Alpha通道语义

sRGB 格式的非线性转换通常只作用于 RGB，Alpha 保持线性数值。Alpha 可能代表：

- Coverage/Opacity；
- Mask；
- Smoothness；
- 其他项目数据。

因此一张 Base Color 的 RGB 可以按 sRGB 解码，Alpha 仍作为线性 Mask 使用。

Alpha的语义由资产元数据、导入器与Shader共同约定，文件扩展名不能充分说明它表示覆盖率还是材质参数。

### 线性混合

如果 RGB 仍在 sRGB 编码空间就做混合，中间颜色会偏暗。正确过程是先解码 RGB 到 Linear，在线性 Render Target 上混合，最终显示时再编码。

硬件对 sRGB Render Target 可以在写入时自动编码，对 sRGB Texture 可以在采样时自动解码。是否发生转换完全由资源格式和 View 决定，与 Shader 变量名无关。

以下 C++ 参考实现展示线性合成管线中预乘 UI 的资源视图与 Blend State 配置结构体，显式由格式枚举决定硬件 sRGB 编解码行为：

```cpp
// @title: 配置线性合成管线的预乘混合状态与 sRGB 视图格式 | C++ 最小参考实现
enum class BlendFactor : uint8_t { One, SrcAlpha, InvSrcAlpha };
enum class PixelFormat : uint8_t { R8G8B8A8_UNORM, R8G8B8A8_UNORM_SRGB, R16G16B16A16_FLOAT };

struct AlphaPipelineConfig {
    PixelFormat srvFormat; // 采样视图格式：决定硬件是否自动解码 RGB
    PixelFormat rtvFormat; // 渲染目标格式：决定混合与写出是否走线性/sRGB 编码
    BlendFactor srcColor;
    BlendFactor dstColor;
    BlendFactor srcAlpha;
    BlendFactor dstAlpha;
};

AlphaPipelineConfig MakePremultipliedSrgbUIConfig() {
    return {
        PixelFormat::R8G8B8A8_UNORM_SRGB, // 采样端硬件把 sRGB RGB 解码至线性，Alpha 保持线性
        PixelFormat::R8G8B8A8_UNORM_SRGB, // 目标端硬件读解、线性混合后再编码回 sRGB
        BlendFactor::One,
        BlendFactor::InvSrcAlpha,
        BlendFactor::One,
        BlendFactor::InvSrcAlpha          // 输出覆盖率 alpha_o = alpha_s + (1 - alpha_s) * alpha_d
    };
}
```

### 两种颜色表示

完整混合方程与排序见 [[02_GPU与光栅化管线/透明合成]]。本页关注制作与过滤，防止RGB与覆盖数据采用不一致的表示。

#### Straight Alpha

非预乘表示保存颜色 $C$ 和覆盖率 $\alpha$。合成到不透明背景时，源贡献为 $\alpha C$，常用RGB混合因子为 `SRC_ALPHA` 与 `ONE_MINUS_SRC_ALPHA`。

透明像素中的RGB也会参与过滤。相邻两个纹素是红色不透明 `(1,0,0,1)` 和黑色透明 `(0,0,0,0)`，各取一半后得到 `(0.5,0,0,0.5)`；再按非预乘规则覆盖黑背景，红色贡献只有0.25。有效覆盖实际是一半红色，期望贡献应为0.5，因此出现黑边。

#### Premultiplied Alpha

预乘表示保存 $C_p=\alpha C$ 和 $\alpha$。对上例先预乘再过滤，结果同样为 `(0.5,0,0,0.5)`，但合成的RGB源因子为 `ONE`，贡献因此是0.5。RGB目的因子仍为 `ONE_MINUS_SRC_ALPHA`；若目标Alpha也代表覆盖，Alpha因子应单独使用 `ONE` 与 `ONE_MINUS_SRC_ALPHA`，得到 $\alpha_o=\alpha_s+(1-\alpha_s)\alpha_d$。

过滤需要计算 $\sum_iw_i\alpha_iC_i$，而采样后再预乘得到的是 $(\sum_iw_i\alpha_i)(\sum_iw_iC_i)$，两者一般不相等。因此预乘应发生在纹素过滤和mip生成之前，不能仅靠片元着色器最后乘一次Alpha修复资源黑边。

源图片若是sRGB非预乘颜色，制作顺序为解码RGB、在线性空间预乘、按需要编码存储，再生成遵守同一表示的mip。运行时sRGB视图解码后得到线性预乘值。Alpha始终保持自己的线性覆盖数值。生成下一层mip时，对线性预乘RGB和Alpha分别按同一核加权平均，再把该层RGB编码为sRGB保存；不能直接平均文件中已编码的RGB。这样低分辨率纹素保留的是原始覆盖贡献的加权平均，保持各层级预乘语义一致。

```text
// @title: 资产从 sRGB 非预乘到线性预乘的转换公式 | 管线伪代码
linearRGB = DecodeSRGB(sourceRGB)
premultipliedRGB = linearRGB * alpha
storedRGB = EncodeSRGB(premultipliedRGB)  // 仅当目标文件使用sRGB编码
```

这是资产转换伪代码，逐通道转换函数见 [[07_颜色与后处理/颜色空间]]。普通非发光覆盖素材在Alpha为0时预乘RGB为0；若项目允许零Alpha携带非零RGB来表示加法发光，需单独定义这种混合语义。恢复非预乘颜色需要除以Alpha，Alpha为0时不能恢复已丢失的颜色，应采用指定填充值。

以下 Python 参考实现以线性预乘 RGBA 纹素块（通道值位于 $[0,1]$）为输入，展示 2×2 等权核的线性预乘 Mip 下采样与 sRGB 编码输出：

```python
# @title: 线性预乘 2x2 Mip 下采样与 sRGB 编码 | Python 最小参考实现
def encode_srgb_channel(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055

def downsample_premul_2x2(
    texels_linear_premul: list[tuple[float, float, float, float]],
    encode_rgb_srgb: bool = True,
) -> tuple[float, float, float, float]:
    # 对线性预乘 RGB 与线性 Alpha 使用同一 2x2 等权核平均
    inv_n = 1.0 / len(texels_linear_premul)
    r = sum(t[0] for t in texels_linear_premul) * inv_n
    g = sum(t[1] for t in texels_linear_premul) * inv_n
    b = sum(t[2] for t in texels_linear_premul) * inv_n
    a = sum(t[3] for t in texels_linear_premul) * inv_n
    if encode_rgb_srgb:
        r, g, b = encode_srgb_channel(r), encode_srgb_channel(g), encode_srgb_channel(b)
    return (r, g, b, a)
```

若管线需要从预乘颜色 `cp` 恢复非预乘 RGB，必须在 `alpha` 趋近零时返回预设填充色 `fill_rgb`，防止除零溢出：

```python
# @title: 零 Alpha 保护的安全反预乘恢复 | Python 最小参考实现
def safe_unpremultiply(
    cp: tuple[float, float, float],
    alpha: float,
    fill_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0),
    eps: float = 1e-6,
) -> tuple[float, float, float]:
    if alpha <= eps:
        return fill_rgb  # Alpha 趋近零时返回指定填充色，防止除零溢出
    return (cp[0] / alpha, cp[1] / alpha, cp[2] / alpha)
```

下表对照了非预乘与预乘两种表示在存储、混合状态、过滤、调色及发光语义上的核心差异：

| 对比维度 | Straight Alpha（非预乘） | Premultiplied Alpha（预乘） | 工程排查要点 |
|---|---|---|---|
| 纹素存储内容 | 原始颜色 $C$ 与线性覆盖率 $\alpha$ | 已乘覆盖率的颜色 $C_p = \alpha C$ 与线性 $\alpha$ | 核对资产导出配置与纹理采样视图约定 |
| 常用 Blend 因子 | `SRC_ALPHA`, `ONE_MINUS_SRC_ALPHA` | `ONE`, `ONE_MINUS_SRC_ALPHA`（RGB 与 Alpha 同用） | 预乘纹理错配 `SRC_ALPHA` 会二次乘 $\alpha$ 致暗边 |
| 过滤与 Mip 生成 | 零 Alpha 像素 RGB 参与插值，易混出黑边 | 在线性空间先预乘再按同核过滤，保持覆盖准确 | 预乘必须早于纹素过滤与 Mip 下采样执行 |
| 运行时调色（Tint） | `outRGB = C * tintRGB`，`outA = a * tintA` | `outRGB = Cp * tintRGB * tintA`，`outA = a * tintA` | 漏乘 `tintA` 会使图标淡出时边缘残留亮边 |
| 零 Alpha 加法发光 | 覆盖率为 0 时输出贡献恒为 0 | 允许 $(C_p>0, \alpha=0)$ 统一表达加法发光与半透 | 需在管线规范中显式声明是否启用零 Alpha 发光 |

### UI颜色链路

以普通SDR界面叠在已完成色调映射的场景上为例，图标资产先按前文在线性空间预乘，再以sRGB编码保存RGB和线性Alpha。导入后纹理使用sRGB采样视图，片元得到线性预乘RGB。顶点颜色若由UI接口以sRGB数值给出，先按该接口约定转为线性调色值；乘Alpha的次数也要与接口是否已经预乘一致。

设图标采样结果为`(Cp,a)`，线性调色颜色为`tintRGB`，调色透明度为`tintA`。输出`(Cp*tintRGB*tintA, a*tintA)`，RGB和Alpha混合都使用源ONE、目的ONE_MINUS_SRC_ALPHA。比如半覆盖红图标采样为`Cp=(0.5,0,0),a=0.5`，再取`tintA=0.5`，源贡献变为红0.25、覆盖0.25；只缩Alpha却保留红0.5会让淡出时边缘仍过亮。

以下 HLSL 机制片段给出 IEC 61966-2-1 sRGB 解码至线性预乘的转换公式（输入非预乘 sRGB 四元向量 `srcSrgbStraight`，输出线性预乘 RGBA）：

```hlsl
// @title: IEC 61966-2-1 sRGB 解码与线性空间预乘转换 | HLSL 机制片段
float3 SrgbToLinear(float3 srgb)
{
    float3 lo = srgb / 12.92;
    float3 hi = pow(max((srgb + 0.055) / 1.055, 0.0), 2.4);
    return lerp(lo, hi, step(0.04045, srgb)); // 分段阈值 0.04045 对齐 IEC 61966-2-1
}

float4 ConvertStraightSrgbToLinearPremul(float4 srcSrgbStraight)
{
    float3 linearRGB = SrgbToLinear(srcSrgbStraight.rgb);
    float alpha = saturate(srcSrgbStraight.a);
    return float4(linearRGB * alpha, alpha);
}
```

当 UI 纹理以 sRGB 视图采样得到线性预乘结果后，片元调色阶段须同步将线性调色透明度 `tintLinear.a` 乘入 RGB 与 Alpha 通道（输入 `tintLinear` 为线性空间调色 RGBA，配合 `Blend(ONE, ONE_MINUS_SRC_ALPHA)`）：

```hlsl
// @title: sRGB 视图采样后的线性预乘 UI 片元调色 | HLSL 机制片段
float4 ShadePremultipliedUI(
    Texture2D<float4> uiTex,
    SamplerState linearClamp,
    float2 uv,
    float4 tintLinear)
{
    float4 texPremul = uiTex.Sample(linearClamp, uv);
    // RGB 与 Alpha 同步乘 tintLinear.a，配合 Blend(ONE, ONE_MINUS_SRC_ALPHA)
    float3 outRGB = texPremul.rgb * tintLinear.rgb * tintLinear.a;
    float  outA   = texPremul.a * tintLinear.a;
    return float4(outRGB, outA);
}
```

场景色调映射先得到显示参照的线性颜色，UI在这份颜色上混合，最终经sRGB目标视图编码一次供显示。若场景结果已经存成sRGB纹理，读取时使用sRGB视图还原线性值；若直接把已编码值与UI线性值混合，界面边缘会变暗。Shader手工编码后又写入sRGB目标，则会重复编码。UI若放在色调映射前，就成为场景HDR的一部分，曝光与曲线会改变其亮度；需要这种效果的世界空间界面使用场景单位，固定色值的屏幕界面采用上述后合成路径。HDR显示另按项目的显示参照亮度与输出变换约定组织，不能把SDR编码值直接当作HDR辐亮度。

排查时依次查看源文件的表示、导入纹理视图、片元输出、目标编码和Blend State。下面的流程图把每次RGB解码、预乘、混合与编码标在链路上，请沿着数据流核对黑边究竟来自过滤前的数据、调色阶段的漏乘，还是输出转换重复。

```mermaid
flowchart TD
    Src["源图片\nsRGB RGB + 线性 Alpha"] --> Decode1["RGB 解码至线性空间\nAlpha 保持线性"]
    Decode1 --> Premul["线性空间预乘\nCp = linearRGB * alpha"]
    Premul --> Mip["线性预乘 Mip 生成\nRGB 与 Alpha 同核加权平均"]
    Mip --> Store["纹理存储\nsRGB 编码 RGB + 线性 Alpha"]
    Store --> Sample["运行时 sRGB 视图采样\n自动解码为线性预乘 (Cp, a)"]
    Sample --> Tint["片元线性调色\n(Cp * tintRGB * tintA, a * tintA)"]
    Scene["场景 Tone Mapping 后\n显示参照线性颜色"] --> Blend["线性 Render Target 混合\nSrc: ONE, Dst: ONE_MINUS_SRC_ALPHA"]
    Tint --> Blend
    Blend --> Out["sRGB 目标视图单次编码输出"]
```
*Fig. 01 · 流程图：UI 图标从 sRGB 源资产解码、线性预乘与 Mip 过滤到运行时线性混合及单次 sRGB 输出的完整数据链路。*

## 验证方法

用有色边缘和零Alpha像素比较过滤，再检查Shader输出与blend因子。预乘在线性RGB进行，RGB编码与Alpha数值转换分开。透明层排序与OIT由透明合成说明。

[test_post.py](../examples/revision/test_post.py) 用上述红色/透明两纹素检查先预乘再过滤的贡献。混合方程已核对，GPU混合状态和实际纹理导入尚未运行。

## 相关主题

- [[02_GPU与光栅化管线/透明合成]]
- [[25_UI与文本/文字渲染]]
- [[07_颜色与后处理/颜色空间]]
- [[07_颜色与后处理/HDR与曝光]]

## 参考资料

- [[02_GPU与光栅化管线/透明合成]]：Over合成、RGB与Alpha因子及对应接口资料。
- [W3C CSS Color 4：Interpolation with premultiplied alpha](https://www.w3.org/TR/css-color-4/#interpolation-alpha)，预乘后插值的规则。
