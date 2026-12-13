# Python宿主集成

脚本能在系统 Python 中导入扩展，放进 DCC 却可能加载失败。先核对宿主实际使用的解释器，再确定哪些操作能交给后台。

例如任务读取场景 7 中编号 42 的网格，记录的网格版本为 12。计算期间用户修改了一次网格，版本就变成 13。即使对象编号仍是 42，写回旧坐标也会覆盖这次编辑。

## 解释器与扩展加载

### 核对宿主解释器

DCC通常内嵌指定版本的Python，并带自己的模块、动态库与Qt绑定。工具启动时先在宿主运行下面的标准库探针，记录解释器路径、完整版本和机器架构；导入目标模块后再输出它的`__file__`，确认实际加载来源。

```python
# @title: 查看宿主解释器与机器架构 | Python 机制片段
# 在加载扩展的宿主进程内执行。
import sys
# 路径用来核对实际解释器。
import platform
# 嵌入环境可能没有独立可执行文件。
print(sys.executable)
# 版本输出包含构建信息。
print(sys.version)
# 机器类型用于初步排查架构差异。
print(platform.machine())
```

### 区分模块搜索与动态库加载

导入分两层：`sys.path`决定能否找到模块文件，本机扩展的ABI与依赖则决定文件能否加载。假设系统使用一种CPython版本，DCC使用另一种版本，复制系统的扩展文件到宿主搜索目录，可能从“找不到模块”变成“动态库加载失败”。此时搜索路径已经命中文件，扩展内部绑定的解释器 ABI 仍须在编译或选包阶段与宿主 CPython 版本保持一致。

因此依赖清单应固定宿主版本、PythonABI、平台架构、扩展wheel、Qt绑定及依赖库。项目通过受控包目录或启动器注入路径，包内容按哈希固定；宿主升级时在相应环境重新验证导入。混用不同Qt绑定还可能带入不兼容对象与事件循环，导入验证需连同 UI 对象创建与事件派发一并实测。

## 宿主上下文与批量数据

### 保留选择与操作模式

某些命令依赖当前选择、模式或活动窗口。批处理若假定用户正选中目标对象，用户改变选择就会把同一脚本作用到另一个对象。工具先按稳定ID解析对象，校验类型与编辑状态，再使用显式数据接口修改。确需操作符上下文时，保存、建立并恢复上下文，异常分支也执行恢复。

### 批量传递顶点坐标

高频逐点绑定调用会反复执行类型转换与跨语言跳转。处理一百万顶点时，可先用宿主批量接口读出连续数值数组，在纯数据上计算，再批量写回。计算期间不保留可随编辑失效的宿主内部指针；读出的快照附带场景与对象版本，写回时核对它仍对应同一份几何。

以下上下文恢复与批量顶点数组处理机制片段（参考实现）以目标对象稳定标识 `object_id` 和紧凑浮点坐标数组（每顶点 `x, y, z` 三个 `float32` 分量）为输入，在异常安全的上下文作用域内完成批量读取、偏移变换与写回：

```python
# @title: 保存宿主上下文并批量更新顶点坐标 | Python 机制片段
from array import array
from contextlib import contextmanager

@contextmanager
def preserve_host_context(host, object_id: int):
    prev_sel = host.get_selection()
    prev_mode = host.get_edit_mode()
    try:
        obj = host.resolve_by_id(object_id)
        if obj is None or obj.kind != "MESH":
            raise LookupError(f"Invalid mesh object id: {object_id}")
        host.set_edit_mode("OBJECT")
        yield obj
    finally:
        host.set_edit_mode(prev_mode)
        host.set_selection(prev_sel)

def offset_vertices_batch(host, object_id: int, dz: float) -> int:
    with preserve_host_context(host, object_id) as mesh:
        coords = array("f", mesh.read_positions_flat()) # 批量导出连续浮点数组
        for i in range(2, len(coords), 3):
            coords[i] += dz
        mesh.write_positions_flat(coords)
        return len(coords) // 3
```

| 集成环节 | 典型故障现象 | 根因 | 工程对策 |
|---|---|---|---|
| 扩展与 Qt 加载 | 找到模块文件却动态库加载失败或 UI 崩溃 | CPython ABI、平台架构或 Qt 绑定与宿主不一致 | 启动探针核对解释器版本与 `__file__`，按宿主哈希锁定 wheel |
| 上下文与选择状态 | 批处理把修改落到错误对象 | 脚本隐式依赖活动选择或当前窗口状态 | 按稳定 ID 解析对象，校验类型与编辑态，异常分支恢复上下文 |
| 跨语言数据交换 | 百万顶点脚本耗时暴涨 | 高频逐点绑定触发大量跨语言封送与类型转换 | 批量导出连续数值数组计算，再一次性批量写回 |
| 后台计算写回 | 崩溃、写到同名新对象或覆盖人工修改 | 持有裸指针、按显示名称查找或缺少版本比对 | 后台只持数值快照与稳定 ID，主线程核对 `sceneVersion` 与 `meshVersion` |
| 面板关闭与退出 | 关闭工具后后台回调触发宿主崩溃 | 未注销待提交回调，退出后仍调用场景 API | 停止新任务、注销回调，以独立生命周期令牌丢弃过期结果 |

## 后台计算与主线程提交

### 计算任务的执行位置

常规带GIL的CPython线程通常不能并行执行CPU密集字节码。IO等待或释放GIL的原生库可以利用线程，纯Python计算可考虑进程，但需要序列化与启动成本。CPython3.13开始提供可选自由线程构建，是否启用及扩展是否兼容由实际解释器决定；DCC自身的场景API线程亲和约束仍须遵守。

### 提交时核对场景和网格版本

把一份网格快照交给后台时，任务只持有数值与ID，并记录`sceneVersion`与`meshVersion`。后台返回后排到宿主允许的线程，重新解析目标、核对版本，再提交变更：

例如主线程读取对象 42 的顶点，同时记录场景版本 7 和网格版本 12。后台只计算快照并把两个版本随结果返回。主线程再查对象 42，若对象消失、场景版本变化或网格已更新，就丢弃结果或重算。全部匹配时才在宿主事务内批量写回并记录新的网格版本。

分别沿发送快照和交回结果的箭头看版本号。后台只计算数值，主线程重新查找对象后才决定能否写入。

```mermaid
sequenceDiagram
    participant Main as 宿主主线程
    participant Scene as 场景与版本表
    participant Worker as 后台计算任务
    Main->>Scene: 按稳定 ID=42 读取顶点快照与版本 (scene=7, mesh=12)
    Main->>Worker: 投递纯数值快照、版本号与取消令牌
    Note over Worker: 仅处理纯数值数据，不访问宿主场景 API
    Worker-->>Main: 计算完成，投递结果与原版本到主线程队列
    Main->>Scene: 检查令牌有效，重新解析 ID=42 并核对 scene/mesh 版本
    alt 版本一致且未取消
        Main->>Scene: 在宿主事务内批量写回并递增 mesh 版本
    else 场景切换、版本变更或令牌已失效
        Main->>Main: 丢弃旧结果或按需触发重算
    end
```

*Fig. 01 · 架构图：宿主主线程核对场景和网格版本，接受仍然有效的计算结果。*

假设后台期间用户删除42又导入新网格。只保存显示名称可能命中新对象，裸指针可能已失效；稳定ID加版本检查使这份旧结果被拒绝。用户只是修改了顶点，也会改变mesh版本，此时直接写回会覆盖人工修改，应重算或使用明确的合并规则。

以下跨线程快照计算与主线程版本提交机制片段（参考实现）以稳定对象标识 `object_id`、`scene_ver`、`mesh_ver` 与任务生命周期令牌 `cancel_event` 为输入，后台仅处理纯数值副本，主线程复核版本一致后在宿主事务内提交写回：

```python
# @title: 在主线程核对快照版本和取消令牌后提交结果 | Python 机制片段
from dataclasses import dataclass
from threading import Event
from typing import Sequence

@dataclass(frozen=True)
class MeshSnapshot:
    object_id: int
    scene_ver: int
    mesh_ver: int
    positions: tuple[float, ...]

def commit_on_main_thread(
    host, snap: MeshSnapshot, new_positions: Sequence[float], cancel_event: Event
) -> str:
    if cancel_event.is_set():
        return "dropped_cancelled"
    if host.current_scene_version() != snap.scene_ver:
        return "dropped_scene_changed"
    mesh = host.resolve_by_id(snap.object_id)
    if mesh is None or mesh.version != snap.mesh_ver:
        return "dropped_mesh_stale"
    with host.undo_transaction("ApplyBackgroundMesh"):
        mesh.write_positions_flat(new_positions)
        mesh.bump_version()
    return "committed"
```

## 取消、退出与验证

关闭面板先停止新任务，注销待提交回调并请求后台取消，再等待持有快照或文件的工作结束。无法立刻停止的计算可以继续完成，但它的结果必须通过失效令牌被丢弃。宿主退出后仍调用场景API的回调，常把正常取消变成崩溃；后台任务生命周期令牌与 UI 面板可见性状态因此应解耦维护。

验收分别测试系统解释器与目标宿主导入、没有活动选择的批处理、计算期间切换场景、删除与重建对象、修改版本和关闭面板。记录实际解释器与模块路径，并核对每次提交接受或拒绝的原因。

## 实现与证据

探针是完整标准库代码；后台流程是带ID与版本的机制协议。现有机制实验在Python3.11运行，未在Maya或Blender宿主执行。PEP703支持自由线程机制说明，目标宿主的线程与撤销契约仍以其版本文档及接入实验为准。

## 相关主题

- [[15_资产与工具管线/编辑器工具的事务与批处理]]
- [[16_编程与数据结构/进程与调度]]
- [[16_编程与数据结构/C++工程边界]]
- [[16_编程与数据结构/CSharp运行模型]]
- [[16_编程与数据结构/跨语言接口]]

## 参考资料

- [PEP703](https://peps.python.org/pep-0703/)：Build Configuration Changes与扩展兼容；2026-10-22核读。
- [Python Extending and Embedding](https://docs.python.org/3.11/extending/index.html)：嵌入解释器与扩展接口。
