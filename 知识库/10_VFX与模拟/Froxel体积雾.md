# Froxel体积雾

表面着色逐像素沿视线步进雾效会导致重复积分。Froxel 将视锥切为三维网格，先求段散射再沿深度做前缀累计，使表面按深度一次查表取雾，代价在于网格精度与重投影稳定性。

## Froxel 体积雾

局部体积雾的主流实时方案是把视锥离散成体素网格。由于这些体素沿深度方向逐渐张开、呈截头视锥形态，通常称为 froxel（frustum voxel）。

预算示例可取 $160\times90\times64$。深度方向通常采用指数切片分布，使近处体素更密，与透视投影的采样密度需求保持一致。

整个方案分两步：

1. **散射计算**：每个 froxel 求一次光照散射与消光，结果写入三维纹理；
2. **积分**：沿深度方向累计散射与透射，得到从相机到指定深度的介质结果。各段散射必须先乘以此前所有近端切片的累计透射率再累加，遵循透射加权的前缀规则。

第二步是关键。有了透射加权的前缀结果，着色时按像素深度对三维纹理执行一次 $O(1)$ 采样即可读取相机到该表面的总散射量与透射率，替代逐像素沿视线步进积分。下图串联了散射注入、历史重投影与前缀积分的完整数据流，重点追踪双缓冲历史纹理的未抖动重投影回路。

```mermaid
flowchart LR
    A["视锥 Froxel 网格\n(指数深度切片)"] --> B["单段散射与消光\n(抖动采样)"]
    H["历史 3D 纹理\n(_PrevVolumetricFog)"] -->|"未抖动中心重投影\n(越界回退当前帧)"| C["时域累积混合\n(双缓冲交换)"]
    B --> C
    C --> D["沿深度前缀积分\n(透射加权累计)"]
    C -->|"写入下帧历史"| H
    D --> E["表面着色 O(1) 查表\n(radiance + T * surfaceColor)"]
```
*Fig. 01 · 流程图：Froxel 体积雾从指数切片散射注入、未抖动时域重投影到前缀积分与表面查表的执行链路。*

### 透射加权的前缀合成

每段保存局部散射 `segmentRadiance` 与段透射 `segmentT`。输入为沿同一视线按近到远排列的切片（`rgb` 为当前切片积分辐亮度，`a` 为无量纲段透射率），输出累计散射与透射率并写入同一个 RGBA 三维资源。

```hlsl
// @title: 沿视线深度切片执行透射加权前缀累计 | HLSL 机制片段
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

以下 HLSL 机制片段拆分为两层：先给出指数切片视深度换算与单段介质积分函数，输入世界坐标 `posWS`（米）、单位视线 `rayDirWS` 与切片长度 `segLen`（米），输出单段散射辐亮度与段透射率；把介质评估独立出来便于在不同步进调度模式间复用。

```hlsl
// @title: 计算指数切片视深度与单段介质散射透射 | HLSL 机制片段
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
    float intFactor = (sigmaT > 1e-5) ? ((1.0 - segT) / sigmaT) : segLen;
    return float4(sigmaS * EvalFogLighting(posWS, rayDirWS) * intFactor, segT);
}
```

确定单段积分接口后，外层 Compute Kernel 专注沿同一 XY 视线依次推进切片远端距离并复用前一片终点。以下片段输入线程索引 `tid`、网格尺寸 `_GridSize` 与世界距离（单位：米），将每段结果写入三维纹理 `_LocalFogVolume`。

```hlsl
// @title: 沿同一 XY 视线复用边界距离写入段散射 | HLSL 机制片段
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

### 时域累积

逐帧独立计算的体积雾噪点明显，提高采样数的代价又太高。标准做法是时域累积：每帧用抖动偏移采样，再与历史结果混合。

典型的混合权重偏向历史（例如当前帧仅占 1/7，约 0.143），用多帧摊薄噪声。以下 HLSL 片段输入未抖动体素中心世界位置 `reprojPosWS`（单位：米）、前帧相机位置 `_PrevCameraPositionWS` 与前帧视图投影矩阵 `_PrevViewProjectionMatrix`，若重投影 UV 落在三维纹理 `[0, 1]` 范围内则按 `TAA_HISTORY_BLEND_WEIGHT` 混合历史散射。

```hlsl
// @title: 按未抖动中心世界坐标重投影历史雾效 | HLSL 机制片段
float3 reprojUVW = CalcReprojectUVW(reprojPosWS, _PrevCameraPositionWS,
                                    _PrevViewProjectionMatrix, ...);
if (all(reprojUVW >= 0.0) && all(reprojUVW <= 1.0)) // 越界时跳过混合，直接回退当前帧
{
    real3 history = SAMPLE_TEXTURE3D_LOD(_PrevVolumetricFog, s_linear, reprojUVW, 0).rgb;
    current = lerp(current, history, TAA_HISTORY_BLEND_WEIGHT);
}
```

一个关键细节：**本例的历史网格以未抖动的 froxel 中心定位，散射估计再使用抖动位置**。若历史坐标没有按前帧网格的抖动约定转换，查找位置会随抖动摆动，表现为持续闪烁；这种位置漂移独立于抖动本身要消除的噪声，成因也更隐蔽。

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

- [[01_数学与采样/采样与混叠]]、[[01_数学与采样/程序噪声]]
- [[02_GPU与光栅化管线/抗锯齿与时域重建]]
- [[03_Shader编程/Compute Shader]]、[[03_Shader编程/GPU归约与前缀和]]、[[03_Shader编程/GPU异步回读]]
- [[07_颜色与后处理/颜色空间]]、[[07_颜色与后处理/Alpha表示]]、[[07_颜色与后处理/HDR与曝光]]
- [[10_VFX与模拟/VFX效果组合]]
- [[14_性能分析与优化/帧瓶颈诊断]]

- [[10_VFX与模拟/大气散射]]、[[10_VFX与模拟/体积云]]

## 参考资料

- [PBRT 4e §11.2：Transmittance](https://pbr-book.org/4ed/Volume_Scattering/Transmittance)：式11.6：分段透射的乘法性质；正文由此推导带透射权重的前缀合成。
