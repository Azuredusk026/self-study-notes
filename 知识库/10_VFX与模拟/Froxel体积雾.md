# Froxel体积雾

*[[00_知识库说明/知识地图#雾、天空与云|雾、天空与云专题]]　·　入门读 [[10_VFX与模拟/雾渲染|雾渲染]]*

阳光穿过树冠，树影把雾中的光束切成明暗相间的条纹。只按距离和高度调雾色，树枝移动时光束不会跟着变。[[10_VFX与模拟/雾渲染#林间光束如何出现|林间光束的形成]]解释了沿视线怎样累加散射光。这里要解决的问题是，怎样让相邻像素共用这些光照计算。

先把这套做法的坐标与量纲固定下来。把相机视锥按屏幕块和深度切成三维格子，每个格子称为一个**视锥体素**（Froxel，来自 frustum voxel）；深度切片按等比数列排列，近处密远处疏。位置与距离以米计，消光系数 $\sigma_t$ 与散射系数 $\sigma_s$ 的单位是每米，段透射率 $T=\exp(-\sigma_t \Delta s)$ 无量纲。整条链路的输出统一是「累计散射辐亮度 + 透射率」，材质端只做一次 `radiance + transmittance * surfaceColor`。

顺着数据流往下走，有四道最容易翻车的关口：

1. **格子怎么切才能既省又不糊**：横向格子决定窄光束会糊多宽，纵向切片决定近处物体穿过雾时是否一层层跳变。
2. **前面几段雾的光怎么复用**：分段散射必须带透射权重地前缀累加，直接把散射相加会过亮。
3. **树干只挡住半格雾时怎么查表**：整格结果要按可见比例换算成光学厚度，而不是在近端与远端之间线性插值。
4. **多帧统计怎么不出残影**：抖动样本做估计、未抖动中心做重投影，历史越界或灯光突变时要及时拒绝。

## 把相机看见的空间分成小格

想象把屏幕分成许多小方块，再从相机向远处切出一层层薄片。每块屏幕对应的视线穿过这些薄片，得到一列近小远大的格子。这样的格子叫视锥体素，英文 Froxel 来自 frustum voxel。每个格子只算一次光照和雾的浓度，落在同一列的表面可以共用从相机到各层的计算结果。

例如在 1600 × 900 的画面上，每 10 × 10 个像素共用一列，沿深度切 64 层，就需要 $160\times90\times64$ 个格子。远处的光束边缘可能落在同一格内，变得模糊。要保住窄光束，可以缩小横向格子。若近处物体穿过雾时出现一层层跳变，应先看深度切片是否太稀。按等比数列安排切片边界，能把更多采样留给近处。

## 怎样复用前面几段雾的计算

先求每格散射到视线里的光，以及穿过这一格后还能保留多少背景光。再从相机向远处逐格累计，每到一格就记下截至这里的结果。近处的树和远处的山查同一列中不同深度的值，各自得到表面前方的雾。

下图中的历史纹理保存上一帧各格的估计，用来减轻采样噪声。相机移动时，先找到同一片空间上一帧所在的格子。

```mermaid
flowchart LR
    A["视锥 Froxel 网格\n(指数深度切片)"] --> B["单段散射与消光\n(抖动采样)"]
    H["历史 3D 纹理\n(_PrevVolumetricFog)"] -->|"未抖动中心重投影\n(越界回退当前帧)"| C["时域累积混合\n(双缓冲交换)"]
    B --> C
    C --> D["沿深度前缀积分\n(透射加权累计)"]
    C -->|"写入下帧历史"| H
    D --> E["表面着色 O(1) 查表\n(radiance + T * surfaceColor)"]
```
*回到上一帧的箭头用于减少闪烁。向远处逐格累加的箭头则决定一束光穿过前方的雾以后还剩多少。*

### 透射加权的前缀合成

每段保存局部散射 `segmentRadiance` 与段透射 `segmentT`。输入为沿同一视线按近到远排列的切片（`rgb` 为当前切片积分辐亮度，`a` 为无量纲段透射率），输出累计散射与透射率并写入同一个 RGBA 三维资源。

*// @title: 沿视线透射加权前缀累计 | 近段会衰减远段散射，不能直接相加*

```hlsl
float3 accumulatedRadiance = 0.0;
float accumulatedT = 1.0; // 近端初始透射率为 1.0
for (uint slice = 0; slice < sliceCount; ++slice)
{
    float4 segment = LoadSegment(uint3(pixel, slice));
    accumulatedRadiance += accumulatedT * segment.rgb;
    accumulatedT *= segment.a;
    StorePrefix(uint3(pixel, slice),
        float4(accumulatedRadiance, accumulatedT));
}
```

例如，设第一段为 `(L=2, T=0.5)`，第二段为 `(L=4, T=0.25)`，前缀得到 `(4, 0.125)`。背景颜色 8 经这两段后是 `4 + 0.125 * 8 = 5`；直接把散射相加会误得 7。交换顺序则得到 `(4.5, 0.125)`，说明并行扫描可以重新分组，却必须保持由近到远的顺序。

切片长度需要参与局部段积分。合成不透明表面时使用 `radiance + transmittance * surfaceColor`。并行前缀算法可利用段合成的结合律，但线程局部的多切片循环还需处理分段前缀，不能只拼接各线程的局部累积。

### 沿深度复用

一个线程可以负责同一 XY 列中的一段连续深度切片。第 z 组的范围为 `[z*slicesPerThread, min((z+1)*slicesPerThread, depthCount))`，派发边缘先检查 XY 索引。已知前一格的远端射线距离，即可复用为后一格的近端距离，再由两者之差计算本段长度。

这一步写出每格的局部散射与透射率。每段线程组只知道自己的起点，跨组累计需要后面的前缀积分，不能把组内从一开始累乘的透射率当作相机到该点的结果。连续处理减少坐标重建工作，也降低 Z 方向并行度；是否更快需在同一网格规模下计时。

先确定每层切片离相机有多远，再算这一小段雾能透过和散射多少光。`posWS` 是采样点的世界坐标，`rayDirWS` 是单位视线方向，`segLen` 是光在这一格里走过的距离。位置和长度都用米表示。

*// @title: 指数深度切片与单段散射 | 小光学厚度时用泰勒展开避免精度损失*

```hlsl
float SliceToViewDepth(uint slice, uint depthCount, float nearZ, float farZ)
{
    return nearZ * pow(farZ / nearZ, (float)slice / (float)depthCount);
}

float4 EvalLocalFogSegment(float3 posWS, float3 rayDirWS, float segLen)
{
    float3 sigmaS;
    float sigmaT;
    EvalFogMedium(posWS, sigmaS, sigmaT); // 输入世界坐标(m)，输出散射与消光系数(1/m)
    float segT = exp(-sigmaT * segLen);
    float intFactor = (sigmaT * segLen > 1e-3) ? ((1.0 - segT) / sigmaT) : segLen * (1.0 - 0.5 * sigmaT * segLen);
    return float4(sigmaS * EvalFogLighting(posWS, rayDirWS) * intFactor, segT);
}
```

当消光系数和段长的乘积非常小时，透射率接近 1，直接相减容易丢失精度。此时用指数函数展开后的前两项近似积分。判断时要把段长算进去，一段很长的稀薄空气也可能明显减弱光线。

沿同一条视线计算下一格时，前一格的终点就是这一格的起点。以下片段输入线程索引 `tid`、网格尺寸 `_GridSize` 与世界距离（单位：米），将每段结果写入三维纹理 `_LocalFogVolume`。

*// @title: 沿同一列复用边界距离 | 视深乘 invCos 换算成射线距离*

```hlsl
[numthreads(8, 8, 1)]
void InjectLocalFogCS(uint3 tid : SV_DispatchThreadID)
{
    if (any(tid.xy >= _GridSize.xy)) return;
    uint zBegin = tid.z * _SlicesPerThread;
    uint zEnd = min(zBegin + _SlicesPerThread, _GridSize.z);
    if (zBegin >= zEnd) return;

    float3 rayDirWS = ReconstructViewRayWS((tid.xy + 0.5) / (float2)_GridSize.xy);
    float invCos = 1.0 / max(dot(rayDirWS, _CameraForwardWS), 1e-4); // 轴向视深换算为射线距离
    float prevDist = SliceToViewDepth(zBegin, _GridSize.z, _NearZ, _FarZ) * invCos;
    for (uint z = zBegin; z < zEnd; ++z)
    {
        float nextDist = SliceToViewDepth(z + 1, _GridSize.z, _NearZ, _FarZ) * invCos;
        float3 posWS = _CameraPosWS + rayDirWS * lerp(prevDist, nextDist, SampleJitter01(uint3(tid.xy, z)));
        _LocalFogVolume[uint3(tid.xy, z)] = EvalLocalFogSegment(posWS, rayDirWS, max(nextDist - prevDist, 1e-4));
        prevDist = nextDist;
    }
}
```

### 树干只挡住半格雾时怎样查表

让林间光束穿过一格均匀的雾。格子沿视线从 8 m 延伸到 12 m，树干在 10 m。`InjectLocalFogCS` 写下的是整段结果，树干前方只有其中一半。可先把树干的轴向深度也乘上 `invCos`，再用 `(树干距离−prevDist)/(nextDist−prevDist)` 算出可见比例 f，限制在 0 到 1。

设整格透射率为 0.25。消光系数乘路程得到**光学厚度**，路程缩短到 f 倍，厚度也缩短到 f 倍。由指数透射公式，半格透射为 `0.25^0.5=0.5`。若直接在近端 1 和远端 0.25 间线性插值，得到 0.625，树皮会透出过多颜色。

均匀光照下，散射量与 `1−T` 成正比。整格贡献为 0.3 时，前半格贡献为 `0.3×(1−0.5)/(1−0.25)=0.2`。假设到格子入口的累计结果为 `(L,T)=(0.1,0.8)`，合成到树干前就是 `(0.1+0.8×0.2, 0.8×0.5)=(0.26,0.4)`。整格透射接近 1 时，散射比例的极限为 f。若树影横切这格，格内光照已发生突变，可在阴影边界附近加密采样。

### 时域累积

逐帧独立计算的体积雾噪点明显，提高采样数的代价又太高。标准做法是时域累积：每帧用抖动偏移采样，再与历史结果混合。

典型的混合权重偏向历史（例如当前帧仅占 1/7，约 0.143），用多帧摊薄噪声。以下 HLSL 片段输入未抖动体素中心世界位置 `reprojPosWS`（单位：米）、前帧相机位置 `_PrevCameraPositionWS` 与前帧视图投影矩阵 `_PrevViewProjectionMatrix`，若重投影 UV 落在三维纹理 `[0, 1]` 范围内则按 `TAA_HISTORY_BLEND_WEIGHT` 混合历史散射。

*// @title: 历史重投影 | 用未抖动中心查找，用抖动点估计本帧*

```hlsl
float3 reprojUVW = CalcReprojectUVW(reprojPosWS, _PrevCameraPositionWS,
                                    _PrevViewProjectionMatrix, ...);
if (all(reprojUVW >= 0.0) && all(reprojUVW <= 1.0)) // 越界时跳过混合，直接回退当前帧
{
    real3 history = SAMPLE_TEXTURE3D_LOD(_PrevVolumetricFog, s_linear, reprojUVW, 0).rgb;
    current = lerp(current, history, TAA_HISTORY_BLEND_WEIGHT);
}
```

**用稳定的格子中心查找历史，用抖动后的点估计本帧散射**。若历史坐标没有按前帧网格的抖动约定转换，查找位置会随抖动摆动，表现为持续闪烁；这种位置漂移独立于抖动本身要消除的噪声，成因也更隐蔽。

实现上需要双缓冲三维纹理，每帧交换当前与历史。超出历史范围（相机快速移动、首帧）时要回退到纯当前帧结果。

### 散射与积分融合

散射与积分分成两个 Kernel 的代价是：一整张三维纹理的写入加读取、一次额外派发、一个 UAV 屏障。

若一个线程完整负责一条 XY 视线的全部深度切片，可以边计算局部散射边合成累计结果。若不同线程只负责部分切片，仍需跨段前缀处理，不能仅加局部累加器。融合可能降低中间纹理访问，也会减少 Z 方向并行度。

是否划算取决于三维纹理的带宽成本与并行度损失的相对大小，需要在目标平台实测。这类“多趟换并行度”的权衡在 Compute 管线中很常见。

对两段 `(L1,T1)`、`(L2,T2)`，按近到远合成为 `(L1+T1*L2,T1*T2)`。交换两段会改变颜色贡献，结合三段却与分组方式无关，因此可以做保序并行扫描。示例中局部散射保存的是本段已经积分的辐亮度；若存的是每米源项，必须先乘相应积分因子，不能直接进入前缀合成。

| 阶段 / 决策 | 核心输入与输出 | 工程收益 | 典型失效与排查重点 |
|---|---|---|---|
| 指数深度切片 | 视锥近/远平面 → $160\times90\times64$ 等三维网格 | 近处切片更密，匹配透视投影采样密度 | 深度切片过稀引发近处物体轮廓漏雾或断层 |
| 时域累积重投影 | 未抖动中心世界坐标 + `_PrevVolumetricFog` → 降噪三维网格 | 偏向历史权重（如当前帧占 1/7）摊薄单帧抖动噪点 | 历史坐标混入抖动偏移引发持续闪烁；越界或切镜未回退产生残影 |
| 透射加权前缀积分 | 每段 `(segmentRadiance, segmentT)` → 累计 `(L, T)` | 表面着色按深度一次 $O(1)$ 查表合成 `L + T * surfaceColor` | 破坏近到远顺序或直接相加散射造成过亮；每米源项遗漏积分因子 |
| 散射与积分融合 | 单 Kernel 沿 XY 列顺序步进 vs 双 Kernel + UAV 屏障 | 省去中间三维纹理整张读写与一次派发同步 | 降低 Z 方向并行度，需在目标平台实测带宽收益与寄存器压力 |

## 验证方法

- 固定同一视线与非负消光，检查累计透射不增。
- 对比直接步进与三维积分结果，检查深度切片插值。
- 相机切换和灯光突变时拒绝过期历史。
- 融合 kernel 前后对比整帧耗时、寄存器压力和输出误差。

## 相关主题

**试一试**　一道细光束横向糊开，近处的墙面又能看出雾的分层。两处分别应调整什么？

> [!question]- 展开看推理
> 光束宽度首先受横向格子大小限制。近处沿深度跳变则要看近端切片间隔和插值。

[[00_知识库说明/知识地图#雾、天空与云|返回专题，选择其他读法]]

- [[01_数学与采样/采样与混叠|采样与混叠]]、[[01_数学与采样/程序噪声|程序噪声]]
- [[02_GPU与光栅化管线/抗锯齿与时域重建|抗锯齿与时域重建]]
- [[03_Shader编程/Compute Shader|Compute Shader]]、[[03_Shader编程/GPU归约与前缀和|GPU归约与前缀和]]、[[03_Shader编程/GPU异步回读|GPU异步回读]]
- [[07_颜色与后处理/颜色空间|颜色空间]]、[[07_颜色与后处理/Alpha表示|Alpha 表示]]、[[07_颜色与后处理/HDR与曝光|HDR 与曝光]]
- [[10_VFX与模拟/VFX效果组合|特效组合]]
- [[14_性能分析与优化/帧瓶颈诊断|帧瓶颈诊断]]

- [[10_VFX与模拟/大气散射|大气散射]]、[[10_VFX与模拟/体积云|体积云]]

## 参考资料

- [PBRT 4e §11.2：Transmittance](https://pbr-book.org/4ed/Volume_Scattering/Transmittance)：式11.6：分段透射的乘法性质；正文由此推导带透射权重的前缀合成。
- [寒霜引擎中的体积云渲染](https://zhuanlan.zhihu.com/p/638473854)：体素网格分辨率、切片积分与时域降噪的中文整理。
- [RayMarching实时体积云渲染入门](https://zhuanlan.zhihu.com/p/248406797)：抖动采样与前缀积分的实现要点。
