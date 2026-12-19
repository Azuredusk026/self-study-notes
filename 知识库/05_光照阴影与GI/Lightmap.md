# Lightmap

*[[00_知识库说明/知识地图#间接光与环境遮蔽|间接光与环境遮蔽专题]]　·　入门读 [[05_光照阴影与GI/GI方案选择|全局光照方案选择]]*

一面砖墙只用一小块砖纹反复平铺，为什么窗边的亮斑只出现一次？砖纹可以重复，照到每块砖上的光却不同。把这句话落到实现上就是两套纹理坐标：材质 UV 可以互相重叠、反复平铺，负责描述「每处表面长什么样」；光照 UV 必须互不重叠，负责描述「这处表面收到了多少光」。一旦强行让两者共用一套坐标，亮斑就会跟着砖纹一起重复，墙角的光也跑到窗边去。

这篇沿用前文的约定：贴图里存的是线性空间辐照度，Lambert 漫反射按 $\rho E/\pi$ 求值，图中纹素尺寸单位为纹素（texel），图集 UV 归一化到 $[0,1]$。区别只在于：这份数据的生产者在离线烘焙器，消费者是运行时着色器，中间隔着一整套打包、编码与压缩流程。

沿着这条生产—消费链路，有四个环节会依次出问题：

1. **为什么砖墙需要第二套 UV**：光照 UV 与材质 UV 的分工，以及图表（chart）如何把窗边、墙角分派到不同纹素。
2. **法线贴图动了，烘焙的光为什么不跟着变**：非方向性 Lightmap 只存一个标量积分值，Directional Lightmap 额外保存主导方向与归一化因子来补上这层响应。
3. **读出来的数值该怎么用**：`scaleBias` 缩放平移、是否已含反照率与 $1/\pi$、以及直接光有没有被重复计入。
4. **拉远之后墙角出现亮线**：图表边缘的保护边在 Mip 里逐级减半，为什么必须在运行时限制可读的最粗层级。

## 静态表面光照表示

### Lightmap

烘焙时，先给墙上每块表面分配独立的纹理区域，再把算好的光照写进去。运行时，材质 UV 可以反复读取同一块砖，**光照 UV**（Lightmap UV）则把窗边和墙角映射到 Lightmap 的不同纹素。许多资产把光照 UV 放在第二套通道中。

表面与光源固定时，间接光和软阴影可以跨帧复用。每帧省下的积分换成了纹理内存和流送带宽。若让角色从窗边经过，它可以读取附近的空间探针，墙面纹素只描述砖墙所在位置的光。这里也是为什么要分清「定表面」和「定方向」：墙面纹素绑死在几何上，角色却是会走的。

### Directional Lightmap

非方向性 Lightmap 每个纹素保存烘焙法线下的光照量，编码可以是辐照度或已含材质项的颜色，不能由文件名判断。只有一个方向积分值时，运行时缺少随法线重新积分所需的方向信息。Directional Lightmap 会额外保存主导光方向或方向性信息，运行时根据表面法线调整结果。

例如 Unity 6000.0 的 Directional Mode 额外保存主导方向与该方向的贡献比例，运行时可据此调整法线贴图响应。两侧相反方向同时来光时，一个主导方向仍无法恢复完整分布；方向编码是压缩近似。额外纹理同时增加存储、读取和烘焙成本。

下面用一种简化编码演示方向响应。`LightmapColor` 存线性 HDR 辐照度，`LightmapDir.rgb` 存映射到 `[0,1]` 的主导方向，Alpha 存方向权重。读取 Unity 烘焙资源时需使用对应版本的解码公式。

*Directional Lightmap 方向解码与法线贴图调制（HLSL 示例）*

```hlsl
// @title: 方向性 Lightmap 求值 | 用主导方向重算半 Lambert 半角响应并在烘焙法线处归一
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

把法线贴图换成平坦法线，能否读回烘焙时的亮度？沿着 `EvaluateDirectionalLightmap` 的除法往回算。设烘焙法线为 $n_b$，单位主方向为 $l$，定义 $h(n)=(1+n\cdot l)/2$。若烘焙值已经包含这一步方向响应，就要让 $n=n_b$ 时倍率为 1。把 $h(n_b)$ 存到 Alpha，当它足够大时，$h(n)/h(n_b)$ 恰好满足这个条件。这里 Alpha 充当**归一化因子**。

测试无主方向的纹素尤为直观。让 RGB 都为 0.5，解码出的方向为零，`halfLambert` 取 0.5。若 Alpha 存 0，`max(dirSample.w, 1e-4)` 只把分母抬到 0.0001，倍率仍有 5000。想让无方向时保持原亮度，可在无方向分支直接令 `scale` 为 1。若资产约定 Alpha 存方向光占比 $w$，可在方向有效且 $h(n_b)$ 足够大时用 $(1-w)+w\,h(n)/h(n_b)$ 混合，零占比就自然回到 1。

## 运行时查询

多个物体共用一张图集时，同一组局部 UV 还要经过缩放和平移才能找到自己的光照。读到纹素以后，要先弄清烘焙时已经算进了哪些光。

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
*同一块砖可以反复使用材质纹理，烘焙的光照却要区分墙角和窗边。沿图中的第二套纹理坐标查找各自的位置。*

下例用当前物体的 `scaleBias` 把局部 UV 映射到图集。贴图存的是线性浮点 RGB 辐照度，已计入间接遮挡，尚未乘表面反照率。若烘焙器采用 RGBM 编码，采样后还要先解码到线性空间。

*非方向性线性 HDR Lightmap 采样与 Lambert 求值（HLSL 片段）*

```hlsl
// @title: 标量 Lightmap 求值 | scaleBias 定位图集 + 线性辐照度直接套 Lambert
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

光照 UV 的每个图表对应一块表面。图表边缘需向外扩张有效颜色，否则双线性和 mip 采样会混入邻图表。基础层留 $p$ 个纹素，缩到第 $m$ 级后只剩约 $p/2^m$ 个；允许访问的最粗 mip、压缩块大小和扩张方式应一起确定，具体隔离策略见 [[06_纹理技术/纹理图集|纹理图集]]。

一个图表在2048图集中占256纹素宽，UV尺度是0.125；其左边缘在512处时偏移是0.25。运行时仍需区分内容区域与保护边，不能直接把包含边距的外框当成有效UV范围。

若基础层每侧留有 8 个纹素，到第 3 级就只剩约 1 个。下例用这个估计限制 `requestedMip`，再把坐标向内容区内缩半个纹素。这里假定边缘已经扩张，图表在所选层级仍有足够宽度。非整数 LOD 会混合相邻两级，压缩和各向异性过滤也可能读到更远的位置。

*Lightmap 图表半纹素内缩与安全 Mip 上限约束（HLSL 片段）*

```hlsl
// @title: 图表安全 Mip 采样 | 由保护边宽反推可读最粗层级，再半纹素内缩避开邻图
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

把窗框挪开，旧阴影仍然留在墙上。把地毯从红色换成白色，墙根也可能继续泛红。前者改变了可见性，后者改变了反弹光。除了几何和光源，材质反照率、自发光也会影响烘焙结果。重新展开 UV 或更换编码时，还要同步更新纹理和读取方式。

### 光照贡献的归属

可以用两个问题辨认贴图里的数据。转动着色法线后，接收的光会变吗？换掉表面反照率后，原来的纹素还能直接用吗？

| 对比维度 | 非方向性 Lightmap | Directional Lightmap | 关键约束与失效风险 |
|---|---|---|---|
| 存储内容 | 单张辐照度或漫反射出射颜色纹理 | 辐照度纹理 + 主导方向与贡献比例纹理 | 文件名无法体现编码语义，需显式约定是否已含反照率与 $1/\pi$ |
| 法线贴图响应 | 按烘焙法线固定积分，缺失高频法线起伏 | 依主导方向与表面法线动态调整漫反射响应 | 两侧相反等强来光会被压缩为单一主导方向，存在近似误差 |
| UV 与图集要求 | 独立无重叠 UV2、稳定 Texel Density 与 Padding | 两张贴图共用同一套 UV2 与 `scaleBias` | 基础层 Padding 为 $p$ 时，第 $m$ 级 Mip 仅剩约 $p/2^m$，过小易渗色 |
| 光照归属与失效 | 仅存间接光时与实时直接光叠加；输入变更即失效 | 与实时直接光、阴影遮罩按烘焙清单划分归属 | 贴图包含直接光时再叠加同一盏实时灯会导致能量双算 |

假设某表面的间接辐照度为2，直接辐照度为3，反照率0.5。贴图只保存间接项时，运行时分别得到`0.5*2/π`和`0.5*3/π`，合计`2.5/π`。若贴图保存总辐照度5，却仍叠加同一盏直接灯3，结果变成`4/π`。这一偏差源于直接光贡献被烘焙贴图与实时灯重复计入，与UV映射和纹理编码独立。

## 验证方法

先把砖纹替换成均匀灰色，只显示烘焙光照。若窗边的亮斑跟着每块砖重复，查看着色器实际使用的 UV 通道。若近处正常，拉远后墙角才出现亮线，逐级显示 Mip 和图表边界，找出首次混入邻图颜色的层级。

最后单独关闭实时灯。按上例，关灯后若仍读到 `2.5/π`，说明贴图已经包含那盏灯的直接光。要让开关影响这部分光照，需要改变烘焙范围或切换光照数据。

## 相关主题

**试一试**　砖纹可以平铺，为什么烘焙光照时窗边和墙角不能共享相同的纹理区域？

> [!question]- 展开看推理
> 两个表面需要保存不同的受光结果。共享同一组纹素会把窗边亮斑也画到墙角。

[[00_知识库说明/知识地图#间接光与环境遮蔽|返回专题，选择其他读法]]

- [[06_纹理技术/纹理图集|纹理图集]]
- [[04_光照模型与PBR/法线贴图|法线贴图]]
- [[05_光照阴影与GI/Light Probe|Light Probe]]
- [[05_光照阴影与GI/Reflection Probe|Reflection Probe]]
- [[05_光照阴影与GI/动态GI|动态GI]]

## 参考资料

- [Unity 6000.0：Store light direction with Directional Mode](https://docs.unity3d.com/6000.0/Documentation/Manual/LightmappingDirectional.html)，双纹理语义与运行成本。
- [Microsoft，Block Compression](https://learn.microsoft.com/en-us/windows/win32/direct3d10/d3d10-graphics-programming-guide-resources-block-compression)：Lightmap 最终同样要按块压缩存储，块尺寸决定了保护边与 Mip 上限的估算方式。
- 知乎专栏，《[物理的全局光照实现：PRT与球谐/IBL](https://zhuanlan.zhihu.com/p/398821283)》：烘焙时如何把方向积分压成可存储的纹理与球谐系数。
