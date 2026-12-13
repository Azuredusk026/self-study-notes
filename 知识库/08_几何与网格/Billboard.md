# Billboard

面片已经面向相机，角色却像绕中心悬在地面上，说明朝向算对了，脚底锚点还没有对齐。先固定接地点，再按相机方向构造面片坐标架，才能让阴影、深度与遮挡落在正确位置。

## 朝向与坐标架

### 球面与轴约束

屏幕对齐Billboard使用相机Right和Up构造面片，中心为`c`，局部顶点为`(x,y)`：

$$\mathbf p=\mathbf c+x\mathbf r+y\mathbf u$$

若要求每张面片的法线指向相机位置，需要分别用相机到锚点的方向重建坐标架；透视画面边缘处，它与共用相机Right/Up的屏幕对齐方案不同。轴约束Billboard保持世界Up，只绕这个轴转向相机，适合树木和站立角色。相机方向投影到水平面后归一化，再用叉积得到Right。相机几乎在正上方时投影趋近零，需要稳定的备用方向，避免坐标架突然翻转。

以高 2 m、宽 1 m 的轴约束立牌为例，脚底锚点设在原点 (0, 0, 0)，相机位于 (3, 4, 4) 时，水平投影向量为 (3, 0, 4)，归一化前向为 (0.6, 0, 0.8)；与世界 Up (0, 1, 0) 叉积得到右向量 (0.8, 0, -0.6)，局部顶点 (-0.5, 2.0) 展开到世界坐标 (-0.4, 2.0, 0.3)，脚底始终落在地面原点。

下面的流程图拆解了三种朝向构造路径与深度分支，请重点追踪轴约束路径在正上方退化处如何切入备用方向，以及单面片与多视角 Impostor 在末端输出上的分流。

```mermaid
flowchart TD
    In["输入: 锚点 anchorWS、相机位置、对象旋转"] --> Mode{"朝向模式"}
    Mode -->|"屏幕对齐"| CamBasis["直接采用相机 Right / Up"]
    Mode -->|"球面朝向"| PointBasis["以相机到锚点向量重建坐标架"]
    Mode -->|"轴约束 (保留世界 Up)"| Proj["相机向量投影到水平面"]
    Proj --> Degen{"水平投影模长² ≤ 1e-8"}
    Degen -->|"是 (正上方退化)"| Fallback["启用正交化备用方向或滞回保持"]
    Degen -->|"否"| Cross["Right = normalize(cross(upWS, forward))"]
    CamBasis --> Expand["从锚点展开顶点: anchor + x*Right + y*Up"]
    PointBasis --> Expand
    Fallback --> Expand
    Cross --> Expand
    Expand --> Depth{"深度与多视角路径"}
    Depth -->|"单面片"| Planar["平面深度 + 统一脚底排序与阴影"]
    Depth -->|"多视角 Impostor"| Impostor["按相对方位插值邻近视角与视差深度"]
```
*Fig. 01 · 机制示意图：屏幕对齐、球面朝向与轴约束 Billboard 的坐标架构建、正上方退化保护及深度路径分流。*

下面是HLSL机制片段，`anchorWS`为脚底，`localX`为左右距离，`localY`为向上距离；输入相机位置和单位Up都在世界空间。`fallbackRightWS`来自稳定对象朝向，要求其在Up垂直平面的投影非零。代码将它投影并归一化，以免备用方向带有竖直分量而拉斜面片。所有位置和localX/localY使用同一世界长度单位。

```hlsl
// @title: 轴约束 Billboard 坐标架与顶点展开 | HLSL 机制片段
float3 towardCamera = cameraPositionWS - anchorWS;
float3 forward = towardCamera - upWS * dot(towardCamera, upWS);
float3 right = normalize(fallbackRightWS - upWS * dot(fallbackRightWS, upWS));
if (dot(forward, forward) > 1e-8)
    right = normalize(cross(upWS, normalize(forward)));
float3 positionWS = anchorWS + localX * right + localY * upWS;
```

固定备用方向只避免零向量归一化，不能保证跨越正上方时朝向连续。投影方位在顶点上方本来就不唯一；若需要连续，可在一段退化角度区间保持上一有效朝向，并用进入、退出两条阈值避免反复切换。这个状态需要逐对象、逐视图保存。

此片段未接入引擎运行。Right的符号、顶点顺序和纹理方向要共同验证：面片背面被剔除或左右镜像时，检查叉积顺序和三角形绕序。

### 生成阶段

少量面片可由CPU构造，大量实例可在顶点Shader中用共享四边形与实例数据生成。几何Shader也能把点扩张为面片，但平台支持与输出成本需按设备判断。实例化的关键是共享几何和材质，同时传入每个锚点、尺度和相位。

下面是一段 HLSL 机制片段，输入世界空间实例缓冲 `gInstances`（包含脚底锚点 `anchorWS`、世界尺寸 `sizeWS` 与水平备用右向量 `fallbackRightXZ`），先从水平投影与正交备用向量求解轴约束右向量：

```hlsl
// @title: 定义 Billboard 实例数据与水平右向量求解 | HLSL 机制片段
struct BillboardInstance
{
    float3 anchorWS;
    float  windPhase;
    float2 sizeWS;          // x: 宽(米), y: 高(米)
    float2 fallbackRightXZ; // 水平面稳定备用右向量
};

StructuredBuffer<BillboardInstance> gInstances : register(t0);

float3 ComputeAxisBillboardRight(float3 anchorWS, float3 cameraPosWS, float3 worldUpWS, float2 fallbackXZ)
{
    float3 toCam = cameraPosWS - anchorWS;
    float3 fwd = toCam - worldUpWS * dot(toCam, worldUpWS);
    float3 fallback = float3(fallbackXZ.x, 0.0, fallbackXZ.y);
    float3 right = normalize(fallback - worldUpWS * dot(fallback, worldUpWS));
    return (dot(fwd, fwd) > 1e-8) ? normalize(cross(worldUpWS, normalize(fwd))) : right;
}
```

得到正交右向量 `right` 后，顶点着色器按共享四边形角点索引 `vertexId`（0..3）读取实例宽高 `sizeWS`，以脚底 `anchorWS` 为基准向上展开世界位置 `outPosWS` 并输出纹理坐标 `outUV`（单位：米，底边对应 `UV.y = 1.0`）：

```hlsl
// @title: 顶点阶段按脚底锚点展开轴约束四边形 | HLSL 机制片段
void ExpandInstancedBillboardVS(
    uint vertexId, uint instanceId,
    float3 cameraPosWS, float3 worldUpWS,
    out float3 outPosWS, out float2 outUV)
{
    static const float2 kCorners[4] = {
        float2(-0.5, 0.0), float2(0.5, 0.0),
        float2(-0.5, 1.0), float2(0.5, 1.0)
    };
    BillboardInstance inst = gInstances[instanceId];
    float2 c = kCorners[vertexId & 3u];
    float3 right = ComputeAxisBillboardRight(inst.anchorWS, cameraPosWS, worldUpWS, inst.fallbackRightXZ);

    outPosWS = inst.anchorWS + (c.x * inst.sizeWS.x) * right + (c.y * inst.sizeWS.y) * worldUpWS;
    outUV = float2(c.x + 0.5, 1.0 - c.y);
}
```

## 锚点与场景深度

### 脚底保持固定

角色用脚底作为锚点，面片只在锚点上方展开。排序、接地、阴影、雾和交互使用同一世界位置，面片中心由脚底加高度偏移得到。中心Pivot转动时容易产生悬浮感，脚底锚点能稳定地面联系。

假视差可按高度和视向偏移UV，脚底区域的高度权重接近零。偏移过大会采到轮廓外区域，需要Padding或分层面片。采样偏移改变画面内容，真实深度若仍是平面，就会留下遮挡不一致。

### 多视角Impostor

植被远景可烘焙多个方向的颜色、法线和深度。运行时根据相机方位选择邻近视角，必要时重建视差与像素深度。颜色混合与深度重建要使用同一视角权重，避免颜色属于一个角度而深度属于另一个角度。

Mesh切换到Impostor时，检查Bounds、树高、锚点、曝光、法线、Alpha覆盖、阴影和风相位。蒙皮和复杂几何单靠一张正面图难以还原完整立体结构，烘焙覆盖与运行表现需要匹配。

### 离散视角的选择

若只覆盖水平环，烘焙8个等间距方位，间隔45°。当前相对物体方位60°对应连续索引60/45=1.333，取视图1和2，权重为2/3与1/3；接近360°时后一索引按8取模回到0。相机方位必须先减去对象旋转，才能选择物体局部视角。

颜色直接混合会在轮廓不同处出现双影，因为不同视角下两张图的同一UV可能对应物体上不同的表面点。深度视差方案需要按各烘焙相机的逆投影恢复表面位置，转换到当前视角，再确定有效覆盖与深度。仅对两张深度数值求平均无法建立这种跨视角对应关系；在缺少深度重建路径时，应将其作为颜色交叉淡化处理并接受轮廓误差。

下面是一段 HLSL 最小参考实现，输入相机相对锚点的对象局部方向 `viewDirOS`（已扣除对象旋转）与水平环烘焙视角数 `viewCount`。先将水平投影方向转换为 `[0, 1)` 归一化方位角并判定极点退化：

```hlsl
// @title: 计算扣除对象旋转后的水平归一化方位角 | HLSL 机制片段
struct ImpostorBlendViews
{
    uint  viewIdx0;
    uint  viewIdx1;
    float weight0;
    float weight1;
};

bool TryComputeAzimuth01(float3 viewDirOS, out float normAngle01)
{
    float2 horiz = viewDirOS.xz;
    if (dot(horiz, horiz) <= 1e-8) { normAngle01 = 0.0; return false; }
    float angle = atan2(horiz.x, horiz.y);
    normAngle01 = frac(angle / 6.28318530718 + 1.0);
    return true;
}
```

当水平分量退化或 `viewCount` 为 0 时直接回退到默认索引 0；否则将 `normAngle01` 映射到连续视角索引，输出环绕取模后的相邻两个视角索引及线性混合权重：

```hlsl
// @title: 选择水平环相邻烘焙视角及线性混合权重 | HLSL 最小参考实现
ImpostorBlendViews SelectHorizontalImpostorViews(float3 viewDirOS, uint viewCount)
{
    ImpostorBlendViews res = { 0u, 0u, 1.0, 0.0 };
    float normAngle = 0.0;
    if (viewCount == 0u || !TryComputeAzimuth01(viewDirOS, normAngle))
        return res;
    float continuousIdx = normAngle * (float)viewCount;
    uint idx0 = (uint)floor(continuousIdx) % viewCount;
    float fracPart = frac(continuousIdx);
    res.viewIdx0 = idx0;
    res.viewIdx1 = (idx0 + 1u) % viewCount;
    res.weight0 = 1.0 - fracPart;
    res.weight1 = fracPart;
    return res;
}
```

### 常见方案选型对比

| 方案 | 坐标架与锚点规则 | 典型适用场景 | 核心退化与视觉边界 |
|---|---|---|---|
| 屏幕对齐 Billboard | 共享相机 Right / Up，中心锚点展开 | 烟雾、火花等无朝向粒子 | 画面边缘存在透视偏角，平面深度易与几何穿插 |
| 球面朝向 Billboard | 逐面片以相机到锚点重建正交基 | 发光球体、远景光晕 | 俯视正上方存在极点翻转，需稳定备用轴 |
| 轴约束 Billboard | 固定世界 Up，水平投影求 Right，脚底锚点 | 树木、草丛、站立角色 | 正上方投影趋近零；需滞回状态维持跨顶连续 |
| 多视角 Impostor | 扣除对象旋转后选邻近烘焙视角并重建视差 | 大规模远景植被与静态建筑 | 轮廓差异处纯色混合易双影；切换 LOD 需对齐曝光与风相位 |

## 验证与代价

绕对象水平和垂直旋转相机，检查正上方退化、绕序、脚底、背面和镜像。用前后遮挡物检查深度；切换LOD时分别看轮廓、曝光与阴影。粒子和植被同时使用时，确认相机依赖的数据逐视图生成。

Billboard减少几何，代价可能转移到透明覆盖、排序与纹理采样。统计屏幕覆盖与采样次数，并对照Mesh路径的实际顶点、Draw和GPU耗时。

## 相关主题

- [[11_NPR与风格化渲染/NPR与场景风格导读]]
- [[09_动画系统/植被风动]]
- [[02_GPU与光栅化管线/Geometry Shader]]、[[02_GPU与光栅化管线/Stream Output]]
- [[10_VFX与模拟/GPU粒子系统]]
- [[02_GPU与光栅化管线/透明合成]]

CPU参考`billboard_right`检查正常相机方向和正上方退化输入，备用方向投影后与Up正交，见 [reference.py](../examples/revision_06_08/reference.py)。运行 `python -B 知识库/examples/revision_06_08/test_reference.py`。HLSL为宿主机制片段；Impostor烘焙、多视图、阴影与GPU画面为尚未验证。

## 参考资料

- [Microsoft，Geometry Shader Stage](https://learn.microsoft.com/en-us/windows/win32/direct3d11/geometry-shader-stage)：点与图元输入、可变输出模型。
- [Epic，Impostor Baker，UE5.6](https://dev.epicgames.com/documentation/en-us/unreal-engine/impostor-baker-plugin-in-unreal-engine?application_version=5.6)：多方向表示与烘焙；坐标架公式由本文正交投影及叉积推导，未执行插件。
