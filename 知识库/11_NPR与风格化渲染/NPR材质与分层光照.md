# NPR材质与分层光照

直接切分 NdotL 往往在多光源和阴影切入时偏离预期造型。NPR 材质须先对齐明暗坐标与材质区域规则，再控制颜色、高光与遮挡的组合顺序，并保持各路遮罩可单独排查。

## 风格参数

同一套 Toon 着色器可能需要表达：

- 明暗分几层，边界是硬切还是软过渡；
- 阴影颜色是否受材质、环境和时间影响；
- 皮肤、布料、金属、头发是否使用不同层级；
- 主光、附加光、环境光和阴影如何组合；
- 角色和场景是否共享同一颜色 Script；
- 描边、Bloom、Fog 和色调映射是否改变色块。

这些规则应成为美术可调参数和资产规范。只给每个材质自由调 Ramp，最终会产生互不一致的角色和场景。下面的流程图概括了几何法线、材质 ID、明暗坐标与多光源规则在后处理前的串联关系，请重点留意漫反射分层与材质特征层在多光源阶段的汇合顺序：

```mermaid
flowchart LR
    A["资产与几何输入\n(编辑法线 N + 材质 ID + BaseColor + AO)"] --> B["明暗坐标构建\n(NdotL / Half-Lambert + 阴影可见性)"]
    B --> C["漫反射分层与 Ramp 采样\n(光源级 smoothness + 材质行 LUT\n+ shadowTint 色板)"]
    A -->|"材质区域 ID / 遮罩"| C
    A -->|"材质参数 / 观察法线"| D["材质特征层\n(物体级高光 + 皮肤暖边\n+ Rim / MatCap / 压缩环境光)"]
    C --> E["多光源规则组合\n(主光定大明暗 + 附加光受限补光)"]
    D --> E
    E --> F["后处理链校验\n(Fog + Exposure + Tone Mapping)"]
```
*Fig. 01 · 流程图：资产输入经明暗坐标与材质 ID 路由至 Ramp 分层和材质特征层，按主光定调、附加光受限补光规则汇入后处理校验。*

## 明暗坐标与颜色层

### 明暗坐标

Lambert 漫反射使用：

$$
x=\operatorname{saturate}(\mathbf{N}\cdot\mathbf{L})
$$

Toon 着色器可以对 $x$ 做硬阈值：$w=\operatorname{step}(t,x)$，再用 $w$ 在暗色和亮色间插值。

硬 `step` 在低分辨率、法线变化和动画中容易闪烁。常用 `smoothstep(t-w,t+w,x)` 保留窄过渡带，过渡宽度还可结合 `fwidth(x)` 做屏幕空间抗锯齿。

明暗坐标可在基础 $N\cdot L$ 上叠加多种调制项再参与分层：

- 阴影 Attenuation；
- AO 或材质遮罩；
- 光源 Wrap；
- Artist-authored Threshold 偏移；
- 角色局部空间方向修正。

运算顺序会改变含义。将实时阴影先乘入 $N\cdot L$ 再采样 Ramp，与先采样 Ramp 再乘阴影会产生两种截然不同的明暗规则。

例如明暗坐标为 0.8、阴影可见性为 0.5、阈值为 0.6，先相乘再分层得到 0.4，进入暗层；先按 0.8 分层则进入亮层，再乘 0.5 只降低亮层强度。两者可能都可用，但表达的是不同规则。调试视图分别显示比较前的坐标和选中的层，才能判断变化来自阴影输入还是调色结果。

### Ramp 纹理

Ramp 用明暗坐标采样一维或二维 LUT。与写死 `step` 相比，它能直接控制层数、颜色和过渡宽度。

常见布局：

- U 表示明暗坐标；
- V 表示材质区域、时间段或风格 Variant；
- 不同角色共享 Ramp 图集的行；
- Base Map/ID Map 决定采用哪一行。

导入时要注意：

- 作为颜色 Ramp 时确认 sRGB 语义；
- 禁止无意的 Wrap；
- 小 LUT 的双线性过滤与 Mipmap 可能污染相邻行；
- 阶梯边界需要 Point/Linear 与抗锯齿策略配合；
- 压缩会在硬边产生色块和泄漏。

### Ramp 分层采样

以下 HLSL 机制片段在世界空间采样：输入单位法线 `normalWS`、指向主光的单位方向 `lightDirWS`、材质行坐标 `materialRowUv`（范围 $[0, 1]$）、基础色 `baseColor`、阴影色板 `shadowTint` 与阴影可见性 `visibility`（范围 $[0, 1]$），经 `halfLambert` 映射到 $[0, 1]$ 后查表输出最终漫反射受光色彩 `litColor`：

```hlsl
// @title: Half-Lambert 明暗坐标与二维 Ramp 分层采样 | HLSL 机制片段
float ndotl = dot(normalize(normalWS), normalize(lightDirWS));
float halfLambert = ndotl * 0.5 + 0.5;
float2 rampUv = float2(saturate(halfLambert), materialRowUv);
float3 ramp = LightRamp.SampleLevel(PointClamp, rampUv, 0).rgb;
float3 shadow = lerp(shadowTint, float3(1.0, 1.0, 1.0), visibility);
float3 litColor = baseColor * ramp * shadow;
```

点采样适合保留硬分层，线性采样适合平滑过渡；两者都要关闭不期望的 Mip 混合或准备专用 Ramp Mip。把场景阴影直接乘黑会丢掉阴影层的艺术控制，示例用 `shadowTint` 保留色相。验证时分别显示 `halfLambert`、Ramp 和可见性，避免把法线、Ramp 与阴影贴图问题混在一起。

### 分层颜色

设两个明暗边界分别为a、b，且a<b。先计算`u=smoothstep(a-wa,a+wa,x)`、`v=smoothstep(b-wb,b+wb,x)`，并选择宽度使整个区间内u>=v。二级阴影权重是`1-u`，一级阴影为`u-v`，亮部为v，三者均非负且和为一。若两个阈值顺序或软带宽度使u<v，中间层会出现负权重，结果可能越出色板范围。

一种常见结构是把基础色拆为亮部、一级阴影和二级阴影：

$$
C=w_0C_{light}+w_1C_{shadow1}+w_2C_{shadow2}
$$

$w_i$ 由 Ramp、阴影贴图、AO 和区域遮罩决定，且和为 1。

阴影色不应简单乘黑。可使用暖冷偏移、固定色板或感知颜色空间调整，但最终要在项目输出颜色空间与色调映射后检查。

多层边界应有明确优先级。例如实时阴影贴图应当能把亮部压入阴影层，但 AO 不应把整个材质无限变暗。

## 材质区域与高光

### 材质ID与区域控制

角色常用 ID Map 或通道打包区分皮肤、布料、金属、装饰和发光区域。每类区域可选择：

- Ramp 行与阈值；
- Specular 形状与颜色；
- Rim 光源；
- 阴影 Tint；
- Outline 宽度；
- SSS/MatCap/Emission 等附加项。

ID 边界会经过纹理过滤。若希望离散分类，应使用合适的通道值、边缘扩展和阈值，避免 Mipmap 后类别混合。

### 风格化高光

连续 PBR 高光常与大色块冲突。可以保留 $N\cdot H$ 或微表面 NDF 作为形状基础，再对结果做阈值或 Ramp：

$$
s=\operatorname{smoothstep}(t-w,t+w,f(\mathbf{N},\mathbf{L},\mathbf{V},r))
$$

$r$ 是粗糙度或美术控制量。金属可用更硬、更有色的高光；皮肤和布料使用更柔和、受遮罩控制的层。

Fresnel 项在 NPR 中的取舍取决于具体视觉目标。保留 Fresnel 时，需限制其在暗部产生失控亮边；关闭 Fresnel 时，则由显式 Rim 与 Specular 规则维持边缘轮廓可读性。

以下 HLSL 机制片段演示材质级风格化高光求值：输入世界空间单位法线 `normalWS`、指向主光的单位方向 `lightDirWS`、指向相机的单位视线 `viewDirWS`、阴影可见性 `shadowVis`、高光遮罩 `specMask` 与参数结构体 `p`，先对退化半角向量做长度保护，再结合屏幕导数抗锯齿输出受阴影约束的清晰高光色块：

```hlsl
// @title: 风格化高光参数与截断色块求值 | HLSL 机制片段
struct ToonSpecularParams
{
    float  specThreshold;   // 高光截断阈值 [0, 1]
    float  specSmoothness;  // 物体材质级过渡宽度
    float  specPower;       // Blinn-Phong 形状指数
    float  rimThreshold;    // 视角边缘光起始阈值
    float  rimShadowLimit;  // 暗部边缘光衰减系数 [0, 1]
    float3 specColor;
    float3 rimColor;
};

float3 EvalStylizedSpecular(
    float3 normalWS, float3 lightDirWS, float3 viewDirWS,
    float shadowVis, float specMask, ToonSpecularParams p)
{
    float3 halfSum = lightDirWS + viewDirWS;
    float halfLen = length(halfSum);
    float ndoth = (halfLen > 1e-4) ? saturate(dot(normalWS, halfSum / halfLen)) : 0.0;
    float specShape = pow(ndoth, max(p.specPower, 1.0));
    float aaWidth = max(fwidth(specShape), p.specSmoothness * 0.5);
    float specStep = smoothstep(p.specThreshold - aaWidth, p.specThreshold + aaWidth, specShape);
    return p.specColor * (specStep * specMask * shadowVis);
}
```

高光波瓣依赖光源与视线半角方向及遮罩裁剪，而边缘光由视线掠射角驱动并在阴影区受控衰减；将边缘光拆分为独立函数后，附加光与阴影策略可以分别开关两项输出。输入同为世界空间单位向量与参数结构体 `p`，输出暗部受限的边缘光色彩：

```hlsl
// @title: 暗部受限的风格化边缘光求值 | HLSL 机制片段
float3 EvalConstrainedRim(
    float3 normalWS, float3 lightDirWS, float3 viewDirWS,
    float shadowVis, ToonSpecularParams p)
{
    float ndotv = saturate(dot(normalWS, viewDirWS));
    float ndotl = saturate(dot(normalWS, lightDirWS));
    // 通过 rimShadowLimit 约束背光面与阴影区内的边缘光强度
    float rimShape = (1.0 - ndotv) * lerp(p.rimShadowLimit, 1.0, ndotl * shadowVis);
    float rimAA = max(fwidth(rimShape), 0.02);
    float rimStep = smoothstep(p.rimThreshold - rimAA, p.rimThreshold + rimAA, rimShape);
    return p.rimColor * rimStep;
}
```

### 皮肤Ramp与SSS近似

皮肤可在明暗交界加入一条偏暖的窄色带，以风格化色彩层近似次表面散射的视觉过渡，独立于物理次表面传输求解。

可以使用 Thickness/Curvature/区域遮罩控制耳朵、鼻翼和面颊强度。若仅以 $N\cdot L$ 驱动暖边，所有表面都会出现一致的色带，视觉上退化为全局描边，失去皮肤区域的质感区分。

### MatCap与视角空间细节

MatCap 用观察空间法线映射二维材质球，适合提供固定高光、金属或手绘反射。其采样结果仅随观察空间法线变化，与世界光源解耦，定位为视角相关的艺术叠加层。

可把 MatCap 与光照权重、遮罩和 Fresnel 混合，避免角色转动时图案完全粘在屏幕上。相机 FOV 与观察空间约定改变时也要检查。

## 光照组合

### 多光源

把每盏光分别 Ramp 后相加，会快速把画面推白，也会产生多组互相冲突的硬边。常见控制方式：

- 只有主方向光决定大明暗；
- 附加光只贡献受限的 Specular/Rim；
- 按亮度选主光，但对切换做平滑；
- 把局部光汇总成连续补光，再由统一曲线限制；
- 对关键角色使用光照通道或专用灯光配置。

这些方案改变的是主光与补光如何塑造画面。固定一套规则后，分别开关各光源和遮罩，就能判断明暗层为何发生变化。

### 与PBR的结合路线

传统赛璐璐渲染的局限在于材质表达力：减少色阶带来了卡通感，也同时抹掉了区分金属、布料、皮革的信息。业界由此发展出几条与 PBR 结合的路线。

**降色阶化**。以完整 PBR 光照为底，在输出端减少色阶。它保留PBR计算的材质差异，色阶压缩也可能削弱高光层次。适用性由目标色板、线条和建模共同判断，不能仅按风格标签推定。

**写实手办风**。基本保持 PBR 光照，仅对漫反射项做局部变形（例如提升暗部饱和度），卡通观感主要由建模造型与材质参数塑造，光照模型本身保持连续物理响应。

**分区并存**。角色主体用传统 Toon 材质，金属、宝石、皮革等需要质感的部件走 PBR 或混合模型。该路线将强调平面色块的部位与强调物理质感的部位解耦，让不同区域各自采用最合适的着色模型。

路线选型以目标画面规范为唯一依据。是否使用 IBL、保留哪些 BRDF 项、在哪个环节降色阶，都应当先由美术目标确定。

| 结合路线 | 核心着色机制 | 质感与色块特征 | 主要工程权衡 |
|---|---|---|---|
| 传统赛璐璐 / 纯 Ramp | `NdotL` 或 Half-Lambert 经阈值、Ramp 离散分层 | 大色块清晰，轮廓与平面构成主导画面 | 减少色阶易弱化金属、皮革与布料的材质差异 |
| 降色阶化 | 以完整 PBR 光照为底，在输出端压缩色阶 | 保留 PBR 计算出的材质响应差异与卡通色阶感 | 色阶压缩可能削弱高光层次，需配合色板与线条校准 |
| 写实手办风 | 保持连续 PBR 光照，仅对漫反射暗部做饱和度等局部变形 | 光照响应连续，卡通观感由建模造型与材质参数塑造 | 对模型造型精度与灯光布置要求更高，偏离硬边色块风 |
| 分区并存 | 角色主体走 Toon 分层，金属、宝石、皮革等部件走 PBR 或混合 | 皮肤色块干净与硬表面物理质感同步兼顾 | 依赖 ID Map 与材质区域严格分通道，需防 Mip 串类 |

### 参数归属

同一个物体受到两盏灯照射时，过渡宽度由存储位置决定控制粒度。保存到GBuffer的宽度随像素材质变化，保存在光源的数据则随灯变化。

以下 HLSL 片段以明暗点积 `ndotl`（范围 $[-1, 1]$）、光照偏移量 `toonLightOffset` 与光源级软硬度参数 `smoothness`（非负）为输入，输出漫反射分层权重 `toonNoL`（范围 $[0, 1]$）：

```hlsl
// @title: 光源级明暗过渡软硬度阈值求值 | HLSL 机制片段
float level   = 0.5 - toonLightOffset;
float toonNoL = smoothness > 0.0
    ? smoothstep(level - smoothness * 0.5, level + smoothness * 0.5, ndotl)
    : step(level, ndotl);
```

`smoothness` 为零时使用硬阈值，避免向 `smoothstep` 传入相等边界；负值在参数验证时拒绝。如果 `smoothness` 来自 GBuffer，那么同一个物体被任何光源照射时软硬度都一致，因此无法满足“一盏硬背光配合一盏软补光”的常用打光需求。

反过来，高光的软硬度更适合放在物体上，因为它直接表达材质属性，不同部位需要不同取值。

一个实践中的划分是：**漫反射的过渡软硬度放在光源，高光的软硬度放在物体**。这种不对称初看割裂，但它对应了真实的需求差异：前者表达打光意图，后者刻画材质属性。

参数归属由控制对象决定。若艺术目标同时需要灯光软硬和材质局部阈值，可以分别保存两者，再定义组合顺序，避免用单一参数承担两种职责。

## 数据与工程边界

### 二值化的固有问题

对光照做硬二值化时，明暗交界线常出现锯齿状的不规则边缘。原因有两层：

其一，插值法线在三角形内部平滑变化，跨三角形边界时一阶变化率可能出现折点。硬阈值提取等值线以后，边界在三角形连接处可能改变曲率；像素覆盖不足又会增加屏幕锯齿。这两份误差分别来自几何/法线近似与光栅采样，需要分开检查。

其二，更根本的矛盾在于原画明暗分布遵循平面构成与美观规律，本身与三维几何曲率存在结构性差异；这一差异属于表达目标分歧，单靠细分网格提高面数无法消除。

一种资产侧处理是法线编辑：调整顶点法线朝向或将简模法线传递至高模，使明暗边界直接服从美术设计造型。编辑后的法线需经导入、变换并写入实际着色输入；延迟路径的GBuffer必须保存着色器真正要使用的方向。

引擎侧也可以提供运行时的法线调整手段，代价是可控性不如离线编辑，且难以处理复杂造型。两者通常并存：主要角色走离线法线编辑，次要角色用运行时近似。

### 阴影与环境光

阴影贴图输出的是光源可见性因子，用于在亮层与暗层之间执行插值或层切换，最终暗部色彩仍由 Ramp 与材质色板决定。

环境光、光照探针或 IBL 能防止暗部完全扁平。NPR 通常对其做压缩或色板映射，保留体积同时维持大色块清晰。

场景 Fog、Exposure 和色调映射会改变层级对比。调材质时必须纳入完整后处理链验证最终观感，确保在曝光与色调映射之后色块层次仍符合预期。

### 风格一致性与质量档

建议将以下跨资产控制参数集中维护在共享 Profile 中，确保全场景统一调度：

- Ramp/颜色 Palette；
- 主光方向与阴影 Tint；
- 全局阈值、过渡宽度；
- Rim/Specular 上限；
- Outline 与距离缩放；
- Fog、Exposure 和色调映射配置。

低质量档可减少附加光、MatCap 层、额外遮罩和屏幕空间效果，但应尽量保持同一色板与层级关系。

## 验证方法

- 输出原始 $N\cdot L$、Ramp UV、层 Weight、阴影可见性和材质ID 调试视图。
- 用固定灯光旋转角色，检查边界连续性和法线接缝。
- 在不同 FOV、距离、HDR 曝光和色调映射下比较色块。
- 检查主光切换、多光源重叠、光照探针和实时阴影组合。
- 用灰球、标准角色和场景资产共享一套 Profile 做风格回归。

2026-10-22 执行 [编译检查](../examples/revision_09_15/verify.py)，DXC 将明暗坐标和平面 Ramp 采样两个片段编译为 `ps_6_0`，结果通过。该结果只验证带最小输入声明的 HLSL 片段，完整材质、资产绑定、引擎运行与 GPU 性能仍未验证。

## 相关主题

- [[04_光照模型与PBR/BRDF与微表面模型]]
- [[05_光照阴影与GI/Shadow Map]]
- [[11_NPR与风格化渲染/Face SDF]]、[[11_NPR与风格化渲染/角色阴影]]、[[11_NPR与风格化渲染/风格化头发高光]]、[[11_NPR与风格化渲染/风格化眼睛]]
- [[11_NPR与风格化渲染/NPR与场景风格导读]]
- [[22_渲染引擎实现/Unreal自定义Mesh Pass]]

示例状态：本页代码用于解释对应的数据和调用约束，完整资源创建、类型与调用环境由项目提供。除文中另列的实际实验外，本页未执行目标引擎编译、GPU捕获或性能计时。

## 参考资料

- [Gooch 等：技术插图光照模型](https://users.cs.northwestern.edu/~ago820/SIG98/abstract.html)：作者摘要中的色相、亮度与轮廓层次；本文 Ramp 与阴影合成是独立风格化方案。
