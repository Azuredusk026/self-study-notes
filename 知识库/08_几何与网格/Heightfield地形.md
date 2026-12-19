# Heightfield地形

*[[00_知识库说明/知识地图#地形与材质绘制|专题与自测 · 地形与材质绘制]]*

开放世界里的连续山坡、河床和田野，最终都要落到一张能按块流送、能查高度、能被画笔涂改的数据上。最常见的选择是**高度场**（Heightfield）：在水平方向铺一张规则网格，每个格点只记一个竖直高度，整片地形就由这一个标量函数 `y=h(x,z)` 完整描述。它省内存、好压缩、好做碰撞查询，几乎是所有大地形系统的默认起点；但它也天然带着两个边界——一个 XZ 位置只能对应一个高度，地形只能表达连续的、不自我遮挡的地表。

为了把后面的公式讲清楚，先把约定固定下来：地块沿世界 X 轴长 $L_x$ 米、沿 Z 轴长 $L_z$ 米，首尾两端都放样本，因此 $N_x$ 个样本之间只有 $N_x-1$ 段；高度以 0～1 的线性数据读入，乘上米制高度范围 `heightRange` 再加基准高度还原成真实米数；所有坡度、法线、细分因子都在米制世界空间里计算，画面比较统一用同一机位、关掉纹理与光照。顺着一次地形导入到运行时着色走一遍，会依次撞上四个让山坡穿帮的具体现象：

1. **两块地块拼不齐**：每块各自存 129 列，拼起来少一列地面，土路在接缝处裂开 2 m 的口子。
2. **法线在接缝处变亮**：左右两块各自 Clamp 取样，同一条路两种朝向，一条亮线沿着边界露出来。
3. **LOD 相邻层级之间漏光**：粗块一条边只有两个端点，细块多出中点，T 形裂缝里透出天空。
4. **材质权重在接缝处跳色**：同一位置两侧涂了不同灰度，路面在缝上突然变暗，四层以上的叠层还会互相抢面积。
5. **细分与材质撑不住预算**：屏幕驱动的细分因子在两边算出不同值，把裂缝重新撕开；层数一多，采样次数成倍增长。

## 一块地形需要多少个高度样本

先做一次最小规模的拼装实验。试着拼出两块相邻的山坡。每块宽 128 m，沿边每隔 1 m 放一个顶点。第一块从 0 取到 128，第二块从 128 取到 256。每块各存 129 列，拼起来只有 257 个不同的位置。若按 129 m 平移第二块，中间就会少一列地面。

让一条土路在 `x=128 m` 处穿过接缝。把相机压低，关掉纹理和光照，沿路看过去。假设路中心沿 X 方向三个相邻样本依次高 9、10、12 m。两块都读到中间的 10 m，脚下就没有台阶。若第二块从 12 m 开始，裂口高达 2 m，换材质也遮不住。

恢复中间的 10 m，打开斜照。左块只看自己一侧，算出每米升高 1 m，右块算出每米升高 2 m。同一个位置就有了两种朝向。让两边各读到对面一列，跨过接缝算平均坡度 `(12−9)/2=1.5`。沿 Z 方向保持等高，此时两边都能用 `(-1.5,1,0)` 归一化后的方向受光。转动太阳，观察原先的亮线是否消失。

最后把路面权重直接显示成灰度。给两边重合的顶点分别涂上 0.8 和 0.3，即使地面平整，路也会在这里突然变暗。沿用 [[08_几何与网格/网格表面权重绘制与接缝验证|网格表面权重绘制与接缝验证]] 的方法，让画笔同时找到接缝两侧的记录。把权重都改成 0.8，确认灰度连续后再混合泥土和碎石。

这三次检查也适合用在 [[08_几何与网格/地形转网格与移动端对照实验|地形转网格与移动端对照实验]] 里。沿同一路线切换原地形和导出的网格，在路中心向下打射线。若画面没有台阶，脚却突然抬高，记下命中的碰撞体和高度，检查旧地形的碰撞是否还在。

导出高度图时，把这些信息和图片放在一起。

- 世界尺寸和高度范围；
- 每个方向包含端点的采样数；
- 位深，8 位高度容易形成台阶；
- 相邻地块是否各存一份共享边；
- DCC 与引擎对高度、轴向和单位的解释。

规则网格可以分块，也可以用四叉树组织。远景减少采样后，先看粗细两块共用的边。限制相邻层级差能减少接缝的种类，还需要让两边真正落在同一条折线上。

## 采样位置与世界法线

拼缝实验已经把问题定位在三个环节：样本怎么索引、法线怎么求、相邻层级怎么对齐。下面按这个顺序把每一步算式写实。

### 高度编码与采样对齐

地块沿 X 轴长 $L_x$ 米，首尾都放样本，$N_x$ 个样本之间就只有 $N_x-1$ 段。沿 Z 轴同理。对水平尺寸为 $L_x\times L_z$ 米的网格，两轴样本数都至少为 2，间距分别为 `dx=L_x/(N_x-1)` 和 `dz=L_z/(N_z-1)`。

按线性数据读取 $[0,1]$ 内的高度 `h[i,j]`，乘以米为单位的 `heightRange`，再加基准高度。第 $(i,j)$ 个顶点的位置为

`(origin.x+i*dx, baseHeight+h[i,j]*heightRange, origin.z+j*dz)`。

高度图能分辨多小的起伏？$b$ 位 UNORM 的量化步长约为 `heightRange/(2^b-1)`。高度范围为 100 m 时，8 位的步长约为 0.392 m，16 位约为 1.53 mm。

在样本之间可用[[06_纹理技术/纹理采样与过滤|纹理采样与过滤]]的双线性模型求值。几何端点与纹素中心的映射需要一致：网格UV=i/(N-1)，对应高度纹素中心的UV为 `(i+0.5)/N`；导入接口若已完成转换，应使用其约定。

将采样高度解码成米后，内部点用中心差分：

$$h_x=\frac{h_{i+1,j}-h_{i-1,j}}{2dx},\quad h_z=\frac{h_{i,j+1}-h_{i,j-1}}{2dz},\quad n=normalize(-h_x,1,-h_z).$$

这个式子来自两个切向量(1,h_x,0)、(0,h_z,1)的叉积，并选择朝上的方向。h=2x+3z时，无论采样间距是否相同，都应得到normalize(-2,1,-3)。省掉dx/dz会让地形缩放改变坡度。

相邻Tile共享边高度必须一致，边界法线还需要邻Tile的一圈高度；只对各块自身Clamp会得到不同的边缘导数。缺邻居时采用明确的单边差分或粗层回退，待邻块到达后更新接缝法线。

`gridUV` 走到 0 或 1 时，采样点应落在首末纹素中心。以下用 `texSize` 做对齐，用以米为单位的 `heightRange` 和 `spacingWS` 求坡度。

*对齐纹素中心并以中心差分求地形世界法线（HLSL 示例）*

```hlsl
// @title: 中心差分求地形世界法线 | 把 [0,1] 网格端点映射到纹素中心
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

### 同一条路，为什么到了地块边缘就变亮

公式里的中心差分要求左右两侧的真实高度。一旦取不到邻居，`linearClampSampler` 就会悄悄给出一个错误答案——这正是拼缝实验里那条亮线的来源。

沿 X 方向切开山坡。相邻样本相距 2 m，Z 方向没有起伏。两块都把边界点写成 4 m，先看这点左右各一次 `SampleLevel` 读到了什么。

```text
世界 X       −2 m        0        +2 m
地表高度      2 m ───── 4 m ───── 8 m
左块读取      2          4         4   右侧越界
右块读取      4          4         8   左侧越界
跨块读取      2          4         8
```

`linearClampSampler` 会把越界坐标拉回边缘。于是左块算得坡度 `(4−2)/4=0.5`，右块得到 `(8−4)/4=1`。光从正上方照下来时，单位法线的 Y 分量是 $1/\sqrt{1+h_x^2}$，两边分别为 0.894 和 0.707。即使道路权重完全相同，漫反射也会露出一条缝。

用 [height_normal](../examples/revision_06_08/reference.py) 把左右高度换成 2 和 8。两侧都得到坡度 1.5，朝上分量约 0.555。这个结果对应跨 4 m 的平均坡度。若原意是保留锐利折角，应为两侧各求一条单边切线。

要让上面的着色器也读到邻居，可以在每块四周多存一圈真实样本。设原图每轴有 `N` 个有效样本，含边框后有 `N+2` 个。第一个有效样本占下标 1，中心在 1.5。用下面两行替换原先的坐标计算，世界间距仍按原图计算。

```hlsl
float2 texelStep = 1.0 / (texSize + 2.0);
float2 sampleUV = (gridUV * (texSize - 1.0) + 1.5) * texelStep;
```

这里 `texSize` 仍传有效区尺寸。取 `N=5`，末点在 `5.5/7`，再向右一步正好读到 `6.5/7` 的邻块样本。若把含边框的尺寸传进原函数，道路边缘就会落到邻块里。

### 相邻层级的边界

解决了“邻块样本有没有”，还会剩下“邻居精度不一样”的问题。引理很简单：粗块一条边只有端点A与B，细块还有中点M。即使两块共享A/B，若细块的M来自原始高度而不在粗边线段上，便形成T形裂缝。Stitching可以让细侧连接关系在边界匹配粗侧，或把M约束到粗边插值高度；后者暂时牺牲边缘细节。相邻层级差限制为一级，会使需要处理的边界模式保持有限。

Skirt则沿块边缘向下延伸一圈几何，遮住裂口。它没有让两份表面真正重合，侧视、洞口或阴影中仍可能露出裙边，因此裙长应覆盖已知高度差并纳入Bounds。相邻块高度源不一致属于数据错误，应当回到地形导出源头统一共享边高度，避免靠无限加深裙边掩盖。

| 接缝处理方案 | 核心机制 | 几何与视觉特性 | 适用场景与边界约束 |
|---|---|---|---|
| 索引缝合 (Stitching) | 细侧边界按粗侧连接关系重连拓扑 | 消除 T 形裂缝且保持真实曲面闭合 | 限制相邻块层级差 ≤ 1，控制边界拓扑模板数 |
| 中点插值约束 | 将细侧中点 M 高度约束到粗边 AB 线段 | 边上高度严格对齐，简化索引切换 | 局部削弱边缘高频起伏，适合平滑过渡区 |
| 裙边 (Skirt) | 沿块边缘向下延伸一圈遮挡面片 | 实现简单，兼容跨 Tile 流送缺块 | 侧视、洞口或阴影中可能露边，需将裙长纳入 Bounds |
| 共享边细分因子 | 仅凭共享边两端点计算 Hull 边因子与统一 mip | 连续调节网格密度，支持 Fractional 过渡 | 两侧求值顺序、UV 与高度 mip 必须完全一致 |

设相邻块最多差一级，`coarserMask` 标出较粗的邻块。沿共享边检查 `(ix, iz)`，偶数位置已有对应点，奇数位置改用两侧高度的平均值。这里的 `patchQuads` 是每边格数，取偶数，高度单位为米。

*约束细块边界奇数中点高度以消除 T 形裂缝（C++ 片段）*

```cpp
// @title: 约束细块边界中点高度 | 奇数格点改取两侧平均，消除 T 形裂缝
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

裙边也会投下阴影。把最低点向下扩展 `skirtDepthMeters` 米，避免斜视时提前剔除。

*将地形裙边深度计入块纵向包围盒 Bounds（C++ 片段）*

```cpp
// @title: 裙边计入包围盒 | 向下扩展 minY，防止斜视时提前剔除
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

CPU 端的样本对齐和缝合都能兜住接缝，但它们无法解决“同一块地形在不同距离下要不同密度”。把密度决策交给 GPU，就要重新检查上面那套对称性是否还成立。

GPU Tessellation 可以让每个地形 Patch 根据屏幕贡献生成不同密度的三角形。细分控制阶段确定边和内部因子。固定细分器生成参数坐标，求值阶段据此采样高度图并计算顶点位置。Direct3D 对应 Hull/Domain，OpenGL 对应 Tessellation Control/Evaluation。

细分因子适合由边的屏幕像素长度或位移误差决定。只按 Patch 中心到相机的距离会让同一共享边的两侧得到不同因子，产生裂缝。稳定方案包括：

- 共享边只使用两个端点或同一边界球计算因子；
- 相邻Patch约束到兼容层级，并保证共享边位移、纹理LOD和求值一致；
- 使用 Fractional Even/Odd Partitioning 缓和因子变化；
- 最终边界增加 Skirt 处理地形 Tile 接缝。

细分增加的是当前帧生成和处理的图元，不会自动降低高度纹理带宽，实际采样量还取决于生成点数、mip和缓存复用。因子过高会把瓶颈推到 Tessellator、Vertex/Domain Shader 或光栅化。近处需要真实轮廓时细分有效；远处地形仍应依赖 Chunk LOD、Mipmap 和流送。

### 共享边细分因子约束

两块地形从相反方向读同一条边，交换 `p0WS` 与 `p1WS` 后结果应相同。以下用边长与中点到相机的距离估算投影长度，`projScaleY = viewportHeight / (2 * tan(fovY / 2))`。斜向长边可改为投影两端点后量像素距离，先处理穿过近平面的情况。

*仅凭共享边两端点对称求解地形边细分因子（HLSL 片段）*

```hlsl
// @title: 对称的共享边细分因子 | 交换两端点结果不变，避免两侧算出不同密度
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

*汇总地形 Patch 四边与内部细分因子（HLSL 片段）*

```hlsl
// @title: 汇总四边与内部细分因子 | 内部因子取对边平均，保证相邻 Patch 可拼接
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

几何对齐之后，接缝的观感取决于材质权重怎么归一。前面那次灰度对照已经示出症状，这里补上算法。

Splat Map 的 RGBA 通道保存各 Terrain Layer 权重。若层数超过四个，需要多张控制图或改用索引/虚拟纹理方案。

权重通常应满足：

$$
w_i' = \frac{w_i}{\sum_j w_j}
$$

先区分权重的含义。独立覆盖遮罩可以按优先级分配剩余面积，已归一的混合权重则按比例读取。输入草、岩、雪 `(0.6,0.5,0.4)`，按雪优先、岩其次分配得到 `(0.1,0.5,0.4)`，直接归一得到 `(0.4,1/3,4/15)`。前者保留雪的绝对覆盖，后者保留三者比例。全零时显式选定底层。网格跨 UV 岛的落笔、补边和回读见 [[08_几何与网格/网格表面权重绘制与接缝验证|网格表面权重绘制与接缝验证]]。

每层同时采样 Base Color、Normal、Mask 会很快增加纹理读取。Triplanar 能缓解陡坡 UV 拉伸，但每层会从单方向采样变为三个方向。大地形通常需要按距离减少层数、烘焙远景颜色或使用 Virtual Texture。

假设上层覆盖一半，下一层遮罩也为一半，后者只能占剩余面积的一半，即总面积的四分之一。以下从 `rawSplat.w` 向底层 `x` 分配覆盖，再用世界单位法线计算陡坡在三个投影方向上的混合比例。

*按优先级归一化 Splat 遮罩并求 Triplanar 权重（HLSL 示例）*

```hlsl
// @title: 按优先级归一化 Splat | 自顶向下扣减剩余覆盖率，再求三向投影权重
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

运行时的每一条约束——共享边高度、邻域一圈样本、层级差、权重归一——都要在离线生成阶段就写进资产。把这套流程落到 Houdini 里，顺序是这样的。

在 Houdini 里先对连续地表做侵蚀和分层，再切块。若各块独立计算，水流到边界就失去了下游高度，事后复制一列高度也修不好河道。

```mermaid
flowchart TD
    Gen["1. 基础地形生成\n噪声与宏观形态"] --> Erode["2. 侵蚀迭代 (Erode)\n输出 Flow / Debris / Sediment"]
    Erode --> Mask["3. 材质遮罩\n按坡度、高度与侵蚀层提取"]
    Mask --> Norm["4. 层级优先级与归一化\n扣除上层遮罩后 Σw = 1"]
    Norm --> Export["5. 分 Tile 导出与 Manifest\n含共享边与一圈邻域高度"]
    Export --> Runtime["6. 运行时地形装配\nChunk / Quadtree + 碰撞与植被"]
    Runtime --> Seam["7. 边界与着色求解\n中心差分法线 + 接缝处理 + Splat / VT 混合"]
```
*图 1 · 切块前生成地形和材质，导入后再检查共享边。*

1. 用噪声和形状节点生成基础 Height；
2. 用 Erode 生成 Flow、Water、Debris、Sediment 等层；
3. 按坡度、高度和侵蚀层生成材质 Mask；
4. 处理图层优先级与归一化；
5. 按 Tile 导出 Height、Splat 和辅助 Mask；
6. 在引擎中创建 Terrain Layer、碰撞、植被和远景代理；
7. 校验边界、尺寸、色彩空间与重建结果。

Erode 可能依赖时间迭代。只保存最终 Height 图片无法恢复中间侵蚀层，因此 `.hip`、参数、随机种子和导出 manifest 都属于可复现资产。

## 把高度和材质还原到同一个地表点

到这一步，高度、法线、权重都有了各自的算式。最后要确认它们对的是同一个地表点：碰撞系统查到的点和着色器画出的点是同一个。

把同一世界位置分别送入碰撞查询与地表着色器。下面用线性高度和非负权重还原顶点位置及该点的材质。

*解码地形高度并归一化材质混合权重（伪代码）*

```text
// @title: 高度与权重还原 | 碰撞查询与着色器必须还原到同一个地表点
y = baseHeight + sampleHeight(uv) * heightRange
weights = max(layerWeights, 0)
if sum(weights) == 0: weights = fallbackLayer
weights /= sum(weights)
baseColor = sum(weights[i] * linearBaseColor[i])
normal = normalize(sum(weights[i] * normalInSameSpace[i]))
```

颜色先转到线性空间，法线先转到同一坐标系。加权法线接近零时可回退到几何法线。`fallbackLayer` 只把默认层设为 1。直接插值粗糙度比较省，遇到湿岩与干土交界的高光异常，可对照两层分别着色再混合的结果。

## 沿共享边定位裂缝、亮线和色差

相邻Tile边界逐点比较高度、材质权重与法线。测试最低高度精度、斜坡三向采样与缺块回退，显示层权重和检查零权重区域。硬件细分因子机制引用Tessellation与位移。

CPU参考`height_normal`使用不同世界间距复算解析斜坡，见 [reference.py](../examples/revision_06_08/reference.py)，运行 `python -B 知识库/examples/revision_06_08/test_reference.py`。可以先用它排除间距换算错误，再拿导入后的地块检查采样对齐和细分。

---

**试一试**　两块相邻地块高度完全对齐，法线却仍然在接缝处出现一条亮线。先改哪一个采样设置？

> [!question]- 展开看推理
> 高度对齐只保证位置连续，中心差分还需要读取越界外那一列真实高度。先给每块四周多存一圈邻域样本并修正 UV 映射，再对照法线朝向；若仍有差别，才继续查层级差与细分因子。

## 相关主题

**按问题选读**　[[08_几何与网格/地形转网格与移动端对照实验|在移动设备上比较地形与网格]] · [[08_几何与网格/网格表面权重绘制与接缝验证|跨 UV 接缝绘制表面权重]]　·　[[00_知识库说明/知识地图#地形与材质绘制|专题自测]]

- [[08_几何与网格/Tessellation与位移|曲面细分与位移]]
- [[06_纹理技术/Virtual Texture|Virtual Texture]]
- [[08_几何与网格/LOD选择|LOD选择]]
- [[15_资产与工具管线/程序化资产生成|程序化资产生成]]
- [[08_几何与网格/植被包裹法线|植被包裹法线]]
- [[15_资产与工具管线/WFC|WFC]]

## 参考资料

- [SideFX，Heightfields and terrains](https://www.sidefx.com/docs/houdini/heightfields/index.html)：Houdini22.0的Overview与Limitations，高度层及二维表示限制。
- [Microsoft，Tessellation Stages](https://learn.microsoft.com/en-us/windows/win32/direct3d11/direct3d-11-advanced-stages-tessellation)：固定参数域生成与Domain求值。
- [Unity实现移动平台超大地形RVT](https://zhuanlan.zhihu.com/p/300731406)：超大尺度地形的分层纹理与分块流送实践。
- [风格化场景全流程学习记录：地形与材质](https://zhuanlan.zhihu.com/p/515603213)：地形遮罩、材质分层与美术落地流程。
- 世界采样间距、量化步长与高度梯度法线由本文公式推导，CPU解析斜坡提供独立检查。
