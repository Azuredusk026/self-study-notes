# 游戏AI导航

寻路找到了穿过窄门的路线，守卫仍可能停在门前。要区分通道是否还连通、角色能否避开邻居，以及控制器实际走了多远。

例如门洞宽 1.2 m，守卫半径 0.4 m。单人通过时，扣除直径还剩 0.4 m。若两名同样大小的守卫并排通过，至少需要 1.6 m。

两人各自都有路径，但要错开过门时间。若等待时门已关闭，还要重新检查路线版本。

| 阅读阶段 | 专题入口 | 输入与结果 |
|---|---|---|
| 空间与身体尺度 | [[20_游戏AI/NavMesh]] | 场景几何、体型和单位生成可通行区域 |
| 目标与路径采用 | [[20_游戏AI/导航目标投影]] | 交互目标与查询快照生成通过版本检查的走廊 |
| 转向与提前制动 | [[20_游戏AI/路径跟随]] | 门户序列生成折点、圆弧和速度上限 |
| 坡面、避障与边界 | [[20_游戏AI/移动支撑与速度反馈]] | 速度候选与支撑运动生成可检查的连续轨迹 |
| 路线失效 | [[20_游戏AI/路径跟随]] | 门、瓦片和连接变化触发制动或重新规划 |
| 实际反馈与保持 | [[20_游戏AI/导航动作交接]] | 碰撞后的姿态与速度决定到达、纠偏和资源释放 |

搜索算法实现见[[16_编程与数据结构/图搜索#A* 主循环]]，身体扫掠见[[18_游戏物理与模拟/Character Controller]]，动作发起与取消见[[20_游戏AI/游戏AI决策模型]]。各专题沿导航数据与运动交接连接这三个层次。

守卫从房间追到走廊，经过窄门时遇到迎面角色，门随后关闭。导航先根据身体半径生成可行走空间，为守卫搜索走廊，再把走廊转换成受制动和避障约束的移动请求。门关闭改变连通关系，旧路线停止派发，控制器完成制动后才接纳新路线。各专题沿这条过程解释几何、速度和异步交接。守卫半径为0.4米，门D在查询Q7时处于开启版本8。查询得到候选走廊以后，还要经过采用、路线跟随和控制器接纳，才会产生实际移动。

从寻路结果往下看，门状态改变和执行中持续受阻都可能引起重新查询。两处检查分别依赖导航版本和控制器反馈。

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

*Fig. 01 · 流程图：从导航网格、目标投影和路径搜索，到速度规划、碰撞扫掠与站位保持。*

## 可行走空间

见[[20_游戏AI/NavMesh#可行走空间]]。

### 可行走空间表示

见[[20_游戏AI/NavMesh#可行走空间表示]]。

### NavMesh 生成

见[[20_游戏AI/NavMesh#NavMesh 生成]]。

### 世界空间与缩放

见[[20_游戏AI/NavMesh#世界空间与缩放]]。

### 导航烘焙的数据交接

见[[20_游戏AI/NavMesh#导航烘焙的数据交接]]。

## 路径与移动执行

见[[20_游戏AI/导航目标投影]]。

### A* 与启发函数

导航把多边形邻接、门与网格外连接交给A*，边代价表示本次查询采用的距离、时间或地形成本。启发式按这些代价构造下界，传送连接也参与判断。估价公式、重开节点、网格距离与过期堆条目的处理统一见[[16_编程与数据结构/图搜索#A*]]。

调试视图同时显示读取的连接、已访问节点、父节点和最终路径成本。查询成功以后还要经过走廊几何、速度规划与身体执行，图上可达只完成其中一层判断。

### 搜索实现与导航约束

完整堆更新与重开节点实现见 [[16_编程与数据结构/图搜索#A* 主循环]]。导航把可行走连接与区域代价输入搜索，结果再进入走廊与漏斗。扩展节点数和路线成本分别记录。

以下最小机制片段演示导航层向图搜索提供的多边形邻接过滤、区域边代价与可采纳启发下界契约（坐标单位为世界米，支持动态门过滤与网格外连接开销）：

```cpp
// @title: 定义导航边的通行条件和查询过滤参数 | C++ 机制片段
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

```cpp
// @title: 计算导航边代价与启发函数下界 | C++ 机制片段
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

### 交互目标与导航投影

见[[20_游戏AI/导航目标投影#交互目标与导航投影]]。

#### 连续区域的数值推演

见[[20_游戏AI/导航目标投影#连续区域的数值推演]]。

### 查询快照与采用

见[[20_游戏AI/导航动作交接#查询快照与采用]]。

以下机制片段描述异步走廊查询快照的数据结构与采用入口版本核验（输入为查询阶段捕获的瓦片、门状态及目标版本读集，世界长度单位为米）：

```cpp
// @title: 用查询版本记录核对异步走廊 | C++ 机制片段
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

## 路线几何与速度规划

见[[20_游戏AI/路径跟随#路线几何与速度规划]]。

### 路径走廊与漏斗

见[[20_游戏AI/路径跟随#路径走廊与漏斗]]。

### 漏斗的索引与转角提交

见[[20_游戏AI/路径跟随#漏斗的索引与转角提交]]。

### 折点、圆弧与速度上限

见[[20_游戏AI/路径跟随#折点、圆弧与速度上限]]。

## 运动约束与坡面交接

见[[20_游戏AI/移动支撑与速度反馈]]。

### 坡面速度与控制器消费

见[[20_游戏AI/移动支撑与速度反馈#坡面速度与控制器消费]]。

#### 支撑旋转与速度变化

见[[20_游戏AI/移动支撑与速度反馈#支撑旋转与速度变化]]。

#### 位移与步末速度

见[[20_游戏AI/移动支撑与速度反馈#位移与步末速度]]。

### 局部避障

见[[20_游戏AI/局部避障#局部避障]]。

### 速度约束的几何例子

见[[20_游戏AI/局部避障#速度约束的几何例子]]。

### 二维速度约束构造

见[[20_游戏AI/局部避障#二维速度约束构造]]。

### 多约束求解与可达速度

见[[20_游戏AI/局部避障#多约束求解与可达速度]]。

### 走廊边界与速度求交

见[[20_游戏AI/导航边界与坡面交接#走廊边界与速度求交]]。

#### 移动支撑与边界参考系

见[[20_游戏AI/导航边界与坡面交接#移动支撑与边界参考系]]。

### 坡面边界与实际交接

见[[20_游戏AI/导航边界与坡面交接#坡面边界与实际交接]]。

#### 接入中断与恢复

见[[20_游戏AI/导航边界与坡面交接#接入中断与恢复]]。

### 到达与阻塞反馈

见[[20_游戏AI/路径跟随#到达与阻塞反馈]]。

## 走廊版本与可执行性

见[[20_游戏AI/路径跟随#走廊版本与可执行性]]。

## 控制器反馈与动作交接

见[[20_游戏AI/导航动作交接#控制器反馈与动作交接]]。

### 站位保持与位置纠偏

见[[20_游戏AI/导航动作交接#站位保持与位置纠偏]]。

### 保持所有权与模式交接

见[[20_游戏AI/导航动作交接#保持所有权与模式交接]]。

### 路线失效与取消

见[[20_游戏AI/导航动作交接#路线失效与取消]]。

## 调试与边界

见[[20_游戏AI/导航动作交接#调试与边界]]。

## 验证方法

- A* 最优性：固定图、边代价和起终点，对比 Dijkstra 与可采纳启发函数的 A*。路径成本必须相等。不同的最优路径可以有相同成本。
- 启发函数分档对比：$h=0$、精确 $h$、加权 $h$ 各跑一次，记录扩展节点数与路径成本，确认加权换来的速度提升幅度与最优性损失。
- NavMesh 体检：在预期可行走测试区域采样，再比较地面命中与 NavMesh 覆盖。障碍与不可达区域按标记预期排除。沿多边形边随机采样做胶囊扫掠，确认没有穿墙缺口。
- 烘焙参数回归集：固定一组测试关卡（窄门、台阶、斜坡、断桥），每次改参数跑一遍并对比连通区域截图。
- 漏斗正确性：输出路径的每一段必须完全位于走廊多边形并集内，将线段与门户及多边形边界求交，检查整段覆盖。端点或有限采样点在内部只是辅助检查。
- 避障压测三场景：对称迎面、窄门对冲、环形围堵，固定种子运行并统计死锁次数与平均绕行时间，作为避障参数的回归基线。
- 分帧调度下统计单帧寻路耗时峰值，超预算时确认是扩展节点上限生效还是请求被直接截断。

以下参考实现用于导航回归校验中的启发函数分档对比与分帧扩展预算诊断（输入为同一测试图上的基准 Dijkstra 成本、各权重运行结果及单帧节点预算 `node_budget`）：

```python
# @title: 对照最短路基准检查路径成本和每帧扩展预算 | Python 机制片段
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

## 实现与证据

各专题分别说明来源核读、公式推演与实际运行范围。本文的链接检查只验证入口存在，完整角色、碰撞和群体行为按专题中的验证方法检查。

## 相关主题

- [[16_编程与数据结构/算法与数据结构导读]]
- [[18_游戏物理与模拟/Character Controller]]、[[18_游戏物理与模拟/Ragdoll]]、[[18_游戏物理与模拟/XPBD]]、[[18_游戏物理与模拟/破坏系统]]、[[18_游戏物理与模拟/载具物理]]
- [[20_游戏AI/游戏AI决策模型]]

## 参考资料

- [RVO2 Agent.cc](https://github.com/snape/RVO2/blob/main/src/Agent.cc)：2026-10-23核读动态邻居速度障碍、责任半平面及多约束求解。[[20_游戏AI/局部避障]]的候选枚举器是独立推导的低规模参考方案。

- [Recast rcConfig](https://recastnav.com/structrcConfig.html)：cs、ch使用世界单位，walkableClimb、walkableRadius使用体素单位，水平面为XZ。2026-10-24复核。世界单位取米、缩放几何重建与源版本失效规则是[[20_游戏AI/NavMesh]]的接入契约。

- [Recast Navigation](https://recastnav.com/group__recast.html)：体素化、侵蚀、区域与多边形生成。2026-10-22核读。
- [Mononen：Simple Stupid Funnel Algorithm](https://digestingduck.blogspot.com/2010/03/simple-stupid-funnel-algorithm.html)：原作者门户漏斗算法。
- [ORCA](https://gamma-web.iacs.umd.edu/ORCA/)：Reciprocal n-body Collision Avoidance原项目页。
