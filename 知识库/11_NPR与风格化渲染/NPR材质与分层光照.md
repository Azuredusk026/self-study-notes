# NPR材质与分层光照

*[[00_知识库说明/知识地图#卡通着色与角色外观|卡通着色与角色外观专题]]　·　入门读 [[11_NPR与风格化渲染/NPR与场景风格导读|角色与场景的风格]]*

沿用 [[11_NPR与风格化渲染/卡通渲染|卡通渲染]] 的蓝外套和金属胸针。两处都朝向太阳，外套需要一片稳定的蓝，胸针却要随着镜头闪动。如果把整幅画面的亮度切成两档，白色花纹、受光和金属反光都会挤进同一层。可以先分开处理表面的朝向、材质和可见性。

## 从一个像素看材质需要什么

取袖口的一点。法线与灯的方向告诉我们它有多朝向光源，材质编号决定查哪一行色带，底色保留袖口花纹。阴影贴图再告诉我们光有没有被袖子挡住。等到这些量可以单独显示，再把高光和边缘光叠上去。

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

*图 1　同一个明暗坐标可以在不同材质行上取得不同颜色。高光和边缘光还要读取视线。*

## 明暗坐标与颜色层

### 明暗坐标

Lambert 漫反射中与入射角有关的因子可以作为第一种**明暗坐标**。

$$
x=\operatorname{saturate}(\mathbf{N}\cdot\mathbf{L})
$$

Toon 着色器可以用硬阈值函数$w=\operatorname{step}(t,x)$，再用 $w$ 在暗色和亮色间插值。

硬 `step` 在低分辨率、法线变化和动画中容易闪烁。常用 `smoothstep(t-w,t+w,x)` 保留窄过渡带，过渡宽度还可结合 `fwidth(x)` 做屏幕空间抗锯齿。

若要把亮色延伸到背光面，可用 `0.5 * dot(N,L) + 0.5` 保留负半球的差异。局部阈值贴图改变某块布料进入暗层的时机，阴影可见性决定光是否到达。

运算顺序会改变含义。将实时阴影先乘入 $N\cdot L$ 再采样 Ramp，与先采样 Ramp 再乘阴影会产生两种截然不同的明暗规则。

例如明暗坐标为 0.8、阴影可见性为 0.5、阈值为 0.6，先相乘再分层得到 0.4，进入暗层。先按 0.8 分层则进入亮层，再乘 0.5 只降低亮层强度。两者可能都可用，但表达的是不同规则。调试视图分别显示比较前的坐标和选中的层，才能判断变化来自阴影输入还是调色结果。

### Ramp 纹理

Ramp 用明暗坐标采样一维或二维 LUT。与写死 `step` 相比，它能直接控制层数、颜色和过渡宽度。

### 材质行怎样对应纹理坐标

把布料、皮肤、金属和皮革依次画成四行，U 从暗到亮，V 用 `(row + 0.5) / 4` 落在行中心。第二行的中心是 0.375。如果直接用 0.25 开启双线性过滤，采样点会骑在两行之间。若希望昼夜两套色板渐变，先各自取对正确的行，再按时间混合。

颜色图按其制作空间解码，编号和阈值图按线性数据读取。U 用 Clamp，防止亮端绕回暗端。粗 Mip 会把多行合并，硬色块可以固定采第 0 级，横向需要过滤时也可用独立的一维纹理数组。

### Ramp 分层采样

下段用 Half-Lambert 坐标选色，再把遮挡转为一层有色的衰减。`shadowTint` 是乘在现有颜色上的系数。

*Half-Lambert 明暗坐标与二维 Ramp 分层采样（HLSL 片段）*

```hlsl
float ndotl = dot(normalize(normalWS), normalize(lightDirWS));
float halfLambert = ndotl * 0.5 + 0.5;
float2 rampUv = float2(saturate(halfLambert), materialRowUv);
float3 ramp = LightRamp.SampleLevel(PointClamp, rampUv, 0).rgb;
float3 shadow = lerp(shadowTint, float3(1.0, 1.0, 1.0), visibility);
float3 litColor = baseColor * ramp * shadow;
```

点采样适合保留硬分层，线性采样适合平滑过渡。两者都要关闭不期望的 Mip 混合或准备专用 Ramp Mip。把场景阴影直接乘黑会丢掉阴影层的艺术控制，示例用 `shadowTint` 保留色相。验证时分别显示 `halfLambert`、Ramp 和可见性，避免把法线、Ramp 与阴影贴图问题混在一起。

### 分层颜色

设两个明暗边界分别为a、b，且a<b。先计算`u=smoothstep(a-wa,a+wa,x)`、`v=smoothstep(b-wb,b+wb,x)`，并选择宽度使整个区间内u>=v。二级阴影权重是`1-u`，一级阴影为`u-v`，亮部为v，三者均非负且和为一。若两个阈值顺序或软带宽度使u<v，中间层会出现负权重，结果可能越出色板范围。

取边界 0.3 和 0.7，半宽同为 0.05。当 x 为 0.3 时，两个过渡权重 u、v 分别是 0.5 和 0，最暗层和中间层各占一半。当 x 为 0.5 时，中间层独占。用纯红、绿、蓝依次代替三层，可直接观察权重有没有越界。

$$
C=w_0C_{light}+w_1C_{shadow1}+w_2C_{shadow2}
$$

$w_i$ 由 Ramp、阴影贴图、AO 和区域遮罩决定，且和为 1。

阴影色不应简单乘黑。可使用暖冷偏移、固定色板或感知颜色空间调整，但最终要在项目输出颜色空间与色调映射后检查。

多层边界应有明确优先级。例如实时阴影贴图应当能把亮部压入阴影层，但 AO 不应把整个材质无限变暗。

## 材质区域与高光

### 材质ID与区域控制

若用八位归一化纹理保存整数编号，写入 `id/255`，点采样后用 `round(value*255)` 恢复。两块区域的编号为 1 和 3，平均后会凭空得到编号 2。远景可给类别图生成专门的 Mip，或先分开取两种材质结果再按覆盖混合。连续的磨损、高光强度等参数可另用可过滤的遮罩。

### 风格化高光

连续 PBR 高光常与大色块冲突。可以保留 $N\cdot H$ 或微表面 NDF 作为形状基础，用阈值和软边控制最后的高光范围。

$$
s=\operatorname{smoothstep}(t-w,t+w,f(\mathbf{N},\mathbf{L},\mathbf{V},r))
$$

$r$ 是粗糙度或美术控制量。金属可用更硬、更有色的高光。皮肤和布料使用更柔和、受遮罩控制的层。

Fresnel 项在 NPR 中的取舍取决于具体视觉目标。保留 Fresnel 时，需限制其在暗部产生失控亮边。关闭 Fresnel 时，则由显式 Rim 与 Specular 规则维持边缘轮廓可读性。

下面的片元函数先保护退化半角向量，再用指数决定亮斑集中程度，用阈值裁出边界。将胸针遮罩置零时，外套仍保留漫反射。

*风格化高光参数与截断色块求值（HLSL 片段）*

```hlsl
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
    float aaWidth = max(1e-5, max(fwidth(specShape), p.specSmoothness * 0.5));
    float specStep = smoothstep(p.specThreshold - aaWidth, p.specThreshold + aaWidth, specShape);
    return p.specColor * (specStep * specMask * shadowVis * step(1e-4, halfLen));
}
```

### 把边缘光限制在需要的部位

与半角高光不同，边缘光依据视线与法线的夹角。先用 `rimShadowLimit` 降低暗部的响应，再过阈值。若只在阈值之后乘衰减，亮带会变暗，宽度却保持不变。

*暗部受限的风格化边缘光求值（HLSL 片段）*

```hlsl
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

### 多盏灯怎样保住一条主分界

试着让角色站在两盏相向的灯之间。每盏灯各自查色带再相加时，两个暗色基底也会相加，亮部还可能出现两条交界。可以让主灯独自选择漫反射层，合并附加光的连续贡献，再用 `x/(1+x)` 压缩非负补光强度。给结果乘一个上限就能限制补光，避免它把暗层抬到亮层之上。

若希望局部灯接管主光，按角色整体选择光源，在候选灯明显更强时再切换。逐像素选最亮灯会让脸的左右两侧各用一盏主灯。

把 [[11_NPR与风格化渲染/NPR与场景风格导读|河岸画面]] 里的角色带到两盏路灯下。假设蓝外套的两档线性亮度分别为 0.18 和 0.46，希望袖子投在胸前的阴影至少比受光布料暗 0.10。最难保持分界的情况是暗处同时吃到两盏补光，旁边亮处却没吃到。于是可以从要保留的**亮度差**反推补光上限。

```text
暗处亮度 + 最大补光 ≤ 亮处亮度 − 0.10
最大补光 ≤ 0.46 − 0.18 − 0.10 = 0.18
```

若两盏灯在该点的相对强度分别为 1 和 2，先求和再压缩，补光为 `0.18×3/4=0.135`。暗处升至 0.315，与亮处还差 0.145。若把同一个上限分别给两盏灯，补光变成 `0.18×(1/2+2/3)=0.21`，两层就只差 0.07。

把胸针单独画进高光层，暂时关闭它来采样布料两侧。以上计算用的是曝光前的线性亮度。恢复胸针和色调映射后，再在最终画面取一对布料像素。若此时边界才变淡，就能沿显示曲线找到被压缩的亮度区间。

### 与PBR的结合路线

若胸针在转动时辨认不出金属，先决定需要保留哪部分连续响应。

| 结合路线 | 核心着色机制 | 质感与色块特征 | 主要工程权衡 |
|---|---|---|---|
| 传统赛璐璐 / 纯 Ramp | `NdotL` 或 Half-Lambert 经阈值、Ramp 离散分层 | 大色块清晰，轮廓与平面构成主导画面 | 减少色阶易弱化金属、皮革与布料的材质差异 |
| 降色阶化 | 以完整 PBR 光照为底，在输出端压缩色阶 | 保留 PBR 计算出的材质响应差异与卡通色阶感 | 色阶压缩可能削弱高光层次，需配合色板与线条校准 |
| 写实手办风 | 保持连续 PBR 光照，仅对漫反射暗部做饱和度等局部变形 | 光照响应连续，卡通观感由建模造型与材质参数塑造 | 对模型造型精度与灯光布置要求更高，偏离硬边色块风 |
| 分区并存 | 角色主体走 Toon 分层，金属、宝石、皮革等部件走 PBR 或混合 | 皮肤色块干净与硬表面物理质感同步兼顾 | 依赖 ID Map 与材质区域严格分通道，需防 Mip 串类 |

### 参数归属

同一个物体受到两盏灯照射时，过渡宽度由存储位置决定控制粒度。保存到GBuffer的宽度随像素材质变化，保存在光源的数据则随灯变化。

下段直接比较有符号点积 `ndotl`。`toonLightOffset` 移动分界，光源参数 `smoothness` 决定过渡带的总宽度。

*光源级明暗过渡软硬度阈值求值（HLSL 片段）*

```hlsl
float level   = 0.5 - toonLightOffset;
float toonNoL = smoothness > 0.0
    ? smoothstep(level - smoothness * 0.5, level + smoothness * 0.5, ndotl)
    : step(level, ndotl);
```

`smoothness` 为零时使用硬阈值，避免向 `smoothstep` 传入相等边界。负值在参数验证时拒绝。如果 `smoothness` 来自 GBuffer，那么同一个物体被任何光源照射时软硬度都一致，因此无法满足“一盏硬背光配合一盏软补光”的常用打光需求。

反过来，高光的软硬度更适合放在物体上，因为它直接表达材质属性，不同部位需要不同取值。

参数归属由控制对象决定。若艺术目标同时需要灯光软硬和材质局部阈值，可以分别保存两者，再定义组合顺序，避免用单一参数承担两种职责。

## 数据与工程边界

### 二值化的固有问题

先分辨边缘锯齿和造型偏差。

其一，插值法线在三角形内部平滑变化，跨三角形边界时一阶变化率可能出现折点。硬阈值提取等值线以后，边界在三角形连接处可能改变曲率。像素覆盖不足又会增加屏幕锯齿。这两份误差分别来自几何/法线近似与光栅采样，需要分开检查。

其二，更根本的矛盾在于原画明暗分布遵循平面构成与美观规律，本身与三维几何曲率存在结构性差异。这一差异属于表达目标分歧，单靠细分网格提高面数无法消除。

可以在制作资产时调整顶点法线朝向或将简模法线传递至高模，使明暗边界直接服从美术设计造型。编辑后的法线需经导入、变换并写入实际着色输入。延迟路径的GBuffer必须保存着色器真正要使用的方向。

### 阴影与环境光

阴影贴图输出的是光源可见性因子，用于在亮层与暗层之间执行插值或层切换，最终暗部色彩仍由 Ramp 与材质色板决定。

环境光、光照探针或 IBL 能防止暗部完全扁平。NPR 通常对其做压缩或色板映射，保留体积同时维持大色块清晰。

场景 Fog、Exposure 和色调映射会改变层级对比。调材质时必须纳入完整后处理链验证最终观感，确保在曝光与色调映射之后色块层次仍符合预期。

### 风格一致性与质量档

把同一组色板、主光方向、暗部色调和曝光配置应用到角色与场景，局部材质单独控制高光和阈值。

低质量档可减少附加光、MatCap 层、额外遮罩和屏幕空间效果，但应尽量保持同一色板与层级关系。

## 验证方法

- 输出原始 $N\cdot L$、Ramp UV、层 Weight、阴影可见性和材质ID 调试视图。
- 用固定灯光旋转角色，检查边界连续性和法线接缝。
- 在不同 FOV、距离、HDR 曝光和色调映射下比较色块。
- 检查主光切换、多光源重叠、光照探针和实时阴影组合。
- 用灰球、标准角色和场景资产共享一套 Profile 做风格回归。

## 相关主题

**按问题选读**　[[11_NPR与风格化渲染/Face SDF|脸部明暗和投影]] · [[11_NPR与风格化渲染/风格化眼睛|虹膜与角膜反射]] · [[11_NPR与风格化渲染/风格化头发高光|发束高光]]　·　[[00_知识库说明/知识地图#卡通着色与角色外观|专题自测]]

- [[04_光照模型与PBR/BRDF与微表面模型|BRDF与微表面模型]]
- [[05_光照阴影与GI/Shadow Map|Shadow Map]]
- [[11_NPR与风格化渲染/Face SDF|脸部明暗与 Face SDF]]、[[11_NPR与风格化渲染/角色阴影|角色阴影]]、[[11_NPR与风格化渲染/风格化头发高光|风格化头发高光]]、[[11_NPR与风格化渲染/风格化眼睛|风格化眼睛]]
- [[11_NPR与风格化渲染/NPR与场景风格导读|角色与场景的风格]]
- [[22_渲染引擎实现/Unreal自定义Mesh Pass|Unreal自定义Mesh Pass]]

## 参考资料

- [Gooch 等：技术插图光照模型](https://users.cs.northwestern.edu/~ago820/SIG98/abstract.html)，作者摘要中的色相、亮度与轮廓层次。本文 Ramp 与阴影合成是独立风格化方案。
