# Unreal动画层与节点更新

*[[00_知识库说明/知识地图#动作过渡与接触|动作过渡与接触专题]]　·　入门读 [[09_动画系统/动画姿态混合|动画姿态混合]]*

换上步枪，走路的规则没变，持枪姿势变了。若为每把武器复制一整张动画蓝图，改一次起步就得逐张同步。Lyra 把共用的状态转换留在主动画蓝图里，武器通过动画层提供对应姿态。

## 换武器时哪些节点应该保留

主动画蓝图组织Locomotion状态、瞄准和骨骼控制，接口描述可替换的姿态入口。层实现蓝图提供各状态的算法，装备相关类配置相应动作和参数；运行时通过Linked Anim Layers关联。接口输出局部姿态，与任意游戏事件传递解耦。

以一次持枪移动为例，从主状态机往下找决定动画资产的那一层。

*主动画蓝图、层接口与装备配置的职责分层*

```text
主动画蓝图：移动状态与层调用
  → 动画层接口：约定输入及姿态输出
  → 层实现：起步、循环、停止、瞄准的求值逻辑
  → 装备配置：片段、曲线与修正参数
```

切换装备时，先决定下肢是否延续当前步态，再决定上肢如何过渡。旧层还在淡出时，脚步通知只让选定的层发出一次。若旧层和新层都能提供根运动，同一时刻也只应用一次位移。

## 装备已经换了，为什么角色晚一帧才起步

动画需要速度、加速度、朝向和移动模式，但游戏对象可能在另一线程更新。将工作线程函数标成Thread Safe不会自动保护任意对象读取。Property Access和动画代理提供受控的数据传递，复制时机与更新阶段仍需确认。

例如在 60 FPS（单帧 16.7 ms）下，第 42 帧武器 ID 已切换为 `Rifle_B`，若速度字段仍误读第 41 帧的 `0 m/s` 而角色本帧实际已加速到 `2.4 m/s`，动画求值就会将新武器姿态叠加到静止状态，造成起步延迟一帧。

在游戏线程记录采集时刻，在动画更新时记录读到的帧号。若两个值来自不同帧，先查复制时机。

```mermaid
flowchart LR
    Game["主线程游戏逻辑\n速度 / 移动模式 / 武器 ID"] -->|"帧边界采集"| Snap["发布只读帧快照\nframe 与状态同源"]
    Snap -->|"工作线程读取"| Update["动画节点更新\nOn Become Relevant / On Update"]
    Update -->|"计算时间与权重"| Layer["Linked Anim Layer 调度\nSequence Evaluator / Player"]
    Layer -->|"采样合成"| Eval["Evaluate 局部姿态输出\n交由混合与根运动消费"]
```
*图 1 · 先发布同一时刻的输入，更新决定时间和权重，求值才生成姿态。*

下面用 `animationFrame` 标识一次发布。工作线程只读取已经发布的速度、移动模式和装备，具体复制点取决于项目的调度设置。

*跨线程只读快照采集与动画更新求值时序（与具体 API 无关的伪代码）*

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

### 进入停步状态时只选一次起始时间

首次初始化用 `On Initial Update`。节点重新参与混合时，`On Become Relevant` 可按剩余距离选择停步入口。随后由 `On Update` 推进时间。

假设停步片段长 0.8 s，第 10 帧选中 0.32 s。若以 60 FPS、正常速率继续播，第 11、12 帧应约为 0.3367 和 0.3533 s。若一直停在 0.32 s，查入口逻辑是否被每帧重做。若第二次停步沿用第一次的末尾，查重新进入时是否重选了入口。

`Sequence Player` 按播放率推进，`Sequence Evaluator` 读显式时间。用 [[09_动画系统/Distance Matching|Distance Matching]] 直接指定时间时，要观察跳转是否跨过通知和根运动提取区间，尤其留意 `Teleport to Explicit Time` 设置。

## 对照蓝图和运行中的节点

2023 年的 Lyra 示例和 UE 5.8 文档使用的版本不同。找不到同名节点时，先确认项目的引擎与 Lyra 版本、Animation Locomotion Library 插件，再沿层接口找关联资产和 Property Access 复制点。

记录当前相关状态、层实例、装备配置、显式时间、播放率、输入快照帧和根运动消费者。切武器后姿态错误时先检查关联类和资产配置，脚滑时先定位位移与时间差，再视情况调整混合权重。

## 重放一次换枪急停

保持同一角色与移动输入，切换两套装备，确认共享状态规则一致、资产和瞄准层改变。再测试状态退出后重新进入、同帧换武器与急停、工作线程更新开关和传送。

让角色在同一路段先急停后换枪，再把两次操作放到同一帧。只有同时操作才出错时，逐帧对比装备 ID、层实例、速度采集帧和停步时间。关闭并行更新后若现象消失，继续检查读写时序。

## 相关主题

**试一试**　换枪后走路动画重新起步，哪些状态值得保留？

> [!question]- 展开看推理
> 移动状态和步态相位通常能继续使用。查装备切换时是否把共用状态机也重建了，再看新动画层何时首次更新。

[[00_知识库说明/知识地图#动作过渡与接触|返回专题，选择其他读法]]

- [[09_动画系统/Distance Matching|Distance Matching]]
- [[09_动画系统/动画姿态混合|动画姿态混合]]
- [[23_引擎运行系统/任务系统|任务系统]]
- [[23_引擎运行系统/Unreal对象生命周期|Unreal对象生命周期]]

## 参考资料

- Epic Games，[Animation in Lyra](https://dev.epicgames.com/documentation/en-us/unreal-engine/animation-in-lyra-sample-game-in-unreal-engine)，Linked Layers、Property Access与节点函数。
- Kenny-hoho，[Lyra动画系统-框架](https://kenny-hoho.github.io/2023/12/20/Lyra动画系统复现-框架/)，按职责图追踪蓝图的写法与历史实现。
- Kenny-hoho，[Lyra动画系统-Locomotion](https://kenny-hoho.github.io/2023/12/23/Lyra动画系统复现-Locomotion/)，显式时间与距离控制。
