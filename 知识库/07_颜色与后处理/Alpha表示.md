# Alpha表示

*[[00_知识库说明/知识地图#可见性和透明合成|可见性和透明合成专题]]　·　入门读 [[02_GPU与光栅化管线/可见性与合成|可见性与合成]]*

红色图标在原尺寸下轮廓干净，缩小后却多了一圈黑边；同一张贴图，把混合状态从 `SRC_ALPHA` 改成 `ONE` 之后黑边消失，颜色却又亮了一圈。这类“明明 PNG 里就是那个红色，画出来却不对”的问题，几乎都出在第四个通道的语义上：**Alpha 究竟存的是“表面自身的不透明度”，还是“已经按覆盖率折算过的贡献”**。本篇讲的就是这两种约定怎么选、怎么转、怎么排查。

先把术语钉住：**非预乘 Alpha**（Straight Alpha，也叫 separate alpha）里，RGB 存表面自身的颜色 $C$，Alpha 存覆盖率或不透明度 $\alpha$，两者独立；**预乘 Alpha**（Premultiplied Alpha）里，RGB 已经乘过覆盖率，存的是贡献 $C_p=\alpha C$。文中颜色默认在线性空间讨论，涉及文件存储时才谈 sRGB 编码；sRGB 视图通常只转换 RGB、保持 Alpha 数值不变，这条规则决定了“线性遮罩可以和底色共用一张纹理”。

按着“缩小时为什么发黑 → 怎样正确制作 → 运行时怎么配”的路径，下文依次拆四步：

1. **从纹素到黑底为什么要乘两次**：两个纹素的插值里，预乘与非预乘的源因子差了 `ONE` 与 `SRC_ALPHA`，一个 $0.25$ 一个 $0.5$。
2. **为什么“采样完再乘”已经来不及**：$\sum w_i\alpha_iC_i$ 与 $(\sum w_i\alpha_i)(\sum w_iC_i)$ 一般不相等，所以预乘必须提前到生成 Mip 之前。
3. **预乘之后哪些颜色回不来了**：$\alpha=2/255$ 时红 0.3 和 0.7 都会坍成同一个码值，反预乘后变成 $1/2$。
4. **片元输出与混合因子必须配对**：淡出、调色、sRGB 视图和目标视图各自负责哪一步，配错就会“亮边”或“暗边”。

## 先弄清第四个通道存了什么

图标的 Alpha 常用来表示像素被图形覆盖的比例。半透明材质也会用它表示不透明度。底色贴图的第四个通道还可能装着光滑度或其他遮罩。先对照资产导出选项、导入器和着色器，文件扩展名无法给出这些信息。

sRGB 视图通常只转换 RGB，Alpha 保持原来的数值。因此底色和线性遮罩可以共用一张纹理。以下以普通、不发光的图标为例，用 $C$ 表示线性颜色，$\alpha$ 表示覆盖率。

## 沿着一条红色边缘算两遍

取相邻两个纹素，一个是不透明红 `(1,0,0,1)`，另一个是透明黑 `(0,0,0,0)`。在正中间采样，各占一半。预期有半个像素被红色覆盖，叠在黑底上的红色贡献应为 0.5。

| 从纹素到黑底 | 非预乘（Straight Alpha） | 预乘（Premultiplied Alpha） |
|---|---|---|
| 纹素里的 RGB 表示什么 | 表面本身的颜色 $C$ | 已按覆盖率计算的贡献 $C_p=\alpha C$ |
| 这个例子的插值结果 | 红 0.5，覆盖 0.5 | 红 0.5，覆盖 0.5 |
| 混合时源 RGB 因子 | `SRC_ALPHA` | `ONE` |
| 最终红色贡献 | $0.5×0.5=0.25$，出现暗边 | $0.5×1=0.5$，符合预期 |

两列的目标 RGB 因子都用 `ONE_MINUS_SRC_ALPHA`。目标 Alpha 若也要累计覆盖率，源和目标的 Alpha 因子分别用 `ONE` 与 `ONE_MINUS_SRC_ALPHA`，得到 $\alpha_o=\alpha_s+(1-\alpha_s)\alpha_d$。完整的 Over 方程、透明排序与 OIT 见 [[02_GPU与光栅化管线/透明合成|透明合成]]。

### 为什么采样后再乘已经晚了

上一节例子里，“先平均再乘”和“先乘再平均”碰巧差一倍，但更一般的情况是两者根本不相等。每个纹素应按自己的覆盖率贡献颜色。设过滤权重为 $w_i$，先预乘再过滤得到 $\sum_i w_i\alpha_i C_i$。先把颜色和覆盖率各自平均，再在片元着色器里相乘，得到 $(\sum_i w_i\alpha_i)(\sum_i w_i C_i)$。两式一般不相等。

在红色图标的例子里，第二种算法把透明黑也混进了红色。若把透明区填成邻近红色，这一条边可以改善。遇到多种颜色相接或继续缩小生成多级纹理时，填充色很难同时照顾所有邻居。预乘把每个纹素应贡献的颜色保留到了过滤之前。

## 把预乘放进资产制作阶段

既然预乘的价值在“过滤之前”，它就必须发生在生成 Mip 链的那一刻，而不是运行时。从非预乘的 sRGB 原图生成纹理时，先按照 [[07_颜色与后处理/颜色空间|颜色空间]] 解码 RGB，再乘线性 Alpha。各层缩略图（Mip）都以线性预乘值参与过滤。如果文件采用 sRGB 存储，只在写入各层时编码 RGB。

*资产从 sRGB 非预乘到线性预乘的转换公式（伪代码）*

```text
# @title: sRGB 非预乘到线性预乘 | 先解码 RGB，再乘 Alpha，最后按需编码
linearRGB = DecodeSRGB(sourceRGB)
premultipliedRGB = linearRGB * alpha
storedRGB = EncodeSRGB(premultipliedRGB)  // 仅在目标使用 sRGB 编码时执行
```

下面的转换函数直接接收原图的编码值。若读取接口已自动解码，跳过 `SrgbToLinear`，否则红色中间值会被压暗两次。

*IEC 61966-2-1 sRGB 解码与线性空间预乘转换（HLSL 片段）*

```hlsl
// @title: sRGB 解码与线性预乘转换 | textured 读取已解码时要跳过 SrgbToLinear
float3 SrgbToLinear(float3 srgb)
{
    float3 lo = srgb / 12.92;
    float3 hi = pow(max((srgb + 0.055) / 1.055, 0.0), 2.4);
    return lerp(lo, hi, step(0.04045, srgb));
}

float4 ConvertStraightSrgbToLinearPremul(float4 srcSrgbStraight)
{
    float3 linearRGB = SrgbToLinear(srcSrgbStraight.rgb);
    float alpha = saturate(srcSrgbStraight.a);
    return float4(linearRGB * alpha, alpha);
}
```

### 缩小图标时保留覆盖贡献

预乘后各层 Mip 是什么样？一个 2×2 块里若有两个不透明红和两个透明黑，下一层应保存线性预乘红 0.5、Alpha 0.5。写进 sRGB 纹理后，红色码值约为 0.735，Alpha 仍为 0.5。看到文件中红色大于 Alpha，要先解码再判断是否预乘正确。

下例接收四个线性预乘 RGBA 纹素，各通道在 $[0,1]$ 内。连续生成多层时可用 `encode_rgb_srgb=False` 保留线性结果供下一次过滤。

*线性预乘 2x2 Mip 下采样与 sRGB 编码（Python 示例）*

```python
# @title: 2x2 线性预乘 Mip 下采样 | 连续生成多层时关闭 encode_rgb_srgb，保留线性值
def encode_srgb_channel(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055

def downsample_premul_2x2(
    texels_linear_premul: list[tuple[float, float, float, float]],
    encode_rgb_srgb: bool = True,
) -> tuple[float, float, float, float]:
    inv_n = 1.0 / len(texels_linear_premul)
    r = sum(t[0] for t in texels_linear_premul) * inv_n
    g = sum(t[1] for t in texels_linear_premul) * inv_n
    b = sum(t[2] for t in texels_linear_premul) * inv_n
    a = sum(t[3] for t in texels_linear_premul) * inv_n
    if encode_rgb_srgb:
        r, g, b = encode_srgb_channel(r), encode_srgb_channel(g), encode_srgb_channel(b)
    return (r, g, b, a)
```

### 哪些颜色无法从预乘值恢复

预乘是有损的，这一点在设计工作流时就必须承认。在 $\alpha>0$ 时可以用 $C_p/\alpha$ 还原表面颜色。覆盖率越小，量化误差放大得越明显。覆盖率为零时，任何原色预乘后都成了黑色，只能按约定填色。

在线性 RGBA8 中取 $\alpha=2/255$。原始红色分别是 0.3 和 0.7，预乘后以一个码值为单位，分别只剩 0.6 和 1.4。按最近整数写入，两者都存成 1。再用下方的 `safe_unpremultiply` 做**反预乘**，把已乘覆盖率的颜色除以 Alpha，两种红色都变成 $1/2$。

一般地，若 Alpha 恰好是 $k/255$ 且 $k>0$，原始单通道在 0 到 1 之间，预乘量化后只有从 0 到 $k$ 的整数可选。还原后的相邻色阶相差 $1/k$。当 $k=2$ 时整条渐变只剩三个色阶。要把透明边缘重新染色再提高不透明度，保留一份高精度源图能避免放大这些台阶。

*零 Alpha 保护的安全反预乘恢复（Python 示例）*

```python
# @title: 安全反预乘 | alpha 过零时返回约定填充色，避免除零放大误差
def safe_unpremultiply(
    cp: tuple[float, float, float],
    alpha: float,
    fill_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0),
    eps: float = 1e-6,
) -> tuple[float, float, float]:
    if alpha <= eps:
        return fill_rgb
    return (cp[0] / alpha, cp[1] / alpha, cp[2] / alpha)
```

有些特效约定用零 Alpha 和非零 RGB 表达额外发光。源因子 `ONE` 会把这份光直接加到背景上。对这类素材执行上面的反预乘会丢掉发光项，导入时应单独标明。

## 图标淡出时，颜色也要跟着变

制作阶段定好预乘，运行时的责任就落到“片元输出的数值”和“混合因子”必须配对。屏幕 UI 要保持固定色值，可以等场景完成色调映射，再在显示参照的线性颜色上混合。若场景已写入 sRGB 纹理，读取时先解码。世界空间的发光招牌往往需要随曝光变化，可以更早合入场景 HDR。两种位置的区别见 [[07_颜色与后处理/后处理链|后处理链]]。

```mermaid
flowchart TD
    Src["非预乘 sRGB 原图"] --> Decode["解码 RGB，保留 Alpha"]
    Decode --> Premul["线性预乘 Cp = C × alpha"]
    Premul --> Mip["各层 Mip 同核过滤 Cp 与 Alpha"]
    Mip --> Store["逐层编码 RGB，保存线性 Alpha"]
    Store --> Sample["sRGB 视图采样得到线性预乘颜色"]
    Sample --> Tint["调色与淡出同时更新 RGB 和 Alpha"]
    Scene["色调映射后的线性场景颜色"] --> Blend["线性混合 ONE 与 ONE_MINUS_SRC_ALPHA"]
    Tint --> Blend
    Blend --> Out["sRGB 目标视图编码输出"]
```
*图 1　普通 SDR 图标从制作到显示。预乘发生在生成 Mip 之前，运行时的淡出只乘新增的透明度系数。*

### 片元输出要和混合因子配对

设纹理返回 `(Cp,a)`，界面传入非预乘的线性调色值 `(tintRGB,tintA)`。半覆盖红图标的 `Cp=(0.5,0,0)`，`a=0.5`。淡出到 `tintA=0.5` 时，红色贡献和覆盖率都应降到 0.25。若只减 Alpha，图标会在淡出时留下亮边。

*sRGB 视图采样后的线性预乘 UI 片元调色（HLSL 片段）*

```hlsl
// @title: 线性预乘 UI 调色与淡出 | 调色 Alpha 同时缩放 RGB 与 A，配合 One/InvSrcAlpha
float4 ShadePremultipliedUI(
    Texture2D<float4> uiTex,
    SamplerState linearClamp,
    float2 uv,
    float4 tintLinear)
{
    float4 texPremul = uiTex.Sample(linearClamp, uv);
    float3 outRGB = texPremul.rgb * tintLinear.rgb * tintLinear.a;
    float  outA   = texPremul.a * tintLinear.a;
    return float4(outRGB, outA);
}
```

界面若提供 sRGB 顶点颜色，先将 RGB 转成线性值。若调色 RGB 已预乘调色 Alpha，就省去上式中的第二次缩放。非预乘纹理搭配 `SRC_ALPHA` 时，源 RGB 只需输出 `C*tintRGB`，由混合阶段乘上 `a*tintA`。

### 采样视图和目标视图各管哪一步

下面的 C++ 配置假设图形 API 支持 sRGB 目标解码、线性混合和写回编码。采样视图把存储颜色还原为线性贡献，目标视图在混合后编码。着色器手动再编码会使结果偏亮。

*配置线性合成管线的预乘混合状态与 sRGB 视图格式（C++ 示例）*

```cpp
// @title: 预乘 sRGB UI 的管线配置 | SRV/RTV 都用 _SRGB 格式，混合因子 One / InvSrcAlpha
enum class BlendFactor : uint8_t { One, SrcAlpha, InvSrcAlpha };
enum class PixelFormat : uint8_t { R8G8B8A8_UNORM, R8G8B8A8_UNORM_SRGB, R16G16B16A16_FLOAT };

struct AlphaPipelineConfig {
    PixelFormat srvFormat;
    PixelFormat rtvFormat;
    BlendFactor srcColor;
    BlendFactor dstColor;
    BlendFactor srcAlpha;
    BlendFactor dstAlpha;
};

AlphaPipelineConfig MakePremultipliedSrgbUIConfig() {
    return {
        PixelFormat::R8G8B8A8_UNORM_SRGB,
        PixelFormat::R8G8B8A8_UNORM_SRGB,
        BlendFactor::One,
        BlendFactor::InvSrcAlpha,
        BlendFactor::One,
        BlendFactor::InvSrcAlpha
    };
}
```

HDR 显示还需要约定 UI 白色对应的亮度、目标原色和输出变换。直接把 SDR 编码值交给 HDR 混合会改变界面的亮度关系。

## 验证方法

理论讲完，落到排查时按“症状 → 检查项”的顺序走，比逐一定位混合状态快得多：

- **只在缩小时发黑**　分别查看原图和第一层 Mip 解码后的 RGB 与 Alpha。[test_post.py](../examples/revision/test_post.py) 可复算红色和透明两纹素的过滤贡献。
- **原尺寸也有黑边**　检查片元是否已经输出预乘值，混合单元是否又用了一次 `SRC_ALPHA`。在黑底和白底上各画一次，分开看源项和背景保留量。
- **淡出仍有亮边**　把调色 Alpha 从 1 降到 0，确认普通图标的预乘 RGB 也降到 0。

雾层还会用 A 保存透射率。若 A 为 0.8，背景应保留 80%。误把它当覆盖率套用 `ONE_MINUS_SRC_ALPHA`，背景只剩 20%。两层雾如何依次衰减背景见 [[10_VFX与模拟/雾渲染#先确定颜色顺序|远雾与水汽的合成顺序]]。

## 相关主题

**试一试**　把一张非预乘贴图改标成“预乘”，但混合状态仍用 `SRC_ALPHA`，缩放后边缘会变暗还是变亮？

> [!question]- 展开看推理
> 源颜色已经被滤过一次覆盖率，混合阶段又乘了一次 Alpha，最终贡献变成 $\alpha_1\alpha_2 C$，比正确值更小，所以边缘更暗、甚至出现接近全黑的轮廓。反过来，把预乘贴图喂给 `SRC_ALPHA` 也会这样；把非预乘贴图喂给 `ONE` 则会让颜色在边缘处偏亮。

**接着读**　[[02_GPU与光栅化管线/透明合成|透明合成]]　·　[[00_知识库说明/知识地图#可见性和透明合成|回到专题自测]]

- [[25_UI与文本/文字渲染|文字渲染]] 讨论字形边缘的覆盖。
- [[07_颜色与后处理/HDR与曝光|HDR 与曝光]] 说明世界空间界面的亮度为何随场景变化。

## 参考资料

- [[02_GPU与光栅化管线/透明合成|透明合成]] 收录 Over 合成、RGB 与 Alpha 混合因子及接口资料。
- [W3C CSS Color 4 的预乘插值规则](https://www.w3.org/TR/css-color-4/#interpolation-alpha) 可对照过滤前预乘的计算。
- [Chris Green (Valve): Improved Alpha-Tested Magnification for Vector Textures and Special Effects (SIGGRAPH 2007)](https://steamcdn-a.akamaihd.net/apps/valve/2007/SIGGRAPH2007_AlphaTestedMagnification.pdf)：讨论字形与图标边缘的覆盖率如何与颜色插值配合，可与预乘过滤的推导相互参照。
