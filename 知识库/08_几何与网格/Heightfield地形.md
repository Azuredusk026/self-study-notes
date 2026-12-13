# Heightfield地形

高度图能描述地表，却不能直接表达悬挑和洞穴。Heightfield把水平位置映射到一个高度，再用分块网格、边界连接和材质权重构成场景。单位、采样密度和相邻块契约决定它是否能无缝落地。

## 地形的基本表示

Heightfield 用二维标量网格表示高度，天然适合连续地表、分块、LOD 和碰撞。它无法直接表示洞穴、悬挑和垂直峭壁，这些通常由独立 Mesh 补充。

高度图的关键参数包括：

- 世界尺寸和高度范围；
- Sample Resolution；
- 位深，8 位高度容易形成台阶；
- 边界是否能与相邻 Tile 无缝拼接；
- DCC 与引擎对高度、轴向和单位的解释。

规则网格可按 Chunk 或 Quadtree 管理。远处使用更低采样密度，边界通过 Stitching、Skirt 或约束相邻层级差来避免裂缝。

## 采样位置与世界法线

### 高度编码与采样对齐

一个包含N_x×N_z个端点样本的网格、水平尺寸L_x×L_z米，样本间距为 `dx=L_x/(N_x-1)`、`dz=L_z/(N_z-1)`，两个样本数至少为2。第(i,j)个顶点为 `(origin.x+i*dx, baseHeight+h[i,j]*heightRange, origin.z+j*dz)`。heightRange以米计，输入h在[0,1]，按线性数据读取。对于b位UNORM高度，量化步长约为 `heightRange/(2^b-1)`；例如在高度范围 100 m 的地形上，8 位量化步长约 0.392 m，16 位则细化到约 1.53 mm。

在样本之间可用[[06_纹理技术/纹理采样与过滤]]的双线性模型求值。几何端点与纹素中心的映射需要一致：网格UV=i/(N-1)，对应高度纹素中心的UV为 `(i+0.5)/N`；导入接口若已完成转换，应使用其约定。

将采样高度解码成米后，内部点用中心差分：

$$h_x=\frac{h_{i+1,j}-h_{i-1,j}}{2dx},\quad h_z=\frac{h_{i,j+1}-h_{i,j-1}}{2dz},\quad n=normalize(-h_x,1,-h_z).$$

这个式子来自两个切向量(1,h_x,0)、(0,h_z,1)的叉积，并选择朝上的方向。h=2x+3z时，无论采样间距是否相同，都应得到normalize(-2,1,-3)。省掉dx/dz会让地形缩放改变坡度。

相邻Tile共享边高度必须一致，边界法线还需要邻Tile的一圈高度；只对各块自身Clamp会得到不同的边缘导数。缺邻居时采用明确的单边差分或粗层回退，待邻块到达后更新接缝法线。

下面是一段 HLSL 最小参考实现，输入网格参数坐标 `gridUV`（`[0,1]`）、高度图尺寸 `texSize`（纹素数）、世界采样间距 `spacingWS`（米）与高度跨度 `heightRange`（米），先对齐到纹素中心再以中心差分求世界空间法线：

```hlsl
// @title: 对齐纹素中心并以中心差分求地形世界法线 | HLSL 最小参考实现
float3 EvaluateHeightfieldNormalWS(
    Texture2D<float> heightTex,
    SamplerState linearClampSampler,
    float2 gridUV,
    float2 texSize,
    float2 spacingWS,
    float heightRange,
    out float heightMeters)
{
    float2 texelStep = 1.0 / texSize;
    // 将 [0,1] 网格端点映射到纹素中心 [(0.5)/N, (N-0.5)/N]
    float2 sampleUV = (gridUV * (texSize - 1.0) + 0.5) * texelStep;

    float hC = heightTex.SampleLevel(linearClampSampler, sampleUV, 0).r * heightRange;
    float hL = heightTex.SampleLevel(linearClampSampler, sampleUV - float2(texelStep.x, 0.0), 0).r * heightRange;
    float hR = heightTex.SampleLevel(linearClampSampler, sampleUV + float2(texelStep.x, 0.0), 0).r * heightRange;
    float hD = heightTex.SampleLevel(linearClampSampler, sampleUV - float2(0.0, texelStep.y), 0).r * heightRange;
    float hU = heightTex.SampleLevel(linearClampSampler, sampleUV + float2(0.0, texelStep.y), 0).r * heightRange;

    float hx = (hR - hL) / max(2.0 * spacingWS.x, 1e-6);
    float hz = (hU - hD) / max(2.0 * spacingWS.y, 1e-6);

    heightMeters = hC;
    return normalize(float3(-hx, 1.0, -hz));
}
```

### 相邻层级的边界

粗块一条边只有端点A与B，细块还有中点M。即使两块共享A/B，若细块的M来自原始高度而不在粗边线段上，便形成T形裂缝。Stitching可以让细侧连接关系在边界匹配粗侧，或把M约束到粗边插值高度；后者暂时牺牲边缘细节。相邻层级差限制为一级，会使需要处理的边界模式保持有限。

Skirt则沿块边缘向下延伸一圈几何，遮住裂口。它没有让两份表面真正重合，侧视、洞口或阴影中仍可能露出裙边，因此裙长应覆盖已知高度差并纳入Bounds。相邻块高度源不一致属于数据错误，应当回到地形导出源头统一共享边高度，避免靠无限加深裙边掩盖。

| 接缝处理方案 | 核心机制 | 几何与视觉特性 | 适用场景与边界约束 |
|---|---|---|---|
| 索引缝合 (Stitching) | 细侧边界按粗侧连接关系重连拓扑 | 消除 T 形裂缝且保持真实曲面闭合 | 限制相邻块层级差 ≤ 1，控制边界拓扑模板数 |
| 中点插值约束 | 将细侧中点 M 高度约束到粗边 AB 线段 | 边上高度严格对齐，简化索引切换 | 局部削弱边缘高频起伏，适合平滑过渡区 |
| 裙边 (Skirt) | 沿块边缘向下延伸一圈遮挡面片 | 实现简单，兼容跨 Tile 流送缺块 | 侧视、洞口或阴影中可能露边，需将裙长纳入 Bounds |
| 共享边细分因子 | 仅凭共享边两端点计算 Hull 边因子与统一 mip | 连续调节网格密度，支持 Fractional 过渡 | 两侧求值顺序、UV 与高度 mip 必须完全一致 |

下面是一段 C++ 机制片段，输入细块边界顶点网格索引 `(ix, iz)`（范围 `[0, patchQuads]`）、四邻块粗层级位掩码 `coarserMask`（相邻层级差限制为 1）及本地高度采样数组（单位：米），先对处于粗邻块边界上的奇数中点执行线性插值约束以消除 T 形裂缝：

```cpp
// @title: 约束细块边界奇数中点高度以消除 T 形裂缝 | C++ 机制片段
struct TerrainChunkSeamDesc
{
    int     patchQuads;       // 每边偶数网格段数，如 16 或 32
    uint8_t coarserMask;      // bit0:-X, bit1:+X, bit2:-Z, bit3:+Z 邻居粗一级
    float   skirtDepthMeters; // 向下延伸裙边深度(米)
};

float EvaluateSeamConstrainedHeight(const TerrainChunkSeamDesc& desc, const float* gridH, int ix, int iz)
{
    int stride = desc.patchQuads + 1, N = desc.patchQuads;
    auto sample = [&](int x, int z) { return gridH[z * stride + x]; };
    if (ix == 0 && (desc.coarserMask & 1u) && (iz & 1)) return 0.5f * (sample(0, iz - 1) + sample(0, iz + 1));
    if (ix == N && (desc.coarserMask & 2u) && (iz & 1)) return 0.5f * (sample(N, iz - 1) + sample(N, iz + 1));
    if (iz == 0 && (desc.coarserMask & 4u) && (ix & 1)) return 0.5f * (sample(ix - 1, 0) + sample(ix + 1, 0));
    if (iz == N && (desc.coarserMask & 8u) && (ix & 1)) return 0.5f * (sample(ix - 1, N) + sample(ix + 1, N));
    return sample(ix, iz);
}
```

边界中点对齐后，若分块同时启用了向下延伸的裙边几何（输入原始极值 `rawMinY`、`rawMaxY` 与裙边深度 `skirtDepthMeters`，单位：米），还须将裙边深度计入块纵向包围盒，防止视角倾斜或落入阴影时裙边被提前剔除：

```cpp
// @title: 将地形裙边深度计入块纵向包围盒 Bounds | C++ 机制片段
struct ChunkVerticalBounds
{
    float minY;
    float maxY;
};

ChunkVerticalBounds ExpandChunkBoundsForSkirt(float rawMinY, float rawMaxY, float skirtDepthMeters)
{
    ChunkVerticalBounds bounds;
    bounds.minY = rawMinY - std::max(skirtDepthMeters, 0.0f);
    bounds.maxY = rawMaxY;
    return bounds;
}
```

## GPU 细分地形

GPU Tessellation 可以让每个地形 Patch 根据屏幕贡献生成不同密度的三角形。细分控制阶段确定边和内部因子。固定细分器生成参数坐标，求值阶段据此采样高度图并计算顶点位置。Direct3D 对应 Hull/Domain，OpenGL 对应 Tessellation Control/Evaluation。

细分因子适合由边的屏幕像素长度或位移误差决定。只按 Patch 中心到相机的距离会让同一共享边的两侧得到不同因子，产生裂缝。稳定方案包括：

- 共享边只使用两个端点或同一边界球计算因子；
- 相邻Patch约束到兼容层级，并保证共享边位移、纹理LOD和求值一致；
- 使用 Fractional Even/Odd Partitioning 缓和因子变化；
- 最终边界增加 Skirt 处理地形 Tile 接缝。

细分增加的是当前帧生成和处理的图元，不会自动降低高度纹理带宽，实际采样量还取决于生成点数、mip和缓存复用。因子过高会把瓶颈推到 Tessellator、Vertex/Domain Shader 或光栅化。近处需要真实轮廓时细分有效；远处地形仍应依赖 Chunk LOD、Mipmap 和流送。

### 共享边细分因子约束

下面是一段 HLSL 机制片段，输入四边形 Patch 共享边两端点 `p0WS`、`p1WS`（米）、相机世界位置 `cameraPosWS`（米）、投影缩放系数 `projScaleY`（`viewportHeight / (2 * tan(fovY / 2))`）及目标三角形像素边长 `targetTriPixels`，仅凭边两端点对称求取边细分因子，使相邻 Patch 共享边因子严格一致：

```hlsl
// @title: 仅凭共享边两端点对称求解地形边细分因子 | HLSL 机制片段
struct TerrainTessFactors
{
    float edge[4]   : SV_TessFactor;
    float inside[2] : SV_InsideTessFactor;
};

float ComputeSharedEdgeFactor(
    float3 p0WS, float3 p1WS, float3 cameraPosWS,
    float projScaleY, float targetTriPixels, float maxTessFactor)
{
    float3 midWS = 0.5 * (p0WS + p1WS);
    float edgeLen = length(p1WS - p0WS);
    float dist = max(distance(midWS, cameraPosWS), 0.1);
    float projectedPixels = (edgeLen * projScaleY) / dist;
    return clamp(projectedPixels / max(targetTriPixels, 1.0), 1.0, maxTessFactor);
}
```

将上述对称边因子函数依次应用到四边形 Patch 的四个角点 `cpWS[4]`（米），并以对边平均因子作为内部横纵向细分因子 `inside[2]`：

```hlsl
// @title: 汇总地形 Patch 四边与内部细分因子 | HLSL 机制片段
TerrainTessFactors EvaluateTerrainPatchFactors(
    float3 cpWS[4], float3 cameraPosWS,
    float projScaleY, float targetTriPixels, float maxTessFactor)
{
    TerrainTessFactors tf;
    tf.edge[0] = ComputeSharedEdgeFactor(cpWS[0], cpWS[2], cameraPosWS, projScaleY, targetTriPixels, maxTessFactor);
    tf.edge[1] = ComputeSharedEdgeFactor(cpWS[0], cpWS[1], cameraPosWS, projScaleY, targetTriPixels, maxTessFactor);
    tf.edge[2] = ComputeSharedEdgeFactor(cpWS[1], cpWS[3], cameraPosWS, projScaleY, targetTriPixels, maxTessFactor);
    tf.edge[3] = ComputeSharedEdgeFactor(cpWS[2], cpWS[3], cameraPosWS, projScaleY, targetTriPixels, maxTessFactor);
    tf.inside[0] = 0.5 * (tf.edge[1] + tf.edge[3]);
    tf.inside[1] = 0.5 * (tf.edge[0] + tf.edge[2]);
    return tf;
}
```

## 地形材质分层

Splat Map 的 RGBA 通道保存各 Terrain Layer 权重。若层数超过四个，需要多张控制图或改用索引/虚拟纹理方案。

权重通常应满足：

$$
w_i' = \frac{w_i}{\sum_j w_j}
$$

若制作端没有先做互斥与归一化，引擎归一化会改变预期覆盖关系。雪、草、碎石等有优先级时，可先让下层减去上层遮罩，再统一归一化。

每层同时采样 Base Color、Normal、Mask 会很快增加纹理读取。Triplanar 能缓解陡坡 UV 拉伸，但每层会从单方向采样变为三个方向。大地形通常需要按距离减少层数、烘焙远景颜色或使用 Virtual Texture。

下面是一段 HLSL 最小参考实现，输入四通道非负原始 Splat 遮罩 `rawSplat`（通道 `w` 优先级最高、`x` 为底层）与世界空间单位法线 `normalWS`，先按优先级顺序扣除上层覆盖并处理零权重回退，再计算陡坡 Triplanar 三向混合权重：

```hlsl
// @title: 按优先级归一化 Splat 遮罩并求 Triplanar 权重 | HLSL 最小参考实现
void EvaluateTerrainSplatAndTriplanar(
    float4 rawSplat, float3 normalWS, float triplanarSharpness,
    out float4 outLayerWeights, out float3 outTriWeights)
{
    float4 s = saturate(rawSplat);
    // 按优先级自顶向下扣减剩余可用覆盖率 (w > z > y > x)
    float w3 = s.w;
    float rem = saturate(1.0 - w3);
    float w2 = min(s.z, rem);
    rem = saturate(rem - w2);
    float w1 = min(s.y, rem);
    rem = saturate(rem - w1);
    float w0 = min(s.x, rem);

    float4 w = float4(w0, w1, w2, w3);
    float sumW = dot(w, float4(1.0, 1.0, 1.0, 1.0));
    outLayerWeights = (sumW > 1e-5) ? (w / sumW) : float4(1.0, 0.0, 0.0, 0.0);

    float3 nAbs = pow(max(abs(normalWS), 1e-4), max(triplanarSharpness, 1.0));
    outTriWeights = nAbs / max(nAbs.x + nAbs.y + nAbs.z, 1e-5);
}
```

## Houdini HeightField 流程

下面的流程图展示了从程序化生成到运行时地形装配的七步流水线，请重点关注步骤 4 的遮罩归一化与步骤 5 导出的邻域高度如何支撑步骤 7 接缝求解。

```mermaid
flowchart TD
    Gen["1. 基础地形生成\n噪声与宏观形态"] --> Erode["2. 侵蚀迭代 (Erode)\n输出 Flow / Debris / Sediment"]
    Erode --> Mask["3. 材质遮罩\n按坡度、高度与侵蚀层提取"]
    Mask --> Norm["4. 层级优先级与归一化\n扣除上层遮罩后 Σw = 1"]
    Norm --> Export["5. 分 Tile 导出与 Manifest\n含共享边与一圈邻域高度"]
    Export --> Runtime["6. 运行时地形装配\nChunk / Quadtree + 碰撞与植被"]
    Runtime --> Seam["7. 边界与着色求解\n中心差分法线 + 接缝处理 + Splat / VT 混合"]
```
*Fig. 01 · 流程图：Houdini HeightField 从噪声生成、侵蚀迭代、遮罩归一化、分 Tile 导出到运行时接缝法线求解的处理流程。*

一条可维护的地形流程可以是：

1. 用噪声和形状节点生成基础 Height；
2. 用 Erode 生成 Flow、Water、Debris、Sediment 等层；
3. 按坡度、高度和侵蚀层生成材质 Mask；
4. 处理图层优先级与归一化；
5. 按 Tile 导出 Height、Splat 和辅助 Mask；
6. 在引擎中创建 Terrain Layer、碰撞、植被和远景代理；
7. 校验边界、尺寸、色彩空间与重建结果。

Erode 可能依赖时间迭代。只保存最终 Height 图片无法恢复中间侵蚀层，因此 `.hip`、参数、随机种子和导出 manifest 都属于可复现资产。

## 材质权重求值

机制伪代码输入[0,1]高度与非负层权重，输出约定世界长度的地表位置和材质混合。

```text
# @title: 解码地形高度并归一化材质混合权重 | 机制伪代码
y = baseHeight + sampleHeight(uv) * heightRange
weights = max(layerWeights, 0)
if sum(weights) == 0: weights = fallbackLayer
weights /= sum(weights)
baseColor = sum(weights[i] * linearBaseColor[i])
normal = normalize(sum(weights[i] * normalInSameSpace[i]))
```

此混合假定颜色已在线性空间，法线位于同一空间且加权和非零。零法线和需要稳定备用方向；粗糙度等BRDF参数的线性混合属于纹理近似做法，与物理上分别求值再叠加两个BRDF存在差异。fallbackLayer应为有效的一热权重。

## 验证方法

相邻Tile边界逐点比较高度、材质权重与法线。测试最低高度精度、斜坡三向采样与缺块回退，显示层权重和检查零权重区域。硬件细分因子机制引用Tessellation与位移。

CPU参考`height_normal`使用不同世界间距复算解析斜坡，见 [reference.py](../examples/revision_06_08/reference.py)，运行 `python -B 知识库/examples/revision_06_08/test_reference.py`。未执行Houdini生成、Tile导出、引擎地形或GPU细分；这些状态为尚未验证。

## 相关主题

- [[08_几何与网格/Tessellation与位移]]
- [[06_纹理技术/Virtual Texture]]
- [[08_几何与网格/LOD选择]]
- [[15_资产与工具管线/程序化资产生成]]
- [[08_几何与网格/植被包裹法线]]
- [[15_资产与工具管线/WFC]]

## 参考资料

- [SideFX，Heightfields and terrains](https://www.sidefx.com/docs/houdini/heightfields/index.html)：2026-10-22核读Houdini22.0的Overview与Limitations，高度层及二维表示限制。
- [Microsoft，Tessellation Stages](https://learn.microsoft.com/en-us/windows/win32/direct3d11/direct3d-11-advanced-stages-tessellation)：固定参数域生成与Domain求值。
- 世界采样间距、量化步长与高度梯度法线由本文公式推导，CPU解析斜坡提供独立检查。
