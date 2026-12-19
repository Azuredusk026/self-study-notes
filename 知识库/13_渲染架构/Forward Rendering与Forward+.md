# Forward Rendering与Forward+

*[[00_知识库说明/知识地图#前向与延迟渲染|前向与延迟渲染专题]]　·　入门读 [[13_渲染架构/渲染路径与光源组织|渲染路径与光源组织]]*

**前向渲染**让物体在绘制时算出自己的受光颜色。画一扇玻璃窗，着色器可以直接用玻璃的法线和视线方向计算高光，再把结果混到窗后的颜色上。玻璃的特殊材质逻辑可以留在这次绘制里。

如果橱窗前有整条街的路灯，画玻璃的每个片元都要决定哪些灯有贡献。Forward+ 把这部分筛选工作提前，同一小片屏幕上的片元可以共享候选灯。

## Forward Rendering

在 [[13_渲染架构/渲染路径与光源组织|渲染路径与光源组织]] 的橱窗场景中，先只保留一盏路灯。

### 材质与光照求值

光栅化产生片元后，着色器插值纹理坐标、采样材质，再用灯光方向和阴影计算反射光。沿图看材质数据在哪里变成颜色。

```mermaid
flowchart LR
    A["Object"] --> B["Vertex Shader"]
    B --> C["Rasterization"]
    C --> D["Material + Lights"]
    D --> E["Color"]
```

*图 1　前向路径在光栅化后直接计算表面颜色，供光照使用的灯列表可以预先构建。*

这条路径可以直接写颜色和深度，省去为后续光照保存整套表面属性的开销。开启 MSAA 时，覆盖和深度可按样本保存，材质通常仍按像素求值。若其他效果需要法线或运动向量，仍要为它们安排输出。

### 多光源的遍历方式

绘制前需要决定每个物体受哪些灯影响。传统 Multi-pass Forward 可能对额外灯重复绘制物体。Single-pass Forward 会把灯列表传给着色器，但列表长度和分支受限。

Forward 渲染的实际复杂度由可见对象数、单对象重叠灯数、屏幕覆盖面积、Pass 数量和剔除策略共同决定，无法单一归结为 $N^2$。

## Forward+

### 区域光源列表

Forward+ 保留 Forward 材质阶段，但先用 Tiled/Clustered Culling 建立灯列表。像素着色器只遍历当前区域的灯。

假设一个分块内有 10 个片元，每个都要检查 8 盏灯。把候选缩到 2 盏，检查次数就从 80 降到 20。只有节省的遍历时间超过建表与同步开销，整帧才会更快。

玻璃在墙前方时，仅用墙面的深度范围建表会排除玻璃附近的灯。可以为透明表面单独建表，或让它按自身深度查询覆盖完整视锥的簇。[[13_渲染架构/Tiled与Clustered光源剔除|Tiled与Clustered光源剔除]] 说明这些区域如何划分。

| 渲染方案 | 光源筛选方式 | 主要优势 | 额外开销与透明 / MSAA 边界 |
| --- | --- | --- | --- |
| Multi-pass Forward | 主光外按灯重复绘制受影响对象 | 着色器简单，天然支持 MSAA 与自定义材质 | 重叠灯增多时顶点变换与状态提交成倍上升 |
| Single-pass Forward | 逐对象传入受限长度的局部光源列表 | 一次几何绘制完成着色，中间带宽低 | 单对象灯数上限紧，大物体易受灯数截断影响 |
| Tiled Forward+ | Depth Prepass 后按屏幕 2D Tile 深度区间建表 | 压缩不透明片元遍历的候选灯数，保留前向材质灵活性 | 深度跨度大时 Tile 深度盒变松。透明层需独立深度覆盖策略 |
| Clustered Forward+ | 按 3D 视锥 `(TileX, TileY, SliceZ)` 建表 | 无需依赖不透明深度，直接覆盖前景与多层透明 | 3D 簇表与索引缓冲占用更高，需控制每簇容量上限 |

### 像素位置与区域索引

下面的代码演示前向像素着色器如何由屏幕像素坐标与视图线性深度计算 Tiled 2D 区域索引或 Clustered 3D 簇索引，供后文 `ShadeLocalLights` 消费（输入 `pixelPos` 为像素中心坐标，`linearViewZ`、`zNear`、`zFar` 单位为米且满足 $z_{\text{near}} > 0$，含索引边界夹紧与对数深度保护）。

*从像素坐标与线性深度计算区域索引（HLSL 片段）*

```hlsl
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

把视口放在大纹理的右半边，左上角坐标为 `(64, 0)`，宽 33、高 17。每块边长 16，最后一列只剩一个像素，横向仍要分配 `向上取整(33/16) = 3` 块。纹理上的像素中心 `(80.5, 16.5)` 减掉视口起点后是 `(16.5, 16.5)`，落在第 1 列、第 1 行，从零开始编号为 `1×3 + 1 = 4`。

若把纹理坐标直接传给 `ComputeTiledRegionIndex`，横向会先算出 5，再被夹到 2，最终读第 5 块。所有访问都在数组内，光却跟着视口偏移。先判断像素属于哪个视图，再把坐标换到建表时使用的原点。夹紧只负责处理边界。

## 局部灯列表着色

以下为 HLSL 函数轮廓。输入片元位置、法线和对应区域索引，区域表记录灯索引缓冲的起点和数量。真实 BRDF、阴影和距离衰减由 `EvaluateLight` 提供。

*按区域起点和数量累加候选灯光（HLSL 片段）*

```hlsl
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

例如区域表为(5,2)，该区域只读取索引缓冲第5、6项，假设其值为3、9，就分别评价灯3和灯9。此处的 5 表示索引缓冲的起始偏移地址，对应条目里存放的 3 和 9 才是实际灯 ID。把range.x误当lightIndex会评价灯5并漏掉灯3。逐项显示索引链可以区分建表与消费错误。

### 列表读取与同步验证

读取前要保证构建列表的计算写入对图形着色可见。区域索引、数组容量与灯数据寿命必须匹配。用遍历全部光源的参考着色验证局部列表，结果差异提示漏灯、范围或阴影数据错误。

## 验证方法

- 记录材质绘制与灯光循环，确认列表只影响候选灯。
- 增加灯光和透明对象，对比普通前向与 Forward+ 的整帧耗时。
- 检查溢出列表、深度范围及透明路径使用的光源集合。

## 相关主题

**接着读**　[[13_渲染架构/Tiled与Clustered光源剔除|分块与分簇光源剔除]]　·　[[00_知识库说明/知识地图#前向与延迟渲染|回到专题自测]]

- [[02_GPU与光栅化管线/渲染帧流程|渲染帧流程]]
- [[05_光照阴影与GI/直接光照|直接光照]]
- [[13_渲染架构/GBuffer布局|GBuffer布局]]
- [[13_渲染架构/渲染命令的组织方式|渲染命令的组织方式]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]
- [[13_渲染架构/渲染路径与光源组织|渲染路径与光源组织]]

## 参考资料

- [AMD ForwardPlus11](https://github.com/GPUOpen-LibrariesAndSDKs/ForwardPlus11/) 展示 D3D11 中用计算着色器构建局部灯列表、用前向像素着色器遍历列表的路径。
