# Billboard

*[[00_知识库说明/知识地图#草地渲染与交互|草地渲染与交互专题]]　·　入门读 [[09_动画系统/草地渲染|草地渲染]]*

远景植被、粒子、光晕、草叶，这些东西的共同特点是"看得见但不需要真实体积"。用四边形代替实体，几何开销能降一到两个数量级。但静态四边形一转身就露馅——把一棵树的照片贴到竖直四边形上。从正面走过去，树干和树冠都看得清。绕到旁边，照片会缩成一条线。让面片随相机转动，始终把图案朝向观察者，就是 **Billboard** 的基本做法。它保留了图案的轮廓，也舍弃了枝条之间的真实前后关系。

为了后面所有例子能互相验算，先把度量约定写死：世界 Y 轴向上，长度单位统一为米，叉积采用右手系；脚本里的 `localX`、`localY` 分别表示面片自身坐标里的左右与向上距离，"脚底锚点"指贴地的那条边中点。顺着从朝向到深度的顺序，会依次碰到五个问题：

1. **相机从正上方看下来，树缩成一条线**：轴约束方案的水平投影在这里趋近零，坐标架需要备用方向与滞回。
2. **一棵树在正上方附近左右翻转**：备用方向只能避免零向量，"朝哪边转"本身不唯一，必须保持上一有效朝向。
3. **细杆穿过树冠时被整块挡住**：所有叶片都在同一平面上，阴影通道的展开朝向若与主视图不一致，形状还会对不上。
4. **烘了 8 个方向的远景树，转动时出现双影**：两张图的同一 UV 对着物体上不同的表面点，纯颜色混合无法建立跨视角对应。
5. **草叶点精灵一被风吹就漂走**：只平移点中心，整片叶子跟着跑；固定根部必须联合调整中心、方形尺寸与叶内曲线。

## 哪些物体适合转向相机

烟雾没有固定的上下方向，可以让整张图与屏幕平行。路边的树要扎在地里，只宜绕竖直轴转。若相机能从上方俯冲下来，竖直面片仍会缩成一条线。此时可加顶视图，或让近处继续使用真实网格。

| 方案 | 坐标架与锚点规则 | 典型适用场景 | 核心退化与视觉边界 |
|---|---|---|---|
| 屏幕对齐 Billboard | 共享相机 Right / Up，中心锚点展开 | 烟雾、火花等无朝向粒子 | 画面边缘存在透视偏角，平面深度易与几何穿插 |
| 球面朝向 Billboard | 逐面片以锚点到相机重建正交基 | 发光球体、远景光晕 | 俯视正上方存在极点翻转，需稳定备用轴 |
| 轴约束 Billboard | 固定世界 Up，水平投影求 Right，脚底锚点 | 树木、草丛、站立角色 | 正上方投影趋近零。需滞回状态维持跨顶连续 |
| 多视角 Impostor | 扣除对象旋转后选邻近烘焙视角并重建视差 | 大规模远景植被与静态建筑 | 轮廓差异处纯色混合易双影。切换 LOD 需对齐曝光与风相位 |

在 [[09_动画系统/草地渲染|草地渲染]] 中，一丛草可以由几张固定交叉卡片表现，也可以用一张会转的面片。前者保留不同角度的遮挡，后者便于维持正面投影面积。决定采用后者时，先在贴图上标出草根位置。若以纹理中心为轴转动一张倾斜的草图，根部就会在地面上画圈。

## 朝向与坐标架

### 球面与轴约束

屏幕对齐的面片使用相机的右向量 r 和上向量 u。设锚点为 c，就能把局部顶点 `(x,y)` 展开到世界空间。

$$\mathbf p=\mathbf c+x\mathbf r+y\mathbf u$$

若要求每张面片的法线指向相机位置，需要分别用锚点到相机的方向重建坐标架。透视画面边缘处，它与共用相机Right/Up的屏幕对齐方案不同。轴约束Billboard保持世界Up，只绕这个轴转向相机，适合树木和站立角色。相机方向投影到水平面后归一化，再用叉积得到Right。相机几乎在正上方时投影趋近零，需要稳定的备用方向，避免坐标架突然翻转。

以高 2 m、宽 1 m 的轴约束立牌为例，脚底锚点设在原点 (0, 0, 0)，相机位于 (3, 4, 4) 时，水平投影向量为 (3, 0, 4)，归一化前向为 (0.6, 0, 0.8)。用世界 Up (0, 1, 0) 叉乘前向得到右向量 (0.8, 0, -0.6)，局部顶点 (-0.5, 2.0) 展开到世界坐标 (-0.4, 2.0, 0.3)，脚底始终落在地面原点。

### 从局部角点展开面片

把左右距离 x 和向上距离 y 量在面片自身坐标里。三种朝向只改变右向量和上向量的来源，锚点始终使用同一世界位置。

```mermaid
flowchart TD
    In["锚点 anchorWS、相机位置、对象旋转"] --> Mode{"朝向模式"}
    Mode -->|"屏幕对齐"| CamBasis["直接采用相机 Right / Up"]
    Mode -->|"球面朝向"| PointBasis["以锚点到相机向量重建坐标架"]
    Mode -->|"轴约束 (保留世界 Up)"| Proj["相机向量投影到水平面"]
    Proj --> Degen{"水平投影模长² ≤ 1e-8"}
    Degen -->|"是 (正上方退化)"| Fallback["启用正交化备用方向或滞回保持"]
    Degen -->|"否"| Cross["Right = normalize(cross(upWS, forward))"]
    CamBasis --> Expand["从锚点展开顶点 anchor + x*Right + y*Up"]
    PointBasis --> Expand
    Fallback --> Expand
    Cross --> Expand
    Expand --> Depth{"深度与多视角路径"}
    Depth -->|"单面片"| Planar["平面深度 + 统一脚底排序与阴影"]
    Depth -->|"多视角 Impostor"| Impostor["按相对方位插值邻近视角与视差深度"]
```

*图 1　正上方看树时，水平投影消失。备用方向能避免无效向量，无法恢复已经消失的投影面积。*

下段计算脚底以上的顶点位置。`anchorWS`为脚底，`localX`为左右距离，`localY`为向上距离。输入相机位置和单位Up都在世界空间。`fallbackRightWS`来自稳定对象朝向，要求其在Up垂直平面的投影非零。代码将它投影并归一化，以免备用方向带有竖直分量而拉斜面片。所有位置和localX/localY使用同一世界长度单位。

*轴约束 Billboard 坐标架与顶点展开（HLSL 片段）*

```hlsl
// @title: 轴约束坐标架 | 世界 Up 固定，水平投影求 Right，脚底锚点展开
float3 towardCamera = cameraPositionWS - anchorWS;
float3 forward = towardCamera - upWS * dot(towardCamera, upWS);
float3 right = normalize(fallbackRightWS - upWS * dot(fallbackRightWS, upWS));
if (dot(forward, forward) > 1e-8)
    right = normalize(cross(upWS, normalize(forward)));
float3 positionWS = anchorWS + localX * right + localY * upWS;
```

固定备用方向只避免零向量归一化，不能保证跨越正上方时朝向连续。投影方位在顶点上方本来就不唯一。若需要连续，可在一段退化角度区间保持上一有效朝向，并用进入、退出两条阈值避免反复切换。这个状态需要逐对象、逐视图保存。

若图案左右颠倒，先给四角涂不同颜色，检查叉积顺序、三角形绕序和纹理方向。若整张面片消失，再关掉背面剔除作对照。

### 生成阶段

少量面片可由CPU构造，大量实例可在顶点Shader中用共享四边形与实例数据生成。几何Shader也能把点扩张为面片，但平台支持与输出成本需按设备判断。实例化的关键是共享几何和材质，同时传入每个锚点、尺度和相位。

实例共享四边形。下面按世界 Y 向上处理，`fallbackRightXZ` 应非零，`sizeWS` 给出宽高，`anchorWS` 是底边中心。

*定义 Billboard 实例数据与水平右向量求解（HLSL 片段）*

```hlsl
// @title: Billboard 实例数据 | 水平备用右向量与宽高（米）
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

角点编号从 0 到 3。底边的局部高度为零，纹理 V 为 1。若图片根部下方还留有透明边，需要把锚点移到实际根部对应的纹理位置。

*顶点阶段按脚底锚点展开轴约束四边形（HLSL 片段）*

```hlsl
// @title: 顶点阶段展开四边形 | 四角共享几何，锚点在底边中心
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

朝向解决了"面片朝哪"，接下来是"面片立在什么平面上"。这一步决定遮挡、阴影和排序能不能对上。

### 脚底保持固定

用一根细杆横穿树冠，观察遮挡。Alpha 裁剪能让背景从叶间空隙透出，留下的叶子却都在同一平面，无法让细杆穿过前后两层树枝。阴影通道还要明确朝向来源。若它改用光源方向展开，同一棵树在地面上的投影就会与相机中看到的面片不同。

角色用脚底作为锚点，面片只在锚点上方展开。排序、接地、阴影、雾和交互使用同一世界位置，面片中心由脚底加高度偏移得到。中心Pivot转动时容易产生悬浮感，脚底锚点能稳定地面联系。

假视差可按高度和视向偏移UV，脚底区域的高度权重接近零。偏移过大会采到轮廓外区域，需要Padding或分层面片。采样偏移改变画面内容，真实深度若仍是平面，就会留下遮挡不一致。

### 多视角Impostor

植被远景可烘焙多个方向的颜色、法线和深度。运行时根据相机方位选择邻近视角，必要时重建视差与像素深度。颜色混合与深度重建要使用同一视角权重，避免颜色属于一个角度而深度属于另一个角度。

Mesh切换到Impostor时，检查Bounds、树高、锚点、曝光、法线、Alpha覆盖、阴影和风相位。蒙皮和复杂几何单靠一张正面图难以还原完整立体结构，烘焙覆盖与运行表现需要匹配。

### 离散视角的选择

若只覆盖水平环，烘焙8个等间距方位，间隔45°。当前相对物体方位60°对应连续索引60/45=1.333，取视图1和2，权重为2/3与1/3。接近360°时后一索引按8取模回到0。相机方位必须先减去对象旋转，才能选择物体局部视角。

颜色直接混合会在轮廓不同处出现双影，因为不同视角下两张图的同一UV可能对应物体上不同的表面点。深度视差方案需要按各烘焙相机的逆投影恢复表面位置，转换到当前视角，再确定有效覆盖与深度。仅对两张深度数值求平均无法建立这种跨视角对应关系。在缺少深度重建路径时，应将其作为颜色交叉淡化处理并接受轮廓误差。

以下函数从去掉对象旋转的局部视向求水平角。正上方看不到水平分量，函数返回失败。

*计算扣除对象旋转后的水平归一化方位角（HLSL 片段）*

```hlsl
// @title: 水平归一化方位角 | 正上方看不到水平分量时返回失败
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

有视图时可用第 0 张作为极点回退。若 `viewCount` 为零，调用者应跳过采样，返回的零索引只作占位。

*选择水平环相邻烘焙视角及线性混合权重（HLSL 示例）*

```hlsl
// @title: 视角选择与权重 | 连续索引取 floor 与下一张，权重和为 1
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

### 换一张树图时，枝梢在屏幕上移了几格

把树干中心设成烘焙原点，水平截面用米计。正交相机从正面看树，把枝梢 `(x,z)=(0.4,0.3)` 记在横坐标 0.4。绕树转过角度 θ，新相机的右轴为 `(cos θ,−sin θ)`。将同一枝梢投到这根轴上，就得到它的**重投影**位置 `x′=0.4 cos θ−0.3 sin θ`。

```text
正面图      横坐标 0.400 m    深度偏移 0.300 m
转过 30°    横坐标 0.196 m    用枝梢的实际深度
转过 30°    横坐标 0.346 m    把枝梢压在树干平面上
```

两次预测相差 0.15 m。若 2 m 宽的树冠占 80 px，叶尖就错开 6 px。镜头从草丛拉到远坡，树冠缩到 12 px 时，同一误差只剩 0.9 px。可以按 [[08_几何与网格/LOD选择|LOD选择]] 的像素预算反推切换位置。这里估计的是这根枝条在一次转动中的偏差，选档时还要测最靠近镜头的枝条和最大的视角间隔。

检查烘焙深度时给这根枝条单独上色。相邻视图投回同一像素后，若近处叶片盖住了它，就让近叶通过深度测试。两张源图都没拍到的树背会留下空洞，需要补视图或保留后层。

## 独立草叶的点精灵路径

多视角烘焙适合远景，近处的单根草叶则走另一条路：不生成四边形，直接交给点精灵。

细草叶可以只提交中心点和尺寸，让光栅器生成屏幕方形，用 `gl_PointCoord` 在方形内裁出一片叶。它没有显式的脚底顶点。风吹时若只平移点中心，整片叶会漂移。固定根部需要联合调整中心、方形尺寸和叶内曲线。需要真实视差、分段弯曲或超出设备点尺寸上限时，改用展开的卡片或网格。

### 用点内坐标裁出叶尖

每个点可携带根部位置、尺寸、基色和法线。顶点阶段计算一次风场响应和基础受光，片元阶段根据点内坐标控制叶形与明暗。同一叶片上若需明显变化的投影或高光，就要把相应计算留给片元。

*在点内弯曲中心线并收窄叶尖（GLSL 片段）*

```glsl
// @title: 点内弯叶与收尖 | 中心线随高度弯曲，覆盖率只用于裁剪
vec2 p = gl_PointCoord;  // 此处约定 y 从根向尖递增，按 API 校正
float curve = mix(sqrt(p.y), p.y, clamp(2.0 * shape, 0.0, 1.0));
float dx = abs(clamp(p.x + bend * curve, 0.0, 1.0) - 0.5);
if (halfWidth <= 0.0 || dx >= halfWidth) discard;
float coverage = fade * (1.0 - clamp(10.0 * (p.y - 0.9) + dx / halfWidth, 0.0, 1.0));
if (coverage <= 0.001) discard;
float shade = mix(0.83, 1.0, min(p.y / 0.6, 1.0));
vec3 color = vertexLitColor * shade * shade;
```

取 `shape=0.25, bend=0.12, halfWidth=0.1875, fade=1`。在 `y=0.25`，曲线为 `0.375`，中心移到 `x=0.455`，覆盖为 1，`x=0.70` 被丢弃。在 `y=0.95` 即使位于弯曲中心，覆盖也只剩 0.5。这里 `coverage` 只参与裁剪。若关闭混合且未将它转成样本掩码，0.5 也会留下完整的片元颜色。

### 方形覆盖和有效叶片面积

忽略裁屏、深度拒绝和采样模式，1,000 个边长 16 px 的点提供约 256,000 个方形覆盖样本。点边长翻倍，覆盖变为 1,024,000，叶数和 Draw 数没变。轮廓外的片元仍要执行裁剪判断，叶片相互重叠还会重复覆盖。先在提交前减少远处候选数，再独立改变点大小，比较顶点调用、片元调用和 GPU 时间。顶点阶段缩小点只能影响后续覆盖，无法退回已经执行的顶点调用。

对照点精灵与四顶点卡片时保持投影叶宽、密度与深度状态一致。根尖变形见 [[09_动画系统/植被交互场与草叶弯曲|植被交互场与草叶弯曲]]。

## 验证与代价

绕对象水平和垂直旋转相机，检查正上方退化、绕序、脚底、背面和镜像。用前后遮挡物检查深度。切换LOD时分别看轮廓、曝光与阴影。粒子和植被同时使用时，确认相机依赖的数据逐视图生成。

Billboard减少几何，代价可能转移到透明覆盖、排序与纹理采样。统计屏幕覆盖与采样次数，并对照Mesh路径的实际顶点、Draw和GPU耗时。

---

**试一试**　相机几乎在树的正上方时，轴约束立牌的宽度突然在两种朝向之间来回跳。备用右向量为什么不够？

> [!question]- 展开看推理
> 备用方向只保证向量非零，不决定"该朝哪边"。投影方位在极点附近本来就不唯一，需要在退化区间内保持上一有效朝向，并用进入、退出两条阈值做滞回，状态按对象与视图分别保存。

## 相关主题

**接着读**　[[08_几何与网格/植被包裹法线|植被包裹法线]]　·　[[00_知识库说明/知识地图#草地渲染与交互|回到专题自测]]

- [[11_NPR与风格化渲染/NPR与场景风格导读|角色与场景的风格]]
- [[09_动画系统/植被风动|植被风动]]
- [[02_GPU与光栅化管线/Geometry Shader|Geometry Shader]]、[[02_GPU与光栅化管线/Stream Output|Stream Output]]
- [[10_VFX与模拟/GPU粒子系统|GPU粒子系统]]
- [[02_GPU与光栅化管线/透明合成|透明合成]]

[坐标架参考计算](../examples/revision_06_08/reference.py)中的 `billboard_right` 可用于检查右向量和上方向是否正交。

## 参考资料

- [Microsoft，Geometry Shader Stage](https://learn.microsoft.com/en-us/windows/win32/direct3d11/geometry-shader-stage)，点与图元输入、可变输出模型。
- [Epic，Impostor Baker，UE5.6](https://dev.epicgames.com/documentation/en-us/unreal-engine/impostor-baker-plugin-in-unreal-engine?application_version=5.6)，多方向表示与烘焙。坐标架公式由本文正交投影及叉积推导。
- [风格化场景全流程学习记录：地形与材质](https://zhuanlan.zhihu.com/p/515603213)：远景植被卡片与贴图制作的落地流程。
- [UE5渲染技术简介：Nanite篇](https://zhuanlan.zhihu.com/p/382687738)：几何简化与远景表示的取舍，可与 Impostor 方案对照。
