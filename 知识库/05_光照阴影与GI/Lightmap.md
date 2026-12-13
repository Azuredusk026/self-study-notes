# Lightmap

墙面和灯都不动时，运行时反复追踪间接光没有必要。Lightmap把表面光照烘进专用UV，采样时复用结果。它省下积分，却把质量要求转到UV覆盖、边距、方向编码和资产重烘焙上。

## 静态表面光照表示

### Lightmap

Lightmap 把静态表面的烘焙光照保存到纹理。运行时通过独立的光照 UV 采样。它常用第二套 UV 通道，具体通道编号由资产与Shader接口约定。

它适合：

- 静态环境的间接光和软阴影；
- 移动端和低端设备；
- 需要稳定画面且光照变化少的场景。

主要限制：

- 几何和灯光变化后需要重烘焙；
- 占用纹理内存和流送带宽；
- UV2 需要不重叠、足够 Padding 和稳定 Texel Density；
- 动态物体不能直接使用静态表面的 Lightmap。

### Directional Lightmap

非方向性 Lightmap 每个纹素保存烘焙法线下的光照量，编码可以是辐照度或已含材质项的颜色，不能由文件名判断。只有一个方向积分值时，运行时缺少随法线重新积分所需的方向信息。Directional Lightmap 会额外保存主导光方向或方向性信息，运行时根据表面法线调整结果。

例如 Unity 6000.0 的 Directional Mode 额外保存主导方向与该方向的贡献比例，运行时可据此调整法线贴图响应。两侧相反方向同时来光时，一个主导方向仍无法恢复完整分布；方向编码是压缩近似。额外纹理同时增加存储、读取和烘焙成本。

以下 HLSL 机制片段给出 Directional Lightmap 的最小参考实现，输入为世界空间单位法线 `normalWS`、线性 HDR 辐照度贴图 `LightmapColor` 与方向贴图 `LightmapDir`（`rgb` 映射 `[0,1]` 到 `[-1,1]` 主导方向，`a` 保存方向性权重）：

```hlsl
// @title: Directional Lightmap 方向解码与法线贴图调制 | HLSL 最小参考实现
float3 EvaluateDirectionalLightmap(
    float2 lightmapUV,
    float4 scaleBias,
    float3 normalWS,
    float3 baseColor)
{
    float2 uv = lightmapUV * scaleBias.xy + scaleBias.zw;
    float3 irradiance = LightmapColor.Sample(LinearClamp, uv).rgb;
    float4 dirSample = LightmapDir.Sample(LinearClamp, uv);

    float3 dominantDir = dirSample.xyz * 2.0 - 1.0;
    float dirLenSq = dot(dominantDir, dominantDir);
    float halfLambert = (dirLenSq > 1e-6)
        ? (dot(normalize(normalWS), dominantDir * rsqrt(dirLenSq)) * 0.5 + 0.5)
        : 0.5;

    // 除数钳位保护：方向性权重接近零时退化为各向同性漫反射
    float scale = halfLambert / max(dirSample.w, 1e-4);
    return baseColor * (irradiance * scale) / 3.14159265;
}
```

## 运行时查询

Lightmap 从离线烘焙、图集打包到运行时着色查询的核心流程如下，请重点留意 UV2 图表边距隔离与不同光照模式的数据归属分支：

```mermaid
flowchart LR
    Bake["离线烘焙静态间接光\n(记录几何/材质/光源清单)"] --> Pack["UV2 图表打包与 Padding 扩张\n(隔离双线性与 Mip 渗色)"]
    Pack --> Enc["纹理编码与压缩\n(线性浮点 HDR 或 RGBM)"]
    Enc --> UV["运行时 UV2 变换\n(uv = uv2 * scaleBias.xy + zw)"]
    UV --> Mode{"Lightmap 模式"}
    Mode -->|"非方向性"| Flat["采样标量辐照度\n(按烘焙法线固定积分)"]
    Mode -->|"Directional"| Dir["采样辐照度 + 主导方向与比例\n(结合法线贴图动态调制)"]
    Flat --> Shade["乘反照率除 pi 后\n与实时直接光按归属叠加"]
    Dir --> Shade
```
*Fig. 01 · 流程图：Lightmap 离线烘焙打包、UV2 变换与方向性模式运行时查询流程。*

以下HLSL机制片段约定纹理为线性浮点RGB辐照度，已包含间接可见性，未乘材质反照率，着色器可直接按线性数值采样。宿主提供 `Texture2D<float4> Lightmap`、线性采样器和当前物体的 `scaleBias`；采用RGBM等编码时，必须替换为该格式的解码函数。

```hlsl
// @title: 非方向性线性 HDR Lightmap 采样与 Lambert 求值 | HLSL 机制片段
float3 EvaluateScalarLightmap(
    Texture2D<float4> Lightmap,
    SamplerState LinearClamp,
    float2 lightmapUV,
    float4 scaleBias,
    float3 baseColor)
{
    float2 uv = lightmapUV * scaleBias.xy + scaleBias.zw;
    float3 irradiance = Lightmap.Sample(LinearClamp, uv).rgb;
    // 纹理已保存线性 HDR 辐照度，乘反照率并除 pi 得 Lambert 漫反射
    return baseColor * irradiance / 3.14159265;
}
```

若数据已保存漫反射出射颜色，就不能重复乘反照率或除π。方向性Lightmap另保存方向约束，用于法线响应。

## 烘焙边界与失效

光照 UV 的每个图表对应一块表面。图表边缘需向外扩张有效颜色，否则双线性和 mip 采样会混入邻图表。基础层留 $p$ 个纹素，缩到第 $m$ 级后只剩约 $p/2^m$ 个；允许访问的最粗 mip、压缩块大小和扩张方式应一起确定，具体隔离策略见 [[06_纹理技术/纹理图集]]。

一个图表在2048图集中占256纹素宽，UV尺度是0.125；其左边缘在512处时偏移是0.25。运行时仍需区分内容区域与保护边，不能直接把包含边距的外框当成有效UV范围。

以下 HLSL 机制片段在 UV2 空间内根据图集分辨率 `atlasSize`、基础层保护边宽度 `paddingTexels` 与当前计算得到的 `requestedMip`，将采样坐标内缩半个纹素并限制最大安全 Mip 层级，防止跨图表渗色：

```hlsl
// @title: Lightmap 图表半纹素内缩与安全 Mip 上限约束 | HLSL 机制片段
float3 SampleChartSafeLightmap(
    Texture2D<float4> lightmapAtlas,
    SamplerState linearClamp,
    float2 localUV,
    float4 chartRectUV,   // xy = 内容区起点 UV, zw = 内容区宽高 UV
    float2 atlasSize,
    float paddingTexels,
    float requestedMip)
{
    float maxSafeMip = floor(log2(max(paddingTexels, 1.0)));
    float safeMip = clamp(requestedMip, 0.0, maxSafeMip);
    float2 mipTexelSize = exp2(safeMip) / max(atlasSize, float2(1.0, 1.0));
    float2 halfTexel = 0.5 * mipTexelSize;

    float2 uvMin = chartRectUV.xy + halfTexel;
    float2 uvMax = max(uvMin, chartRectUV.xy + chartRectUV.zw - halfTexel);
    float2 uv = clamp(chartRectUV.xy + saturate(localUV) * chartRectUV.zw, uvMin, uvMax);
    return lightmapAtlas.SampleLevel(linearClamp, uv, safeMip).rgb;
}
```

烘焙清单至少记录几何变换、材质反照率、自发光、参与的光源、UV和光照编码。修改任一影响积分的输入都会使对应结果失效。烘焙若已包含直接光，运行时再叠同一盏直接光会双算；混合光照需明确哪些贡献由贴图、实时灯和阴影遮罩分别负责。

### 光照贡献的归属

下表对比了非方向性与方向性 Lightmap 的数据契约、法线响应能力与常见失效边界：

| 对比维度 | 非方向性 Lightmap | Directional Lightmap | 关键约束与失效风险 |
|---|---|---|---|
| 存储内容 | 单张辐照度或漫反射出射颜色纹理 | 辐照度纹理 + 主导方向与贡献比例纹理 | 文件名无法体现编码语义，需显式约定是否已含反照率与 $1/\pi$ |
| 法线贴图响应 | 按烘焙法线固定积分，缺失高频法线起伏 | 依主导方向与表面法线动态调整漫反射响应 | 两侧相反等强来光会被压缩为单一主导方向，存在近似误差 |
| UV 与图集要求 | 独立无重叠 UV2、稳定 Texel Density 与 Padding | 两张贴图共用同一套 UV2 与 `scaleBias` | 基础层 Padding 为 $p$ 时，第 $m$ 级 Mip 仅剩约 $p/2^m$，过小易渗色 |
| 光照归属与失效 | 仅存间接光时与实时直接光叠加；输入变更即失效 | 与实时直接光、阴影遮罩按烘焙清单划分归属 | 贴图包含直接光时再叠加同一盏实时灯会导致能量双算 |

假设某表面的间接辐照度为2，直接辐照度为3，反照率0.5。贴图只保存间接项时，运行时分别得到`0.5*2/π`和`0.5*3/π`，合计`2.5/π`。若贴图保存总辐照度5，却仍叠加同一盏直接灯3，结果变成`4/π`。这一偏差源于直接光贡献被烘焙贴图与实时灯重复计入，与UV映射和纹理编码独立。

非方向贴图把各入射方向积分成一个数；两个相反方向等强来光可以得到相同总值，却在法线转向时产生不同变化。主导方向编码只保存压缩后的方向约束，需要依照特定引擎的解码公式求响应，不能从一个RGB值唯一还原原始光场。

## 验证方法

显示UV2与图集索引，检查重叠、Padding、纹素密度和最低mip。移动灯光或几何时标记烘焙失效，与未变化的参考场景比较接缝与能量。

本页按明确的辐照度格式核对了UV地址和Lambert单位关系，引用的Unity方向格式已核读。实际场景烘焙、压缩误差、资源流送与目标引擎运行尚未验证。

## 相关主题

- [[06_纹理技术/纹理图集]]
- [[04_光照模型与PBR/法线贴图]]
- [[05_光照阴影与GI/Light Probe]]
- [[05_光照阴影与GI/Reflection Probe]]
- [[05_光照阴影与GI/动态GI]]

## 参考资料

- [Unity 6000.0：Store light direction with Directional Mode](https://docs.unity3d.com/6000.0/Documentation/Manual/LightmappingDirectional.html)，双纹理语义与运行成本。
