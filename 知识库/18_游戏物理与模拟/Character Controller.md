# Character Controller

普通动态刚体的接触响应往往偏离玩家操作意图，因此角色移动通常由专门的 Character Controller 接管。Character Controller 以胶囊扫掠寻找最早碰撞，再沿接触面滑动；台阶、坡面和移动平台分别定义规则。位移和碰撞的单位必须一致。

## 扫掠与滑动

常见角色控制器通过胶囊扫掠显式求解角色位移，将玩家控制与普通动态刚体求解分离。一次位移会先检测最早碰撞，再把剩余位移投影到接触平面形成滑动。跨台阶需要额外尝试“向上、向前、向下”三个阶段，并检查台阶高度和落点。

坡度限制通过地面法线与 Up 的夹角判断可站立区域。贴地检测需要容忍很小的间隙，但安全间距过大又会让角色悬浮。移动平台要明确继承平台位移还是速度，并处理平台旋转。

### 扫掠与滑动循环

```cpp
Vec3 MoveWithCollision(Vec3 position, Vec3 displacement)
{
    for (int i = 0; i < maxSlideIterations && !IsNearlyZero(displacement); ++i) {
        SweepHit hit;
        if (!SweepCapsule(position, displacement, hit))
            return position + displacement;           // 全程无阻挡
        float distance = Length(displacement);
        float safeFraction = Max(0.0f, hit.fraction - skinWidth / Max(distance, 1e-6f));
        position += displacement * safeFraction;
        Vec3 remaining = displacement * (1.0f - hit.fraction);
        displacement = remaining - hit.normal * Min(0.0f, Dot(remaining, hit.normal));
    }
    return position;                                  // 迭代耗尽：停在夹角处
}
```

这是单平面滑动的算法伪代码。扫掠返回比例 `hit.fraction`，`skinWidth` 是世界空间长度，必须除以位移长度后才能相减。接触法线需归一化，初始穿透要先单独处理。

每次碰撞后将剩余位移投影到接触平面，再做下一次扫掠。本片段用碰撞比例计算剩余位移，安全间距会使一次移动保守缩短；需要精确保留切向距离时，必须连同接触偏移一起定义剩余位移。完整控制器还需保留多个接触平面，在两面夹角沿交线移动，在封闭角落停止。用不同位移长度推进同一墙面，确认安全间距始终相同，再测试楔形墙角和 90 度内角。

跳跃初速度可由目标高度 h 推出：

$$
v_0=\sqrt{2gh}
$$

这里 g 使用重力加速度的正值。为优化跳跃手感，起跳和下落阶段可配置不同的重力倍率，并在设计上将其明确归类为玩法参数以区分物理常量。

## 坡面、台阶与平台

地面法线n和单位向上轴u的点积给出坡度余弦。设最大可站立角为θ，`dot(n,u)>=cos(theta)` 才把接触记成可站立地面。跳跃资格仅由满足坡度上限的可站立地面接触触发，排除垂直墙面接触；陡坡的横向滑动与重力滑落由玩法规则分别处理。

台阶尝试先向上扫掠不超过最大台阶高，再水平前进，最后向下寻找可站立落点。三次查询都保留胶囊体积；只射一条向下射线会漏掉头顶和身体侧面的阻挡。任一步受阻或落点超坡度上限，就退回普通滑动结果。

角色站在旋转平台上时，把脚点先变到平台上一帧的局部空间，再用当前平台矩阵变回世界空间，两位置之差就是应继承的平台位移。只加平台质心平移会漏掉旋转造成的切向运动。离开平台时是否继承速度由跳跃规则确定，并避免与角色自己的积分重复。

单面滑动只移除朝向障碍内部的分量：`remaining -= n * min(0,dot(remaining,n))`，其中n从障碍指向角色。接触法线若表示反方向，符号也随之改变。多个接触面须联合约束剩余位移，防止在两面之间交替投影导致穿透已有接触面。

### 多面接触与平台位移

只有两个接触面同时阻挡候选位移，且单面投影会重新进入另一面时，才将两者记为活动约束。候选位移离开两面时直接保留；仅朝向一面内部时先做单面投影并复查另一面。两个活动约束的单位法线n1、n2线性独立时，可求单位交线方向`c=normalize(cross(n1,n2))`，候选位移取`c*dot(d,c)`，再检查它是否进入任一已有接触面。两法线近乎平行时跳过零叉积归一化，直接退化为单面处理；第三个独立平面封住交线时停止。该规则针对局部平面约束，弧形胶囊与动态障碍仍需每次重新扫掠。

例如平台绕世界Y轴旋转90度，脚点原来距轴1米，平台局部点(1,0,0)随平台变到(0,0,-1)，继承位移为(-1,0,-1)。只加平台中心平移得到零，会让平台从角色脚下转走。角色自身移动随后在更新后的平台位置执行，离台速度规则另行应用，避免同一位移加两次。

以下机制片段在世界空间（长度单位：米）中处理双活动接触面的交线投影与旋转平台脚点携带位移，输入为单位接触法线、候选位移及前后帧平台刚体变换：

```cpp
Vec3 SlideAlongTwoPlanes(Vec3 d, Vec3 n1, Vec3 n2)
{
    Vec3 p1 = d - n1 * Min(0.0f, Dot(d, n1));
    if (Dot(p1, n2) >= 0.0f) return p1; // 单面投影未进入第二面
    Vec3 p2 = d - n2 * Min(0.0f, Dot(d, n2));
    if (Dot(p2, n1) >= 0.0f) return p2; // 第二面投影未进入第一面
    Vec3 crease = Cross(n1, n2);
    float creaseLen = Length(crease);
    if (creaseLen <= 1e-5f) return Vec3(0.0f, 0.0f, 0.0f); // 法线近平行：退化停止
    Vec3 dir = crease / creaseLen;
    return dir * Dot(d, dir);
}

Vec3 ComputePlatformCarryDelta(const Mat4& prevPlatform,
                               const Mat4& currPlatform,
                               Vec3 prevFootWorld)
{
    Vec3 footLocal = TransformPoint(InverseRigid(prevPlatform), prevFootWorld);
    Vec3 carryFootWorld = TransformPoint(currPlatform, footLocal);
    return carryFootWorld - prevFootWorld; // 同时包含平台平移与旋转切向位移
}
```

## 单步提交与失效恢复

一个固定步先保存步前胶囊位置P0、脚点F0与所属平台上一帧变换T0，用`fLocal=inverse(T0)*F0`保留同一附着点。平台更新到T1以后，目标脚点为`Fcarry=T1*fLocal`，目标携带姿态的中心取`Pcarry=Fcarry+(P0-F0)`；竖直角色胶囊始终保持世界Up对齐，隔离平台横滚角对胶囊轴向的影响。先算出这个目标，但此时不从P0立即扫掠，因为已移动的平台可能使P0处于穿透状态。

在当前碰撞世界按下一段规则恢复初始穿透，得到无穿透位置Precovered；失败时停止本步的携带、输入与台阶查询，进入安全恢复分支。恢复成功后只扫掠剩余携带位移`Pcarry-Precovered`，以滑动约束取得Pcarried。恢复已经完成的那部分位移不会再次加入。例如忽略skin，角色中心原为高度1米，平台上移1米，目标中心是2米；初始恢复已经将中心推到2米，剩余携带位移是0，再加原平台增量会错误地到3米。

携带扫掠不能穿过静态墙；被夹住时保留可行位置并报告挤压状态。从Pcarried处理输入、跳跃、重力、普通滑动和台阶，最后提交一份最终胶囊位置。跳离时只把所选平台速度加进角色自身初速度一次，离台后清除平台身份；仍附着于平台时由独立携带阶段处理平台位移，避免从包含平台运动的世界实际速度中重复积分携带。最终接地查询确认实际接触的平台，并用最终脚点更新其局部附着点，避免下一步继续拉向已经被墙阻挡的旧目标。

```mermaid
flowchart TD
    S0["步前冻结状态\nP0 / F0 / 平台 T0"] --> S1["计算目标携带姿态\nFcarry = T1 * inv(T0) * F0\nPcarry = Fcarry + (P0 - F0)"]
    S1 --> S2{"当前碰撞世界\n是否存在初始穿透?"}
    S2 -->|"无穿透"| S5["Precovered = P0"]
    S2 -->|"存在穿透"| S3["沿最小平移方向 n 移动\nd + skinWidth (上限 4 次)"]
    S3 --> S4{"脱穿是否成功?"}
    S4 -->|"达到上限仍穿透"| S4F["重验历史安全点\n失效则停滞并请求传送恢复"]
    S4 -->|"脱穿成功"| S5
    S5 --> S6["扫掠剩余携带位移\nPcarry - Precovered 得 Pcarried"]
    S6 --> S7["从 Pcarried 并行评估候选\n普通滑动 vs 台阶三段查询"]
    S7 --> S8{"台阶落点可站立且\n水平进度大于普通滑动?"}
    S8 -->|"是"| S9A["提交台阶候选位置"]
    S8 -->|"否"| S9B["提交普通滑动位置"]
    S9A --> S10["更新接地与局部附着点\n拆分恢复 / 携带 / 主动三段位移"]
    S9B --> S10
```

初始穿透查询返回宿主物理系统的最小平移方向n与深度d，候选位置沿n移动`d+skinWidth`后重新查询全部重叠；每步最多执行固定次数，例如4次。多物体重叠可能使修正来回震荡，达到上限仍穿透就把最近保存的无穿透位置拿到当前碰撞世界重新查询，仍安全才回退；动态墙体或平台可能使旧安全点也失效，此时保持停滞并请求一个经过完整胶囊查询的传送恢复点。历史安全点的有效性须在当前碰撞世界中重新核验；角色仍处于穿透状态时先执行脱穿修复，禁止将比例为零的扫掠结果送入正常碰撞投影。

普通滑动和台阶都从同一个完成初始恢复与剩余平台携带后的Pcarried起点计算候选，查询不直接提交位置。台阶候选必须完成向上、水平、向下三次胶囊查询，落点可站立且水平进度大于普通滑动结果，才选台阶；否则提交普通滑动结果。这样向上成功而水平失败时不会把角色永久抬高。下降查询忽略起跳阶段，防止刚设置正向上速度就被贴地拉回。

可站立坡面把地面输入方向投到坡面切向，并按玩法选择是否保持原输入速度；例如保持速度时先投影再归一化，投影近零则取零。陡坡不提供地面身份。把Up投到接触面得到`h0=u-n*dot(u,n)`，h0长度近零时按普通接触处理；否则归一化为上坡方向h。输入切向d若`dot(d,h)>0`则减去`h*dot(d,h)`，只保留下坡和横坡分量。重力沿接触面滑落；墙面接触仅参与滑动约束，跳跃权限始终由有效地面法线决定。

| 接触或阶段情形 | 判定条件 | 位移与速度处理 | 异常与边界兜底 |
| --- | --- | --- | --- |
| 可站立坡面 | `dot(n, u) >= cos(theta)` | 输入方向投影至坡面切向（按玩法归一化保速），授予跳跃资格 | 投影长度近零时置零，维持有效地面身份 |
| 陡坡接触 | `0 < dot(n, u) < cos(theta)` | 剔除上坡方向 `h` 分量，保留横坡与下坡分量，重力沿面滑落 | 取消可站立地面身份，禁止触发跳跃 |
| 垂直墙面与多面夹角 | `dot(n, u) <= 0` 或双面同时阻挡 | 单面去除朝内分量；双活动约束沿交线 `cross(n1, n2)` 投影 | 法线近平行退化为单面；第三独立面封死交线时停止 |
| 台阶三段查询 | 以 `Pcarried` 为起点执行上-前-下胶囊扫掠 | 三段全部无阻且落点可站立、水平进度超过普通滑动时选用 | 任一段受阻退回普通滑动，起跳阶段跳过向下贴地 |
| 初始穿透与平台挤压 | 步初重叠或携带扫掠受静态墙阻挡 | 最多执行固定次数 `d + skinWidth` 脱穿，仅扫掠剩余携带位移 | 脱穿超限重验历史安全点，仍失效则停滞并请求传送恢复 |

最终位置确定以后分别保存穿透恢复、平台携带和角色主动移动三段位移。各段位移除以步长得到本步平均运动，供动画、路线进度与阻塞诊断使用；穿透纠偏单独标记。请求速度仍为每秒3米而实际主动位移为零时，跟随器据此观察到阻塞。

制动距离、加速度约束和停止判断读取接触响应后的实际步末速度。控制器另保存步末世界速度、有效支撑身份和该接触点的支撑速度，相减得到相对支撑的步末速度；旋转支撑按下一时刻的朝向搬运旧相对速度，再比较主动变化。连续加速或制动期间，位移平均值与步末速度分别反馈。只提供位移的接口将步末速度标为未知，在取得有效速度前由原控制器保持制动或报告无法确认。换算与0.15米/秒平均速度、0.2米/秒步末速度的数例见[[20_游戏AI/移动支撑与速度反馈#位移与步末速度]]。

以下参考实现以世界空间坐标与米为单位，演示步初胶囊脱穿循环、历史安全点复验及三段位移诊断结构：

```cpp
struct StepMotionReport {
    Vec3 depenetrationDelta; // 初始脱穿纠偏位移 (m)
    Vec3 carryDelta;         // 平台携带有效位移 (m)
    Vec3 activeDelta;        // 角色主动移动位移 (m)
    bool depenetrationFailed;
};

bool RecoverInitialOverlap(Vec3& pos, Vec3 lastSafePos, float skinWidth,
                           int maxIters)
{
    OverlapHit ov;
    for (int i = 0; i < maxIters; ++i) {
        if (!QueryCapsuleOverlap(pos, ov)) return true;
        pos += ov.mtdNormal * (ov.depth + skinWidth);
    }
    if (!QueryCapsuleOverlap(pos, ov)) return true;
    if (!QueryCapsuleOverlap(lastSafePos, ov)) {
        pos = lastSafePos; // 当前世界复验安全后回退历史安全点
        return true;
    }
    return false; // 历史安全点已失效，由调用方保持停滞并请求传送恢复
}
```

## 验证方法

楔形内角、台阶、斜坡与平台旋转分别测试。记录扫掠比例和skin宽度，不可达目标限迭代，初始穿透单独解出。与固定步长参考比较跳跃高度。


## 实现与证据

2026-10-22，以本机 Python 3.11 运行 `python 知识库/examples/revision_16_21/test_reference.py`，17项检查通过。[参考实现](../examples/revision_16_21/reference.py)与[测试输入](../examples/revision_16_21/test_reference.py)可复现本页注明的机制。 本页只检查单面滑动保留切向和离开分量。胶囊扫掠、台阶与旋转平台依赖宿主物理查询，尚未接入运行。

## 相关主题

- [[18_游戏物理与模拟/刚体物理求解]]
- [[19_Gameplay与游戏框架/输入与动作状态]]
- [[18_游戏物理与模拟/Ragdoll]]
- [[18_游戏物理与模拟/XPBD]]
- [[18_游戏物理与模拟/破坏系统]]
- [[18_游戏物理与模拟/载具物理]]

## 参考资料

- [PhysX5.4.1 Character Controllers](https://nvidia-omniverse.github.io/PhysX/physx/5.4.1/docs/CharacterControllers.html)：Kinematic Character Controller、Auto Stepping、Walkable Parts；2026-10-22核读。
