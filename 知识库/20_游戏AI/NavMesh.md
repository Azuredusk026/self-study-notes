# NavMesh

导航网格上的线能穿过门洞，守卫的身体却可能卡住。烘焙时要按角色尺寸收缩可行走区域，给身体留足净空。

假设守卫半径为 0.4 m，两侧墙面相距 1 m。略去体素取整和安全间距，角色中心可横移的范围只有 1 − 2 × 0.4 = 0.2 m。若门洞宽 0.7 m，角色就无法通过。

从场景几何生成可行走空间后，静态地面和移动支撑分别提供坐标与版本信息，交给[[20_游戏AI/导航目标投影]]和[[20_游戏AI/导航动作交接#查询快照与采用]]。

## 可行走空间

### 可行走空间表示

路点图适合路线由设计师明确控制的场景，节点少、语义清楚，但覆盖大地图的维护成本高。规则网格容易生成和动态修改，也方便使用曼哈顿距离，不过内存随地图面积增长，锯齿路径需要额外平滑。

NavMesh用凸多边形组织可行走表面。水平导航投影中的凸多边形允许内部两点直线连接，高度沿详细表面恢复。带坡度变化的地形仍需身体扫掠与运动约束验证。相同覆盖范围下，多边形表示通常比细网格需要更少搜索节点。稀疏体素八叉树更适合飞行、太空或水下等真正的三维导航，但邻接构造、内存布局和动态更新都更复杂。

表示里除了通行性标记之外，还应保存区域代价、坡度、角色半径、门和跳跃等网格外连接。不同体型的角色应按各自身体半径和身高烘焙独立网格，避免按点角色数据复用导致卡墙。

| 空间表示 | 核心拓扑单元 | 内存与动态修改特性 | 典型适用场景 |
|---|---|---|---|
| 路点图 (Waypoint) | 离散点与有向边 | 节点少、语义直观。大地图人工维护成本高 | 设计师强控路线、轨道式或小型关卡 |
| 规则网格 (Grid) | 均分二维格子 | 生成与局部改写简单。内存随面积增长、路径易锯齿 | 策略/塔防、频繁改地形的二维平面 |
| NavMesh (凸多边形) | 凸多边形与门户边 | 同覆盖面积节点更少。静态几何主烘焙、动态靠瓦片重建 | 3D 地面与多层建筑的角色常规导航 |
| 稀疏体素八叉树 (SVO) | 三维八叉树体素节点 | 邻接构建与动态更新复杂度高。支持全三维空间 | 飞行、太空、水下等三维自由导航 |

### NavMesh 生成

常见生成流程先把场景三角形体素化，按角色允许的坡度和台阶高度标记可行走高度段，再合并连通区域。过小孤岛会被删除，区域边界被提取为轮廓，最后简化并三角化或合并成凸多边形。

角色半径通常通过侵蚀可行走区域处理，让寻路中心线天然远离墙面。若半径、台阶高度或体素尺寸设置不合理，会出现窄门消失、楼层粘连和台阶断裂。生成质量需要在几何精度、节点数量和烘焙时间之间平衡。

体素尺寸是精度与内存的杠杆：高度方向要能区分设计中的台阶，水平方向决定窄通道能否保留。Recast的rcConfig文档建议从`cs=r/2`或`r/3`、`ch=cs/2`开始评估，其中r是角色半径。这些值是烘焙起点。台阶高度更细时继续减小ch，并检查控制器的实际可攀爬能力。`walkableSlopeAngle`使用角度，cs与ch使用世界单位，区域阈值按对应高度段计数解释。每次改参数后用同一测试关卡核对窄门、台阶、悬空边缘和烘焙耗时。

动态障碍可用瓦片局部重建、临时代价体或运行时避障。频繁移动的小角色不适合每帧切 NavMesh。真正改变拓扑的大门、桥和破坏区域才需要更新全局表示。

以下机制片段演示高度段的头顶净空与台阶邻接校验，以及水平二维体素距离场侵蚀（所有高度与半径参数均按体素格计数，对应 `cellSize` 与 `cellHeight` 离散结果）：

```cpp
// @title: 检查相邻高度段的净空与台阶高差 | C++ 机制片段
struct HeightSpan {
    int yMin;       // 体素底面高度格
    int yMax;       // 体素顶面高度格
    bool walkable;  // 初始由三角形坡度点积判定
};

// 过滤低天花板高度段，并在相邻可通行格间验证台阶高度差
bool canStepBetween(const HeightSpan& a, const HeightSpan& b,
                    int ceilingClearCells, int maxClimbCells, int nextSpanYMin) {
    if (!a.walkable || !b.walkable) return false;
    int headroom = nextSpanYMin - a.yMax;
    if (headroom < ceilingClearCells) return false;    // 头顶自由空间不足
    return std::abs(b.yMax - a.yMax) <= maxClimbCells; // 跨步高差落入允许范围
}
```

净空和台阶高差都按垂直格数检查。水平方向还要按角色半径剔除离障碍太近的格子。

```cpp
// @title: 按角色半径收缩可行走区域 | C++ 机制片段
// 水平距离场双遍扫描侵蚀：按角色半径格数收缩可行走中心区
void erodeWalkableMask(std::vector<int>& distField, int w, int h, int radiusCells) {
    for (int y = 1; y < h - 1; ++y) {
        for (int x = 1; x < w - 1; ++x) {
            int idx = y * w + x;
            if (distField[idx] == 0) continue;
            distField[idx] = std::min({distField[idx], distField[idx - 1] + 1, distField[idx - w] + 1});
        }
    }
    for (int y = h - 2; y >= 1; --y) {
        for (int x = w - 2; x >= 1; --x) {
            int idx = y * w + x;
            distField[idx] = std::min({distField[idx], distField[idx + 1] + 1, distField[idx + w] + 1});
            if (distField[idx] < radiusCells) distField[idx] = 0; // 小于角色半径格数置不可走
        }
    }
}
```

### 世界空间与缩放

守卫的0.4米半径描述世界中的身体。烘焙先把资产单位换算为米，再用完整祖先链与对象变换将三角形送到世界空间。半径、身高、台阶高度和体素尺寸都在这份几何上使用世界米。同一条局部宽1米的门道，父节点均匀缩放为0.5后只有0.5米宽，容不下直径0.8米的守卫。门道与守卫之间的比较必须发生在同一空间。

设完整变换的线性部分为A，局部位移d的世界长度为`length(A*d)`。均匀缩放s时，世界半径r可以换成局部半径`r/abs(s)`。非均匀缩放或剪切时，世界圆在局部对应椭圆，单一局部半径不能表达各方向的净空。本文选择将三角形完整变换后重新烘焙。坡度以变换后三角形的世界法线与世界Up比较，负行列式变换同步修正三角形绕序。退化三角形按面积容差过滤，无法稳定构造表面的输入返回几何错误。带非均匀缩放或剪切的导航实例也通过这条世界几何路径生成数据。

后续漏斗、圆弧和速度约束共享由世界Up确定的水平正交基。门户端点和位置先投影到该基，二维距离保持水平世界米。高度另由详细网格和控制器恢复。接入以Y为上轴的Recast时，导入适配器把这两个水平轴映射为X、Z，把世界Up映射为Y。该正交换基保持长度。速度使用米/秒，加速度使用米/秒²，几何容差使用对应世界尺度。门户已经位于世界空间，跟随器直接消费这些坐标。这样烘焙侵蚀的身体半径、圆弧半径和控制器扫掠体才会描述同一个守卫。局部存储的路线在交接时连同生成它的变换版本一起转换，完整世界变换只应用一次。

以下参考实现展示由世界 Up 构造水平正交基，并将带祖先变换与资产单位比例的顶点保长映射到以 Y 为上轴的 Recast 坐标系（输出长度单位统一为世界米）：

```cpp
// @title: 构造水平正交基并将场景顶点映射到 Recast 空间 | C++ 机制片段
struct HorizontalBasis {
    Vec3 origin;
    Vec3 axisX;   // 水平右轴（单位向量）
    Vec3 axisZ;   // 水平前轴（右手正交基）
    Vec3 axisUp;  // 归一化世界 Up 轴
};

HorizontalBasis buildWorldBasis(Vec3 origin, Vec3 worldUp) {
    Vec3 up = normalize(worldUp);
    Vec3 ref = (std::abs(up.z) < 0.9f) ? Vec3{0.0f, 0.0f, 1.0f} : Vec3{1.0f, 0.0f, 0.0f};
    Vec3 axisX = normalize(cross(up, ref));
    Vec3 axisZ = cross(axisX, up);
    return {origin, axisX, axisZ, up};
}

// 资产单位换算为世界米并映射至以 Y 为上轴的 Recast 空间，水平距离保持世界米
Vec3 assetToRecastMeters(const Mat4& worldFromAsset, float metersPerUnit,
                         const HorizontalBasis& basis, Vec3 localPos) {
    Vec3 worldMeters = transformPoint(worldFromAsset, localPos * metersPerUnit);
    Vec3 rel = worldMeters - basis.origin;
    return {dot(rel, basis.axisX), dot(rel, basis.axisUp), dot(rel, basis.axisZ)};
}
```

### 导航烘焙的数据交接

三角形的坡度判定使用世界Up与面法线点积，体素化把同一个水平单元里不同高度的占据区间合并为高度段。低天花板过滤比较自由空间高度，台阶过滤比较相邻可行走高度差。参数由米转换到网格单位：半径取`ceil(radius/cellSize)`，净空高度取`ceil(height/cellHeight)`，可跨台阶取`floor(maxClimb/cellHeight)`，舍入方向分别保护身体体积与最大攀爬能力。比如半径0.4米、水平体素0.15米，需要3格侵蚀。2格只保留0.3米间隙，会接受实际过窄的通道。

侵蚀沿可行走高度段的水平邻接计算到障碍的距离，删除距离小于角色半径的中心位置（其语义是二维水平面的体素距离场收缩，与三维三角形沿法线内缩属于两种几何操作）。过滤后保留跨越允许高度差的邻接，再连通分区和提取轮廓，得到的多边形记录邻接、区域代价和导航数据版本。坡道上的高度由详细网格恢复，二维漏斗只决定水平转向。上下两层地板按真实高度差与净空独立分层，仅在高度差落入允许攀爬范围时建立邻接。跳跃、电梯等网格外连接携带动作类型和端点，执行器先完成相应动作再跨越，与普通步行门户区分处理。

以下机制片段演示 Recast 风格烘焙的参数离散化舍入契约，以及世界空间变换后的绕序修正与坡度可通行判定（输入长度单位为世界米、坡度单位为度）：

```cpp
// @title: 定义角色尺寸和体素过滤阈值 | C++ 机制片段
struct AgentBakeConfig {
    float radiusMeters;      // 角色半径 (m)，如 0.4f
    float heightMeters;      // 角色身高 (m)
    float maxClimbMeters;    // 最大可跨台阶高度 (m)
    float maxSlopeDeg;       // 最大可行走坡度 (度)
    float cellSize;          // 水平体素 cs (m)，建议从 r/2 ~ r/3 起步
    float cellHeight;        // 垂直体素 ch (m)，建议从 cs/2 起步
};

struct VoxelThresholds {
    int walkableRadiusCells; // 向上取整，保护完整身体半径净空
    int walkableHeightCells; // 向上取整，保障完整头顶净空
    int walkableClimbCells;  // 向下取整，保守限制最大可跨台阶
    float minNormalDotUp;    // cos(maxSlopeDeg)
};
```

半径与净高向上取整，最大台阶高度向下取整。坡度判定还要考虑世界变换是否翻转了三角形绕序。

```cpp
// @title: 换算体素阈值并检查三角形坡度 | C++ 机制片段
VoxelThresholds buildVoxelThresholds(const AgentBakeConfig& cfg) {
    const float rad = cfg.maxSlopeDeg * (3.14159265f / 180.0f);
    return {
        static_cast<int>(std::ceil(cfg.radiusMeters / cfg.cellSize)),
        static_cast<int>(std::ceil(cfg.heightMeters / cfg.cellHeight)),
        static_cast<int>(std::floor(cfg.maxClimbMeters / cfg.cellHeight)),
        std::cos(rad)
    };
}

bool isTriangleWalkable(Vec3 v0, Vec3 v1, Vec3 v2, float detLinear, Vec3 worldUp, float minDot) {
    if (detLinear < 0.0f) std::swap(v1, v2); // 负行列式变换同步修正绕序
    Vec3 crossN = cross(v1 - v0, v2 - v0);
    float area2 = length(crossN);
    if (area2 <= 1e-6f) return false;        // 按面积容差过滤退化三角形
    return dot(crossN / area2, worldUp) >= minDot;
}
```

移动平台另记录导航几何的所属支撑。烘焙时先把资产尺度与祖先缩放落实到实际米制几何，再把同一刚体上的多边形、详细网格和门户保存到该支撑的正交局部坐标。运行时按支撑刚体姿态生成世界坐标。形状及尺度版本描述烘焙输入，运动版本描述支撑在时间轴上的姿态，两者分开保存。刚体平移和绕世界Up的旋转保持直立角色的净空与坡度。其他旋转虽然保持几何长度，却会改变世界坡度及直立胶囊相对表面的净空，须据当前姿态重新生成有效区域。候选与跟随等待匹配的区域版本，已有实例从实际接触状态制动或重新接入。缩放、形变或拓扑修改则使几何版本失效并触发重建。

平台内部门户随同一刚体运动。平台与静态地面或另一平台之间的连接记录双方身份、接触条件和有效时间窗，作为动态条件连接管理，与静态永久共有边区分开。采用与每步交接检查该连接在实际时刻是否仍成立，身体跨越使用两侧世界曲线。世界中的墙体和新障碍仍由各自边界运动及扫掠检查持续校验，即使平台内部局部路线保持不变也必须逐帧检测世界碰撞。

先看半径和高度在哪一步参与过滤，再比较静态表面和移动支撑各自保存的坐标。

```mermaid
flowchart LR
    Mesh["场景三角形几何"] --> World["世界空间变换\n(米制换算 / 绕序修正 / 退化过滤)"]
    World --> Voxel["体素化与高度段\n(坡度点积 / 天花板 / 台阶过滤)"]
    Voxel --> Erode["水平半径侵蚀\n(ceil(r/cs) / ceil(h/ch) / floor(climb/ch))"]
    Erode --> Poly["分区、轮廓与凸多边形\n(邻接 / 区域代价 / 详细高度 / 网格外连接)"]
    Poly -->|"静态场景"| Static["世界空间门户与版本"]
    Poly -->|"移动支撑"| Dyn["支撑正交局部坐标\n(几何版本 + 运动版本)"]
    Static --> Down["导航目标投影 / 导航动作交接"]
    Dyn -->|"按刚体姿态实时投影"| Down
```

*Fig. 01 · 流程图：场景三角形经体素过滤、半径侵蚀和多边形化后形成可查询的导航网格。*

## 验证方法

固定窄门、台阶、斜坡和断桥关卡，改变体素大小或角色尺寸，比较连通区域、身体扫掠和烘焙耗时。缩放父节点后检查源几何版本失效。多层地板投影重叠时确认邻接仍分层。

## 实现与证据

烘焙过程与参数按Recast资料核读，世界变换及版本规则是本文接入契约。尚未烘焙测试关卡，参数效果与动态更新需要目标引擎验收。

## 相关主题

- [[20_游戏AI/游戏AI导航]]
- [[18_游戏物理与模拟/Character Controller]]

## 参考资料

- [Recast rcConfig](https://recastnav.com/structrcConfig.html)：cs、ch使用世界单位，walkableClimb、walkableRadius使用体素单位，水平面为XZ。2026-10-24复核。世界单位取米、缩放几何重建与源版本失效规则是本页的接入契约。
- [Recast Navigation](https://recastnav.com/group__recast.html)：体素化、侵蚀、区域与多边形生成。2026-10-22核读。
