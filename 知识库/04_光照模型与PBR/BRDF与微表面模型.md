# BRDF与微表面模型

*[[00_知识库说明/知识地图#材质与表面反射|材质与表面反射专题]]　·　入门读 [[04_光照模型与PBR/PBR材质|PBR 材质]]*

把金属球磨粗，高光变宽、峰值降低。球面上最亮的一点暗了，整颗球反射的光也少了吗？

这个问题恰好戳中了**双向反射分布函数**（Bidirectional Reflectance Distribution Function，BRDF）最容易混淆的两层含义：单方向的响应，和整个半球的积分。传统 Blinn-Phong 用指数 $p$ 硬凑高光形状，参数不对应任何物理量，能量还要事后归一化；一旦美术把高光调宽，整颗球的亮度就跟着一起掉。微表面模型（microfacet model）通过把粗糙表面看成无数微小镜面，让展宽与能量各由不同项负责，代价是每个方向上的响应都要经得起**能量守恒**（energy conservation）检验。

先约定全文的符号与量纲。$\omega_i$、$\omega_o$ 分别是入射与出射方向，$\mathbf{N}$ 为宏观表面法线，$\mathbf{V}=-\omega_o$ 指向相机，$\mathbf{L}=-\omega_i$ 指向光源，$\mathbf{H}=(\mathbf{L}+\mathbf{V})/\lVert\mathbf{L}+\mathbf{V}\rVert$ 为半向量，$\mu$ 一般指代某个方向与法线的点积。线性颜色空间、单位向量、弧度制立体角贯穿全文。粗糙度约定为 $\alpha=roughness^2$，镜面反射率 $F_0$ 由金属度和线性 Base Color 共同决定，$\mathbf{N}\cdot\mathbf{L}$ 与 $\mathbf{N}\cdot\mathbf{V}$ 在调用前已保证大于零。

下面四个环节就是把这颗球从“看着像”推到“量得准”的过程：

1. **单个方向看得见多少，和整个半球总共有多少是两件事**：为什么高光中心读数减半，半球积分却几乎不动？分区累加表就是最直接的证据。
2. **$D$、$G$、$F$ 和那个 $4(\mathbf{N}\cdot\mathbf{L})(\mathbf{N}\cdot\mathbf{V})$ 各自从哪来**：微表面法线分布、遮蔽与阴影、界面反射，以及立体角雅可比，谁都不能省。
3. **可分离 Smith 与高度相关 Smith 差多少**：一对掠射方向上，前者给 $G=1/9$，后者给 $1/5$，高光亮度相差 1.8 倍。
4. **粗糙表面为什么在白色环境下偏暗**：单次散射丢掉的微面间二次反弹能量怎么估？白炉积分 $E=1-\ln 2\approx0.30685$ 就是一把标尺。

## 反射积分

先摆出这套体系的地基：辐射度量的单位，以及把入射光和出射光联系起来的积分式。后面所有项都挂在这个式子上下文中。

### 辐射量与单位

- Radiant Flux：单位时间传输的总辐射能量，单位 W。
- Irradiance：单位面积接收到的通量，单位 W/m²；它已经对入射方向积分。
- Radiance：沿某方向、单位投影面积、单位立体角传输的通量，单位 W/(m²·sr)。渲染方程主要用它。

在工程中经常统称“光强”或“亮度”，但推导和单位换算时不能混用。

### Rendering Equation

表面点沿方向 $\omega_o$ 的出射 Radiance：

$$
L_o(x,\omega_o)=L_e(x,\omega_o)+
\int_{\Omega}f_r(x,\omega_i,\omega_o)
L_i(x,\omega_i)(\mathbf n\cdot\omega_i)\,d\omega_i
$$

- $L_e$：自发光；
- $L_i$：入射 Radiance；
- $f_r$：BRDF；
- $\mathbf n\cdot\omega_i$：入射方向对表面投影面积的影响；
- $\Omega$：表面法线上方半球。

实时渲染很少直接求完整积分。点光源、方向光等离散光源把部分积分变成少量求和；IBL、Lightmap、Probe 和光追则用不同方式近似剩余部分。

辐射度量和渲染方程把“反射多少”定义清楚了，接下来要选一个具体的 $f_r$ 形态。从最朴素的经验模型起步，能看清哪些参数是人为凑出来的。

## 表面反射模型

![GGX法线分布长尾展宽与微表面几何掩蔽及二次反弹能量示意](../assets/illustrations/brdf-ggx-lobes.svg)

*图 1　左图按真实 GGX 公式绘出不同粗糙度的长尾法线分布与 Blinn-Phong 对比；右图展示 V 型凹槽掩蔽与二次反弹逃逸光。*

### Lambert Diffuse

理想漫反射向所有出射方向分布相同。BRDF 为：

$$
f_d=\frac{\rho}{\pi}
$$

$\rho$ 是表面反照率。$1/\pi$ 用来满足能量守恒：对半球积分后，总反射能量不会超过入射能量。

实时 Shader 中常看到 `albedo * saturate(dot(N,L))`，省略的 $1/\pi$ 可能被光源单位、引擎约定或美术标定吸收。排查代码是否缺少 $1/\pi$ 时，须先结合整套光照单位与曝光约定一并核对。

### Phong 和 Blinn-Phong

Phong 使用反射方向 $\mathbf R$ 与视线 $\mathbf V$：

$$
I_s\propto\max(0,\mathbf R\cdot\mathbf V)^p
$$

Blinn-Phong 使用半角向量：

$$
\mathbf H=\frac{\mathbf L+\mathbf V}{\lVert\mathbf L+\mathbf V\rVert},
\qquad I_s\propto\max(0,\mathbf N\cdot\mathbf H)^p
$$

指数 $p$ 越大，高光越集中。它们便宜直观，但参数不直接对应稳定的物理材质，能量也需要额外归一化。

正因为它不满足物理约束，一旦把这类模型接进 PBR 管线，第一个暴露的问题就是能量账对不上。下面把这几条硬约束逐条列出来。

## 物理约束

固定入射方向，把 BRDF 乘以出射方向的投影余弦，再对上半球积分。对于被动反射表面，结果应落在 $[0,1]$ 内。窄高光中心的 BRDF 可以大于 $1\,\mathrm{sr}^{-1}$，把它钳到 1 会削掉峰值，光滑金属尤其明显。

普通互易材料的 BRDF 还应处处非负，并满足 Helmholtz 互易性。交换入射方向和出射方向，有

$$
f_r(\omega_i,\omega_o)=f_r(\omega_o,\omega_i)
$$

直接光函数往往已经乘了入射余弦。交换光源和相机后，这个余弦会变，所以比较互易性时要取乘余弦之前的 BRDF。

### 只看高光中心，会漏掉多少光

在球面上选定一点，固定入射方向，想象用一圈探头从不同角度接收反射光。正对高光的探头读数降低时，旁边几个探头的读数可能都在升高。相机拍一张照片，每个表面点只给相机一个方向的读数。把照片里的像素加起来，仍然缺少这个点向其他方向反射的光。

把出射半球粗分成高光中心和外围。先给每个方向乘上出射余弦，再按它代表的立体角累加。假设两区的余弦加权立体角分别为 0.1 和 $\pi-0.1$，两者之和就是整个半球的 $\pi$。下表用分区内恒定的 BRDF 练习积分，单位为 $\mathrm{sr}^{-1}$。

| 表面 | 中心的 BRDF | 外围的 BRDF | 总反射比例 |
|---|---|---|---|
| 抛光 | 6 | 0.05 | $6×0.1+0.05×(\pi-0.1)≈0.752$ |
| 磨粗 | 3 | 0.15 | $3×0.1+0.15×(\pi-0.1)≈0.756$ |

中心读数减半，总量却几乎没变。若第二行的外围仍只有 0.05，总量就降到约 0.452。换成真实的 GGX，可以把两区细分，逐方向算出下文的微表面响应再做同样的累加。若使用已乘入射余弦的着色函数做白炉测试，就固定视线、遍历来光方向，每项只再乘立体角。多乘一次余弦会压低斜向来光的贡献。

## 微表面分解

### 微表面模型

微表面模型把粗糙表面看成许多微小镜面。宏观高光由三部分组成：

$$
f_s=\frac{D(\mathbf H)F(\mathbf V,\mathbf H)G(\mathbf L,\mathbf V)}
{4(\mathbf N\cdot\mathbf L)(\mathbf N\cdot\mathbf V)}
$$

要把光从 $L$ 反射到 $V$，微面的法线必须沿半向量 $H$。$D$ 描述这种朝向的微面有多少，$G$ 估计其中多少既能被照到又能被看见，$F$ 决定光在界面反射的比例。

```mermaid
flowchart LR
    In["输入单位向量 N, V, L\n线性材质 baseColor, metallic, roughness, F0"] --> Pre["预计算半向量与粗糙度\nH = normalize(V + L)\nα = max(roughness^2, 0.002)"]
    Pre --> D["法线分布 D(N·H, α)\nGGX 微表面朝向密度"]
    Pre --> G["几何遮蔽 G(N·V, N·L, α)\nSmith Masking 与 Shadowing"]
    Pre --> F["菲涅尔 F(V·H, F0)\nSchlick 掠射反射率"]
    D --> Spec["镜面响应（含 NoL）\nD · G · F / (4 · N·V)"]
    G --> Spec
    F --> Spec
    F --> Diff["漫反射响应（含 NoL）\n(1 - F) · (1 - metallic) · baseColor · N·L / π"]
    Spec --> Out["直接光单向响应\n再乘光源贡献与可见性"]
    Diff --> Out
```
*粗糙度会改变高光的形状。沿图中的两条分支看，微表面朝向的分布和相互遮挡分别怎样变化。*

#### D：Normal Distribution Function

$D(\mathbf H)$ 描述半角方向附近的微表面面积密度。它满足 $\int D(\mathbf H)(\mathbf N\cdot\mathbf H)d\omega_H=1$，因此可用于重要性采样的归一化概率密度为 $D(\mathbf H)(\mathbf N\cdot\mathbf H)$，包含法线投影余弦因子。

各向同性 GGX 使用

$$
D(\mu,\alpha)=\frac{\alpha^2}{\pi[\mu^2(\alpha^2-1)+1]^2},\qquad \mu=\mathbf N\cdot\mathbf H.
$$

GGX 的尾部衰减较慢，高光中心以外仍有可见反射。令 $H=N$，上式化成 $D=1/(\pi\alpha^2)$。把 $\alpha$ 减半，峰值便升到四倍，投影面积积分仍为 1。

#### F：Fresnel

描述光到达微表面后有多少被反射。Schlick 近似：

$$
F=F_0+(1-F_0)(1-\mathbf V\cdot\mathbf H)^5
$$

$F_0$ 是正视角反射率。掠射角通常趋近更强反射。

#### G：Geometry Term

描述微表面之间的 Masking 和 Shadowing。一些面朝观察者的微表面可能被其他微表面挡住，或收不到光。

本文采用可分离 Smith 近似 $G=G_1(N\cdot V)G_1(N\cdot L)$，其中

$$
G_1(\mu)=\frac{2\mu}{\mu+\sqrt{\alpha^2+(1-\alpha^2)\mu^2}}.
$$

它分别估计观察方向与入射方向可见的微面比例。**高度相关 Smith** 会联合考虑两种遮蔽，切换模型时须同步重新生成配套的积分表。分母中的 $4(N\cdot L)(N\cdot V)$ 严格来源于微面半向量到宏观反射方向的立体角雅可比与投影面积换算，属于微表面辐射度学的推导项。

用一对掠射方向量一下两种 Smith 模型的差距。令 $\alpha=1$，光线和视线与法线的点积都为 0.2。此时 $G_1=2×0.2/(1+0.2)=1/3$。[镜面反射参考](../examples/revision/lighting_models.py)的 `specular` 把两次 `g1` 相乘，得到 $G=1/9$。下表中的乘积对应这种可分离写法。

高度相关 Smith 用同一微面所处的高度联系两个方向的可见性。写成 $\Lambda(\mu)=1/G_1(\mu)-1$，联合项为 $G=1/(1+\Lambda_V+\Lambda_L)$。这里两个 $\Lambda$ 都是 2，结果为 $1/5$，其余各项相同时高光亮度变为原来的 1.8 倍。若把视线移到正上方，$\Lambda_V=0$，两式都只剩光线方向的 $G_1$。正视球心很难看出这处差别。

下表把这一节的三个函数和它们各自的归一化职责归到一处，方便对照代码逐项排查。

| BRDF 组成项 | 物理语义 | 常见实时形式 | 能量约束与调试关注点 |
| :--- | :--- | :--- | :--- |
| 法线分布 $D(\mathbf H)$ | 半角方向附近的微表面面积密度 | GGX / Trowbridge-Reitz（$\alpha=\text{roughness}^2$） | 满足 $\int D(\mathbf H)(\mathbf N\cdot\mathbf H)d\omega_H=1$；设 $\alpha$ 下限防镜面奇点 |
| 菲涅尔项 $F(\mathbf V,\mathbf H)$ | 光线到达微面时的反射比例 | Schlick：$F_0+(1-F_0)(1-\mathbf V\cdot\mathbf H)^5$ | 掠射角趋近强反射；电介质取低 $F_0$，金属由 `baseColor` 决定 |
| 几何遮蔽 $G(\mathbf L,\mathbf V)$ | 微表面间的视线遮挡与光照阴影 | 可分离或高度相关 Smith $G_1(\mathbf N\cdot\mathbf V)G_1(\mathbf N\cdot\mathbf L)$ | 切换可分离与高度相关模型时须同步重烘配套 IBL 积分表 |
| 雅可比归一化分母 | 半向量到出射方向的立体角与投影换算 | $4(\mathbf N\cdot\mathbf L)(\mathbf N\cdot\mathbf V)$ | 乘入射余弦 `NoL` 后约去分子分母中的 `NoL`，防止重复乘除 |
| 漫反射与多次散射 | 透射散射底色与微面间二次反弹补偿 | Lambert $(1-F)(1-m)\rho/\pi$ + 预积分多散射补偿 | 单次微表面在高粗糙度下白炉积分 $E<1$，需区分模型近似与代码错漏 |

#### 代码中的组合顺序

三个函数都使用单位向量之间的夹角余弦。`alpha` 控制微面分布宽度，`F0` 是线性空间的正入射反射率。

*计算 GGX 分布、可分离 Smith 遮蔽与 Schlick 菲涅尔项（HLSL 片段）*

```hlsl
// @title: GGX 分布 + Smith G1 + Schlick 菲涅尔 | 三项微表面 BRDF 基元
static const float PI = 3.14159265359;

float DistributionGGX(float NoH, float alpha)
{
    float a2 = alpha * alpha;
    float denominator = NoH * NoH * (a2 - 1.0) + 1.0;
    return a2 / (PI * denominator * denominator);
}

float SmithG1(float cosine, float alpha)
{
    float a2 = alpha * alpha;
    return 2.0 * cosine /
        (cosine + sqrt(a2 + (1.0 - a2) * cosine * cosine));
}

float3 FresnelSchlick(float VoH, float3 F0)
{
    float f = pow(1.0 - VoH, 5.0);
    return F0 + (1.0 - F0) * f;
}
```

`N`、`V`、`L` 是同一空间中的单位向量，`V` 和 `L` 从表面分别指向相机和光源。将镜面项乘上 `NoL` 后，分母里的同一因子正好约掉。调用端只需再乘光源贡献、可见性和距离衰减。

*组合微表面镜面项与 Lambert 漫反射直接光响应（HLSL 片段）*

```hlsl
// @title: 组合镜面与 Lambert 漫反射 | 把 NoL 折进分母，避免先除再乘
float3 EvaluateDirectResponse(
    float3 N, float3 V, float3 L,
    float3 baseColor, float metallic, float roughness, float3 F0)
{
    float NoL = dot(N, L);
    float NoV = dot(N, V);
    if (NoL <= 0.0 || NoV <= 0.0) return 0.0;
    float3 H = normalize(V + L);
    float NoH = saturate(dot(N, H));
    float VoH = saturate(dot(V, H));
    float alpha = max(roughness * roughness, 0.002);
    float D = DistributionGGX(NoH, alpha);
    float G = SmithG1(NoV, alpha) * SmithG1(NoL, alpha);
    float3 F = FresnelSchlick(VoH, F0);
    // 合并 BRDF 与 NoL，避免先除再乘 NoL。
    float3 specularResponse = D * G * F / (4.0 * NoV);
    float3 diffuseWeight = (1.0 - F) * (1.0 - metallic);
    return diffuseWeight * baseColor * NoL / PI + specularResponse;
}
```

两个方向都在上半球时，`V+L` 非零。`alpha` 下限把理想镜面替换为有限宽度波瓣，属于明确的数值近似；材质端与 IBL 烘焙端要采用相同映射。极小值计算需保证足够浮点精度，并在目标平台上实测半精度数值稳定性。

这里的 $(1-F)$ 属于简化逐方向漫反射衰减近似，完整半球能量守恒仍需通过积分校验；半球能量与材料参数的关系见 [[04_光照模型与PBR/PBR材质|PBR材质]]。

以N=V=L=(0,0,1)、roughness=1、metallic=1、F0=0.04作为单方向检查。H=N，alpha=1，D=1/π，两个G1均为1，F=0.04，含NoL的镜面响应为`0.04/(4π)≈0.0031831`。metallic=1使漫反射为零。把光转到背面，入口应直接返回零。

这个方向点值仅反映单个入射-出射方向对的响应，材料总反射率须由白炉积分遍历整个半球得出。正面点值正确而白炉偏差很大时，应优先检查角度变化、测度和样本权重，避免强行把单点响应缩放到 1。

代码跑通只说明单方向对了。要让它跨引擎可用，还得把参数映射和丢失的能量一并交代清楚，这是下一节的两件事。

## 参数与能量

### 粗糙度映射

不同 BRDF 对 Roughness 的映射不同。引擎还可能使用 $\alpha=roughness^2$ 让美术控制更线性。

跨引擎复制 Roughness 时要核对：

- 输入是 Roughness 还是 Smoothness；
- 是否平方；
- NDF 和 Geometry Term；
- IBL 预过滤的 Roughness 到 Mip 映射；
- 纹理是否经过正确颜色空间解码。

在这套参数化中，`inputRoughness` 控制分布宽度，`reflectance` 控制电介质的正入射反射率。金属度增加时，`f0` 逐渐转向线性 `baseColor`。

*解码 PBR 材质输入并计算粗糙度平方 alpha 与 F0（HLSL 片段）*

```hlsl
// @title: 解码材质输入 | 粗糙度平方映射 alpha 与金属度插值 F0
struct MaterialInputs {
    float3 baseColor;       // 线性空间反照率 [0, 1]
    float  metallic;        // 金属度 [0, 1]
    float  inputRoughness;  // 原始粗糙度或光滑度 [0, 1]
    float  reflectance;     // 电介质反射控制量（默认 0.5 对应 F0=0.04）
};
struct BrdfSurfaceParams {
    float3 diffuseAlbedo;
    float3 f0;
    float  perceptualRoughness;
    float  alpha;
};
BrdfSurfaceParams BuildBrdfSurface(MaterialInputs src, bool isSmoothnessInput) {
    BrdfSurfaceParams p;
    float perceptual = isSmoothnessInput ? (1.0 - src.inputRoughness) : src.inputRoughness;
    p.perceptualRoughness = clamp(perceptual, 0.045, 1.0);
    // 平方映射让美术感知变化更均匀，并保持与 IBL 烘焙端相同的下限
    p.alpha = max(p.perceptualRoughness * p.perceptualRoughness, 0.002);
    float dielectricF0 = 0.16 * src.reflectance * src.reflectance;
    p.f0 = lerp(float3(dielectricF0, dielectricF0, dielectricF0), src.baseColor, src.metallic);
    p.diffuseAlbedo = src.baseColor * (1.0 - src.metallic);
    return p;
}
```

### 多次散射

单次微表面模型会把被 Masking/Shadowing 挡住的能量直接丢掉，粗糙材质可能显得过暗。多次散射补偿会估计这些能量在微表面间再次反射后的贡献。

实时引擎通常借助解析近似或预积分查表估计这部分能量，以控制单帧着色成本。

以下 HLSL 参考实现采用定向反照率查表进行镜面多次散射能量补偿：输入为 BRDF LUT 在 $(N\cdot V, \text{perceptualRoughness})$ 处返回的系数 `dfg` 与材质 `f0`，依据单次散射积分 $E_{ss}=A+B$ 计算补偿倍率并乘到单次镜面结果 `singleScatterSpec` 上。

*基于定向反照率 LUT 计算镜面多次散射能量补偿（HLSL 片段）*

```hlsl
// @title: 镜面多次散射能量补偿 | 用定向反照率 LUT 补回微面间二次反弹
// dfg.xy 为 BRDF LUT 在 (NoV, perceptualRoughness) 处的 (A, B) 积分系数
float3 ApplyMultiScatterCompensation(
    float3 singleScatterSpec,
    float2 dfg,
    float3 f0)
{
    // 单次散射白炉定向反照率 E_ss = A + B，高粗糙度下会明显小于 1
    float directionalAlbedo = clamp(dfg.x + dfg.y, 1e-4, 1.0);
    float missingEnergyRatio = (1.0 - directionalAlbedo) / directionalAlbedo;

    // 多次反弹按平均菲涅尔 f0 近似衰减，补偿系数随粗糙度平滑增大
    float3 energyCompensation = 1.0 + f0 * missingEnergyRatio;
    return singleScatterSpec * energyCompensation;
}

float3 EvaluateCompensatedIblSpecular(
    float3 prefilteredEnv,
    float2 dfg,
    float3 f0)
{
    float3 singleScatter = prefilteredEnv * (f0 * dfg.x + dfg.y);
    return ApplyMultiScatterCompensation(singleScatter, dfg, f0);
}
```

## 验证方法

用窄光源照粗糙度阶梯球，固定曝光，分别看高光宽度和峰值。直接光的高光正常、环境反射却过早模糊时，先比较两条路径使用的粗糙度映射。

再把所有入射方向的辐亮度设为 1，做白炉测试（White Furnace Test）。此时相机读到的线性值就是 $E(V)=\int f_r(L,V)(N\cdot L)d\omega_L$。无吸收且所有能量最终都反射出去的模型应给出 1。只计算一次微面反射时，被其他微面挡住的光没有机会再反弹，粗糙表面就会显暗。

白炉里这颗粗糙球的中心应该有多亮？取 $\alpha=1$、$N=V$、$F_0=1$，令 $\mu=N\cdot L$。本文的单次反射模型给出

$$
E=\int_0^1\frac{\mu}{1+\mu}\,d\mu=1-\ln 2\approx0.30685.
$$

用 `python -B 知识库/examples/revision/test_lighting.py` 运行[数值检查](../examples/revision/test_lighting.py)。若白炉积分偏离解析值，先查余弦项或分母是否重复计入。测试还检查 NDF 的投影面积归一化、交换光线与视线后的互易性，以及背面是否返回零。

**试一试**　白炉测试里把光源换成完全均匀的白光，粗糙度拉到最大，一颗不吸收任何光线的白球为什么只读到 0.30685，而不是 1？

> [!question]- 展开看推理
> 单次散射的微表面模型只算了一次界面反射：一束光打进微面间的凹凸，被另一块微面挡住（Masking/Shadowing）之后就当作丢失，不再计算它反弹出去的那部分。粗糙度越大，遮蔽项 $G$ 压低得越狠，这部分损失越明显，因此白炉积分 $E=\int_0^1 \mu/(1+\mu)\,d\mu=1-\ln 2$ 会稳定地低于 1。
>
> 排查时按顺序确认三件事：入射余弦有没有重复乘、分母 $4(\mathbf{N}\cdot\mathbf{V})$ 有没有被漏掉或除两次、样本权重是否用了 $D(\mathbf{H})(\mathbf{N}\cdot\mathbf{H})$ 的正确测度。若三项都没问题而结果仍低于 1，那是模型近似本身的缺口，应该交由 Kulla–Conty 一类多次散射补偿，而不是把单点响应强行缩放到 1。

取 $N=V$，绕法线旋转入射方向不会改变结果。先积掉方位角，剩下的一维积分就可以用中点法复现。

*验证 GGX 与可分离 Smith 模型的垂直入射白炉数值积分（Python 参考实现）*

```python
# @title: 垂直入射白炉积分 | 轴对称消去方位角后的一维中点法
import math

def smith_g1(mu: float, alpha: float) -> float:
    a2 = alpha * alpha
    return (2.0 * mu) / (mu + math.sqrt(a2 + (1.0 - a2) * mu * mu))

def ggx_ndf(no_h: float, alpha: float) -> float:
    a2 = alpha * alpha
    denom = no_h * no_h * (a2 - 1.0) + 1.0
    return a2 / (math.pi * denom * denom)

def white_furnace_normal_view(alpha: float, steps: int = 2048) -> float:
    # N = V = (0,0,1), F0 = 1, 方位角 phi 轴对称积分为 2*pi
    d_mu = 1.0 / steps
    g1_v = smith_g1(1.0, alpha)
    integral = 0.0
    for i in range(steps):
        mu_l = (i + 0.5) * d_mu
        no_h = math.sqrt(0.5 * (1.0 + mu_l))
        d_val = ggx_ndf(no_h, alpha)
        g_val = g1_v * smith_g1(mu_l, alpha)
        # 含 NoL 的镜面项为 D*G/(4*NoV)，乘方位角 2*pi 后对 d_mu 积分
        integral += (2.0 * math.pi) * (d_val * g_val / 4.0) * d_mu
    return integral
```

## 相关主题

**按问题选读**　[[04_光照模型与PBR/法线贴图|凹凸细节和切线空间]] · [[04_光照模型与PBR/皮肤次表面散射|皮肤里的光扩散]]　·　[[00_知识库说明/知识地图#材质与表面反射|专题自测]]

- [[01_数学与采样/Monte Carlo采样|Monte Carlo采样]]、[[01_数学与采样/球谐光照|球谐光照]]
- [[04_光照模型与PBR/PBR材质|PBR材质]]
- [[04_光照模型与PBR/皮肤次表面散射|皮肤次表面散射]]
- [[04_光照模型与PBR/法线贴图|法线贴图]]、[[04_光照模型与PBR/IBL|IBL]]、[[04_光照模型与PBR/Cubemap环境采样|Cubemap环境采样]]
- [[05_光照阴影与GI/直接光照|直接光照]]

示例与验证范围：代码按文中前提解释机制，完整类型、资源和项目状态需由接入工程补齐。完整目标引擎运行与GPU性能为UNVERIFIED；正文给出的机制与实际实验范围分别记录。

## 参考资料

- Bruce Walter et al., *Microfacet Models for Refraction through Rough Surfaces*.
- Brian Karis, *Real Shading in Unreal Engine 4*.
- [Google Filament：Specular BRDF、Energy loss in specular reflectance](https://google.github.io/filament/main/filament.html#materialsystem/specularbrdf)，核对 GGX、Smith、Schlick 与白炉定义。
- [Google Filament：Physically Based Rendering Guide](https://google.github.io/filament/Filament.html)，微表面各组成项与多次散射补偿的完整推导。
- [Filament 引擎的 PBR 实现（知乎专栏）](https://zhuanlan.zhihu.com/p/411393008)，中文视角下的 GGX/Smith 落地细节与数值下限处理。
- [Brian Karis：Real Shading in Unreal Engine 4（SIGGRAPH 2013）](https://blog.selfshadow.com/publications/s2013-shading-course/)，Unreal 实时 BRDF 的系数标定原文。
- LearnOpenGL, `src/6.pbr/1.1.lighting` and `1.2.lighting_textured`.
