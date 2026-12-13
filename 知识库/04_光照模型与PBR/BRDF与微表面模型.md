# BRDF与微表面模型

一个粗糙度参数改变了高光宽度，也可能改变总反射能量。要解释这个结果，先看入射光、表面分布、Fresnel与几何遮蔽怎样组成BRDF。模型各项单独可视化以后，才能判断异常来自参数映射、能量分配还是光源单位。

## 反射积分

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

## 表面反射模型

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

## 物理约束

### BRDF 的约束

一个物理上合理的 BRDF 通常关心：

#### 非负

反射不能凭空产生负能量。

#### 能量守恒

所有方向反射出去的能量不能超过收到的能量。

#### Helmholtz Reciprocity

交换入射和出射方向，BRDF 应保持一致：

$$
f_r(\omega_i,\omega_o)=f_r(\omega_o,\omega_i)
$$

这是很多常规反射模型的约束，但带有特殊传输、非互易介质或某些艺术模型时需要重新确认。

## 微表面分解

### 微表面模型

微表面模型把粗糙表面看成许多微小镜面。宏观高光由三部分组成：

$$
f_s=\frac{D(\mathbf H)F(\mathbf V,\mathbf H)G(\mathbf L,\mathbf V)}
{4(\mathbf N\cdot\mathbf L)(\mathbf N\cdot\mathbf V)}
$$

下面的流程图拆解了单向直接光 BRDF 的计算链路，请重点追踪粗糙度平方 $\alpha$ 与半向量 $\mathbf H$ 如何分别驱动分布项 $D$、遮蔽项 $G$、菲涅尔项 $F$ 以及漫反射与镜面反射之间的能量分配。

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
*Fig. 01 · 流程图：微表面直接光求值中半向量与粗糙度映射驱动 D、G、F 及漫反射、镜面项合成的数据流向。*

#### D：Normal Distribution Function

$D(\mathbf H)$ 描述半角方向附近的微表面面积密度。它满足 $\int D(\mathbf H)(\mathbf N\cdot\mathbf H)d\omega_H=1$，因此可用于重要性采样的归一化概率密度为 $D(\mathbf H)(\mathbf N\cdot\mathbf H)$，包含法线投影余弦因子。

各向同性 GGX 使用

$$
D(\mu,\alpha)=\frac{\alpha^2}{\pi[\mu^2(\alpha^2-1)+1]^2},\qquad \mu=\mathbf N\cdot\mathbf H.
$$

实时 PBR 常用 GGX/Trowbridge-Reitz，因为它的长尾高光比较符合真实粗糙表面。

Roughness 改变分布宽度。Roughness 越低，分布越集中，高光更尖。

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

它分别估计观察方向与入射方向可见的微面比例。高度相关 Smith 会联合考虑两种遮蔽，切换模型时须同步重新生成配套的积分表。分母中的 $4(N\cdot L)(N\cdot V)$ 严格来源于微面半向量到宏观反射方向的立体角雅可比与投影面积换算，属于微表面辐射度学的推导项。

| BRDF 组成项 | 物理语义 | 常见实时形式 | 能量约束与调试关注点 |
| :--- | :--- | :--- | :--- |
| 法线分布 $D(\mathbf H)$ | 半角方向附近的微表面面积密度 | GGX / Trowbridge-Reitz（$\alpha=\text{roughness}^2$） | 满足 $\int D(\mathbf H)(\mathbf N\cdot\mathbf H)d\omega_H=1$；设 $\alpha$ 下限防镜面奇点 |
| 菲涅尔项 $F(\mathbf V,\mathbf H)$ | 光线到达微面时的反射比例 | Schlick：$F_0+(1-F_0)(1-\mathbf V\cdot\mathbf H)^5$ | 掠射角趋近强反射；电介质取低 $F_0$，金属由 `baseColor` 决定 |
| 几何遮蔽 $G(\mathbf L,\mathbf V)$ | 微表面间的视线遮挡与光照阴影 | 可分离或高度相关 Smith $G_1(\mathbf N\cdot\mathbf V)G_1(\mathbf N\cdot\mathbf L)$ | 切换可分离与高度相关模型时须同步重烘配套 IBL 积分表 |
| 雅可比归一化分母 | 半向量到出射方向的立体角与投影换算 | $4(\mathbf N\cdot\mathbf L)(\mathbf N\cdot\mathbf V)$ | 乘入射余弦 `NoL` 后约去分子分母中的 `NoL`，防止重复乘除 |
| 漫反射与多次散射 | 透射散射底色与微面间二次反弹补偿 | Lambert $(1-F)(1-m)\rho/\pi$ + 预积分多散射补偿 | 单次微表面在高粗糙度下白炉积分 $E<1$，需区分模型近似与代码错漏 |

#### 代码中的组合顺序

以下 HLSL 机制片段首先独立计算 GGX 法线分布、可分离 Smith 遮蔽与 Schlick 菲涅尔三项，输入夹角余弦（无量纲 $[0,1]$）、微表面粗糙度 `alpha` 与正入射反射率 `F0`（线性空间），输出对应分量权重。

```hlsl
// @title: 计算 GGX 分布、可分离 Smith 遮蔽与 Schlick 菲涅尔项 | HLSL 机制片段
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

将上述三个微表面基础项拆出独立函数，可以在材质调试阶段单独可视化 D、G、F 通道，同时保证直接光与离线 IBL 预积分共用同一数学定义。下面的直接光组合函数接收同一坐标空间的单位向量 `N`、`V`、`L`（后两者从表面指向观察者和光源）与线性材质参数（`baseColor`、`metallic`、`roughness`、`F0` 均在 $[0,1]$），输出含入射余弦 `NoL` 的单向响应，调用端只需再乘光源贡献、可见性与距离衰减，不能重复乘 `NoL`。

```hlsl
// @title: 组合微表面镜面项与 Lambert 漫反射直接光响应 | HLSL 机制片段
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

这里的 $(1-F)$ 属于简化逐方向漫反射衰减近似，完整半球能量守恒仍需通过积分校验；半球能量与材料参数的关系见 [[04_光照模型与PBR/PBR材质]]。

以N=V=L=(0,0,1)、roughness=1、metallic=1、F0=0.04作为单方向检查。H=N，alpha=1，D=1/π，两个G1均为1，F=0.04，含NoL的镜面响应为`0.04/(4π)≈0.0031831`。metallic=1使漫反射为零。把光转到背面，入口应直接返回零。

这个方向点值仅反映单个入射-出射方向对的响应，材料总反射率须由白炉积分遍历整个半球得出。正面点值正确而白炉偏差很大时，应优先检查角度变化、测度和样本权重，避免强行把单点响应缩放到 1。

## 参数与能量

### 粗糙度映射

不同 BRDF 对 Roughness 的映射不同。引擎还可能使用 $\alpha=roughness^2$ 让美术控制更线性。

跨引擎复制 Roughness 时要核对：

- 输入是 Roughness 还是 Smoothness；
- 是否平方；
- NDF 和 Geometry Term；
- IBL 预过滤的 Roughness 到 Mip 映射；
- 纹理是否经过正确颜色空间解码。

以下 HLSL 机制片段展示材质参数解码与粗糙度映射结构：输入为线性空间 `baseColor`、`metallic`、`inputRoughness` 与电介质反射控制量 `reflectance`（均在 $[0,1]$），统一输出微表面计算所需的 `alpha` 下限与 `f0`。

```hlsl
// @title: 解码 PBR 材质输入并计算粗糙度平方 alpha 与 F0 | HLSL 机制片段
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

```hlsl
// @title: 基于定向反照率 LUT 计算镜面多次散射能量补偿 | HLSL 机制片段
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

- 使用灰球、金属球和不同 Roughness 阶梯图。
- 固定曝光和环境，避免自动曝光掩盖能量问题。
- 检查 $N\cdot L$、$N\cdot V$、D、F、G 的单独可视化。
- 对比直接光和 IBL 中的 Roughness 响应是否连续。
- 白炉测试（White Furnace Test）将所有入射方向设为单位辐射亮度，数值积分 $E(V)=\int f_r(L,V)(N\cdot L)d\omega_L$。对纯反射、无吸收且包含多次散射的模型，$E$ 应为 1；单次微表面模型因省略微面间多次反弹而固有满足 $E<1$，排查时须区分模型近似与代码实现缺陷。

本页的 [数值检查](../examples/revision/test_lighting.py) 验证 NDF 投影面积归一化、交换光线与视线的互易性、背面返回零以及白炉能量。对于 $\alpha=1$、$N=V$、$F_0=1$，本文模型给出 $E=\int_0^1\mu/(1+\mu)d\mu=1-\ln2\approx0.30685$；这个解析值能识别余弦或分母被重复使用的问题。运行 `python -B 知识库/examples/revision/test_lighting.py`。

以下 Python 参考实现给出各向同性 GGX 与可分离 Smith 模型的垂直入射白炉数值积分检查：在单位辐射亮度环境 $L_i=1$、$F_0=1$ 且 $N=V=(0,0,1)$ 条件下对 $\mu_L=N\cdot L\in[0,1]$ 执行中点黎曼积分，用于核对单次微表面模型在 $\alpha=1$ 时与解析值 $1-\ln 2$ 的一致性。

```python
# @title: 验证 GGX 与可分离 Smith 模型的垂直入射白炉数值积分 | Python 参考实现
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

- [[01_数学与采样/Monte Carlo采样]]、[[01_数学与采样/球谐光照]]
- [[04_光照模型与PBR/PBR材质]]
- [[04_光照模型与PBR/皮肤次表面散射]]
- [[04_光照模型与PBR/法线贴图]]、[[04_光照模型与PBR/IBL]]、[[04_光照模型与PBR/Cubemap环境采样]]
- [[05_光照阴影与GI/直接光照]]

示例与验证范围：代码按文中前提解释机制，完整类型、资源和项目状态需由接入工程补齐。完整目标引擎运行与GPU性能为UNVERIFIED；正文给出的机制与实际实验范围分别记录。

## 参考资料

- Bruce Walter et al., *Microfacet Models for Refraction through Rough Surfaces*.
- Brian Karis, *Real Shading in Unreal Engine 4*.
- [Google Filament：Specular BRDF、Energy loss in specular reflectance](https://google.github.io/filament/main/filament.html#materialsystem/specularbrdf)，核对 GGX、Smith、Schlick 与白炉定义。
- LearnOpenGL, `src/6.pbr/1.1.lighting` and `1.2.lighting_textured`.
