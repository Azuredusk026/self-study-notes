# Unreal动画层与节点更新

角色换了武器，起步、瞄准和手部修正随之变化，但移动状态机的规则大体相同。若每套武器复制整个动画蓝图，修复一次停步逻辑就要修改多个副本。Lyra用动画层接口分开状态组织、层实现和动作配置，让共享行为与装备差异各有归属。

## 图层接口与资产配置

主动画蓝图组织Locomotion状态、瞄准和骨骼控制，接口描述可替换的姿态入口。层实现蓝图提供各状态的算法，装备相关类配置相应动作和参数；运行时通过Linked Anim Layers关联。接口输出的是姿态，不是任意游戏事件。

```text
主动画蓝图：移动状态与层调用
  → 动画层接口：约定输入及姿态输出
  → 层实现：起步、循环、停止、瞄准的求值逻辑
  → 装备配置：片段、曲线与修正参数
```

这是一种职责模型，具体类继承与共享变量按所用Lyra版本核对。更换装备时还要决定旧层是否淡出、当前时间是否保留、事件由哪一层发出。单纯链接新类并不能保证接触和根运动连续。

## 更新数据与姿态求值

### 游戏状态进入动画的时刻

动画需要速度、加速度、朝向和移动模式，但游戏对象可能在另一线程更新。将工作线程函数标成Thread Safe不会自动保护任意对象读取。Property Access和动画代理提供受控的数据传递，复制时机与更新阶段仍需确认。

一个安全的工程模型先在规定边界采集只读快照，动画更新只消费该帧快照。下面是API中立伪代码，字段必须来自一致的更新阶段；它不表示直接重写Lyra内部调度。

```text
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

官方Lyra文档区分On Initial Update、On Become Relevant和On Update：首次更新初始化、成为相关时处理进入状态、每次更新推进节点。重新进入停止状态时，可以重新选择停止片段，但不能每帧把显式时间重置为零。

Sequence Player按时间和播放率推进，Sequence Evaluator按显式时间求值。距离匹配常需要控制求值时间；通知、根运动和teleport-to-time选项的行为按目标节点与版本核对。更新计算权重和时间，求值产生局部姿态，两者不能混成同一个“播放回调”。

## 版本、设置与调试

2026-11-09核读Epic动态文档，其页面标识为UE5.8；来源博客为2023年Lyra实践，不能当成相同源码版本。复现锁定引擎提交、Lyra样例版本和Animation Locomotion Library插件，再核对资产路径、函数和Property Access调用时机。

记录当前相关状态、层实例、装备配置、显式时间、播放率、输入快照帧和根运动消费者。切武器后姿态错误时先检查关联类和资产配置，脚滑时检查位移与时间，而不是立即修改混合权重。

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
