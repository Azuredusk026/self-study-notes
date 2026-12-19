# 游戏AI导航

*[[00_知识库说明/知识地图#寻路与避障|专题与自测 · 寻路与避障]]*

寻路找到了穿过窄门的路线，守卫仍可能停在门前。要区分通道是否还连通、角色能否避开邻居，以及控制器实际走了多远。这三件事分别归属于离散的搜索、连续的速度规划与物理的位移求解，混在一起谈就会得到「有路却走不动」「能走却撞人」「走了却没到位」这类说不清原因的抱怨。

先把量纲固定下来：几何用世界米，速度用米/秒，逻辑步以秒计；守卫半径 $r$、身高、台阶高度、坡角都以世界尺度表示，**可行走半径**只在烘焙阶段消耗一次，运行时不再重复扣减。一次导航要真正落地，会依次遇到五个必须分开处理的关卡：

1. **地图到底给身体留了多宽的路**：窄门是按半径侵蚀过一遍的，谁再扣一次半径，门就消失了。
2. **搜索代价与启发下界能不能自洽**：传送门、地形代价倍率一旦参与，直线距离就不一定是下界。
3. **异步搜索结果回到主线程时地图已经变了**：只读快照解决了搜索过程的一致性，没解决「结果还算不算数」。
4. **调用成功、找到目标、完整取回走廊是三件事**：`DT_PARTIAL_RESULT` 与 `DT_BUFFER_TOO_SMALL` 都在成功状态下发生。
5. **转向要提前减速，遇人要让行，遇坡要换预算**：走廊几何、邻居避让、支撑运动三套约束各有各的边界。

## 从地图上的路到角色的一步

先把整条链路走一遍，再逐个拆。

例如门洞宽 1.2 m，守卫半径 0.4 m。单人通过时，扣除直径还剩 0.4 m。若两名同样大小的守卫并排通过，至少需要 1.6 m。

两人各自都有路径，但要错开过门时间。若等待时门已关闭，还要重新检查路线版本。

导航先在适合角色体型的表面上搜索一串相邻多边形，得到一条有宽度的走廊。跟随器从中选择转向点，算出期望速度。局部避障根据邻居的运动修正速度，角色控制器再沿实际身体形状扫掠。只有控制器反馈的位置跨过门槛，导航才把这道门记作已经通过。

在纸上画一道门，再在门前 1 米处画一条起跑线。让守卫沿直线走，每秒想走 2 米，每隔半秒记一次位置。假设这一段已经完成加速，暂时忽略转弯和制动。给他三次机会，每次都从同一条线出发。把门槛记作 0，门前的位置记作负数。

| 半秒内发生的事 | 跟随路线时想走多快 | 避开邻居后请求多快 | 控制器实际停在哪里 |
|---|---|---|---|
| 门开着，前面没人 | 每秒 2 米 | 每秒 2 米 | 0 米，刚到门槛 |
| 另一人先过，守卫原地等 | 每秒 2 米 | 0 | −1 米，仍在起跑线 |
| 送出速度后门板落下，碰撞让守卫只走了 0.6 米 | 每秒 2 米 | 每秒 2 米 | −0.4 米，停在门前 |

最后一次若直接拿请求速度乘以时间，纸上的守卫已经到了门槛，画面里的守卫还差 0.4 米。下一步再从纸上那个位置转弯，就可能朝门框走。把下一次计算的起点改成控制器报告的脚下位置，路线和人物才会重新对上。

第二次可以让先过门的人离开，观察[[20_游戏AI/局部避障|局部避障]]何时允许后面的人继续走。第三次即使把邻居全移走也走不动，要检查门的状态何时传给寻路系统，以及[[20_游戏AI/导航动作交接|旧路线何时停用]]。如果连第一趟都没有路线，再回到下面的可行走空间，量一量地图给守卫留了多宽的路。

```mermaid
flowchart TD
    Bake["场景几何与体型参数\n(NavMesh 烘焙与版本)"] --> Proj["起终点投影与姿态验证\n(导航目标投影)"]
    Proj --> Query["异步 A* 走廊搜索\n(保存瓦片 / 门 / 目标读集)"]
    Query --> Adopt{"采用入口核对版本?\n(导航动作交接)"}
    Adopt -->|"门状态或目标版本变更"| ReQ["拒绝旧候选并登记新查询"]
    Adopt -->|"版本匹配且资源空闲"| Funnel["门户漏斗、圆弧与前瞻速度表\n(路径跟随)"]
    Funnel --> Vel["首选速度与 ORCA 避障求交\n(局部避障 / 移动支撑与速度反馈)"]
    Vel --> Bound["走廊边界、制动包络与跨坡面交接\n(导航边界与坡面交接)"]
    Bound --> Ctrl["Character Controller 物理扫掠\n(回传实际脚点、支撑与步末速度)"]
    Ctrl -->|"中途失效或持续阻塞"| ReQ
    Ctrl -->|"到达目标站位"| Hold["提交到达并按需交接站位保持\n(导航动作交接)"]
```

*找到路径后，角色还要避开邻居并通过碰撞检查。只有脚下的实际位置越过门槛，才能确认已经通过。*

## 可行走空间

链路走通之后，回到源头看「能走哪些地方」这件事。

半径 0.4 m 的守卫走过 1.2 m 宽的门，中心能横向移动的范围只有 0.4 m。若网格已经按这个半径向内收缩，再从每边扣一次半径，原本可通行的门就会消失。[[20_游戏AI/NavMesh|NavMesh]]说明半径、净高和台阶高度如何换算成体素。

## 路径与移动执行

有了可行的表面，下一步是把「哪块地能站」变成「具体站到哪个点」。

### 交互目标与导航投影

守卫要到门边开锁，锁孔本身在门板上，走到离锁孔最近的地面点可能隔着门。先在允许接近的一侧找有身体净空、手又够得到锁的站位，再把这些站位交给搜索。[[20_游戏AI/导航目标投影|导航目标投影]]给出候选脚点和探头检查。

#### 连续区域的数值推演

若门边允许站在一小片区域，中心被挡住仍可能从侧面伸手。先裁掉朝向、距离和遮挡不合格的部分，再从剩下的区域选点。[[20_游戏AI/导航目标投影#连续区域的数值推演|导航目标投影 · 连续区域的数值推演]]用挡板说明为什么视线能穿过的空隙未必容得下手。

### A* 与启发函数

终点确定之后，才轮到搜索。导航把多边形邻接、门与网格外连接交给A*，边代价表示本次查询采用的距离、时间或地形成本。启发式按这些代价构造下界，传送连接也参与判断。估价公式、重开节点、网格距离与过期堆条目的处理统一见[[16_编程与数据结构/图搜索#A*|图搜索 · A*]]。

假设普通路段每米至少花 1 点成本，两处相距 10 m。只要边长和启发函数用同一组位置量距，直线距离 10 m 就给出成本下界。若两处能用成本 2 的传送门连接，继续估计 10 就会高估。例中遇到这类捷径时退回零启发，传送边的计费长度由连接配置提供。

### 搜索实现与导航约束

启发式确定之后，剩下的就是把导航特有的规则塞进一个通用图搜索接口里。

[[16_编程与数据结构/图搜索#A* 主循环|图搜索 · A* 主循环]]处理候选队列。导航层只需提供允许通过的边和非负成本。下例假设区域编号已校验，普通边的距离以世界米计。

*定义导航边的通行条件和查询过滤参数（C++ 片段）*

```cpp
// @title: 导航边与查询过滤 | 通行性、代价倍率与启发下界开关
struct NavEdge {
    uint32_t toPoly;
    uint32_t areaType;
    float metricLength;     // 门户中心间世界距离 (m)
    bool isOffMeshLink;     // 跳跃 / 电梯 / 传送等网格外连接
    bool passableNow;       // 门锁与动态连通性当前状态
};

struct NavQueryFilter {
    float areaCostScale[8]; // 各地形区域代价倍率 (>= 1.0f)
    float minAreaScale;     // 全局最小倍率，保证启发式下界可采纳
    bool allowOffMeshLinks;
    bool hasTeleportShortcut;
};
```

门状态决定某条边能否进入搜索。区域代价和跨区捷径还会改变启发函数可采用的成本下界。

*计算导航边代价与启发函数下界（C++ 片段）*

```cpp
// @title: 边代价与启发下界 | 不可通行边返回无穷代价
float evaluateNavEdgeCost(const NavEdge& edge, const NavQueryFilter& filter) {
    if (!edge.passableNow) return std::numeric_limits<float>::infinity();
    if (edge.isOffMeshLink && !filter.allowOffMeshLinks) {
        return std::numeric_limits<float>::infinity();
    }
    return edge.metricLength * filter.areaCostScale[edge.areaType];
}

float admissibleHeuristic(Vec3 polyPos, Vec3 goalPos, const NavQueryFilter& filter) {
    if (filter.hasTeleportShortcut) return 0.0f; // 含传送捷径时启发下界退化为 0
    return length(goalPos - polyPos) * filter.minAreaScale;
}
```

### 寻路结束后怎样判断路线是否仍然可用

搜索跑完不等于结果还能用。查询 Q7 读取门 D 的版本 8，回到主线程时门已经关闭，版本变成 9。这条走廊只能解释搜索时的地图。若变动发生在未读取的远处瓦片上，当前路线可以保留。

下面假设调用方已核对请求、尝试号、角色体型与过滤规则。即使瓦片、门和目标的版本都一致，旧动作占用控制器时仍需等待。等待结束后再按实际脚点和最新版本检查一次。

*用查询版本记录核对异步走廊（C++ 片段）*

```cpp
// @title: 走廊采用前的版本核对 | 目标 / 瓦片 / 门 / 控制器空闲四检
struct VersionStamp { uint32_t id; uint64_t version; };

struct CorridorCandidate {
    uint64_t queryId;
    float agentRadiusM;                    // 本次查询绑定的角色体型半径 (m)
    std::vector<uint32_t> polyCorridor;    // 相邻可行走多边形序列
    std::vector<VersionStamp> tileVersions;
    std::vector<VersionStamp> doorVersions;
    uint64_t targetVersion;
};

enum class CorridorAdoptResult { Adopted, StaleTileOrDoor, StaleTarget, ResourceBusy };

CorridorAdoptResult adoptCorridor(const CorridorCandidate& cand, const NavWorldState& world,
                                  uint64_t latestTargetVersion, bool controllerIdle) {
    if (cand.targetVersion != latestTargetVersion) return CorridorAdoptResult::StaleTarget;
    for (const auto& tv : cand.tileVersions) {
        if (world.tileVersion(tv.id) != tv.version) return CorridorAdoptResult::StaleTileOrDoor;
    }
    for (const auto& dv : cand.doorVersions) {
        if (world.doorVersion(dv.id) != dv.version) return CorridorAdoptResult::StaleTileOrDoor;
    }
    if (!controllerIdle) return CorridorAdoptResult::ResourceBusy;
    return CorridorAdoptResult::Adopted;
}
```

### 搜索返回成功，为什么走廊只到门前

版本核对通过之后，还有一层更常被忽略的坑：状态码。调用返回成功，不代表拿到了完整路径。

[Detour 1.6.0 的 `findPath`](https://github.com/recastnavigation/recastnavigation/blob/v1.6.0/Detour/Source/DetourNavMeshQuery.cpp#L1148-L1166)在搜索中保存启发距离更小的候选 `lastBestNode`。搜索结束先沿父指针取回路径，若最后找到的节点并非目标，再叠加 `DT_PARTIAL_RESULT`。输出缓冲放不下整条路径还会有 `DT_BUFFER_TOO_SMALL`。调用成功、找到目标、完整取回走廊是三个判断。

```text
入口 A ── B ── C ── D 目标
门在 C 与 D 之间关闭      搜索只到 C，返回 A B C
门开着，数组只有三个位置  搜索到达 D，返回 A B C
```

两次打印出的多边形序列一样。第一次应检查门的通行条件与搜索预算，第二次先扩大结果数组。下面的 C++ 片段要求拿到完整路径，需包含 Detour 的 `DetourNavMeshQuery.h`，假设 `path` 来自本次查询且 `endRef` 仍有效。

```cpp
// @title: 完整路径判定 | 成功 + 非部分 + 非缓冲不足 + 末节点为目标
bool reachesGoal(dtStatus status, const dtPolyRef* path,
                 int count, dtPolyRef endRef) {
    return dtStatusSucceed(status) && count > 0 &&
           !dtStatusDetail(status, DT_PARTIAL_RESULT) &&
           !dtStatusDetail(status, DT_BUFFER_TOO_SMALL) &&
           path[count - 1] == endRef;
}
```

允许先走一段时，把 C 上的临时终点和 D 上的交互站位分开记录。到 C 只触发续查。即使走廊已经含 D，能否开门还要看控制器最终交回的脚点和朝向。这样就能沿[[20_游戏AI/路径跟随|路径跟随]]和[[20_游戏AI/导航动作交接|动作交接]]分别定位“有路走”和“已经到达”。

## 路线几何与速度规划

拿到一条完整走廊之后，问题从「哪条路」变成「沿这条路怎么走」。

相邻多边形的公共边称为**门户**。沿多边形中心走会在宽走廊里左右摆动，**漏斗算法**把各扇门户当作可通过的区间，只在视线无法再贯穿这些区间时留下转角。

如果角色要在转角停下，当前速度为 4 m/s，最大减速度为 2 m/s²，匀减速需要 4 m。再留 0.1 秒的控制延迟，还要多走 0.4 m。即使前方无人，跟随器也应在距离转角 4.4 m 时开始制动。[[20_游戏AI/路径跟随|路径跟随]]进一步处理圆角、短直线和相邻弯道的速度限制。

## 遇到邻居和坡道时怎样调整速度

路线和时间预算都有了，现实里还会被两样东西改写：别人，和脚下会动的地面。

两人迎面来时，[[20_游戏AI/局部避障|局部避障]]会排除短时间内相撞的速度。窄门两侧没有绕行余地，双方对称减速后仍可能互相等待。可以让一人先退到宽处，等另一人通过再恢复前进。重算同一条最短路无法决定谁先让行。

若门前是传送带，站在原地的人也会被送向门框。[[20_游戏AI/移动支撑与速度反馈|移动支撑与速度反馈]]把相对运动换到世界坐标。即使步末位置仍在走廊内，中途转动的平台也可能带着人越界。[[20_游戏AI/导航边界与坡面交接|跨越坡面边界]]检查整段轨迹和下一次停车所需的空间。

## 走廊版本与可执行性

执行途中地图继续变化，所以版本核对不是一次性的动作，而是要贯穿整段行走。

开门时采用 Q7，走到一半门才关闭，执行器要先停发沿旧路线的前进请求并制动。新查询可以并行开始。等控制器交回移动权，角色可能已被平台带离起点，需要重验新路线能否从当前位置接入。

## 根据实际位移判断角色走到了哪里

版本都对、速度也合理，最后仍要拿控制器的实测结果对账。

假设下一步计划前进 0.3 m，碰撞后只走了 0.05 m，门槛距起点 0.2 m。此时门户索引保持不变。[[18_游戏物理与模拟/Character Controller|Character Controller]]解释剩余位移去了哪里，[[20_游戏AI/导航动作交接|从寻路到站稳]]根据多步反馈区分暂时等待、持续阻塞和已到达。

守卫到门边后还要站稳才能开锁。移动完成时，保持站位的动作可以接管移动器。若随后被人挤开，先暂停依赖站位的交互，等实际位置和速度重新满足条件再继续。

## 验证方法

- **A* 最优性**　固定图、边代价和起终点，对比 Dijkstra 与可采纳启发函数的 A*。路径成本必须相等。不同的最优路径可以有相同成本。
- **启发函数分档对比**　$h=0$、精确 $h$、加权 $h$ 各跑一次，记录扩展节点数与路径成本，确认加权换来的速度提升幅度与最优性损失。
- **NavMesh 体检**　在预期可行走测试区域采样，再比较地面命中与 NavMesh 覆盖。障碍与不可达区域按标记预期排除。沿多边形边随机采样做胶囊扫掠，确认没有穿墙缺口。
- **烘焙参数回归集**　固定一组测试关卡（窄门、台阶、斜坡、断桥），每次改参数跑一遍并对比连通区域截图。
- **漏斗正确性**　输出路径的每一段必须完全位于走廊多边形并集内，将线段与门户及多边形边界求交，检查整段覆盖。端点或有限采样点在内部只是辅助检查。
- **避障压测三场景**　对称迎面、窄门对冲、环形围堵，固定种子运行并统计死锁次数与平均绕行时间，作为避障参数的回归基线。
- 分帧调度下统计单帧寻路耗时峰值，超预算时确认是扩展节点上限生效还是请求被直接截断。

以下参考实现用于导航回归校验中的启发函数分档对比与分帧扩展预算诊断（输入为同一测试图上的基准 Dijkstra 成本、各权重运行结果及单帧节点预算 `node_budget`）。

*对照最短路基准检查路径成本和每帧扩展预算（Python 片段）*

```python
# @title: 启发分档回归 | 比对基准成本、扩展节点数与预算状态
from dataclasses import dataclass

@dataclass
class SearchAudit:
    label: str           # 如 "h=0" / "admissible_h" / "weighted_1.5"
    path_cost: float     # 路径总代价 (与边代价单位一致)
    expanded_nodes: int
    budget_exhausted: bool

def audit_heuristic_tiers(dijkstra_cost, runs, node_budget, eps=1e-5):
    report = []
    for r in runs:
        optimal_match = abs(r.path_cost - dijkstra_cost) <= eps
        status = "budget_cap" if r.budget_exhausted else "completed"
        if r.expanded_nodes > node_budget:
            status = "budget_overflow"
        ratio = r.path_cost / dijkstra_cost if dijkstra_cost > 0.0 else 1.0
        report.append({
            "tier": r.label,
            "expanded": r.expanded_nodes,
            "cost_ratio": round(ratio, 4),
            "optimal_match": optimal_match,
            "status": status,
        })
    return report
```

搜索实验比较路径成本和扩展节点数。要判断门口拥堵的原因，还需在同一场景记录让行顺序、实走距离与等待时间。图搜索的结果无法单独预测通行耗时。

## 相关主题

**试一试**　守卫半径 0.4 m，实测门洞 1.2 m，NavMesh 却把这道门判成不可通行。先查哪一处？

> [!question]- 展开看推理
> 先确认烘焙时是否已按 0.4 m 半径侵蚀（门洞 1.2 m 只留下 0.4 m 的横向余量），再查运行时是否又按身体半径扣了一遍。若跑到了 `ceil(r/cellSize)` 的取整上，还要看格子变大后侵蚀是否多吃了格。

**接着读**　[[20_游戏AI/NavMesh|导航网格]]　·　[[00_知识库说明/知识地图#寻路与避障|回到专题自测]]

守卫为什么换目标见 [[20_游戏AI/游戏AI决策模型|游戏 AI 决策模型]]。多人根据威胁选择不同路线时，[[20_游戏AI/群体战术信息|群体战术信息]] 讨论共享信息的时效与范围。

## 参考资料

- [RVO2 Agent.cc](https://github.com/snape/RVO2/blob/main/src/Agent.cc)，动态邻居速度障碍、责任半平面及多约束求解。[[20_游戏AI/局部避障|局部避障]]的候选枚举器是独立推导的低规模参考方案。

- [Recast rcConfig](https://recastnav.com/structrcConfig.html)，cs、ch使用世界单位，walkableClimb、walkableRadius使用体素单位，水平面为XZ。世界单位取米、缩放几何重建与源版本失效规则是[[20_游戏AI/NavMesh|NavMesh]]的接入约定。

- [Recast Navigation](https://recastnav.com/group__recast.html)，体素化、侵蚀、区域与多边形生成。
- [Mononen，Simple Stupid Funnel Algorithm](https://digestingduck.blogspot.com/2010/03/simple-stupid-funnel-algorithm.html)，原作者门户漏斗算法。
- [ORCA](https://gamma-web.iacs.umd.edu/ORCA/)，Reciprocal n-body Collision Avoidance原项目页。
- [Recast Navigation源码分析：导航网格Navmesh的生成原理](https://zhuanlan.zhihu.com/p/592339133)，中文社区对照 Recast 源码梳理体素化、侵蚀与多边形化的完整流程。
