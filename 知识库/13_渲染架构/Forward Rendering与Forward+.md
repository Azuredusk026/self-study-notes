# Forward Rendering与Forward+

一面墙只被几盏灯照亮，着色器却逐盏检查整座房间的灯。Forward+ 先按空间划分候选光源，再让片元从所在区域取灯。

假设同一个屏幕块内有 10 个片元，场景共有 8 盏灯。遍历全部光源需要检查 80 对片元与灯。
若能保守地筛出 2 盏候选灯，着色阶段就只需检查 20 对。比较帧时间时还要计入列表构建和同步。

## Forward Rendering

Forward 在绘制物体时直接计算光照并输出最终颜色。

### 材质与光照求值

从光栅化后的片元开始看，材质和光照在同一阶段求值。Forward+ 改变的是这个阶段从哪里取得候选灯。

```mermaid
flowchart LR
    A["Object"] --> B["Vertex Shader"]
    B --> C["Rasterization"]
    C --> D["Material + Lights"]
    D --> E["Color"]
```

*Fig. 01 · 流程图：前向路径在光栅化后直接计算表面颜色，供光照使用的灯列表可以预先构建。*

优点：

- 流程直接；
- 透明和自定义材质容易接入；
- MSAA 相对自然；
- 中间缓冲少，适合带宽敏感平台。

### 多光源的遍历方式

绘制前需要决定每个物体受哪些灯影响。传统 Multi-pass Forward 可能对额外灯重复绘制物体；Single-pass Forward 会把灯列表传给着色器，但列表长度和分支受限。

Forward 渲染的实际复杂度由可见对象数、单对象重叠灯数、屏幕覆盖面积、Pass 数量和剔除策略共同决定，无法单一归结为 $N^2$。

## Forward+

### 区域光源列表

Forward+ 保留 Forward 材质阶段，但先用 Tiled/Clustered Culling 建立灯列表。像素着色器只遍历当前区域的灯。

它结合了：

- Forward 对透明、MSAA 和复杂材质的适应；
- 屏幕分区对大量灯的筛选能力。

代价是需要构建灯列表，且不透明和透明阶段可能使用不同列表或深度信息。

本页读取的区域索引来自 [[13_渲染架构/Tiled与Clustered光源剔除]]。例如同一屏幕块里近处墙面与远处透明玻璃深度相差很大，只用不透明深度的最小最大值建表，会把玻璃附近的灯提前剔掉。透明阶段可使用覆盖完整视锥深度的簇表，或维护独立列表；该策略仅调整参与遍历的候选光源集合，材质 BRDF 计算保持一致。

下表对比常见前向渲染与 Forward+ 变体的光源组织与工程取舍：

| 渲染方案 | 光源筛选方式 | 主要优势 | 额外开销与透明 / MSAA 边界 |
| --- | --- | --- | --- |
| Multi-pass Forward | 主光外按灯重复绘制受影响对象 | 着色器简单，天然支持 MSAA 与自定义材质 | 重叠灯增多时顶点变换与状态提交成倍上升 |
| Single-pass Forward | 逐对象传入受限长度的局部光源列表 | 一次几何绘制完成着色，中间带宽低 | 单对象灯数上限紧，大物体易受灯数截断影响 |
| Tiled Forward+ | Depth Prepass 后按屏幕 2D Tile 深度区间建表 | 压缩不透明片元遍历的候选灯数，保留前向材质灵活性 | 深度跨度大时 Tile 深度盒变松；透明层需独立深度覆盖策略 |
| Clustered Forward+ | 按 3D 视锥 `(TileX, TileY, SliceZ)` 建表 | 无需依赖不透明深度，直接覆盖前景与多层透明 | 3D 簇表与索引缓冲占用更高，需控制每簇容量上限 |

### 像素位置与区域索引

下面的机制片段演示前向像素着色器如何由屏幕像素坐标与视图线性深度计算 Tiled 2D 区域索引或 Clustered 3D 簇索引，供后文 `ShadeLocalLights` 消费（输入 `pixelPos` 为像素中心坐标，`linearViewZ`、`zNear`、`zFar` 单位为米且满足 $z_{\text{near}} > 0$，含索引边界夹紧与对数深度保护）：

```hlsl
// @title: 从像素坐标与线性深度计算区域索引 | HLSL 机制片段
cbuffer GridConfig : register(b0) {
    uint2 TileCountXY;  // 屏幕 Tile 网格尺寸
    uint  ClusterSlicesZ;
    uint  TileSizePx;   // 单个 Tile 边长（像素，如 16）
    float ZNear;        // 近平面距离（米）
    float ZFar;         // 远平面距离（米）
};

uint ComputeTiledRegionIndex(float2 pixelPos)
{
    uint2 tile = min(uint2(pixelPos) / TileSizePx, TileCountXY - 1u);
    return tile.y * TileCountXY.x + tile.x;
}

uint ComputeClusteredRegionIndex(float2 pixelPos, float linearViewZ)
{
    uint2 tile = min(uint2(pixelPos) / TileSizePx, TileCountXY - 1u);
    float safeZ = clamp(linearViewZ, ZNear, ZFar);
    float logRatio = log(ZFar / max(ZNear, 1e-4f));
    float sliceNorm = log(safeZ / max(ZNear, 1e-4f)) / max(logRatio, 1e-4f);
    uint sliceZ = min((uint)floor(sliceNorm * (float)ClusterSlicesZ), ClusterSlicesZ - 1u);
    return (sliceZ * TileCountXY.y + tile.y) * TileCountXY.x + tile.x;
}
```

## 局部灯列表着色

以下为 HLSL 函数轮廓。输入片元位置、法线和对应区域索引，区域表记录灯索引缓冲的起点和数量。真实 BRDF、阴影和距离衰减由 `EvaluateLight` 提供。

```hlsl
// @title: 按区域起点和数量累加候选灯光 | HLSL 机制片段
float3 ShadeLocalLights(float3 positionWS, float3 normalWS, uint region)
{
    uint2 range = LightRanges[region];
    float3 lighting = 0.0;
    for (uint localIndex = 0; localIndex < range.y; ++localIndex)
    {
        uint lightIndex = LightIndices[range.x + localIndex];
        lighting += EvaluateLight(Lights[lightIndex], positionWS, normalWS);
    }
    return lighting;
}
```

例如区域表为(5,2)，该区域只读取索引缓冲第5、6项，假设其值为3、9，就分别评价灯3和灯9。此处的 5 表示索引缓冲的起始偏移地址，对应条目里存放的 3 和 9 才是实际灯 ID。把range.x误当lightIndex会评价灯5并漏掉灯3；逐项显示索引链可以区分建表与消费错误。

### 列表读取与同步验证

读取前要保证构建列表的计算写入对图形着色可见。区域索引、数组容量与灯数据寿命必须匹配。用遍历全部光源的参考着色验证局部列表，结果差异提示漏灯、范围或阴影数据错误。

## 验证方法

- 记录材质绘制与灯光循环，确认列表只影响候选灯。
- 增加灯光和透明对象，对比普通前向与 Forward+ 的整帧耗时。
- 检查溢出列表、深度范围及透明路径使用的光源集合。

## 相关主题

- [[02_GPU与光栅化管线/渲染帧流程]]
- [[05_光照阴影与GI/直接光照]]
- [[13_渲染架构/GBuffer布局]]
- [[13_渲染架构/渲染命令的组织方式]]
- [[14_性能分析与优化/帧瓶颈诊断]]

- [[13_渲染架构/渲染路径与光源组织]]

示例与验证范围：代码按文中前提解释机制，完整类型、资源和项目状态需由接入工程补齐。完整目标引擎运行与GPU性能为UNVERIFIED；正文给出的机制与实际实验范围分别记录。

## 参考资料

- [AMD：ForwardPlus11](https://github.com/GPUOpen-LibrariesAndSDKs/ForwardPlus11/)：官方样例 README：计算着色器构造局部灯列表、前向像素着色消费；本文未构建该旧版 D3D11 样例。
