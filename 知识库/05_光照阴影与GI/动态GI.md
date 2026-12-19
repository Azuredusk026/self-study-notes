# 动态GI

*[[00_知识库说明/知识地图#间接光与环境遮蔽|间接光与环境遮蔽专题]]　·　入门读 [[05_光照阴影与GI/GI方案选择|全局光照方案选择]]*

打开走廊尽头的门，隔壁屋的灯把地板照亮了。转过身，门离开画面，地上的反光为什么也消失了？关上门后，墙角为什么还亮了几帧？前一个问题暴露的是**场景表示**的局限：屏幕空间只有相机看见的那一层深度，一旦遮挡物出了画面，追踪就失去了数据来源。后一个问题暴露的是**时间滞后**：探针是分批更新的，新结果还要和历史混合。

**动态 GI**（Dynamic Global Illumination）要处理的正是这两类失效。全文按统一的追踪模型展开：从着色点出发、沿一条方向走若干步，直到命中某个表面，再取那里的辐亮度作为一次间接贡献。射线、步长、命中距离都使用世界空间的米为单位，辐亮度是线性 HDR 数值，命中后累加时按前到后的透射率 $T$ 逐级加权。

沿着「射线怎么走 → 命中后读什么 → 读到的数据怎么复用」这条线，会依次遇到四个具体问题：

1. **屏幕空间追踪为什么一出画就失效**：单层深度没保存实体厚度，穿越判定只能给候选区间，离屏后算法直接没有数据。
2. **薄门板为什么挡不住光**：体素粗层把薄板平均成接近零的不透明度，缩短步长也只是反复读到同一份低不透明度。
3. **距离场步长凭什么可以跳这么大**：精确欧氏距离保证沿单位方向走 $d$ 不会越过最近表面，近似距离就未必。
4. **探针插值出来的光为什么偏亮**：距离矩只保留一二阶统计量，卢比权重 $\sigma^2/(\sigma^2+(r-\mu)^2)$ 在双峰分布下会系统性高估可见比例。

## 屏幕空间追踪

SSGI可把着色点P附近的偏移起点与半球方向D组成射线`P+tD`，把各步投影到屏幕，再与该UV处的表面深度比较。射线从可见深度前方穿到后方时，需要在两个步长之间细化，并用厚度容差判断是否接受命中；单层深度并没有保存实体厚度。命中后读取该表面已有的线性光照作为一次间接贡献，按方向采样密度及余弦加权。输入若已经含本次要计算的间接项，反复反馈会重复传播能量，应明确读取哪一轮照明。

例如沿相机负Z观察空间追踪，两个相邻步的z为-4和-6，查询到同一表面z=-5，说明发生深度穿越；这只能给候选区间，不能证明射线穿过的是该表面的真实三维实体。射线离屏后，算法失去查询数据，需使用其他场景表示或环境回退。把离屏当黑会丢能量，把任何穿越都当命中又会漏光，错误都能从输入信息不足解释。

下例只判断当前采样点是否落在可见表面后方的薄层内。上例若厚度容差为 0.2，从深度 4 一步走到 6 就会跳过深度 5 到 5.2 之间的区域。要找回这次命中，可以保留上一步的深度差，在差值变号后缩小步长复查。离屏和未命中都返回 `false`，调用端可以继续查询世界空间数据。

*观察空间 SSGI 线性步进与厚度容差命中判定（HLSL 片段）*

```hlsl
// @title: 屏幕空间射线步进 | 深度穿越 + 厚度容差双重条件才算命中
bool TraceScreenSpaceRay(
    float3 originVS, float3 dirVS, float stepSize, float thickness, uint maxSteps,
    float4x4 projMatrix, Texture2D<float> linearDepthTex, SamplerState pointClamp, out float2 hitUV)
{
    hitUV = 0.0;
    float3 posVS = originVS;
    for (uint i = 1; i <= maxSteps; ++i) {
        posVS += dirVS * stepSize;
        float4 clip = mul(projMatrix, float4(posVS, 1.0));
        if (clip.w <= 1e-5) return false;
        float2 uv = clip.xy / clip.w * float2(0.5, -0.5) + 0.5;
        if (any(uv < 0.0) || any(uv > 1.0))
            return false; // 离屏：由调用端切至世界空间缓存或环境回退

        float rayDepth = -posVS.z;
        float sceneDepth = linearDepthTex.SampleLevel(pointClamp, uv, 0).r;
        float delta = rayDepth - sceneDepth;
        if (delta > 0.0 && delta < thickness) {
            hitUV = uv;
            return true;
        }
    }
    return false;
}
```

## 体素锥追踪

屏幕空间失效之后，第一替代方向是把场景整体体素化，让射线在世界空间里有东西可查。体素锥追踪先保存体素化表面的辐亮度与不透明度，再按更大的覆盖尺度预过滤。距离起点t处、半角theta的锥直径约为`2t tan(theta)`；基础体素边长s时，用`log2(diameter/s)`估计查询层级，并限制到可用范围。沿锥前到后累积`C += T*alpha*color`、`T *= 1-alpha`，不透明度逐步减少后方贡献。两个样本分别为红色alpha=0.5、蓝色alpha=1时，结果是半份红加半份蓝，剩余T=0。

关上门还漏光，沿锥多采几次有用吗？先看锥在门板处读的是哪一级体素。薄门板在粗体素里只占很小一部分，平均后的不透明度接近零。缩短步长只会反复读到这份低不透明度。

加密网格能让体素更好地覆盖薄门板。按方向保存遮挡信息，还能区分沿门板掠过和穿过门板的光线。层级过滤的推导见 [Crassin 等的论文](https://research.nvidia.com/sites/default/files/pubs/2011-09_Interactive-Indirect-Illumination/GIVoxels-pg2011-authors.pdf)。

下例的 `sampleVal.rgb` 存未经 Alpha 预乘的线性辐亮度，`sampleVal.a` 存不透明度。累加时已乘一次 Alpha。若体素纹理存的是预乘颜色，累加式应改成 `transmittance * sampleVal.rgb`，否则半透明体素会过暗。

*各向同性体素锥层级步进与前到后透射率累积（HLSL 片段）*

```hlsl
// @title: 体素锥追踪 | log2(直径/体素) 选层级，前到后累积透射率
float4 TraceVoxelCone(
    float3 originWS, float3 dirWS, float tanHalfAngle, float voxelSize, float maxDist,
    float3 volumeMinWS, float3 volumeInvExtent, float maxMip,
    Texture3D<float4> voxelRadianceTex, SamplerState trilinearClamp)
{
    float3 accumColor = 0.0;
    float transmittance = 1.0;
    float dist = voxelSize * 1.5; // 避开着色点自身体素自遮挡
    while (dist < maxDist && transmittance > 0.02) {
        float diameter = max(2.0 * dist * tanHalfAngle, voxelSize);
        float mip = clamp(log2(diameter / voxelSize), 0.0, maxMip);
        float3 uvw = (originWS + dirWS * dist - volumeMinWS) * volumeInvExtent;
        if (any(uvw < 0.0) || any(uvw > 1.0)) break;

        float4 sampleVal = voxelRadianceTex.SampleLevel(trilinearClamp, uvw, mip);
        accumColor += transmittance * sampleVal.a * sampleVal.rgb;
        transmittance *= (1.0 - saturate(sampleVal.a));
        dist += diameter * 0.5;
    }
    return float4(accumColor, 1.0 - transmittance);
}
```

## 距离场追踪

体素网格的代价是内存随分辨率立方增长，于是有了另一条路线：只存一张到最近表面的距离标量场。**距离场追踪**改为读取世界空间场`d(X)`。若它是到最近表面的精确欧氏距离，沿单位方向前进d不会跨过最近表面；设当前位置离平面x=3有距离2、射线沿+X，就可从x=1一步走到3。离散插值SDF、非均匀缩放或近似距离可能高估安全步长，需使用保守距离、步长缩放和最大迭代数。仅有SDF还不能返回材质辐亮度，命中后需要表面数据或光照缓存。距离场改变的是相交求值表示，命中后仍需执行表面照明积分。

下面沿单位方向做球面追踪。`stepScale` 缩短每一步，给距离估计误差留出余量。命中后用 `hitDist` 还原位置，再查该处的表面光照。

*带保守步长缩放的世界空间全局 SDF 球面追踪（HLSL 示例）*

```hlsl
// @title: 全局 SDF 球面追踪 | 每步前进 d*stepScale，用 hitEpsilon 判定表面命中
bool TraceGlobalSDF(
    float3 originWS, float3 dirWS, float maxDist, float hitEpsilon, float stepScale, uint maxSteps,
    float3 sdfMinWS, float3 sdfInvExtent, Texture3D<float> globalSdfTex,
    SamplerState trilinearClamp, out float hitDist)
{
    hitDist = maxDist;
    float t = hitEpsilon * 2.0; // 沿方向前移以避开起点表面自相交
    for (uint i = 0; i < maxSteps && t < maxDist; ++i) {
        float3 uvw = (originWS + dirWS * t - sdfMinWS) * sdfInvExtent;
        if (any(uvw < 0.0) || any(uvw > 1.0)) return false;

        float dist = globalSdfTex.SampleLevel(trilinearClamp, uvw, 0).r;
        if (dist <= hitEpsilon) {
            hitDist = t;
            return true;
        }
        t += max(dist * stepScale, hitEpsilon);
    }
    return false;
}
```

## 动态探针更新

每个像素都重新追踪大量方向，成本很高。DDGI 在空间中布置探针，分批发射射线，把辐照度和命中距离留给附近的像素共用。射线可以查询三角形加速结构，也可以沿距离场步进。

大世界可以让网格随相机滚动，或用多级 Clipmap 覆盖不同尺度。已有位置能沿用上次估计，新进入的区域则要丢掉旧位置的记录。若相机刚穿过门，复用的槽位还带着上一间屋的光，暗处就会短暂发亮。

Screen Probe 把探针布置在屏幕或重建表面附近，能把计算集中到当前可见区域，并利用屏幕深度、法线和运动信息。它仍需要世界空间追踪或缓存补足屏幕外、遮挡后和反射方向缺失的信息。

### 距离可见性与时间更新

同一探针有两类历史数据。辐照度告诉我们附近有多少光，距离统计帮助判断探针和着色点之间有没有墙。探针换位置时，两份数据都要一起重置。

```mermaid
flowchart LR
    Batch["按预算选取待更新探针批次\n(记录代次与世界坐标)"] --> Trace["向场景发射探针射线\n(硬件 RT / SDF / 屏幕回退)"]
    Trace --> Acc["累积入射辐照度与距离矩\n(均值 mu 与二阶矩 m2)"]
    Acc --> Valid{"历史探针状态有效"}
    Valid -->|"有效"| Blend["按历史权重 h 混合新旧缓存\nEt = h*E(t-1) + (1-h)*Ehat"]
    Valid -->|"失效或槽位复用"| Reset["直接写入本轮新估计\n丢弃旧槽位历史"]
    Blend --> Pub["同步并发布探针图集"]
    Reset --> Pub
    Pub --> Query["着色点 8 角三线性插值\n乘以切比雪夫可见性与有效权重"]
```
*更新探针与查询探针发生在不同阶段。墙刚被移走时，旧光照还会影响画面多久，取决于历史数据怎样更新。*

以规则探针DDGI为例，射线记录入射辐射亮度与首次命中距离。辐照度图按余弦权重累积光照；另一份方向图保存距离均值 $\mu=E[d]$ 与**二阶矩** $m_2=E[d^2]$。命中距离用世界长度单位，未命中射线按预设最大追踪距离编码，不能与辐照度混用格式。

着色点到探针的距离为 $r$，沿该方向读取距离矩。简化的可见性权重为

$$
\sigma^2=\max(m_2-\mu^2,0),\qquad
v(r)=\begin{cases}1&r\le\mu\\
\dfrac{\sigma^2}{\sigma^2+(r-\mu)^2}&r>\mu.
\end{cases}
$$

这个权重取自单侧概率上界，可能高估可见比例。假设同一方向附近的射线一半在距离 2 处撞墙，一半走到距离 6 才停止，则 $\mu=4,\sigma^2=4$。距离 5 处实际只有一半射线可达，公式却给出 $4/(4+1)=0.8$。这就是薄墙后仍然偏亮的一种原因。法线权重、查询偏移和压低小权重都能减轻漏光，但前两阶矩无法还原完整的距离分布。

还可以造两组距离矩完全相同的射线。让第一组十条射线中五条走 2 米，五条走 6 米。第二组八条走 3 米，两条走 8 米。两组的平均距离都是 4 米，平方的平均值都是 20 平方米。站在 5 米处，第一组有五条射线能到，第二组只剩两条。

把两组数据送进 `moment_visibility`，`second-mean*mean` 都得到方差 4，返回的权重也同为 0.8。把每条射线复制十份，这个差距依然存在。若门内和门外的命中混在同一个方向纹素里，可以把方向纹素细分，让穿门的射线和撞墙的射线分开积累，再看漏光有没有减轻。

空间插值时，将 [[05_光照阴影与GI/Light Probe|Light Probe]] 的八角权重与可见性、有效标记相乘，最后除以有效权重和。探针在物体内部时，可由背面命中比例分类或重定位；没有有效探针时采用明示的环境回退。

对于一批新估计 $\widehat E_t$，时间更新为 $E_t=hE_{t-1}+(1-h)\widehat E_t$，$h\in[0,1)$ 是历史权重。若光照突然从0变1，经过 $k$ 次实际更新后结果是 $1-h^k$。例如 $h=0.9$ 时，10次更新只到约0.651；每四帧才更新一次的探针要经过40帧才达到这一程度。更新频率与时间滤波共同决定响应延迟。

把空间和时间分开处理。第一个函数根据距离矩计算探针对当前表面点的可见性，第二个函数只在历史仍有效时混合新旧辐照度。

*DDGI 距离矩切比雪夫可见性权重与时间滞后混合（HLSL 示例）*

```hlsl
// @title: 切比雪夫可见性 + 历史混合 | 距离矩算单侧上界，失效历史直接采用新值
float ComputeChebyshevVisibility(float distToProbe, float2 depthMoments)
{
    float mean = depthMoments.x;
    float meanSq = depthMoments.y;
    if (distToProbe <= mean)
        return 1.0;

    float variance = max(meanSq - mean * mean, 0.0);
    float delta = distToProbe - mean;
    return variance / max(variance + delta * delta, 1e-6);
}

float3 BlendProbeIrradiance(
    float3 prevIrradiance,
    float3 currIrradiance,
    float hysteresis,
    bool historyValid)
{
    if (!historyValid)
        return currIrradiance;
    return lerp(currIrradiance, prevIrradiance, saturate(hysteresis));
}
```

把探针的空间位置和更新代次一起保存，便能判断本帧是否还可以沿用历史光照。以下伪代码把射线预算分给需要刷新的探针。

*分批更新探针，判断能否沿用上一帧的结果（伪代码）*

```text
为本批次选择探针，保留更新代次与世界位置
追踪新射线，分别累积辐照度、距离和距离平方
根据背面命中、有效射线数和位置变化判定历史是否有效
有效历史：按 h 混合新旧辐照度和距离矩
无效历史：直接初始化新估计，不继承原网格槽位的数据
完成纹理写入及依赖同步后，发布本批次供着色读取
```

[距离矩与历史混合算例](../examples/revision/gi_models.py)可用来比较不同更新间隔下的响应。相机瞬移后，优先更新新进入视野且历史已失效的探针，可以缩短等待第一份有效光照的时间。

## Lumen的场景表示与回退

可以沿一条间接光射线理解多份表示的分工。屏幕追踪先利用当前深度补充可见细节；射线离开屏幕或无法由屏幕数据确认命中时，使用配置的世界空间追踪表示继续查询。软件路径可依靠Mesh SDF与Global Distance Field，硬件路径可追踪三角形。得到命中位置以后，还需要表面材质与照明信息，Surface Cache为部分查询提供可复用表示，Final Gather再把多方向贡献组织到着色结果。

追踪与命中照明因此是两个可分别失效的环节。屏幕上能看到的小物体可能由第一条路径补足；离屏以后若世界表示没有对应细节，结果可能变化。世界追踪确定命中后，该表面仍可能尚未被 Surface Cache 覆盖；缓存缺失、更新迟滞和选择不同命中照明策略，会产生另一类差异。动态门打开时，遮挡变化与缓存照明更新的时间还可能不同，需分别查看表示、命中与历史年龄。

这里按 Unreal Engine 5.6 的 Lumen 技术说明讨论各类数据的用途。具体射线会走哪条路径，还取决于屏幕追踪开关、软硬件追踪方式和命中照明模式。

## 方案适用条件

| 需求 | 更常见方向 |
|---|---|
| 静态场景、低端平台 | Lightmap + Probe |
| 小范围动态间接光 | SSGI、局部 Probe 更新 |
| 大场景动态 GI | Clipmap、Distance Field、Probe、硬件 RT 的组合 |
| 高质量反射 | Reflection Probe + SSR + RT 回退组合 |

## 验证方法

固定曝光，开着门只转相机。如果门刚离屏，地板上的反光就消失，查看世界空间数据里有没有门和受光表面。接着固定相机，只关门。若射线仍能穿过门板，先看几何更新。若射线已经被挡住，墙角却缓慢变暗，记录探针上次更新的时间和历史权重。

最后让相机瞬移到另一间房。新位置如果先闪过旧房间的颜色，再逐渐恢复，查看滚动网格复用时清除了哪些数据。[数值算例](../examples/revision/test_gi.py)可对照距离矩上界、十次更新后的亮度和历史重置。

## 相关主题

**试一试**　灯已经关闭，为什么墙上的反光还会停留几帧？

> [!question]- 展开看推理
> 探针可能分批更新，新结果又与历史混合。分别检查受影响的探针何时刷新以及旧照明的权重。

[[00_知识库说明/知识地图#间接光与环境遮蔽|返回专题，选择其他读法]]

- [[12_光线追踪/光追降噪|光追降噪]]
- [[05_光照阴影与GI/Light Probe|Light Probe]]
- [[05_光照阴影与GI/Lightmap|Lightmap]]
- [[05_光照阴影与GI/Reflection Probe|Reflection Probe]]

## 参考资料

- [Epic：Lumen Technical Details，Unreal 5.6](https://dev.epicgames.com/documentation/en-us/unreal-engine/lumen-technical-details-in-unreal-engine?application_version=5.6)，场景表示、Surface Cache与追踪路径。
- [NVIDIA RTXGI：Irradiance.hlsl](https://raw.githubusercontent.com/NVIDIAGameWorks/RTXGI-DDGI/main/rtxgi-sdk/shaders/ddgi/Irradiance.hlsl)，距离矩与查询权重；本页展示简化数学模型。
- [Majercik 等：DDGI](https://morgan3d.github.io/articles/2019-04-01-ddgi/)，探针成本、时间滞后和薄墙限制。
- 知乎专栏，《[Unity URP 实现屏幕空间反射（SSR）](https://zhuanlan.zhihu.com/p/650035462)》：屏幕空间追踪的步进、深度穿越与离屏回退工程细节，与本文 SSGI 一路同源。
