# XPBD

*[[00_知识库说明/知识地图#碰撞、约束与破坏|碰撞、约束与破坏专题]]　·　入门读 [[18_游戏物理与模拟/刚体物理求解|刚体物理求解]]*

同一块布料增加约束迭代次数后变硬，换个时间步又变软。这种“软硬全靠调参碰运气”的现象，来自传统 PBD 把刚度写成一个与迭代次数、步长纠缠在一起的系数。**扩展位置动力学**（XPBD）把材料的**柔顺度**写进约束方程，让每次修正都考虑这一步已经施加的作用，于是刚度才真正脱离迭代次数与帧率。

例如一根静止长度为 1 m 的边被拉到 2 m，伸长量就是 1 m。一端固定时，若活动端向内移动 0.5 m，还剩 0.5 m 伸长量。软约束可以保留这部分伸长，判断下一轮是否还要修正，既要看当前长度，也要看这一轮之前已经施加了多少约束作用。

下文统一采用 SI 单位并把记号固定下来：粒子位置用米，逆质量 $w$ 用 `1/kg`（固定端取 0），柔顺度 $\alpha$ 用 `m/N`（刚度倒数），物理子步长记作 $\Delta t$（秒，代码里为 `dt`/`deltaTime`）；约束误差记作 $C$，**累计乘子**记作 $\lambda$（量纲 `kg·m`），等效柔顺项记作 $\tilde\alpha=\alpha/\Delta t^2$。乘子在同一时间步的迭代之间保留、在每个时间步开始时清零，这条规则贯穿后面所有片段。

把一个时间步拆开看，会依次碰到五个必须交代清楚的点：

1. **柔顺度怎么进入约束方程**：$\tilde\alpha=\alpha/\Delta t^2$ 为什么能抵消时间步的影响？
2. **分母为什么要加两个逆质量**：修正量按什么比例分给两端，质心会不会被内部约束推走？
3. **乘子为什么要跨迭代累计**：每轮清零会发生什么，量纲上又如何自洽？
4. **单侧接触的乘子为什么只能非负**：挡板推回来的力从哪来，什么时候该主动放手？
5. **一个完整时间步的次序**：预测、约束迭代、速度重建三步各自该做什么，别放错位置。

## 布料与 XPBD

### 质点与布料约束

布料可以用质点和边约束表示。Verlet 或半隐式欧拉负责预测位置，约束求解负责恢复边长、弯曲和体积。PBD 直接修正位置，稳定且易控制。XPBD 为约束增加柔顺度，使软硬程度对时间步和迭代次数更稳定。

### 柔顺度与乘子增量

XPBD 的约束增量可按下式计算。

$$
\Delta\lambda=\frac{-C(x)-\tilde{\alpha}\lambda}{\sum_i w_i\lVert\nabla C_i\rVert^2+\tilde{\alpha}},\qquad
\tilde{\alpha}=\alpha/\Delta t^2
$$

C 是约束误差，w 是逆质量，alpha 是柔顺度。固定点权重、碰撞厚度、自碰撞和阻尼决定约束所处的边界条件。渲染网格可以绑定到更低分辨率的物理代理网格，避免直接模拟所有顶点。

下面的 C++ 代码以世界坐标（米）、逆质量（`1/kg`）、碰撞厚度（米）与柔顺度（`m/N`）为输入，实现单侧球体碰撞厚度约束与指数阻尼边界处理。

*计算球形障碍的接触间距与分离法线（C++ 片段）*

```cpp
// @title: 单侧球体接触的间距与法线 | C<0 表示穿透
struct CollisionContact {
    Vec3 center;      // 碰撞球心世界坐标 (m)
    float radius;     // 碰撞体半径 (m)
    float thickness;  // 布料碰撞厚度偏移 (m)
    float compliance; // 接触柔顺度 (m/N)
    float lambda;     // 本步累计乘子 (kg*m)
};

void SolveSphereCollisionXpbd(Vec3& pos, float invMass, CollisionContact& c, float dt) {
    if (invMass <= 0.0f || dt <= 0.0f) return; // 固定质点 (w=0) 保持边界约束
    Vec3 diff = pos - c.center;
    float dist = Length(diff);
    float C = dist - (c.radius + c.thickness); // C < 0 表示穿透
    if (C >= 0.0f && c.lambda <= 0.0f) return;
    Vec3 normal = (dist > 1e-6f) ? (diff / dist) : Vec3{0.0f, 1.0f, 0.0f};
```

用当前间距和法线更新单侧约束。柔顺度按步长平方缩放，累计乘子限制在非负范围内。

*修正接触位置并按时间步施加阻尼（C++ 片段）*

```cpp
// @title: 单侧接触乘子夹紧 + 指数阻尼 | 禁止产生向内拉力
    float alphaTilde = c.compliance / (dt * dt);
    float denom = invMass + alphaTilde;
    if (denom <= 0.0f) return;
    float dLambda = (-C - alphaTilde * c.lambda) / denom;
    float nextLambda = std::max(0.0f, c.lambda + dLambda); // 单侧接触禁止产生向内拉力
    dLambda = nextLambda - c.lambda;
    c.lambda = nextLambda;
    pos += normal * (invMass * dLambda);
}

void ApplyLinearDamping(Vec3& vel, float invMass, float dampingRate, float dt) {
    if (invMass > 0.0f && dampingRate > 0.0f && dt > 0.0f)
        vel *= std::exp(-dampingRate * dt);
}
```

## XPBD 距离约束

两个粒子的位置为 `x0`、`x1`，逆质量为 `w0`、`w1`。`compliance` 控制柔软度，`lambda` 在同一时间步的迭代间保留。

*按逆质量分配距离约束的位置修正（C++ 片段）*

```cpp
// @title: 距离约束乘子增量 | 逆质量按比例分担位置修正
Vec3 d = x1 - x0;
float length = Length(d);
if (length <= 1e-6f) return; // 方向未定义：本片段跳过并由宿主记录退化约束
Vec3 n = d / length;
float C = length - restLength;
float alpha = compliance / (deltaTime * deltaTime);
if (w0 + w1 + alpha <= 0.0f) return;
float deltaLambda = (-C - alpha * lambda) / (w0 + w1 + alpha);
lambda += deltaLambda;
x0 -= w0 * deltaLambda * n;
x1 += w1 * deltaLambda * n;
```

运行这段约束求值代码前，确认时间步为正、柔顺度 `compliance` 非负。固定粒子的逆质量为 0，若两个粒子都固定且柔顺度为零，分母也为零，应直接返回。粒子重合时选稳定方向或跳过本次求解。

时间步减半，绳长误差也该相同吗？XPBD 用 `compliance / dt²` 缩放柔顺度，让不同步长沿用同一组材料参数。动态绳长还受有限步长下的惯性、迭代次数和约束顺序影响。

先用下方孤立的静态约束核对乘子清零时机和单位。再运行动态多约束系统，在相同物理时刻比较形变、速度和约束误差。

### 分母为什么要加两个逆质量

先把端点间方向 $n$ 固定在本轮开始的方向。若乘子增加 $\Delta\lambda$，左端沿 $-n$ 移动 $w_0\Delta\lambda$，右端沿 $n$ 移动 $w_1\Delta\lambda$。两者相减再投到 $n$ 上，边长的变化为 $(w_0+w_1)\Delta\lambda$。只要端点没有交叉，孤立直边上这一步就是精确的。

柔性约束希望修正后的误差与乘子满足 $C_{\rm new}+\tilde\alpha\lambda_{\rm new}=0$。将边长变化和新乘子都代进去，得到

$$
C+(w_0+w_1)\Delta\lambda+\tilde\alpha(\lambda+\Delta\lambda)=0.
$$

把含增量的项移到一起，就得到代码中 `deltaLambda` 的分母。方向相反的两份位移还能检查质心是否被内部约束推走。

```text
质量             1 kg                   2 kg
初始位置         0 ──────────────────── 1.3 m
硬约束修正        → 0.2 m          0.1 m ←
最终位置           0.2 ────────────── 1.2 m
```

把原长设为 1 m，柔顺度取零。[一维求解函数](../examples/revision_16_21/reference.py) 得到 `dl=−0.3/(1+0.5)=−0.2`。质量较轻的端点移动两倍距离。初末质量加权位置和都为 2.6 kg·m。若给两端各分 0.15 m，边长也能恢复，质心却从约 0.867 m 移到 0.817 m。只检查边长会漏掉这 5 cm 的漂移。

## 乘子的量纲与完整时间步

### 距离约束的单位

回到开头那条边。若活动端质量为 1 kg，时间步为 0.01 s，柔顺度为 0.0001 m/N，则柔顺度除以步长平方得到 1 kg⁻¹。乘子从零开始，第一次增量为 `−1/(1+1) = −0.5`，活动端收回 0.5 m。第二次的分子为 `−0.5 − 1 × (−0.5) = 0`。只要没有其他约束移动端点，这一轮就会保留剩余伸长。

对长度约束 $C=|x_1-x_0|-L$，位置使用米，逆质量使用千克的倒数，柔顺度 $\alpha$ 使用米/牛顿。于是 $\alpha/\Delta t^2$ 与逆质量具有相同量纲，累计乘子 $\lambda$ 的量纲为千克·米，$\lambda/\Delta t^2$ 才对应约束力尺度。把“刚度滑杆”直接填进柔顺度字段会颠倒软硬关系。

| 符号或参数 | 物理量纲 (SI) | 在求解中的职责 | 典型误配与边界 |
| --- | --- | --- | --- |
| 位置误差 `C` | `m` | 衡量当前长度与静止长度偏差 | 两点重合时梯度未定义，须跳过或指定稳定方向 |
| 逆质量 `w` | `1 / kg` | 按质量反比分配两端位置修正量 | 固定端取 `w = 0`。双端固定且零柔顺度须防零分母 |
| 柔顺度 `alpha` | `m / N` | 表征材料柔软度（刚度倒数），减轻时间步和迭代次数对软硬的影响 | 直接把刚度滑杆值填入该字段会颠倒软硬关系 |
| 等效柔顺项 `alpha / dt^2` | `1 / kg` | 与逆质量 `w` 保持同量纲，进入乘子增量分母 | 依赖正时间步。有限步长惯性仍影响动态伸长 |
| 累计乘子 `lambda` | `kg·m` | 单步内跨迭代累计，维持软约束的弹性平衡 | 每步初清零、迭代内保留。`lambda / dt^2` 对应约束力尺度 |

**把第二个约束加回来。** 沿用这根边，固定端放在原点，活动端只能沿正 X 轴运动。第一次收回后，活动端停在 1.5 m。现在让一块挡板要求它留在 `x≥1.7 m` 的一侧。先解边长，再解硬接触，挡板就把活动端推回 1.7 m。

第二轮开始，伸长 0.7 m，边长乘子仍是 −0.5。增量为 `(-0.7+0.5)/2=−0.1`，活动端先到 1.6 m，再被挡板推回 1.7 m。第三轮开始，伸长仍为 0.7 m，乘子已经变成 −0.6，增量缩到 −0.05。只看每轮最后的位置，会以为迭代没有起作用。把接触前的位置也记下来，就能看到每次需要推回的距离在减半。

把挡板移到 1.2 m，从头再做一次。第一轮边长求解后活动端在 1.5 m，已经满足接触条件，挡板不会把它吸回去。[[09_动画系统/角色布料|袖口碰到手背]] 时也有这两种约束。布边拉长后会往回收，手背只能把靠得太近的布推开。

### 单步预测与速度重建

一个时间步先用外力预测位置，保存旧位置，把每条约束的乘子清零。迭代时按上式累计乘子并更新位置，结束后用 `(newPosition-oldPosition)/dt` 重建速度。乘子若每轮清零，软约束的弹性项无法累积。跨步直接保留又属于另一套热启动策略，需要相应缩放与分析。

沿回到误差计算的箭头看，迭代只更新位置和乘子。清零乘子发生在时间步开始时，速度则在迭代结束后重建。

```mermaid
flowchart LR
    P1["外力预测位置\nxPred = x + dt*v + dt^2*w*f"] --> P2["保存旧位置 xOld\n每条约束清零 lambda = 0"]
    P2 --> P3["计算误差 C 与梯度\n等效柔顺项 alpha / dt^2"]
    P3 --> P4["更新累计乘子与粒子位置\nlambda += dLambda, x += w*dLambda*gradC"]
    P4 --> P5{"达到本步迭代次数?"}
    P5 -->|"继续下轮迭代"| P3
    P5 -->|"迭代完成"| P6["重建步末速度\nv = (xNew - xOld) / dt"]
```

*一个时间步内预测位置、累计距离约束乘子并由最终位置重建速度。*

取一端固定、另一端质量1千克，长度由2米拉回静止长度1米，步长0.1秒。零柔顺度给出乘子增量-1，活动端回到1米。柔顺度0.01米/牛顿时分母为2，活动端只回到1.5米。同一步再迭代，误差项与累计乘子项平衡，位置保持1.5米。这个例子说明柔软来自约束方程，有限迭代的多约束收敛仍是另一项误差。

以下参考实现以 SI 单位（米、千克、秒、米/牛顿）组织完整的 XPBD 步进流程，涵盖外力预测、步初乘子清零、多轮约束求解与步末速度重建。

*定义粒子与距离约束并检查步长（C++ 片段）*

```cpp
// @title: XPBD 数据结构与步长守卫 | 位置(m)、逆质量(1/kg)、柔顺度(m/N)
struct XpbdParticle {
    Vec3 pos, prevPos, vel; // 世界位置 (m) 与速度 (m/s)
    float invMass;          // 逆质量 (1/kg)，固定端取 0
};

struct DistanceConstraint {
    int i0, i1;
    float restLength, compliance, lambda; // 静止长度 (m)、柔顺度 (m/N)、累计乘子 (kg*m)
};

void StepXpbdCloth(XpbdParticle* pts, int numPts, DistanceConstraint* cons,
                   int numCons, Vec3 gravity, float dt, int iterations)
{
    if (dt <= 0.0f) return;
```

步长有效后保存旧位置，预测受力后的新位置。每步开始清零一次乘子，后续迭代共用它的累计值。

*迭代修正粒子位置并重建步末速度（C++ 片段）*

```cpp
// @title: 时间步主循环 | 步初清零乘子、迭代内保留、步末重建速度
    for (int i = 0; i < numPts; ++i) {
        pts[i].prevPos = pts[i].pos;
        if (pts[i].invMass > 0.0f) {
            pts[i].vel += gravity * dt;
            pts[i].pos += pts[i].vel * dt;
        }
    }
    for (int c = 0; c < numCons; ++c) cons[c].lambda = 0.0f; // 步初清零，迭代内保留
    for (int it = 0; it < iterations; ++it)
        for (int c = 0; c < numCons; ++c) SolveDistanceConstraint(pts, cons[c], dt);

    float invDt = 1.0f / dt;
    for (int i = 0; i < numPts; ++i)
        if (pts[i].invMass > 0.0f)
            pts[i].vel = (pts[i].pos - pts[i].prevPos) * invDt;
}
```

## 验证方法

同一物理时长用不同正时间步比较伸长误差，检查每步lambda清零与迭代内保留。固定双端、重合点与零柔顺度要处理零分母，不能用epsilon隐藏非法配置。角色代理映射见角色布料。

距离约束实验检查固定端、柔顺度与同一步乘子累计，重合输入在Python实验中明确拒绝。C++片段采用跳过策略。完整布料碰撞与引擎求解尚未运行。

在 Python 3.11 下运行 `python 知识库/examples/revision_16_21/test_reference.py`，可对照[模型](../examples/revision_16_21/reference.py)与[测试输入](../examples/revision_16_21/test_reference.py)复算。

## 相关主题

**试一试**　拉伸约束刚把布料拉回去，碰撞求解又把它推向挡板外。连续两轮结束时位置相同，能判断拉伸约束无效吗？

> [!question]- 展开看推理
> 比较碰撞修正前的位置和累计乘子。挡板限制了最终位置，约束施加的修正仍可能逐轮变化。

[[00_知识库说明/知识地图#碰撞、约束与破坏|返回专题，选择其他读法]]

布料如何固定到骨骼、处理角色碰撞见 [[09_动画系统/角色布料|角色布料]]。若布料和刚体共享模拟时间，[[18_游戏物理与模拟/刚体物理求解|刚体物理求解]] 说明每帧怎样安排子步。

## 参考资料

- [XPBD原论文](https://mmacklin.com/xpbd.pdf)，第4节公式17、18与Algorithm 1说明位置更新、累计乘子及时间步流程。
- [Macklin 等：XPBD: Position-Based Simulation of Compliant Constrained Dynamics (MIG 2016)](https://matthias-research.github.io/pages/publications/XPBD.pdf)，柔顺度与时间步缩放的完整推导。
- Kenny-hoho，[PBD 与 XPBD](https://zhuanlan.zhihu.com/p/531481298)：从 PBD 到 XPBD 的动机与公式推导。
- Kenny-hoho，[Extended Position Based Dynamics（XPBD）解读](https://zhuanlan.zhihu.com/p/542645234)：乘子与等效柔顺项的工程解读。
