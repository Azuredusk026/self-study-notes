# 游戏AI决策模型

*[[00_知识库说明/知识地图#游戏 AI 如何选择行动|专题与自测 · 游戏 AI 如何选择行动]]*

守卫被打了一枪，屏幕上的目标已经变成撤退，脚下却还在向前冲。这类“说一套做一套”的穿帮在日常调试里非常常见，而它未必是目标选错了，很可能只是**移动器**（locomotion driver）还握在旧动作手里。把一次决策拆开看，会看到三段彼此独立的时序：**感知**（perception）提供事实，**决策**（decision）负责选目标，**执行器**（executor）要先取得资源才能改变世界。三者可以在不同的帧完成，中间还夹着取消回执、资源释放和版本核对，所以它们必须分账管理，不能揉成一个函数。

为了让后面的讨论有同一把尺子，全文统一约定：调度器每轮只读一份**世界快照**（world snapshot），快照里每条事实带一个版本号；动作指令用命令编号（`cmdId`）登记，宿主接纳后分配唯一运行实例号（`instId`）；资源独占性用一个位掩码描述；宿主的串行阶段是唯一能改变账本的地方，保存与读档以快照序号、上轮目标、执行中的动作和移动器归属为最小持久化单位。

顺着守卫从受伤到转身的顺序，会撞上五个具体失控：

1. **同一个目标反复横跳**：两条得分曲线边界相同，生命值在临界附近抖动时守卫看上去在来回踱步，为什么需要滞回。
2. **撤退目标对了，脚步还在往前**：命令已经下过、实例还在制动，如何知道谁还占着移动器。
3. **一边移动一边开火被无故阻塞**：先占武器再等移动器会把只用到武器的动作整条堵死，资源位掩码该怎么比对。
4. **规划结果回来时世界已经变了**：规划器按开门时的快照算好路线，返回时门关了，计划凭什么还不能执行。
5. **赢了目标却输了条件**：移动报告成功后又被推离掩体，撤退的前提已经不成立，这一步该保持、重规划还是退出模式。

## 一个守卫需要几种决策模型

巡逻路线固定，发现敌人就追击，丢失目标就返回。用状态机保存当前模式和转换条件，已经能解释这种行为。追击中还要依次接近、瞄准、攻击，每步都可能等几帧，此时可以让行为树保存正在执行的步骤。两种模型可以单独使用，也可以让树只负责一个模式内部的动作。

让守卫站在一堵矮墙旁，敌人始终可见。先给他一条能手算的规则。生命值满分 100，追击得分等于剩余生命值，撤退得分等于损失的生命值。把生命值依次改成 70、49、51、48。每轮都选高分，纸上会得到追击、撤退、追击、撤退。守卫每次都按规则选对了，站在墙边看却像在来回踱步。

保留同样四次观察，给当前动作一点优先权。只有新目标比当前目标高出至少 10 分才切换。生命值为 49 时，撤退只领先 2 分，守卫继续追击。后两轮也不会切换。再把生命值降到 40，撤退以 60 比 40 胜出。这样就能单独试出切换条件对行为的影响。若当前动作已无法继续，例如追击目标已离场，就先排除它，分差再小也不用等。

### 从两条得分曲线算出何时转身

继续用生命值 $h$ 和前面的 10 分差距。追击中要改成撤退，需要 $(100-h)-h\ge10$，解得 $h\le45$。撤退中要改回追击，需要 $h-(100-h)\ge10$，解得 $h\ge55$。两条界线之间，当前模式参与了下一次决策。这种依赖来路的切换称为**滞回**。

```text
生命值     0 ───── 45 ───── 50 ───── 55 ───── 100
从追击来           ← 转撤退
从撤退来                              转追击 →
```

在两个动作都可用的前提下，把同一次受伤拆成几步，观察目标变化。Python 里只保留一项历史，表示上轮选择的目标。

```python
# @title: 滞回切换与目标回放 | 一项历史决定下一次转身
def choose(current, hp):
    if current == '追击' and hp <= 45:
        return '撤退'
    if current == '撤退' and hp >= 55:
        return '追击'
    return current

mode, trace = '追击', []
for hp in (50, 45, 50, 55):
    mode = choose(mode, hp)
    trace.append(mode)
assert trace == ['追击', '撤退', '撤退', '追击']
```

在第二个 50 处存档，只保存生命值，读档时默认追击，就会重现一次不该发生的转身。要重放目标选择需保存上轮目标，要重放脚步还得保存执行中的动作与移动器归属。若目标已切到撤退而脚步仍向前，沿[[20_游戏AI/决策输入与动作交接|动作交接]]查取消回执，继续增大分差只会让下一次决定来得更晚。

**撤退得分最高，下一步该往哪里走？**

先在纸上写下撤退完成的两个条件，守卫在掩体后，弹匣里有弹药。再写两张动作卡。一张能把守卫送到补给点并装满弹匣，另一张能把他送到掩体。假设补给点在掩体外。空弹匣时先躲再补，最后人又离开了掩体。先补再躲，两项才同时成立。把弹匣改成已满，直接去掩体就够了。

这几步顺序固定时，用[[20_游戏AI/状态机与行为树|状态机与行为树]]就能写清楚。若弹药还可以由队友送来，掩体也有几处可选，可以按[[20_游戏AI/效用评分与目标规划|效用评分与目标规划]]里的 GOAP 搜索能满足条件的动作顺序，或用 HTN 把已有战术分解成步骤。选定掩体后，绕过墙角走到那里交给[[20_游戏AI/游戏AI导航|游戏 AI 导航]]。下面把几种做法放在一起，观察守卫改变主意后，原先那条追击命令还会影响他多久。

## 从受伤到撤退

下面让状态机管理模式，让行为树执行规划器给出的步骤。调度器每轮只读一份世界快照，宿主负责接纳动作、改变位置和报告结果。沿图看两条返回路径。补给点失效可以保留撤退目标重新找路，撤退本身已不可行时才需要重新选模式。

```mermaid
flowchart TD
    Snap["只读黑板快照\n(决策输入与动作交接)"] --> Util["目标门禁与效用评分\n(效用评分与目标规划)"]
    Util --> Mode["HFSM 模式退出与进入\n(状态机与行为树)"]
    Mode --> Plan["GOAP / HTN 搜索候选\n(效用评分与目标规划)"]
    Plan --> Commit["版本、读集与容量核验\n(决策计划提交)"]
    Commit --> BT["记忆型顺序行为树执行\n(状态机与行为树)"]
    BT --> Ledger["宿主动作账本与独占资源\n(决策输入与动作交接)"]
    Ledger -->|"完成 / 失败 / 取消回执"| Term["计划终态、保持与失败预算\n(计划终态与重规划)"]
    Term -->|"同模式重规划"| Plan
    Term -->|"超预算退回安全待机"| Mode
    Ledger -.->|"全局序号日志 L 与纪元恢复"| Log["有序提交日志与崩溃恢复\n(决策日志与恢复)"]
```

*守卫选择了撤退目标，仍要等旧动作让出移动权限。行动结果决定下一步是继续撤退，还是重新找路。*

### 同一轮里先处理什么

快照 42 中，宿主接纳接近命令 C17，移动实例 17 开始追击。快照 43 中，受伤和接近完成都进入待处理队列。若完成先被处理，实例按正常路径结束。若受伤先引发中止，完成消息只负责结清旧动作。两条路径都要在启动攻击前复查当前目标。

调度器先按约定顺序处理本轮事件，再用同一份快照选目标。旧模式还在退出时，函数提前返回，让调用方保存取消请求和已消费的位置。代码只展示调度顺序，提交失败时需丢弃本轮暂存的修改。

*在同一快照上处理回执、选择目标并提交决策（C++ 片段）*

```cpp
// @title: 单轮决策调度 | 回执 → 目标 → 模式迁移 → 计划推进
struct RoundCommit {
    uint64_t roundId;
    uint64_t eventCursor;
    std::vector<CommandEnvelope> outboxCommands;
    std::vector<QueryEnvelope> outboxQueries;
};

RoundCommit runDecisionRound(NpcDecisionState& npc, const FrozenEventBatch& batch,
                             const WorldSnapshot& snap) {
    RoundCommit commit{npc.nextRoundId++, batch.lastSeq, {}, {}};
    consumeActionReceipts(npc, batch, snap);                  // 1. 消费回执与失效事件
    TargetProposal prop = evaluateUtilityTargets(npc, snap);  // 2. 门禁与效用提出目标
    if (prop.modeId != npc.activeMode.modeId) {
        if (!stepHfsmExit(npc, snap, commit)) {               // 3. 推进旧模式退出与清理
            return commit;                                    // 等待旧动作取消结清
        }
        enterNewModeAndEnqueuePlan(npc, prop, snap, commit);  // 4. 校验门禁并进入新模式
    } else {
        tickActivePlanAndTree(npc, snap, commit);             // 5. 推进当前计划采用或叶节点
    }
    return commit; // 调用方将状态差异、游标与出站表纳入单次持久提交
}
```

## 谁还在控制移动器

[[20_游戏AI/状态机与行为树|状态机与行为树]]规定旧分支何时停止更新。即使树已经请求取消，控制器仍可能在制动。等宿主报告实例 17 已经释放移动器，撤退才能取得它。快照 44 要重新检查掩体和弹药，等待期间队友可能已经占用了原来的位置。

假设新动作要一边移动一边开火。移动器忙、武器空闲时，如果先占武器再等移动器，就会无故阻塞其他只需要武器的动作。下面用一个位掩码记录整组需求，宿主在同一串行阶段检查并分配。

*用资源位掩码描述动作的独占需求（C++ 片段）*

```cpp
// @title: 独占资源位掩码 | 一次申请覆盖动作所需的全部资源
enum ResourceBit : uint32_t {
    ResLocomotion = 1u << 0, // 移动与路径跟随控制权
    ResWeapon     = 1u << 1, // 武器开火与换弹动作权
    ResInteract   = 1u << 2  // 场景机关与拾取交互权
};

struct ActionIdentity {
    uint64_t modeInstId;
    uint32_t planGen;
    uint64_t cmdId;
    uint64_t instId;       // 宿主接纳后分配的唯一运行实例 ID
    uint32_t resourceMask; // 本实例独占的资源位集合
};
```

将掩码中请求的每个资源位与当前所有者逐项比对。任一独占资源存在冲突，整条请求就要等待。

*逐项核对动作所需资源的占用状态（C++ 片段）*

```cpp
// @title: 资源账本 tryAcquire | 先全量检查再全量占位
struct ResourceLedger {
    uint64_t ownerBySlot[3] = {0, 0, 0}; // 0 表示该资源槽当前空闲

    bool tryAcquire(const ActionIdentity& id) {
        for (int s = 0; s < 3; ++s) {
            if ((id.resourceMask & (1u << s)) && ownerBySlot[s] != 0) return false;
        }
        for (int s = 0; s < 3; ++s) {
            if (id.resourceMask & (1u << s)) ownerBySlot[s] = id.instId;
        }
        return true;
    }
};
```

若实例 17 占用第 0 位，申请移动与武器的掩码为 `0b011`，第一次循环就会返回失败，武器位保持空闲。等申请成功后，清理请求还要比对实例和资源代次。[[20_游戏AI/决策输入与动作交接|从感知到动作]]展开了迟到回执的处理。

## 规划结果何时能执行

撤退模式进入成功时，守卫可能还在等规划结果。规划器按门开启时的快照算出路线，返回之前门关了。即使目标仍是撤退，这条路线也已失效。调度器先核对模式实例与计划代次，再检查规划时读取的每条事实有没有变化。

这里的 `resourcesFree` 表示执行树有安装空间。代码展示非空计划在内存中的状态转换。真正派发前还需核对查询身份和当前目标，把执行树与首条待发命令一起保存，详见[[20_游戏AI/决策计划提交|何时开始执行计划]]。

*记录计划候选的来源与有序步骤（C++ 片段）*

```cpp
// @title: 计划候选与读集 | 身份 + 事实版本 + 原子步骤
enum class AdoptStatus { Adopted, StaleIdentity, ReadSetMismatch, WaitingCapacity };

struct ReadSetEntry { uint32_t factKey; uint64_t observedVersion; };

struct PlanCandidate {
    uint64_t modeInstId;
    uint32_t planGen;
    std::vector<ReadSetEntry> readSet;
    std::vector<uint32_t> atomicSteps;
};
```

调度器用当前模式和最新快照复查候选身份及输入版本。条件仍成立且有可用资源时，再一次性安装计划。

*校验候选计划并提交执行状态（C++ 片段）*

```cpp
// @title: 计划采用判定 | 身份、读集、容量三道闸
AdoptStatus tryAdoptPlan(ModePlanContext& ctx, const PlanCandidate& cand,
                         const WorldSnapshot& snap, bool resourcesFree) {
    if (cand.modeInstId != ctx.modeInstId || cand.planGen != ctx.planGen) {
        return AdoptStatus::StaleIdentity;
    }
    for (const auto& entry : cand.readSet) {
        if (snap.factVersion(entry.factKey) != entry.observedVersion) {
            return AdoptStatus::ReadSetMismatch;
        }
    }
    if (!resourcesFree) return AdoptStatus::WaitingCapacity;
    ctx.installedSteps = cand.atomicSteps;
    ctx.phase = PlanPhase::Executing;
    return AdoptStatus::Adopted;
}
```

## 计划结束后还要检查什么

如果补弹失败，但队友已经送来弹药，继续找补给只会绕路。反过来，移动报告成功后守卫又被推离掩体，撤退条件仍未满足。调度器要对照最新事实，决定保持站位、重新规划或退出模式。[[20_游戏AI/计划终态与重规划|计划结束与重新规划]]用连续失败次数限制重试。

### 异步事件与决策重放

回到最初的追击问题。先查看受伤事件所在轮的目标和活动分支，再查移动器的所有者。若实例 17 正在退出，检查制动和取消回执。若它已经释放但角色仍在前进，转到[[20_游戏AI/导航动作交接|从寻路到站稳]]比较请求速度和碰撞后的实际位移。

需要跨进程恢复时，还要知道命令是否被接纳、移动效果是否写入、完成消息是否已消费。[[20_游戏AI/决策日志与恢复|决策日志与恢复]]沿这三个时刻分别中断同一次移动，说明哪些工作可以重试。上面的调度片段只说明调用次序，完整守卫尚未接入引擎运行。

## 相关主题

**试一试**　守卫的目标已经切成撤退，脚下却仍在往追击方向走，先查哪三处？

> [!question]- 展开看推理
> 先看旧动作是否已经发出取消并等到了宿主的释放回执，再查移动器的所有者是谁，最后对照请求速度和碰撞后的实际位移确认移动是否真的停了。

**按问题选读**　[[20_游戏AI/状态机与行为树|组织行为规则]] · [[20_游戏AI/效用评分与目标规划|目标评分与规划]] · [[20_游戏AI/群体战术信息|队友共享情报]] · [[20_游戏AI/MCTS|通过试局搜索]] · [[20_游戏AI/游戏强化学习|从奖励学习策略]]　·　[[00_知识库说明/知识地图#游戏 AI 如何选择行动|专题自测]]

情报能否共享由 [[20_游戏AI/群体战术信息|群体战术信息]] 决定。规则允许反复模拟对手行动时可以用 [[20_游戏AI/MCTS|MCTS]] 评估下一步。需要从训练中学习策略时，[[20_游戏AI/游戏强化学习|游戏强化学习]] 讨论奖励、观测与可执行动作的限制。

## 参考资料

- [Epic Behavior Tree Node Reference，Decorators](https://dev.epicgames.com/documentation/en-us/unreal-engine/unreal-engine-behavior-tree-node-reference-decorators)，Observer Aborts的Self与Lower Priority语义。具体实现随引擎版本核对。
- [Orkin，Three States and a Plan](https://www.gamedevs.org/uploads/three-states-plan-ai-of-fear.pdf)，GOAP动作前提与效果原始实践。
- [目标导向的AI系统（GOAP）技术分享](https://zhuanlan.zhihu.com/p/138003795)，GOAP 的工程落地视角，可与本页的规划候选核验对照。
- [游戏智能规划 Goal-Oriented Action Planning (GOAP)](https://zhuanlan.zhihu.com/p/682671863)，反向搜索与动作建模的实践整理。
