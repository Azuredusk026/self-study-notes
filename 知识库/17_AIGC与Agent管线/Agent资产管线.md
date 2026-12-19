# Agent资产管线

*[[00_知识库说明/知识地图#自动布置和修改场景|专题与自测 · 自动布置和修改场景]]*

给出“在窗边摆一张桌子，留出通往门口的路”这样的要求，模型能选出合适的资产并提出摆放方案。桌子是否真的放进了房间，角色能否走过去，最终发布的是否是审核过的布局，还要靠场景工具、几何检查和发布记录回答。

**Agent** 把这些步骤组织成可以继续执行的任务。它根据工具返回的实际位置和通行宽度决定下一步，遇到无法判断的冲突时保留现场，交给人处理。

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

现在把椅子拉开，椅背比桌沿多伸出 3 格。桌子和椅子都没碰到书柜，通路最窄处却只剩 6 格。若工具只报告“摆放成功”，模型会以为任务已经完成。让工具再报出最窄处的位置和宽度，就能提出有根据的修改。把桌子沿窗平移一格，瓶颈跟着移动，宽度仍是 6 格。换一张能把椅子完全收进去的桌子，才有机会把通路恢复到 9 格。

还要问一句，人在桌边坐着时也要能通行吗？若答案是肯定的，就把椅子拉开的姿态也纳入验收。真实房间有拐角，纸带在一处能放下，仍要沿全程试走。[[17_AIGC与Agent管线/资产布局的几何验证|资产布局的几何验证]]分别检查家具是否相撞、角色能否站下、入口能否到达出口。

规划器负责选桌子并提出位置，执行器负责把它放进场景并报告实际位置。若测量之后有人移动了书柜，原先的 9 格就失去了依据。[[17_AIGC与Agent管线/场景工具的条件执行|执行前检查场景变化]]说明何时需要重测。即使布局通过检查，审核人批准的也只是测过的那一版，发布前还得核对版本。

### 让工具指出下一次该改哪件家具

沿用窗边直道。只报告最窄处为 6 格，规划器还不知道哪种调整能拓宽整条路。让工具按行返回通道宽度，再比较椅子收起和拉开两个姿态。可以先对每个位置取较小值，再对整条路取最小值。任何一个必经位置不足 8 格，都足以否决这个方案。

```python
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

行号从零开始，姿态 1 表示拉开。第二次只是把缺口挪到下一行，第三次把椅背收回两格才达到要求。工具若再返回形成左右边界的对象 ID，规划器就能固定书柜，优先查找外伸更短的椅子。记录候选时把姿态要求也存进去，否则相同的桌椅位置会误用只验过收起状态的报告。

这个检查假设一侧是平直书柜，另一侧是家具，所有截面共享同一条可走的边。若障碍左右交替，逐行都有足够宽度也可能转不过去，下一步应检查角色中心能否沿连通区域抵达门口。

### 限制自动返工

这段 Python 代码只管阶段顺序。验证失败回到规划时计一次返工，默认允许三次。第四次回到规划会触发 `ReworkLimitExceeded`。批准之前的测量、权限和审核记录由外层检查，阶段名本身无法证明这些条件成立。

*列出各阶段允许到达的状态（Python 片段）*

```python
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

*校验阶段变化并限制返工次数（Python 片段）*

```python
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

一次任务可以有好几份布局。下例中，第二次移动把桌子从版本 2 改到版本 3。报告引用这次写入后的场景哈希，净空按米保存。若工具又移动了桌子，旧报告仍能解释上次结果，但不能批准新位置。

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

以第 7 版布局通过审核、第 8 版刚完成编辑为例。若待发布候选是第 8 版，下面的函数会拒绝第 7 版的报告或批准。若选择发布已冻结的第 7 版，还要确认当前发布代次没有变化。

*定义发布回执并检查发布代次（Python 片段）*

```python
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

*核对快照并生成发布回执（Python 片段）*

```python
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

函数只构造回执，`validation_hash` 在这里保存报告所指的场景哈希。实际发布还要独立保存报告内容的摘要，并在同一事务里更新正式版本和回执。[[17_AIGC与Agent管线/资产任务编排与发布|资产任务编排与发布]]展开任务登记、人工改动合并和发布失败后的恢复。

### 撤销任务已经写入的内容

取消先停止派发，再查清已经发出的命令。若最后一次移动已经成功，[[17_AIGC与Agent管线/场景编辑的逆序撤销|场景编辑的逆序撤销]]根据实际写入结果逐步恢复位置。撤销途中出现临时堵路可以继续处理，人工编辑导致版本冲突则要保留现场。[[17_AIGC与Agent管线/场景撤销中的冲突处理|场景撤销中的冲突处理]]说明两种情况怎样区分，以及哪些对象需要留下。

## 相关主题

**接着读**　[[17_AIGC与Agent管线/资产布局的几何验证|资产布局的几何验证]]　·　[[00_知识库说明/知识地图#自动布置和修改场景|回到专题自测]]

- [[17_AIGC与Agent管线/ComfyUI工作流|ComfyUI工作流]]把需要生成图片的步骤交给节点工作流，按请求编号取回产物。
- [[15_资产与工具管线/编辑器工具的事务与批处理|编辑器工具的事务与批处理]]说明编辑器内一次操作的撤销范围。
- [[15_资产与工具管线/资产构建与发布|资产构建与发布]]说明验证后的源资产怎样变成目标平台的资源包。

## 参考资料

- [SQLite Transaction](https://www.sqlite.org/lang_transaction.html)　本地操作登记的事务边界。
- [etcd API guarantees](https://etcd.io/docs/v3.5/learning/api_guarantees/)　条件事务与发布指针仲裁。场景工具的原子性须由宿主自身事务或隔离快照提供，独立于元数据数据库事务。
