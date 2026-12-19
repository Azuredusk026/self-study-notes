# Agent资产管线

*[[00_知识库说明/知识地图#自动布置和修改场景|专题与自测 · 自动布置和修改场景]]*

给一句"在窗边摆张桌子，留出通往门口的路",大模型可以飞快地挑出资产、写出一份看起来合理的摆放方案。但方案写得通顺，不等于房间真的能用：桌子可能悬空、椅背可能穿墙、门可能被挡住打不开。更麻烦的是，这些错误往往在模型"自称成功"的那一刻才暴露，而问题出在几何与工具行为上，不是靠再问一遍模型就能补的。自动化资产管线要做的，就是把这些含糊的要求拆成一串可执行、可测量、可回退的动作，并给每一步留下可以追责的记录。

几个对象先统一叫法。房间记为 R,桌子记为 T,一次"把 T 摆进 R"的任务记为 J。场景**快照**（snapshot）用哈希标识，同一次任务里的不同布局各自绑定自己的快照哈希；一份布局可以有多次验证尝试，分别记作 V1、V2。房间的子对象集合单独有一个版本号，场景读取时记下当时的版本，写入时再核对。所有距离以米为单位，布局报告与回执都以所测快照哈希为归属凭证。

顺着实现往下推，会依次处理四个会真实穿帮的环节:

1. **只报"摆放成功"到底掩盖了什么**：桌子和椅子都没碰到书柜，通路却只剩 6 格宽，模型凭什么知道下一次该改哪件家具？
2. **自动返工没有上限会怎样**：验证失败就把方案推回规划，会不会原地打转几十轮，把预算和时间全烧掉？
3. **报告能不能直接拿来批准新位置**：第二次移动把桌子从版本 2 改到版本 3,旧报告还能代表这份布局吗？
4. **取消时已经写进去的改动怎么收场**：任务停了，场景里还留着它挪过的家具，逆序撤销和人工改动碰在一起怎么办？

## 从摆放要求到可发布的房间

```mermaid
flowchart LR
    P["任务编排\n(需求解析与资产选择)"] --> E["条件执行\n(读取版本与写入回执)"]
    E --> V["几何验证\n(检查净空和通路)"]
    V --> R["审核并发布固定版本\n(快照报告与批准记录)"]
    E -->|"取消或故障"| C["逆序撤销场景编辑\n(局部字段逆序恢复)"]
    C --> I["隔离中间场景并处理冲突\n(残留隔离与冲突决议)"]
```

### 把要求变成可以检查的动作

拿一张方格纸，每格代表 10 厘米。窗台到对面固定书柜之间有 16 格，桌子贴窗摆，向外占 7 格。先假设门到房间另一端只能走桌子与书柜之间的直道，角色连同两侧余量共需 8 格。还剩 9 格，画一条 8 格宽的纸带从门口推过去，整条路都能通过。

现在把椅子拉开，椅背比桌沿多伸出 3 格。桌子和椅子都没碰到书柜，通路最窄处却只剩 6 格。若工具只报告"摆放成功",模型会以为任务已经完成。让工具再报出最窄处的位置和宽度，就能提出有根据的修改。把桌子沿窗平移一格，瓶颈跟着移动，宽度仍是 6 格。换一张能把椅子完全收进去的桌子，才有机会把通路恢复到 9 格。

还要问一句，人在桌边坐着时也要能通行吗?若答案是肯定的，就把椅子拉开的姿态也纳入验收。真实房间有拐角，纸带在一处能放下，仍要沿全程试走。[[17_AIGC与Agent管线/资产布局的几何验证|资产布局的几何验证]]分别检查家具是否相撞、角色能否站下、入口能否到达出口。

规划器负责选桌子并提出位置，执行器负责把它放进场景并报告实际位置。若测量之后有人移动了书柜，原先的 9 格就失去了依据。[[17_AIGC与Agent管线/场景工具的条件执行|执行前检查场景变化]]说明何时需要重测。即使布局通过检查，审核人批准的也只是测过的那一版，发布前还得核对版本。

### 让工具指出下一次该改哪件家具

沿用窗边直道。只报告最窄处为 6 格，规划器还不知道哪种调整能拓宽整条路。让工具按行返回通道宽度，再比较椅子收起和拉开两个姿态。可以先对每个位置取较小值，再对整条路取最小值。任何一个必经位置不足 8 格，都足以否决这个方案。

```python
# @title: 按行比对两种椅子姿态 | 任一位置不足 8 格即否决
from itertools import product

def check(closed, opened, required=8):
    assert len(closed) == len(opened) > 0
    widths = (closed, opened)
    gap, pose, row = min((widths[p][i], p, i)
                        for p, i in product(range(2), range(len(closed))))
    return gap >= required, row, pose, max(0, required-gap)

assert check([9,9,9], [9,6,9]) == (False, 1, 1, 2)
assert check([9,9,9], [9,9,6]) == (False, 2, 1, 2)
assert check([9,9,9], [9,8,9])[0]
```

行号从零开始，姿态 1 表示拉开。第二次只是把缺口挪到下一行，第三次把椅背收回两格才达到要求。工具若再返回形成左右边界的对象 ID,规划器就能固定书柜，优先查找外伸更短的椅子。记录候选时把姿态要求也存进去，否则相同的桌椅位置会误用只验过收起状态的报告。

这个检查假设一侧是平直书柜，另一侧是家具，所有截面共享同一条可走的边。若障碍左右交替，逐行都有足够宽度也可能转不过去，下一步应检查角色中心能否沿连通区域抵达门口。

### 限制自动返工

有了"改哪件家具"的线索，规划器自然会一轮轮重试。顺着这个思路，很容易写出"验证失败就退回规划重来"的循环。但如果没有次数上限，同一张桌子会被反复挪动，预算耗尽也未必收敛，所以这段 Python 代码只管阶段顺序：验证失败回到规划时计一次返工，默认允许三次。第四次回到规划会触发 `ReworkLimitExceeded`。批准之前的测量、权限和审核记录由外层检查，阶段名本身无法证明这些条件成立。

*列出各阶段允许到达的状态(Python 片段)*

```python
# @title: 列出各阶段允许到达的状态 | 阻止跳步的状态机表
from dataclasses import dataclass
from typing import Dict, Set

VALID_TRANSITIONS: Dict[str, Set[str]] = {
    "Planning":     {"Executing", "Cancelling", "Failed"},
    "Executing":    {"Validating", "Cancelling", "Failed"},
    "Validating":   {"Planning", "Approved", "Cancelling", "Failed"},
    "Approved":     {"Published", "Cancelling"},
    "Cancelling":   {"Compensating", "Cancelled"},
    "Compensating": {"Cancelled", "Isolated"},
}
```

*校验阶段变化并限制返工次数(Python 片段)*

```python
# @title: 校验阶段变化并限制返工次数 | 超出上限抛 ReworkLimitExceeded
@dataclass
class AssetTaskState:
    task_id: str
    stage: str
    snapshot_hash: str
    rework_round: int = 0

def advance_task_stage(task: AssetTaskState, next_stage: str,
                       max_rework_rounds: int = 3) -> AssetTaskState:
    if next_stage not in VALID_TRANSITIONS.get(task.stage, set()):
        raise ValueError(f"Illegal transition: {task.stage} -> {next_stage}")
    rework = task.rework_round + 1 if (task.stage == "Validating" and next_stage == "Planning") else task.rework_round
    if rework > max_rework_rounds:
        raise RuntimeError("ReworkLimitExceeded")
    return AssetTaskState(task.task_id, next_stage, task.snapshot_hash, rework)
```

### 把报告对应到具体布局

返工有条数上限之后，还得回答"这份报告是在测哪一版布局"。一次任务可以有好几份布局。下例中，第二次移动把桌子从版本 2 改到版本 3。报告引用这次写入后的场景哈希，净空按米保存。若工具又移动了桌子，旧报告仍能解释上次结果，但不能批准新位置。

```json
{
  "task_id": "task_room_layout_042",
  "stage": "Validating",
  "scene_snapshot_hash": "sha256:9f2c8b4e1a70d5c3",
  "read_versions": {
    "room_R_transform": 2,
    "room_R_children_set": 1,
    "navmesh_epoch": 7
  },
  "write_receipts": [
    {
      "op_id": "op_move_table_B",
      "target_id": "table_T",
      "in_version": 2,
      "out_version": 3,
      "local_pos_m": [2.0, 0.0, 0.8]
    } ],
  "validation_report": {
    "attempt_id": "val_02",
    "snapshot_hash": "sha256:9f2c8b4e1a70d5c3",
    "min_clearance_m": 0.92,
    "passed": true },
  "compensation_cursor": "op_move_table_B",
  "release_epoch": 12 }
```

## 发布与取消的分岔

### 发布审核过的版本

报告绑定到快照之后，只剩两条路：把审核过的那一版发布出去，或者把已经写进场景的改动退回去。先看发布。以第 7 版布局通过审核、第 8 版刚完成编辑为例。若待发布候选是第 8 版，下面的函数会拒绝第 7 版的报告或批准。若选择发布已冻结的第 7 版，还要确认当前发布代次没有变化。

*定义发布回执并检查发布代次(Python 片段)*

```python
# @title: 定义发布回执并检查发布代次 | 发布代次不符即拒绝
from dataclasses import dataclass

@dataclass(frozen=True)
class PublishReceipt:
    task_id: str
    snapshot_hash: str
    validation_hash: str
    approval_id: str
    release_epoch: int

def commit_release(
    task_id: str,
    scene_snapshot_hash: str,
    report_snapshot_hash: str,
    report_passed: bool,
    approval_snapshot_hash: str,
    approval_id: str,
    expected_epoch: int,
    current_epoch: int,
) -> PublishReceipt:
    if current_epoch != expected_epoch:
        raise RuntimeError("ReleaseEpochMismatch")
```

*核对快照并生成发布回执(Python 片段)*

```python
# @title: 核对报告与批准是否指向同一快照 | 不符抛 ValidationSnapshotMismatch
    if not report_passed or report_snapshot_hash != scene_snapshot_hash:
        raise RuntimeError("ValidationSnapshotMismatch")
    if approval_snapshot_hash != scene_snapshot_hash:
        raise RuntimeError("ApprovalSnapshotMismatch")
    return PublishReceipt(
        task_id=task_id,
        snapshot_hash=scene_snapshot_hash,
        validation_hash=report_snapshot_hash,
        approval_id=approval_id,
        release_epoch=current_epoch + 1,
    )
```

函数只构造回执,`validation_hash` 在这里保存报告所指的场景哈希。实际发布还要独立保存报告内容的摘要，并在同一事务里更新正式版本和回执。[[17_AIGC与Agent管线/资产任务编排与发布|资产任务编排与发布]]展开任务登记、人工改动合并和发布失败后的恢复。

### 撤销任务已经写入的内容

发布走不通，就得看撤销。取消先停止派发，再查清已经发出的命令。若最后一次移动已经成功,[[17_AIGC与Agent管线/场景编辑的逆序撤销|场景编辑的逆序撤销]]根据实际写入结果逐步恢复位置。撤销途中出现临时堵路可以继续处理，人工编辑导致版本冲突则要保留现场。[[17_AIGC与Agent管线/场景撤销中的冲突处理|场景撤销中的冲突处理]]说明两种情况怎样区分，以及哪些对象需要留下。

## 相关主题

**试一试**　工具回报"摆放成功",任务能不能直接进入发布？

> [!question]- 展开看推理
> 成功只说明场景写入完成。还要看净空与通路的世界空间测量、报告是否绑定当前快照、批准是否指向同一版布局。

**接着读**　[[17_AIGC与Agent管线/资产布局的几何验证|资产布局的几何验证]]　·　[[00_知识库说明/知识地图#自动布置和修改场景|回到专题自测]]

- [[17_AIGC与Agent管线/ComfyUI工作流|ComfyUI工作流]]把需要生成图片的步骤交给节点工作流，按请求编号取回产物。
- [[15_资产与工具管线/编辑器工具的事务与批处理|编辑器工具的事务与批处理]]说明编辑器内一次操作的撤销范围。
- [[15_资产与工具管线/资产构建与发布|资产构建与发布]]说明验证后的源资产怎样变成目标平台的资源包。

## 参考资料

- [SQLite Transaction](https://www.sqlite.org/lang_transaction.html)　本地操作登记的事务边界。
- [etcd API guarantees](https://etcd.io/docs/v3.5/learning/api_guarantees/)　条件事务与发布指针仲裁。场景工具的原子性须由宿主自身事务或隔离快照提供，独立于元数据数据库事务。
- [JSON Schema: Structuring a complex schema](https://json-schema.org/understanding-json-schema/structuring)　把任务、回执与报告写成可校验结构，对应文中 `scene_snapshot_hash`、`write_receipts` 与 `validation_report` 的字段约束。
- [Fabien Sanglard: Game Programming Patterns - Command](https://gameprogrammingpatterns.com/command.html)　把一次摆放动作封装成可撤销记录，正是本文"执行回执加补偿游标"的经典对照。
