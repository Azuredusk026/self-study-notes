# ECS与数据布局

*[[00_知识库说明/知识地图#场景对象与组件|场景对象与组件专题]]　·　入门读 [[23_引擎运行系统/引擎世界与对象模型|引擎世界与对象模型]]*

每帧更新一万个角色的位置，本来是件再简单不过的事——每个角色做一次线性积分，三千次浮点乘加而已。真正拖慢这段循环的往往不是算力，而是**缓存未命中**：面向对象写法里每个角色都是一个独立分配的对象，位置、速度紧挨着名字、动画状态、渲染句柄一起躺在堆上，更新循环顺着指针一个个跳过去，CPU 读回整整 64 字节的**缓存行**，却只用了其中 24 字节，剩下的带宽全花在了这帧根本不会碰的字段上。**实体组件系统**（ECS）给出的答案是：把身份、数据、逻辑三者拆开，让同一种数据紧挨着排在一起，再把组件组合相同的实体归进同一块连续内存。这样一个更新循环走下来，读到的每一个字节都是它需要的。

为了把账算清楚，全文统一几条前提：**缓存行**长按 64 字节计；结构体数组（AoS）记录的首地址按 64 字节对齐；下文出现的字节偏移都从块基址起算，以字节为单位；一个块容量固定为 4096 字节，块头占 64 字节；组件以位掩码标识，位置 P、速度 V、生命值 H 和停用标签 D 分别占位值 1、2、4、8。所有容量与偏移的数字都在这套前提下推导，换掉块大小或缓存行长度后可以照同一条公式重算。

顺着从布局到查询再到结构变化的实现顺序，下文依次回答四个问题：

1. **热点字段到底浪费了多少带宽**：AoS 与 SoA 这两种排法，在 64 个实体的移动循环里各自触及多少条缓存行，利用率差在哪里，又在什么情况下反而反转。
2. **组件组合如何决定内存地形**：原型（Archetype）与块（Chunk）怎样把 122 行实体塞进 4096 字节，每列的起点为什么必须先向上对齐再开始排元素。
3. **查询怎么在掩码层面筛掉无关实体**：匹配条件怎样写成两条位运算，匹配结果该缓存到哪一层才不会漏掉新出现的块或新出现的组合。
4. **增删一个组件会牵动谁来搬家**：行在块之间迁移、末行填洞时，位置表要写几笔，哪些旧地址从这一刻起就已经失效，为什么这些步骤不能边遍历边做。

先把带宽这本账算明白，后面所有设计取舍才有依据。

## 热点字段与缓存行

设位置与速度各由三个32位浮点数组成，共24字节。一个实体还带40字节其他数据，形成64字节记录。先假定记录首地址对齐64字节，缓存行也为64字节，位置和速度位于记录前24字节。结构体数组（AoS）中实体i的位置地址为`base+64*i`，速度地址为`base+64*i+12`。连续处理64个实体会触及64条缓存行，覆盖4096字节，其中本次需要的字段只有1536字节，利用率为37.5%。这还没考虑对象分散分配时的指针读取。

如果把位置与速度各自存成紧凑列，数组组成的结构体（SoA）的位置地址为`positionBase+12*i`，速度地址为`velocityBase+12*i`。两列分别对齐64字节，64个位置占768字节，即12条缓存行。速度再占12条。循环触及24条缓存行，覆盖1536字节。字段跨行也包含在这个计数里，因为列的所有字节都会使用。

这个计算解释了连续布局节省了哪些访问，但没有预测加速倍数。缓存可能已有数据，写入还有回写流量，处理器瓶颈也可能落在算力侧。实体只有一个时，两列分别占一条缓存行，覆盖128字节，反而比单条AoS记录更多。需要整对象的循环也可能更适合AoS。布局要跟随访问字段与批量规模，不能从名称推出性能。

带宽账算完只能得出“分列更省”的方向，还缺一层把实体和它拥有的字段绑在一起的组织方式。下一节把身份、数据和处理逻辑拆成三个角色，再看它们如何拼成可顺序扫描的块。

## 组件组合与分块布局

### 用组件组合确定原型

Entity 提供身份，Component保存数据，System执行处理逻辑。实体4即使换了存储位置，身份仍是4。位置和速度属于组件，更新循环属于系统。为了让同一个系统顺序处理数据，这里把组件组合相同的实体归入同一原型（Archetype），再将每个原型的数据放进若干块（Chunk）。

设P表示位置，V表示速度，H表示生命值，D表示停用标签，位值依次为1、2、4、8。`P|V=3`与`P|V|H=7`是不同原型。标签D只参与组合，不占有效载荷字节。这个身份与组合模型使查询可以先选布局，再处理其中的行。

原型回答了“哪些实体放在一起”，但同一个原型可能有上千个实体，得有办法把它们切成固定大小的块；下面这组计算就用来确定一个块能装多少行、每列从哪个字节开始。

### 容量与列地址

[参考实现](../examples/mechanism_depth/ecs/ecs.py)使用4096字节块、64字节头区和8字节实体ID。每列起点向上对齐64字节，列内元素紧密排列，P与V的步长均为12字节。给定容量n，依次计算每列起点和末尾，再求能装进4096字节的最大n。

对于P、V组合，n=122时，实体列起点为64，长度976，末尾1040。位置列对齐后从1088开始，长度1464，末尾2552。速度列从2560开始，末尾4024。若尝试123行，速度列末尾会变为4100，超过块大小，因此容量是122。加上4字节H列后，容量成为112，末尾恰好4096。

因此块中第1行位置地址为`chunkBase+1088+12`，第2行为`chunkBase+1088+24`。这些地址允许读者直接检查相邻位置是否连续。实现用`ctypes`保留原始内存所有者，实际分配并对齐缓冲区，再用`struct`读写小端float32与整数。它没有借用Python对象列表的内存布局来代替这份模型。

下面的代码按 64 字节缓存行对齐求解单块（4096 字节、含 64 字节块头）最大实体容量与各列字节偏移。输入数组 `strides` 为各列单元素字节步长（首列为 8 字节实体 ID），返回块容量并输出对齐后的列起始偏移。

*计算指定行数下各组件列的对齐偏移（C++ 片段）*

```cpp
// @title: 各组件列的对齐偏移 | 求解到当前行数为止的块内末尾偏移
constexpr size_t kChunkBytes = 4096;
constexpr size_t kHeaderBytes = 64;
constexpr size_t kAlignBytes = 64;

inline size_t AlignUp(size_t offset, size_t align) {
    return (offset + align - 1) & ~(align - 1);
}

size_t ComputeEndOffset(size_t count, const size_t* strides, size_t colCount,
                        size_t* outOffsets) {
    size_t cursor = kHeaderBytes;
    for (size_t c = 0; c < colCount; ++c) {
        cursor = AlignUp(cursor, kAlignBytes);
        if (outOffsets) outOffsets[c] = cursor;
        cursor += strides[c] * count;
    }
    return cursor;
}
```

每列的末尾都要落在块容量内。将行数作为搜索变量，用布局计算的结果判断当前行数能否放入一个块。

*求出块能容纳的最大实体数（C++ 片段）*

```cpp
// @title: 块容量求解 | 先按估算上界试算再逐行回退，直至末尾不越界
size_t SolveChunkCapacity(const size_t* strides, size_t colCount, size_t* outOffsets) {
    size_t rowBytes = 0;
    for (size_t c = 0; c < colCount; ++c) rowBytes += strides[c];
    size_t n = (rowBytes > 0) ? (kChunkBytes - kHeaderBytes) / rowBytes : 0;
    while (n > 0 && ComputeEndOffset(n, strides, colCount, nullptr) > kChunkBytes) {
        --n;
    }
    ComputeEndOffset(n, strides, colCount, outOffsets);
    return n;
}
```

列首对齐不能让每个元素都对齐64字节。两个任务分别写相邻行时，仍可能写同一缓存行，发生假共享。位置区间需要独占，任务边界还要结合字节地址安排。结构连续本身不保证线程安全。

块内行列已经排好，接下来的问题变成：系统拿到一次查询条件，怎样从成堆的原型里挑出能处理的块，并且只扫需要的部分。

## 查询与批量更新

### 匹配组件并更新位置

更新位置要求 P、V，排除D。对原型掩码m，匹配条件为`(m & (P|V)) == (P|V)`且`(m & D) == 0`。组合3与7均满足，组合1缺少速度，组合11带停用标签，二者跳过。生命值不影响查询是否匹配，因为系统要求的是组件子集。

系统先找匹配原型，然后枚举这些原型当前的非空块，最后按行计算。下面是单线程机制伪代码，位置单位为米，速度为米每秒，dt为秒。第i行的各列属于同一个实体。

*按块更新包含位置与速度的实体（伪代码）*

```text
// @title: 按块积分位置 | 查询取组件子集交集，带停用标签的组合被整块排除
// 查询要求同时包含 P 和 V。
// 带 D 标记的块排除在外。
// 同一块的列共享行索引。
for chunk in query(required=P|V, excluded=D):
    // 只遍历已占用的行。
    // 速度单位应与时间步匹配。
    for i in range(chunk.count):
        // 本次更新直接写回位置列。
        // 遍历期间保持块结构稳定。
        position[i] = position[i] + velocity[i] * dt
```

实体4的位置为`(1,2,3)`、速度为`(2,-4,6)`，dt=0.5时得到`(2,0,6)`。只有位置的实体7保持原值，带D的实体9即使有速度也保持原值。这个输入同时检验计算与过滤，避免一个总数正确的查询掩盖错误匹配。

### 缓存匹配结果

匹配原型集合可以缓存，但块集合会随实体数量变化。第123个P、V实体需要第二个块，缓存若只保存首次查询得到的块，就会漏掉新实体。参考实现缓存原型掩码，每次再取这些原型的当前块。创建新原型时清除匹配缓存。这样新增块直接沿用已缓存的原型掩码，新组合出现时通过清除缓存自动纳入后续查询。

以下参考实现演示按原型掩码缓存匹配集合并在块内线性积分。输入位置 `pos` 单位为米、速度 `vel` 单位为米每秒、步长 `dt` 单位为秒，原型版本 `archetypeVersion` 递增时自动刷新匹配缓存。

*按必需和排除掩码筛选原型（C++ 片段）*

```cpp
// @title: 掩码筛选原型 | 版本号未变则复用上次的原型索引列表
struct Vec3 { float x, y, z; };
struct ChunkView { uint32_t count; Vec3* pos; const Vec3* vel; };
struct Archetype { uint32_t mask; std::vector<ChunkView> chunks; };

struct QueryCache {
    uint32_t requiredMask, excludedMask;
    uint64_t cachedVersion = UINT64_MAX;
    std::vector<size_t> matchedIndices;
};

void IntegratePositions(std::vector<Archetype>& archetypes, uint64_t archetypeVersion,
                        QueryCache& cache, float dt) {
    if (cache.cachedVersion != archetypeVersion) {
        cache.matchedIndices.clear();
        for (size_t a = 0; a < archetypes.size(); ++a) {
            uint32_t m = archetypes[a].mask;
            if ((m & cache.requiredMask) == cache.requiredMask && (m & cache.excludedMask) == 0)
                cache.matchedIndices.push_back(a);
        }
```

保存本次查询使用的原型版本。下次版本相同时可以复用原型索引，实际更新仍要遍历各原型当前的块。

*按时间步长更新匹配块的位置列（C++ 片段）*

```cpp
// @title: 块内线性积分 | 每块只遍历已占用行，三轴各自独立更新
        cache.cachedVersion = archetypeVersion;
    }
    for (size_t a : cache.matchedIndices) {
        for (ChunkView& c : archetypes[a].chunks) {
            for (uint32_t i = 0; i < c.count; ++i) {
                c.pos[i] = {c.pos[i].x + c.vel[i].x * dt, c.pos[i].y + c.vel[i].y * dt,
                            c.pos[i].z + c.vel[i].z * dt};
            }
        }
    }
}
```

读[参考实现](../examples/mechanism_depth/ecs/ecs.py)的 `query_chunks`，可以用三个掩码检查缓存到底存了什么。P、V、H、D 分别占 1、2、4、8 这四个位。查询要求 P 和 V，排除 D。组合 3 与 7 都满足 `mask & 3 == 3` 且 `mask & 8 == 0`，组合 11 则被排除。

第一次只有组合 3，缓存中只记 3。再加入一个组合 3 的块，查询会沿组号重新枚举块，因此能找到新块。首次出现组合 7 时，原来缓存的组号列表却不知道它。`_append` 在创建新组时清空查询缓存，下一次查询才会补上 7。缓存组号能少做掩码比较，也让块内行搬迁无须逐项更新查询结果。

只要工作量集中在“查得到、照着算”，连续布局就一直有优势。可一旦有人给实体加了一个组件，块内每一行的字节含义都变了——这套顺序假设随即被打破。

## 结构搬迁与引用失效

现在让一名角色获得生命值组件。它从只含位置和速度的块转入多一列的块，旧行还要由另一名角色填补。两名角色的身份都没有变，两份组件地址却都可能失效。

### 搬迁组件并更新位置表

顺序访问依赖块中所有行具备相同字段。实体4增加H后，其布局发生变化，必须迁到组合7的块。假设源块实体列为`[4,7,9]`。先在目标块追加实体4，复制P和V，并将H初始化为80。再用源块末行实体9填补第0行，源块变成`[9,7]`。

*搬迁实体并修正交换删除后的行号（伪代码）*

```text
// @title: 加组件搬迁 | 目标块先建新行，源块末行填补空洞并同步位置表
// 先确保目标行能完整构造。
validate all new values
append entity 4 to destination; copy P,V; initialize H
// 搬迁后实体表改指新位置。
location[4] = (destination, newRow)
if removedRow != lastRow:
    // 末行填补空位时同步更新索引。
    copy every source column from lastRow to removedRow
    location[source.entity[removedRow]] = (source, removedRow)
source.count -= 1
```

复制全部列很关键。只改实体ID列会让实体9拿到实体4的位置，只复制P而漏掉V会让它用错速度。填洞以后还必须把`location[9]`从第2行改为第0行。否则通过身份查找它时会读到已失效的行。删除末行时直接将块计数减一、省略填洞步骤，首行搬迁与末行删除两个分支都需要检查。

跟踪位置表的两处写入。迁移实体先指向目标块，补上空位的实体再指向源块的新行。

```mermaid
flowchart LR
    M1["校验新增组件值合法性\n失败则保留原块与原行"] --> M2["目标原型块追加新行\n复制共有列 P / V 并初始化新列 H"]
    M2 --> M3["更新位置表\nlocation[entity] = (dstChunk, newRow)"]
    M3 --> M4{"removedRow 是否为\n源块末行?"}
    M4 -->|"是"| M6["source.count -= 1\n源块旧组件指针全部失效"]
    M4 -->|"否"| M5["末行全部列搬入 removedRow 填洞\n更新 location[movedEntity]"]
    M5 --> M6
```

*为实体增加生命值时，先在新块完成复制，再从源块删除旧行并修正位置表。*

### 迁移后的地址与引用

稳定 ID 通过位置表间接定位数据，组件地址则直接指向某次布局。迁移前保存的实体4位置地址仍指向源块第0行，现在该行属于实体9。因此引用失效会直接导致数据错写，沿用旧地址将修改已经迁入该槽位的另一个实体。遍历中直接搬迁还可能把尚未访问的末行移到已访问位置，导致漏处理。

结构命令可以先记录实体身份和操作，等所有持有旧引用的任务结束后执行。刷新后重新查询地址。示例通过迭代作用域直接拒绝结构修改，让错误在发生时可见。工程命令缓冲还需定义冲突顺序、实体销毁和新建规则。本模型没有实现并发调度或带世代计数的实体复用，C++组件还需处理构造、析构与搬迁约束。

### 写入前的范围检查

输入验证也必须发生在移除源行之前。参考实现先检查生命值能否编码成int32，超范围时抛错并保持原位置。如果先删除源数据再尝试初始化新组件，失败会让实体丢失。完整存储系统还需按异常与内存分配策略设计提交和回滚。

下面的代码处理实体从 `P|V` 源块迁入 `P|V|H` 目标块时的迭代期拦截、前置数值校验、整行搬迁与末行填洞。输入生命值 `healthInput` 为 64 位有符号整数，校验通过后才修改源块与位置表。

*校验生命值并复制实体到目标块（C++ 片段）*

```cpp
// @title: 校验并迁移到新原型 | 遍历期拦截、范围校验均在改动源块之前
struct EntityLocation { uint32_t chunkId, row; };
struct RawChunk {
    uint32_t id, count, capacity;
    uint64_t* entities;
    std::vector<uint8_t*> cols; std::vector<size_t> strides;
};

bool MigrateAddHealth(uint64_t entity, int64_t healthInput, uint32_t iteratingDepth,
                      RawChunk& src, RawChunk& dst, std::unordered_map<uint64_t, EntityLocation>& loc) {
    if (iteratingDepth > 0 || dst.count >= dst.capacity) return false;
    if (healthInput < INT32_MIN || healthInput > INT32_MAX) return false;
    auto it = loc.find(entity);
    if (it == loc.end() || it->second.chunkId != src.id) return false;

    uint32_t removedRow = it->second.row, newRow = dst.count++;
    dst.entities[newRow] = entity;
    for (size_t c = 0; c < src.cols.size(); ++c)
        std::memcpy(dst.cols[c] + newRow * dst.strides[c], src.cols[c] + removedRow * src.strides[c], src.strides[c]);
    int32_t health = static_cast<int32_t>(healthInput);
    std::memcpy(dst.cols.back() + newRow * sizeof(int32_t), &health, sizeof(int32_t));
    loc[entity] = {dst.id, newRow};
```

迁移实体的位置表已经指向新块。若源块删掉了中间一行，还要搬动末行的所有组件，并改写该行实体的位置。

*用源块末行补齐空位并更新索引（C++ 片段）*

```cpp
// @title: 末行填洞 | 复制全部列后同步被搬实体的位置表条目
    uint32_t lastRow = --src.count;
    if (removedRow != lastRow) {
        uint64_t moved = src.entities[lastRow];
        src.entities[removedRow] = moved;
        for (size_t c = 0; c < src.cols.size(); ++c)
            std::memcpy(src.cols[c] + removedRow * src.strides[c], src.cols[c] + lastRow * src.strides[c], src.strides[c]);
        loc[moved] = {src.id, removedRow};
    }
    return true;
}
```

## 布局收益与工作负载

结构变化把顺序读写的收益转移到了另一条成本路径。每帧反复增删H，会持续复制P、V并修补位置。若H只是一个频繁变化的逻辑状态，可以保留组件、改状态字段，再让系统过滤。这样减少搬迁，却增加字段常驻和分支。停用标签D在本模型中也是结构变化。框架提供的启用位可能采用另一种过滤实现，需按目标版本核对。

大量低占用原型还会留下许多半空块。例如容量112的块只装一行时，连续布局没有形成足够批量。遍历很多小块又增加切换成本。与对象系统的逐实体桥接同样可能重新引入随机访问。评估时固定实体规模、组合分布和结构变化次数，同时测位置循环、查询维护、搬迁与桥接的总耗时，才能判断这一工作负载是否受益。

| 布局或状态组织方式 | 热点字段缓存覆盖 (P+V 64 实体示例) | 结构变更与指针特征 | 适用工作负载边界 |
| --- | --- | --- | --- |
| 数组结构 (AoS, 64B/记录) | 触及 64 条缓存行 / 4096 B（利用率 37.5%） | 单实体字段集中，修改局部成员指针稳定 | 单实体或高频读写整对象的稀疏逻辑 |
| 紧凑列结构数组 (SoA) | 触及 24 条缓存行 / 1536 B（两列连续） | 同构数据紧密排列。单实体反占 2 条缓存行 (128 B) | 组件集合固定、大规模同构数值批处理 |
| 原型分块 (Archetype Chunk) | 4096 B 块内按列 64B 对齐（P+V 122 行，含 H 112 行） | 增删组件触发整行搬迁与末行填洞，旧指针立即失效 | 实体多组合批量更新，遍历频次远高于改型 |
| 常驻状态字段 / 启用位 | 随目标原型块顺序扫描，增加字段常驻与条件分支 | 避免每帧增删组件造成的块间复制与位置表修补 | 频繁切换开关的逻辑状态（如冷却、临时停用） |

## 实验与适用范围

在仓库根目录执行`python -B 知识库/examples/mechanism_depth/ecs/test_ecs.py`。11 项测试覆盖实际缓冲区地址、最大容量与对齐、查询子集与排除、新块和新原型、首行和末行搬迁、输入失败保留源数据、迭代期拒绝结构修改，以及位置积分。随机测试还让160个实体经历300次增删H，与按实体身份保存的独立数据逐项比较，每次检查位置表和全部有效行一致。

读者可把末行填洞后的`location`更新删去，再运行迁移测试。第一次填洞后就会出现位置不变量失败。也可把查询缓存改成固定块列表，观察第123个实体漏查。两个失败直接对应正文的数据变化。缓存覆盖函数统计假定行宽下触及的缓存行集合，未测量真实CPU缓存未命中、引擎性能或并发正确性。

## 相关主题

**试一试**　每帧只更新位置和速度，为什么还会把角色名字读进缓存？

> [!question]- 展开看推理
> 按对象连续排列时，不需要的字段也可能落在同一缓存行。按组件分列能让连续读取集中在真正要更新的数据上。

[[00_知识库说明/知识地图#场景对象与组件|返回专题，选择其他读法]]

[[23_引擎运行系统/引擎世界与对象模型|引擎世界与对象模型]] 解释为什么实体身份在迁移后仍然有效。要并行遍历不同块，先按 [[23_引擎运行系统/任务系统|任务系统]] 确定结构修改可以发生的阶段。

## 参考资料

- **Mike Acton，[Data-Oriented Design (DOD)](https://www.dataorienteddesign.com/dodmain/)**　数据布局先于代码结构的原始论述，本页 AoS/SoA 与块内成列的取舍以此为前提。
- **Unity [Entities 1.0.16结构变化](https://docs.unity3d.com/Packages/com.unity.entities@1.0/manual/concepts-structural-changes.html)**　组件增删、块间迁移、末行填洞、直接引用失效与同步点。本页4096字节为教学布局。
- **知乎专栏，[Unity ECS 内存分配器原理详解](https://zhuanlan.zhihu.com/p/378810090)**　Unity ECS 分配器如何组织块与实际内存，可与本页的手算容量互相印证。
- **本页[显式字节缓冲区实现](../examples/mechanism_depth/ecs/ecs.py)与[测试](../examples/mechanism_depth/ecs/test_ecs.py)**　支撑本页数值、地址、查询和迁移推演。
