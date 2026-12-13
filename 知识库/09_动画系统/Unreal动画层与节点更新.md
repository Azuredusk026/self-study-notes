# Unreal动画层与节点更新

为每套武器复制动画蓝图会让状态机维护成倍膨胀。Lyra 用动画层接口将主状态组织、层求值实现与装备动作配置解耦，使共享移动规则与武器差异各自独立演化。

## 图层接口与资产配置

### 职责分层与切层边界

主动画蓝图组织Locomotion状态、瞄准和骨骼控制，接口描述可替换的姿态入口。层实现蓝图提供各状态的算法，装备相关类配置相应动作和参数；运行时通过Linked Anim Layers关联。接口输出局部姿态，与任意游戏事件传递解耦。

以下职责模型展示从主状态机输入到装备层姿态输出的四级调用关系（API 中立示意，具体类继承与共享变量按所用 Lyra 版本核对）：

```text
// @title: 主动画蓝图、层接口与装备配置的职责分层 | 职责模型示意
主动画蓝图：移动状态与层调用
  → 动画层接口：约定输入及姿态输出
  → 层实现：起步、循环、停止、瞄准的求值逻辑
  → 装备配置：片段、曲线与修正参数
```

这种职责模型下，具体类继承与共享变量仍需按所用Lyra版本核对。更换装备时还要决定旧层是否淡出、当前时间是否保留、事件由哪一层发出。单纯链接新类并不能保证接触和根运动连续。

## 更新数据与姿态求值

### 跨线程快照与求值流

动画需要速度、加速度、朝向和移动模式，但游戏对象可能在另一线程更新。将工作线程函数标成Thread Safe不会自动保护任意对象读取。Property Access和动画代理提供受控的数据传递，复制时机与更新阶段仍需确认。

例如在 60 FPS（单帧 16.7 ms）下，第 42 帧武器 ID 已切换为 `Rifle_B`，若速度字段仍误读第 41 帧的 `0 m/s` 而角色本帧实际已加速到 `2.4 m/s`，动画求值就会将新武器姿态叠加到静止状态，造成起步延迟一帧。

下方流程图对比了主线程快照采集、工作线程节点更新与局部姿态求值的同步顺序，请重点观察 `Publish(snapshot)` 作为只读数据边界的作用。

```mermaid
flowchart LR
    Game["主线程游戏逻辑\n速度 / 移动模式 / 武器 ID"] -->|"帧边界采集"| Snap["发布只读帧快照\nframe 与状态同源"]
    Snap -->|"工作线程读取"| Update["动画节点更新\nOn Become Relevant / On Update"]
    Update -->|"计算时间与权重"| Layer["Linked Anim Layer 调度\nSequence Evaluator / Player"]
    Layer -->|"采样合成"| Eval["Evaluate 局部姿态输出\n交由混合与根运动消费"]
```
*Fig. 01 · 流程图：主线程发布同源只读快照后，工作线程依次执行节点时间更新、层调度与局部姿态求值。*

一个安全的工程模型先在规定边界采集只读快照，动画更新只消费该帧快照。以下 API 中立伪代码以帧号 `animationFrame`、移动速度（m/s）、移动模式与装备 ID 为只读快照输入，输出局部骨骼姿态（字段必须来自一致的更新阶段，用于说明同步契约，按目标引擎版本核对调度接口）：

```text
// @title: 跨线程只读快照采集与动画更新求值时序 | API 中立伪代码
GatherOnGameThread:
    snapshot.frame = animationFrame
    snapshot.velocity = movement.velocity
    snapshot.mode = movement.mode
    snapshot.weapon = equippedWeaponAnimationId
    Publish(snapshot)

UpdateAnimation:
    input = ReadPublishedSnapshot()
    updateStateAndNodeTime(input)

EvaluateAnimation:
    sampleAndComposeLocalPose()
```

若装备ID来自本帧、速度来自前帧，查询就组合了不同时间的数据。线程安全只回答是否存在非法并发访问，快照一致性回答这些值能否共同解释同一个状态。

### 节点函数的职责

官方Lyra文档区分On Initial Update、On Become Relevant和On Update：首次更新初始化、成为相关时处理进入状态、每次更新推进节点。以停步状态重入为例，设停步动画时长为 0.8 s、第 10 帧由 `On Become Relevant` 按剩余距离选定 0.32 s 作为入口时间，则后续第 11、12 帧的 `On Update` 在 60 FPS 下应依次从 0.32 s 向前推进约 0.0167 s；若误在 `On Update` 中每帧把显式时间重置为 0，角色停步动作会卡死在首帧。

Sequence Player按时间和播放率推进，Sequence Evaluator按显式时间求值。距离匹配常需要控制求值时间；通知、根运动和teleport-to-time选项的行为按目标节点与版本核对。更新计算权重和时间，求值产生局部姿态，两者保持职责分离，不会混成同一个“播放回调”。

## 版本、设置与调试

2026-11-09核读Epic动态文档，其页面标识为UE5.8；来源博客为2023年Lyra实践，不能当成相同源码版本。复现锁定引擎提交、Lyra样例版本和Animation Locomotion Library插件，再核对资产路径、函数和Property Access调用时机。

记录当前相关状态、层实例、装备配置、显式时间、播放率、输入快照帧和根运动消费者。切武器后姿态错误时先检查关联类和资产配置，脚滑时先定位位移与时间差，再视情况调整混合权重。

## 验证方法

保持同一角色与移动输入，切换两套装备，确认共享状态规则一致、资产和瞄准层改变。再测试状态退出后重新进入、同帧换武器与急停、工作线程更新开关和传送。

本轮核读官方文档与来源全文，未加载Lyra项目，也未编译蓝图。测试时分别登记编译、运行、线程数据与观感；本文伪代码只给交接规则。

## 相关主题

- [[09_动画系统/Distance Matching]]
- [[09_动画系统/动画姿态混合]]
- [[23_引擎运行系统/任务系统]]
- [[23_引擎运行系统/Unreal对象生命周期]]

## 参考资料

- Epic Games，[Animation in Lyra](https://dev.epicgames.com/documentation/en-us/unreal-engine/animation-in-lyra-sample-game-in-unreal-engine)，Linked Layers、Property Access与节点函数，2026-11-09核读。
- Kenny-hoho，[Lyra动画系统-框架](https://kenny-hoho.github.io/2023/12/20/Lyra动画系统复现-框架/)，按职责图追踪蓝图的写法与历史实现线索。
- Kenny-hoho，[Lyra动画系统-Locomotion](https://kenny-hoho.github.io/2023/12/23/Lyra动画系统复现-Locomotion/)，显式时间与距离控制线索。
