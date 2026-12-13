# LOD选择

距离一样的树和大楼占屏幕大小不同，按固定距离减面会让两者产生不同误差。LOD先估计屏幕贡献，再选择几何、材质和动画预算；切换稳定性由过渡与滞回处理。

## 以屏幕占比决定 LOD

### 透视投影高度占比与像素误差

只按世界距离切换会忽略物体大小和FOV。屏幕比例本身不随分辨率改变；换算成像素误差时才需要输出尺寸。引擎通常根据包围体投影到屏幕的比例选择 LOD。大物体在相同距离下会比小物体更晚降级。

透视投影下，物体的近似屏幕高度与下面的比例相关：

$$
s \approx \frac{h}{2z\tan(\theta/2)}
$$

h是近似平行于屏幕竖轴的世界高度，z是正的视空间轴向深度，二者同单位；θ为垂直FOV。物体深度跨度相对z很小时可用这个近似。高度2米、z=10米、FOV=90度时，屏幕比例为0.1；1080像素高的输出约占108像素。离轴物体不能直接用到相机的欧氏距离替换z。

若离线简化误差上界为e米，可估计屏幕误差 `e_px ≈ e*H/(2*z*tan(θ/2))`，H为输出像素高度。它把物体尺寸进一步转成该级损失是否可见。包围体跨越近平面、巨大深度跨度或相机进入物体时，应使用保守投影或强制细节层。

下面是一段 C++ 最小参考实现，输入世界空间包围球 `(centerWS, radiusMeters)`、相机世界位置与单位前向向量、近平面 `nearPlaneMeters`（单位：m），先计算视空间轴向深度 `axialZ` 并判定相机进入球体或跨越近平面的强制高模条件：

```cpp
// @title: 定义 LOD 投影指标并判定近平面强制高模条件 | C++ 最小参考实现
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

确认包围球位于近平面之外后，再传入垂直视场角 `fovYRad`（单位：rad）、离线几何误差 `meshErrorMeters`（单位：m）与视口像素高度 `viewportHeightPx`，计算保守屏幕占比与屏幕像素简化误差：

```cpp
// @title: 按视空间轴向深度计算屏幕占比与像素简化误差 | C++ 最小参考实现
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

## LOD的简化对象

LOD 策略同时覆盖几何、材质、动画与着色多项预算：

- 减少轮廓影响较小的边和内部结构；
- 降低圆柱段数、枝干分段和小装饰数量；
- 合并材质或取消局部 Detail Pass；
- 降低骨骼数、动画更新频率和 Blendshape；
- 切换较便宜的 Shader、阴影或透明策略；
- 在远处换成 Impostor/Billboard，最后完全剔除。

植被远景应优先保留主干和树冠轮廓。可按枝干层级裁减末级小枝，再与整体简化比较轮廓和时域稳定性；随机删面容易引入不规则闪烁，时域稳定性较差。裁叶后可略微放大保留叶簇，补偿视觉密度。

## 切换、Cross Fade 与 Hysteresis

硬切换只绘制一个 LOD，成本稳定，但轮廓或材质突然变化会产生 Pop。

Cross Fade 在过渡区同时绘制两级，通过 Dither 或 Alpha 混合切换。它改善连续性，却会暂时增加顶点、像素和 Draw 成本。透明植被还可能放大 Overdraw。

Hysteresis 为进入和退出阈值留出差值，避免摄像机在边界附近时来回切换。相机快速移动时还要考虑资源是否已经流送完成。

### 互补屏幕噪声与 Dither 裁剪

例如过渡进度t从0到1，旧LOD在每个像素保留`noise>=t`，新LOD保留`noise<t`，两者使用同一份[0,1)噪声。理想对齐位置处，任一像素恰好有一层保留，t=0.25时约四分之一交给新层。若两层使用独立噪声，就可能同时保留或同时丢弃，产生覆盖过亮或孔洞。

两级网格的几何表面存在位置偏差，即使使用互补阈值，真实轮廓的像素覆盖仍可能出现轻微波动。屏幕噪声可能随运动闪烁，时域累积会影响过渡观感；阴影通道还需明确采用哪个进度。过渡期间两层网格都会被提交，像素裁剪仅减少部分片元着色开销，顶点处理与Draw提交成本仍由两级共同承担。

下面是一段 HLSL 机制片段，输入屏幕像素坐标 `pixelPos`（来自 `SV_Position.xy`）、过渡进度 `fadeProgress`（`[0,1]`）与层角色标志 `isIncomingLod`，让新旧两级 LOD 读取同一份 `[0,1)` 屏幕噪声并执行严格互补裁剪：

```hlsl
// @title: 用统一屏幕梯度噪声执行 LOD 互补 Dither 裁剪 | HLSL 机制片段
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

下面的流程图串联了从包围体投影到最终预算提交的决策链，请重点追踪近平面强制高模、滞回防抖以及资源未驻留回退三个分流条件。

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
*Fig. 01 · 流程图：基于屏幕占比与滞回边界的 LOD 选择、流送驻留回退及过渡提交分支。*

### 滞回状态机与跨级步进

以下C++宿主片段输入有限非负screenFraction，阈值严格降序，长度M表示M+1个LOD；currentLod位于[0,M]，hysteresis非负且小于最小阈值。滞回让进入和退出使用不同边界：

```cpp
// @title: 带滞回阈值与瞬移跨级步进的 LOD 选择 | C++ 最小参考实现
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

## 验证方法

固定FOV与分辨率往返经过阈值，记录切换次数、轮廓差和双绘制成本。远景法线、Alpha覆盖与材质mip同时检查；流送未完成时回退已驻留层。

CPU参考`select_lod`覆盖滞回双向边界与跨多级跳变，见 [reference.py](../examples/revision_06_08/reference.py)，运行 `python -B 知识库/examples/revision_06_08/test_reference.py`。C++片段未独立编译，真实LOD画面、资源流送与交叉淡化成本为尚未验证。

## 相关主题

- [[08_几何与网格/网格数据与GPU访问]]
- [[26_GPU驱动与虚拟几何/Nanite几何选择与流送]]
- [[08_几何与网格/Heightfield地形]]
- [[15_资产与工具管线/程序化资产生成]]
- [[08_几何与网格/植被包裹法线]]
- [[15_资产与工具管线/WFC]]

## 参考资料

- [Unity 6.0，LOD Group](https://docs.unity3d.com/6000.0/Documentation/Manual/class-LODGroup.html)：2026-10-22核读LOD Group selection bar与Transitioning between LOD levels，屏幕高度比例和双层绘制。
- 本文投影比例由透视投影推导，滞回模型由CPU边界例验证；简化误差来源见[[08_几何与网格/网格数据与GPU访问]]。
