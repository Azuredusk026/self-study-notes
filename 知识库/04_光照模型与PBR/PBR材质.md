# PBR材质

同一材质换环境后金属感消失，往往是贴图颜色空间、通道语义或光照输入未对齐。先明确 Base Color 与 Metallic 的能量分工，再核对线性导入约定与标定场景。

## 反射语义

### Metalness/Roughness 工作流

常见输入：

- Base Color；
- Metallic；
- Roughness 或 Smoothness；
- Normal；
- Ambient Occlusion；
- Emissive；
- 其他项目 Mask。

同名贴图在不同引擎中可能有不同通道和反向约定。资产规范须同时写明参数物理语义、命名约定与通道打包方式。

### Dielectric 和 Metal

#### 非金属

Base Color 主要描述漫反射颜色。正视角镜面反射率 $F_0$ 通常较低，常见实时模型把默认值设在约 0.04 附近，但真实材料会变化。

剩余能量进入表面并形成漫反射或更复杂的次表面传输。

#### 正入射反射率

对于无吸收电介质，入射介质与透射介质的折射率分别为 $\eta_i$、$\eta_t$，垂直入射时

$$
F_0=\left(\frac{\eta_t-\eta_i}{\eta_t+\eta_i}\right)^2.
$$

空气中取 $\eta_i\approx1$，若材料 $\eta_t=1.5$，则 $F_0=0.04$。这个算例解释了常见默认值 0.04 的来源；折射率明显偏离 1.5 的高折射率电介质需按自身光学参数单独设定 $F_0$。

金属使用包含消光系数的复折射率。光谱反射率依次经过光源光谱、色匹配函数和工作色域转换后得到线性 RGB，三个通道对应加权宽带响应。
这条关系的实用价值在于校验：美术给的材质 $F_0$ 若明显超出已知材料的物理范围，通常是数据错误或工作流混淆，例如把高光强度当成了 $F_0$。

#### 金属

金属几乎没有普通漫反射。Base Color 用来描述有色镜面反射，$F_0$ 可以是彩色。

Metallic 通常应接近 0 或 1。中间值仅用于抗锯齿、脏污过渡或复合材质边界，表达像素覆盖的有效混合比例。

### 漫反射与镜面反射分配

简化实时模型常写成：

$$
k_s=F,\qquad k_d=(1-k_s)(1-metallic)
$$

$F$ 是当前微面入射角的 Fresnel 反射率，$k_d$ 用它衰减漫反射。它以逐方向局部近似体现反射和透入表面的竞争关系，完整半球能量分配仍需结合积分或补偿模型处理。

#### 半球能量约束

固定一个入射方向 $\omega_i$，把所有出射方向的反射能量相加，必须满足

$$
E(\omega_i)=\int_{\Omega}f_r(\omega_i,\omega_o)
(\mathbf N\cdot\omega_o)d\omega_o\le1.
$$

$E$ 是方向到半球的反射率。满足互易性时，也可固定出射方向、对入射方向积分进行白炉检查。Lambert 的 $f_d=\rho/\pi$ 给出 $E=\rho$，因为余弦半球积分等于 $\pi$。

微表面模型的 $E$ 同时取决于粗糙度、视角、遮蔽和多次散射，须经半球积分求得，单一方向对上的 $F(V\cdot H)$ 仅作局部近似。$(1-F)$ 因而是便于实时计算的局部分配近似；严格的层模型需要处理光透入、内部散射和再次穿出界面的能量，或根据半球积分建立补偿表。
单次散射近似没有计算光在微面间的多次反弹，粗糙且高反射率的表面可能因此偏暗。Kulla–Conty一类补偿根据半球反射量估计这份缺失贡献；具体引擎是否启用以及采用哪种近似，需核对目标模型。排查时固定曝光、材质参数和IBL约定，再比较有无补偿的结果。

## 纹理参数

### Base Color 的边界

Base Color 不应包含：

- 烘焙高光；
- 固定方向的阴影；
- 环境 AO 造成的大面积黑边；
- Tone Mapping 后的画面颜色。

否则材质换到新灯光下会重复计算这些效果。

Base Color 是颜色纹理，通常按 sRGB 读取并在线性空间参与光照。Metallic、Roughness、AO 和 Mask 是数据，不应做 sRGB 解码。

### Roughness

Roughness 描述微表面法线分布的展宽程度，直接控制高光波瓣的集中与发散形态。

- 低 Roughness：高光集中，反射清晰；
- 高 Roughness：高光展开，反射模糊；
- 积分后的能量由整个反射模型决定，需区分波瓣变宽与单次散射损失。

把 Roughness 调高后画面变暗，通常源于 NDF 展宽、几何项、IBL 预过滤、单次散射能量损失或曝光设置，粗糙度本身仅重新分配反射方向分布。

### Ambient Occlusion

AO 近似局部几何对环境光的遮挡。它通常不应直接乘到所有直接光上。

常见做法：

- 影响间接漫反射；
- 使用 Specular Occlusion 近似间接镜面遮挡；
- 与屏幕空间或烘焙 AO 组合时避免重复变黑。

AO 表达局部几何对环境光的立体角可见性，属于光照遮蔽因子；材质本身的脏污变色应绘制在 Base Color 中。

### Emissive

Emissive 表示表面自己发出的 Radiance。它是否真正照亮其他物体，取决于 GI 系统。只把像素写得很亮，通常只会影响自身颜色和 Bloom。

HDR Emissive 应在线性空间保存和计算。最终画面亮度还会受曝光和 Tone Mapping 影响。

### 贴图通道打包

把 AO、Roughness、Metallic 打进一张 ORM 纹理可以减少资源绑定和采样次数，但需要权衡：

- 三个通道是否需要相同分辨率；
- 是否一起使用 Mipmap；
- 压缩格式对各通道的误差；
- 资产更新时是否产生无关通道重打包；
- Alpha 通道会不会改变压缩格式大小。

通道打包属于针对资源绑定与采样带宽的工程优化策略，与 PBR 反射模型的数学定义相互独立。

以下 HLSL 机制片段接收硬件解码后的线性 `linearBaseColor`、线性 ORM 打包贴图采样值与无量纲材质参数，输出规范化后的材质结构体及用于间接镜面的 `specularAO`：

```hlsl
// @title: 解包 ORM 线性通道并推导折射率 F0 与间接镜面遮挡 | HLSL 机制片段
struct PBRMaterialParams {
    float3 baseColor;
    float  metallic;
    float  roughness;
    float  alpha;
    float3 F0;
    float  diffuseAO;
    float  specularAO;
};
PBRMaterialParams UnpackPBRMaterial(
    float3 linearBaseColor, float3 ormLinear, float ior, float NdotV, bool useSmoothness) {
    PBRMaterialParams mat;
    mat.baseColor = max(linearBaseColor, 0.0);
    mat.diffuseAO = saturate(ormLinear.r);
    float rawRough = useSmoothness ? (1.0 - ormLinear.g) : ormLinear.g;
    mat.roughness = clamp(rawRough, 0.045, 1.0); // 下限保护，防止镜面波瓣退化产生 NaN
    mat.alpha     = mat.roughness * mat.roughness;
    mat.metallic  = saturate(ormLinear.b);
    float ratio = (ior - 1.0) / max(ior + 1.0, 1e-4);
    float3 dielectricF0 = (ratio * ratio).xxx;
    mat.F0 = lerp(dielectricF0, mat.baseColor, mat.metallic);
    mat.specularAO = saturate(
        pow(saturate(NdotV) + mat.diffuseAO, exp2(-16.0 * mat.roughness - 1.0)) - 1.0 + mat.diffuseAO);
    return mat;
}
```

### 一份材质从导入到求值

下面的流程图追踪了一套标准 PBR 贴图从纹理采样解码到最终着色的完整路径，请重点观察 sRGB 与线性数据贴图的分叉点以及 AO 仅介入间接光的汇聚位置。

```mermaid
flowchart LR
    BC["Base Color 纹理\n(sRGB 编码)"] -->|"硬件 sRGB 转线性"| LinBC["线性 Base Color"]
    ORM["ORM 打包纹理\n(线性数据，禁用 sRGB)"] -->|"直接读取各通道"| Param["AO / Roughness / Metallic"]
    Nrm["Normal Map\n(切线空间 BC5 线性)"] -->|"解码与 TBN 变换"| N["世界着色法线 N"]

    LinBC --> F0["F0 = lerp(0.04, baseColor, metallic)\n漫反射与金属镜面分工"]
    Param --> F0
    Param --> Alpha["α = roughness^2\n控制 NDF 展宽"]
    N --> Eval["Direct BRDF 与 IBL 求值\nks = F, kd = (1 - F)(1 - metallic)"]
    F0 --> Eval
    Alpha --> Eval
    Param -->|"AO 仅作用于间接光"| Eval
    Eval --> Out["线性 HDR 表面着色结果"]
```
*Fig. 01 · 流程图：Base Color、ORM 与 Normal Map 经颜色空间解码后在 PBR 材质参数与光照求值阶段的数据流向。*

设资产Base Color存sRGB灰值0.5，Metallic=0，Roughness=0.5。采样解码得到线性Base Color约0.214，两个数据通道保持原值；粗糙度映射得到alpha=0.25，电介质F0取本资产折射率对应的0.04。直接光函数收到这些线性参数后计算漫反射与镜面，再乘一次光源贡献和可见性。

若把Roughness误设为sRGB，0.5会被读成约0.214，平方后alpha约0.0458，材质突然接近光滑表面。若把Base Color当线性读取，漫反射输入从0.214变成0.5，能量约放大2.34倍。只看最终金属球或调曝光，会混淆这两类错误；逐通道输出能直接检查资产语义。

| 材质贴图 | 物理语义 | 导入颜色空间 | 常见打包与数值边界 | 典型误配症状 |
| :--- | :--- | :--- | :--- | :--- |
| Base Color | 非金属漫反射反照率 / 金属有色 $F_0$ | sRGB（采样解码至线性） | 去除烘焙阴影、高光与大面积黑边 AO | 按线性直读导致灰值 0.5 能量放大约 2.34 倍 |
| Metallic | 电介质与金属混合权重 | 线性数据（关闭 sRGB） | 主要取 0 或 1，中间值用于边界过渡 | 中间值大面积误用使金属感与漫反射发灰 |
| Roughness | 微表面法线分布展宽（常平方为 $\alpha$） | 线性数据（关闭 sRGB） | 核对与 Smoothness 的正反方向约定 | 误设 sRGB 使 0.5 变为 0.214、表面异常光滑 |
| Ambient Occlusion | 局部几何对环境光的立体角遮挡 | 线性数据（关闭 sRGB） | 作用于间接漫反射与镜面遮挡 | 直接乘入全部直接光导致亮部发黑 |
| Normal Map | 切线空间微表面法线扰动 | 线性数据（BC5 / 法线导入） | 核对 DirectX 与 OpenGL 的 Y 轴朝向 | Y 轴相反使凹凸反转，误设 sRGB 使方向偏斜 |
| Emissive | 表面自发光辐射亮度 | 线性 HDR（按工作色域解码） | 驱动自身亮度与 Bloom，全局照亮依赖 GI | 缺少曝光与线性标定导致过曝或色偏 |

## 资产与标定

### PBR 资产检查

#### 语义

- Base Color 是否去除了光照和高光？
- Metallic 是否符合材质类型？
- Roughness 是否使用正确正反方向？
- Normal 使用 DirectX 还是 OpenGL Y 方向？

#### 导入

- 颜色纹理和数据纹理的 sRGB 标记；
- Normal Map 导入类型；
- 压缩格式；
- Mipmap 和 Streaming；
- 通道打包和平台 Override。

#### 范围

验证阈值应结合材质类型、扫描来源与项目美术风格分级设定：工具先报告异常，再允许登记有依据的例外，避免对所有资产施加单一 Min/Max 暴力裁剪。

以下 Python 参考实现以资产导入元数据与线性通道采样统计为输入（反照率亮度为无量纲线性 $[0,1]$），输出越界与颜色空间误配诊断清单：

```python
# @title: 检查 PBR 贴图 sRGB 标记与线性亮度分位数区间 | Python 参考实现
from dataclasses import dataclass
@dataclass
class TextureImportMeta:
    slot: str           # "base_color" | "orm" | "normal"
    srgb_enabled: bool
    p05_lum: float      # 线性亮度 5% 分位（无量纲 [0, 1]）
    p95_lum: float      # 线性亮度 95% 分位
    mid_metallic_ratio: float = 0.0  # Metallic 落于 (0.05, 0.95) 的像素占比
def audit_pbr_texture(meta: TextureImportMeta, allow_exceptions: set[str]) -> list[str]:
    issues: list[str] = []
    if meta.slot == "base_color":
        if not meta.srgb_enabled:
            issues.append("base_color 未开启 sRGB 解码视图")
        if meta.p05_lum < 0.02 and "dark_material" not in allow_exceptions:
            issues.append(f"暗部线性亮度偏低 (p05={meta.p05_lum:.3f} < 0.02)")
        if meta.p95_lum > 0.90 and "bright_snow" not in allow_exceptions:
            issues.append(f"亮部线性亮度偏高 (p95={meta.p95_lum:.3f} > 0.90)")
    elif meta.slot in ("orm", "normal"):
        if meta.srgb_enabled:
            issues.append(f"{meta.slot} 数据贴图误启用了 sRGB 视图")
        if meta.slot == "orm" and meta.mid_metallic_ratio > 0.15 and "blended_mask" not in allow_exceptions:
            issues.append(f"Metallic 中间过渡占比过高 ({meta.mid_metallic_ratio:.1%})")
    return issues
```

### 材质标定场景

一个稳定的材质检查场景应包含：

- 中性灰背景；
- 已知强度和色温的主光；
- 可控 HDRI；
- 灰球、镜面球和 Roughness/Metallic 阶梯；
- 固定曝光；
- 与目标平台一致的 Tone Mapping。

单一风格化灯光下的观感容易掩盖反照率越界或能量失衡，材质参数的正确性须在多套中性标定光照下交叉验证。

### 漫反射与镜面能量分配

下列 HLSL 调用片段使用 [[04_光照模型与PBR/BRDF与微表面模型]] 中展开的 `EvaluateDirectResponse`。输入颜色已在线性空间，方向已归一化，`incidentContribution` 包含光源强度与距离衰减，`visibility` 为 $[0,1]$ 的可见性。

```hlsl
// @title: 根据金属度插值 F0 并调用直接光 BRDF 响应函数 | HLSL 机制片段
float3 dielectricF0 = 0.04.xxx; // 本资产约定 etaIncident=1，etaTransmitted=1.5
float3 F0 = lerp(dielectricF0, baseColor, metallic);
float3 response = EvaluateDirectResponse(
    N, V, L, baseColor, metallic, roughness, F0);
float3 result = response * incidentContribution * visibility;
```

`metallic=1` 时，漫反射权重归零，Base Color 控制镜面颜色；`metallic=0` 时，Base Color 控制漫反射，镜面正入射值由电介质参数控制。函数已经乘过入射余弦。仅看最终画面很难判断重复乘法，验证时应同时保存参数值、直接光响应和白炉积分值。

本页的数值依据与 BRDF 共用 [光照模型检查](../examples/revision/test_lighting.py)。该脚本仅检验正文声明的单次散射数学模型，完整材质导入管线与目标引擎运行时尚未执行验证。

## 验证方法

- 用灰球与镜面球对比参考实现，球面便于在一个物体上检查多种法线方向和高光形状。
- 把 Metallic 在 0 与 1 之间扫一遍，中间值区域不应出现大面积异常发亮或发暗。
- 单独输出 $k_d$ 与 $F$，在微面入射角趋于掠射时检查其变化；宏观 $N\cdot V$ 不能替代 $V\cdot H$。
- 固定曝光、光照、粗糙度与 $F_0$，比较有无多次散射补偿的能量；高反射率材料通常更容易显示差异，低反射率材料的变化可以很小。
- 换 HDRI 环境重测：只在单一灯光下好看的材质，参数多半不可靠。
- 用资产采用的折射率或测量数据反查 $F_0$，记录入射介质、色域和近似条件。
- 检查 sRGB 标记：Base Color 走 sRGB，其余数据纹理不走，反了会整体偏亮或偏灰。

## 相关主题

- [[04_光照模型与PBR/BRDF与微表面模型]]
- [[04_光照模型与PBR/皮肤次表面散射]]
- [[06_纹理技术/纹理采样与过滤]]
- [[07_颜色与后处理/颜色空间]]、[[07_颜色与后处理/Alpha表示]]、[[07_颜色与后处理/HDR与曝光]]
- [[15_资产与工具管线/资产构建与发布]]

示例与验证范围：代码按文中前提解释机制，完整类型、资源和项目状态需由接入工程补齐。完整目标引擎运行与GPU性能为UNVERIFIED；正文给出的机制与实际实验范围分别记录。

## 参考资料

- [Google Filament：Material system](https://google.github.io/filament/main/filament.html#materialsystem)，核对材料参数及能量损失。
- Adobe Substance 3D, *PBR Guide*.
- Epic Games, *Physically Based Materials*.
