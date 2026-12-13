# 游戏AI决策模型

守卫受伤后已经决定撤退，却还在向敌人移动。排查时要分别核对决策选中的目标、行为树正在执行的步骤和移动器的实际所有者。

假设守卫同一轮收到 2 条消息，分别为接近完成和受伤。若先处理受伤，调度器会发起取消，此时迟到的完成回执只能结清旧动作。

因此还原一次决策，除了记录这 2 条消息，还要保存消费顺序、当时的目标以及动作实例编号。

| 专题 | 主要职责 |
|---|---|
| [[20_游戏AI/决策输入与动作交接]] | 感知事实怎样转换为具有明确身份和资源所有权的动作请求。 |
| [[20_游戏AI/状态机与行为树]] | 模式切换和跨帧行为如何进入、取消并完成清理。 |
| [[20_游戏AI/效用评分与目标规划]] | 可行目标如何评分，并展开为可执行的有序计划。 |
| [[20_游戏AI/决策计划提交]] | 规划候选如何经过校验并原子安装成执行树。 |
| [[20_游戏AI/计划终态与重规划]] | 计划结束或站位失效后怎样续行并限制重复失败。 |
| [[20_游戏AI/决策日志与恢复]] | 决策与世界效果如何登记、去重并在退出后恢复。 |

针对仍在追击的守卫，动作账本能定位持有移动器的实例，状态机能说明它是否已开始退出，日志则用来还原两条消息的先后顺序。

顺着实线追踪撤退目标如何变成移动请求，再看执行失败时返回规划器和返回模式选择的两条路径。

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

*Fig. 01 · 架构图：守卫从黑板快照选定目标，经计划提交和行为树执行，依据回执决定续行或重规划。*

以下最小机制片段概括单一调度器单轮决策的统一推进契约（每轮基于同一只读快照完成回执消费、目标裁决、模式切换与单次提交）：

```cpp
// @title: 在同一快照上处理回执、选择目标并提交决策 | C++ 机制片段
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

## 控制关系

详见[[20_游戏AI/决策输入与动作交接#控制关系]]。

### 统一调度与控制所有者

详见[[20_游戏AI/决策输入与动作交接#统一调度与控制所有者]]。

## 决策输入与动作交接

详见[[20_游戏AI/决策输入与动作交接#决策输入与动作交接]]。

### 黑板快照

详见[[20_游戏AI/决策输入与动作交接#黑板快照]]。

### 动作实例与独占资源

详见[[20_游戏AI/决策输入与动作交接#动作实例与独占资源]]。

以下机制片段描述动作执行身份与独占资源所有权账本的数据布局及冲突接纳判定（输入为命令身份 `cmdId`、模式实例与资源位掩码 `ResourceMask`）：

```cpp
// @title: 用资源位掩码描述动作的独占需求 | C++ 机制片段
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

```cpp
// @title: 逐项核对动作所需资源的占用状态 | C++ 机制片段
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

### 执行身份

详见[[20_游戏AI/决策输入与动作交接#执行身份]]。

## 状态机与层次切换

详见[[20_游戏AI/状态机与行为树#状态机与层次切换]]。

### 状态进入、更新与退出

详见[[20_游戏AI/状态机与行为树#状态进入、更新与退出]]。

### 进入失败与恢复路径

详见[[20_游戏AI/状态机与行为树#进入失败与恢复路径]]。

## 行为树与节点生命周期

详见[[20_游戏AI/状态机与行为树#行为树与节点生命周期]]。

### 组合语义

详见[[20_游戏AI/状态机与行为树#组合语义]]。

### 叶节点的四种状态

详见[[20_游戏AI/状态机与行为树#叶节点的四种状态]]。

### 顺序节点的父子推进

详见[[20_游戏AI/状态机与行为树#顺序节点的父子推进]]。

### 条件观察与调度

详见[[20_游戏AI/状态机与行为树#条件观察与调度]]。

## 效用评分与动作切换

详见[[20_游戏AI/效用评分与目标规划#效用评分与动作切换]]。

### 必要条件与偏好

详见[[20_游戏AI/效用评分与目标规划#必要条件与偏好]]。

### 迟滞与失效优先级

详见[[20_游戏AI/效用评分与目标规划#迟滞与失效优先级]]。

## 目标规划与执行

详见[[20_游戏AI/效用评分与目标规划#目标规划与执行]]。

### GOAP回归搜索

详见[[20_游戏AI/效用评分与目标规划#GOAP回归搜索]]。

#### 规划的反向搜索

详见[[20_游戏AI/效用评分与目标规划#规划的反向搜索]]。

### HTN分解与状态推进

详见[[20_游戏AI/效用评分与目标规划#HTN分解与状态推进]]。

## 组合调度与提交

详见[[20_游戏AI/决策计划提交#组合调度与提交]]。

以下参考实现展示候选计划采用入口的身份对齐、读集版本核验与原子安装逻辑（输入为当前模式规划上下文、异步返回的候选计划与最新黑板只读快照）：

```cpp
// @title: 记录计划候选的来源与有序步骤 | C++ 机制片段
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

```cpp
// @title: 校验候选计划并提交执行状态 | C++ 机制片段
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

### 模式进入与规划交接

详见[[20_游戏AI/决策计划提交#模式进入与规划交接]]。

#### 候选采用失败

详见[[20_游戏AI/决策计划提交#候选采用失败]]。

## 计划终态与恢复

详见[[20_游戏AI/计划终态与重规划#计划状态推进]]。

### 模型组合的状态推进

详见[[20_游戏AI/计划终态与重规划#模型组合的状态推进]]。

### 行为树终态与计划续行

详见[[20_游戏AI/计划终态与重规划#行为树终态与计划续行]]。

### 异步事件与决策重放

详见[[20_游戏AI/决策日志与恢复#异步事件与决策重放]]。

#### 命令登记与宿主接纳

详见[[20_游戏AI/决策日志与恢复#命令登记与宿主接纳]]。

#### 世界效果与恢复前沿

详见[[20_游戏AI/决策日志与恢复#世界效果与恢复前沿]]。

### 逐机制反例

详见[[20_游戏AI/决策日志与恢复#逐机制反例]]。

## 实现与证据

详见[[20_游戏AI/效用评分与目标规划#实现与证据]]。

## 相关主题

详见[[20_游戏AI/效用评分与目标规划#相关主题]]。

## 参考资料

- [Epic Behavior Tree Node Reference：Decorators](https://dev.epicgames.com/documentation/en-us/unreal-engine/unreal-engine-behavior-tree-node-reference-decorators)：Observer Aborts的Self与Lower Priority语义。具体实现随引擎版本核对。
- [Orkin：Three States and a Plan](https://www.gamedevs.org/uploads/three-states-plan-ai-of-fear.pdf)：GOAP动作前提与效果原始实践。
