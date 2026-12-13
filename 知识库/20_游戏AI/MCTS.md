# MCTS

蒙特卡洛树搜索（MCTS）用有限次试局估计动作的价值。对手也会尽力获胜，因此选择分支时要分清当前轮到谁。

例如桌上有 4 颗石子，双方轮流拿走 1 颗或 2 颗，拿走最后一颗的人获胜。先手若拿 2 颗，对手可以一次拿完。

先手拿 1 颗就会留下 3 颗。无论对手拿几颗，先手下一轮都能拿完。这个可以穷举的例子也提供了检查搜索结果的依据。

MCTS把已尝试的状态留在树中，每轮从根出发，选择已有分支、扩展一个新动作、模拟到终局，再把收益写回路径。下面始终把收益存成根玩家获胜为+1、失败为−1。例子是确定性、完全信息、双人零和游戏。

## 状态与动作

### 节点的状态与收益视角

节点保存剩余石子数、下一位行动者、父边动作、访问次数N和累计收益W。根节点为`(4,+1)`。执行拿一颗得到`(3,−1)`，下一次执行拿两颗得到`(1,+1)`。剩余为零时停止，胜者是刚刚行动的人，所以终局收益为下一行动者符号的负值。

### 搜索副本与真实局面

搜索树仅在独立状态副本上保存统计量，与真实游戏世界隔离。这里状态是两个整数，子节点直接生成新值。棋盘游戏则需要复制状态或执行动作后撤销。若模拟漏掉撤销一步，后续搜索会从被污染的局面出发，统计量再准确也属于错误状态。合法动作由剩余数量决定：还有一颗时只能拿一颗。

以下参考实现定义搜索树节点结构、合法动作枚举与根视角终局收益（输入为剩余石子数 `stones` ≥ 0 与下一行动者符号 `player` ∈ `{+1, -1}`，终局收益以根玩家胜 +1、负 -1 计）：

```python
# @title: 定义取石游戏的合法动作、终局收益和节点统计 | Python 机制片段
from dataclasses import dataclass, field

def legal_actions(stones: int) -> tuple[int, ...]:
    if stones <= 0:
        return ()
    return (1,) if stones == 1 else (1, 2)

def terminal_value(stones: int, next_player: int) -> float:
    if stones != 0:
        raise ValueError("terminal_value requires stones == 0")
    return float(-next_player)  # 刚拿走最后一颗者获胜，即下一行动者的对手

@dataclass
class Node:
    stones: int
    player: int  # +1 表示根玩家行动，-1 表示对手行动
    action: int | None = None
    visits: int = 0
    wins: float = 0.0
    children: list["Node"] = field(default_factory=list)
    untried_actions: list[int] = field(init=False)

    def __post_init__(self) -> None:
        self.untried_actions = list(legal_actions(self.stones))
```

## 扩展与模拟

节点有合法但尚未建子节点的动作时，先建立一个子节点。本例按动作1、2排序，每轮最多扩展一次，然后从新节点随机选择合法动作直到终局。随机模拟提供的是当前模拟策略下的一次统计样本，其结果反映随机策略下的胜率分布，需要靠后续树扩展逐步逼近双方最优对弈。

第一次搜索扩展根动作1，留下三颗。模拟中对手拿两颗、根玩家拿一颗，根获胜，收益+1。根与动作1子节点都更新为`N=1,W=1`。第二次扩展根动作2，对手拿完两颗，收益−1。根变为`N=2,W=0`，动作2子节点为`N=1,W=−1`。两条路径都只获得一次样本，搜索尚不能因此停止。

## UCT选择

### 利用已有收益与探索新动作

根动作都扩展以后，继续探索需要在已有收益与尚未充分尝试之间取舍。UCT对子节点i计算：

$$S_i=s\frac{W_i}{N_i}+C\sqrt{\frac{\ln N_p}{N_i}}$$

`Np`是父节点访问数，`s`在父节点轮到根玩家时为+1，轮到对手时为−1。两方都最大化S。对手通过负号倾向选择根收益低的分支。探索项始终为正，本例取`C=√2`，与±1的收益尺度配套。未访问动作由扩展优先处理，公式只用于访问数大于零的子节点。

### 对手回合的符号验证

前两轮后，根的两个利用项分别为1和−1，探索项都为`√(2 ln2)≈1.177`，所以第三轮走动作1。到了剩三颗、对手行动的节点，再扩展动作1。模拟中根拿一颗、对手拿完最后一颗，收益−1。动作1根子节点现在累计两次访问、收益0。这一负样本反映出随机模拟会遗漏根玩家后续的正确应对。随着后续子状态继续展开，搜索会在更深层节点中逐步逼近“拿一颗可获胜”的博弈结论。

若把对手处的s写成+1，对手会主动追求根玩家获胜，得到合作式搜索。若在回传中逐层翻转W，又保留这里的s，则收益被翻转两次。根视角存储和选择符号必须作为一套契约使用。

## 完整迭代与回传



沿取消分支和完成分支分别追踪新建的子节点。只有得到完整收益后，父节点才会记录这个动作和本轮访问。

```mermaid
flowchart LR
    Root["根节点 (状态副本)"] --> Sel{"当前节点非终局\n且动作全展开?"}
    Sel -->|"是 (UCT 最大化)"| Child["沿最高 UCT 进入子节点"]
    Child --> Sel
    Sel -->|"否 (存在未展开动作)"| Exp["暂存新子节点与父边\n(尚未挂树)"]
    Sel -->|"到达终局"| Eval["直接读取根视角终局收益"]
    Exp --> Sim["随机模拟到终局\n(检查取消点)"]
    Sim -->|"中途取消"| Drop["丢弃临时节点\n原树保持原状"]
    Sim -->|"完成采样"| Commit["原子挂树并回传路径\n(沿路 N += 1, W += value)"]
    Eval --> Commit
```

*Fig. 01 · 流程图：一次搜索如何选择分支、暂存新节点、模拟到终局并回传收益。*

[完整Python参考实现](../examples/retained_review/mcts/reference.py)把合法动作、状态转移、模拟、UCT和路径回传全部展开。下面是其迭代的执行关系，具体游戏转移在前两节已有定义：

```text
// @title: 记录选择路径并回传对局结果 | 伪代码
// 路径包含起始节点。
从根开始，将根加入路径
只要当前节点非终局：
    // 选择结束后模拟到终局。
    若有未展开合法动作：生成新状态和子节点，加入路径，结束选择
    否则：计算每个子节点UCT，进入最高分节点，加入路径
// 各节点采用相同的胜负符号约定。
从路径末端状态随机执行合法动作，直到石子数为零
value = 终局中下一行动者符号的负值
对路径中的每个节点：N += 1，W += value
```

以下最小机制片段演示根视角 UCT 选择与暂存式单轮迭代（输入为石子状态 `stones`、当前行动者符号 `player` ∈ `{+1, -1}` 及探索系数 `c`，收益统一按根玩家胜 +1、负 -1 计）：

```python
# @title: 按 UCT 选择分支并暂存一次扩展 | Python 机制片段
import math

def select_uct(node, c: float = math.sqrt(2.0)):
    log_np = math.log(node.visits)
    return max(
        node.children,
        key=lambda ch: (node.player * (ch.wins / ch.visits) + c * math.sqrt(log_np / ch.visits), -ch.action),
    )

def run_mcts_iteration(root, rng, is_cancelled) -> bool:
    path, curr, staged = [root], root, None
    while curr.stones > 0:
        if curr.untried_actions:
            act = curr.untried_actions[0]
            staged = Node(curr.stones - act, -curr.player, action=act)
            break
        curr = select_uct(curr)
        path.append(curr)
    stones, player = (staged.stones, staged.player) if staged else (curr.stones, curr.player)
```

从选定节点或暂存子节点的局面模拟到终局。若中途取消，丢弃暂存结果，保留原有访问次数。

```python
# @title: 在模拟完成后挂接新节点并回传收益 | Python 机制片段
    while stones > 0:
        if is_cancelled():
            return False  # 中途取消丢弃暂存节点，防止留下 N=0 子节点
        stones -= rng.choice((1,) if stones == 1 else (1, 2))
        player = -player
    if staged is not None:
        curr.untried_actions.pop(0)
        curr.children.append(staged)
        path.append(staged)
    value = -player
    for n in path:
        n.visits += 1
        n.wins += value
    return True
```

### 路径统计与访问次数

回传更新根在内的每个经过节点，未经过的兄弟保持不变。从全新空根开始时，根访问数等于实际完成迭代数。根非终局且每轮均进入一个根子节点时，根的子节点访问数之和也等于迭代数。若输入本身已是终局，只有根获得回传，子节点总访问数为零，行动接口应返回无合法动作。到达终局节点时直接回传胜负收益，跳过动作生成。若工程使用深度上限，则叶估值也必须使用根视角和相同收益尺度。

固定种子7、120轮的参考运行中，动作1获得116次访问、累计收益110，动作2获得4次访问、累计收益−2。该结果验证了本局面与当前模拟器下搜索收敛到了可胜分支。对于更复杂局面，有限预算内的决策质量仍需单独评测。

## 最终决策与预算

### 按访问次数落子

UCT用于分配下一次试局，所以很少访问的动作可能获得较大探索奖励。实际落子时已经没有后续探索收益，本例选根节点访问次数最多的动作。若某动作访问100次、均值0.8，另一动作访问1次、均值1，单取均值会选中证据最少的那个。工程也可采用明确的温度采样策略，但应将最终行动规则与树内探索分开记录。

### 模拟深度与预算限制

每轮需要状态转移和模拟，长回合游戏的耗时会随模拟深度增加。实时预算先测每轮成本，再限制时间。离线复现固定迭代数、动作顺序、随机种子和随机消费顺序。仅固定种子而按墙钟停止，机器速度仍会改变树的规模。

本例不含机会节点。存在随机事件的游戏需引入独立的机会节点按事件概率采样，将环境随机性与对抗性对手建模分开。隐藏信息游戏还必须从决策者可知状态采样：若搜索直接读取对方暗牌，得到的是不可执行策略。将每种暗牌分别当完全信息游戏搜索也可能产生策略融合，需采用与信息集相符的搜索模型。这些变体会改变状态与采样语义，需要对应重构节点模型与采样器。

## 搜索结果与真实状态

### 提交前复查局面版本

最终动作只有在真实局面仍与搜索根状态一致时才能提交。搜索开始记录局面版本，输出根动作与该版本。异步搜索结束时若版本已推进则直接丢弃过期结果，避免把旧树的合法动作套到新局面。版本比较、合法动作复查和实际落子必须在游戏状态的同一提交入口完成。先比较再异步排队落子，会让两次合法决策都消费同一局面版本。搜索树由该搜索任务独占，超时或取消时先等待任务在检查点退出，再复用其子树或释放节点，避免后台线程继续并发改写已复用的W和N。

### 复用子树与收益换向

动作成功应用后，以匹配的根子节点作为新根并断开旧父引用，保留其统计。如果新根行动者成为新的“根玩家”，则将保留子树全部W取反、所有行动者±1标记也取反，使收益与选择符号继续采用新根视角。直接改根指针而沿用旧视角W，会让下一位行动者追求上一位的胜利。若搜索仍服务原玩家并跨过对手的实际行动后复用，就保留原玩家视角，只沿实际动作继续取子树。若实际状态与该子节点不同，例如出现未建模随机事件，则从实际状态重建根。

复用的访问数已经包含旧搜索贡献，新增迭代数应以本轮根N减去搜索开始时保存的N计算。原子树节点第一次被扩展时，可能从它直接做过一次模拟、没有访问它的任何子节点。因此复用为根后，根N与现有子节点N之和允许相差这份历史叶样本。例如旧节点N=5、子节点合计4，复用后完成3轮并都经过根子节点，得到根N=8、子节点合计7，而本轮确实只完成3轮。保持原始 N 与 W 配对才能维持统计准确。若为了套用空根守恒式强行删减历史 N 而保留 W，会使均值与探索项同时失真。

| 实时接入与复用场景 | 版本与视角处理 | 节点与统计 (N/W) 规则 | 工程防护要点 |
|---|---|---|---|
| 异步结果版本匹配 | 在唯一提交入口比对版本并复查合法性 | 提交根动作后沿匹配子节点切根 | 避免比较与排队落子拆分导致重复消费 |
| 异步结果版本已过期 | 直接丢弃过期结果，等待任务在检查点退出 | 保持真实局面不变，待退出后释放旧树 | 防止旧树动作误落到新局面 |
| 切根并切换根玩家视角 | 断开旧父引用，全子树行动者符号取反 | 全子树 `W` 统一取反，保留原始 `N` | 防止新行动者继续追求原玩家胜利 |
| 跨对手行动后同视角复用 | 保持原玩家视角，沿实际动作下沉取子树 | 保留历史 `N` 与 `W` 配对，差值计本轮增量 | 出现未建模随机事件时直接重建根 |
| 预算超时或中途取消 | 在模拟检查点中止，等待清理完成后再复用 | 丢弃未挂树的暂存子节点，跳过本次回传 | 杜绝树中残留 `N=0` 子节点触发除零 |

### 超时取消与空树处理

时间预算在迭代边界检查，当前正在进行的模拟也设定深度或取消检查点。中止一轮时放弃半条路径，仅在获得完整终局收益后才执行回传，避免把未完成样本默认记作平局写入N。

本页的实时接入将本轮新扩展的节点和父边暂存在搜索任务内，直到得到完整收益才把该边挂入树、从未展开动作集合移除该动作，并完成整条路径的N/W回传。取消发生在此之前就丢弃临时节点，原树不变。提交阶段作为不处理中途取消的短临界步骤完成后，再响应下一检查点。

若提前把新节点挂树，却在取消时只跳过回传，会留下N=0的已展开子节点，后续UCT便可能除零。这也要求复用子树必须等待当前任务完成取消清理。

当迭代数为零且子节点列表为空时，直接返回按稳定编号排序最小的首个合法备用动作。UCT与最终访问数平局时按稳定动作编号选择，以免相同状态和随机种子因容器遍历顺序改变决策。

以下机制片段演示最终动作的版本化提交入口、零迭代回退以及切根复用时的全子树视角翻转（输入为搜索根 `root`、搜索起始局面版本 `search_ver`、真实世界对象 `world` 与是否切换根视角标记 `flip_perspective`）：

```python
# @title: 按访问次数选动作并定义子树收益换向 | Python 机制片段
def flip_subtree_perspective(node: Node) -> None:
    stack = [node]
    while stack:
        cur = stack.pop()
        cur.player = -cur.player
        cur.wins = -cur.wins  # 保持 N 与 W 配对，同步翻转收益与行动者符号
        stack.extend(cur.children)

def choose_final_action(root: Node) -> int | None:
    if root.stones <= 0:
        return None
    if not root.children:
        return root.untried_actions[0]  # 零迭代时返回稳定编号最小合法动作
    best = max(root.children, key=lambda ch: (ch.visits, -ch.action))
    return best.action
```

实际落子前还要确认局面版本与搜索开始时一致。若下一轮以对手为根玩家，复用的统计也要切换视角。

```python
# @title: 核对真实局面并以匹配的子节点为新根 | Python 机制片段
def commit_and_reroot(root: Node, search_ver: int, world, flip_perspective: bool):
    if world.version != search_ver:
        return None, None  # 版本已推进，直接丢弃过期搜索结果
    action = choose_final_action(root)
    if action is None or action not in legal_actions(world.stones):
        return None, None
    world.apply_action(action)  # 在唯一提交入口同步完成复查与落子
    matched = next((ch for ch in root.children if ch.action == action), None)
    if matched is None or matched.stones != world.stones:
        return action, Node(world.stones, +1 if flip_perspective else world.player)
    if flip_perspective:
        flip_subtree_perspective(matched)
    return action, matched
```

## 实现与证据

运行 `python 知识库/examples/retained_review/mcts/test_reference.py` 检查120轮访问守恒、已知可胜动作、终局回报与固定种子重放。实现使用Python标准库，输入是初始石子数、迭代数和种子，输出根树和逐轮路径。它是完整微型游戏搜索，不包含大型棋盘、隐藏信息或实时预算质量测量。原有[UCT选择检查](../examples/revision_16_21/test_review_reference.py)继续覆盖根最大化、对手最小化和未访问优先。

## 相关主题

- [[20_游戏AI/游戏AI决策模型]]
- [[16_编程与数据结构/图搜索]]
- [[20_游戏AI/群体战术信息]]
- [[20_游戏AI/游戏强化学习]]

## 参考资料

- [Browne等：MCTS综述](https://repository.essex.ac.uk/4117/)：树搜索、随机模拟与变体的文献入口。本页石子例和代码为独立教学实现。
- [Kocsis与Szepesvári：Bandit Based Monte-Carlo Planning](https://www.cs.utexas.edu/~shivaram/readings/b2hd-KocsisSzepesvari2006.html)：UCT原论文入口。
