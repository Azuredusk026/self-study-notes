# Python宿主集成

*[[00_知识库说明/知识地图#语言与跨模块调用|语言与跨模块调用专题]]　·　入门读 [[16_编程与数据结构/C++工程边界|C++ 工程边界]]*

在 DCC（数字内容创作工具）里跑 Python，脚本可以直接读选中的模型、改网格、参与撤销栈，工具开发者因此不必碰宿主自己的 C++ SDK。代价是脚本和宿主共用同一个**解释器**与同一份场景状态：系统 Python 上能导入的扩展，换到宿主进程里可能连动态库都加载不起来；即便加载成功，后台任务算好的结果也可能在用户刚改完模型之后覆盖掉人工编辑。C++ 嵌 Python 的另一种形态还多一层麻烦——解释器内部的**全局解释器锁**（GIL）与引用计数，让一个忘记 `Py_DECREF` 的封装一次性泄漏整批对象。

下面的约定：DCC 内嵌的是某个固定版本的 CPython，自带一套模块目录与动态库；扩展的 ABI 必须与宿主 CPython 的版本、构建配置、平台架构一致；场景 API 有线程亲和性，只能在宿主主线程调用。术语上，**稳定 ID** 指宿主侧不随显示名称变化的对象标识，**版本号**指场景与对象的编辑代次。示例沿用这个语境：读场景第 7 版中网格 42 的第 12 版，用户随即把它改成第 13 版。

把"脚本改网格"这条链拆开，会依次撞上五个具体问题：

1. **为什么“找不到模块”会升级成“动态库加载失败”**：模块搜索路径与扩展 ABI 是两件事，各自失败的样子是什么？
2. **脚本依赖的上下文能不能信**：批处理脚本假定用户选中的就是目标对象，改一下选择会悄悄作用到谁身上？
3. **百万顶点为什么慢到不可用**：逐点绑定调用里发生了什么，批量导出连续数组能省掉多少？
4. **后台算完的东西怎么安全写回**：计算期间场景变了、对象被删了、版本涨了，靠什么判定结果还能不能提交？
5. **关掉面板后为什么崩溃**：待提交回调、取消请求与宿主退出的先后顺序该怎么排？

## 解释器与扩展加载

### 核对宿主解释器

DCC 通常内嵌指定版本的 Python，并带自己的模块、动态库与 Qt 绑定。工具启动时先在宿主运行下面的标准库探针，记录解释器路径、完整版本和机器架构。导入目标模块后再输出它的`__file__`，确认实际加载来源。

*查看宿主解释器与机器架构（Python 片段）*

```python
# @title: 宿主解释器探针 | 只依赖标准库，启动时落一份记录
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

`sys.executable` 在嵌入环境里可能是空串或宿主可执行文件的路径，这本身就说明了一件事：你现在跑的不是你 PATH 里的那个 `python`。依赖清单里该钉的是探针输出，而不是你开发机上的 `python --version`。

### 区分模块搜索与动态库加载

导入模块要分两步看。`sys.path`决定能否找到模块文件，本机扩展的 ABI 与依赖则决定文件能否加载。假设系统使用一种 CPython 版本，DCC 使用另一种版本，复制系统的扩展文件到宿主搜索目录，可能从"找不到模块"变成"动态库加载失败"。此时搜索路径已经命中文件，扩展内部绑定的解释器 ABI 仍须在编译或选包阶段与宿主 CPython 版本保持一致。

因此依赖清单应固定宿主版本、PythonABI、平台架构、扩展 wheel、Qt 绑定及依赖库。项目通过受控包目录或启动器注入路径，包内容按哈希固定。宿主升级时在相应环境重新验证导入。混用不同 Qt 绑定还可能带入不兼容对象与事件循环，导入验证需连同 UI 对象创建与事件派发一并实测。

## 宿主上下文与批量数据

### 保留选择与操作模式

某些命令依赖当前选择、模式或活动窗口。批处理若假定用户正选中目标对象，用户改变选择就会把同一脚本作用到另一个对象。工具先按稳定 ID 解析对象，校验类型与编辑状态，再使用显式数据接口修改。确需操作符上下文时，保存、建立并恢复上下文，异常分支也执行恢复。

### 批量传递顶点坐标

高频逐点绑定调用会反复执行类型转换与跨语言跳转。处理一百万顶点时，可先用宿主批量接口读出连续数值数组，在纯数据上计算，再批量写回。计算期间不保留可随编辑失效的宿主内部指针。读出的快照附带场景与对象版本，写回时核对它仍对应同一份几何。

若快照采用每坐标 4 字节的浮点数，一百万顶点的三维位置共 1200 万字节。输入快照和独立输出并存时，光这两块就要约 22.9 MiB。为了省内存把输出改为原地更新，还要确认后台任务独占这份副本。

```python
# @title: memoryview 与切片 | 视图共享存储，切片才独立
from array import array
src = array('f', [1, 2, 3])
view = memoryview(src)
snapshot = src[:]
src[0] = 9
assert view[0] == 9 and snapshot[0] == 1
```

这里 `memoryview` 保留的是对同一存储的访问，切片才给 `array` 创建独立副本。实际元素宽度查 `src.itemsize`。宿主若返回临时视图，还要按其接口约定在允许的线程和有效期内复制。

在宿主线程上按 ID 查找网格，保存选择和模式，再把顶点坐标作为整块数组交给计算函数。

*保存宿主上下文并批量更新顶点坐标（Python 片段）*

```python
# @title: 上下文守卫 + 批量读写 | 异常分支也恢复选择与模式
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

`array("f", ...)` 这一步不能省。如果 `read_positions_flat()` 返回的是 Python 列表，每个浮点都是一个装箱的 `float` 对象，一百万顶点就有三百万个对象——内存和遍历开销都按这个量级算。转成 `array` 后每个坐标就是 4 个连续字节，`dz` 的加法成为纯数值循环。

| 集成环节 | 典型故障现象 | 根因 | 工程对策 |
|---|---|---|---|
| 扩展与 Qt 加载 | 找到模块文件却动态库加载失败或 UI 崩溃 | CPython ABI、平台架构或 Qt 绑定与宿主不一致 | 启动探针核对解释器版本与 `__file__`，按宿主哈希锁定 wheel |
| 上下文与选择状态 | 批处理把修改落到错误对象 | 脚本隐式依赖活动选择或当前窗口状态 | 按稳定 ID 解析对象，校验类型与编辑态，异常分支恢复上下文 |
| 跨语言数据交换 | 百万顶点脚本耗时暴涨 | 高频逐点绑定触发大量跨语言封送与类型转换 | 批量导出连续数值数组计算，再一次性批量写回 |
| 后台计算写回 | 崩溃、写到同名新对象或覆盖人工修改 | 持有裸指针、按显示名称查找或缺少版本比对 | 后台只持数值快照与稳定 ID，主线程核对 `sceneVersion` 与 `meshVersion` |
| 面板关闭与退出 | 关闭工具后后台回调触发宿主崩溃 | 未注销待提交回调，退出后仍调用场景 API | 停止新任务、注销回调，以独立生命周期令牌丢弃过期结果 |

## 后台计算与主线程提交

### 计算任务的执行位置

常规带 GIL 的 CPython 线程通常不能并行执行 CPU 密集字节码。IO 等待或释放 GIL 的原生库可以利用线程，纯 Python 计算可考虑进程，但需要序列化与启动成本。CPython3.13 开始提供可选自由线程构建，是否启用及扩展是否兼容由实际解释器决定。DCC 自身的场景 API 线程亲和约束仍须遵守。

free-thread 构建解决的是"字节码并行"，不解决"宿主 API 能不能多线程调"。这两条限制是独立的，别把 PEP 703 当成可以直接后台改场景的通行证。

### 提交时核对场景和网格版本

把顶点数组交给工作线程之前复制一份，同时保存场景版本、网格标识和网格版本。工作线程只返回新坐标。主线程在同一个编辑事务中核对三个值并写入，避免版本检查和真正修改之间又插入一次编辑。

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

*主线程在提交时重新查找网格，避免后台结果覆盖刚保存的编辑。*

假设后台期间用户删除 42 又导入新网格。只保存显示名称可能命中新对象，裸指针可能已失效。稳定 ID 加版本检查使这份旧结果被拒绝。用户只是修改了顶点，也会改变 mesh 版本，此时直接写回会覆盖人工修改，应重算或使用明确的合并规则。

工作线程只返回计算后的坐标和原版本。写回前，宿主线程还要检查取消令牌。

*在主线程核对快照版本和取消令牌后提交结果（Python 片段）*

```python
# @title: 主线程提交守卫 | 令牌、场景版本、网格版本三重核对后才写回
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

返回的四个字符串不是装饰。它们让"结果被丢弃"变成可统计的事件：`dropped_scene_changed` 比例高说明用户频繁切场景，`dropped_mesh_stale` 比例高说明后台任务太慢，两类问题的修法完全不同。

## 取消、退出与验证

关闭面板先停止新任务，注销待提交回调并请求后台取消，再等待持有快照或文件的工作结束。无法立刻停止的计算可以继续完成，但它的结果必须通过失效令牌被丢弃。宿主退出后仍调用场景 API 的回调，常把正常取消变成崩溃。后台任务生命周期令牌与 UI 面板可见性状态因此应解耦维护。

验收分别测试系统解释器与目标宿主导入、没有活动选择的批处理、计算期间切换场景、删除与重建对象、修改版本和关闭面板。记录实际解释器与模块路径，并核对每次提交接受或拒绝的原因。

## 运行条件

解释器探针只依赖 Python 标准库。场景快照、主线程派发与撤销需要接到实际 DCC 的接口。

## 相关主题

**试一试**　后台 Python 任务算好网格时，用户已关掉原场景。可以直接写回吗？

> [!question]- 展开看推理
> 在宿主允许的线程上重新核对场景身份和请求版本，丢弃过期结果。解释器能执行代码并不保证宿主对象还有效。

**试一试**　把一百万顶点的读取结果从 `list` 换成 `array("f")`，为什么变快的不只是计算本身？

> [!question]- 展开看推理
> 除了遍历时不再逐元素取出装箱的 float，跨语言那一侧也变了：批量接口收到的是连续缓冲加字节数，一次封送就能送达，而不是一百万个独立对象的逐个转换。反过来，如果宿主返回的是一个临时视图，你还得确认它在什么线程、什么有效期内可读。

[[00_知识库说明/知识地图#语言与跨模块调用|返回专题，选择其他读法]]

- [[15_资产与工具管线/编辑器工具的事务与批处理|编辑器工具的事务与批处理]]
- [[16_编程与数据结构/进程与调度|进程与调度]]
- [[16_编程与数据结构/C++工程边界|C++工程边界]]
- [[16_编程与数据结构/CSharp运行模型|C# 运行模型]]
- [[16_编程与数据结构/跨语言接口|跨语言接口]]

## 参考资料

- [PEP703](https://peps.python.org/pep-0703/)　Build Configuration Changes与扩展兼容。
- [Python Extending and Embedding](https://docs.python.org/3.11/extending/index.html)　嵌入解释器与扩展接口。
- [Unity ECS 内存分配器原理详解](https://zhuanlan.zhihu.com/p/378810090)　批量连续数组与跨边界数据交换的对照案例。
