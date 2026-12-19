# IK

*[[00_知识库说明/知识地图#动作过渡与接触|动作过渡与接触专题]]　·　入门读 [[09_动画系统/动画姿态混合|动画姿态混合]]*

一只脚踩到台阶，另一只脚留在地上。让角色整体升高会把低处的脚也带离地面。**逆向运动学**（IK）从希望脚落到的位置出发，反过来求髋、膝和脚踝该怎样转。先固定骨长，看看这一步到底够不够得着。

## FK 与 IK

**正向运动学**（FK）从父到子给定关节旋转，结果稳定且符合动画制作习惯，但末端位置只能间接控制。

逆向运动学（IK）给定末端目标，反求链上关节。它适合脚贴地、手握武器、看向目标和攀爬接触。

IK 通常叠加在已采样的骨架动画之上执行局部修正，与基础动画流程协同工作。

## 末端目标约束

### 双骨骼 IK

手臂和腿可近似为两段固定长度。给定根节点、目标和弯曲提示方向，可解析求出中间关节的弯曲平面和两个角度。

两段链的根、肘和末端构成三角形。三角形任一边不能长于另外两边之和，因此目标距离必须限制在：

$$
|l_1-l_2| \le d \le l_1+l_2
$$

例如大腿 0.45 m、小腿 0.35 m，脚踝到髋的距离只能在 0.10 到 0.80 m 之间。台阶过高，把目标推到髋下 0.04 m，腿再弯也差 6 cm。目标在 0.85 m 处则差 5 cm。两种情况都要移动骨盆、调整落脚点或允许改变骨长。

先确定目标轴和膝盖弯向哪一侧。`poleHint` 是髋指向提示点的向量，投影到垂直于目标轴的平面后给出弯曲方向。接近共线时再试上一帧的 `prevBend`。所有位置在模型空间，长度用米，`eps` 为小于两段骨长的正数。

*夹紧双骨骼可达距离并投影正交弯曲平面方向（C++ 示例）*

```cpp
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
    return { axis, SafeNormalize(bend, Vec3{0.0f, 1.0f, 0.0f}), d, Length(Sub(delta, Scale(axis, d))) };
}
```

`residualError` 是目标与夹紧后末端的距离，包含为避开完全伸直和完全折叠所留的微小余量。目标与根重合时，示例暂取 X 轴。连续动画可改用上一帧有效轴。方向确定后，余弦定理给出膝或肘的位置。

*按余弦定理求解双骨骼中间关节与末端位置（C++ 示例）*

```cpp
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

`RunFabrikSweep` 每次先从末端向根回推，再固定根向前恢复骨长。`joints` 和 `target` 要在同一空间，`boneLengths` 用米，`prevDirs` 在相邻点重合时给出方向。

*执行单轮 FABRIK 末端反向拉回与根向正向恢复（C++ 示例）*

```cpp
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
    joints[0] = rootPos; // 固定根节点，再向末端逐段恢复骨长
    for (int i = 0; i < jointCount - 1; ++i) {
        Vec3 dir = SafeNormalize(Sub(joints[i + 1], joints[i]), prevDirs[i]);
        prevDirs[i] = dir;
        joints[i + 1] = Add(joints[i], Scale(dir, boneLengths[i]));
    }
}
```

每次往返后重新量末端误差，低于 `tolerance` 米或达到 `maxIterations` 就停止。有关节角限制时，先应用限制再量误差。

*带误差容差与最大迭代预算的 FABRIK 求解循环（C++ 示例）*

```cpp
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

支撑脚要留在接触点，摆动脚则需要离开地面。用落脚标记控制权重，避免抬脚时又把脚吸回地面。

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
*图 1 · 落脚时先调骨盆，再用更新后的髋位置求解双腿。*

脚底射线通常命中地面，求解器控制的却是脚踝。若鞋底到踝关节有 8 cm，把地面点直接传给求解器就会让鞋陷进地面。先按期望脚掌朝向旋转这段偏移，再加到接触点上。

1. 从动画得到原始脚和骨盆姿态；
2. 向地面查询命中点与法线；
3. 计算脚底偏移和朝向；
4. 调整骨盆，避免腿被过度拉长；
5. 对位置、旋转和权重做时间平滑；
6. 仅在脚处于支撑相位时锁定，抬脚时释放。

移动平台需要把锁定点保存在平台局部空间。楼梯边缘和突然失去地面时要有回退策略。

两脚都支撑时，若左右脚需要的高度修正分别是 +4 cm 和 −9 cm，骨盆最多下移 6 cm，目标就取 −6 cm。低脚若进入摆动期，不再让它拖低骨盆。以下用米和秒计算指数平滑后的脚部权重和骨盆高度。

*根据支撑脚探测偏移调节骨盆高度并平滑 IK 权重（C++ 片段）*

```cpp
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

### 两只脚都踩稳时，骨盆还能放多高

`targetPelvisY` 取两脚向下偏移的较小值，便于跟随台阶。若角色在开门前迈出一大步，即使两脚同高，髋到脚踝的水平距离也会吃掉一部分腿长。可以先算每条腿的**可达范围**，再给这行代码的输出加一道限制。

以地面为高度零点，假设两侧髋同高，腿的两段各长 0.5 m，脚踝高度为 y，髋与踝水平相距 d。膝盖完全伸直时，`d²+(Y−y)²=1`，所以髋高上限为 `y+√(1−d²)`。若 d 已超过 1 m，继续下压骨盆也够不着。

```text
支撑脚    踝高 y    水平距离 d    髋高上限
后脚      0.00 m      0.60 m       0.80 m
前脚      0.20 m      0.28 m       1.16 m
```

两腿共用一个骨盆，取两个上限的较小值。动画给出 0.90 m 时至少要降 10 cm，降到 0.80 m 时后膝刚好伸直。若要给膝盖留弯曲余地，可把求上限用的有效腿长缩短一点。平滑后逐帧测后脚残差，若锁脚期间仍够不到，可让角色提前收步，或把骨盆向后脚移近。

## 从关节位置还原骨骼旋转

### 极向量投影与伪代码推导

算法伪代码输入正骨长 `l1`、`l2`，并要求长度容差 `0 < epsilon < min(l1,l2)`；方向容差 `directionTolerance` 无量纲且位于 (0,1)。`referenceAxis` 是归一化的参考长轴，`previousBend` 是上一有效单位弯曲方向。先处理重合目标，再把距离限制到可达域内部，避免伸直与完全折叠处的退化。

*双骨骼解析 IK 距离夹紧与弯曲平面投影流程（与具体 API 无关的伪代码）*

```text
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

先求把骨长轴 `a` 转到新方向 `b` 的最短旋转。两向量都在模型空间且长度为一，反向时用 `bendFallback` 帮助选择旋转轴。

*求取参考长轴到新骨方向的 Swing 四元数并处理反向共线退化（C++ 示例）*

```cpp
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

摆动决定骨头指向哪里，扭转决定手掌朝向哪边。沿新骨轴叠加扭转，`twistRad` 和上限 `maxTwistRad` 都用弧度。

*组合 Swing 旋转与限幅后的长轴 Twist 还原骨骼四元数（C++ 示例）*

```cpp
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

## 分清够不着、膝盖翻转和脚底滑动

目标在可达域内、域外与完全伸直附近分别测试。记录末端误差、骨长误差、迭代数与平面翻转，移动平台锁点保存到平台局部空间。

跟随平台时，把锁定点存成平台局部坐标，下一帧再转回世界坐标。先只平移平台，再绕竖轴旋转。前者正常、后者滑动时，多半只累加了平台位移，漏掉了旋转。离地后释放锁定点。

## 相关主题

**接着读**　[[09_动画系统/接触式交互动画|接触式交互动画]]　·　[[00_知识库说明/知识地图#动作过渡与接触|回到专题自测]]

- [[09_动画系统/骨骼动画与蒙皮|骨骼动画与蒙皮]]
- [[18_游戏物理与模拟/Character Controller|Character Controller]]
- [[09_动画系统/动画姿态混合|动画姿态混合]]
- [[09_动画系统/动画重定向|动画重定向]]

## 参考资料

- [Buss：逆运动学方法](https://mathweb.ucsd.edu/~sbuss/ResearchWeb/ikmethods/)：作者页面的求解方法与不可达目标说明；本文两段链由余弦定理直接推导。
