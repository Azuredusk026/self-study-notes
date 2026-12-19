# GPU粒子系统

*[[00_知识库说明/知识地图#火焰、烟雾与粒子|火焰、烟雾与粒子专题]]　·　入门读 [[10_VFX与模拟/VFX效果组合|特效组合]]*

粒子系统首先要决定哪些元素拥有独立状态。碎片各自碰撞、死亡和触发事件，需要追踪每个粒子的身份。漂浮尘埃若允许重复轨迹，可用 [[10_VFX与模拟/相机周围的空气粒子|相机周围的空气粒子]] 复用一组状态。模拟数量、提交实例数与实际覆盖像素应分别统计。

在动手写 compute 之前，先把资源和单位约定说死。粒子状态用**结构化缓冲**按槽位存，容量是编译期常量，`_Counters` 的 0、4、8 三个偏移分别放空闲数、当前列表计数和下一粒子的编号。位置与速度为世界坐标下的米和米每秒，年龄与寿命用秒，`deltaTime` 也是秒；观察深度比较前一律转成沿相机前向的正米数。缓冲区状态靠 UAV 屏障衔接，模拟、排序、间接绘制各读各的字段。

一颗粒子从发射到画出来会经过五个关节：

1. **生命周期与身份**：发射余数、回收机制，以及为什么压紧后的数组下标不能当身份。
2. **一颗火星怎样占用和归还显存**：固定槽池、空闲列表与原子 CAS 领取，以及数量守恒的自检方法。
3. **存活列表怎么压紧**：双重写入、组内排他前缀和，以及走屏障时为什么不能提前 return。
4. **画出来之前还要做什么**：排序键的位翻转技巧、间接绘制参数的回填与容量限幅。
5. **碰撞与验证**：场景深度、SDF、Heightfield 各自的边界，以及停止发射后该看哪几个计数器。

## 粒子生命周期

### 粒子、发射器与系统

粒子保存单个元素的状态，例如：

- 位置、速度、年龄、寿命；
- 颜色、尺寸、旋转；
- 随机种子、自定义数据；
- 网格、材质和帧索引。

发射器决定每秒产生多少粒子、何时集中发射一批、每颗粒子从哪里出发。多个发射器组成一个系统，共享播放时间、事件和包围范围。

一个爆炸可能由火球、烟、火星、冲击波、碎片、光源和声音组成。它们应共享时间与玩法语义，但不一定使用同一种模拟或材质。

### 生命周期

最基本的流程是发射 → 初始化 → 更新 → 渲染 → 回收。每帧应确保年龄超过寿命的粒子被回收。只生成不回收会让存活数量持续增长。

若每秒发射 10 颗、每秒更新 60 次，直接向下取整会一颗也发不出。把不足一颗的余数留到下一帧，平均每 6 帧就能发出一颗。设发射率为 r，上一帧余数为 a。

$$
n=\lfloor r\Delta t+a\rfloor,\qquad a'=r\Delta t+a-n
$$

$r$ 是每秒发射率，$a$ 是上一帧余数。这样帧率变化时平均数量仍稳定。Burst 则在事件时一次生成指定数量。

压紧后的数组下标会随并行调度变化，因而不能把它当作稳定身份。随机不应直接依赖线程执行顺序。使用粒子稳定ID、发射器 Seed 和发射序号派生随机数，才能重放和调试。

### 基础积分

简单粒子常用 Semi-implicit Euler：

$$
\mathbf{v}_{t+\Delta t}=\mathbf{v}_t+\mathbf{a}_t\Delta t
$$

$$
\mathbf{x}_{t+\Delta t}=\mathbf{x}_t+\mathbf{v}_{t+\Delta t}\Delta t
$$

它足以表现重力、风、Drag 和简单吸引力。视觉特效以数值稳定和美术可控为优先，接受近似积分误差。

大 `Delta Time` 会导致高速粒子穿过碰撞体。可以限制最大步长、增加 Substep，或对高速轨迹使用 Sweep。

## CPU 粒子

CPU 适合：

- 需要精确玩法事件和物理查询；
- 数量较少但行为分支复杂；
- 需要网络同步或 CPU 读取结果；
- 平台不支持所需 Compute 能力。

数据应使用按字段分离的数组或紧凑分块，避免每粒子独立对象和分配。更新任务可按发射器/分块并行，但发射、回收与事件队列需要清楚的所有权。

CPU 模拟后仍要把实例数据上传 GPU。数量很大时，模拟和上传都会成为瓶颈。

## 一颗火星怎样占用和归还显存

### GPU 粒子池

GPU 粒子通常预分配固定容量的结构化缓冲，以静态槽位池替代逐帧动态分配。常见资源：

- 粒子状态 Pool；
- 存活列表；
- 空闲列表；
- 发射 Request；
- 排序键/索引；
- 间接绘制 Arguments；
- 事件缓冲。

空闲列表保存可复用槽位。发射从空闲列表取索引并初始化；更新遍历存活列表，仍存活的写入下一帧存活列表，死亡的归还空闲列表。

### 用四个槽位走完一帧

容量为 4，旧存活槽位为 `[0,2]`，空闲栈为 `[1,3]`。先发射两个粒子，从栈顶领取 3 和 1。更新时槽位 0 死亡，得到存活集合 `{2,3,1}` 和空闲栈 `[0]`。按此调度，槽位 0 最早在下一轮发射时复用。若先更新再发射，则可以立即复用 0，两个发射请求将领取 0 和 3。两种调度最终存活数相同，槽位归属不同。重复归还 0 还会让两个发射线程领到同一槽位。

池管理还要满足数量守恒：本帧存活数加空闲槽位数等于总容量，每个槽位恰属于其中一个集合。死亡槽位只归还一次，新发射请求最多消费可用数量。调试时可以给每个槽位累计出现次数，检查重复和遗漏；只看总数相等可能掩盖一个槽位重复、另一个丢失。固定随机种子保证随机输入一致，浮点运算和原子追加顺序仍可能使跨设备的位级结果不同。

下面的位置用米，速度用米每秒，年龄和寿命用秒。`_Counters` 的三个偏移分别存空闲数、当前绑定列表的计数和下一粒子的编号。

*// @title: 固定槽位粒子结构与池化缓冲 | 每槽自带 stableId，便于跨帧追踪*

```hlsl
struct ParticleSlot {
    float3 positionWS; float age;       // 世界位置(m)与已存活时间(s)
    float3 velocityWS; float lifetime;  // 世界速度(m/s)与总寿命(s)
    uint   stableId;   uint  flags;
};

RWStructuredBuffer<ParticleSlot> _ParticlePool;
RWStructuredBuffer<uint>         _FreeList;
RWStructuredBuffer<uint>         _AliveList;
RWByteAddressBuffer              _Counters; // 0: FreeCount, 4: AliveCount, 8: NextId
```

多个线程可能同时看到最后一个空位。用原子比较交换尝试把空闲数减一，只有成功的线程能取走对应槽号。`stableId` 随发射递增，计数回绕时需要处理仍在使用的旧编号。并行领取的顺序不固定，需要跨次重放时可提前给发射请求编号。

*// @title: 无下溢 CAS 领取空闲槽 | 比较交换失败就用读回值重试*

```hlsl
[numthreads(64, 1, 1)]
void EmitParticlesCS(uint tid : SV_DispatchThreadID)
{
    if (tid >= _EmitCount) return;
    uint curFree = _Counters.Load(0);
    while (curFree > 0) {
        uint prevFree;
        _Counters.InterlockedCompareExchange(0, curFree, curFree - 1, prevFree);
        if (prevFree == curFree) break;
        curFree = prevFree;
    }
    if (curFree == 0) return; // 空闲列表已耗尽，拒绝超额发射

    uint slot = _FreeList[curFree - 1];
    uint stableId, aliveIdx;
    _Counters.InterlockedAdd(8, 1, stableId);
    _ParticlePool[slot] = InitParticleFromSeed(stableId, _EmitterSeed, _EmitterOriginWS);
    _Counters.InterlockedAdd(4, 1, aliveIdx);
    _AliveList[aliveIdx] = slot;
}
```

### 一帧 GPU 模拟

下面按先发射、后更新的顺序调度。固定槽池示例中的 `_AliveList` 与偏移 4 的计数器在发射时表示**本帧新生列表**。上帧存活列表和本帧压紧输出各有独立计数，交换后要把当前列表及其计数绑定给绘制。若采用同一输入列表尾部追加，发射前计数应保留旧存活数。

1. 清零新生、压紧输出和事件计数，保留上帧存活数、空闲数与 ID 序号；
2. 发射 Pass 消费请求和空闲槽位；
3. 更新 Pass 遍历旧存活与新生两组，分别只更新一次；
4. 碰撞/事件 Pass 产生事件；
5. Compact 存活列表；
6. 可选剔除、LOD 与排序；
7. 写 Indirect Argument；
8. 间接绘制。

发射写完后才能遍历新生列表，更新结束后才能读取存活列表。生成间接绘制参数后，还要把缓冲从可写状态转换到间接读取状态。漏掉同步时，画面可能随机少一批粒子，或多画出上一帧的数量。

```mermaid
flowchart LR
    Reset["1. 清零新生与输出计数\n保留旧存活与空闲数"] --> Emit["2. 发射 Pass\n(消费 Request 与空闲槽)"]
    FreePool["空闲列表\n(FreeList)"] -->|"领取空闲槽"| Emit
    Emit --> Sim["3. 更新与碰撞 Pass\n(积分、寿命与事件)"]
    AlivePrev["上帧存活列表\n(AlivePrev)"] --> Sim
    Sim -->|"存活: 原子压紧"| AliveCurr["本帧存活列表\n(AliveCurr)"]
    Sim -->|"死亡: 单次归还"| FreePool
    AliveCurr --> Sort["4. 剔除与可选排序\n(视图深度键)"]
    Sort --> Args["5. 写 Indirect Args\n(UAV 到 Indirect 屏障)"]
    Args --> Draw["6. 间接绘制\n(Billboard / Mesh / Ribbon)"]
```
*图 1 · 死亡粒子归还槽号，存活粒子进入绘制列表。*

### 另一种布局，把存活记录连续写到新数组

前面的做法只移动槽号，粒子记录留在原位。下面改为把整条存活记录从 `InputParticles` 复制到 `OutputParticles`。每帧行号可能变化，身份随记录复制。两个例子用不同的数据布局，回收方式也不同。

*// @title: 双缓冲积分与原子压紧 | 旧数组只读，新数组按计数连续写入*

```hlsl
[numthreads(64, 1, 1)]
void Simulate(uint id : SV_DispatchThreadID)
{
    if (id >= inputCount) return;
    Particle p = InputParticles[id];
    p.velocity += gravityWS * deltaTime;
    p.position += p.velocity * deltaTime;
    p.age += deltaTime;
    if (p.age < p.lifetime) { // 仅保留未超寿命粒子并原子压紧到输出数组
        uint dst;
        InterlockedAdd(AliveCount[0], 1, dst);
        OutputParticles[dst] = p;
    }
}
```

派发前要把 `AliveCount` 清零，并确保上一轮写入已完成；模拟后再用计数生成间接绘制参数。原子追加在粒子很多时可能争用，分组前缀和能进一步优化。验证时读取少量计数器或在 GPU 调试器中检查：片段要求 `inputCount` 不超过输出容量，且每个输入最多输出一次；生产流程还要把发射的需求一起纳入容量预算。`AliveCount` 不得超过输出容量，死亡粒子不能残留到 Draw。

### 一组火星怎样只申请一次输出位置

`InterlockedAdd` 把计数器增加前的值写入 `dst`，每颗活火星各占一行。可以先在组内数出每个线程前面有几颗活火星。这个排除自身的累计数叫**排他前缀和**。拿 8 个线程模拟火焰边缘的一组粒子，末尾两个线程越过了输入长度。

```text
线程号            0  1  2  3  4  5  6  7
仍然存活          1  0  1  1  0  1  0  0
前面存活数        0  1  1  2  3  3  4  4
输出行号          9  · 10 11  · 12  ·  ·
```

末线程的前缀加自身标记得到组总数 4。让一个线程对 `AliveCount` 加 4，假设取回旧值 9，它就把 9 写进组共享内存。完成组同步后，存活线程用 `9+前面存活数` 写回，下一个成功申请的组从 13 开始。原来四次全局原子操作合成一次，代价是组内扫描和同步。

改写上面的 `Simulate` 时，越界线程把存活标记设为零，跳过读粒子，仍要走过所有组屏障。若沿用开头的提前返回，最后一组就可能只有部分线程到达屏障。多组申请区间的先后仍取决于调度，火星的随机种子要跟着粒子身份走。

### Bounds 与可见性

CPU 不知道 GPU 粒子的最终位置时，很难得到紧致包围范围。固定巨大包围范围会让离屏系统无法剔除；过小则粒子突然消失。

方案包括：

- 按最大速度和寿命预估固定包围范围；
- GPU Reduction 计算包围范围，异步回读给下一帧 CPU；
- 按空间 Tile 管理粒子；
- 系统不可见时降低频率或停止发射，但谨慎处理重新出现时的时间状态。

GPU 回读会引入延迟，不能为了实时包围范围强制同步。

## 粒子绘制

### 面片、网格与轨带

Billboard 用面片朝向摄像机。它顶点少，但透明区域可能很大。

网格粒子适合碎片、石块和简单 Crowd。可通过 Instancing 绘制，并从粒子缓冲读取变换、颜色和动画帧。

Ribbon/Trail 按历史点生成带状网格。Catmull-Rom 等曲线可平滑轨迹，但过密采样会增加顶点，过稀会在急转弯处折断。还要处理宽度方向、UV 距离和相机朝向。

### 轨迹材质与连续采样

Trail UV 常用 U 表示沿轨迹累计距离，V 表示横向。按沿轨迹累计距离映射 U 坐标，可使纹理尺度与物理长度绑定，在采样密度变化时保持纹理比例稳定。

转弯处宽度方向可能翻转。生成网格时应保持连续标架，或使用面向相机的轨带并处理相机方向接近平行时的退化。

透明 Ribbon 的自交无法通过简单排序完全解决。可改用 Additive、缩短寿命、控制轨迹形状，或在关键效果使用 OIT/专门网格。

### 排序

普通透明混合需要从后往前画。先画一团烟再画另一团，只有两团在深度上分开时才容易排对。相互穿插时可把两组粒子放进同一个列表排序。若两张大面片彼此相交，按中心深度排序仍会局部出错。

GPU 可生成视图深度排序键，再用基数排序、双调排序或并行合并。排序成本随粒子数量增长，且会额外读写缓冲。

不同混合模式与效果类型对排序精度要求各异：

- 在统一混合方程、无额外深度副作用时，纯加法或纯乘法混合可交换顺序；
- 烟雾可接受近似分桶；
- 小而快速的火星可以关闭排序；
- 关键透明层再使用精确排序。

对已剔除相机后方粒子的列表，把有限非负观察深度编码成整数键。这样按键从小到大排，就能先画远处粒子。

*// @title: 浮点深度转降序排序键 | 非负浮点位模式取反，升序即从远到近*

```hlsl
struct ParticleSortKey { uint depthKeyDesc; uint slotIndex; };
RWStructuredBuffer<ParticleSortKey> _SortKeys;
RWByteAddressBuffer                 _IndirectArgs; // 0:VertCnt, 4:InstCnt, 8:StartVert, 12:StartInst

uint FloatToDescendingSortKey(float positiveDepth)
{
    // 非负 IEEE-754 浮点数按位取反后，无符号升序基数排序对应从后向前顺序
    float safeDepth = (isfinite(positiveDepth) && positiveDepth > 0.0) ? positiveDepth : 0.0;
    return ~asuint(safeDepth);
}
```

这里把 `_AliveList` 和偏移 4 的计数重新绑定到**本帧待绘制列表**。0 号线程写间接绘制参数，其他线程按槽号生成排序键。即使可见数为零，也要执行至少一组线程或预先清空实例数，否则可能沿用上帧参数。排序完成后再按排序结果取槽号绘制。

*// @title: 生成排序键与间接参数 | 实例数限幅到容量，零可见也要执行*

```hlsl
[numthreads(64, 1, 1)]
void BuildSortKeysAndArgsCS(uint tid : SV_DispatchThreadID)
{
    uint safeAlive = min(_Counters.Load(4), _MaxCapacity);
    if (tid == 0u)
    {
        _IndirectArgs.Store4(0, uint4(6u, safeAlive, 0u, 0u)); // 6 顶点 Billboard + 限幅实例数
    }
    if (tid >= safeAlive) return;

    uint slot = _AliveList[tid];
    float3 posVS = mul(_ViewMatrix, float4(_ParticlePool[slot].positionWS, 1.0)).xyz;
    float linearDepth = isfinite(posVS.z) ? abs(posVS.z) : 0.0;

    ParticleSortKey entry;
    entry.depthKeyDesc = FloatToDescendingSortKey(linearDepth);
    entry.slotIndex = slot;
    _SortKeys[tid] = entry;
}
```

## 碰撞

CPU Physics 对数十万粒子过贵。GPU 粒子常用：

- 场景深度：便宜，但只能碰当前视图可见表面，屏幕后信息缺失；
- SDF/Distance Field：支持体积查询，但需要内存和更新；
- Heightfield：适合地面；
- 简化图元/Analytic Collider；
- Hardware 射线查询：质量高但成本与平台支持需评估。

深度碰撞要把粒子投影到屏幕 UV，比较粒子视图深度与场景深度，并用重建法线反射或衰减速度。相机外和被前景遮挡的碰撞都不可靠。

下面比较粒子和场景表面沿相机前向的深度。只有落在 `_CollisionThickness` 范围内才做反弹。深度差以米计，在斜坡上与沿表面法线的真实穿透距离不同。

*// @title: 屏幕深度穿透检测 | 相机后方与屏幕外直接拒绝*

```hlsl
bool TryComputeDepthPenetration(float3 posWS, out float2 screenUV, out float penetration)
{
    screenUV = 0.0;
    penetration = 0.0;
    float4 clipPos = mul(_ViewProjMatrix, float4(posWS, 1.0));
    if (clipPos.w <= 1e-4) return false;
    float2 ndc = clipPos.xy / clipPos.w;
    screenUV = float2(ndc.x * 0.5 + 0.5, 0.5 - ndc.y * 0.5);
    if (any(screenUV < 0.0) || any(screenUV > 1.0)) return false;

    float rawDepth = _SceneDepthTex.SampleLevel(s_pointClamp, screenUV, 0).r;
    penetration = abs(mul(_ViewMatrix, float4(posWS, 1.0)).z) - LinearEyeDepth(rawDepth, _ZBufferParams);
    return penetration > 0.0 && penetration < _CollisionThickness; // 仅响应薄层穿透，避免穿帮吸附
}
```

检测到有效表面穿透后，响应函数输入世界坐标 `posWS`（米）、速度 `velWS`（米每秒）、弹性系数 `restitution` 与切向摩擦 `friction`，利用重建世界法线计算反弹并推出表面。

*// @title: 反弹与摩擦衰减 | 仅对朝向表面内部的速度分量求反射*

```hlsl
void ResolveScreenDepthCollision(inout float3 posWS, inout float3 velWS, float restitution, float friction)
{
    float2 screenUV;
    float penetration;
    if (!TryComputeDepthPenetration(posWS, screenUV, penetration)) return;

    float3 nWS = normalize(ReconstructNormalWS(screenUV, _SceneDepthTex));
    float vn = dot(velWS, nWS);
    if (vn < 0.0) // 仅对朝向表面内部运动的速度分量施加反弹
    {
        velWS = (velWS - nWS * vn) * (1.0 - friction) - nWS * (vn * restitution);
        posWS += nWS * (penetration + 0.01);
    }
}
```

| 碰撞方案 | 空间覆盖范围 | 存储与更新开销 | 适用场景与主要边界 |
|---|---|---|---|
| 场景深度 | 当前相机可见表面 | 复用现有深度缓冲，零额外场存储 | 屏幕外与前景遮挡后方缺失，适合火花、雨滴等局部效果 |
| SDF / 距离场 | 完整三维体积 | 需维护体素/全局场内存并随场景更新 | 支持体积碰撞、吸引与避障，适合大范围烟雾与法术 |
| Heightfield | 连续地形或水面高度面 | 单张二维高度图，采样开销低 | 仅表达单值高度表面，适合地面落叶与水面交互 |
| 解析图元 Collider | 少量球体、胶囊或平面 | 常量缓冲传参，求交极快 | 仅覆盖简化碰撞体，难以描述复杂建筑轮廓 |
| 硬件射线查询 | 加速结构内全场景几何 | 需维护 BVH 与硬件光追管线 | 精度最高，受平台硬件支持与射线追踪预算约束 |

## Niagara 与 VFX Graph 的架构

现代系统把逻辑拆为系统、发射器、粒子阶段和可复用 Module。参数与数据接口负责从玩法、场景纹理、骨架、SDF 或外部缓冲输入数据。

节点图最终仍要编译成 CPU Vector VM、GPU 着色器或对应执行代码。图可视化不会消除分支、缓冲、同步和着色器 Variant 成本。

可复用模块应定义清楚输入、输出、单位、空间和默认值。隐式读取全局参数的模块很难移植和调试。

## 事件与读回

GPU 事件可以在设备内驱动二级发射器，例如死亡火花生成小烟。若要通知玩法，通常需要异步 Readback，结果会延迟若干帧。

关键命中、伤害和可交互碎片应由玩法/CPU 决定，粒子只表现结果。不要让必须即时可靠的逻辑依赖 GPU 回读。

## 场数据与运动输入

VFX 通常采用低开销空间场驱动运动，以控制实时计算预算：

- 场景深度做屏幕空间碰撞和交界；
- SDF 做体积碰撞、吸引和避障；
- Curl 噪声生成近似无散度的旋涡速度场；
- Vector Field 驱动群体流向；
- Heightfield 模拟水面或地面传播；
- Flipbook 播放 Houdini 离线流体结果。

实时网格流体、Grid/FLIP 和体积烟雾需要更完整的模拟和渲染管线。游戏效果通常将低分辨率模拟、上采样、历史重建与美术参数控制结合，在可控帧预算内满足视觉目标。

## 停止发射后，还有多少粒子在画

- 显示发射、Alive、Dead、Culled、Sorted 数量和容量峰值。
- 检查固定 Seed 下结果是否可复现。
- 用 RenderDoc 检查 Compute 派发、计数器、屏障和 Indirect Args。
- 分开记录模拟、排序、碰撞、Draw 和像素成本。
- 测试暂停、时间缩放、大帧间隔、发射器销毁和场景切换。
- 检查容量耗尽时是拒绝发射、替换旧粒子还是降级，不能静默写越界。

## 相关主题

**试一试**　把 `FloatToDescendingSortKey` 里的位取反去掉，排序后烟雾为什么会「从近画到远」但看不出明显异常？

> [!question]- 展开看推理
> 去掉取反后按键升序排，远处粒子反而排到后面，透明混合顺序颠倒。烟雾贴图多为柔边、低对比，叠加结果只是显得层次发闷，不容易察觉；一旦有大片高对比烟片，前后覆盖关系就会明显错位。检查方法是找出两颗深度已知的粒子，确认先画的是较远那一颗。

**接着读**　[[10_VFX与模拟/相机周围的空气粒子|相机周围的空气粒子]]　·　[[00_知识库说明/知识地图#火焰、烟雾与粒子|回到专题自测]]

- [[03_Shader编程/Compute Shader|Compute Shader]]、[[03_Shader编程/GPU归约与前缀和|GPU归约与前缀和]]、[[03_Shader编程/GPU异步回读|GPU异步回读]]
- [[10_VFX与模拟/VFX效果组合|特效组合]]
- [[13_渲染架构/Draw Call与合批|Draw Call与合批]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]

## 参考资料

- [GPU Gems 3 第23章：High-Speed, Off-Screen Particles](https://developer.nvidia.com/gpugems/gpugems3/part-iv-image-effects/chapter-23-high-speed-screen-particles)：粒子覆盖与离屏合成成本；本文存活池、空闲池和槽位守恒为独立设计。
- [Microsoft：HLSL Wave Intrinsics](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/hlsl-shader-model-6-0-features-for-direct3d-12)：组内前缀和与屏障语义，对应文中的排他前缀压紧。
- [ComputeShader任务调度算法：前缀和与二分搜索](https://zhuanlan.zhihu.com/p/1994516780211802863)：分组前缀和与原子追加的实现对比。
- [Unity ECS 内存分配器原理详解](https://zhuanlan.zhihu.com/p/378810090)：固定容量池与空闲列表的通用设计思路。
