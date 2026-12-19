# IBL

*[[00_知识库说明/知识地图#反射与环境光|反射与环境光专题]]　·　入门读 [[04_光照模型与PBR/Cubemap环境采样|立方体贴图采样]]*

同一扇亮窗映在镜面球上，窗框清晰可见。换成磨砂金属，只剩一片宽亮斑。再换成白墙，连窗的位置也很难辨认。怎样用一张环境图算出这三种结果？

基于图像的照明（Image-Based Lighting，IBL）把环境图看成各方向射来的光。每个表面点都要按材质对这些光加权。漫反射只随法线改变，可以预先算好半球积分。镜面反射还随视线和粗糙度改变，实时渲染常把这部分计算拆给预过滤环境图和一张二维查找表。

## 窗框转出镜面以后，墙为什么还亮着

把窗外的亮度设为 10，室内其余方向设为 1。先看镜面球上一个固定点，挪动相机，让反射方向从窗内移到窗外。忽略反射率的变化，理想镜面查到的入射亮度会从 10 跳到 1。要判断跳变发生的位置，先用 [[04_光照模型与PBR/Cubemap环境采样|Cubemap 的方向寻址]] 看反射方向何时跨过窗框。

再把同一点换成磨砂面。假设反射方向已经指向暗墙，周围方向里仍有一部分能看见窗外。按预过滤的方向权重归一化以后，若窗外占四分之一，环境图就会返回 `10×0.25 + 1×0.75 = 3.25`。这里的四分之一取决于窗户离反射方向有多远。把窗挪到高光范围以外，即使它在环境图上的面积没变，贡献也会下降。

换成理想漫反射墙面，权重只跟来光相对法线的角度以及所占立体角有关。若窗户占整个半球余弦加权积分的十分之一，墙面得到的平均入射亮度为 `10×0.1 + 1×0.9 = 1.9`。反照率为 0.5 时，出射亮度为 0.95。现在只挪相机，盯住墙上同一点，数值应保持不变。如果它也随窗框进出镜面而跳变，检查漫反射查询有没有误用反射方向。

## Diffuse Irradiance

Lambert 漫反射对环境光做余弦加权半球积分。结果变化平滑，可以：

- 卷积到低分辨率 Irradiance Cubemap；
- 用低阶 SH 保存；
- 在 Probe 中保存并插值。

Lambert 漫反射中的 $\pi$ 应该在哪一步除掉？先确认烘焙端保存的量。辐照度为 $E(N)=\int L_i(L)\max(N\cdot L,0)d\omega_L$。若纹理保存 $E$，运行时计算 $\rho E/\pi$。若纹理保存 $E/\pi$，运行时只乘反照率 $\rho$。

用常量环境 $L_i=2.0$ 照亮反照率 $\rho=0.5$ 的表面，半球积分给出 $E=2.0\pi\approx6.2832$。正确的线性输出为 $0.5\times2.0=1.0$。测到 $1/\pi\approx0.3183$ 时，两端都除过 $\pi$。测到 $\pi\approx3.1416$ 时，两端都漏掉了这一步。

该项仅保留余弦卷积后的低频漫反射光照，镜面反射需由按粗糙度预过滤的高频环境图单独求解。

## Specular Prefilter

Split-sum 近似把镜面积分拆成两次查询。沿反射方向查预过滤环境图，得到高光覆盖范围内的环境颜色。再用视角和粗糙度查 BRDF LUT，估计材质会反射其中多少光。

这样换一张 HDR 天空只需重新处理环境图。只要微表面模型和参数映射保持一致，不同天空、不同金属颜色都能共用同一张 LUT。

```mermaid
flowchart LR
    Env["线性 HDR Environment Cubemap"] --> DiffPre["离线漫反射卷积\nIrradiance Cubemap 或 L2 SH"]
    Env --> SpecPre["离线 GGX 重要性采样预过滤\n按 Roughness 写入各级 Mip"]
    BRDF["离线 BRDF 积分\n输入 (N·V, Roughness) → (A, B)"] --> LUT["2D 线性 BRDF LUT\n(纹素中心地址对齐)"]

    DiffPre -->|"按法线 N 查询"| DiffOut["间接漫反射\nalbedo · E(N) / π"]
    SpecPre -->|"按反射 R 与 roughness·maxMip 查询"| Comb["Split-Sum 运行时合成\nEnv · (F0 · A + B)"]
    LUT -->|"按 (N·V, roughness) 查表"| Comb
    DiffOut --> Final["最终 IBL 间接光照\n（可叠局部遮挡与视差修正）"]
    Comb --> Final
```
*环境光的方向分布保存在预过滤贴图里。观察方向改变时，还要根据视角和粗糙度查询积分表。*

这里有两种用途不同的 Mip。**目标图的 Mip** 对应一组预先选定的粗糙度。烘焙每一级时，都要按相应的 GGX 分布重新对环境采样。普通缩图无法还原这种方向权重。

**源图的 Mip** 决定每次烘焙采样覆盖多大范围。若一个样本代表的立体角远大于一个纹素，读取稍模糊的源图可以降低小而亮的光源造成的噪点。

常见伪影及原因：

- Roughness 接近 0 时样本锥很窄，样本数不足会漏掉高亮点；
- Cubemap 面边界没有无缝采样或跨面 Mip，会出现接缝；
- 直接用 `roughness * mipCount`，却没有匹配烘焙器的分布和 Mip 数，会让模糊速度错误；
- LUT 烘焙参数位于纹素中心，却在运行时按端点格点解释，会产生半纹素偏移；地址映射必须与烘焙约定相同；
- 低分辨率预过滤图会让强小光源在相邻 Mip 间突然消失。

### 运行时的分离求值

`N` 和指向相机的 `V` 都是世界空间单位向量。环境图和 LUT 分别返回线性 HDR 颜色和两个标量系数，最后一步才代入材质的 `F0`。

*执行 Split-Sum 间接镜面采样与 BRDF LUT 半纹素对齐查询（HLSL 片段）*

```hlsl
float3 R = reflect(-V, N);
float3 environment = Prefiltered.SampleLevel(LinearClamp, R, roughness * maxMip).rgb;
float2 parameter = float2(saturate(dot(N,V)), roughness);
// 本片段的 LUT 在每个纹素中心按 parameter=(index+0.5)/size 烘焙。
float2 lutUV = clamp(parameter, 0.5 / lutSize, 1.0 - 0.5 / lutSize);
float2 terms = BrdfLut.SampleLevel(LinearClamp, lutUV, 0).rg;
float3 specular = environment * (F0 * terms.x + terms.y);
```

`lutSize` 是 LUT 的二维纹素数，`maxMip=mipCount-1`。本片段的每个环境 mip 对应均匀分布的感知粗糙度；使用其他烘焙分布时应换成对应映射。资源为线性 HDR Cubemap 与双通道线性 LUT，可见性未包含，漫反射另从辐照度求值。Split-sum是分离近似，高频环境和局部遮挡仍有误差。

回到刚才的窗框。假设目标图有 9 级，按感知粗糙度均匀烘焙，粗糙度 0.5 要读第 4 级。若这一方向读到 3.25，积分表给出示例系数 `A=0.8`、`B=0.02`，取某个颜色通道的 `F0=0.8`，间接镜面结果就是 `3.25×(0.8×0.8+0.02)=2.145`。只换成 `F0=0.04` 的漆面，该通道就降到 0.169，窗框的模糊程度应当不变。若换颜色后连读取的层级都变了，检查材质解包和传给采样器的粗糙度。

### 半向量采样与积分权重

取法线 $N=(0,0,1)$，两维均匀样本为 $u_1,u_2$，以 $\alpha=\max(roughness^2,0.002)$ 表示 GGX 宽度，与 BRDF 篇的有限波瓣下限一致。按 NDF 采样半向量时

$$
\phi=2\pi u_2,\quad
\cos\theta_H=\sqrt{\frac{1-u_1}{1+(\alpha^2-1)u_1}},\quad
p_H(H)=D(H)(N\cdot H).
$$

由 $L=2(V\cdot H)H-V$ 得到光线方向。反射变换的雅可比给出 $p_L(L)=p_H(H)/(4|V\cdot H|)$。计算下文的 BRDF LUT 时，$V\cdot H\le0$ 或 $N\cdot L\le0$ 的样本贡献为零，仍计入总样本数 $M$。只除以有效样本数会高估反射率。

预过滤环境常进一步取 $N=V=R$，按粗糙度采样后累加 $L_i(L)(N\cdot L)$，再除以余弦权重总和。归一化使常量环境保持常量；这个加权平均属于基于 $N=V=R$ 假设的分离近似，在掠射角与高粗糙度下会偏离任意视角的完整 BRDF 积分。

先在局部坐标系里生成半向量，再把局部正 Z 轴对准世界法线 `N`。这里传入的 `alpha` 已经平方映射并限制在 0.002 以上。

*按 GGX 分布执行局部切线空间至世界空间的半向量重要性采样（HLSL 片段）*

```hlsl
static const float PI = 3.14159265359;

float3 ImportanceSampleGGX(float2 u, float3 N, float alpha)
{
    float a2 = alpha * alpha;
    float phi = 2.0 * PI * u.y;
    float cosTheta = sqrt((1.0 - u.x) / (1.0 + (a2 - 1.0) * u.x));
    float sinTheta = sqrt(max(0.0, 1.0 - cosTheta * cosTheta));
    float3 hLocal = float3(cos(phi) * sinTheta, sin(phi) * sinTheta, cosTheta);
    float3 up = (abs(N.z) < 0.999) ? float3(0.0, 0.0, 1.0) : float3(1.0, 0.0, 0.0);
    float3 tangent = normalize(cross(up, N));
    float3 bitangent = cross(N, tangent);
    return normalize(tangent * hLocal.x + bitangent * hLocal.y + N * hLocal.z);
}
```

假设源图单面宽 256 个纹素，总共取 64 个样本，某方向的 `pdfL=0.5`。按下文的立体角比值计算，这次采样应读源图约第 5 级。相邻样本的概率密度改变，读到的源图层级也可以不同。

*基于样本立体角与纹素立体角比值计算预过滤源 Cubemap 层级（HLSL 片段）*

```hlsl
float ComputePrefilterSourceLod(
    float NoH, float VoH, float alpha, float faceWidth, uint sampleCount, float maxSrcMip)
{
    float a2 = alpha * alpha;
    float denom = NoH * NoH * (a2 - 1.0) + 1.0;
    float D = a2 / (PI * denom * denom);
    float pdfL = max((D * NoH) / max(4.0 * VoH, 1e-5), 1e-6);
    float omegaSample = 1.0 / (float(sampleCount) * pdfL);
    float omegaTexel = (4.0 * PI) / (6.0 * faceWidth * faceWidth);
    float lod = 0.5 * log2(max(omegaSample / omegaTexel, 1e-6));
    return clamp(lod, 0.0, maxSrcMip);
}
```

### BRDF 积分表

把 **Schlick** 写成 $F=F_0(1-F_c)+F_c$，其中 $F_c=(1-V\cdot H)^5$。代入 Monte Carlo 权重后，$D$ 与半向量密度中的 $D$ 抵消，得到

$$
g=\frac{G(L,V)(V\cdot H)}{(N\cdot V)(N\cdot H)},\qquad
A=\frac1M\sum (1-F_c)g,\quad B=\frac1M\sum F_cg.
$$

运行时使用 $F_0A+B$。完整 CPU 循环见 [lighting_models.py 的 integrate_lut](../examples/revision/lighting_models.py)，采用与 BRDF 篇相同的可分离 Smith 项、Hammersley 样本和拒绝规则。LUT 端点采用纹素中心处的参数，$N\cdot V$ 与 $\alpha$ 均保持正值，避免退化除法。

在 `integrate_lut` 里只投四个样本，取 $N=V$、$\alpha=1$。此时 $N\cdot H=\sqrt{1-u}$，所以反射方向的高度 $N\cdot L=2(1-u)-1$。四个区间中点对应的高度依次为 0.75、0.25、−0.25、−0.75。后两个落到表面以下，`continue` 让它们各贡献零。

记 $\mu=N\cdot L$，前两个样本的 $g$ 化简成 $2\mu/(1+\mu)$。合看两个通道，$A+B=(6/7+2/5)/4=11/35$。末尾 `return a/count, b/count` 保留了全部四次抽取。若只除以通过的两次，就变成 $22/35$。在白色环境里把 $F_0$ 设为 1，这个分母错误会让粗糙表面亮一倍。

样本代表的立体角约为 $\Omega_s=1/(M p_L)$。边长为 $W$ 的 Cubemap 每纹素平均立体角约为 $\Omega_t=4\pi/(6W^2)$，因此源图级别可取 $lod=\tfrac12\log_2(\Omega_s/\Omega_t)$ 并限制到有效范围。每升一级，纹素面积约变为四倍，这是二分之一系数的来源。各面实际立体角不均匀，该公式使用平均值，工程还可加入经过测量的过滤偏置。

BRDF LUT 保存上述两个系数，输入限定在 $[0,1]^2$。它与固定的 NDF、Geometry 项和采样约定强绑定，更换材质 BRDF 模型时须同步重新积分生成配套 LUT。

## Split-sum 的限制

把观察方向压到接近地平线，真实高光会沿特定方向拉长。烘焙时令 $N=V=R$，同一粗糙度只留下围绕反射方向对称的模糊结果。LUT 能调整亮度，却无法从一个平均颜色里恢复被抹掉的窗框形状。

另一类误差来自位置。窗户被柱子挡住时，探针仍可能看得见它。此时需要额外估计镜面遮挡，单独提高预过滤分辨率没有帮助。

| IBL 组件 | 离线生成方式 | 运行时查询参数 | 典型错配与验收关注点 |
| :--- | :--- | :--- | :--- |
| Diffuse Irradiance（贴图或 SH） | 对环境图做余弦加权半球卷积 | 表面世界法线 $\mathbf N$ | 核对烘焙端是否已除 $\pi$；常量环境 $L_i=C$ 下漫反射输出 $\rho C$ |
| Prefiltered Environment Map | 设 $\mathbf N=\mathbf V=\mathbf R$，按 GGX 采样加权并结合立体角选源 Mip | 反射方向 $\mathbf R$ 与 `roughness * maxMip` | 粗糙度到 Mip 映射须匹配烘焙分布；启用跨面无缝滤波 |
| BRDF LUT (`A, B` 双通道) | Hammersley 采样对 Schlick 拆项积分（绑定固定 NDF 与 Smith $G$） | `(saturate(N·V), roughness)` 半纹素钳制 UV | 更换 NDF 或 Smith 几何项须重烘；半纹素偏移引起边缘错值 |
| Reflection Probe 与局部修正 | 场景布点捕获 + Box Projection / 多 Probe 混合 / SSR | 着色点位置、反射方向 $\mathbf R$ 与包围盒 | 缺少局部遮挡信息易漏光，需配合 Specular Occlusion 约束 |

## Probe 和 Reflection Capture

### 视差修正与多 Probe 混合

Reflection Probe 保存某个位置周围的环境。物体远离 Probe 中心后，简单按反射方向采样会产生“反射贴在无限远”的感觉。

常见处理：

- 多 Probe 混合；
- Box Projection/Parallax Correction；
- 屏幕空间反射补局部细节；
- 光追反射处理动态和离屏信息。

以轴对齐的房间为例，假定着色点在盒内。沿 `reflDirWS` 找到射线离开盒子的点，再从捕获中心指向该点。盒外起点还需要判断射线是否进入盒子，不能直接套用下面的出口公式。

*计算局部 Reflection Probe 的包围盒射线求交与视差方向修正（HLSL 片段）*

```hlsl
struct BoxProbeVolume {
    float3 centerWS;
    float3 boxMinWS;
    float3 boxMaxWS;
};
float3 ApplyBoxProjection(float3 posWS, float3 reflDirWS, BoxProbeVolume probe) {
    // 对接近零的方向分量做有符号下限保护，避免射线求交出现 NaN/Inf
    float3 safeDir = float3(
        abs(reflDirWS.x) > 1e-5 ? reflDirWS.x : (reflDirWS.x >= 0.0 ? 1e-5 : -1e-5),
        abs(reflDirWS.y) > 1e-5 ? reflDirWS.y : (reflDirWS.y >= 0.0 ? 1e-5 : -1e-5),
        abs(reflDirWS.z) > 1e-5 ? reflDirWS.z : (reflDirWS.z >= 0.0 ? 1e-5 : -1e-5)
    );
    float3 invDir = 1.0 / safeDir;
    float3 tMinPlane = (probe.boxMinWS - posWS) * invDir;
    float3 tMaxPlane = (probe.boxMaxWS - posWS) * invDir;
    // 取每条轴向射出包围盒的正向距离，再取三轴最小值作为最近壁面交点
    float3 tExit = max(tMinPlane, tMaxPlane);
    float hitDist = min(tExit.x, min(tExit.y, tExit.z));
    float3 hitPosWS = posWS + reflDirWS * max(hitDist, 0.0);
    float3 corrected = hitPosWS - probe.centerWS;
    return (dot(corrected, corrected) > 1e-8) ? normalize(corrected) : reflDirWS;
}
```

## 验证方法

先用单位白色环境。预过滤结果每一级都应是白色，令 $F_0=1$，镜面输出便只有 `A+B`。在正视、粗糙度为 1 时，本文的单次散射模型应得到 `1-ln(2)`，可与[独立半球积分](../examples/revision/test_lighting.py)对照。

再换成只有一扇亮窗的环境。保持球的位置不动，逐级增加粗糙度，看窗框怎样变模糊。最后固定粗糙度，移动球远离捕获中心，观察窗的位置。这样可以分开判断过滤误差和视差。

## 相关主题

**接着读**　[[05_光照阴影与GI/Reflection Probe|反射探针]]　·　[[00_知识库说明/知识地图#反射与环境光|回到专题自测]]

- [[04_光照模型与PBR/BRDF与微表面模型|BRDF与微表面模型]]
- [[05_光照阴影与GI/Reflection Probe|Reflection Probe]]
- [[04_光照模型与PBR/法线贴图|法线贴图]]
- [[04_光照模型与PBR/Cubemap环境采样|Cubemap环境采样]]

## 参考资料

- [Filament：Image based lights 与 Importance sampling for the IBL](https://google.github.io/filament/main/filament.html#annex/importancesamplingfortheibl)，核对分离近似、NDF 密度与源 mip 的立体角关系。
- Brian Karis, [Real Shading in Unreal Engine 4](https://blog.selfshadow.com/publications/s2013-shading-course/karis/s2013_pbs_epic_notes_v2.pdf)，环境项与 BRDF 项分离的原始说明。
