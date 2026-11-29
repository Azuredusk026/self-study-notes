# Agent资产管线

Agent资产管线把需求解析、资产选择、场景执行、技术验证与审核发布连接成可恢复任务。模型提出语义候选，工具提交明确状态变化，验证器读取实际产物；任务记录保存它们共享的身份、版本与回执。

## 阅读顺序

- [[17_AIGC与Agent管线/资产任务编排与发布]]：资产任务如何连接规划、验证、审核与不可变版本发布？
- [[17_AIGC与Agent管线/资产布局的几何验证]]：资产布局如何在统一空间中验证几何与交互可达性？
- [[17_AIGC与Agent管线/场景工具的条件执行]]：场景工具如何在并发、超时和接管下实现条件执行与恢复？
- [[17_AIGC与Agent管线/场景补偿的版本承接]]：取消场景操作如何按局部字段和持久回执承接版本？
- [[17_AIGC与Agent管线/补偿隔离与冲突接管]]：补偿中间态如何隔离，冲突与残留如何接管？

任务编排定义各阶段消费的记录，几何验证确定布局门禁，条件执行保护读取依赖，补偿版本承接处理逆序恢复，隔离与冲突接管决定取消残留的去向。正式发布消费绑定同一快照的完整报告与批准记录。

```mermaid
flowchart LR
    P["任务编排\n(需求解析与资产选择)"] --> E["条件执行\n(读取版本与写入回执)"]
    E --> V["几何验证\n(空间约束与布局门禁)"]
    V --> R["审核与不可变发布\n(快照报告与批准记录)"]
    E -->|"取消或故障"| C["补偿版本承接\n(局部字段逆序恢复)"]
    C --> I["补偿隔离与冲突接管\n(残留隔离与冲突决议)"]
```

### 阶段契约与共享记录

| 阶段模块 | 核心输入契约 | 产物与持久回执 | 故障与升级边界 |
|---|---|---|---|
| 任务编排与发布 | 需求规格、资产候选清单、审批规则 | 任务状态记录、不可变候选快照、发布指针回执 | 规则校验失败回流规划；发布前核对快照与批准绑定 |
| 资产布局的几何验证 | 统一世界坐标下的包围盒、枢轴、导航网格 | 净空与可达性报告、失败规则 ID 与实测值 | 连续返工达到上限后停止自动重排，转人工审核 |
| 场景工具的条件执行 | 读取集合版本、修改集合预期版本、场景写入令牌 | 宿主原子提交版本、操作 ID 持久标记、执行回执 | 依赖变化返回 `DependencyChanged`；超时先对账再决策 |
| 场景补偿的版本承接 | 正向操作链、补偿游标、局部空间原值与父关系代次 | 递增值新版本、补偿回执、删除墓碑 | 外部并发写入或硬约束违例进入 `CompensationConflict` |
| 补偿隔离与冲突接管 | 补偿中间态快照、残留清单、冲突诊断记录 | 隔离区审计记录、人工决议参数、清理完成回执 | 未决议冲突阻止正式发布，残留留在隔离暂存区 |

以下 Python 机制片段展示发布门禁如何校对场景快照、验证报告与人工批准记录的哈希绑定（输入均为 UTF-8 字符串标识与整型令牌代次，属于跨阶段契约的最小参考实现）：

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

## 任务状态与产物

见[[17_AIGC与Agent管线/资产任务编排与发布#任务状态与产物]]。

### 状态推进

见[[17_AIGC与Agent管线/资产任务编排与发布#状态推进]]。

以下 Python 机制片段（参考实现）以任务阶段名、快照哈希与返工轮次为输入，按合法状态转移表推进阶段并在验证返工达到上限时中止自动重排：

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

### 任务与产物记录

见[[17_AIGC与Agent管线/资产任务编排与发布#任务与产物记录]]。

以下 JSON 机制片段展示跨阶段共享的任务与产物清单结构，统一使用 UTF-8 标识、SHA-256 哈希与米制局部坐标串接执行回执、验证报告和补偿游标：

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
    }
  ],
  "validation_report": {
    "attempt_id": "val_02",
    "snapshot_hash": "sha256:9f2c8b4e1a70d5c3",
    "min_clearance_m": 0.92,
    "passed": true
  },
  "compensation_cursor": "op_move_table_B",
  "release_epoch": 12
}
```

## 推理与工具接口

见[[17_AIGC与Agent管线/资产任务编排与发布#推理与工具接口]]。

### 角色与数据契约

见[[17_AIGC与Agent管线/资产任务编排与发布#角色与数据契约]]。

### 工具参数与执行边界

见[[17_AIGC与Agent管线/资产任务编排与发布#工具参数与执行边界]]。

### 调度职责

见[[17_AIGC与Agent管线/资产任务编排与发布#调度职责]]。

## 室内场景的结构化规划

见[[17_AIGC与Agent管线/资产布局的几何验证#室内场景的结构化规划]]。

### 规划的数值约束

见[[17_AIGC与Agent管线/资产布局的几何验证#规划的数值约束]]。

### 缩放与空间度量

见[[17_AIGC与Agent管线/资产布局的几何验证#缩放与空间度量]]。

### 交互站位与可达性

见[[17_AIGC与Agent管线/资产布局的几何验证#交互站位与可达性]]。

### 缩放变化与补偿验证

见[[17_AIGC与Agent管线/资产布局的几何验证#缩放变化与补偿验证]]。

### 读取版本与条件执行

见[[17_AIGC与Agent管线/场景工具的条件执行#读取版本与条件执行]]。

### 连续站位区域的验证结果

见[[17_AIGC与Agent管线/资产布局的几何验证#连续站位区域的验证结果]]。

## 操作登记与恢复对账

见[[17_AIGC与Agent管线/场景工具的条件执行#操作登记与恢复对账]]。

## 工具执行的并发交接

见[[17_AIGC与Agent管线/场景工具的条件执行#工具执行的并发交接]]。

### 创建操作与持久标记

见[[17_AIGC与Agent管线/场景工具的条件执行#创建操作与持久标记]]。

## 失败恢复

见[[17_AIGC与Agent管线/场景工具的条件执行#失败恢复]]。

### 幂等与重试

见[[17_AIGC与Agent管线/场景工具的条件执行#幂等与重试]]。

### 生成服务与不确定结果

见[[17_AIGC与Agent管线/场景工具的条件执行#生成服务与不确定结果]]。

### 补偿与版本恢复

见[[17_AIGC与Agent管线/场景补偿的版本承接#补偿与版本恢复]]。

### 补偿中间状态与最终门禁

见[[17_AIGC与Agent管线/补偿隔离与冲突接管#补偿中间状态与最终门禁]]。

### 补偿坐标与父变换

见[[17_AIGC与Agent管线/场景补偿的版本承接#补偿坐标与父变换]]。

### 连续移动的补偿承接

见[[17_AIGC与Agent管线/场景补偿的版本承接#连续移动的补偿承接]]。

### 父子关系与跨对象版本

见[[17_AIGC与Agent管线/场景补偿的版本承接#父子关系与跨对象版本]]。

### 冲突决议与续行

见[[17_AIGC与Agent管线/补偿隔离与冲突接管#冲突决议与续行]]。

## 资产验收与发布

见[[17_AIGC与Agent管线/资产任务编排与发布#资产验收与发布]]。

### 审核与不可变候选

见[[17_AIGC与Agent管线/资产任务编排与发布#审核与不可变候选]]。

### 批准记录与发布回执

见[[17_AIGC与Agent管线/资产任务编排与发布#批准记录与发布回执]]。

## 实现与证据

见[[17_AIGC与Agent管线/资产任务编排与发布#实现与证据]]。

## 相关主题

见[[17_AIGC与Agent管线/资产任务编排与发布#相关主题]]。

## 参考资料

见[[17_AIGC与Agent管线/资产任务编排与发布#参考资料]]。
