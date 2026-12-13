# 屏幕空间AO

接触处需要更暗，但深度缓冲只有当前视图最前层。SSAO从这份局部信息采样周围遮挡，再过滤估计值。它能补接触层次，也会在屏幕外和深度断层失去信息，不能当作完整GI。

## Screen-space Ambient Occlusion

SSAO 从深度和法线估计当前点周围是否被几何遮挡。它只看屏幕可见表面，因此存在：

- 屏幕边缘缺失；
- 深度不连续 Halo；
- 远处物体在屏幕邻域造成错误遮挡；
- 噪声和时域拖影。

AO 应主要影响间接光。直接把它乘到所有光照会让有主光的区域也被错误压黑。

HBAO/GTAO 等方法改进方向包括 Horizon Search、法线余弦权重、距离衰减和更接近参考积分的近似。

### SSAO 的采样数据流

最小 SSAO 通常在观察空间工作。每个像素读取位置和法线，先用一张小 Noise Texture 随机旋转切线基底再采样半球 Kernel。以下 HLSL 机制片段采用观察空间相机前方为负 Z、UV 原点在左上约定，输入单位法线 `normalVS` 与屏幕 `uv`，输出正交切线基 `float3x3`（并在随机向量退化平行于法线时回退到稳定参考轴）：

```hlsl
// @title: 基于噪声与法线构造稳定的切线空间基底 TBN | HLSL 机制片段
float3x3 BuildRandomTBN(float2 uv, float3 normalVS)
{
    float3 N = normalize(normalVS);
    float3 randomDir = NoiseTexture.SampleLevel(NoiseSampler, uv * NoiseScale, 0).xyz * 2.0 - 1.0;
    float3 T = randomDir - N * dot(randomDir, N);
    if (dot(T, T) < 1e-6) {
        float3 axis = abs(N.z) < 0.9 ? float3(0, 0, 1) : float3(0, 1, 0);
        T = cross(axis, N); // 随机向量平行法线时切换非共线参考轴
    }
    T = normalize(T);
    return float3x3(T, cross(N, T), N);
}
```

构造好正交基底后，再把切线空间半球样本投影回屏幕，与深度缓冲中的表面比较。以下 HLSL 机制函数输入屏幕 `uv`、观察空间位置 `positionVS`（相机前方负 Z，单位与 `Radius`/`Bias` 一致）及单位法线 `normalVS`，读取线性浮点 `PositionTexture`（XYZ 为观察位置，W 为有效几何标记，背景清为 0）输出 `[0, 1]` 环境可见性：

```hlsl
// @title: 观察空间半球采样与深度遮挡率估计 | HLSL 机制片段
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
        if (scene.w < 0.5) continue; // 背景像素不参与遮挡计数
        float range = smoothstep(0.0, 1.0, Radius / max(abs(positionVS.z - scene.z), Radius * 1e-4));
        occlusion += (scene.z >= sampleVS.z + Bias ? 1.0 : 0.0) * range;
    }
    return 1.0 - occlusion / KernelSize;
}
```

上述实现采用观察空间相机前方为负Z、投影裁剪深度为0到w、纹理UV原点在左上约定。`NoiseTexture` 保存映射到0—1的随机方向，用重复点采样；位置纹理用点采样。

宿主保证 `1<=KernelSize<=64`、`Radius>0`、`Bias>=0`、有限非零法线和局部单位半球内样本，即Kernel的Z非负、长度不超过1。实际管线也可从深度重建位置，比较关系须随空间约定同步。

Kernel 样本靠近原点时更密，能保留接触阴影；Noise Texture 只负责旋转采样方向，后续需要空间或时域滤波消除噪声。Radius与Bias使用观察空间长度。距离分母的数值下限取Radius的固定比例，因此换长度单位时位置、Radius与Bias共同缩放，权重保持不变。

以下 C++ 参考实现在主机端生成切线空间单位半球内的近密远疏采样核 `Kernel`，满足前述着色器对样本朝向与半径范围的输入契约：

```cpp
// @title: 生成切线空间近密远疏单位半球采样核 | C++ 最小参考实现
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
        // 二次插值将更多样本集中在原点附近，增强接触阴影细节
        float scale = 0.1f + 0.9f * (t * t);
        float inv = scale / len;
        kernel.push_back({dir.x * inv, dir.y * inv, dir.z * inv});
    }
    return kernel;
}
```

相机前方Z为负时，`scene.z`越大表示越靠近相机；所以 `scene.z>=sampleVS.z+Bias` 表示真实表面在样本前方，样本可能被遮挡。距离权重抑制与中心深度相差过远的表面，但仍不能恢复屏幕未保存的几何。

SSAO 从逐像素半球采样、深度比较与距离衰减，到双边滤波与间接光合成的完整管线如下，请沿箭头重点追踪背景有效位检查、距离范围衰减以及双边保边滤波的衔接位置：

```mermaid
flowchart LR
    In["观察空间位置 positionVS\n法线 normalVS + 噪声旋转向量"] --> TBN["构建切线空间正交基 TBN\n(平行法线时切换稳定参考轴)"]
    TBN --> Sample["遍历半球 Kernel 样本\n投影至屏幕 UV 并做裁剪检查"]
    Sample --> Depth["点采样观察深度 scene.z\n检查背景有效位 scene.w"]
    Depth --> Cmp["比较 scene.z 与 sampleVS.z + Bias\n乘以距离范围衰减权重 range"]
    Cmp --> Raw["输出原始可见性 1 - occlusion / N"]
    Raw --> Bilat["深度与法线双边空间滤波\n(可选叠加时域重投影与拒绝)"]
    Bilat --> Comp["仅调制间接漫反射项\n保持直接光与自发光独立"]
```
*Fig. 01 · 流程图：SSAO 从观察空间位置与法线构建 TBN、半球深度比较与距离衰减到双边滤波及间接漫反射合成的完整流程。*

本例越屏、背景和裁剪外样本的贡献为零，分母仍是总KernelSize，相当于把缺失方向当作未遮挡，会使屏幕边缘偏亮。改为只除有效样本数会改变这种偏差，也可能放大边界噪声；两种策略都不能凭单层深度得到真实缺失遮挡。

例如中心位置z=-5，某半球样本投影后的z=-4.8，Bias=0.05。深度读取表面z=-4.7时，`-4.7>=-4.8+0.05`成立，该样本贡献遮挡；读取z=-5时不成立。若4个等权方向中仅这一个被挡，且距离权重为1，最终可见值为0.75。改成z=-1的前景虽然仍满足比较，但与中心相差4米，半径0.5米时距离权重会大幅衰减，避免把很远的前景当局部凹陷。

平面正上方的样本正常位于平面之前，读取平面z=-5不应遮挡它；若测试平面仍整片发黑，应优先排查观察空间符号、基底法线和Bias单位，调高模糊强度只会掩盖错误源。

## 边界过滤与合成

下表整理了屏幕空间 AO 常见伪影的根因、定位方式与对应工程约束：

| 常见伪影现象 | 根本原因 | 诊断定位方式 | 工程修复与约束 |
|---|---|---|---|
| 平坦测试面整片发黑 | 观察空间 Z 轴方向反转、法线空间不一致或 Bias 单位错配 | 关闭模糊查看原始 AO，核对右手负 Z 比较符号与 Bias 尺度 | 统一观察空间符号约定，按观察长度单位配置 Radius 与 Bias |
| 远近物体边界黑晕（Halo） | 前景表面在屏幕邻域落入采样半径，错误遮挡远处背景 | 放大深度断层轮廓，可视化距离衰减权重 `range` | 使用 `Radius / abs(z_center - z_scene)` 平滑截断远景样本 |
| 屏幕四周边缘偏亮 | 越屏与裁剪外样本按未遮挡计入，分母维持总 `KernelSize` | 对比屏幕中心与四周拐角处的接触阴影强度 | 接受单层屏幕深度缺失边界，必要时配合世界空间或烘焙 AO |
| 颗粒噪点或跨边渗黑 | 随机旋转将条带转为高频噪点，普通模糊跨越深度与法线边界 | 切换滤波前后视图，检查物体边缘是否向背景漏黑 | 使用深度权重 $\exp(-\Delta z/\sigma_z)$ 与法线权重双边滤波 |
| 主光亮区异常压暗 | 将 AO 标量直接乘到总光照、直接光或重复乘烘焙 AO | 拆通道核对直接光、间接漫反射与镜面项贡献 | 仅调制间接漫反射项，避免与烘焙 AO 重复相乘 |

随机旋转把条带变成噪声，普通模糊又会把前景AO带到背景。双边过滤可将空间核乘以 $\exp(-|z_s-z_c|/\sigma_z)$ 与 $\max(N_s\cdot N_c,0)^p$，再按有效权重和归一化。深度与 $\sigma_z$ 单位一致，法线必须处于同一空间；权重和为零时保留中心。时域累积还需运动重投影、深度和法线拒绝，详见 [[02_GPU与光栅化管线/抗锯齿与时域重建]]。

输出的1代表环境可见、0代表遮蔽。合成时先定位间接漫反射项，避免重复乘烘焙AO或把直接光和自发光同时压黑；间接镜面遮挡需要考虑反射方向和粗糙度，不能默认等同此标量。

以下 HLSL 机制片段以观察空间线性深度（与 `sigmaZ` 同长度单位）、同空间单位法线及原始 SSAO 纹理为输入，输出跨深度法线边界保边滤波后的环境可见性标量：

```hlsl
// @title: 观察空间深度与法线联合双边滤波 | HLSL 机制片段
float BilateralFilterSSAO(
    Texture2D<float> rawAOTex, Texture2D<float4> posVSTex, Texture2D<float3> normalVSTex,
    SamplerState pointClamp, float2 uv, float2 texelSize, float sigmaZ, float normalPower)
{
    float centerAO = rawAOTex.SampleLevel(pointClamp, uv, 0);
    float4 centerPos = posVSTex.SampleLevel(pointClamp, uv, 0);
    if (centerPos.w < 0.5) return 1.0; // 背景像素直接返回全可见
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

滤波得到的 `ssaoVis` 与烘焙 `bakedAO` 均作用于间接漫反射项，通过取较小值避免重复压暗，同时保持直接光、间接镜面反射与自发光项独立（输入各项为线性 HDR 辐亮度）：

```hlsl
// @title: 间接漫反射项的 AO 合成 | HLSL 机制片段
float3 ComposeIndirectAO(
    float3 directLit, float3 indirectDiff, float3 indirectSpec, float3 emissive,
    float ssaoVis, float bakedAO)
{
    // 仅调制间接漫反射项，取二者最小值避免重复相乘导致过黑
    return directLit + indirectDiff * min(ssaoVis, bakedAO) + indirectSpec + emissive;
}
```

## 验证方法

显示原AO、滤波结果与半径，测试平面应基本无自遮挡。屏幕边缘、薄墙与远近深度断层分别检查；采样点出屏或在相机后时拒绝，随机向量平行法线时用稳定基底。AO合成明确作用于间接项。

[test_post.py](../examples/revision/test_post.py) 检查右手观察空间比较方向、距离衰减和全部长度同比缩放的权重不变性，正文函数通过DXC编译。深度采集、GPU噪声与过滤画面尚未运行。

## 相关主题

- [[02_GPU与光栅化管线/深度缓冲与位置重建]]
- [[05_光照阴影与GI/动态GI]]
- [[07_颜色与后处理/Tone Mapping]]
- [[07_颜色与后处理/Bloom]]
- [[07_颜色与后处理/景深与运动模糊]]

## 参考资料

- [LearnOpenGL 作者示例：9.ssao.fs](https://raw.githubusercontent.com/JoeyDeVries/LearnOpenGL/master/src/5.advanced_lighting/9.ssao/9.ssao.fs)，半球样本、观察空间比较和距离权重；本文另显式处理裁剪、纹理原点和退化基底。
- [[02_GPU与光栅化管线/深度缓冲与位置重建]]：深度资源与空间恢复的主归属。
