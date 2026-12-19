# PBR材质

*[[00_知识库说明/知识地图#材质与表面反射|专题与自测 · 材质与表面反射]]*

铜管上刷了一层红漆，划痕露出下面的铜。两处都偏红，为什么漆面上的灯光接近白色，划痕里的反光却带着铜色？这个疑问正是**基于物理的渲染**（Physically Based Rendering，PBR）登场的理由。传统按经验调出来的材质，换个灯光角度、换张环境图，塑料感与金属感就会一起垮掉：高光要么永远贴在同一个位置，要么随视角跳变；白色环境下的粗糙铁块突然黑成一团。PBR 用一套**能量守恒**（energy conservation）的参数约定，把这些经验凑出来的假象收回到统一的反射语义里。

要让后面的推导对得上号，先把全文的参数约定说清楚。所有颜色都在**线性颜色空间**参与计算，亮度和辐照强度按线性数值处理；金属度 $metallic\in[0,1]$ 用来在电介质与金属之间做插值权重，粗糙度 $roughness\in[0,1]$ 直接决定微表面法线分布的展宽，常被平方为 $\alpha=roughness^2$。正入射镜面反射率记作 $F_0$，它与法线方向 $\mathbf{N}$、视线方向 $\mathbf{V}$、光线方向 $\mathbf{L}$、视线与光线的半向量 $\mathbf{H}$ 在全文保持同一约定。这套约定下文逐条用到，也决定了材质贴图各自该走哪条采样路径。

顺着实现一步步推，铜管这件小事会牵连出五个核心关节：

1. **同一块红料为什么能映出两种颜色的灯**：金属与电介质在高光来源上有何本质区别，$F_0$ 凭什么能直接当颜色用？
2. **镜面反射和漫反射的能量从哪来**：$k_s=F$、$k_d=(1-k_s)(1-metallic)$ 只是实时计算里的局部近似，真正的半球能量约束长什么样？
3. **一张贴图该按什么颜色空间读**：Base Color 走 sRGB，Roughness 和 ORM 走线性。读错一条，画面上到底会偏多少个数量级？
4. **贴图里哪些信息不该被烘焙进去**：高光、阴影、AO 黑边、色调映射后的颜色，为什么画进 Base Color 反而会让材质失去物理表现？
5. **材质到底标定得怎么样**：怎样搭一个可复现的检查场景，把参数错误和光照错误分开？

## 移动白灯，哪些颜色会跟着走

把铜管放到窗边，旁边架一盏小白灯。固定相机和曝光，把灯从左向右移。漆面上那条窄亮带会扫过一大片红色，红漆的边界却留在原处。移走灯，亮带消失，铜管上还能看见窗框。要解释一个像素的颜色，得先认出有哪些光照过来，再看表面把其中哪些光送向相机。

这条观察线索提示了一个分辨依据：**跟着光源移动的那部分，是镜面反射；留在原处的那部分，是表面自己的颜色**。把这部分先分开，才谈得上给材质定参数。

### 为什么两块同样红的表面会映出不同颜色的灯

可以先做两块平整的试片，让法线和粗糙度相同，连线性 Base Color 都暂时设成 `(0.8, 0.2, 0.1)`。一块按漆面处理，另一块按金属处理。把灯放在镜头旁，正对试片，单独看白灯的镜面反射，避开色调映射和过曝截断。

按下文的简化模型，漆面的三个通道在正入射时都反射约 4%，所以高光接近白色。金属试片用给定颜色作为正入射反射率，红通道的响应是绿通道的四倍。这里特意用了相同的测试色，实际铜的反射率要另行标定。把漫反射加回来，漆面高光下面还叠着红色，直接从成片取色就很难验证这个比例。

### 划痕让灯影歪了，还是让灯影变宽了

沿管身挑一小块近似平坦的漆面，让它正好映出窗框的一条直边。在垂直于窗框的截面内，把这块表面的法线转过 5°，视线固定，镜面反射方向就转过 10°。因为法线平分视线和反射方向的夹角，窗框可能一下就移出了这块漆面。若划痕两侧的窗框朝相反方向错开，换回平坦的[[04_光照模型与PBR/法线贴图|法线贴图]]，看错位是否消失。

再把法线固定，只磨粗其中一块。许多朝向略有差异的微小表面都会把窗边的光送向相机，原先锐利的明暗交界就变宽了。换成小白灯，更容易看清[[04_光照模型与PBR/BRDF与微表面模型|高光随角度怎样衰减]]。退远后若一像素盖住了多道划痕，法线变化也会使高光展宽。此时要回到能分辨单道划痕的距离做对照。

### 关掉白灯，窗框还在吗

先把粗糙度调到接近镜面，沿反射方向查[[04_光照模型与PBR/Cubemap环境采样|环境图]]。如果窗户落在了背墙方向，先查方向和环境图朝向。若位置正确，磨粗后窗框却始终像镜子里一样清楚，就要看 [[04_光照模型与PBR/IBL|IBL]] 怎样把周围方向的光也算进来。两次试验共用一份材质，灯光和窗光都要经过同一表面的反射。

### 手指贴着铜管，为什么阴影边缘会泛红

用手握住铜管，关掉环境光，把白灯收成一条窄光带，横跨管身和手指。只看直接光，关闭镜头光晕。按普通不透明漆面的局部模型，光带外没有入射光，那里的漆面就没有这盏灯的贡献。手指上却能在光带外看到一圈淡红，光从亮处进入组织，走过一段距离后从邻近位置出来。

把漆面调粗可以改变从哪些方向看得到高光，却无法让没照到的点收到相邻点的光。要预测红边有多宽，就得把入射点到出射点的距离也算进去。[[04_光照模型与PBR/皮肤次表面散射|皮肤次表面散射]] 从这段距离推到各颜色通道的扩散范围。若红色还跨过手指轮廓染上了背后的铜管，先检查屏幕空间滤波有没有把两块表面混到一起。

## 反射语义

前面几组对照已经把问题拆到了最底层：颜色来自哪条光路，参数就该怎么分工。下面把这套分工写成可实现的规则。

### Metalness/Roughness 工作流

先看颜色来自哪条光路。光在漆面反射时主要保留光源的颜色，进入漆层再散射出来的光才带上颜料的红色。裸铜的颜色主要来自界面反射。在金属度工作流里，**Metallic** 决定 Base Color 用于哪一部分，**Roughness** 决定反射有多集中。法线、遮挡和自发光各有独立的作用。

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

分辨率足够时，漆面取 `Metallic=0`，露出的铜取 1。远处一个像素可能同时覆盖两者，过滤后的中间值可以近似表示覆盖比例。若整层漆都半透明，光会依次穿过漆层、在铜面反射、再穿出漆层，单个金属度参数无法描述这段路径。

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

反射语义定下来之后，剩下的问题是每一条语义该由哪张贴图的哪条通道承载。这里最容易出错的地方不在公式，而在采样路径。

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

要区分高光展宽和能量损失，可以先用小灯看峰值，再换成均匀的白色环境看积分结果。若白色环境下粗糙金属也明显变暗，查看微面多次散射补偿和 IBL 预积分所用的模型。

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

下面约定 ORM 的 R、G、B 依次存 AO、Roughness、Metallic，整张图按线性数据读取。`linearBaseColor` 已在采样时完成颜色解码。

*解包 ORM 线性通道并推导折射率 F0 与间接镜面遮挡（HLSL 片段）*

```hlsl
// @title: 解包 PBR 材质参数 | ORM 线性通道 + 折射率 F0 + 间接镜面遮挡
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

沿着图中的两条采样路径看同一个灰值 0.5。它进入 Base Color 和 Roughness 后，会变成两个不同的数。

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
*底色贴图和粗糙度贴图在采样时就走了不同的路。对粗糙度误做颜色解码，会改变高光的宽度。*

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

### 粗糙度读错后，高光中心会亮多少

表格给的是症状，接下来把最快的那个症状算成具体倍数。把灯、相机和表面法线对齐，单独看镜面项。`UnpackPBRMaterial` 对折射率 1.5 的非金属给出 $F_0=((1.5-1)/(1.5+1))^2=0.04$。沿着下图跟踪粗糙度，注意两次平方分别在哪一步发生。

```text
绿色通道 r=0.5 → 材质解包 α=r²=0.25 → ggx_d 内部 a2=α²=0.0625
                                                    ↓
正对高光中心     镜面项 = F₀ D / 4    ←    D = 1 / (π a2)
```

[镜面反射例程](../examples/revision/lighting_models.py)的 `specular` 用视线与光线方向之和求单位半向量。此时三者都沿正 Z，遮蔽函数 `g1` 的两次返回值都是 1，菲涅尔项等于 $F_0$。在 `ggx_d` 中，分母括号里的 $1×(\alpha^2-1)+1$ 恰好只剩 $\alpha^2$。再平方并约去分子的 $\alpha^2$，就得到图里的结果。

在 `知识库/examples/revision` 目录下，用 Python 只改变绿色通道的读取方式。

```python
# @title: 对比粗糙度按线性 / 按 sRGB 解码的高光峰值 | 正入射峰值差约 30 倍
from lighting_models import specular
from post_models import srgb_decode

v = (0, 0, 1)
for r in (0.5, srgb_decode(0.5)):
    print(specular(v, v, r * r, 0.04))
```

两次约为 $0.0509$ 和 $1.52\,\mathrm{sr}^{-1}$，相差约 30 倍。这里比较的是一个方向上的峰值。粗糙度变小时亮斑同时收窄，不能据此把整片反射能量也乘 30。若把绿色通道降到 0，要先照着解包代码把 $r$ 限到至少 0.045。跳过这一步，正对高光时 `ggx_d` 会算出 $0/0$。

## 资产与标定

数值验证完，问题就落到管线一侧：这些数值是怎么从源图一路传进着色器的。

### 从源图到着色器

假设铜管在制作工具里有细密划痕，导入后却像抛过光。先在着色器中显示采样到的粗糙度，用一块已知灰度的区域对照源图。黑白颠倒时，先确认导出的是 Smoothness 还是 Roughness。数值偏小但明暗顺序没变时，检查 sRGB 解码和 ORM 通道顺序。

若只有远处的划痕消失，逐级查看 Mip，比较平台压缩前后的法线和粗糙度。固定光源后凹凸方向颠倒，则用已知凸起核对法线贴图的 Y 轴约定。

导入时可以用元数据和线性采样统计筛出可疑贴图。反照率范围应按材质和扫描来源选取，直接裁剪会抹掉深色涂层或高反射金属的真实差异。

*检查 PBR 贴图 sRGB 标记与线性亮度分位数区间（Python 参考实现）*

```python
# @title: PBR 贴图导入审计 | sRGB 标记 + 反照率分位区间 + 金属度过渡占比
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

审计脚本只能查出格式层面的问题，参数本身合不合理还要靠场景。一个稳定的材质检查场景应包含：

- 中性灰背景；
- 已知强度和色温的主光；
- 可控 HDRI；
- 灰球、镜面球和 Roughness/Metallic 阶梯；
- 固定曝光；
- 与目标平台一致的 Tone Mapping。

固定相机，先转动主光，再单独转动 HDRI。若一道亮纹始终贴在铜管的同一块 UV 上，查看 Base Color 里是否保留了拍摄时的高光。

### 漫反射与镜面能量分配

场景立住之后，最后要确认调用端没有把能量重复乘一遍。下列 HLSL 调用片段使用 [[04_光照模型与PBR/BRDF与微表面模型|BRDF与微表面模型]] 中展开的 `EvaluateDirectResponse`。输入颜色已在线性空间，方向已归一化，`incidentContribution` 包含光源强度与距离衰减，`visibility` 为 $[0,1]$ 的可见性。

*根据金属度插值 F0 并调用直接光 BRDF 响应函数（HLSL 片段）*

```hlsl
// @title: 金属度插值 F0 并调用直接光响应 | 调用端不得再次乘入射余弦
float3 dielectricF0 = 0.04.xxx; // 本资产约定 etaIncident=1，etaTransmitted=1.5
float3 F0 = lerp(dielectricF0, baseColor, metallic);
float3 response = EvaluateDirectResponse(
    N, V, L, baseColor, metallic, roughness, F0);
float3 result = response * incidentContribution * visibility;
```

`EvaluateDirectResponse` 已乘过入射余弦。若把光线从沿法线入射转到偏离法线 60°，纯 Lambert 项的几何因子从 1 降到 0.5。降到 0.25 时，调用端很可能又乘了一次余弦。这个对照需要先隔离镜面项，并固定漫反射权重。

## 验证方法

回到铜管，分别输出 $k_d$ 和 $F_0$。露铜处的漫反射权重应为零，正入射反射带铜色。漆面保留红色漫反射，折射率约 1.5 时正入射反射率约为 0.04。换一张没有亮窗的 HDRI，反光可以变暗，这两个材质参数应保持不变。

若只有掠射角异常，查看菲涅尔项使用的 $V\cdot H$。宏观法线与视线的夹角无法代替微面入射角。[光照模型检查](../examples/revision/test_lighting.py)可用于对照单次散射的半球积分。

**试一试**　把金属度和粗糙度都设成 0，随后只把光源换成一张纯白均匀环境图，高光峰值明明没变，为什么整块金属看起来反而更暗？

> [!question]- 展开看推理
> 峰值亮度与积分亮度是两件事。粗糙度趋于 0 时微表面法线分布收得极窄，高光波瓣变尖，固定方向上的峰值 $F_0 D/4$ 抬得很高，但波瓣覆盖的立体角同步缩小；换成均匀环境后，相机在每个方向上都采到这份窄波瓣，观感取决于积分能量而不是峰值。
>
> 同时，单次散射近似没有计算光在微面间的多次反弹，光滑且高反射率的表面对这份缺失最敏感——光进来后被反复反射却从未离开表面，能量就凭空消失了。Kulla–Conty 一类补偿正是按半球反射量补回这部分，排查时应固定曝光与 IBL 约定，再对比有无补偿的结果。

## 相关主题

**接着读**　[[04_光照模型与PBR/BRDF与微表面模型|BRDF 与微表面模型]]　·　[[00_知识库说明/知识地图#材质与表面反射|回到专题自测]]

- [[04_光照模型与PBR/BRDF与微表面模型|BRDF与微表面模型]]
- [[04_光照模型与PBR/皮肤次表面散射|皮肤次表面散射]]
- [[06_纹理技术/纹理采样与过滤|纹理采样与过滤]]
- [[07_颜色与后处理/颜色空间|颜色空间]]、[[07_颜色与后处理/Alpha表示|Alpha 表示]]、[[07_颜色与后处理/HDR与曝光|HDR 与曝光]]
- [[15_资产与工具管线/资产构建与发布|资产构建与发布]]

示例与验证范围：代码按文中前提解释机制，完整类型、资源和项目状态需由接入工程补齐。完整目标引擎运行与GPU性能为UNVERIFIED；正文给出的机制与实际实验范围分别记录。

## 参考资料

- [Google Filament：Material system](https://google.github.io/filament/main/filament.html#materialsystem)，核对材料参数及能量损失。
- [Google Filament：Physically Based Rendering Guide](https://google.github.io/filament/Filament.html)，材质工作流与金属度/粗糙度模型的完整参考。
- [Brian Karis：Real Shading in Unreal Engine 4（SIGGRAPH 2013）](https://blog.selfshadow.com/publications/s2013-shading-course/)，实时 PBR 参数约定的工程落地原文。
- [Filament 引擎的 PBR 实现（知乎专栏）](https://zhuanlan.zhihu.com/p/411393008)，中文视角的材质解包与能量分配实现笔记。
- Adobe Substance 3D, *PBR Guide*.
- Epic Games, *Physically Based Materials*.
