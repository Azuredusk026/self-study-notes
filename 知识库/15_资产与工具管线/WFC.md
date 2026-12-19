# WFC

*[[00_知识库说明/知识地图#程序化生成与拼接|程序化生成与拼接专题]]　·　入门读 [[15_资产与工具管线/程序化资产生成|程序化资产生成]]*

用预制房间拼地图，单独看每个房间都没问题，拼在一起却可能让门正对墙。**波函数坍缩**（Wave Function Collapse，WFC）把每格还可以放的模块记成集合。确定一个房间后，邻格先排除接不上的模块，再把限制传给更远的格子。

假如右格有四种候选，只有两种向左开门，左格一旦确定向右开门，右格就只剩这两种。若上方的邻居又排除了它们，求解器得撤回一次选择，或在预算内重新生成。

## 模块选择与邻接约束

给每种模块的四条边标出门、墙等接口。对每个方向预先列出允许相邻的模块，旋转后的模块也按实际朝向登记。这样，把一个格子确定成“向右开门”以后，只要查表就能判断右侧还有哪些选择。三维房间则把边换成六个面。

### 求解流程

输入是允许的模块及邻接规则。观察一次选择怎样缩小周围格子的候选集，以及候选耗尽时求解器如何处理。

*按邻接规则逐格选择模块并处理矛盾*

```text
1. 确定 Pattern 集合      每个单元可能填充的所有模块
2. 初始化网格            每个单元的候选集 = 全部 Pattern
3. 施加预设与边界约束，然后对所有单元传播到稳定。空集合立即判为矛盾
   初始化不确定度        无权重时可用候选数。加权时用熵
4. 循环，
     选择尚未确定且熵最小的单元  优先处理约束较强的位置
     从候选集中随机取一个   可按权重控制倾向
     传播约束             更新邻居候选集，递归直到稳定
   直到所有单元候选数为 1（成功）或出现候选数为 0（矛盾）
5. 矛盾时换种子重来，或回退到上一步
```

最小熵启发式优先处理选择余地较小的单元。在各候选等权时，候选越少，熵越低。先填自由度高的单元可能让矛盾很晚才暴露，具体收益取决于规则和输入。

传播持续执行直到所有单元的候选集合达到不动点。只要某单元候选集发生缩减（即使仍剩多项），都可能令邻居失去兼容选项，因此必须将发生变化的单元重新入队传播。数独求解器也可以加入更强的约束传播，具体传播范围由约束决定。

C++ 示例用 64 位掩码保存每格的候选。所有权重都应为正，熵相同的格子使用固定随机流打破平局。

*定义候选掩码并初始化平局处理（C++ 片段）*

```cpp
struct WfcGrid {
    int width, height;
    std::vector<uint64_t> domain;   // 每格以 64 位掩码表示剩余候选 Pattern
    std::vector<float> weights;     // 正权重表 w_a > 0，用于熵与抽样
};

int pick_min_entropy_cell(const WfcGrid& g, std::mt19937_64& rng) {
    int best_cell = -1;
    double best_score = std::numeric_limits<double>::infinity();
    std::uniform_real_distribution<double> tie_jitter(0.0, 1e-6);
```

每一位对应一个候选模块。扫描格子时先区分空集合与已确定的格子，再用剩余候选的权重计算熵。

*选出下一次需要确定模块的格子（C++ 片段）*

```cpp
    for (int i = 0; i < g.width * g.height; ++i) {
        uint64_t m = g.domain[i];
        if (m == 0 || (m & (m - 1)) == 0) continue;  // 跳过空集或已坍缩单元
        double sum_w = 0.0, sum_w_log_w = 0.0;
        for (uint64_t bits = m; bits; bits &= bits - 1) {
            int p = std::countr_zero(bits);
            double w = std::max(static_cast<double>(g.weights[p]), 1e-6);
            sum_w += w;
            sum_w_log_w += w * std::log(w);
        }
        double entropy = std::log(sum_w) - sum_w_log_w / sum_w;
        double score = entropy + tie_jitter(rng);  // 稳定随机流打破等熵平局
        if (score < best_score) { best_score = score; best_cell = i; }
    }
    return best_cell;
}
```

先看空集合触发的回溯，再看所有格子都确定后执行的可达性检查。接口逐对吻合时，房间仍可能分成两个互不连通的区域。

```mermaid
flowchart TD
    Init["初始化网格与预置边界约束"] --> Prop0["全网格入队执行首次一致性传播"]
    Prop0 --> HasEmpty{"是否存在候选集为空的单元"}
    HasEmpty -->|"是"| Contra["判定矛盾，回溯状态或换种子重试\n(受最大重试上限约束)"]
    HasEmpty -->|"否"| AllFixed{"是否所有单元候选数均为 1"}
    AllFixed -->|"是"| Global["执行全局可达性与连通性校验"]
    Global -->|"通过"| Output["输出确定性合法布局"]
    Global -->|"失败"| Contra
    AllFixed -->|"否"| Pick["选取未确定且熵最小的单元\n(平局由稳定随机流打破)"]
    Pick --> Collapse["按权重抽样坍缩为单一模式"]
    Collapse --> PropLocal["将该单元入队向邻域传播并集约束"]
    PropLocal --> HasEmpty
```

*首次传播检查预置条件，每次选择后更新邻域，最终布局还需通过全局约束。*

## 候选集合传播

设格子 i 的候选集合为 $S_i$，朝方向 d 的兼容表 `allowed[d][a]` 给出模块 a 允许的邻居模块。传给邻居 j 的候选上界是所有剩余模块兼容集合的并集。

*合并允许的邻接模块并向相邻格子传播约束（伪代码）*

```text
queue = all cells  // 首次传播。后续坍缩从候选发生变化的单元开始
while queue not empty:
    i = pop(queue)
    for direction d and neighbor j:
        support = union(allowed[d][a] for a in candidates[i])
        reduced = candidates[j] intersect support
        if reduced is empty: return contradiction
        if reduced != candidates[j]:
            candidates[j] = reduced
            push(queue, j)
```

设左格候选{A,B}，其允许的右邻居分别为{X}、{Y}，右格当前为{X,Y,Z}。传播先取并集{X,Y}，删去 Z。若误用交集，会得到空集并报告假矛盾。左格以后确定为 A，再把右格缩为{X}。候选减少即应入队，即使右格还剩两个候选，它也可能使更远的格子失去支持。

例如左格还可能是“门”或“墙”，右格可保留与任一选项兼容的模块。左格确定成“门”后，右格中只与墙兼容的项立即删除。首次传播把全部格子入队，并先施加预置入口与边界规则。即使没有预置，也可能存在初始候选得不到任何邻居支持的情况。两个相邻格子都只有模块 A，而 A 不允许相邻 A，应在首次传播中报告矛盾。随后每次坍缩只把改变的格子入队，传播稳定后再选择下一个未确定格子。

权重 $w_a>0$ 时，熵可计算为 $H=\log W-\sum_a w_a\log w_a/W$，其中 $W=\sum_a w_a$。选择时按 $w_a/W$ 抽样。平局按稳定随机流打破。局部邻接合法仅约束相邻模块兼容，入口与出口的全局连通性需在坍缩完成后另做全局图搜索验证，失败时转入有上限的回溯或重试。

在 Python 中直接使用集合更容易看清传播过程。`allowed[dir][tile]` 保存对应方向上允许的邻居，`weights` 给出各模块的正权重。

*计算加权熵并初始化待传播队列（Python 片段）*

```python
from collections import deque
import math

def cell_entropy(candidates: set[int], weights: dict[int, float]) -> float:
    total_w = sum(weights[t] for t in candidates)
    sum_w_log_w = sum(weights[t] * math.log(weights[t]) for t in candidates)
    return math.log(total_w) - sum_w_log_w / total_w

def propagate(candidates: list[set[int]], neighbors: list[list[tuple[int, int]]],
              allowed: dict[int, dict[int, set[int]]], seed_cells: list[int]) -> bool:
    queue = deque(seed_cells)
    in_queue = set(seed_cells)
```

每取出一个格子，就要核对邻格的候选是否仍有支持。候选减少的邻格会继续影响更远的位置。

*传播候选集合的变化并报告空集合（Python 片段）*

```python
    while queue:
        cell = queue.popleft()
        in_queue.discard(cell)
        for direction, nb in neighbors[cell]:
            # 对当前格所有剩余候选的兼容集合求并集，作为邻居的合法上界
            support = set().union(*(allowed[direction][t] for t in candidates[cell]))
            reduced = candidates[nb] & support
            if not reduced:
                return False  # 出现空候选集，触发矛盾分支
            if len(reduced) < len(candidates[nb]):
                candidates[nb] = reduced
                if nb not in in_queue:
                    queue.append(nb)
                    in_queue.add(nb)
    return True
```

### 删除一个候选，哪些计数跟着变

[原实现的 `Ban` 与 `Clear`](https://github.com/mxgmn/WaveFunctionCollapse/blob/master/Model.cs)给每个候选按方向保留仍能配对的邻居数。假设右格的门能接左格的直廊或弯廊，墙只能接封闭房间。左格禁掉直廊，门的支持数从 2 变成 1，还能保留。再禁掉弯廊，支持数归零，右格的门也要删除，并把这次删除送去影响下一格。重复处理同一次删除就会过早封门。

熵也能跟着删除更新。把 $p_i=w_i/W$ 代进 $-\sum p_i\log p_i$，展开对数后得到 $\log W-L/W$，其中 $L=\sum w_i\log w_i$。每次只扣掉被删项对这两个和的贡献。试给三个候选权重 8、1、1，删掉最常见的那个，熵从约 0.64 升到 0.69。候选更少，选择却更均匀。若用优先队列挑格子，熵增大也得更新，空集合则直接报告矛盾。

## 从局部拼接到全图连通

- **权重**。给模式加权可以控制内容倾向，例如让走廊比房间更常出现，避免结果呈现均匀的噪声感。
- **预设约束**。生成前先固定入口、出口和必经房间，让这些单元各保留指定模块。传播若使它们失去可行解，求解器就报告矛盾。
- **矛盾处理**。矛盾属于约束求解中的正常分支，实现必须设定最大重试次数，超出上限后立即明确报错终止。
- **确定性**。种子加重试序号共同决定随机流，同样的输入必须得到同样的输出，否则无法复现问题。

| 机制维度 | 控制目标 | 关键实现要点 | 常见失效或边界表现 |
|---|---|---|---|
| 模式权重 | 调节空间风格分布 | 权重进入熵公式 $H$ 与抽样概率 $w_a/W$ | 极端权重压低局部自由度，增加局部矛盾率 |
| 预设与边界约束 | 注入入口、出口与必经路径 | 初始阶段固定单元候选集并立刻全格传播 | 预设间隐含冲突在首次传播即触发无解 |
| 最小熵启发式 | 优先收缩最受限位置 | 计算加权香农熵，平局使用稳定随机流 | 复杂长程规则下仍可能步入局部死胡同 |
| 矛盾回溯与重试 | 保证有限预算内终止 | 保存快照回退或按 `(seed, retry)` 重启 | 缺少最大重试上限时面对无解输入会死循环 |
| 全局连通后验校验 | 保证关卡语义可玩性 | 局部邻接合法后追加 BFS/寻路连通检查 | 仅依赖邻接表易产生孤岛房间或封闭回廊 |

WFC 适合规则固定、模块数量庞大的重复性空间堆叠。由于算法仅约束局部邻接合法性，全局叙事结构与关卡可玩性仍需在更高层级单独设计。

固定入口和出口后，用广度优先搜索检查两者能否连通。失败时按基础种子和重试次数重新生成，达到上限就报告失败。

*初始化入口到出口的广度优先搜索（Python 片段）*

```python
from collections import deque
import random

def check_entry_exit_connected(tiles: list[int], neighbors: list[list[tuple[int, int]]],
                               passable: set[int], entry: int, exit_cell: int) -> bool:
    if tiles[entry] not in passable or tiles[exit_cell] not in passable:
        return False
    visited, queue = {entry}, deque([entry])
    while queue:
        cur = queue.popleft()
        if cur == exit_cell:
            return True
```

队列中只保留等待访问的格子。搜索无法抵达出口时，外层循环还可以在预算内换种子重新生成。

*检查邻格通行性并限制重新生成的次数（Python 片段）*

```python
        for _, nb in neighbors[cur]:
            if nb not in visited and tiles[nb] in passable:
                visited.add(nb)
                queue.append(nb)
    return False

def solve_with_budget(base_seed: int, max_retries: int,
                      presets: dict[int, int], run_once) -> tuple[list[int] | None, int]:
    for retry in range(max_retries):
        # 种子与重试序号绑定，固定任意一次重试的随机序列与复现路径
        rng = random.Random(f"{base_seed}:{retry}")
        result = run_once(rng, presets)
        if result is not None:
            return result, retry
    return None, max_retries
```

## 验证方法

固定种子核对布局，逐边验证邻接规则。不可满足输入应在有限预算内报告失败，预置入口和出口另检查全局可达性。最小熵属于启发式策略，在复杂规则下仍可能步入矛盾分支。

## 相关主题

**试一试**　每对相邻房间的门都对齐，入口和出口一定连通吗？

> [!question]- 展开看推理
> 局部规则允许两个互不连通的环。生成后从入口遍历，确认出口可达。

[[00_知识库说明/知识地图#程序化生成与拼接|返回专题，选择其他读法]]

- [[15_资产与工具管线/程序化资产生成|程序化资产生成]]
- [[16_编程与数据结构/图搜索|图搜索]]

## 参考资料

- [mxgmn Model.cs](https://github.com/mxgmn/WaveFunctionCollapse/blob/master/Model.cs)　`Clear` 初始处理无邻居支持的模式，`Propagate` 继续传播。本文集合伪代码用全格入队实现首次一致性检查。

- [mxgmn WaveFunctionCollapse](https://raw.githubusercontent.com/mxgmn/WaveFunctionCollapse/master/README.md)　Algorithm。观察、最小熵、传播与矛盾。本页显式邻接模型为独立简化实现。
