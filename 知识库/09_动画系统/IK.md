# IK

一段动画的脚落在平地上，地面变成斜坡以后就会悬空。IK从已采样姿态出发，根据末端目标修正关节链。骨长、弯曲平面、接触相位和迭代预算决定修正是否稳定。

## FK 与 IK

正向运动学（FK）从父到子给定关节旋转，结果稳定且符合动画制作习惯，但末端位置只能间接控制。

逆向运动学（IK）给定末端目标，反求链上关节。它适合脚贴地、手握武器、看向目标和攀爬接触。

IK 通常叠加在已采样的骨架动画之上执行局部修正，与基础动画流程协同工作。

## 末端目标约束

### 双骨骼 IK

手臂和腿可近似为两段固定长度。给定根节点、目标和弯曲提示方向，可解析求出中间关节的弯曲平面和两个角度。

两段链的根、肘和末端构成三角形。三角形任一边不能长于另外两边之和，因此目标距离必须限制在：

$$
|l_1-l_2| \le d \le l_1+l_2
$$

超出范围时需要限制范围或允许伸长。弯曲提示方向决定膝盖/肘部朝向；接近完全伸直时平面不稳定，应使用上一帧方向或动画提示方向防止翻转。

下面先用 C++ 最小参考实现处理两段链的目标距离夹紧与弯曲平面投影：输入模型空间根节点 `root`、末端目标 `target`、极向量提示 `poleHint`、上一有效弯曲方向 `prevBend` 与正骨长 `l1`、`l2`（单位：米），输出归一化目标轴 `axis`、夹紧距离 `d`（米）与正交弯曲方向 `bend`。

```cpp
// @title: 夹紧双骨骼可达距离并投影正交弯曲平面方向 | C++ 最小参考实现
struct TwoBonePlane { Vec3 axis; Vec3 bend; float clampedDist; float residualError; };

TwoBonePlane PrepareTwoBonePlane(
    Vec3 root, Vec3 target, Vec3 poleHint, Vec3 prevBend, float l1, float l2, float eps = 1e-4f)
{
    Vec3 delta = Sub(target, root);
    float rawDist = Length(delta);
    Vec3 axis = (rawDist > eps) ? Scale(delta, 1.0f / rawDist) : Vec3{1.0f, 0.0f, 0.0f};
    float d = std::clamp(rawDist, std::fabs(l1 - l2) + eps, (l1 + l2) - eps);
    auto projectPerp = [&](Vec3 v) -> Vec3 {
        return Sub(v, Scale(axis, v.x * axis.x + v.y * axis.y + v.z * axis.z));
    };
    Vec3 bend = projectPerp(Length(poleHint) > eps ? poleHint : prevBend);
    if (Length(bend) < 1e-3f) bend = projectPerp(prevBend);
    if (Length(bend) < 1e-3f) {
        Vec3 alt = (std::fabs(axis.x) < 0.9f) ? Vec3{1.0f, 0.0f, 0.0f} : Vec3{0.0f, 1.0f, 0.0f};
        bend = projectPerp(alt);
    }
    return { axis, SafeNormalize(bend, Vec3{0.0f, 1.0f, 0.0f}), d, std::max(0.0f, rawDist - (l1 + l2) + eps) };
}
```

将距离夹紧与弯曲平面投影从角度求解拆出后，近伸直与目标重合时的奇异退化都在平面准备阶段统一消化；接着再以 `PrepareTwoBonePlane` 的输出与正骨长 `l1`、`l2`（单位：米）为输入，按余弦定理直接算出中间关节 `elbow` 与末端 `end` 的模型空间位置：

```cpp
// @title: 按余弦定理求解双骨骼中间关节与末端位置 | C++ 最小参考实现
struct TwoBoneResult { Vec3 elbow; Vec3 end; float residualError; };

TwoBoneResult SolveTwoBoneAnalytic(const TwoBonePlane& plane, Vec3 root, float l1, float l2)
{
    float d = plane.clampedDist;
    float cosRoot = std::clamp((l1 * l1 + d * d - l2 * l2) / (2.0f * l1 * d), -1.0f, 1.0f);
    float sinRoot = std::sqrt(std::max(0.0f, 1.0f - cosRoot * cosRoot));

    Vec3 elbowOffset = Add(Scale(plane.axis, cosRoot), Scale(plane.bend, sinRoot));
    Vec3 elbow = Add(root, Scale(elbowOffset, l1));
    Vec3 end = Add(root, Scale(plane.axis, d));
    return { elbow, end, plane.residualError };
}
```

### CCD 与 FABRIK

CCD 从末端向根部迭代旋转每个关节，使末端逐步靠近目标。实现简单，但长链可能收敛慢，姿势也容易卷曲。

FABRIK 在位置空间做向末端和向根部的交替遍历：先从末端向根部拉直，再固定根节点从根向末端恢复骨长。它收敛通常较快，也容易加入长度约束，但仍需把最终位置还原为关节旋转。

迭代 IK 必须设置最大迭代次数和误差阈值，避免不可达目标消耗无限时间。

CCD的一次二维更新可直接检查：关节J=(0,0)，当前末端E=(1,0)，目标T=(0,1)。从J出发的两个方向夹角为90°，旋转该关节及其后代后，末端到达目标。三维用叉积给旋转轴、atan2给角度；两向量同向平行时旋转角为零可直接跳过，反向时旋转轴不唯一，需要参考弯曲面。每次更新后重算后代位置，下一关节使用更新后的末端，最后限制关节角。跳过这步重算会让后续纠正基于旧姿态。

FABRIK则先固定末端到目标，沿链反向把每个前驱放到“离已固定后继一个骨长”的位置；再固定根，正向以相同距离规则恢复每个后继。例如两段各1米，根(0,0)、中点(1,0)、末端(2,0)，目标(1,1)。反向固定末端(1,1)，中点距它已有1米所以保持(1,0)，根也保持(0,0)；这一输入一轮就满足目标。一般输入需要反复往返，距离为零时方向退化，采用上一有效方向。

位置求解完成还需恢复骨旋转：把参考骨轴旋到新线段方向，再保留或限制绕长轴的扭转。位置链满足骨长约束后，还原出的关节旋转仍可能超出物理活动极限；限制旋转后末端可能再次偏离目标，必须继续迭代或报告剩余误差。

下面先给出统一模型或世界空间（单位：米）内的 FABRIK 单轮双向遍历参考实现：输入关节位置数组 `joints`、骨长数组 `boneLengths`（米）、上一有效方向缓存 `prevDirs` 与目标位置 `target`，`RunFabrikSweep` 先反向固定末端至目标，再正向锚定根节点恢复骨长。

```cpp
// @title: 执行单轮 FABRIK 末端反向拉回与根向正向恢复 | C++ 最小参考实现
struct Vec3 { float x, y, z; };
Vec3 SafeNormalize(Vec3 v, Vec3 fallback);
float Length(Vec3 v);
Vec3 Add(Vec3 a, Vec3 b);
Vec3 Sub(Vec3 a, Vec3 b);
Vec3 Scale(Vec3 v, float s);

void RunFabrikSweep(
    Vec3* joints, const float* boneLengths, Vec3* prevDirs,
    int jointCount, Vec3 target, Vec3 rootPos)
{
    joints[jointCount - 1] = target; // 反向遍历：固定末端至目标
    for (int i = jointCount - 2; i >= 0; --i) {
        Vec3 dir = SafeNormalize(Sub(joints[i], joints[i + 1]), prevDirs[i]);
        prevDirs[i] = dir;
        joints[i] = Add(joints[i + 1], Scale(dir, boneLengths[i]));
    }
    joints[0] = rootPos; // 正向遍历：重锚定根节点恢复骨长
    for (int i = 0; i < jointCount - 1; ++i) {
        Vec3 dir = SafeNormalize(Sub(joints[i + 1], joints[i]), prevDirs[i]);
        prevDirs[i] = dir;
        joints[i + 1] = Add(joints[i], Scale(dir, boneLengths[i]));
    }
}
```

将单轮双向约束遍历与外层收敛循环解耦后，迭代框架可以独立挂载最大迭代预算 `maxIterations`、距离容差 `tolerance`（米）以及单轮后处理（如关节角度限制）：

```cpp
// @title: 带误差容差与最大迭代预算的 FABRIK 求解循环 | C++ 最小参考实现
void SolveFabrik(
    Vec3* joints, const float* boneLengths, Vec3* prevDirs,
    int jointCount, Vec3 target, int maxIterations, float tolerance)
{
    if (jointCount < 2) return;
    const Vec3 rootPos = joints[0];
    for (int iter = 0; iter < maxIterations; ++iter) {
        if (Length(Sub(joints[jointCount - 1], target)) <= tolerance)
            break;
        RunFabrikSweep(joints, boneLengths, prevDirs, jointCount, target, rootPos);
    }
}
```

| 求解器 | 核心求解方式 | 收敛与姿态特性 | 适用场景与主要约束 |
|---|---|---|---|
| 双骨骼解析 IK | 余弦定理直接求弯曲平面与中间关节位置 | 单步闭式解，耗时恒定且零迭代开销 | 适用于两段刚性骨链；近伸直处需备用弯曲提示防翻转 |
| CCD | 自末端向根部逐关节旋转并重算后代位置 | 实现直接，长链收敛偏慢且姿态易向内卷曲 | 适合短链或单关节角度限制严格的局部修正 |
| FABRIK | 位置空间交替执行末端向根与根向末端遍历 | 收敛通常较快，直接满足逐段骨长约束 | 求解后须还原为关节旋转；施加角度限制后常需继续迭代 |

### 足部 IK

下方流程图按单帧求值顺序拆解足部 IK 的六个核心步骤，请重点观察支撑落地相与抬脚摆动相在接触锁定和权重衰减上的分叉。

```mermaid
flowchart TD
    FK["1. 采样基础动画 FK 姿态\n获取原始脚部与骨盆位置"] --> Ray["2. 地面查询\n获取命中点、法线与平台局部坐标"]
    Ray --> Phase{"3. 脚步接触相位"}
    Phase -->|"抬脚摆动相"| Release["逐步衰减 IK 权重并释放锁定"]
    Phase -->|"支撑落地相"| Offset["4. 计算脚底目标偏移与朝向\n同步下移骨盆防止腿部过伸"]
    Offset --> Solver{"5. 关节链求解"}
    Solver -->|"两段肢体"| TwoBone["双骨骼解析 IK (余弦定理 + 弯曲提示)"]
    Solver -->|"多段长链"| Iter["CCD / FABRIK 迭代求解 + 角度限制"]
    TwoBone --> Smooth["6. 位置、旋转与权重时间平滑"]
    Iter --> Smooth
    Release --> Out["写回最终骨骼变换"]
    Smooth --> Out
```
*Fig. 01 · 流程图：足部 IK 按地面探测、接触相位判定、骨盆下移调节与关节链求解依次修正姿态。*

一套可用的足部 IK 流程覆盖以下六个步骤：

1. 从动画得到原始脚和骨盆姿态；
2. 向地面查询命中点与法线；
3. 计算脚底偏移和朝向；
4. 调整骨盆，避免腿被过度拉长；
5. 对位置、旋转和权重做时间平滑；
6. 仅在脚处于支撑相位时锁定，抬脚时释放。

移动平台需要把锁定点保存在平台局部空间。楼梯边缘和突然失去地面时要有回退策略。

下面是一段 C++ 机制片段，输入左右脚地面探测的竖直高度偏移 `leftOffsetY`、`rightOffsetY`（米）、支撑相位标志、时间步长 `dt`（秒）与最大骨盆下移限制 `maxPelvisDrop`（米），根据较低支撑脚同步下调骨盆高度并对 IK 权重做指数阻尼平滑：

```cpp
// @title: 根据支撑脚探测偏移调节骨盆高度并平滑 IK 权重 | C++ 机制片段
struct FootIkRuntimeState
{
    float pelvisOffsetY = 0.0f;
    float leftWeight    = 0.0f;
    float rightWeight   = 0.0f;
};

void UpdateFootIkPelvisAndWeights(
    FootIkRuntimeState& state,
    float leftOffsetY, bool leftGrounded,
    float rightOffsetY, bool rightGrounded,
    float maxPelvisDrop, float smoothSpeed, float dt)
{
    float targetLeftW  = leftGrounded  ? 1.0f : 0.0f;
    float targetRightW = rightGrounded ? 1.0f : 0.0f;
    float alpha = 1.0f - std::exp(-std::max(smoothSpeed, 0.0f) * std::max(dt, 0.0f));
    state.leftWeight  += (targetLeftW  - state.leftWeight)  * alpha;
    state.rightWeight += (targetRightW - state.rightWeight) * alpha;

    float minOffset = 0.0f;
    if (leftGrounded)  minOffset = std::min(minOffset, leftOffsetY);
    if (rightGrounded) minOffset = std::min(minOffset, rightOffsetY);
    float targetPelvisY = std::clamp(minOffset, -std::fabs(maxPelvisDrop), 0.0f);
    state.pelvisOffsetY += (targetPelvisY - state.pelvisOffsetY) * alpha;
}
```

## 两段链的角度

### 极向量投影与伪代码推导

算法伪代码输入正骨长 `l1`、`l2`，并要求长度容差 `0 < epsilon < min(l1,l2)`；方向容差 `directionTolerance` 无量纲且位于 (0,1)。`referenceAxis` 是归一化的参考长轴，`previousBend` 是上一有效单位弯曲方向。先处理重合目标，再把距离限制到可达域内部，避免伸直与完全折叠处的退化。

```text
// @title: 双骨骼解析 IK 距离夹紧与弯曲平面投影流程 | API 中立伪代码
delta = target - root
rawDistance = length(delta)
axis = delta / rawDistance if rawDistance > epsilon else referenceAxis
d = clamp(rawDistance, abs(l1-l2)+epsilon, l1+l2-epsilon)
cosRoot = clamp((l1*l1+d*d-l2*l2)/(2*l1*d), -1, 1)
hint = normalize(poleHint) if length(poleHint) > epsilon else previousBend
bend = hint - axis * dot(hint, axis)
if length(bend) < directionTolerance:
    bend = previousBend - axis * dot(previousBend, axis)
if length(bend) < directionTolerance:
    fallback = (1,0,0) if abs(axis.x) <= abs(axis.y) else (0,1,0)
    bend = fallback - axis * dot(fallback, axis)
bend = normalize(bend)
elbow = root + l1 * (cosRoot * axis + sqrt(max(0, 1-cosRoot*cosRoot)) * bend)
end = root + d * axis
```

例如两段各1米，根为原点、目标为(1,0,0)、提示向量为(0,1,0)。余弦定理给出`cosRoot=0.5`，肘为`(0.5,sqrt(3)/2,0)`；它到根和目标的距离均为1米。目标改到(3,0,0)后原距离超过链长，代码只到约2米，剩余约1米必须由接触释放、根移动或允许伸长的规则处理。增加迭代次数无法让固定骨长覆盖不可达距离。

这里的 `poleHint` 是根节点指向提示点的向量。投影减法先去掉沿目标轴的分量，剩下的方向决定肘部朝哪一侧弯曲；代码直接给出中间关节位置。根与目标重合时目标轴本身没有定义，先保留上一有效轴或参考姿态轴，再进入计算。上一帧弯曲方向也要重新投影到当前垂直平面，接近零时按参考姿态选取备用轴。最后由每根骨的参考长轴到新骨方向求旋转，长轴上的扭转继承动画或单独限制。

### 骨轴旋转还原与扭转限制

位置求出之后需把骨骼从参考长轴旋到新骨方向。先用 C++ 最小参考实现处理 Swing 摆动旋转：输入模型空间归一化参考长轴 `a`、目标骨方向 `b` 与备用弯曲轴 `bendFallback`，在同向重合与 180° 反向共线退化分支下稳定求取最短摆动四元数：

```cpp
// @title: 求取参考长轴到新骨方向的 Swing 四元数并处理反向共线退化 | C++ 最小参考实现
struct Quat { float x, y, z, w; };
Quat QuatFromAxisAngle(Vec3 axis, float rad);
Quat QuatMul(Quat a, Quat b);
Quat QuatNormalize(Quat q);
Vec3 Cross(Vec3 a, Vec3 b);
float Dot(Vec3 a, Vec3 b);

Quat ComputeSwingRotation(Vec3 a, Vec3 b, Vec3 bendFallback)
{
    float cosTheta = std::clamp(Dot(a, b), -1.0f, 1.0f);
    if (cosTheta >= 0.9999f)
        return Quat{0.0f, 0.0f, 0.0f, 1.0f};
    if (cosTheta < -0.9999f) {
        // 反向共线时最小旋转轴退化，投影弯曲提示作为 180° 旋转轴
        Vec3 perp = Sub(bendFallback, Scale(a, Dot(bendFallback, a)));
        Vec3 fallback = (std::fabs(a.x) < 0.9f) ? Vec3{1.0f, 0.0f, 0.0f} : Vec3{0.0f, 1.0f, 0.0f};
        Vec3 axis = SafeNormalize(perp, SafeNormalize(Cross(a, fallback), Vec3{0.0f, 1.0f, 0.0f}));
        return QuatFromAxisAngle(axis, 3.14159265f);
    }
    Vec3 axis = SafeNormalize(Cross(a, b), bendFallback);
    return QuatFromAxisAngle(axis, std::acos(cosTheta));
}
```

把 Swing 对齐与长轴 Twist 分离后，方向奇异退化不会影响扭转限制逻辑；以下片段输入原始参考轴 `refAxis`、目标骨方向 `newDir`、备用弯曲轴 `bendFallback` 以及长轴扭转角 `twistRad` 与上限 `maxTwistRad`（单位：弧度），输出带扭转限幅的完整关节四元数：

```cpp
// @title: 组合 Swing 旋转与限幅后的长轴 Twist 还原骨骼四元数 | C++ 最小参考实现
Quat RecoverBoneRotationWithTwistClamp(
    Vec3 refAxis, Vec3 newDir, Vec3 bendFallback, float twistRad, float maxTwistRad)
{
    Vec3 a = SafeNormalize(refAxis, Vec3{1.0f, 0.0f, 0.0f});
    Vec3 b = SafeNormalize(newDir, a);
    Quat swing = ComputeSwingRotation(a, b, bendFallback);

    float clampedTwist = std::clamp(twistRad, -std::fabs(maxTwistRad), std::fabs(maxTwistRad));
    Quat twist = QuatFromAxisAngle(a, clampedTwist);
    return QuatNormalize(QuatMul(swing, twist));
}
```

## 验证方法

目标在可达域内、域外与完全伸直附近分别测试。记录末端误差、骨长误差、迭代数与平面翻转，移动平台锁点保存到平台局部空间。

实现状态：正文片段用于解释本页数据流与边界条件；完整宿主的编译、运行及性能测量尚未执行。可运行的独立模型以本页列出的具体测试为准。

## 相关主题

- [[09_动画系统/骨骼动画与蒙皮]]
- [[18_游戏物理与模拟/Character Controller]]
- [[09_动画系统/动画姿态混合]]
- [[09_动画系统/动画重定向]]

## 参考资料

- [Buss：逆运动学方法](https://mathweb.ucsd.edu/~sbuss/ResearchWeb/ikmethods/)：作者页面的求解方法与不可达目标说明；本文两段链由余弦定理直接推导。
