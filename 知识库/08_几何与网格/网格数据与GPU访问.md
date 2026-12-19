# 网格数据与GPU访问

*[[00_知识库说明/知识地图#网格与远景细节|专题与自测 · 网格与远景细节]]*

渲染管线里，一个模型从 DCC 里导出到最终被 GPU 画出来，中间要过好几道数据关口：属性怎么摊平成顶点记录、索引缓冲怎么复用顶点、缓冲怎么上传与回收、三角形顺序怎么排、简化与烘焙怎么保证误差可控。这些环节单独看都很朴素，但每一道都会给顶点数、显存或带宽加上一个可观的系数。一个 8 个角的立方体，如果弄错其中任意一环，最终可能占掉三倍的顶点记录，或者让 Vertex Shader 白跑两遍。

先把术语与度量统一：本文按“**点**（Point）／**顶点**（Vertex）／**面**（Primitive）／**细节**（Detail）”四层讨论几何数据，按字节步长讨论 Vertex Buffer，按 ACMR（每三角形平均缓存未命中次数）讨论索引顺序，按米与像素讨论 LOD 误差。一个立方体只有 8 个角。给六个面各指定一条法线，同一角就有三种朝向。常见**单索引网格**需要 24 条顶点记录，12 个三角形使用 36 个索引。导入后点数变多时，先选一个角看属性，就能知道哪些记录可以合并。顺着一次导入到绘制的完整链路，会依次出现五个典型问题：

1. **DCC 里只有 8 个点，引擎里变成 24 个顶点**：硬边、UV 缝和材质边界各自会把同位置顶点拆开。
2. **花纹被拉到另一侧**：按位置去重后索引指向了错误顶点，轮廓和深度全对但 UV 错了。
3. **顶点布局偏移与着色器格式对不上**：结构体大小正确，Shader 却把压缩法线读成了有符号浮点。
4. **每帧上传动态顶点导致管线停顿**：映射区间仍被在途帧占用，`glBufferSubData` 悄悄等待。
5. **简化误差和包围盒出错**：QEM 矩阵奇异时写出远点，Bounds 没覆盖位移后物体被提前剔除。

## 从导出模型到远处的地形

从最小的实验开始，看清"顶点为什么变多"。

把立方体压扁当成铺路石，沿着顶面中线刻一道槽。先只在法线贴图上画槽，转动灯光，能看到一明一暗两条窄边。把镜头降到路面高度，让槽口对着天空，石头上沿依旧笔直。要让槽口透出天空，顶面和端面都得有顶点沿槽口下移。

试着只取顶面做实验。沿宽度排左边、中线、右边三列，每列前后各一点。原来的两个三角形变成四个，若顶面属性连续，顶点记录从 4 条增到 6 条，索引从 6 个增到 12 个。把中线两点压低 4 cm，得到一条 V 形槽。若槽底两侧要保留不同法线，中线两点各要多存一份，索引数仍是 12。此时只按位置合并，槽底的硬边就会消失。

几块石头可以直接建模。若整条路都要靠近才看清刻痕，[[08_几何与网格/Tessellation与位移|曲面细分与位移]] 可以先在近处补点，再采高度图。只补点时看线框，槽底依然平坦。只给原来的四个角采高度，四角又都读不到中间的凹槽。

把镜头拉远，用平顶替换带槽的顶面。若槽深方向平行屏幕竖轴，垂直视场角 90°，画面高 1080 像素，10 m 深处槽口少掉约 `0.04×540/10=2.16` 像素，30 m 处只差 0.72 像素。[[08_几何与网格/LOD选择|LOD选择]] 用这类偏差决定何时换模型。整条街共用两份模型时，[[26_GPU驱动与虚拟几何/GPU-Driven Rendering|GPU 驱动渲染]] 再把每块可见的石头分给对应的绘制批次。

地形可以从 [[08_几何与网格/Heightfield地形|高度场地形]] 的一排高度样本开始。把山坡导成模型后，[[08_几何与网格/网格表面权重绘制与接缝验证|网格表面权重绘制与接缝验证]] 解决跨缝铺路，[[08_几何与网格/地形转网格与移动端对照实验|地形转网格与移动端对照实验]] 比较近景材质、远景纹理和碰撞成本。

## Point、Vertex 与 Primitive

槽口这个例子已经说明：几何数据的"分层"决定了哪些属性可以共享。先把四层概念对齐，再谈导出。

不同软件对这些词的定义不完全相同。理解时先看属性属于哪一层：

- **Point** 表示共享空间位置，Houdini 常把位置 `P` 和可共享属性放在这里；
- **Vertex** 是一个 Primitive 对 Point 的引用，适合存每个面角不同的 UV、法线；
- **Primitive** 表示三角形、多边形或曲线段，可保存材质 ID、组和面属性；
- **Detail** 是整份几何只有一份的数据，例如导出设置或管线元数据。

GPU Vertex Buffer 通常没有 Houdini 这种分层。导出器要把所需属性摊平成顶点记录。在传统单索引顶点输入中，同一位置对应的法线、切线、UV或颜色不同，就需要不同顶点记录。Vertex Pulling可分别索引属性，属于另一种数据布局。当材质边界仅划分独立 Draw 且边界两侧顶点属性相同时，这些顶点仍可共享同一份顶点记录。

按每条 20 B、每个索引 2 B 估算，上面的立方体占 `24×20+36×2=552 B`。误用 8 个位置来算只得到 232 B。这里还没计入缓冲对齐及其他属性流。

```mermaid
flowchart LR
    DCC["DCC 几何分层\nPoint / Vertex / Primitive"] --> Flatten["面角属性展开\n按完整属性键去重拆分"]
    Flatten --> Layout{"顶点布局"}
    Layout -->|"主材质 Pass"| Inter["交错布局\n连续读取全属性"]
    Layout -->|"Depth / Shadow / 动态位置"| Split["分离布局\n按流独立读取与更新"]
    Inter --> Order["索引与重排\n16/32 位索引 + 缓存/Overdraw 权衡"]
    Split --> Order
    Order --> Upload["上传缓冲，按帧分配写入区间"]
    Upload --> Contract["检查包围盒、子网格、挂点与碰撞体"]
```
*图 1 · 导出阶段决定哪些顶点可以共用，绘制阶段决定读取哪些属性。*

### 面角属性展开

导出器按图元的每个面角读取最终属性，构造完整键 `(position, normal, tangent, uv, color, skin...)`。哈希表中已有相同键时复用索引，否则追加顶点记录。只以位置作为键会把UV缝和硬边错误焊接；对浮点使用容差合并则可能改变遮罩、蒙皮或边界，应先定义允许误差再量化。下面伪代码输入已完成空间转换与编码的三角形面角属性序列 `triangleCorners`，输出去重后的顶点列表 `vertices` 与索引列表 `indices`：

*按完整编码属性键展开并去重面角顶点（伪代码）*

```text
// @title: 面角属性展开 | 用完整属性键去重，位置相同但属性不同要拆记录
vertices = []; indices = []; lookup = {}
for corner in triangleCorners:
    key = 完整的已转换、已编码顶点属性
    if key not in lookup:
        lookup[key] = len(vertices)
        vertices.append(key)
    indices.append(lookup[key])
```

空间转换和编码应先统一。例如导出后UV不同的两个角，即使位置相同也保留两条记录；同一顶点被重复引用则共享索引。CPU实现`flatten_corners`以精确属性键处理这两种情况，工程中还需保留材质分组和拓扑映射。

## Vertex Buffer 与 Index Buffer

顶点记录展开完，接下来的问题是这些记录怎么被绘制调用消费，以及 16 位索引够不够用。

Vertex Buffer 以固定步长保存 Position、Normal、Tangent、UV、Color、Bone Index/Weight 等属性。Index Buffer 用索引组合三角形，使相邻三角形复用相同顶点。

没有索引时，两个共享边的三角形需要提交 6 个顶点。使用索引后，矩形通常只需要 4 个顶点和 6 个索引。复用能减少顶点数据和 Vertex Shader 重复执行，但前提是两个面角的全部顶点属性一致。

16位索引有65536个编码值；启用使用固定最大值的Primitive Restart时，保留编码不能再作为普通顶点索引。实际可访问范围还取决于Base Vertex及API约束。16位存储通常占用更小。更大的网格需要 32 位索引或拆成多个 Section。拆分也会影响 Draw Call、剔除粒度和材质批次。

### 一条 UV 缝会把哪个地址改掉

把铺路石的两个三角形按 `ABC`、`ACD` 送进 [flatten_corners](../examples/revision_06_08/reference.py)。只让第二个三角形的 A 使用另一套 UV，记作 A′。在字典中查 A′ 时，位置相同，完整键不同。`len(vertices)` 此时为 3，随后 `indices.append` 写入 3。再次遇到 C 时字典已经有它的记录。

```text
面角顺序        A  B  C  │ A′ C  D
索引缓冲        0  1  2  │ 3  2  4
顶点记录        0=A   1=B   2=C   3=A′   4=D
```

假设两个缓冲都从字节 0 绑定，基顶点为 0，索引宽 2 字节，顶点步长 32 字节，UV 在记录内偏移 24 字节。用 Python 写出第 4 个面角的两次寻址。

```python
corner = 3
index_byte = 2 * corner
vertex = indices[corner]
uv_byte = 32 * vertex + 24
```

从索引缓冲偏移 6 读到 3，才知道 UV 从顶点缓冲偏移 120 开始。若导出时只按位置去重，就会去偏移 24 读 A 的 UV。轮廓和深度仍可能完全正确，铺路石上的花纹却被拉到了另一侧。

这块石头占 `5×32+6×2=172` 字节。若 C 也拆开，变成 `6×32+12=204` 字节，超过直接存六个面角的 192 字节。这里算的是缓冲有效数据量，缓存命中和实际取数还取决于绘制顺序与硬件。

## 顶点布局

缓冲里的字节怎么排，直接决定各个 Pass 的读取效率，也决定 Input Layout 的配置。

交错布局把同一顶点的属性连续存放，适合一次绘制读取完整属性。分离布局把位置、法线、UV 放入独立 Buffer，适合只读取部分属性的 Pass，例如仅位置的 Depth Prepass。

选择取决于使用方式：

- 主材质 Pass 通常需要大部分属性，交错布局读取直接；
- Shadow、Depth 或计算任务可能只需要 Position；
- 动态更新位置时，分离静态属性可减少上传量；
- 压缩 Normal、Tangent、UV 能省带宽，但 Shader 需要解码。

布局变化也会改变 Pipeline 输入状态。不要为了理论上的字节节省制造大量难以合批的格式。

### 布局偏移检查

下面的交错结构把位置、压缩法线和半精度 UV 放在一个 20 字节记录中。Input Layout 的偏移应分别为 0、12、16：

*定义 20 字节交错顶点结构与编译期偏移断言（C++ 片段）*

```cpp
// @title: 20 字节交错顶点 | 编译期断言锁死偏移，API 侧仍需配同格式
struct VertexGPU
{
    float position[3];
    uint32_t normalR10G10B10A2;
    uint16_t uvHalf[2];
};

static_assert(offsetof(VertexGPU, position) == 0);
static_assert(offsetof(VertexGPU, normalR10G10B10A2) == 12);
static_assert(offsetof(VertexGPU, uvHalf) == 16);
static_assert(sizeof(VertexGPU) == 20);
```

这段C++需要`<cstdint>`和`<cstddef>`；布局断言通过仍要由API配置相同格式。以R10G10B10A2_UNORM为例，xyz读取为[0,1]后再映射到[-1,1]并归一化，不能当成直接存储的有符号法线；UV应按R16G16_FLOAT读取。API侧还要使用与压缩数据匹配的顶点格式。只让结构体大小正确，不能保证 Shader 对每个字段的格式解释正确。

## Buffer 更新、映射与复制

静态数据一次上传就够了，动态数据——例如每帧重建的实例或粒子网格——才是缓冲管理最容易出错的地方。

静态 Buffer 适合创建后长期只读；每帧变化的数据应按更新范围和是否与 GPU 重叠选择路径：

- `glBufferSubData` 更新明确子区，适合少量、位置稳定的修改；
- `glMapBufferRange` 把一段存储映射给 CPU，适合批量写入或环形分配；
- `glCopyBufferSubData` 在 GPU Buffer 之间复制，避免把数据读回 CPU；
- 重新提交整个存储可以让驱动分配新后备区，避免等待仍在使用旧数据的 Draw。

环形缓冲写满后需要回到开头。`writeOffset` 必须落在 GPU 已用完的区间内，整段写入都不能越界。

*使用显式异步标志向环形缓冲写入动态顶点（C++ OpenGL 片段）*

```cpp
// @title: 环形缓冲异步映射 | UNSYNCHRONIZED 不会替你解决冲突
void* dst = glMapBufferRange(
    GL_ARRAY_BUFFER, writeOffset, byteCount,
    GL_MAP_WRITE_BIT |
    GL_MAP_INVALIDATE_RANGE_BIT |
    GL_MAP_UNSYNCHRONIZED_BIT);
if (dst == nullptr) { /* 记录映射失败并终止本次上传 */ return; }
std::memcpy(dst, source, byteCount);
if (glUnmapBuffer(GL_ARRAY_BUFFER) == GL_FALSE) {
    /* 数据已损坏，重新建立有效内容后再提交绘制 */
    return;
}
```

`GL_MAP_UNSYNCHRONIZED_BIT` 表示应用保证这段存储不被 GPU 使用；它不会替应用解决冲突。安全做法是为仍在处理的帧划分独立区间，并用 Fence 确认区间可以复用。在采用隐式同步的更新路径中，映射长时间等待可能来自CPU申请的区域仍被GPU占用；本片段请求不做这项同步，重叠使用时可能直接损坏结果，不能用“没有等待”证明安全。使用模式提示描述预期访问，真正的分配位置和重命名策略由实现决定，不能仅凭 `STATIC` 或 `DYNAMIC` 推断性能。

| Buffer 更新与访问路径 | 适用数据特征 | 同步与冲突控制 | 主要代价与注意事项 |
|---|---|---|---|
| 静态初始化只读 | 创建后长期保持只读的静态网格 | 无需每帧同步 | 无法原地局部修改 |
| `glBufferSubData` | 少量、偏移稳定的子区间更新 | 驱动隐式同步，必要时内部等待或拷贝 | 目标区仍被 GPU 读取时易引发管线停顿 |
| `glMapBufferRange` (环形 + `UNSYNCHRONIZED`) | 每帧批量动态顶点或实例写入 | 应用划分仍在处理的帧独立区间并用 Fence 回收 | 越界或重叠在用区会直接破坏数据，需校验映射与解映射结果 |
| `glCopyBufferSubData` | GPU 侧跨缓冲整理或数据搬运 | 保持在设备端队列内完成同步 | 省去 CPU 回读开销，需管理源与目标缓冲区的访问屏障 |
| 整块重提交 (Orphaning) | 整块高频替换的流式数据 | 驱动可分配新后备区解耦在用 Draw | 重命名策略与内存峰值依赖具体驱动实现 |

## 调整三角形顺序能省多少次顶点计算

上传路径正确不代表顶点算得少。同一个索引缓冲，换个三角形顺序，Vertex Shader 的调用次数能差出三成。

GPU 处理一个索引后，会短暂缓存 Vertex Shader 输出。如果后续三角形很快再次引用这个索引，就能复用结果。

容量为 3 的最近最少使用缓存（LRU）处理 `[0,1,2,2,1,3]` 时，前 3 次访问未命中，随后命中 2 次，最后的 3 再次未命中。平均每个三角形的未命中次数（ACMR）是 `4/2=2`。若共享边两侧的 UV 不同，索引变成 `[0,1,2,4,5,3]`，ACMR 就是 3。再怎么排序也找不回复用机会。

重排只对可以共享的记录有效。先确认绘制顺序不会改变透明混合、图元编号或原子操作的结果，再用相同容量比较局部性。真实 GPU 的复用方式随硬件变化，实际调用数可用管线统计核对。

顶点缓存优化与像素 Overdraw 的目标可能冲突：

- 按局部拓扑排序有利于顶点复用；
- 按 Front-to-back 或 Cluster 排序可能更有利于 Early-Z；
- 大场景还要考虑 Meshlet、剔除和流送粒度。

应按实际瓶颈选择，不存在对所有 Pass 都最优的唯一顺序。

每读一个索引 `idx`，把它移到最近使用的位置。若缓存已满，淘汰最久没用的记录。

*更新固定容量 LRU 顶点缓存并返回是否未命中（C++ 示例）*

```cpp
// @title: LRU 顶点缓存 | 命中就把索引移到最近使用位置
struct VertexCacheStats
{
    uint32_t misses = 0;
    float    acmr = 0.0f;
};

bool AccessLruSlot(std::vector<uint32_t>& lru, size_t cacheSize, uint32_t idx)
{
    auto it = std::find(lru.begin(), lru.end(), idx);
    if (it != lru.end()) { lru.erase(it); if (cacheSize > 0) lru.insert(lru.begin(), idx); return false; }
    if (lru.size() == cacheSize && cacheSize > 0) lru.pop_back();
    if (cacheSize > 0) lru.insert(lru.begin(), idx);
    return true;
}
```

遍历 32 位索引列表 `indices`，把未命中总数除以三角形数，就能比较不同排序的 ACMR。

*统计索引序列的 Post-transform 缓存未命中与 ACMR（C++ 示例）*

```cpp
// @title: 统计 ACMR | 未命中总数除以三角形数
VertexCacheStats EvaluateLruPostTransformAcmr(
    const std::vector<uint32_t>& indices, size_t cacheSize)
{
    std::vector<uint32_t> lru;
    lru.reserve(cacheSize);
    uint32_t misses = 0;
    for (uint32_t idx : indices)
        if (AccessLruSlot(lru, cacheSize, idx)) ++misses;
    size_t triCount = indices.size() / 3;
    float acmr = (triCount > 0) ? (float)misses / (float)triCount : 0.0f;
    return { misses, acmr };
}
```

## 法线、硬边与 UV 缝

索引与顺序之外，还有一类"看起来能省实际不能省"的顶点：硬边和 UV 缝。它们必须在数据层面拆开。

平滑法线会在相邻面之间共享或平均方向。硬边需要同一位置保存不同法线，因此会拆顶点。UV 缝同理。

切线空间还依赖 UV 方向和手性。引擎与烘焙器应采用兼容的切线基，例如 MikkTSpace。否则即使 Normal Map 相同，也可能在接缝处出现明暗断裂。

硬边通常应配合 UV 缝。若一个顶点在几何上是硬边，却让两侧共享同一套烘焙纹理插值，Normal Map 很难稳定补偿突变。

## 简化网格的误差与数据约束

顶点拆分的账算完，最后要面对"面数太多怎么办"。这一步的输入是一份数据量可控的网格，输出是误差可控的少量几何。

网格简化按受约束的误差准则执行，目标是在减少几何的同时控制形状误差、轮廓、UV、法线和蒙皮误差。

Quadric Error Metrics（QEM）会为平面约束建立二次误差。边折叠时，把两个顶点合并到新位置，并估计新位置到相关平面的累计误差：

$$
E(\mathbf{v}) = \mathbf{v}^{T}\left(\sum_i \mathbf{K}_i\right)\mathbf{v}
$$

其中齐次位置 $\mathbf{v}=(x,y,z,1)^T$，$\mathbf{K}_i=\mathbf{p}_i\mathbf{p}_i^T$，$\mathbf{p}_i$ 是相邻平面的归一化平面方程。优先折叠误差较小的边，可以逐步得到低模。

### 折叠点求解

将合并后的4×4对称矩阵Q分成左上3×3矩阵A、末列前三项b和末项c，误差可写成 `E(x)=xᵀAx+2bᵀx+c`。梯度为 `2Ax+2b`，因此可逆时求解 `Ax=-b`。矩阵奇异或病态时，可分别计算边的两个端点及中点误差，选择最低者；这只是候选退化方案，不能保证连续域最优。

例如只有平面x=1与z=2，点(2,3,4)的误差为1²+2²=5，y没有约束，因此A必然奇异。实现应识别这种平坦方向，避免把不稳定逆矩阵产生的远点写入网格。平面法线归一化后误差单位是长度平方；面积加权时还要明确额外权重。

每次折叠更新邻接面和边候选，并拒绝面翻转、退化、非流形或被保护边界破坏。优先队列中的旧候选需要版本验证，不能在邻域变化后直接复用旧误差。

对称矩阵只需保存上三角的 10 项，按行存为 `q00..q03, q11..q13, q22..q23, q33`。先检查左上角的 3×3 矩阵，在可逆时解 `Ax = -b`。

*求值对称二次误差并在 3x3 可逆时解算最优折叠点（C++ 片段）*

```cpp
// @title: QEM 求值与线性求解 | 3x3 行列式接近零时返回失败
struct Vec3 { float x, y, z; };

float EvalQuadric(const float q[10], Vec3 p)
{
    return q[0]*p.x*p.x + 2.0f*q[1]*p.x*p.y + 2.0f*q[2]*p.x*p.z + 2.0f*q[3]*p.x
         + q[4]*p.y*p.y + 2.0f*q[5]*p.y*p.z + 2.0f*q[6]*p.y + q[7]*p.z*p.z + 2.0f*q[8]*p.z + q[9];
}

bool TrySolveLinearQem(const float q[10], Vec3& outOpt)
{
    float a00 = q[0], a01 = q[1], a02 = q[2], a11 = q[4], a12 = q[5], a22 = q[7];
    float det = a00*(a11*a22 - a12*a12) - a01*(a01*a22 - a12*a02) + a02*(a01*a12 - a11*a02);
    if (std::fabs(det) <= 1e-8f) return false;
    float invDet = 1.0f / det, bx = -q[3], by = -q[6], bz = -q[8];
    outOpt = {
        ((a11*a22 - a12*a12)*bx + (a02*a12 - a01*a22)*by + (a01*a12 - a02*a11)*bz) * invDet,
        ((a02*a12 - a01*a22)*bx + (a00*a22 - a02*a02)*by + (a01*a02 - a00*a12)*bz) * invDet,
        ((a01*a12 - a02*a11)*bx + (a01*a02 - a00*a12)*by + (a00*a11 - a01*a01)*bz) * invDet
    };
    return true;
}
```

当左上 3×3 矩阵行列式接近零（例如平坦面或单向折边缺少某一轴向约束）时，转而比较边端点 `v0`、`v1` 与中点的二次误差，返回最小误差位置与对应非负误差 `outError`：

*带奇异矩阵回退的 QEM 边折叠最优位置选择器（C++ 片段）*

```cpp
// @title: 奇异矩阵回退 | 比较两端点与中点的二次误差取最小
Vec3 SolveQemCollapsePosition(const float q[10], Vec3 v0, Vec3 v1, float& outError)
{
    Vec3 opt{};
    if (TrySolveLinearQem(q, opt))
    {
        outError = std::max(0.0f, EvalQuadric(q, opt));
        return opt;
    }
    Vec3 candidates[3] = { v0, v1, { 0.5f*(v0.x+v1.x), 0.5f*(v0.y+v1.y), 0.5f*(v0.z+v1.z) } };
    Vec3 best = v0;
    outError = std::max(0.0f, EvalQuadric(q, v0));
    for (int i = 1; i < 3; ++i)
    {
        float e = std::max(0.0f, EvalQuadric(q, candidates[i]));
        if (e < outError) { outError = e; best = candidates[i]; }
    }
    return best;
}
```

实际工具还要保护：

- 外轮廓和明显折角；
- UV 岛边界与材质边界；
- 骨骼权重和关节附近形变；
- 需要保留的 Socket、Pivot 和碰撞关系；
- 植被枝干等影响剪影的结构。

### 重拓扑与烘焙输入

Retopology 解决的是可变形拓扑、面密度和运行时预算。高模细节通常通过 Normal、Height、AO 或 ID Map 烘焙到低模。

Baking 本质是从低模表面沿 Cage 或投射方向查找高模表面，再把高模属性写入低模纹理。常见错误包括：

- Cage 穿入高模，投射到错误表面；
- UV 岛 Padding 不足，Mipmap 后串色；
- 高低模命名或分组错误，互相投射；
- 切线空间设置与引擎不一致；
- 镜像 UV 的切线手性处理错误。

## 模型看得见，为什么拾取不到

数据都对了，物体也可能在"该出现的时候"消失。这一节把导入后的元数据也纳入检查范围。

Bounds 是剔除、LOD、流送和空间查询的基础。静态网格通常可以离线计算紧致 AABB；蒙皮、顶点位移和 GPU 程序化动画若超出导入时 Bounds，物体会在仍可见时被错误剔除。

盲目放大 Bounds 会降低视锥和遮挡剔除效率。应根据动画极值、风动幅度或位移参数计算保守但有限的范围，并用运行时可视化检查。

一个网格按材质拆成多个 Submesh，通常意味着多个 Draw。把材质 ID 合并进同一 Shader 可以减少 Submesh，但会增加纹理数组、分支或实例数据复杂度。应同时看 Draw、材质变体和像素成本。

渲染网格与碰撞网格承担不同职责，通常按用途分别配置：

- Hero Asset 可以使用手工低模碰撞体；
- 静态环境可使用简化 Mesh Collider；
- 动态刚体优先使用少量凸包组合；
- 复杂的逐三角形碰撞会增加构建、内存和查询成本。

渲染数据能画对以后，还要检查它与碰撞、挂点怎样对应。Pivot 决定放置基准，Bounds 决定剔除，Socket 提供挂接变换。它们一旦使用了不同单位或空间，画面可能正常，挂接和查询却会偏移。因此导入器要把这些数据一起转换，再用一个带挂点和碰撞体的简单资产核对。

### Houdini 导出时保留哪些属性

Houdini节点网络以几何与属性构成可重复的数据流。可交付的HDA应明确：

- 输入几何、曲线和参数的单位与坐标系；
- 必需属性及其 Point/Vertex/Primitive/Detail 归属；
- 输出组、材质路径、碰撞和 LOD 命名；
- 随机种子和确定性；
- 非法输入的报错方式。

尽量用 Group、Attribute 和参数表达选择，避免依赖一次手工 Edit 的硬编码点号。拓扑变化后，点号会改变，后续节点就可能选错对象。

## 从导入器追到一次绘制

- 在引擎导入器查看实际 Vertex/Index Count、Submesh 和 Index Format。
- 用 Frame Debugger 或 RenderDoc 检查绑定的 Buffer、Stride 和 Vertex Input。
- 对比 DCC 点数与引擎顶点数，定位硬边、UV 缝和材质边界产生的拆分。
- 对比简化前后的面数之余，还应检查剪影、法线、UV、蒙皮和碰撞。
- 用固定摄像机捕获不同 LOD，做差分图和 GPU 时间对照。

CPU参考`flatten_corners`、`cache_misses`和`quadric_error`分别检查UV缝拆分、LRU计数与平面平方误差，见 [reference.py](../examples/revision_06_08/reference.py)，运行 `python -B 知识库/examples/revision_06_08/test_reference.py`。显存布局和同步问题还要结合实际绘制检查。

---

**试一试**　同一个立方体，DCC 里 8 个点，引擎里 24 个顶点。多出来的 16 条记录分别被什么属性挡住了合并？

> [!question]- 展开看推理
> 六个面各要一条法线，同一角就有三种朝向；再加上每个面不同的 UV 与材质边界，只要完整属性键有一项不同，导出器就会另开一条顶点记录。

## 相关主题

**接着读**　[[08_几何与网格/LOD选择|选择细节层级]]　·　[[00_知识库说明/知识地图#网格与远景细节|回到专题自测]]

- [[04_光照模型与PBR/法线贴图|法线贴图]]、[[04_光照模型与PBR/IBL|IBL]]、[[04_光照模型与PBR/Cubemap环境采样|Cubemap环境采样]]
- [[13_渲染架构/Draw Call与合批|Draw Call与合批]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]
- [[15_资产与工具管线/资产构建与发布|资产构建与发布]]

## 参考资料

- [SideFX，Geometry attributes](https://www.sidefx.com/docs/houdini/model/attributes.html)：Houdini22.0的Geometry components和Attribute precedence。
- [Garland与Heckbert，Surface Simplification Using Quadric Error Metrics](https://www.cs.cmu.edu/~garland/Papers/quadrics.pdf)：1997论文第4节、公式(1)及奇异矩阵回退；本文两平面反例独立复算。
- [Khronos glMapBufferRange](https://github.com/KhronosGroup/OpenGL-Refpages/blob/main/gl4/glMapBufferRange.xml)：写入、Invalidate与Unsynchronized的调用约束；应用负责避免重叠GPU使用。
- [MikkTSpace源代码](https://github.com/mmikk/MikkTSpace)：切线空间生成实现入口，具体导出器应固定采用版本。
- [Unity ECS 内存分配器原理详解](https://zhuanlan.zhihu.com/p/378810090)：顶点数据的分块内存布局与复用思路可互相参照。
- [UE5渲染技术简介：Nanite篇](https://zhuanlan.zhihu.com/p/382687738)：高密度网格的组织方式，对照本文的索引与簇粒度讨论。
