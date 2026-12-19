# Reflection Probe

*[[00_知识库说明/知识地图#反射与环境光|反射与环境光专题]]　·　入门读 [[04_光照模型与PBR/Cubemap环境采样|立方体贴图采样]]*

沿着房间横向移动一颗镜面球，为什么球里的窗户像远山一样几乎不动？沿同一个反射方向看，远山确实近乎静止，几米外的窗框却应该滑过视野。

## 局部反射数据

Reflection Probe 从房间里的一个固定位置捕获六面环境图。它记录从这里朝各方向看见的颜色，通常再按粗糙度预过滤，供间接镜面反射使用。Light Probe 主要保留漫反射需要的低频光照，难以重现清晰的窗框。

## 局部反射查询

先估计镜面球上的反射射线打在墙上哪里，再从探针位置看向那个点。经过门口时，两间房各有一张环境图，需要分别求出颜色再按位置混合。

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
*看反射方向在哪里穿出房间的包围盒。移动视点时，修正后的采样方向会跟着交点变化。*

### 盒投影视差修正

捕获中心 $C$ 与着色点 $P$ 不同。直接以反射方向 $R$ 查询 Cubemap，隐含两条平行射线看见同一环境；室内墙面距离有限，这个假设会产生位置偏差。**盒投影**先求 $P+tR$ 与代表房间的盒边界交点 $Q$，再以 $Q-C$ 查询捕获图，使两次查询指向同一个近似墙面位置。

把金属杯移到窗前，固定杯沿一点的反射方向 `R=(0,0,1)`。以捕获中心为原点，窗户在 `z=4` 米的墙上，左右边缘分别位于 `x=−0.5` 和 `x=0.5` 米。杯沿从原点平移到 `(1,0,0)` 时，这条反射射线会打在 `(1,0,4)`，已经越过窗框。若仍用 `R` 查图，读到的却一直是窗户正中间。

从捕获中心望向新交点，应该沿 `(1,0,4)` 查图，方向向右偏了约 14°。把墙推到 40 米外，偏角便缩到约 1.4°，这正是远景对平移不那么敏感的原因。现在在杯子与墙之间竖一块只挡住杯沿视线的纸板。即便盒投影精确找到了墙上的交点，捕获图里也没有纸板在这个方向上的颜色。要画出这次遮挡，需要能从杯沿位置查询场景的反射方法。

以下 HLSL 机制函数用于轴对齐包围盒，位置均为世界坐标且单位一致。`P` 位于盒内，`R` 为单位方向；盒外查询返回失败，由调用端使用其他探针或全局环境。

*轴对齐探针盒投影反射方向修正（HLSL 片段）*

```hlsl
bool BoxProjectedDirection(float3 P, float3 R, float3 boxMin,
    float3 boxMax, float3 capturePosition, out float3 direction)
{
    direction = R;
    if (any(P < boxMin) || any(P > boxMax) || dot(R,R) == 0.0)
        return false;
    float exitDistance = 3.402823466e+38F;
    for (uint axis=0; axis<3; ++axis) {
        if (R[axis] > 0.0) // 跳过零分量，防止射线平行某轴时出现 0/0
            exitDistance = min(exitDistance, (boxMax[axis]-P[axis])/R[axis]);
        else if (R[axis] < 0.0)
            exitDistance = min(exitDistance, (boxMin[axis]-P[axis])/R[axis]);
    }
    float3 toHit = P + exitDistance*R - capturePosition;
    if (dot(toHit,toHit) == 0.0) return false;
    direction = normalize(toHit);
    return true;
}
```

射线从盒内出发，三个轴中最早到达的出向平面就是出口。某分量为零时，射线与对应平面平行，跳过该轴可避免 `0/0`。旋转盒需把位置和方向变到盒局部空间求交，再将交点变回环境采样空间。

以边界为 [-1, 1]^3、捕获中心为原点为例：着色点 (0.5, 0, 0) 沿 +Z 反射，与墙相交于 (0.5, 0, 1)，故 Cubemap 方向中的分量比 x/z = 0.5；直接查询 +Z 会错失这段横向位置变化。

在盒角附近把反射方向稍微转一下，先碰到的墙会变。取上例的起点，让方向与 $(s,0,1)$ 平行，$s>0$。为方便计算，沿未归一化的向量走，碰右墙和前墙的参数分别为 $0.5/s$ 和 1。[盒投影参考](../examples/revision/gi_models.py)中 `distance=min(distances)` 选出较早的那个，最后才把从捕获中心指向交点的向量归一化。

```text
方向斜率 s      0.4          0.5          0.6
先到达          前墙         墙角         右墙
交点 (x,z)      (0.9,1)      (1,1)        (1,5/6)
```

*两条墙面上的交点都向同一个角靠近。用单位方向计算时，两个参数会同比放大，交点保持不动。*

这给了一个区分几何错误和采样错误的办法。缓慢转动方向，先看交点是否连续，再把同一方向送进 Cubemap。交点连续而墙角亮度跳变时，可单独检查相邻面的捕获时间和预过滤边缘。

## 探针混合与更新

### 多探针混合与全局回退

每个探针先用自己的盒和捕获中心完成查询，再混合得到的线性HDR颜色。平均两个捕获方向后仅采一次图，会丢失两份独立环境的真实反射内容。可用着色点到盒最近面的内部距离 $d$ 和正的混合宽度 $b$ 构造 $w=\mathrm{saturate}(d/b)$，多个探针以 $w_i/\sum w_i$ 混合时，权重只控制探针之间的相对占比。只有一个探针时，任意非零权重都会被归一化成 1，直到盒边界才突然切到全局环境。

需要连续过渡到全局环境时，可为全局颜色 $C_g$ 保留剩余权重。令 $W=\sum_i w_i$，采用

$$
C=\frac{\sum_i w_i C_i+\max(1-W,0)C_g}{\max(1,W)}.
$$

假设局部颜色为 `(4,2,1)`，全局颜色为 `(1,1,1)`。走到局部权重只剩 0.25 的地方，全局占 0.75，混合得到 `(1.75,1.25,1)`。若只用局部权重除以自身，结果仍是 `(4,2,1)`。两个房间重叠、总权重大于 1 时，上式只归一化局部结果。所有颜色都应处在同一线性曝光下。

### 分帧捕获与预过滤状态机

捕获图应固定曝光或恢复为统一的场景线性值。移动物体和灯光可能使缓存过期，六面捕获与粗糙度预过滤的更新需要一并调度。详见 [[04_光照模型与PBR/Cubemap环境采样|Cubemap环境采样]] 和 [[04_光照模型与PBR/IBL|IBL]]。

下面的 `stepBudget` 以一次面捕获或一级预过滤为单位。先画六面，再从 Mip 1 开始过滤。任务计数能安排跨帧工作，实际 GPU 时间还取决于每一面的场景复杂度和各级样本数。

*反射探针六面捕获与预过滤分帧状态机（C++ 示例）*

```cpp
enum class ProbeStage : uint8_t { Idle, CaptureFaces, PrefilterMips, ReadyToSwap };
struct ProbeUpdateJob {
    uint32_t probeId = 0, activeReadSlot = 0; // 双缓冲读槽 0/1，供着色器安全采样
    ProbeStage stage = ProbeStage::Idle;
    uint8_t nextFace = 0, nextMip = 1, mipCount = 6; // 6 面与 [1..mipCount-1] GGX 预过滤
};

uint32_t StepProbeUpdate(ProbeUpdateJob& job, uint32_t stepBudget) {
    uint32_t used = 0;
    while (used < stepBudget && job.stage != ProbeStage::Idle) {
        if (job.stage == ProbeStage::CaptureFaces) {
            if (++job.nextFace >= 6) { job.nextFace = 0; job.nextMip = 1; job.stage = ProbeStage::PrefilterMips; }
            ++used;
        } else if (job.stage == ProbeStage::PrefilterMips) {
            if (++job.nextMip >= job.mipCount) job.stage = ProbeStage::ReadyToSwap;
            ++used;
        } else if (job.stage == ProbeStage::ReadyToSwap) {
            job.activeReadSlot ^= 1u; // 完成全部面与 Mip 后原子切换读槽
            job.stage = ProbeStage::Idle;
        }
    }
    return used;
}
```

`StepProbeUpdate` 只演示计数和读槽切换。以 6 级 Mip 为例，一轮有 6 次捕获和 5 次过滤。实际提交时要等后台纹理写完才能切换，旧读槽也要等到引用它的帧执行完才能复用。代码里的 `^= 1u` 只是翻转下标，不能替代 GPU 同步。

### 盒内权重与全局平滑混合实现

在盒内，着色点 `P` 到最近盒面的距离越小，局部探针的权重就越低。距离和混合宽度使用相同的世界单位。

*探针体积结构与盒内距最近面混合权重（HLSL 示例）*

```hlsl
struct ReflectionProbeVolume {
    float3 boxMin;          float blendDistance; // 盒内过渡宽度 b（世界长度单位，正值）
    float3 boxMax;          uint  cubemapIndex;
    float3 capturePosition; float maxMipLevel;
};

float ComputeBoxInnerWeight(float3 P, float3 boxMin, float3 boxMax, float blendDistance) {
    float3 distToFaces = min(P - boxMin, boxMax - P);
    float minDist = min(distToFaces.x, min(distToFaces.y, distToFaces.z));
    if (minDist <= 0.0)
        return 0.0; // 盒外查询返回 0，交由其他探针或全局环境接管
    return saturate(minDist / max(blendDistance, 1e-4));
}
```

各探针按各自权重乘以盒投影采样颜色并累加为 `localWeightedColorSum` 后，以下函数输入局部权重和 `localWeightSum` 与统一线性 HDR 曝光空间的 `globalEnvColor`，按剩余权重比例完成平滑回退：

*多探针加权和与全局环境剩余权重平滑混合（HLSL 示例）*

```hlsl
float3 BlendLocalAndGlobalReflections(
    float3 localWeightedColorSum,
    float localWeightSum,
    float3 globalEnvColor)
{
    // 总权重不足 1 时保留剩余权重给全局环境，消除盒边界硬跳变
    float globalWeight = max(1.0 - localWeightSum, 0.0);
    float normFactor = max(1.0, localWeightSum);
    return (localWeightedColorSum + globalWeight * globalEnvColor) / normFactor;
}
```

## 验证方法

让镜面球先贴近窗户，再穿过门口。前一段看反射位置，后一段看切换环境时的亮度。

| 对比维度 | 无限远 Cubemap 直接查询 | 单探针盒投影（仅局部归一化） | 多探针盒投影 + 全局剩余权重混合 |
|---|---|---|---|
| 采样方向计算 | 直接使用反射向量 $R$ | 射线与代理盒求交点 $Q$，取 $\mathrm{normalize}(Q-C)$ | 各探针独立盒投影并采样，再混合线性 HDR 颜色 |
| 室内视差对齐 | 墙面视为无限远，近墙反射明显错位 | 对齐代理盒表面的墙面视差，忽略盒内任意遮挡 | 保持各探针独立环境内容，避免混合方向导致图像失真 |
| 边界过渡行为 | 全局统一环境，无局部切换 | 单探针任意非零权重归一化为 1，盒边界出现硬跳变 | 总权重 $W<1$ 时将 $1-W$ 分配给全局环境 $C_g$，实现平滑过渡 |
| 适用前提与约束 | 室外开阔天穹等远距离环境 | 封闭单房间且镜面粗糙度较低 | 各探针与全局环境保持统一曝光与线性空间，留足重叠宽度 $b$ |

在捕获中心，盒投影应与原始方向一致。向墙移动时，窗框应逐渐产生视差。若窗前还有一把椅子，椅子也会被投到墙上，因为盒子没有记录椅子的深度。粗糙反射覆盖一簇方向，只修正中心射线也会留下误差。

[几何与权重算例](../examples/revision/test_gi.py)包含平行轴、盒外起点、零方向和多个探针重叠的情况。给所有探针和全局环境填入同一种颜色，穿过任意混合区都应保持原色。

## 相关主题

**试一试**　沿墙移动时，柜门倒影里的窗框像悬在远处。调整粗糙度能校正窗框位置吗？

> [!question]- 展开看推理
> 粗糙度主要改变反射的清晰程度。要校正近处环境的视差，需要结合表面位置和房间边界修正采样方向。

[[00_知识库说明/知识地图#反射与环境光|返回专题，选择其他读法]]

- [[04_光照模型与PBR/IBL|IBL]]
- [[04_光照模型与PBR/Cubemap环境采样|Cubemap环境采样]]
- [[05_光照阴影与GI/Lightmap|Lightmap]]
- [[05_光照阴影与GI/Light Probe|Light Probe]]
- [[05_光照阴影与GI/动态GI|动态GI]]

## 参考资料

- [Unity 6000.0：Troubleshooting reflections，Box projection](https://docs.unity3d.com/6000.0/Documentation/Manual/AdvancedRefProbe.html)，有限距离环境与探针盒范围。
