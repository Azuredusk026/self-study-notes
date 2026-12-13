# 网格数据与GPU访问

网格由拓扑连接、顶点属性和索引数据共同组成。DCC 里的一个“点”进入引擎后，可能因为 UV 缝、硬边或材质边界拆成多个 GPU 顶点。

## Point、Vertex 与 Primitive

不同软件对这些词的定义不完全相同。理解时先看属性属于哪一层：

- **Point** 表示共享空间位置，Houdini 常把位置 `P` 和可共享属性放在这里；
- **Vertex** 是一个 Primitive 对 Point 的引用，适合存每个面角不同的 UV、法线；
- **Primitive** 表示三角形、多边形或曲线段，可保存材质 ID、组和面属性；
- **Detail** 是整份几何只有一份的数据，例如导出设置或管线元数据。

GPU Vertex Buffer 通常没有 Houdini 这种分层。导出器要把所需属性摊平成顶点记录。在传统单索引顶点输入中，同一位置对应的法线、切线、UV或颜色不同，就需要不同顶点记录。Vertex Pulling可分别索引属性，属于另一种数据布局。当材质边界仅划分独立 Draw 且边界两侧顶点属性相同时，这些顶点仍可共享同一份顶点记录。

因此引擎导入后的 Vertex Count 通常高于 DCC 显示的点数。检查资源预算时应直接以导入后的 Vertex Count 为准，避免仅参考建模软件里的面数。下面的流程图追踪了 DCC 分层几何从面角展开到 GPU 内存托管的处理过程，请重点关注顶点布局分流与环形缓冲同步两个工程决策点。

```mermaid
flowchart LR
    DCC["DCC 几何分层\nPoint / Vertex / Primitive"] --> Flatten["面角属性展开\n按完整属性键去重拆分"]
    Flatten --> Layout{"顶点布局"}
    Layout -->|"主材质 Pass"| Inter["交错布局\n连续读取全属性"]
    Layout -->|"Depth / Shadow / 动态位置"| Split["分离布局\n按流独立读取与更新"]
    Inter --> Order["索引与重排\n16/32 位索引 + 缓存/Overdraw 权衡"]
    Split --> Order
    Order --> Upload["GPU Buffer 托管\n静态只读或飞行帧环形区 + Fence"]
    Upload --> Contract["场景契约校验\nBounds、Submesh、Socket 与碰撞体"]
```
*Fig. 01 · 流程图：DCC 几何展开为交错或分离顶点布局、索引重排及 GPU Buffer 托管与契约校验过程。*

### 面角属性展开

导出器按图元的每个面角读取最终属性，构造完整键 `(position, normal, tangent, uv, color, skin...)`。哈希表中已有相同键时复用索引，否则追加顶点记录。只以位置作为键会把UV缝和硬边错误焊接；对浮点使用容差合并则可能改变遮罩、蒙皮或边界，应先定义允许误差再量化。下面伪代码输入已完成空间转换与编码的三角形面角属性序列 `triangleCorners`，输出去重后的顶点列表 `vertices` 与索引列表 `indices`：

```text
# @title: 按完整编码属性键展开并去重面角顶点 | 机制伪代码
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

Vertex Buffer 以固定步长保存 Position、Normal、Tangent、UV、Color、Bone Index/Weight 等属性。Index Buffer 用索引组合三角形，使相邻三角形复用相同顶点。

没有索引时，两个共享边的三角形需要提交 6 个顶点。使用索引后，矩形通常只需要 4 个顶点和 6 个索引。复用能减少顶点数据和 Vertex Shader 重复执行，但前提是两个面角的全部顶点属性一致。

16位索引有65536个编码值；启用使用固定最大值的Primitive Restart时，保留编码不能再作为普通顶点索引。实际可访问范围还取决于Base Vertex及API约束。16位存储通常占用更小。更大的网格需要 32 位索引或拆成多个 Section。拆分也会影响 Draw Call、剔除粒度和材质批次。

## 顶点布局

交错布局把同一顶点的属性连续存放，适合一次绘制读取完整属性。分离布局把位置、法线、UV 放入独立 Buffer，适合只读取部分属性的 Pass，例如仅位置的 Depth Prepass。

选择取决于使用方式：

- 主材质 Pass 通常需要大部分属性，交错布局读取直接；
- Shadow、Depth 或计算任务可能只需要 Position；
- 动态更新位置时，分离静态属性可减少上传量；
- 压缩 Normal、Tangent、UV 能省带宽，但 Shader 需要解码。

布局变化也会改变 Pipeline 输入状态。不要为了理论上的字节节省制造大量难以合批的格式。

### 布局偏移检查

下面的交错结构把位置、压缩法线和半精度 UV 放在一个 20 字节记录中。Input Layout 的偏移应分别为 0、12、16：

```cpp
// @title: 定义 20 字节交错顶点结构与编译期偏移断言 | C++ 机制片段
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

静态 Buffer 适合创建后长期只读；每帧变化的数据应按更新范围和是否与 GPU 重叠选择路径：

- `glBufferSubData` 更新明确子区，适合少量、位置稳定的修改；
- `glMapBufferRange` 把一段存储映射给 CPU，适合批量写入或环形分配；
- `glCopyBufferSubData` 在 GPU Buffer 之间复制，避免把数据读回 CPU；
- 重新提交整个存储可以让驱动分配新后备区，避免等待仍在使用旧数据的 Draw。

下面的环形写入只说明范围与同步契约。`writeOffset` 指向当前帧拥有的区间，写入字节数不能跨过分配边界：

```cpp
// @title: 使用显式异步标志向环形缓冲写入动态顶点 | C++ OpenGL 机制片段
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

`GL_MAP_UNSYNCHRONIZED_BIT` 表示应用保证这段存储不被 GPU 使用；它不会替应用解决冲突。安全做法是为飞行帧划分独立区间，并用 Fence 确认区间可以复用。在采用隐式同步的更新路径中，映射长时间等待可能来自CPU申请的区域仍被GPU占用；本片段请求不做这项同步，重叠使用时可能直接损坏结果，不能用“没有等待”证明安全。使用模式提示描述预期访问，真正的分配位置和重命名策略由实现决定，不能仅凭 `STATIC` 或 `DYNAMIC` 推断性能。

| Buffer 更新与访问路径 | 适用数据特征 | 同步与冲突控制 | 主要代价与注意事项 |
|---|---|---|---|
| 静态初始化只读 | 创建后长期保持只读的静态网格 | 无需每帧同步 | 无法原地局部修改 |
| `glBufferSubData` | 少量、偏移稳定的子区间更新 | 驱动隐式同步，必要时内部等待或拷贝 | 目标区仍被 GPU 读取时易引发管线停顿 |
| `glMapBufferRange` (环形 + `UNSYNCHRONIZED`) | 每帧批量动态顶点或实例写入 | 应用划分飞行帧独立区间并用 Fence 回收 | 越界或重叠在用区会直接破坏数据，需校验映射与解映射结果 |
| `glCopyBufferSubData` | GPU 侧跨缓冲整理或数据搬运 | 保持在设备端队列内完成同步 | 省去 CPU 回读开销，需管理源与目标缓冲区的访问屏障 |
| 整块重提交 (Orphaning) | 整块高频替换的流式数据 | 驱动可分配新后备区解耦在用 Draw | 重命名策略与内存峰值依赖具体驱动实现 |

## Post-transform Vertex Cache

GPU 处理一个索引后，会短暂缓存 Vertex Shader 输出。如果后续三角形很快再次引用这个索引，就能复用结果。

三角形重排保留拓扑，却会影响缓存命中。对透明混合、Primitive ID或原子副作用敏感的路径，还必须保留相应语义。网格优化工具会重排三角形和顶点，使空间相邻的三角形在索引序列中也尽量相邻。常见观察指标是ACMR，即每个三角形的新顶点变换次数。用容量3的LRU教学缓存处理索引[0,1,2,2,1,3]时有4次未命中、2个三角形，ACMR=2。真实GPU的复用机制与容量由硬件决定，软件LRU只能比较局部性，不能冒充计数器。

顶点缓存优化与像素 Overdraw 的目标可能冲突：

- 按局部拓扑排序有利于顶点复用；
- 按 Front-to-back 或 Cluster 排序可能更有利于 Early-Z；
- 大场景还要考虑 Meshlet、剔除和流送粒度。

应按实际瓶颈选择，不存在对所有 Pass 都最优的唯一顺序。

下面是一段 C++ 最小参考实现，输入固定缓存容量 `cacheSize`（槽位数）与当前顶点索引 `idx`，维护 LRU 槽位队列并返回是否发生缓存未命中：

```cpp
// @title: 更新固定容量 LRU 顶点缓存并返回是否未命中 | C++ 最小参考实现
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

确定单个顶点索引的缓存命中与淘汰规则后，遍历整份 32 位三角形索引列表 `indices` 累加未命中次数，并除以三角形总数得到 ACMR，用于横向比较不同索引重排策略的局部性：

```cpp
// @title: 统计索引序列的 Post-transform 缓存未命中与 ACMR | C++ 最小参考实现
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

平滑法线会在相邻面之间共享或平均方向。硬边需要同一位置保存不同法线，因此会拆顶点。UV 缝同理。

切线空间还依赖 UV 方向和手性。引擎与烘焙器应采用兼容的切线基，例如 MikkTSpace。否则即使 Normal Map 相同，也可能在接缝处出现明暗断裂。

硬边通常应配合 UV 缝。若一个顶点在几何上是硬边，却让两侧共享同一套烘焙纹理插值，Normal Map 很难稳定补偿突变。

## 简化网格的误差与数据约束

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

下面是一段 C++ 机制片段，输入对称 4×4 二次误差矩阵的 10 个上三角系数 `q[10]`（按行存储 `q00..q03, q11..q13, q22..q23, q33`，长度单位平方），先检测左上 3×3 矩阵行列式，在可逆时直接求解线性系统 `Ax = -b`：

```cpp
// @title: 求值对称二次误差并在 3x3 可逆时解算最优折叠点 | C++ 机制片段
struct Vec3 { float x, y, z; };

float EvalQuadric(const float q[10], Vec3 p)
{
    return q[0]*p.x*p.x + 2.0f*q[1]*p.x*p.y + 2.0f*q[2]*p.x*p.z + 2.0f*q[3]*p.x
         + q[4]*p.y*p.y + 2.0f*q[5]*p.y*p.z + 2.0f*q[6]*p.y + q[7]*p.z*p.z + q[8]*p.z + q[9];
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

```cpp
// @title: 带奇异矩阵回退的 QEM 边折叠最优位置选择器 | C++ 机制片段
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

## 渲染数据与场景查询的契约

Bounds 是剔除、LOD、流送和空间查询的基础。静态网格通常可以离线计算紧致 AABB；蒙皮、顶点位移和 GPU 程序化动画若超出导入时 Bounds，物体会在仍可见时被错误剔除。

盲目放大 Bounds 会降低视锥和遮挡剔除效率。应根据动画极值、风动幅度或位移参数计算保守但有限的范围，并用运行时可视化检查。

一个网格按材质拆成多个 Submesh，通常意味着多个 Draw。把材质 ID 合并进同一 Shader 可以减少 Submesh，但会增加纹理数组、分支或实例数据复杂度。应同时看 Draw、材质变体和像素成本。

渲染网格与碰撞网格承担不同职责，通常按用途分别配置：

- Hero Asset 可以使用手工低模碰撞体；
- 静态环境可使用简化 Mesh Collider；
- 动态刚体优先使用少量凸包组合；
- 复杂的逐三角形碰撞会增加构建、内存和查询成本。

渲染数据能画对以后，还要检查它与碰撞、挂点怎样对应。Pivot 决定放置基准，Bounds 决定剔除，Socket 提供挂接变换。它们一旦使用了不同单位或空间，画面可能正常，挂接和查询却会偏移。因此导入器要把这些数据一起转换，再用一个带挂点和碰撞体的简单资产核对。

### 程序化输入的属性契约

Houdini节点网络以几何与属性构成可重复的数据流。可交付的HDA应明确：

- 输入几何、曲线和参数的单位与坐标系；
- 必需属性及其 Point/Vertex/Primitive/Detail 归属；
- 输出组、材质路径、碰撞和 LOD 命名；
- 随机种子和确定性；
- 非法输入的报错方式。

尽量用 Group、Attribute 和参数表达选择，避免依赖一次手工 Edit 的硬编码点号。拓扑变化后，点号会改变，后续节点就可能选错对象。

## 检查方法

- 在引擎导入器查看实际 Vertex/Index Count、Submesh 和 Index Format。
- 用 Frame Debugger 或 RenderDoc 检查绑定的 Buffer、Stride 和 Vertex Input。
- 对比 DCC 点数与引擎顶点数，定位硬边、UV 缝和材质边界产生的拆分。
- 对比简化前后的面数之余，还应检查剪影、法线、UV、蒙皮和碰撞。
- 用固定摄像机捕获不同 LOD，做差分图和 GPU 时间对照。

CPU参考`flatten_corners`、`cache_misses`和`quadric_error`分别检查UV缝拆分、LRU计数与平面平方误差，见 [reference.py](../examples/revision_06_08/reference.py)，运行 `python -B 知识库/examples/revision_06_08/test_reference.py`。这些模型未执行网格简化器、C++布局编译、OpenGL映射或GPU捕获。

## 相关主题

- [[04_光照模型与PBR/法线贴图]]、[[04_光照模型与PBR/IBL]]、[[04_光照模型与PBR/Cubemap环境采样]]
- [[13_渲染架构/Draw Call与合批]]
- [[14_性能分析与优化/帧瓶颈诊断]]
- [[15_资产与工具管线/资产构建与发布]]

## 参考资料

- [SideFX，Geometry attributes](https://www.sidefx.com/docs/houdini/model/attributes.html)：2026-10-22核读Houdini22.0的Geometry components和Attribute precedence。
- [Garland与Heckbert，Surface Simplification Using Quadric Error Metrics](https://www.cs.cmu.edu/~garland/Papers/quadrics.pdf)：2026-10-22核读1997论文第4节、公式(1)及奇异矩阵回退；本文两平面反例独立复算。
- [Khronos glMapBufferRange](https://github.com/KhronosGroup/OpenGL-Refpages/blob/main/gl4/glMapBufferRange.xml)：写入、Invalidate与Unsynchronized的调用约束；应用负责避免重叠GPU使用。
- [MikkTSpace源代码](https://github.com/mmikk/MikkTSpace)：切线空间生成实现入口，具体导出器应固定采用版本。
