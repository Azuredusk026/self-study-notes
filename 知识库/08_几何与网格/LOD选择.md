# LOD选择

*[[00_知识库说明/知识地图#网格与远景细节|网格与远景细节专题]]　·　入门读 [[08_几何与网格/网格数据与GPU访问|网格数据与 GPU 访问]]*

城市里成百上千栋楼、路灯、行道树同时进入视野，全部按最高精度画是不可能的：几何、材质、骨骼动画、阴影每一项预算都会被撑破。**细节层级**（LOD）就是这套预算的分配器——把每份资产按屏幕贡献分成若干精度，让远处的物体自动降到便宜的版本。难的是"什么时候切"：切早了画面跳变，切晚了白花钱。一座 20 m 高的楼和一根 2 m 高的路灯离镜头一样远。灯杆已经细到几个像素，楼顶缺一截仍然看得出来。选择**细节层级**（LOD）时先估算能看见多大的误差，再决定何时切换、切到哪份已加载的模型。

先把比较前提写清：所有距离、误差以米计，视口高度以像素计，垂直视场角 `θ` 以弧度计；屏幕占比与分辨率的换算只用输出高度 `H`；指数计算口径统一为引擎惯用的"包围体近似屏幕高度占比 `screenFraction`"。顺着从"该切到哪一级"到"资源还没到怎么办"这条主线，会依次出现五个问题：

1. **同样是 10 m 外的两个物体，为什么楼比灯更晚降级**：只看世界距离会同时忽略物体尺寸和 FOV。
2. **简化误差 0.04 m 时，多远才能换低模**：把米制误差投影成屏幕像素误差，反推切换距离。
3. **镜头在阈值附近来回挪，模型一秒跳十次**：硬切换只画一级，靠滞回给进入和退出设不同阈值。
4. **切换时轮廓突然对不上、两层叠在一起发亮**：交叉淡化要两层共用同一份屏幕噪声。
5. **细模型迟到一帧，之后长期低一级显示**：把"希望画的层级"和"实际画的层级"分开存。

## 以屏幕占比决定 LOD

### 透视投影高度占比与像素误差

只按世界距离切换会忽略物体大小和FOV。屏幕比例本身不随分辨率改变；换算成像素误差时才需要输出尺寸。引擎通常根据包围体投影到屏幕的比例选择 LOD。大物体在相同距离下会比小物体更晚降级。

透视投影下，物体的近似屏幕高度与下面的比例相关：

$$
s \approx \frac{h}{2z\tan(\theta/2)}
$$

h是近似平行于屏幕竖轴的世界高度，z是正的视空间轴向深度，二者同单位；θ为垂直FOV。物体深度跨度相对z很小时可用这个近似。高度2米、z=10米、FOV=90度时，屏幕比例为0.1；1080像素高的输出约占108像素。离轴物体不能直接用到相机的欧氏距离替换z。

若离线简化误差上界为e米，可估计屏幕误差 `e_px ≈ e*H/(2*z*tan(θ/2))`，H为输出像素高度。它把物体尺寸进一步转成该级损失是否可见。包围体跨越近平面、巨大深度跨度或相机进入物体时，应使用保守投影或强制细节层。

先用相机单位前向向量求球心的轴向深度 `axialZ`。相机进入球内，或球体穿过近平面时，跳过近似投影，保留高细节。

*定义 LOD 投影指标并判定近平面强制高模条件（C++ 示例）*

```cpp
// @title: LOD 投影指标 | 相机进球或跨近平面时强制最高细节
struct LodProjectionMetrics
{
    float screenFraction;   // 包围体近似屏幕高度占比
    float errorPixels;      // 离线几何误差对应的屏幕像素误差
    bool  forceHighestLod;  // 相机位于包围球内或跨越近平面时置位
};

bool ComputeAxialDepthOrForceHighLod(
    const float centerWS[3], float radiusMeters,
    const float camPosWS[3], const float camForwardWS[3],
    float nearPlaneMeters, float& outAxialZ)
{
    float dx = centerWS[0] - camPosWS[0], dy = centerWS[1] - camPosWS[1], dz = centerWS[2] - camPosWS[2];
    outAxialZ = dx * camForwardWS[0] + dy * camForwardWS[1] + dz * camForwardWS[2];
    float distSq = dx * dx + dy * dy + dz * dz;
    return distSq <= radiusMeters * radiusMeters || (outAxialZ - radiusMeters) <= nearPlaneMeters;
}
```

以球直径估计物体高度。`fovYRad` 用弧度，`meshErrorMeters` 与深度都用米。这里用球心深度，近距离大物体的最近表面可能比估计值大得多。

*按视空间轴向深度计算屏幕占比与像素简化误差（C++ 示例）*

```cpp
// @title: 屏幕占比与像素误差 | 两式共用同一分母，便于反推切换距离
LodProjectionMetrics EvaluateLodScreenMetrics(
    const float centerWS[3], float radiusMeters, float meshErrorMeters,
    const float camPosWS[3], const float camForwardWS[3],
    float fovYRad, float nearPlaneMeters, float viewportHeightPx)
{
    float axialZ = 0.0f;
    if (ComputeAxialDepthOrForceHighLod(centerWS, radiusMeters, camPosWS, camForwardWS, nearPlaneMeters, axialZ))
        return { 1.0f, viewportHeightPx, true };
    float denom = 2.0f * axialZ * std::tan(0.5f * fovYRad);
    float invDenom = 1.0f / std::max(denom, 1e-5f);
    return { (2.0f * radiusMeters) * invDenom, meshErrorMeters * viewportHeightPx * invDenom, false };
}
```

### 从允许的像素误差反推切换距离

取垂直视场角 90°、视口高 1080 px。简化后屋檐偏移 4 cm，假设偏移平行屏幕，在 10 m 深处约占 `0.04×540/10=2.16 px`。若允许 1 px，约到 21.6 m 才能换低模。视口改为 2160 px 后，1 px 对应的切换距离变成 43.2 m，按画面高度比例选级则不会改变。

误差可以从高低模间的表面距离估算。[[08_几何与网格/网格数据与GPU访问|网格数据与GPU访问]] 中边折叠的平面平方误差会随邻面数量和权重变化，不能直接填进以米为单位的参数。

## 降一级可以省掉哪些工作

距离算清楚了，还要知道"降级"具体能省什么。LOD 不只是减面，它是一揽子预算调整。

LOD 策略同时覆盖几何、材质、动画与着色多项预算：

- 减少轮廓影响较小的边和内部结构；
- 降低圆柱段数、枝干分段和小装饰数量；
- 合并材质或取消局部 Detail Pass；
- 降低骨骼数、动画更新频率和 Blendshape；
- 切换较便宜的 Shader、阴影或透明策略；
- 在远处换成 Impostor/Billboard，最后完全剔除。

植被远景应优先保留主干和树冠轮廓。可按枝干层级裁减末级小枝，再与整体简化比较轮廓和时域稳定性；随机删面容易引入不规则闪烁，时域稳定性较差。裁叶后可略微放大保留叶簇，补偿视觉密度。

## 镜头在阈值附近来回移动怎么办

知道该降哪些工作了，剩下的就是"什么时候真的切"。最朴素的实现是一过阈值立刻换模型，问题是镜头会在阈值附近来回。

硬切换只画一级。镜头靠近时若屋檐突然跳了一下，需要处理两级的轮廓差。

交叉淡化（Cross Fade）在过渡区同时绘制两级，以抖动裁剪或透明度控制贡献。停在过渡区的镜头会持续支付两次绘制的成本。

**滞回**（Hysteresis）给进入和退出设置不同阈值，减少来回切换。它需要记住上次选择。如果目标模型仍在加载，保留可用的旧模型，等资源就绪再开始淡化。

### 互补屏幕噪声与 Dither 裁剪

例如过渡进度t从0到1，旧LOD在每个像素保留`noise>=t`，新LOD保留`noise<t`，两者使用同一份[0,1)噪声。理想对齐位置处，任一像素恰好有一层保留，t=0.25时约四分之一交给新层。若两层使用独立噪声，就可能同时保留或同时丢弃，产生覆盖过亮或孔洞。

两级网格的几何表面存在位置偏差，即使使用互补阈值，真实轮廓的像素覆盖仍可能出现轻微波动。屏幕噪声可能随运动闪烁，时域累积会影响过渡观感；阴影通道还需明确采用哪个进度。过渡期间两层网格都会被提交，像素裁剪仅减少部分片元着色开销，顶点处理与Draw提交成本仍由两级共同承担。

两级都用 `SV_Position.xy` 取同一个 `[0,1)` 随机数。让 `isIncomingLod` 决定保留不等式的哪一侧，尤其要确定等号归谁。

*用统一屏幕梯度噪声执行 LOD 互补 Dither 裁剪（HLSL 片段）*

```hlsl
// @title: 互补 Dither 裁剪 | 新旧两级共用同一噪声，等号归新层
float InterleavedGradientNoise01(float2 pixelPos)
{
    float3 magic = float3(0.06711056, 0.00583715, 52.9829189);
    return frac(magic.z * frac(dot(pixelPos, magic.xy)));
}

void ClipLodDitherCrossFade(float2 pixelPos, float fadeProgress, bool isIncomingLod)
{
    float t = saturate(fadeProgress);
    if (t <= 0.0)
    {
        if (isIncomingLod) clip(-1.0);
        return;
    }
    if (t >= 1.0)
    {
        if (!isIncomingLod) clip(-1.0);
        return;
    }

    float noise = InterleavedGradientNoise01(floor(pixelPos));
    // 旧 LOD 保留 noise >= t，新 LOD 保留 noise < t，避免像素双留或空洞
    float keepMetric = isIncomingLod ? (t - noise) : (noise - t);
    clip(keepMetric - (isIncomingLod ? 1e-6 : 0.0));
}
```

| 切换与过渡方式 | 提交与绘制开销 | 视觉与时域特征 | 核心约束与排查点 |
|---|---|---|---|
| 硬切换 (Hard Switch) | 恒定单层 Draw 与顶点开销 | 切换瞬间易出现轮廓或明暗 Pop | 依赖屏幕误差阈值与滞回抑制边界抖动 |
| Dither Cross Fade | 过渡期双层顶点与 Draw 提交，片元互补裁剪 | 沿用不透明深度路径，过渡依赖屏幕噪声分布 | 两层共用同一 `[0,1)` 噪声，核查 TAA 闪烁与阴影进度 |
| Alpha Cross Fade | 过渡期双层提交，片元全量混合 | 过渡柔和，但在密集植被处会放大 Overdraw | 需独立排序与深度写入策略，严控过渡区间宽度 |
| 远景 Impostor / 剔除 | 压缩顶点预算，转向纹理采样与 Alpha 覆盖 | 远距离维持树冠剪影与集群密度 | 切换点需对齐 Bounds、曝光、法线、阴影与风相位 |

## 几何与材质细节同步

过渡本身平滑了，材质细节如果没跟着降，画面仍会互相打架。

几何变少时，材质细节也应随之预过滤。否则远距离会出现：

- 高频 Normal Map 闪烁；
- Alpha Clip 叶片因 Mipmap 平均后变细或消失；
- 细线、铁丝和小孔时隐时现；
- 纹理仍保持高分辨率，几何省下的成本被带宽抵消。

植被可使用 Alpha-to-Coverage、保 Alpha Coverage 的 Mip 生成或远景专用贴图。阈值补偿需要在不同背景和 MSAA 设置下联合检验，避免仅凭单张静态截图定参。

## LOD预算

阈值不应写成所有资产共用的固定距离。可以先按类别设预算，再由捕获验证：

- Hero Asset 关注轮廓、材质与阴影连续性；
- 重复道具关注 Draw、顶点和实例数据；
- 植被关注 Alpha Overdraw、阴影和风动更新；
- 地形关注纹理采样、Tile 流送和远景几何；
- 移动端还要检查带宽、热降频和内存峰值。

同一 LOD 方案在 1080p 手机、4K PC 和 VR 双眼中产生的屏幕误差不同。最终阈值应纳入平台质量档配置，由引擎按目标设备动态读取，脱离单一 DCC 导出预设的硬编码。

## 带滞回的 LOD 选择

预算配好，最后落到状态机。这里最容易留下"看不见但一直存在"的错误：状态写回了临时结果。

可以分别记录期望层级、当前显示层级和正在加载的层级。前者反复变化时查阈值，只有显示滞后时查流送。

```mermaid
flowchart TD
    In["包围体与相机参数 (h, z, FOV)"] --> Near{"包围体跨近平面\n或相机在内部"}
    Near -->|"是"| Force["保守投影或强制高细节 LOD0"]
    Near -->|"否"| Proj["计算屏幕比例 s 与像素误差 e_px"]
    Proj --> Hyst["滞回比较 (enterLower ± hysteresis)\n逐级步进支持瞬移跨级"]
    Hyst --> Stream{"目标 LOD 资源\n是否已驻留"}
    Stream -->|"未驻留"| Fallback["回退已驻留层并触发流送"]
    Stream -->|"已驻留"| Trans{"过渡策略"}
    Trans -->|"硬切换"| Single["单层提交 (成本稳定)"]
    Trans -->|"Cross Fade"| Dual["双层提交 + 共享噪声互补裁剪"]
    Force --> Out["同步几何、材质 Mip、动画与着色预算"]
    Fallback --> Out
    Single --> Out
    Dual --> Out
```
*图 1 · 从投影大小选级，切换前先确认资源可用。*

### 滞回状态机与跨级步进

把 M 个阈值从大到小排好，对应 M+1 级模型。`currentLod` 取 0 到 M，`screenFraction` 是有限非负值，`hysteresis` 从零起且小于最小阈值。镜头突然拉近时，一次更新可能要跨过多级。

*带滞回阈值与瞬移跨级步进的 LOD 选择（C++ 示例）*

```cpp
// @title: 滞回选择 + 跨级步进 | 两个 while 覆盖双向边界与瞬移
int SelectLod(float screenFraction, int currentLod,
              Span<float> enterLower, float hysteresis)
{
    int lod = currentLod;
    while (lod < enterLower.size()
        && screenFraction < enterLower[lod] - hysteresis) ++lod;
    while (lod > 0
        && screenFraction > enterLower[lod - 1] + hysteresis) --lod;
    return lod;
}
```

例如阈值0.20、滞回0.02，从LOD0下降要低于0.18，从LOD1返回要高于0.22。0.19与0.21都保持当前层。相机瞬移可一次跨越多个阈值，因此函数通过循环连续步进，在单帧内直接落到目标层级。阈值单位必须与screenFraction一致。滞回区间过大，会让对象长时间停留在不合适的 LOD；没有滞回时，相机在阈值附近抖动会造成频繁切换。验证应记录每秒 LOD 切换次数，并用缓慢往返相机检查进入与退出边界。

### 细模型迟到一帧会怎样

把选择出的等级和本帧实际画的等级分开存。以 [select_lod](../examples/revision_06_08/reference.py) 的两个 `while` 为例，阈值取 0.20 和 0.08，滞回取 0.01。镜头从远处突然靠近，物体占高从 0.04 跳到 0.24。第二个循环先越过 0.09，再越过 0.21，一帧内从 2 走到 0。

```text
占高             0.04   0.24   0.20   0.18
希望绘制            2      0      0      1
实际绘制            2      1      0      1
                           ↑      ↑
                        细模缺页  到齐
```

第三帧的 0.20 落在滞回区间内。沿用上次希望绘制的 0，细模型到齐就能显示。若把临时回退的 1 写回选择状态，此时要超过 0.21 才能再选 0。相机停住后，两种写法可能长期相差一级。需要保持选择结果时，给资源查询单独留一个返回值。

```python
wanted = select_lod(fraction, wanted, [0.20, 0.08], 0.01)
drawn = next(level for level in range(wanted, 3) if level in resident)
```

这里假设最粗一级始终驻留，缺失的 `wanted` 另行请求。若允许全部卸载，还要给 `next` 提供缺省值并处理空结果。

## 用一次往返镜头检查切换

固定FOV与分辨率往返经过阈值，记录切换次数、轮廓差和同时绘制两级制成本。远景法线、Alpha覆盖与材质mip同时检查；流送未完成时回退已驻留层。

CPU参考`select_lod`覆盖滞回双向边界与跨多级跳变，见 [reference.py](../examples/revision_06_08/reference.py)，运行 `python -B 知识库/examples/revision_06_08/test_reference.py`。实际切换时还要观察加载延迟和双层绘制的耗时。

---

**试一试**　镜头停在一个物体的阈值附近轻微晃动，画面里轮廓一直闪。先动哪两个参数？

> [!question]- 展开看推理
> 先查是否缺少滞回：给进入和退出设不同阈值，把两者的差当作抖动带宽。若已有滞回仍在闪，再查阈值是否贴得太近、过渡区间是否把两层同时画出，并记录每秒切换次数。

## 相关主题

**按问题选读**　[[08_几何与网格/Tessellation与位移|近处增加真实起伏]] · [[26_GPU驱动与虚拟几何/GPU-Driven Rendering|大量实例和虚拟几何]]　·　[[00_知识库说明/知识地图#网格与远景细节|专题自测]]

- [[08_几何与网格/网格数据与GPU访问|网格数据与GPU访问]]
- [[26_GPU驱动与虚拟几何/Nanite几何选择与流送|Nanite几何选择与流送]]
- [[08_几何与网格/Heightfield地形|高度场地形]]
- [[15_资产与工具管线/程序化资产生成|程序化资产生成]]
- [[08_几何与网格/植被包裹法线|植被包裹法线]]
- [[15_资产与工具管线/WFC|WFC]]

## 参考资料

- [Unity 6.0，LOD Group](https://docs.unity3d.com/6000.0/Documentation/Manual/class-LODGroup.html)：LOD Group selection bar与Transitioning between LOD levels，屏幕高度比例和双层绘制。
- [UE5渲染技术简介：Nanite篇](https://zhuanlan.zhihu.com/p/382687738)：虚拟化几何下的屏幕误差与细节选择，与离散 LOD 对照阅读。
- [Unity实现移动平台超大地形RVT](https://zhuanlan.zhihu.com/p/300731406)：大场景按距离分级加载与阈值配置实践。
- 本文投影比例由透视投影推导，滞回模型由CPU边界例验证；简化误差来源见[[08_几何与网格/网格数据与GPU访问|网格数据与GPU访问]]。
