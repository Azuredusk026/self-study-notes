# 世界分区与AOI

*[[00_知识库说明/知识地图#多人游戏通信|多人游戏通信专题]]　·　入门读 [[21_游戏网络/对局服务器架构|对局服务器架构]]*

玩家跨区时，附近实体可能继续可见，处理输入的服务器却发生了变化。**兴趣区域**（AOI）决定谁能看到实体，**世界分区**决定谁能更新它。

假设实体 42 从 A 区迁到 B 区。冻结时 A 已处理到输入 100，网关又收到 101 和 102。B 接管后只需顺序处理这 2 条输入，A 的迟到写入必须被拒绝。

假如玩家依然看得见实体 42，就可以沿用画面里的对象。若实体曾离开视野又重新进入，客户端要区分两次生成。这个编号只管显示。服务端另用写入代次区分 A 区和 B 区的提交权限，跨区时两种编号可以独立变化。

## 空间候选与复制集合

### 网格查询

设二维位置单位为米，格子边长为正数`cellSize`。实体作为一个点，只放入`floor(position / cellSize)`对应的桶。向负无穷取整很重要，位置−0.1米属于−1号格，向零截断却会错误归入0号格。

查询半径R先求覆盖圆的轴对齐包围盒，再遍历盒内格子，最后精筛圆内实体。格子只是减少候选量，包围盒角落仍在圆外。

*遍历网格候选并按实际距离筛选兴趣区域内的实体（C++ 片段）*

```cpp
CellKey ToCell(Vec2 p) { return Floor(p / cellSize); }

void QueryAoi(Vec2 center, float radius, Vector<EntityId>& out)
{
    CellKey lo = ToCell(center - Vec2(radius));
    CellKey hi = ToCell(center + Vec2(radius));
    for (int y = lo.y; y <= hi.y; ++y)
        for (int x = lo.x; x <= hi.x; ++x)
            for (EntityId id : cells[{x, y}])
                if (DistanceSquared(position[id], center) <= radius * radius)
                    out.push_back(id);
}
```

这是依赖容器和向量库的C++机制片段，调用方清空输出，传入非负半径。移动阶段先把实体从旧桶移到新桶，再发布同一版本的位置与桶快照。查询读取这个完整版本。若位置已更新、桶还在旧处，观察者只查新位置附近便可能漏掉实体。锁住更新与查询，或帧末交换完整快照，都能建立所需的一致视图。

格子越小，查询访问的桶越多。格子越大，桶内距离检查越多。选择尺寸时须同时记录访问桶数、候选数和最终集合以评估过滤效率，单靠实体总数无法反映查询开销。大体积对象可占多个桶，此时按实体ID去重，精筛改为观察范围与对象边界相交。大型建筑的可见范围须基于包围边界判定，超出单点规则的适用范围。

#### 原点左侧的玩家属于哪一格

网格边长为 10 米，约定每格包含左边界、排除右边界。玩家位于 −0.1 米，应进入覆盖 `[−10,0)` 的第 −1 格。若先除以 10 再向零截断，结果会变成 0。观察者位于 −1 米，半径 0.95 米，查询范围完全在原点左边，按正确格号查找就会漏掉那个被错误登记的玩家。

格号由 `floor(x / size)` 得到，插入、移动和范围查询共用同一函数。用 `−10`、`−0.1`、`0` 和 `10` 四个坐标回归，结果应为 `−1、−1、0、1`。再把观察者与所有目标平移整整一个格宽，距离关系保持不变，精筛后的成员集合也应保持不变。

### 迟滞与非空间关系

进入半径取R，退出半径取R+h，h为正的迟滞宽度。新实体距离不超过R才加入，已有实体距离大于R+h才移除。R=10、h=2时，11米的陌生实体不加入。它移到9米后加入，再回到11米仍保留，12.1米才移除。

因此候选查询覆盖R+h，并与旧集合合并后逐个判断。只查R再删除未返回者，会在11米时破坏迟滞。队伍、任务和观战关系形成另外的相关集合，最终集合是空间相关与玩法相关的并集。删除前同时检查所有来源，避免队友离开空间范围时被误删。权限过滤位于并集之后，空间相近本身不授予隐身对象或私有库存的读取权限。

下面的 C++ 代码以观察者二维世界坐标 `center`（米）、进入半径 `enterR`（米）与迟滞宽度 `hysteresis`（米）为输入，完成空间迟滞筛选、非空间相关集合并集以及权限后置过滤。

*按较大的退出半径收集空间候选（C++ 片段）*

```cpp
void UpdateObserverRelevance(
    Vec2 center, float enterR, float hysteresis,
    const std::unordered_set<EntityId>& prevSet,
    const std::unordered_set<EntityId>& gameplayLinked,
    const std::function<bool(EntityId)>& canObserve,
    std::unordered_set<EntityId>& outNextSet)
{
    float exitR = enterR + hysteresis;
    float enterR2 = enterR * enterR;
    float exitR2 = exitR * exitR;
    std::vector<EntityId> candidates;
    QueryAoi(center, exitR, candidates); // 先按 R+h 采集空间候选
```

把空间候选和队伍等非空间关系合并后，再区分首次进入与继续保留的实体。最终集合还要经过权限过滤。

*合并非空间关系并检查迟滞条件与观察权限（C++ 片段）*

```cpp
    std::unordered_set<EntityId> merged(candidates.begin(), candidates.end());
    merged.insert(prevSet.begin(), prevSet.end());
    merged.insert(gameplayLinked.begin(), gameplayLinked.end());
    outNextSet.clear();
    for (EntityId id : merged) {
        float dist2 = DistanceSquared(position[id], center);
        bool inSpace = prevSet.count(id) ? (dist2 <= exitR2) : (dist2 <= enterR2);
        bool relevant = inSpace || gameplayLinked.count(id) > 0;
        if (relevant && canObserve(id)) {
            outNextSet.insert(id);
        }
    }
}
```

### 生成、更新与移除

集合差分得到进入、保留和退出三个集合。进入发送完整生成状态，保留发送更新，退出发送移除。接收端必须知道更新依赖哪次生成，因此每个观察者会话给每次进入分配递增的复制代次g。实体本身另有实例代次，区分删除后复用同一数值ID的对象。

生成与移除进入可靠有序控制流，带会话ID与控制序号c。发送端保存未确认消息并重发，接收端只连续应用控制序号，重复消息直接确认。生成确认之前，发送端暂存或丢弃该对象的非关键更新，不能假定客户端已创建对象。位置更新可以走非可靠流，但必须带实体实例代次、g和快照序号。接收端只对当前已生成的g应用更新，并丢弃不更新的快照。

例如控制10生成g=4，控制11移除g=4，控制12重新生成g=5。网络先送来12时，接收端等待11。旧更新g=4随后到达，也无法修改g=5。移除确认前保存必要的墓碑，避免旧包重新创建对象。控制日志达到上限或断线后，不无限保留墓碑，建立新会话ID，发送完整相关集合，双方废弃旧会话的全部包。这样有限缓存与身份寿命形成完整规则。

带宽不足时，生成、移除和关键玩法状态先占预算。保留集合按重要性与距上次更新的时长排序，逐项扣除序列化字节数，下一轮继续未发对象。某实体连续被跳过时，等待时间提高优先级。完整基线过期则重新发送基线，不能继续引用客户端已淘汰的增量状态。相关性决定“能否发送”，调度决定“何时发送”，两者不能混为一个距离阈值。

接收端按可靠控制序号 `nextCtrlSeq` 依次创建和移除副本。位置快照可能乱序到达，只有副本代次 `replGen` 匹配且样本较新时，才允许更新位置。

*按控制序号处理副本生成与移除（C++ 片段）*

```cpp
struct ActiveReplica { uint32_t instGen, replGen, lastSnapSeq; Vec2 pos; };
struct ControlMsg { uint32_t ctrlSeq; bool isSpawn; EntityId id; uint32_t instGen, replGen; Vec2 pos; };
struct MovePacket { EntityId id; uint32_t instGen, replGen, snapSeq; Vec2 pos; };

struct ObserverReplicaTable {
    uint32_t nextCtrlSeq = 1;
    std::map<uint32_t, ControlMsg> pendingCtrl;
    std::unordered_map<EntityId, ActiveReplica> replicas;

    void OnControlMsg(const ControlMsg& msg) {
        if (msg.ctrlSeq < nextCtrlSeq) return;
        pendingCtrl.emplace(msg.ctrlSeq, msg);
        while (!pendingCtrl.empty() && pendingCtrl.begin()->first == nextCtrlSeq) {
            const ControlMsg& c = pendingCtrl.begin()->second;
            if (c.isSpawn) replicas[c.id] = {c.instGen, c.replGen, 0, c.pos};
            else if (auto r = replicas.find(c.id);
                     r != replicas.end() && r->second.instGen == c.instGen && r->second.replGen == c.replGen)
                replicas.erase(r);
            pendingCtrl.erase(pendingCtrl.begin());
            ++nextCtrlSeq;
        }
    }
```

移动快照可能晚于移除消息到达。只有当前副本的身份、代次和快照序号都符合要求，才更新显示位置。

*丢弃已过期或属于旧副本的移动快照（C++ 片段）*

```cpp
    bool OnMovePacket(const MovePacket& pkt) {
        auto it = replicas.find(pkt.id);
        if (it == replicas.end()) return false;
        ActiveReplica& r = it->second;
        if (pkt.instGen != r.instGen || pkt.replGen != r.replGen || pkt.snapSeq <= r.lastSnapSeq) return false;
        r.lastSnapSeq = pkt.snapSeq;
        r.pos = pkt.pos;
        return true;
    }
};
```

### 调度与实体观察时间

发送预算选中一个实体时，冻结该模拟时刻的位置、速度和旋转，再生成这一运动观察。没有选中的实体保留自己的上次观察时间。快照包时间持续增长，只说明服务器还在发包，不能给未发送实体制造新样本。完整解码表、字段掩码、单实体外推和查询有效性由[[21_游戏网络/快照同步|快照同步]]定义。关键可受击体或遮挡物持续缺更时，客户端会暂停相关视图查询，因此调度器须优先为这类对象保留更新预算，不能让装饰物占满预算后仅靠更长外推补救。

| 标识与版本域 | 所属链路 | 递增与切换条件 | 解决的核心故障 |
|---|---|---|---|
| 实体实例代次 | 全局实体生命周期 | 对象销毁后复用数值 ID 时递增 | 隔离旧实体迟到更新，防止作用于新创建对象 |
| 复制代次 `g` 与控制序号 `c` | 观察者 AOI 控制流 | 实体每次进入该观察者相关集合时递增 | 隔离“移除后再进入”的旧非可靠位置包 |
| 输入会话与完整序号 `seq` | 客户端到权威输入流 | 关闭旧会话屏障并结清队列后切换 | 避免重连或跨区交接导致输入漏算或重复扣减 |
| 权威代次 `epoch` | 分区所有权与持久化 | 每次迁移条件提交或故障接管时单调递增 | 阻断网络分区后的原服务器绕过路由继续写库 |

## 分区权威与相邻代理

假设两区交界穿过一扇门。门两侧的观察者都能看到玩家，两个区域也都保存他的位置，但同一条拾取请求只能改变一次库存。于是邻区可以用本地副本做显示与候选筛选，真正修改状态的请求仍要送到当前所有者。

世界可以按固定区域、动态区域或实例划分。权威服务器计算实体，邻区只保存带epoch与状态序号的只读代理。代理更新落后时可以降低展示精度，技能结算仍路由到权威。两个区域各自修改同一生命值会产生无法靠位置同步合并的结果。

跨区交互由实体当前权威校验。跨区转移物品等多实体操作另需事务ID与共同结算记录，具体业务事务见 [[21_游戏网络/对局服务器架构|对局服务器架构]]。下面把玩家输入和该玩家库存放在同一持久事务中说明交接。若库存实际属于独立服务，提交边界还要延伸到该服务，不能把一次远程调用视为本地写入。

观察权威事务库何时把写入权从 A 切到 B。网关按输入编号补发，事务库按代次拒绝旧服务器的写入。

```mermaid
sequenceDiagram
    participant GW as 网关有界队列
    participant ZoneA as 源服 A
    participant Store as 权威事务库
    participant ZoneB as 目标服 B

    ZoneA->>Store: 停收新输入并事务提交 Frozen 与快照 m
    GW->>GW: 冻结期间按会话序缓冲 101 及后续输入
    ZoneB->>Store: 校验快照哈希与资源前提后写入 Ready
    Store->>Store: 条件提交核对 A/7/Frozen/m 后切至 B/8/Active
    Store-->>GW: 发布持久路由通知 实体42 迁至 B epoch=8
    GW->>ZoneB: 按序号补发未确认输入 101 与 102
    ZoneB->>Store: 校验 epoch=8 同事务提交状态、lastInput 与发件箱
    ZoneA--xStore: 旧源服持 epoch=7 发起业务写入被权威库拒绝
```

*跨区期间源服冻结状态、目标服准备接管，网关缓冲并转交未确认输入。*

### 持久冻结与准备

每个实体的持久记录保存`(entityId, owner, epoch, stateVersion, activeInputSession, lastInput, gameplayState, phase)`。epoch为单调递增的权威代次，`lastInput`为连续执行的最大输入序号。状态、序号与所有权由同一事务存储管理。服务器缓存只有提交后才向客户端确认效果。

A服epoch7准备把玩家42迁往B。A先停止领取该实体的新输入，等待已执行事务结束，再在事务内标记Frozen，保存迁移IDm及快照引用。快照包括位置、速度、技能计时、库存、随机状态、待结算事件、数据模式版本和`lastInput=100`，内容哈希用于目标校验。冻结标记与快照同时持久提交，所以A崩溃后也能判断冻结点。只在内存打标记会让恢复进程继续消费101。

同一迁移 `m` 重试时，先查迁移记录并核对源身份。假设 A 的纪元 7 已经把实体交给 B 的纪元 8，迟到的重试只会读到已提交结果，B 的实体继续运行。只有新迁移且源 `owner`、`epoch` 和 `Active` 状态仍匹配，才能把源实体置为 `Frozen`。

B 按 `m` 加载快照，校验数据模式、哈希和资源前提，写入包含源纪元、快照版本和哈希的 `Ready` 记录。此时状态已可恢复，B 还要等所有权提交后才能运行实体。

撤销迁移时，先确认所有权未变，再原子地写入 `Aborted` 并恢复 A。B 提交前必须检查这条记录，发现 `Aborted` 就拒绝提交，防止迟到的准备结果重新启动迁移。

### 所有权条件提交

交接事务比较当前记录仍是`(A,7,Frozen,m,version)`，并比较B的Ready引用与该快照一致。全部成立才写`(B,8,Active)`及对应状态引用。这个条件更新是交接的唯一提交点。两个目标竞争时至多一个符合旧epoch。源服在冻结后写状态，同样因为phase或epoch不符被拒绝。

存储提交需要线性一致的比较与更新。这里将所有权与业务状态放在同一事务数据库，条件交接与业务写入争用同一实体记录，因此业务写入校验旧epoch之后，交接不能插进来让该写入越过提交边界。不可变快照可以先写到外部存储，校验可读后再在交接事务中发布引用，未被引用的暂存内容稍后回收。

etcd可以保存路由镜像并发布通知，权威判定仍回到业务事务数据库。把etcd作为独立权威、业务状态放在另一数据库时，单次先查etcd再写数据库存在竞态，查询到epoch7后交接为8，旧写入仍可能落库。这样的组合必须建立跨域的共同提交或等价栅栏协议。直接采用本文的同库所有权记录，才能让条件写入在同一提交边界生效。权威存储不可达时保留冻结与待处理输入，恢复可达后查询提交记录。请求超时仅说明调用方未收到明确响应，所有权归属以权威存储中的已提交记录为准。

提交后，A发起的新状态写入仍携带epoch7，状态存储拒绝它。已在epoch7提交的发件箱事件则属于合法历史效果，即使迁移后才送达也应完成交付。下游核对来自可信发件箱发送器的已提交事件身份并去重，不能单凭事件的源epoch低于当前epoch就丢弃。旧进程直接发起的未提交业务调用不具备这份交付资格，不能绕过发件箱访问效果入口。仅让B知道epoch8、却允许A绕过存储校验写库存，仍会双重修改。代理、路由缓存也携带epoch，低代次通知不能覆盖高代次。

## 输入、路由与崩溃恢复

### 输入效果的共同提交

客户端每个会话使用连续输入序号，重试保留原序号和内容摘要。所有者在一个持久事务内核对owner、epoch、Active、activeInputSession及输入序号。`seq <= lastInput`返回已保存结果。`seq > lastInput+1`请求缺失输入。相邻输入才执行游戏规则，把状态、结果、`lastInput`和待发送事件一起提交。

*在同一事务中保存状态和待发事件（伪代码）*

```text
// 所有者代次限定写权限。
BEGIN
  check owner, epoch, Active and activeInputSession
  check seq and immutable input digest
  state' = ApplyRules(state, input)
  // 确认消息只能使用已提交的结果。
  save state', result(seq), lastInput = seq
  append outbox(eventId = (entityInstance, session, fullSeq, effectSlot), event)
COMMIT
ack committed result
```

`ApplyRules`对当前事务快照计算，不能先调用一个不可撤销外部服务再提交。跨服务效果进入持久发件箱。一个输入可能产生多个效果，eventId使用实体实例、输入会话、完整序号和稳定效果槽组合。同一槽的载荷在提交时固定，重试核对摘要。提交后重发相同eventId，下游在它自己的业务事务中同时去重和应用效果，确认后清理发件箱。保留重放窗口内的输入摘要和结果，相同序号不同内容拒绝，超出窗口的重试要求重新同步。

设库存3个，输入101消耗1个。写库存2与序号101之间崩溃时，事务尚未提交，恢复仍读到库存3、序号100，重试执行一次。提交后回执前崩溃，恢复读到库存2、序号101，重试返回原结果。若把库存与序号分别提交，就会出现库存2、序号100，恢复重放再扣成1。保存一个“最新序号”字段本身不足以解决这个问题。

### 路由切换与有限缓冲

冻结期间，网关把101以后的输入写入按会话排序的有界队列。只有持久入队才确认收到，业务成功仍等当前权威提交。所有权提交后，通过持久路由通知发布`(42,B,8,m)`。网关按通知或重新查询仲裁刷新缓存，向B补发队列。旧路由把输入发A时，A返回当前权威或拒绝，网关重查并以相同序号重试。

队列按目标权威反馈的`lastInput`清理，确保未确认输入在丢包或乱序时仍可重发，单次发送完成仅代表网络出队。若B先收到102，等待101。若101回执丢失，重发由事务去重。通知丢失时，网关周期核对仲裁版本，重启后从未确认输入继续发送。客户端断线重连沿用旧输入会话ID和最后确认序号，因此链路恢复沿同一条重放规则进行。输入会话独立于连接与AOI复制会话，换网络连接或重建可见集合时，输入序号保持连续。

旧会话已消费到 100，新会话要从 1 开始。若沿用旧 `lastInput`，新输入 1 会被判为重复。若直接把 `lastInput` 清零，迟到的旧输入 101 又可能被当成新命令。

网关先关闭旧会话的入队入口，让每个已确认入队的操作都得到已提交结果或持久终止结果。权威端与队列共同确认关闭屏障后，在同一事务中登记旧会话已关闭、将 `activeInputSession` 切到新 ID，并把 `lastInput` 置零。

此后按会话 ID 拒绝迟到旧包。会话 ID、序号、去重摘要和结果一起保存和校验，迁移快照也要带上整组字段。

每个会话限制队列条数、字节和等待时间。达到上限即停止接收新指令并向客户端返回忙或要求重连。已经确认入队的指令继续保存，直到完成或以明确的会话终止结果结束。移动输入若允许合并，协议先定义可合并字段与时间区间。技能和物品指令保留逐项序号，不能在队列满时静默覆盖。背压保护容量，同时给未执行操作一个可解释结果。

### 目标故障与恢复

B在提交前崩溃，记录仍指A、epoch7且Frozen。恢复器可以重建B的准备状态继续提交，或条件撤销m恢复A。B在提交后崩溃，记录已指B、epoch8。所有者标识还包含进程实例ID。启动替代进程时，即使机器名仍是B，也先以条件更新把epoch推进到9，再从最新已提交状态恢复。这样网络隔离后恢复运行的旧B进程仍带8，会被存储拒绝。若改由C接管，同样分配新实例与新epoch。恢复器必须严格从已提交状态与新epoch启动，禁止重新激活A的旧缓存或让多个进程共享同一epoch。

因此，故障恢复需要覆盖交接快照之后的持续提交状态，所有权变成B后，101及后续状态仍持续持久提交，恢复流程以最近提交状态和输入结果为准。事件发件箱与状态同在恢复域内，崩溃后重复投递也沿下游去重继续。磁盘或仲裁永久丢失属于备份恢复问题。恢复策略必须保留已确认提交的状态，禁止用迁移前快照覆盖已提交进展。

## 参考实现与验证

[reference.py](../examples/mechanism_chain/protocol/reference.py)使用Python标准库SQLite，把所有权、冻结快照、库存与消费序号放在一个持久事务域。`prepare`冻结并记录迁移状态，`transfer`条件核对准备快照，`consume`在事务中执行库存扣减与序号更新。它提供可运行的提交边界，正文的可靠控制流、发件箱及跨存储发布协议用于说明接入时必须保持的相同契约。

`python -B 知识库/examples/mechanism_chain/protocol/test_protocol.py`

测试真正启动子进程，在SQLite提交前与提交后强制退出，再重开数据库观察状态。同时检查未准备迁移、旧epoch和输入缺口被拒绝。队列中还有待处理输入时，应阻止重置输入会话。这个实验只覆盖本机上的持久事务，多台服务器之间的故障时序需要另测。恢复器根据持久状态区分提交前、提交后与等待仲裁，仅凭超时无法触发源服恢复。

复核时先用全量距离判断对照网格集合，再逐一交换生成、移除、旧更新的到达顺序。迁移则在冻结、Ready、条件提交、状态提交和回执五个位置切断进程，观察持久记录决定哪个所有者继续。性能检查分别记录候选筛选、复制字节、迁移队列积压与存储提交延迟，避免把降低复制量误当作迁移恢复正确。

## 相关主题

**试一试**　两个玩家站在分区边界两侧，只订阅自己所在的区会怎样？

> [!question]- 展开看推理
> 相距很近的玩家可能互相看不见。按实际观察范围查询邻区，再区分哪些实体可见、由谁负责更新。

[[00_知识库说明/知识地图#多人游戏通信|返回专题，选择其他读法]]

[[21_游戏网络/快照同步|快照同步]] 说明跨区后如何延续实体的观察时间。单个对局实例失效时，[[21_游戏网络/对局服务器架构|对局服务器架构]] 说明如何恢复写入权和已消费输入。

## 参考资料

- [etcd API guarantees](https://etcd.io/docs/v3.5/learning/api_guarantees/)，比较更新所需的一致性，以及通知与请求结果的边界。这里的迁移与 AOI 协议是基于该一致性模型构建的具体业务设计。
- [SQLite Atomic Commit](https://www.sqlite.org/atomiccommit.html)，参考实现所采用的本地原子提交与恢复机制。
