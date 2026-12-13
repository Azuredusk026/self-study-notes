# Reflection Probe

镜面用一张全局环境图，在室内会把墙面当作无限远。Reflection Probe保存某个捕获位置的六面环境，并按区域混合或近似修正视差。捕获结果还要按粗糙度预过滤，运行时求值交给IBL。

## 局部反射数据

### 探针定位与职责边界

Reflection Probe 保存局部环境反射，通常是预过滤 Cubemap。它主要服务间接镜面，而 Light Probe 主要服务低频漫反射。

两者名字相似，数据和用途不同。

## 局部反射查询

局部反射探针的盒投影修正、多探针权重混合与全局环境回退流程如下，请重点跟踪盒外回退分支与剩余权重的分配路径：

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
*Fig. 01 · 流程图：Reflection Probe 盒投影方向修正、距离权重混合与全局回退路径。*

### 盒投影视差修正

捕获中心 $C$ 与着色点 $P$ 不同。直接以反射方向 $R$ 查询 Cubemap，隐含两条平行射线看见同一环境；室内墙面距离有限，这个假设会产生位置偏差。盒投影先求 $P+tR$ 与代表房间的盒边界交点 $Q$，再以 $Q-C$ 查询捕获图，使两次查询指向同一个近似墙面位置。

以下 HLSL 机制函数用于轴对齐包围盒，位置均为世界坐标且单位一致。`P` 位于盒内，`R` 为单位方向；盒外查询返回失败，由调用端使用其他探针或全局环境。

```hlsl
// @title: 轴对齐探针盒投影反射方向修正 | HLSL 机制片段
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

## 探针混合与更新

### 多探针混合与全局回退

每个探针先用自己的盒和捕获中心完成查询，再混合得到的线性HDR颜色。平均两个捕获方向后仅采一次图，会丢失两份独立环境的真实反射内容。可用着色点到盒最近面的内部距离 $d$ 和正的混合宽度 $b$ 构造 $w=\mathrm{saturate}(d/b)$，多个探针以 $w_i/\sum w_i$ 混合时，权重只控制探针之间的相对占比。只有一个探针时，任意非零权重都会被归一化成 1，直到盒边界才突然切到全局环境。

需要连续过渡到全局环境时，可为全局颜色 $C_g$ 保留剩余权重。令 $W=\sum_i w_i$，采用

$$
C=\frac{\sum_i w_i C_i+\max(1-W,0)C_g}{\max(1,W)}.
$$

单探针权重从 1 降到 0 时，这就是局部与全局颜色的线性混合；多个探针总权重超过 1 时，仅归一化局部结果。所有输入颜色相同会保持原值。重叠区域仍需留足宽度，权重构造与捕获曝光共同决定过渡效果。这是本文的简化权重策略，具体引擎还可能按优先级、体积或独立混合区域选探针。

### 分帧捕获与预过滤状态机

捕获图应固定曝光或恢复为统一的场景线性值。移动物体和灯光可能使缓存过期，六面捕获与粗糙度预过滤的更新需要一并调度。详见 [[04_光照模型与PBR/Cubemap环境采样]] 和 [[04_光照模型与PBR/IBL]]。

以下 C++ 参考实现描述局部反射探针的分帧更新状态机，输入每帧允许执行的子任务配额 `stepBudget`，按六面捕获、粗糙度预过滤与双缓冲交换的顺序推进并保护正在采样的读取槽：

```cpp
// @title: 反射探针六面捕获与预过滤分帧状态机 | C++ 最小参考实现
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

盒投影把环境近似为盒表面，无法表示盒内任意物体的深度和遮挡。粗糙反射涉及一簇方向，单一投影方向只是近似；因此盒投影改善的是墙面级别的视差对齐，仍属于代理几何近似，距离真实反射追踪的任意遮挡和宽波瓣精度仍有差距。

例如在单探针颜色为 (4, 2, 1)、全局环境为 (1, 1, 1)、局部权重 w = 0.25 时，剩余全局权重为 0.75，结果为 (1.75, 1.25, 1)；若只对局部权重归一化，结果仍是 (4, 2, 1)，到 w = 0 才突然切回全局，这个算例直接暴露单探针归一化造成的边界跳变。两份颜色必须位于同一曝光与线性颜色空间。

### 盒内权重与全局平滑混合实现

以下 HLSL 最小参考实现先定义世界空间轴对齐探针体积列表结构，并按着色点 `P` 到盒最近面的内部距离计算单探针混合权重（单位一致）：

```hlsl
// @title: 探针体积结构与盒内距最近面混合权重 | HLSL 最小参考实现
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

```hlsl
// @title: 多探针加权和与全局环境剩余权重平滑混合 | HLSL 最小参考实现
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

下表总结了三种局部环境反射查询与混合策略的几何对齐效果与边界行为：

| 对比维度 | 无限远 Cubemap 直接查询 | 单探针盒投影（仅局部归一化） | 多探针盒投影 + 全局剩余权重混合 |
|---|---|---|---|
| 采样方向计算 | 直接使用反射向量 $R$ | 射线与代理盒求交点 $Q$，取 $\mathrm{normalize}(Q-C)$ | 各探针独立盒投影并采样，再混合线性 HDR 颜色 |
| 室内视差对齐 | 墙面视为无限远，近墙反射明显错位 | 对齐代理盒表面的墙面视差，忽略盒内任意遮挡 | 保持各探针独立环境内容，避免混合方向导致图像失真 |
| 边界过渡行为 | 全局统一环境，无局部切换 | 单探针任意非零权重归一化为 1，盒边界出现硬跳变 | 总权重 $W<1$ 时将 $1-W$ 分配给全局环境 $C_g$，实现平滑过渡 |
| 适用前提与约束 | 室外开阔天穹等远距离环境 | 封闭单房间且镜面粗糙度较低 | 各探针与全局环境保持统一曝光与线性空间，留足重叠宽度 $b$ |

把镜面球从捕获中心移向墙面，比较未修正与盒投影。六面方向标签、混合边界和动态更新延迟分别检查，过滤与BRDF LUT约定见IBL。

[test_gi.py](../examples/revision/test_gi.py) 检查捕获中心恒等情况、平行轴、偏移点与盒外/零方向回退，以及常量环境保持、单探针到全局环境的连续过渡和多探针归一化；正文函数通过DXC编译。Cubemap内容与GPU画面尚未验证。

## 相关主题

- [[04_光照模型与PBR/IBL]]
- [[04_光照模型与PBR/Cubemap环境采样]]
- [[05_光照阴影与GI/Lightmap]]
- [[05_光照阴影与GI/Light Probe]]
- [[05_光照阴影与GI/动态GI]]

## 参考资料

- [Unity 6000.0：Troubleshooting reflections，Box projection](https://docs.unity3d.com/6000.0/Documentation/Manual/AdvancedRefProbe.html)，有限距离环境与探针盒范围。
