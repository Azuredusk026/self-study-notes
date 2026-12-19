# 屏幕空间AO

*[[00_知识库说明/知识地图#间接光与环境遮蔽|间接光与环境遮蔽专题]]　·　入门读 [[05_光照阴影与GI/GI方案选择|全局光照方案选择]]*

把一个箱子放到地面上，箱底附近通常比开阔地面暗。抬起箱子，接触处的暗带会逐渐减弱。箱子挡住了从侧面和上方到达地面的一部分环境光，离箱子越远，地面能看见的周围环境越多。要让这种「看不见的光被挡住了」的感觉出现在实时画面里，最省事的办法就是只看屏幕上已经画出来的几何：在当前视图的深度和法线上做一次估计。

**屏幕空间环境遮蔽**（SSAO，Screen Space Ambient Occlusion）正是这样做的。全文把结果存成**环境可见性**（Ambient Visibility）而不是「遮蔽量」：白色 1 表示没有测到遮挡，黑色 0 表示采样方向全部被挡。先认清这张灰度图的黑白含义，才能判断后面该怎样混入光照。坐标与长度约定如下：观察空间相机前方为负 Z，$z$ 数值越大越靠近相机，位置、半径、偏移量统一用米，裁剪深度范围 $0\le z_{clip}\le w_{clip}$，UV 原点在左上。

从「地面上的一点」到「一张可用的灰度图」，中间有四道容易翻车的工序：

1. **一个方向上的深度比较**：为什么只比前后次序还不够，还要按与中心的深度差衰减权重，否则栏杆会在轮廓边画出黑晕。
2. **半球怎么摆到倾斜表面上**：随机方向为什么必须减掉法线分量重新正交化，退化时又该换哪根参考轴。
3. **投影回屏幕后哪些点要排除**：越屏、裁剪外、背景样本跳过后，分母为什么不跟着变小，两种做法的偏差方向正好相反。
4. **降噪怎么不糊掉轮廓**：空间核要乘上深度权重与法线权重，否则箱底的暗色会越过轮廓染到远墙。

## 从地面上的一点看周围

想象在箱子旁的地面上选一点，沿法线朝外放一个半球。在半球里撒一组测试点，把每个点投影到屏幕，读取同一位置上相机真正看见的表面。若表面挡在测试点前面，这个方向就可能受遮挡。

这里用相机能看到的最前层表面，近似判断地面点周围的遮挡。箱子背面、屏幕外的物体和被前景盖住的墙都可能缺失。相机平移时，即使几何和灯光不动，估计结果也可能改变。

### 先算一个方向

下面采用相机前方为负 Z 的观察空间，长度单位为米。地面中心的 $z=-5$，某个半球测试点的 $z=-4.8$。数值越大，位置越靠近相机。留出 `Bias=0.05` 的间隔，只有 `scene.z >= sampleVS.z + Bias` 才算可能遮挡。

| 采到的表面 | 深度比较 | 如何计入 |
|---|---|---|
| 地面本身，$z=-5$ | $-5<-4.75$ | 测试点在平面前，无遮挡 |
| 附近的箱子，$z=-4.7$ | $-4.7\ge-4.75$ | 表面在测试点前，计入遮挡 |
| 贴近镜头的栏杆，$z=-1$ | $-1\ge-4.75$ | 比较通过，但离地面点太远，应降低权重 |

第三行解释了为什么只比较前后次序会在轮廓附近画出黑晕。栏杆和地面在屏幕上相邻，沿观察方向却相差 4 米。取半径 `Radius=0.5`，距离权重用 `smoothstep(0,1,0.5/4)`，只剩约 0.043。这个权重随深度差衰减，远处样本仍可能留下少量影响。

### 从一个样本得到整张可见性图

若取四个等权样本，其中一个被挡且距离权重为 1，遮挡率为 1/4，输出可见性为 0.75。实际实现逐个累加带距离权重的遮挡贡献，再除以样本总数。

```mermaid
flowchart TD
    In["中心观察空间位置与法线"] --> Basis["沿法线放置半球，随机旋转采样方向"]
    Basis --> Project["投影每个测试点并检查裁剪范围"]
    Project --> Read["点采样可见表面，检查背景标记"]
    Read --> Compare["判断表面是否在测试点前<br/>按与中心的深度差衰减"]
    Compare --> Raw["原始可见性等于 1 减去平均遮挡贡献"]
    Raw --> Filter["按深度和法线保留轮廓并降噪"]
    Filter --> Compose["调制间接漫反射"]
```
*图 1　深度比较发生在单个样本上，降噪处理整张可见性图，最后才把它用于光照。*

图里三步各管一件事：比较、降噪、合成。其中比较需要一组方向，方向从半球怎么来，就是下一节要解决的第一件事。

## 怎样把半球放到倾斜表面上

### 生成局部样本

先在切线空间生成一组局部偏移，规定局部 Z 轴指向表面外侧。样本的 Z 分量非负，长度不超过 1。下面的 C++ 示例让离中心近的样本更密，便于捕捉接触处的小缝隙。它采用经验分布，不能据此推导严格的半球光照积分。

*生成切线空间近密远疏单位半球采样核（C++ 示例）*

```cpp
// @title: 半球采样核 | 局部 +Z 朝表面外，scale 随序号平方增长让近处样本更密
struct Float3 { float x, y, z; };

std::vector<Float3> BuildHemisphereKernel(uint32_t kernelSize, uint32_t seed) {
    std::mt19937 rng(seed);
    std::uniform_real_distribution<float> distSigned(-1.0f, 1.0f);
    std::uniform_real_distribution<float> distUnit(0.0f, 1.0f);
    std::vector<Float3> kernel;
    kernel.reserve(kernelSize);

    for (uint32_t i = 0; i < kernelSize; ++i) {
        Float3 dir{distSigned(rng), distSigned(rng), distUnit(rng)};
        float len = std::sqrt(dir.x * dir.x + dir.y * dir.y + dir.z * dir.z);
        if (len < 1e-5f) { dir = {0.0f, 0.0f, 1.0f}; len = 1.0f; }
        float t = float(i) / float(std::max(kernelSize, 1u));
        float scale = 0.1f + 0.9f * (t * t);
        float inv = scale / len;
        kernel.push_back({dir.x * inv, dir.y * inv, dir.z * inv});
    }
    return kernel;
}
```

### 将局部 Z 轴转向观察空间法线

核本身长在切线空间，得把它转到观察空间才能用。若整张图都沿同样的几个方向采样，样本不足时会出现条带。用小张噪声纹理为每个像素选一个随机方向，减去沿法线的分量，得到切向量 T。再用叉积得到副切线 B。把 T、B、法线 N 依次作为矩阵的行，就可以用 `mul(Kernel[i], tbn)` 把局部偏移转到观察空间。

噪声纹理把随机方向编码到 `[0,1]`，用重复寻址和点采样。若随机方向恰好平行于法线，投影后的向量接近零，先换一根不平行的参考轴再归一化。

*基于噪声与法线构造稳定的切线空间基底 TBN（HLSL 片段）*

```hlsl
// @title: 随机 TBN 构造 | 投影法线分量得到切向，退化时改用 Z 或 Y 轴叉乘
float3x3 BuildRandomTBN(float2 uv, float3 normalVS)
{
    float3 N = normalize(normalVS);
    float3 randomDir = NoiseTexture.SampleLevel(NoiseSampler, uv * NoiseScale, 0).xyz * 2.0 - 1.0;
    float3 T = randomDir - N * dot(randomDir, N);
    if (dot(T, T) < 1e-6) {
        float3 axis = abs(N.z) < 0.9 ? float3(0, 0, 1) : float3(0, 1, 0);
        T = cross(axis, N);
    }
    T = normalize(T);
    return float3x3(T, cross(N, T), N);
}
```

## 投影回屏幕后要排除哪些点

有了方向和基底，接着就是把每个测试点投影回屏幕，和那张深度图比对。示例的裁剪深度范围为 $0\le z_{clip}\le w_{clip}$，UV 原点在左上。位置纹理 `PositionTexture` 的 XYZ 保存观察空间位置，W 为有效标记，背景清为 0。点采样能避免在箱子边缘插出一个并不存在的中间深度。若只存设备深度，先按 [[02_GPU与光栅化管线/深度缓冲与位置重建|深度缓冲与位置重建]] 还原观察空间位置。

调用方只对有效表面求值，保证法线有限且非零、`1 <= KernelSize <= 64`、`Radius > 0`、`Bias >= 0`。三个位置分量、半径和偏移量使用同一长度单位。

*观察空间半球采样与深度遮挡率估计（HLSL 片段）*

```hlsl
// @title: SSAO 主循环 | 越屏/裁剪外/背景跳过，遮挡与距离权重相乘后累加
float ComputeSSAO(float2 uv, float3 positionVS, float3 normalVS)
{
    float3x3 tbn = BuildRandomTBN(uv, normalVS);
    float occlusion = 0.0;
    for (uint i = 0; i < KernelSize; ++i) {
        float3 sampleVS = positionVS + mul(Kernel[i], tbn) * Radius;
        float4 clip = mul(Projection, float4(sampleVS, 1.0));
        if (clip.w <= 0.0 || clip.z < 0.0 || clip.z > clip.w) continue;
        float2 sampleUV = clip.xy / clip.w * float2(0.5, -0.5) + 0.5;
        if (any(sampleUV < 0.0) || any(sampleUV > 1.0)) continue;
        float4 scene = PositionTexture.SampleLevel(PointSampler, sampleUV, 0);
        if (scene.w < 0.5) continue;
        float range = smoothstep(0.0, 1.0, Radius / max(abs(positionVS.z - scene.z), Radius * 1e-4));
        occlusion += (scene.z >= sampleVS.z + Bias ? 1.0 : 0.0) * range;
    }
    return 1.0 - occlusion / KernelSize;
}
```

`Bias` 太小容易把表面自身算进去，太大又会漏掉紧贴地面的箱底。距离分母下限取 `Radius` 的固定比例。把米换成厘米时，位置、半径和偏移量一起乘 100，距离权重保持不变。

越屏、裁剪范围外和背景样本都跳过，分母仍为总样本数。等价于把未知方向算作无遮挡，所以箱子移到画面边缘时接触处可能偏亮。只除以有效样本数能改变这个偏差，也会让剩下的少量样本对结果影响更大。两种做法都无法补回屏幕外的几何。

固定八个半球样本，让其中四个落在屏幕外。剩下四个中，两点通过遮挡判断且距离权重为 1，另两点没有遮挡。把未知方向按可见处理，结果为 $1-2/8=0.75$。只平均屏幕内的四点，结果为 $1-2/4=0.5$。

还可以给这块区域画一张**有效样本比例**图，每个像素记录能读到有效表面的方向数占总数的比例。[单点参考函数](../examples/revision/post_models.py) `ssao_weight` 只返回遮挡判定乘距离权重。即使返回 0，这个方向也可能读到了有效表面，所以要在投影和背景检查通过时就计数。镜头横移时，若暗带消退的地方恰好从八点降到四点，先看分母选择。若八点都在，再查深度偏移与半径。

## 降噪时怎样保住箱子的轮廓

随机旋转把条带打散成颗粒。若直接对可见性做模糊，箱底的暗色会被带到旁边的亮地面，甚至越过轮廓染到远墙。双边滤波会先检查相邻像素是否可能属于同一表面。

将空间核权重乘以深度权重 $\exp(-|z_s-z_c|/\sigma_z)$ 和法线权重 $\max(N_s\cdot N_c,0)^p$。深度差越大或法线夹角越大，邻居的影响越弱。$\sigma_z$ 与深度同单位，法线在同一空间。下面使用 5×5 等权空间窗口，最后除以有效权重和。

*观察空间深度与法线联合双边滤波（HLSL 片段）*

```hlsl
// @title: 联合双边滤波 | 深度指数核 × 法线幂次核，把暗带限制在同平面上
float BilateralFilterSSAO(
    Texture2D<float> rawAOTex, Texture2D<float4> posVSTex, Texture2D<float3> normalVSTex,
    SamplerState pointClamp, float2 uv, float2 texelSize, float sigmaZ, float normalPower)
{
    float centerAO = rawAOTex.SampleLevel(pointClamp, uv, 0);
    float4 centerPos = posVSTex.SampleLevel(pointClamp, uv, 0);
    if (centerPos.w < 0.5) return 1.0;
    float3 centerN = normalize(normalVSTex.SampleLevel(pointClamp, uv, 0));

    float sumAO = 0.0, sumW = 0.0;
    for (int dy = -2; dy <= 2; ++dy)
        for (int dx = -2; dx <= 2; ++dx) {
            float2 sUV = uv + float2(dx, dy) * texelSize;
            float4 sPos = posVSTex.SampleLevel(pointClamp, sUV, 0);
            if (sPos.w < 0.5) continue;
            float3 sN = normalize(normalVSTex.SampleLevel(pointClamp, sUV, 0));
            float w = exp(-abs(sPos.z - centerPos.z) / max(sigmaZ, 1e-4))
                    * pow(max(dot(sN, centerN), 0.0), normalPower);
            sumAO += rawAOTex.SampleLevel(pointClamp, sUV, 0) * w;
            sumW  += w;
        }
    return (sumW > 1e-5) ? (sumAO / sumW) : centerAO;
}
```

若还要跨帧累积，先用运动向量找到历史位置，再根据深度与法线拒绝已经换成其他表面的样本。否则挪走箱子后，地面会留下一道旧暗影。历史检查见 [[02_GPU与光栅化管线/抗锯齿与时域重建|抗锯齿与时域重建]]。

## 可见性应该乘在哪一项光照上

灰度图算完了，最后一步是把它乘对地方。把手电照向箱底，直射光能否到达由那盏灯的可见性决定。这里估计的环境可见性只调制间接漫反射。若把整张画面乘暗，手电照亮的区域和自发光也会一起变黑。间接镜面遮挡另需考虑反射方向与粗糙度。

当烘焙 AO 与屏幕空间 AO 都表示可见性，且可能描述同一条缝隙时，一种经验做法是取较小值。取 `ssaoVis=0.6`、`bakedAO=0.5`，原始间接漫反射为 2。取较小值后得到 1，两者相乘则只剩 0.6。如果两者遮住的是不同方向，取较小值也会漏算。仅凭两个标量无法还原方向重叠。

*间接漫反射项的 AO 合成（HLSL 片段）*

```hlsl
// @title: AO 只乘间接漫反射 | 直射项与自发光保持原样，两个 AO 取较小值
float3 ComposeIndirectAO(
    float3 directLit, float3 indirectDiff, float3 indirectSpec, float3 emissive,
    float ssaoVis, float bakedAO)
{
    return directLit + indirectDiff * min(ssaoVis, bakedAO) + indirectSpec + emissive;
}
```

## 验证方法

| 测试场景 | 观察哪一步 | 异常时先查什么 |
|---|---|---|
| 只留朝向相机的平面 | 关闭滤波，原始可见性应接近 1 | 观察空间 Z 符号、法线方向和偏移单位 |
| 近处细杆挡住远墙 | 比较滤波前后的轮廓 | 原图有晕先查距离衰减，滤波后才有晕则查双边权重 |
| 箱子从中央移到屏幕边缘 | 比较有效样本数与接触暗带 | 越屏策略、背景标记与单层深度缺失 |
| 移走箱子或切换相机 | 分别显示当前值和时域结果 | 运动重投影、历史拒绝与切镜重置 |
| 单独开关主光 | 查看直接光与间接漫反射分量 | 合成位置与烘焙 AO 是否重复生效 |

[test_post.py](../examples/revision/test_post.py) 可复算负 Z 观察空间的深度比较、距离衰减和单位换算。实际噪声还取决于采样分布和深度精度。

## 相关主题与参考资料

**试一试**　镜头一转，墙角的遮蔽突然消失，为什么增加屏幕内的采样数也补不回来？

> [!question]- 展开看推理
> 遮挡物可能已经离开屏幕。屏幕深度没有记录它，增加采样只能更充分地利用现有数据。

[[00_知识库说明/知识地图#间接光与环境遮蔽|返回专题，选择其他读法]]

## 参考资料

- [LearnOpenGL 的 SSAO 着色器](https://raw.githubusercontent.com/JoeyDeVries/LearnOpenGL/master/src/5.advanced_lighting/9.ssao/9.ssao.fs) 可对照半球采样、深度比较与距离权重。本文额外处理裁剪范围、背景标记与退化基底。
- [Ground-Truth Ambient Occlusion (GTAO)](https://zhuanlan.zhihu.com/p/150178776)：把半球采样换成地平线搜索后的可见角度积分，对照本文的距离衰减与权重设计。
- [SSAO / HBAO / GTAO 对比](https://zhuanlan.zhihu.com/p/519940685)：三类屏幕空间方法的代价与噪点差异。
- [[07_颜色与后处理/后处理链|后处理链]] 说明为什么屏幕空间计算的结果要在光照合并前使用；屏幕外几何与间接光传播见 [[05_光照阴影与GI/动态GI|动态GI]]。
