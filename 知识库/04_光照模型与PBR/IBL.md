# IBL

*[[00_知识库说明/知识地图#反射与环境光|反射与环境光专题]]　·　入门读 [[04_光照模型与PBR/Cubemap环境采样|立方体贴图采样]]*

同一扇明亮的窗户映在镀铬镜面球上，窗框棱角分明；换成拉丝磨砂金属，窗框化作一团边缘柔和的宽亮斑；再换成白粉墙面，连窗户的具体轮廓都消失了，只剩朝向窗户那半边墙整体偏亮。如果在着色器里每帧对每个像素向整个半球发射几百条射线去积分这张环境图，显卡帧率会当场崩溃；怎样仅靠两三次纹理查询，就同时算准这三种截然不同的材质表现？

这就是**基于图像的照明**（Image-Based Lighting，IBL）在实时渲染里的核心拆解思路：把一张 **线性 HDR 环境图**当成来自四面八方的无穷远光源，提前在离线或探针更新阶段把昂贵的半球积分预计算好。约定世界空间单位法线为 $N$、指向相机的单位视线为 $V$、反射方向为 $R = \operatorname{reflect}(-V, N)$、半向量为 $H$，材质感知粗糙度为 $\text{roughness} \in [0,1]$（微表面粗糙度 $\alpha = \max(\text{roughness}^2, 0.002)$），正入射菲涅耳反射率为 $F_0$。

漫反射只随表面法线 $N$ 变化，直接预卷积成一张极小的辐照度图或球谐系数即可；真正棘手的是同时依赖 $N$、$V$、粗糙度与 $F_0$ 的镜面反射积分。顺着 Epic Games 经典的 **Split-Sum（分离求和）近似**往下推，会依次遇到四个最容易算错系数或出现伪影的环节：

1. **为什么镜面球转开后窗框消失了，白墙却一直亮着**：对比理想镜面、粗糙微表面与漫反射三者在环境图上覆盖的立体角权重，看清漫反射积分里的 $\pi$ 到底该在烘焙端还是运行时除掉。
2. **两套完全不同的 Mipmap 分别管什么**：目标预过滤图的 Mip 对应材质粗糙度，烘焙时读取的源环境图 Mip 又怎样按样本立体角抑制强小光源的闪烁噪点？
3. **二维 BRDF 查找表（LUT）怎样把菲涅耳 $F_0$ 拆出来**：用半向量重要性采样消掉法线分布项 $D$ 后，为什么落到表面以下的无效样本仍然必须计入总分母 $M$？
4. **分离近似在掠射角与室内近墙处有哪些先天盲区**：为什么设 $N=V=R$ 会丢掉掠射角高光拉长，物体离开探针中心后又该如何做包围盒视差修正？

## 窗框转出镜面以后，墙为什么还亮着

先把窗外的线性亮度设为 $10$，室内其余方向设为 $1$，跟着同一颗球上的固定点做三次观察实验：

- **理想镜面球**：挪动相机让反射方向 $R$ 从窗内跨过窗框移到暗墙上（方向寻址规则见 [[04_光照模型与PBR/Cubemap环境采样|Cubemap环境采样]]），忽略菲涅耳变化时，查到的入射亮度会瞬间从 $10$ 跌到 $1$。
- **磨砂金属球**：即使主反射方向 $R$ 已经指向暗墙，围绕 $R$ 张开的微表面高光波瓣里仍有一部分方向能扫到窗户。若按波瓣权重归一化后窗户占了 $25\%$，预过滤环境图就会平滑返回 $10\times 0.25 + 1\times 0.75 = 3.25$；继续转头让窗户彻底离开波瓣，贡献才慢慢退回 $1$。
- **理想漫反射白墙**：权重只取决于来光与法线 $N$ 的夹角余弦及立体角，与相机站在哪无关。若窗户占整个法线半球余弦权重的 $10\%$，墙面收到的平均入射亮度恒为 $10\times 0.1 + 1\times 0.9 = 1.9$，乘上反照率 $\rho = 0.5$ 得 $0.95$。此时只移动相机盯住墙上同一点，亮度绝不该跟着跳变——一旦跳变，说明漫反射误拿反射向量 $R$ 去查图了。

## 漫反射辐照度与 π 的归属

Lambert 漫反射对半球环境光做余弦加权积分，结果随法线变化非常平缓，工程上常存为低分辨率 **Irradiance Cubemap**、二阶[[01_数学与采样/球谐光照|球谐系数（SH）]]或[[05_光照阴影与GI/Light Probe|光照探针]]。

接入一套烘焙工具链时，第一件要核对的账就是**Lambert BRDF 分母里的 $\pi$ 在哪一步除过**。辐照度定义为

$$
E(N) = \int_{\Omega} L_i(L)\max(N\cdot L, 0)\,d\omega_L.
$$

若离线纹理原样保存辐照度 $E(N)$，运行时着色器就要算 $\rho\,E(N)/\pi$；若烘焙器输出前已经除以 $\pi$（存成了辐射亮度量纲的平均环境色），运行时就只乘反照率 $\rho$。

检查方法极其简单：放一张各方向恒为 $L_i = 2.0$ 的纯白环境图，照亮反照率 $\rho = 0.5$ 的白球。半球余弦积分严格给出 $\int \max(N\cdot L, 0)\,d\omega_L = \pi$，因此 $E = 2.0\pi \approx 6.2832$，最终正确的漫反射出射亮度应当恰好等于 $\rho L_i = 0.5\times 2.0 = 1.0$。如果画面测出来是 $1/\pi \approx 0.3183$，说明烘焙和运行时重复除了两次 $\pi$；测出来是 $\pi \approx 3.1416$，则是两端都漏除了 $\pi$。

## 镜面预过滤与 Split-Sum 分离近似

漫反射搞定后，看更复杂的镜面反射积分 $\int_{\Omega} L_i(L)\,f_r(L, V)\max(N\cdot L, 0)\,d\omega_L$。它同时受环境图、粗糙度、视角 $N\cdot V$ 与材质 $F_0$ 四个维度控制，没法塞进一张低维贴图里。Brian Karis 提出的 **Split-Sum 近似**把积分拆成前后两项相乘：第一项按粗糙度预先模糊环境图（沿反射方向 $R$ 读取），第二项把微表面 BRDF 自身对单位白环境的半球响应预积成一张只依赖 `(N·V, roughness)` 的二维查找表 **BRDF LUT**。

这样一来，关卡里换十张不同的 HDR 天空，只需各自重跑环境预过滤，全游戏所有金属与电介质材质都能共用同一张极小的二维 BRDF LUT：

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
*环境光的方向分布保存在预过滤贴图里；观察方向与菲涅耳变化则交由二维 BRDF 积分表补偿。*

阅读烘焙代码时，务必分清名字都叫 Mip、职责却完全不同的两套层级：

- **目标预过滤图的 Mip**：每一级对应一个预设粗糙度（如第 $0$ 级为理想镜面，最高级为完全粗糙），必须用对应宽度的 GGX 波瓣对球面方向做重要性卷积，直接拿普通图像硬件盒滤波缩图会让高光形状彻底失真。
- **源环境图的 Mip**：烘焙器每次投出一条采样射线时，若样本稀疏而源图上恰好有一颗极亮极小的太阳纹素，直接采第 $0$ 级会爆出满脸麻点。按该样本覆盖的立体角去读源图稍粗的一级 Mip，能干净压住高亮噪点。

### 运行时的两次查表与半纹素对齐

预过滤贴图与双通道线性 LUT 就位后，运行时片元着色器只需两次 `SampleLevel` 查询。注意离线烘焙 LUT 时通常在每个纹素正中心 `(index + 0.5) / lutSize` 计算参数，因此运行时采样坐标必须钳制在 `[0.5 / lutSize, 1 - 0.5 / lutSize]` 内，避免掠射角 $N\cdot V \to 0$ 时线性插值踩到纹理边缘外或产生半纹素偏移：

```hlsl
// @title: Split-Sum 间接镜面采样与 BRDF LUT 半纹素对齐查询 | 线性 HDR 空间
float3 R = reflect(-V, N);
float3 environment = Prefiltered.SampleLevel(LinearClamp, R, roughness * maxMip).rgb;

float2 parameter = float2(saturate(dot(N, V)), roughness);
float2 lutUV = clamp(parameter, 0.5 / lutSize, 1.0 - 0.5 / lutSize);
float2 terms = BrdfLut.SampleLevel(LinearClamp, lutUV, 0).rg;

float3 specular = environment * (F0 * terms.x + terms.y);
```

代回前面的窗框例子验算：设目标预过滤图共 $9$ 级（`maxMip = 8`），粗糙度 $0.5$ 读取第 $4$ 级拿到环境色 $3.25$，查 LUT 得到 `(A, B) = (0.8, 0.02)`。对高反射金属某通道 $F_0 = 0.8$，输出为 $3.25\times(0.8\times 0.8 + 0.02) = 2.145$；换成普通清漆电介质 $F_0 = 0.04$，同一通道立即降为 $0.169$，而窗框的模糊半径丝毫不变。

### 半向量重要性采样与源图 Mip 立体角计算

接下来看离线端怎样生成预过滤图与 LUT。以局部正 $Z$ 轴对齐宏观法线 $N$，取二维低差异均匀序列 $(u_1, u_2) \in [0,1)^2$（如 Hammersley 序列），按 [[04_光照模型与PBR/BRDF与微表面模型|GGX 法线分布]] 生成半向量 $H$：

$$
\phi = 2\pi u_2,\qquad
\cos\theta_H = \sqrt{\frac{1 - u_1}{1 + (\alpha^2 - 1)u_1}},\qquad
p_H(H) = D(H)(N\cdot H).
$$

再由反射关系 $L = 2(V\cdot H)H - V$ 折算出入射光方向 $L$，从半向量立体角换到入射光立体角的雅可比行列式给出概率密度 $p_L(L) = p_H(H) / (4|V\cdot H|)$。预过滤环境图时未知运行时相机在哪，因此进一步假设正视 $N = V = R$，按余弦权重 $\max(N\cdot L, 0)$ 加权平均采样颜色，使常量环境在各级粗糙度下保持亮度恒定：

```hlsl
// @title: GGX 半向量重要性采样（局部切线空间转世界空间） | 烘焙预过滤图与 LUT 共用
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

确定采样方向 $L$ 的概率密度 $p_L$ 后，单次样本管辖的平均立体角约为 $\Omega_s = 1 / (M p_L)$，而单面宽 $W$ 纹素的源 Cubemap 每个纹素张成的平均立体角约为 $\Omega_t = 4\pi / (6 W^2)$。每升一级 Mip 纹素面积扩大 $4$ 倍，两边比值取对数折半，就得到该次采样应当读取的源图层级（比如单面宽 $256$、总样本 $M=64$、某方向 $p_L = 0.5$ 时，约读源图第 $5$ 级）：

```hlsl
// @title: 按样本立体角与纹素立体角之比选取源 Cubemap 层级 | 抑制小亮光源预过滤噪点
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

### 二维 BRDF 积分表与分母陷阱

把 Schlick 菲涅耳拆成 $F = F_0(1 - F_c) + F_c$（其中 $F_c = (1 - V\cdot H)^5$），代入 Monte Carlo 估计式 $\frac{1}{M}\sum \frac{f_r(L,V)(N\cdot L)}{p_L(L)}$ 后，分子与分母里的法线分布项 $D(H)$ 恰好对消，只剩几何遮蔽与内积比值：

$$
g = \frac{G(L, V)(V\cdot H)}{(N\cdot V)(N\cdot H)},\qquad
A = \frac{1}{M}\sum (1 - F_c)\,g,\qquad
B = \frac{1}{M}\sum F_c\,g.
$$

自己写离线积分器时最隐蔽的 bug 出在分母 $M$ 上（完整参考实现见 [lighting_models.py 的 integrate_lut](../examples/revision/lighting_models.py)）：当随机抽出的半向量导致折算出的光线 $L$ 钻到了表面以下（$N\cdot L \le 0$），这根光线的贡献当然是 $0$，但它**依然占用了 $M$ 次抽样名额中的一个**！

拿 $M=4$、正视 $N=V$、$\alpha=1$ 手算验证：四个均匀中点对应的 $N\cdot L$ 依次为 $0.75, 0.25, -0.25, -0.75$，后两次落入背面贡献为零，前两次给出 $A + B = (6/7 + 2/5) / 4 = 11/35$。如果错误地只除以有效的 $2$ 次样本，结果会翻倍变成 $22/35$，放进纯白环境（[白炉测试](../examples/revision/test_lighting.py)）里会让粗糙金属无中生有地亮一倍！

## 分离近似的先天盲区与室内视差修正

Split-Sum 之所以能跑得飞快，靠的是烘焙预过滤图时强行令 $N = V = R$（各向同性圆形波瓣）以及假设环境位于无穷远。到了真实关卡里，这两个假设会留下两处肉眼可见的破绽：

1. **掠射角高光失去拉长拖尾**：当视线贴近水平湿润路面看远处路灯时，真实微表面波瓣在入射方向上会被显著拉长成细长光柱；而 $N=V=R$ 烘出来的预过滤图在任何视角下都只是圆溜溜的一团模糊斑。
2. **室内反射像贴在天边一样不随走动移动**：在房间中央放一个局部反射探针，角色端着镜面金属盘走向墙边时，如果不考虑房间尺寸直接拿反射方向 $R$ 查探针，盘子里的窗户就像远山一样钉死不动。

下表汇总了整套 IBL 四大组件的职责与联调核对要点：

| IBL 组件 | 离线生成方式 | 运行时查询参数 | 典型错配与验收关注点 |
| :--- | :--- | :--- | :--- |
| Diffuse Irradiance（贴图或 SH） | 对环境图做余弦加权半球卷积 | 表面世界法线 $\mathbf N$ | 核对烘焙端是否已除 $\pi$；常量环境 $L_i=C$ 下漫反射输出 $\rho C$ |
| Prefiltered Environment Map | 设 $\mathbf N=\mathbf V=\mathbf R$，按 GGX 采样加权并结合立体角选源 Mip | 反射方向 $\mathbf R$ 与 `roughness * maxMip` | 粗糙度到 Mip 映射须匹配烘焙分布；启用跨面无缝滤波 |
| BRDF LUT (`A, B` 双通道) | Hammersley 采样对 Schlick 拆项积分（绑定固定 NDF 与 Smith $G$） | `(saturate(N·V), roughness)` 半纹素钳制 UV | 更换 NDF 或 Smith 几何项须重烘；分母必须保留背面零贡献样本 |
| Reflection Probe 与局部修正 | 场景布点捕获 + Box Projection / 多 Probe 混合 / SSR | 着色点位置、反射方向 $\mathbf R$ 与包围盒 | 缺少局部遮挡信息易漏光，需配合 Specular Occlusion 约束 |

对于第二个室内错位问题，只要房间大致呈盒状，就可以先求着色点发出的射线 `posWS + t * reflDirWS` 与房间包围盒的交点，再把采样向量改写成“从探针捕获中心指向该墙面交点”——这就是局部探针最常用的**盒投影视差修正**（多探针平滑过渡与分帧更新状态机紧接着在下一篇 [[05_光照阴影与GI/Reflection Probe|Reflection Probe]] 中展开）：

```hlsl
// @title: 轴对齐探针包围盒射线求交与反射视差方向修正 | 着色点位于盒内前提
struct BoxProbeVolume {
    float3 centerWS;
    float3 boxMinWS;
    float3 boxMaxWS;
};

float3 ApplyBoxProjection(float3 posWS, float3 reflDirWS, BoxProbeVolume probe)
{
    // 对接近零的分量做带符号下限保护，防止平行于墙面时 1/0 产生 NaN/Inf
    float3 safeDir = float3(
        abs(reflDirWS.x) > 1e-5 ? reflDirWS.x : (reflDirWS.x >= 0.0 ? 1e-5 : -1e-5),
        abs(reflDirWS.y) > 1e-5 ? reflDirWS.y : (reflDirWS.y >= 0.0 ? 1e-5 : -1e-5),
        abs(reflDirWS.z) > 1e-5 ? reflDirWS.z : (reflDirWS.z >= 0.0 ? 1e-5 : -1e-5)
    );
    float3 invDir = 1.0 / safeDir;
    float3 tMinPlane = (probe.boxMinWS - posWS) * invDir;
    float3 tMaxPlane = (probe.boxMaxWS - posWS) * invDir;
    float3 tExit = max(tMinPlane, tMaxPlane);
    float hitDist = min(tExit.x, min(tExit.y, tExit.z));

    float3 hitPosWS = posWS + reflDirWS * max(hitDist, 0.0);
    float3 corrected = hitPosWS - probe.centerWS;
    return (dot(corrected, corrected) > 1e-8) ? normalize(corrected) : reflDirWS;
}
```

---

**试一试**　把一颗反照率 $\rho = 0.5$、金属度为 $0$ 的纯漫反射球放进各方向亮度恒为 $1.0$ 的白色环境图里，画面测出球体线性亮度高达 $1.57$ 左右（约 $\pi / 2$）。问题出在离线烘焙端还是着色器端？

> [!question]- 展开看推理
> 单位白环境的半球余弦积分辐照度为 $E = \pi$，乘上 $\rho = 0.5$ 正好是 $\pi / 2 \approx 1.5708$。说明离线烘焙保存的是未除 $\pi$ 的原始辐照度 $E$，而运行时着色器也漏掉了 Lambert BRDF 的 $1/\pi$ 归一化因子，导致间接漫反射整体偏亮了 $\pi$ 倍。

## 相关主题

**接着读**　[[05_光照阴影与GI/Reflection Probe|反射探针]]　·　[[00_知识库说明/知识地图#反射与环境光|回到专题自测]]

- [[04_光照模型与PBR/BRDF与微表面模型|BRDF与微表面模型]]：GGX 法线分布、Smith 几何遮蔽与多散射能量补偿。
- [[04_光照模型与PBR/Cubemap环境采样|Cubemap环境采样]]：六面方向映射、跨面无缝过滤与动态双缓冲捕获。
- [[01_数学与采样/球谐光照|球谐光照]]：用 9 个二阶系数紧凑编码低频漫反射辐照度。

## 参考资料

- Brian Karis, [*Real Shading in Unreal Engine 4*](https://blog.selfshadow.com/publications/s2013-shading-course/karis/s2013_pbs_epic_notes_v2.pdf), SIGGRAPH 2013（提出实时 PBR 环境光 Split-Sum 预过滤环境图 + 二维 BRDF LUT 的原始文献）。
- Google Filament, [*Image-Based Lights & Importance Sampling for the IBL*](https://google.github.io/filament/Filament.html)（分离近似假设、立体角源 Mip 选择与多散射补偿推导）。
- 知乎专栏，《[浅谈 IBL (Image-based Lighting)](https://zhuanlan.zhihu.com/p/659128090)》（漫反射辐照度卷积与镜面预过滤两路管线的工程梳理）。
- 知乎专栏，《[Filament引擎的PBR实现](https://zhuanlan.zhihu.com/p/411393008)》（标准微表面模型与环境光预积分在引擎中的衔接细节）。
