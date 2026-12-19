# Reflection Probe

*[[00_知识库说明/知识地图#反射与环境光|反射与环境光专题]]　·　入门读 [[04_光照模型与PBR/Cubemap环境采样|立方体贴图采样]]*

在走廊或客厅里端着一颗光滑的金属球横向走动，新手第一次接好环境反射贴图时常会看到一个诡异现象：远处的天空和云朵保持静止很正常，可明明近在眼前三四米外的明亮窗户，映在金属球表面竟然也像天边的月亮一样纹丝不动；等角色走出客厅跨过门口，球面上的倒影又在某一帧“啪”地一下硬切成走廊的画面。

这两个穿帮点破了**反射探针**（Reflection Probe）的本质局限：每个探针只在房间里的**单个固定捕获点 $C$** 拍下了一张六面环境图（并按粗糙度预过滤成 Mip 链，与只存低频漫反射的 [[05_光照阴影与GI/Light Probe|Light Probe]] 分工配合）。如果着色点 $P$ 离开捕获中心 $C$ 后仍然直接拿反射向量 $R$ 去查图，就等于默认墙面和窗户全都挂在无穷远处。

下文统一在世界空间（长度单位为米）下讨论，设探针捕获中心为 $C$，代理房间包围盒为 $[\text{boxMin}, \text{boxMax}]$，盒内边界过渡宽度为 $b > 0$，所有环境颜色均处于同一线性 HDR 曝光尺度。要把室内反射做得既有近处视差、跨房间又不跳变，需要顺着实现解决三个具体问题：

1. **离开探针中心后，怎样让近墙窗户跟着走动滑过球面**：用射线与房间代理盒求交点 $Q$ 的**盒投影**（Box Projection），怎样把平行视线拉回真实墙面落点？墙角处先撞哪面墙又该如何判别？
2. **跨过房门或走出探针盒边界时，怎样消除画面硬切**：为什么只有一个局部探针时按 $w_i / \sum w_i$ 归一化会让过渡带完全失效？怎样把剩余权重平滑交还给全局天空环境？
3. **场景灯光改变需要重拍探针时，怎样不卡帧也不闪黑**：六面捕获加上多级 GGX 预过滤一共十几趟绘制，怎样用双缓冲槽位与分帧状态机摊平开销？

## 局部反射的盒投影视差修正

```mermaid
flowchart LR
    Input["着色点 P 与反射方向 R"] --> Check{"P 是否位于探针盒内"}
    Check -->|"否"| Global["回退至其他探针或全局环境 Cg"]
    Check -->|"是"| Box["求射线 P + tR 与包围盒交点 Q"]
    Box --> Dir["计算修正采样方向\nnormalize(Q - capturePos)"]
    Dir --> Sample["按粗糙度 Mip 采样预过滤 Cubemap\n(读取线性 HDR 颜色 Ci)"]
    Sample --> Weight["按盒内距最近面距离 d\n计算权重 wi = saturate(d / b)"]
    Weight --> Blend["多探针与全局剩余权重混合\n(W = sum(wi), 剩余 max(1-W, 0) 给 Cg)"]
    Global --> Blend
    Blend --> IBL["送入 IBL 结合 Fresnel 与 BRDF LUT 求值"]
```
*先求反射射线穿出房间代理盒的交点 $Q$，再从捕获中心 $C$ 望向 $Q$；移动物体时采样方向随之连续偏转。*

### 从无穷远假设拉回有限墙面

先把金属杯放到窗前算一笔直观的几何账。设捕获中心 $C$ 在原点 $(0,0,0)$，正前方 $z = 4\,\mathrm{m}$ 的墙上开了一扇宽 $1\,\mathrm{m}$ 的窗（横跨 $x \in [-0.5, 0.5]$）。取杯沿上反射方向恰好指向正前方 $R = (0, 0, 1)$ 的一点：当杯子摆在原点时，视线打在 $(0, 0, 4)$ 窗户正中央；把杯子向右平移 $1\,\mathrm{m}$ 到 $P = (1, 0, 0)$，从杯沿射出的同一条正前方向射线实际打在墙面 $Q = (1, 0, 4)$，早已移出窗框落在了白墙上！

如果继续拿原始方向 $R = (0, 0, 1)$ 去查原点拍下的 Cubemap，读到的就永远是窗户正中心。**盒投影**（Box Projection / Parallax Correction）的做法是用一个贴合房间四壁、地板与天花板的包围盒充当简易几何替身：先从着色点 $P$ 沿反射方向 $R$ 发射射线 $P + t R$（$t > 0$），求出它最早穿出包围盒壁面的交点 $Q$；随后改用从捕获中心指向该交点的向量 **$Q - C$** 去查探针贴图。

在刚才 $P = (1, 0, 0)$ 的例子里，$Q - C = (1, 0, 4)$，采样方向向右偏转了 $\arctan(1/4) \approx 14^\circ$，正好越过窗框读到白墙；倘若把墙面推远到室外 $40\,\mathrm{m}$ 处，同样的 $1\,\mathrm{m}$ 横移只带来约 $1.4^\circ$ 偏角，自然退化回远景近乎不动的效果。当然，代理盒只是一只空纸箱——假如窗前还摆了一把椅子，盒投影并不知道椅子的存在，会把椅子也当成贴在墙面上的图案投影，局部近距离遮挡仍需[[05_光照阴影与GI/GI方案选择|屏幕空间反射（SSR）]]或光线追踪补齐。

```hlsl
// @title: 轴对齐探针包围盒视差修正方向求解 | 跳过平行轴避免除零
bool BoxProjectedDirection(
    float3 P, float3 R, float3 boxMin,
    float3 boxMax, float3 capturePosition, out float3 direction)
{
    direction = R;
    if (any(P < boxMin) || any(P > boxMax) || dot(R, R) == 0.0)
        return false; // 盒外起点或退化零方向交由调用方回退

    float exitDistance = 3.402823466e+38F;
    for (uint axis = 0; axis < 3; ++axis) {
        if (R[axis] > 0.0)
            exitDistance = min(exitDistance, (boxMax[axis] - P[axis]) / R[axis]);
        else if (R[axis] < 0.0)
            exitDistance = min(exitDistance, (boxMin[axis] - P[axis]) / R[axis]);
    }
    float3 toHit = P + exitDistance * R - capturePosition;
    if (dot(toHit, toHit) == 0.0) return false;
    direction = normalize(toHit);
    return true;
}
```

### 墙角交接处的连续性检验

若房间斜向摆放（有向包围盒 OBB），只需先把 $P$、$R$ 和 $C$ 一起变到盒子的局部轴对齐空间求交，再把修正方向转回世界空间采样。

联调时可以拿墙角附近的连续偏转区分“求交写错了”还是“贴图接缝坏了”。设房间范围为 $[-1, 1]^3$、捕获中心在原点，起点 $P = (0.5, 0, 0)$，让未归一化的反射方向 $(s, 0, 1)$（$s > 0$）慢慢向右转：到达右墙 $x=1$ 所需步长为 $0.5/s$，到达前墙 $z=1$ 所需步长为 $1$，[盒投影参考脚本](../examples/revision/gi_models.py)取两者最小值决定先撞哪面墙：

```text
方向斜率 s      0.4          0.5          0.6
先撞上的墙      前墙         墙角棱线     右墙
交点 (x, z)     (0.9, 1)     (1, 1)       (1, 5/6)
```

两侧墙面交点在 $s = 0.5$ 处严丝合缝汇合于墙角 $(1, 1)$。因此只要缓慢转动视角时交点坐标连续、画面却在墙角突然明暗跳变，就能排除几何求交嫌疑，直接去查六面捕获曝光是否一致或跨面预过滤是否开启。

## 多探针重叠混合与全局边界回退

### 为什么单探针直接归一化会在盒边硬跳变

角色从客厅走向走廊时，门口往往由客厅探针和走廊探针的包围盒重叠覆盖；而走到室外阳台边缘时，角色又会彻底跨出所有局部探针盒子，退回全局天空环境图 $C_g$。

注意混合多探针时，必须**先各自用本探针的包围盒与捕获中心算出颜色 $C_i$，再对线性 HDR 颜色做加权混合**——如果偷懒先把两个探针的修正方向取平均只采一张图，两边截然不同的房间内容就全乱套了。

设着色点 $P$ 到第 $i$ 个探针盒最近六个内壁面的距离为 $d_i$，过渡带宽度为 $b > 0$，定义盒内渐变权重 $w_i = \operatorname{saturate}(d_i / b)$（越靠近盒壁越趋近 $0$）。这里藏着一个极易写错的归一化陷阱：如果直接写 $C = (\sum w_i C_i) / (\sum w_i)$，那么在**只有 1 个局部探针**的阳台边缘，哪怕角色已经走到离盒壁只剩 $1$ 毫米、$w_1 = 0.001$ 的地方，$w_1 / w_1$ 算出来依然等于 **$1.0$**！直到跨出盒子的下一帧权重归零，画面才猛地硬切成全局天空。

要让单探针向全局天空平滑淡出、多探针重叠区又能正常分摊权重，应当把不足 $1$ 的剩余权重 $\max(1 - W, 0)$（其中 $W = \sum_i w_i$）留给全局环境颜色 $C_g$：

$$
C = \frac{\sum_i w_i C_i + \max(1 - W, 0)\,C_g}{\max(1, W)}.
$$

拿数字验一下：局部颜色为 `(4, 2, 1)`，全局天空为 `(1, 1, 1)`。当角色走到边缘使局部权重降为 $W = 0.25$ 时，全局自动补上 $0.75$，混合给出平滑过渡色 `(1.75, 1.25, 1)`；而当两间房探针高度重叠使 $W = 1.6 > 1$ 时，全局项归零，分母取 $1.6$ 在两间房之间正常按比例归一化：

```hlsl
// @title: 计算探针包围盒内最近壁面过渡权重 | 盒外点返回 0
struct ReflectionProbeVolume {
    float3 boxMin;          float blendDistance; // 盒内过渡带宽度 b > 0
    float3 boxMax;          uint  cubemapIndex;
    float3 capturePosition; float maxMipLevel;
};

float ComputeBoxInnerWeight(float3 P, float3 boxMin, float3 boxMax, float blendDistance)
{
    float3 distToFaces = min(P - boxMin, boxMax - P);
    float minDist = min(distToFaces.x, min(distToFaces.y, distToFaces.z));
    if (minDist <= 0.0) return 0.0;
    return saturate(minDist / max(blendDistance, 1e-4));
}
```

遍历所有覆盖当前像素的探针并累加 `localWeightedColorSum` 与权重和 `localWeightSum` 后，再把剩余权重分配给统一线性曝光下的全局环境色：

```hlsl
// @title: 多探针加权和与全局环境剩余权重平滑混合 | 消除单探针出盒硬跳变
float3 BlendLocalAndGlobalReflections(
    float3 localWeightedColorSum, float localWeightSum, float3 globalEnvColor)
{
    float globalWeight = max(1.0 - localWeightSum, 0.0);
    float normFactor = max(1.0, localWeightSum);
    return (localWeightedColorSum + globalWeight * globalEnvColor) / normFactor;
}
```

### 六面捕获与预过滤的分帧双缓冲更新

昼夜交替或室内开关灯后，局部探针缓存的环境图就过期了。重拍一个 $6$ 级 Mip 的探针需要画 $6$ 次场景面外加 $5$ 级 GGX 预过滤卷积，挤在同一帧里跑完很容易造成卡顿；可如果原地往正在使用的那张纹理里每帧改一个面，玩家就会看到半边白天、半边黑夜的撕裂倒影。

稳妥的工程调度是为动态探针准备**前后台双缓冲槽位（Slot 0 / Slot 1）**：主场景着色器继续安心读取前台旧槽位，后台槽位按每帧给定的步数预算 `stepBudget` 依次推进“捕获 6 个面 → 逐级预过滤 Mip 1..N → 完成后配合 GPU 屏障原子翻转可读槽位”：

```cpp
// @title: 反射探针六面捕获与多级预过滤分帧状态机 | 前后台双槽位防读写撕裂
enum class ProbeStage : uint8_t { Idle, CaptureFaces, PrefilterMips, ReadyToSwap };

struct ProbeUpdateJob {
    uint32_t probeId = 0, activeReadSlot = 0; // 着色器仅读取 activeReadSlot
    ProbeStage stage = ProbeStage::Idle;
    uint8_t nextFace = 0, nextMip = 1, mipCount = 6;
};

uint32_t StepProbeUpdate(ProbeUpdateJob& job, uint32_t stepBudget)
{
    uint32_t used = 0;
    while (used < stepBudget && job.stage != ProbeStage::Idle) {
        if (job.stage == ProbeStage::CaptureFaces) {
            if (++job.nextFace >= 6) {
                job.nextFace = 0;
                job.nextMip = 1;
                job.stage = ProbeStage::PrefilterMips;
            }
            ++used;
        } else if (job.stage == ProbeStage::PrefilterMips) {
            if (++job.nextMip >= job.mipCount)
                job.stage = ProbeStage::ReadyToSwap;
            ++used;
        } else if (job.stage == ProbeStage::ReadyToSwap) {
            job.activeReadSlot ^= 1u; // 后台写入及屏障完成后切换前台读槽
            job.stage = ProbeStage::Idle;
        }
    }
    return used;
}
```

## 联调对比与验证方法

把三种采样策略摆在同一张表里，现场排查反射不对劲时就能按症状直接定位（边界与重叠单测见 [test_gi.py](../examples/revision/test_gi.py)）：

| 对比维度 | 无限远 Cubemap 直接查询 | 单探针盒投影（仅局部自归一化） | 多探针盒投影 + 全局剩余权重混合 |
|---|---|---|---|
| 采样方向计算 | 直接使用反射向量 $R$ | 射线与代理盒求交点 $Q$，取 $\operatorname{normalize}(Q-C)$ | 各探针独立盒投影并采样，再混合线性 HDR 颜色 |
| 室内视差对齐 | 墙面视为无限远，近墙反射钉死不动 | 对齐代理盒四壁视差，忽略盒内独立小物件遮挡 | 保持各房间独立反射图像，不因平均方向而扭曲 |
| 边界过渡行为 | 全局单一环境，室内外不区分 | 单探针任意正权重自除得 1，跨出盒面瞬间硬切 | $W < 1$ 时将 $1-W$ 平滑交回全局环境 $C_g$ |
| 工程前提约束 | 仅适用开阔室外远景 | 封闭单房间、角色不跨出探针边界 | 统一各探针与全局环境的线性曝光，预留重叠带 $b$ |

验收时还可以做一个“纯色恒等测试”：把客厅探针、走廊探针和全局天空全部填成同一种线性常数色（例如 `(0.6, 0.6, 0.6)`），推着测试球一路穿过单探针边缘与双探针重叠区——只要权重公式写对了，球面亮度在任何位置都应当分毫不差保持恒定，一旦在过渡带变暗或过曝，说明归一化分母漏算了某一项。

---

**试一试**　沿着客厅墙壁平移柜门时，柜门清漆表面映出的窗框像挂在天边一样不跟着产生视差。把材质粗糙度调高能修好这个位置错位吗？

> [!question]- 展开看推理
> 不能。调高粗糙度只是读取更模糊的预过滤 Mip 层级，把错位的窗框抹成一团糊斑，并没有改变采样射线指向无穷远的假设；必须启用探针的盒投影（Box Projection），结合着色点世界坐标与房间包围盒重算指向墙面交点的采样方向。

## 相关主题

[[00_知识库说明/知识地图#反射与环境光|返回专题，选择其他读法]]

- [[04_光照模型与PBR/IBL|IBL]]：预过滤环境图与二维 BRDF 查找表如何合出物理镜面反射。
- [[04_光照模型与PBR/Cubemap环境采样|Cubemap环境采样]]：六面主轴选面、跨面无缝过滤与全反射回退。
- [[05_光照阴影与GI/Light Probe|Light Probe]] 与 [[05_光照阴影与GI/动态GI|动态GI]]：室内漫反射间接光与实时局部反射（SSR / 光追）如何互补。

## 参考资料

- Unity 6000.0 Manual, [*Reflection Probes & Box Projection*](https://docs.unity3d.com/6000.0/Documentation/Manual/AdvancedRefProbe.html)（有限距离室内探针盒投影与重叠优先级规则）。
- Sébastien Lagarde & Charles de Rousiers, [*Moving Frostbite to Physically Based Rendering 3.0*](https://seblagarde.wordpress.com/2014/11/03/siggraph-2014-moving-frostbite-to-physically-based-rendering/)（寒霜引擎局部反射探针体积混合、盒投影修正与归一化方案）。
- 知乎专栏，《[浅谈 IBL (Image-based Lighting)](https://zhuanlan.zhihu.com/p/659128090)》（环境光预过滤与探针局部化的整体脉络）。
- 知乎专栏，《[Unity URP 实现屏幕空间反射（SSR）](https://zhuanlan.zhihu.com/p/650035462)》（对比反射探针代理盒盲区与屏幕空间局部遮挡补充）。
