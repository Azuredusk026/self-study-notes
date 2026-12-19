# Ragdoll

*[[00_知识库说明/知识地图#碰撞、约束与破坏|碰撞、约束与破坏专题]]　·　入门读 [[18_游戏物理与模拟/刚体物理求解|刚体物理求解]]*

敌人被一击打飞时，动画系统只能播放一段预设的倒地动作；想要他被撞得歪歪斜斜、顺着楼梯滚下去、再自己爬起来，就得把整个人交给**布娃娃**（Ragdoll）物理。实际做起来最容易出的两种洋相，一种是角色刚切到物理就整只弹回绑定姿态，髋骨还飞在几步之外；另一种是倒地的身体总算稳住了，播起身动画时却突然瞬移到别处。两处穿帮出自同一个根因：骨骼原点长在关节上，物理刚体却按质心求解。**刚体质心**（center of mass）与骨骼原点的固定偏移只要漏掉一次，演出上就表现为肢体跟着骨头乱跳。

全文统一约定：世界空间记作 W，骨骼空间记作 B，刚体局部空间记作 C，$T_{XY}$ 表示把 Y 空间的坐标换到 X 空间的刚体变换；所有变换只含旋转与平移，骨骼缩放必须先烘焙进刚体几何或单独处理。旋转用单位四元数，平移单位为米，角速度单位为弧度每秒，力矩单位为牛顿米，时间单位为秒。关节的两个局部参考系沿用 PhysX 双局部锚点约定，关节驱动刚度 `kp` 与阻尼 `kd` 分别以牛顿米每弧度和牛顿米秒每弧度计量。

沿着一次完整的“动画 → 布娃娃 → 起身”跑一遍，会依次需要解决五个问题：

1. **骨骼和刚体怎么对上号**：质心偏移 $T_{BC}$ 如何双向换算，回写时为什么还要先减去它以消除偏移。
2. **切进去那一下的惯性从哪来**：质心差分给线速度、四元数短弧给角速度，为什么不能把四个分量相减，传送后为什么会给出天文数字。
3. **倒地的人怎么起身**：角色根该放在骨盆哪里、竖直胶囊只保留 yaw 是哪来的、起身资产的首帧骨盆偏移怎么扣。
4. **纯表现混合和关节驱动怎么选**：前者不保证混合骨架满足动态关节，后者要提交等大反向角冲量才能守住角动量。
5. **控制权怎么唯一**：动画、动态刚体、胶囊三者谁在挡路，平稳判定和落点复检在什么条件下才允许切换。

## 骨骼与刚体的对应

### 骨骼原点与质心偏移

骨骼原点常在关节，刚体质心则在肢体中间。记W为世界空间、B为骨骼空间、C为刚体局部空间，$T_{XY}$将Y空间的坐标变到X空间。这里的变换只含旋转和平移，骨骼缩放须先烘焙到刚体几何或单独处理。离线保存刚体在骨骼中的固定变换 $T_{BC}$，采用列向量时，当前刚体世界变换为 $T_{WC}=T_{WB}T_{BC}$。回写动画时用 $T_{WB}=T_{WC}T_{BC}^{-1}$ 恢复骨骼世界变换，再相对父骨骼求局部变换。忽略这个偏移会让碰撞体与皮肤错位。

### 关节锚点与局部坐标

关节的两个局部锚点分别属于相邻刚体。约束比较它们变到世界空间后的位置和轴向。肘关节只开放合理自由度，角度范围使用引擎规定单位。相邻碰撞体若在初始姿态互相穿透，接触与关节会给出冲突修正，因此先检查资产几何与碰撞过滤，再增加迭代次数。

以下参考实现以无缩放刚体变换（平移单位为米，旋转为单位四元数）完成骨骼世界姿态与刚体质心姿态之间的双向映射。

*组合刚体变换并求逆（C++ 片段）*

```cpp
// @title: 刚体变换的复合与求逆 | 单位四元数 + 米制平移
struct RigidTransform {
    Quat rotation;    // 单位四元数
    Vec3 translation; // 空间平移 (m)
};

RigidTransform Combine(const RigidTransform& a, const RigidTransform& b) {
    return { Normalize(a.rotation * b.rotation),
             a.translation + Rotate(a.rotation, b.translation) };
}

RigidTransform InvertRigid(const RigidTransform& t) {
    Quat invR = Conjugate(t.rotation);
    return { invR, Rotate(invR, -t.translation) };
}
```

已知骨骼世界姿态和质心的固定偏移，就能求出刚体在世界中的姿态。回写时先消除偏移，再相对父骨骼求局部变换。

*在动画骨骼和物理刚体之间转换姿态（C++ 片段）*

```cpp
// @title: 骨骼姿态与刚体质心姿态双向映射 | 进出布娃娃都用同一份 T_BC
// 切入布娃娃：由骨骼世界变换 T_WB 与离线偏移 T_BC 计算刚体世界姿态 T_WC
RigidTransform BoneToBodyWorld(const RigidTransform& boneWorld,
                               const RigidTransform& bodyInBone) {
    return Combine(boneWorld, bodyInBone);
}

// 回写动画：由刚体世界姿态 T_WC 还原骨骼局部变换（相对父骨骼世界变换）
RigidTransform BodyToBoneLocal(const RigidTransform& bodyWorld,
                               const RigidTransform& bodyInBone,
                               const RigidTransform& parentBoneWorld) {
    RigidTransform boneWorld = Combine(bodyWorld, InvertRigid(bodyInBone));
    return Combine(InvertRigid(parentBoneWorld), boneWorld);
}
```

## 继承线速度与角速度

姿态对上号以后，下一个穿帮出现在第一帧：手肘还在往前伸，切成物理却被清零了速度，肢体像被钉子钉住一样突然停住。惯性必须从最近两帧动画里推出来。

### 质心差分与旋转增量

使用最近两个正时间间隔采样的刚体质心位置，线速度为 $(p_1-p_0)/\Delta t$。旋转用归一化四元数计算世界空间增量 $q_d=q_1q_0^{-1}$，将其符号调整到标量部分非负，选择短弧。

令增量四元数为 $(w,\mathbf{v})$，角度 $\theta=2\operatorname{atan2}(|\mathbf{v}|,w)$，角速度为 $\boldsymbol\omega=\theta\mathbf{v}/(|\mathbf{v}|\Delta t)$，单位弧度/秒。向量部分接近零时取零。这是假定相邻采样间旋转不足半周的短弧估计。快速旋转超过半周时需要更密采样或直接继承动画系统的角速度。直接把四元数四个分量相减除时间，得不到角速度。

*从骨骼姿态计算刚体初速度（伪代码）*

```text
// @title: 从骨骼姿态反推刚体初速度 | 线速度差分 + 四元数短弧角速度
// 线速度取质心位移除以正时间间隔。
bodyPose[i] = boneWorld[i] * bodyInBone[i]
// 相对旋转使用单位四元数。
linearVelocity[i] = (bodyCenterNow[i]-bodyCenterBefore[i]) / dt
delta = normalize(rotationNow[i] * inverse(rotationBefore[i]))
// 调整符号以选取短弧。
if delta.w < 0: delta = -delta
// 角度用弧度，时间用秒。
angularVelocity[i] = axis(delta) * shortAngle(delta) / dt
enable dynamics after every body and joint has been initialized
```

### 传送后的速度重置

这是世界空间机制伪代码。`axis`与`shortAngle`按上面的公式求值。若角色刚传送，有限差分会给出极大速度，切换记录必须区分连续动画与离散传送。还要约束最大继承速度，并保存限幅原因。

把开头的数字代进去可以看清为什么不能只更新姿态。前臂质心沿同一方向在 0.02 秒内移动 0.04 m，平均速度为 2 m/s；若只把姿态复制给刚体、速度清零，下一步就丢掉了这 2 m/s 的惯性，前臂会立刻减速到下坠。传送那一帧两帧距离可能跨过整个关卡，差分算出几百米每秒的速度，必须在同一处做限幅并记录原因，否则角色落地时会炸成一团。

## 恢复动画

倒地结束以后，控制权要还回动画系统。这一步的穿帮通常不是“动得不对”，而是“动之前先跳了一下”——根节点与骨盆没对齐。

### 起身动作与角色根的位置

例如起身动画第一帧的骨盆在角色根前方 0.3 m。若把根直接放到倒地骨盆处，播放动画时骨盆就会再向前跳 0.3 m。朝向一致时应先从倒地位置扣掉这段偏移，再检查胶囊能否站在那里。

物理平稳后先根据骨盆朝向选择仰卧或俯卧起身动作，再把角色根放到可站立地面，使起身动画的骨盆与当前物理骨盆接近。保存当前物理姿态，以局部平移插值和四元数插值逐渐过渡到起身动画。

纯表现混合只改变渲染骨骼，物理碰撞体按恢复策略切为运动学或退出。这种方式不保证混合骨架满足动态关节。需要身体在恢复中继续受力时，使用关节驱动追踪动画目标，并限制驱动力矩。两条路径拥有不同的控制权，不能同时让动画直接改动态刚体位置、求解器又计算它的约束。

恢复时先选起身动作首帧根到骨盆的变换`T_RB`。完整刚体根可由`T_WB*inverse(T_RB)`回推，但竖直角色胶囊只保留选定朝向的yaw旋转`R_WR`，不继承倒地骨盆的横滚与俯仰。

起身时角色该朝哪边？起身资产在首帧骨盆局部坐标中保存站立前向 `a_B`。把 `R_WB*a_B` 投到垂直于 `Up` 的平面，归一化后与 `Up` 一起构造根旋转 `R_WR`。若投影接近零，先用倒地前记录的水平前向，仍无效才用关卡默认朝向。

确定偏航角后，让动画骨盆落在物理骨盆的位置 `p_WB`。动画骨盆相对根的位置为 `p_RB`，因此候选根平移为 `p_WR=p_WB-R_WR*p_RB`。骨盆朝向差保留在捕获姿态中。

最后用胶囊查询把根调到可站立的位置。墙挡住落点时，延迟恢复或改选其他起身姿态。

### 局部姿态与表现插值

根确定后将捕获的每个物理骨骼世界变换变回其父骨骼局部空间，根骨骼则相对这个新根求局部变换。因此权重为零时仍复现原世界姿态，不会随根调整跳动。

纯表现过渡保存物理骨架的局部姿态A，并每帧取起身动作姿态B(t)，用随时间从0到1的权重插值位置、短弧插值旋转。权重为0复现捕获姿态，权重为1交给动画。混合期间碰撞控制权按前述策略保持唯一。关节驱动方案则把B(t)转换成相邻刚体的目标相对旋转，驱动求解由 [[18_游戏物理与模拟/刚体物理求解|刚体物理求解]] 维护，不能将表现插值当作力矩求解。

| 状态或恢复路线 | 碰撞权威表示 | 骨骼姿态数据来源 | 工程约束与切换边界 |
| --- | --- | --- | --- |
| 动画控制态 | 主角色胶囊承担阻挡，肢体刚体运动学同步 | 动画状态机与蒙皮直接输出 | 切入物理前按 `T_WC = T_WB * T_BC` 同步质心与短弧速度 |
| 物理布娃娃态 | 肢体动态刚体与关节权威，主胶囊停用 | 物理求解器回写 `T_WB = T_WC * inv(T_BC)` | 需排除初始碰撞自穿透并对传送差分执行速度限幅 |
| 纯表现混合起身 | 主角色胶囊启用，肢体碰撞退出角色阻挡 | 捕获物理局部姿态与起身动画按权重 0 到 1 插值 | 混合骨骼跳过动态关节约束。受击或挤墙时重建刚体切回物理 |
| 关节力矩驱动起身 | 肢体保持动态刚体权威，主胶囊持续停用 | 动画转关节目标相对旋转，PD 扭矩与接触联合求解 | 力矩饱和时允许跟随滞后，待误差收敛且胶囊复检通过后再切换 |

### 关节目标与驱动力矩

动态恢复需要把动画旋转转换到物理关节坐标。先按骨骼到刚体的固定偏移求每个目标刚体旋转，再乘各自离线保存的关节局部旋转，得到目标关节框架`qA_target`与`qB_target`。目标相对旋转为`qTarget=inverse(qA_target)*qB_target`。当前值同样由物理刚体与关节框架求得`qRel=inverse(qA)*qB`。省略关节局部框架会把正确的动画肘角施加到错误轴上。

关节追赶动画时，先把角度误差和速度误差都表示在 A 关节框架中。对 `qError=qTarget*inverse(qRel)` 选短弧，用前述轴角公式得到旋转误差向量 `e`。相对角速度为 `omegaRel=rotate(inverse(qA),omegaB-omegaA)`。

| 目标运动 | 目标角速度的来源 | 驱动力矩 |
| --- | --- | --- |
| 保持姿态 | 取零 | `tauA=Kp*e-Kd*omegaRel` |
| 跟随动画 | 从连续的目标采样求 `omegaTarget` | `tauA=Kp*e+Kd*(omegaTarget-omegaRel)` |

`Kp` 的单位为牛顿·米/弧度，`Kd` 的单位为牛顿·米·秒/弧度。计算前跳过锁定的自由度，把各开放自由度的目标角夹到资产允许范围。计算后再限制总驱动力矩。

把tauA转到世界后，对B施加正扭矩、A施加相反扭矩，步长dt对应角冲量`tau*dt`。这些冲量与接触、关节位置约束在同一物理步求解，主角色胶囊保持停用。动画只提供目标。若直接给B施加扭矩而遗漏A的反作用，内部起身动作会凭空改变整个人的角动量。目标误差大、力矩已饱和时允许跟随滞后，不能随后把刚体瞬移到动画位置。

在父刚体 A 的局部坐标系中求出单关节的比例阻尼驱动力矩并输出等大反向世界角冲量。四元数均为单位归一化表示，角速度单位为弧度/秒，`kp` 单位为牛顿·米/弧度，`kd` 单位为牛顿·米·秒/弧度。

*计算关节局部坐标系中的短弧旋转误差（C++ 片段）*

```cpp
// @title: 关节驱动力矩输入 | 双局部关节框架 + 短弧误差
struct JointDriveInput {
    Quat qBodyA, qBodyB;             // 当前世界空间刚体旋转
    Quat qLocalJointA, qLocalJointB; // 离线保存的关节局部框架旋转
    Quat qTargetRel;                 // 目标动画转换得到的关节相对旋转
    Vec3 omegaA, omegaB;             // 当前世界空间角速度 (rad/s)
    Vec3 omegaTargetA;               // A 关节框架下的目标相对角速度 (rad/s)
    float kp, kd, maxTorque, dt;     // 刚度、阻尼、最大力矩上限与步长 (s)
};

void ComputeJointDriveImpulse(const JointDriveInput& in,
                              Vec3& outImpulseOnA, Vec3& outImpulseOnB) {
    Quat qA = Normalize(in.qBodyA * in.qLocalJointA);
    Quat qB = Normalize(in.qBodyB * in.qLocalJointB);
    Quat qRel = Conjugate(qA) * qB;
    Quat qErr = Normalize(in.qTargetRel * Conjugate(qRel));
    if (qErr.w < 0.0f) qErr = -qErr; // 统一选取短弧旋转误差
```

由误差四元数求出旋转轴和弧度，再结合相对角速度计算阻尼项。将限幅后的力矩按步长换算成角冲量。

*求解关节驱动力矩并向两刚体施加反向角冲量（C++ 片段）*

```cpp
// @title: 比例阻尼驱动与等大反向角冲量 | 力矩饱和后允许滞后
    float sinHalf = Length(qErr.xyz);
    Vec3 errorVec = (sinHalf > 1e-6f)
        ? (qErr.xyz / sinHalf) * (2.0f * Atan2(sinHalf, qErr.w))
        : Vec3(0.0f, 0.0f, 0.0f);

    Vec3 omegaRelA = Rotate(Conjugate(qA), in.omegaB - in.omegaA);
    Vec3 tauA = in.kp * errorVec + in.kd * (in.omegaTargetA - omegaRelA);
    float tauLen = Length(tauA);
    if (tauLen > in.maxTorque && tauLen > 1e-6f) {
        tauA *= (in.maxTorque / tauLen); // 力矩饱和限幅
    }
    Vec3 worldImpulse = Rotate(qA, tauA) * in.dt;
    outImpulseOnB = worldImpulse;
    outImpulseOnA = -worldImpulse;       // 等大反向作用力矩保持角动量守恒
}
```

驱动权重从零升高时同时缩放刚度和最大力矩，并保留阻尼。刚度很大而物理步过长会造成过冲，使用子步或宿主的隐式驱动求解。连续一段时间骨盆、关节误差和速度都低于阈值后，重新验证主胶囊空间，才在一个写入阶段停用肢体权威碰撞并启用胶囊。空间检查失败就继续由物理驱动维持姿态或回到倒地，避免手臂尚撑在墙上时强行切换。

### 同样的肘部弹簧，换一副护臂后为何摆得更久

把上臂 A 和前臂 B 简化为两个只绕同一固定轴转动的物体，先关掉重力、接触和限位。驱动给 B 力矩 τ，给 A 反向力矩。两者的相对角加速度为 `τ/I_B−(−τ/I_A)`。合并两项，就得到控制相对转动的**等效惯量** `Iₑ=1/(1/I_A+1/I_B)`。这里的惯量都绕测试轴测量。

若 `I_A=0.12`、`I_B=0.06 kg·m²`，则 `Iₑ=0.04 kg·m²`。目标静止且驱动尚未限幅时，误差满足

$$I_e\ddot e+K_d\dot e+K_p e=0.$$

令特征方程的判别式为零，得到临界阻尼 `Kd=2√(Kp Iₑ)`。取 `Kp=16 N·m/rad`，算得 `Kd=1.6 N·m·s/rad`。给前臂加护甲，使它的惯量增到 0.12，等效惯量随之增到 0.06，临界阻尼变成约 1.96。保留旧参数就会出现欠阻尼。

让手肘从相同的小角度误差、零相对角速度开始恢复，记录第一次越过目标的时刻。先用小步长核对这个单轴实验，再放开肩部和地面接触。完整骨链里的约束会改变关节响应，起身时还要记录力矩限幅持续了几步。

## 控制权切换与起身条件

两条起身路线各有各的前置条件：表现插值只等权重走到 1，关节驱动还要等误差收敛和胶囊空间复检通过。把它们放进同一张状态图，才能看清哪些跳转必须留在原地等。

沿两条起身路径查看恢复动画的条件。表现插值检查混合权重，关节驱动还要复查姿态误差和胶囊空间。

```mermaid
stateDiagram-v2
    [*] --> AnimCtrl
    state "动画控制态" as AnimCtrl
    state "物理布娃娃态" as RagdollDyn
    state "平稳与落点检查" as StableGate
    state "纯表现混合起身" as VisualBlend
    state "关节驱动起身" as JointDrive

    AnimCtrl --> RagdollDyn : 同一写入阶段初始化全部刚体并移交控制权
    AnimCtrl --> AnimCtrl : 任一肢体初始化失败保留动画控制
    RagdollDyn --> StableGate : 观察期内骨盆线速度与角速度达标
    StableGate --> RagdollDyn : 胶囊落点被阻或处于侧卧等待区
    StableGate --> VisualBlend : 落点有效进入表现插值路径
    StableGate --> JointDrive : 落点有效进入力矩驱动路径
    VisualBlend --> RagdollDyn : 过渡期受击按显示骨骼重建速度切回
    JointDrive --> RagdollDyn : 空间复检失败回退倒地
    VisualBlend --> AnimCtrl : 权重到达1释放捕获姿态
    JointDrive --> AnimCtrl : 误差收敛且主胶囊复检通过
```

*骨骼控制权在动画、动态刚体和两种起身方式之间转移。*

### 切换时的刚体初始化

从动画进入物理在同一个物理写入阶段提交。先冻结当前动画姿态与前次连续采样，更新所有运动学刚体到相应质心姿态，设置关节锚点、继承速度和碰撞过滤，最后同时启用动态状态并停用主角色胶囊。若某个肢体初始化失败，整次切换保留动画控制。部分骨骼已动态、部分仍由动画直接写入，会让关节连续修正两套目标。

### 平稳判定与落点复查

以骨盆高度和速度判断平稳时，同时要求持续窗口，例如0.5秒内骨盆速度小于0.1米/秒、角速度小于0.2弧度/秒，且没有持续外力事件，再提出恢复候选。阈值是起身策略，不能代替胶囊落点检查。将资产标定的胸部朝外轴变到世界，和Up点积大于0.2选择仰卧，小于−0.2选择俯卧。接近侧卧的中间区保持当前候选并等待，避免连续切换起身动作。

恢复落点确定后先以目标胶囊查询空间，结果有效才开始过渡。纯表现路线将肢体碰撞切为不参与角色阻挡的运动学表示，启用角色胶囊。动画插值只写渲染骨骼。过渡中被推入墙或再次受到打击时，取消起身动作，按当前显示骨骼重建全部刚体姿态和连续速度样本，再统一切回物理。完成过渡后释放捕获姿态，控制权交给动画。失败或取消也必须使肢体与胶囊只有一套权威阻挡表示。

以下机制片段在世界空间中按持续平稳窗（线速度单位为米/秒，角速度单位为弧度/秒，时间单位为秒）判断角色是否已经稳定，并用迟滞区区分仰卧与俯卧。

*按骨盆线速度与角速度累计连续平稳时间（C++ 片段）*

```cpp
// @title: 平稳窗累计 | 持续安静时间达标才允许起身
enum class GetUpPose { Pending, Supine, Prone };

struct RecoveryGateState {
    float stableDuration = 0.0f; // 连续平稳累计时长 (s)
    GetUpPose candidate = GetUpPose::Pending;
};

bool EvaluateRecoveryGate(RecoveryGateState& state, Vec3 pelvisLinVel,
                          Vec3 pelvisAngVel, Vec3 chestWorldForward,
                          Vec3 worldUp, bool hasExternalForce, float dt)
{
    const bool quiet = !hasExternalForce &&
                       Length(pelvisLinVel) < 0.1f &&
                       Length(pelvisAngVel) < 0.2f;
    state.stableDuration = quiet ? (state.stableDuration + dt) : 0.0f;
```

平稳时间达到 0.5 秒后，胸部朝向与向上轴的点积决定起身动作。侧卧时保留等待状态。

*区分仰卧、俯卧和等待姿态（C++ 片段）*

```cpp
// @title: 仰卧俯卧迟滞分区 | 中间侧卧区保留旧候选防抖动
    if (state.stableDuration < 0.5f) return false;

    float upDot = Dot(Normalize(chestWorldForward), worldUp);
    if (upDot > 0.2f) {
        state.candidate = GetUpPose::Supine;
    } else if (upDot < -0.2f) {
        state.candidate = GetUpPose::Prone;
    }
    // 中间侧卧区保留上一候选，避免仰卧与俯卧状态抖动切换
    return state.candidate != GetUpPose::Pending;
}
```

## 验证方法

在跑步、旋转、跳跃和传送后切入，比较切换前后碰撞体位置、质心速度及角速度。切回时检查骨盆、脚底和附着物是否连续。分别关闭相邻自碰撞、修改质量比例与关节限位定位爆炸。性能记录活动刚体数、接触数和约束迭代。

示例沿用 PhysX 关节的两个局部参考系，角度用弧度。接入代码是伪代码，实际混合效果还需用角色资产检查倒地和起身两次切换。

## 相关主题

**试一试**　角色由倒地物理切回起身动画时，为什么会突然跳到别处？

> [!question]- 展开看推理
> 检查角色根节点是否与当前骨盆位置和朝向对齐，再核对选择的起身动作与落地姿态是否一致。

[[00_知识库说明/知识地图#碰撞、约束与破坏|返回专题，选择其他读法]]

姿态本身已错位时，按 [[09_动画系统/骨骼动画与蒙皮|骨骼动画与蒙皮]] 核对骨骼空间。起身位置被障碍挡住时，用 [[18_游戏物理与模拟/Character Controller|Character Controller]] 检查胶囊落点。

## 参考资料

- [PhysX5.4.1 Joints](https://nvidia-omniverse.github.io/PhysX/physx/5.4.1/docs/Joints.html)，Joint Basics与D6 Joint，双局部约束参考系、角度及驱动。
- [Unreal Engine动画系统介绍：蒙太奇、IK、Root Motion与惯性化](https://zhuanlan.zhihu.com/p/719967844)，动画侧的姿态混合与惯性化处理，可与本篇的骨骼到刚体映射对照。
- [骨骼动画：UE的IK解决方案](https://zhuanlan.zhihu.com/p/629787679)，关节链与求解器的工程组织，可与本页的关节驱动路线对照。
