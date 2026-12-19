# Tessellation与位移

*[[00_知识库说明/知识地图#网格与远景细节|网格与远景细节专题]]　·　入门读 [[08_几何与网格/网格数据与GPU访问|网格数据与 GPU 访问]]*

城墙的砖缝、岩石的裂缝、地表的车辙，这些细节如果全部用建模做进网格，顶点数会膨胀十倍以上；完全交给法线贴图，侧看轮廓又始终是平的。**曲面细分与位移**（Tessellation + Displacement）提供第三条路：近处实时把三角形切开补点，再按高度图把新点推出表面，远看轮廓就有真实起伏，远处则退回便宜的方案。代价是细分单元吞吐、域着色器调用次数和大量亚像素三角形。

先把实验条件固定：控制点与位移方向都在对象空间，位移量用对象长度单位；高度图按线性数据读取，并用 `SampleLevel` 显式指定 mip；相机、视口高度、视场角与前面几篇一致（1080 px、垂直 FOV 90°、投影缩放 540 px）。把一张平面细分成上千个三角形，侧看依旧是一条直线。细分决定哪里有新顶点，位移决定这些点离开原表面多远。用一张沿中线凸起的高度图做实验，先看线框，再从侧面看轮廓，就能把两件事分开。顺着管线走一遍，会依次撞上五个问题：

1. **细分拉满 64 级，山脊却整条消失**：采样点恰好落在正弦的零点上，混叠吃掉了整个位移信号。
2. **因子从 17.9 变成 18.1，整排新顶点突然冒出来**：`integer` 分割模式把小数部分直接进位。
3. **两块曲面共用一条边，位移后仍有光漏出来**：共享边的端点对齐了，但细分因子、位移方向还是各算各的。
4. **法线贴图看着正常，位移后明暗却不对劲**：位移方向用了插值法线却没重新归一化，或强度没按偏置归零。
5. **Phong 曲面在凹陷处折叠**：切平面投影的局部近似在硬边两侧使用了不同法线。

## 从一张平面到一条凸起的棱

在 Direct3D 中，顶点着色器输出控制点。光栅化前还有三个阶段。

1. **Hull Shader**（OpenGL 称 Tessellation Control Shader）：输出细分因子和控制点；
2. **Tessellator**：固定功能硬件，按细分因子在参数域内生成拓扑；
3. **Domain Shader**（OpenGL 称 Tessellation Evaluation Shader）：对每个新顶点求最终位置与属性。

细分器只生成参数坐标。把一张平面换成弧面时，控制点和求值函数决定弧度，细分因子决定用多少段折线去逼近它。

```mermaid
flowchart LR
    IA["输入装配\nPatch 控制点"] --> VS["Vertex Shader\n逐控制点预处理\n保留模型/世界空间"]
    VS --> HS_CP["Hull Control Point\n逐输出控制点转换"]
    VS --> HS_PC["Hull Patch Constant\n按共享边两端点算细分因子"]
    HS_PC --> Tess["固定功能 Tessellator\n依分割模式生成拓扑与域坐标"]
    HS_CP --> DS["Domain Shader\n重心/UV 插值 + 法线重归一化\n显式 Mip 高度位移 / Phong 投影"]
    Tess -->|"SV_DomainLocation\n(UV 或重心坐标)"| DS
    DS -->|"SV_POSITION\n裁剪空间顶点"| Rast["光栅化与 Fragment Shader\n评估输出三角形屏幕面积"]
```
*图 1 · 固定细分器给出采样位置，域着色器把它变成模型上的点。*

## 控制点与 Patch

启用细分后，Vertex Shader 的职责变成处理控制点。典型位移实现将位置保留在模型或世界空间，由求值阶段计算最终裁剪位置。API 不强制顶点阶段采用这一空间，所有阶段的数据约定需保持一致。

Patch 的控制点数量由 API 声明。线性三角面常用三个控制点，双线性四边形常用四个；三角或四边参数域本身不限定控制点数。Bezier 等高阶曲面可以使用更多控制点，由求值函数解释其几何含义。

Hull Shader 的输出控制点数量可以与输入数量不同，两者均由管线与着色器声明静态固定；这种设计支持在两种控制网之间转换，各 Patch 共享同一个固定输出点数。

## 细分因子

控制点定了，接下来决定"切多密"。因子既决定生成多少三角形，也决定了后面那些采样会不会撞上混叠。

Hull Shader 分为两部分。Patch Constant Function 每个 Patch 执行一次，输出边细分因子与内部细分因子；Control Point Function 每个输出控制点执行一次。

因子语义随 Domain 类型变化：

| Domain | `SV_TessFactor` | `SV_InsideTessFactor` |
|---|---|---|
| `quad` | 长度 4，四条边各分几段 | 长度 2，内部横向与纵向各分几段 |
| `tri` | 长度 3，三条边各分几段 | 长度 1，控制内部采样密度 |
| `isoline` | 长度 2，线段数量与每段细分数 | 忽略 |

三角形的内部因子控制面内密度，三个边因子分别控制边界。着色器只需使用接口返回的重心坐标，内部如何连接这些点取决于 API 规定。

Direct3D11的integer与fractional_even有效上限为64，fractional_odd为63；OpenGL 支持细分的核心实现保证最大等级至少为 64，实际查询 `GL_MAX_TESS_GEN_LEVEL`。`maxtessfactor` 属性把 Shader 实际使用的上限告知驱动，硬件可能据此优化。

### 屏幕像素驱动的细分因子算例

一条 4 m 的边平行于屏幕，两端的轴向深度都是 10 m。视口高 1080 px，垂直视场角 90°，投影缩放为 540 px，边长约 `4×540/10=216 px`。希望每段约 12 px，因子取 18。若四边形的两个方向都均匀分成 18 段，就有 324 个小格、361 个格点。只想加密一条边时，没必要同步提高所有内部因子。

把这条边放回 [[08_几何与网格/Heightfield地形|高度场地形]]，让山脊沿边起伏 9 次，高度写成 `h(x)=0.04 sin(2π·9x/4)` 米。18 段等分后，第 k 个域点在 `4k/18` 米，正弦相位恰好是 `kπ`。每个顶点都落在零高度，整条山脊消失。把高度图横移四分之一个波长，采样结果又会在 ±4 cm 间交替。这种对采样位置的敏感性来自**混叠**。

沿用上面的镜头，假定高度方向平行屏幕，4 cm 对应 2.16 px。若希望折线偏离原曲线不超过 0.5 px，可用线性插值的误差上界。段长为 d 时，最大偏差不超过 `max|h″| d²/8`。正弦求两次导数带来角频率的平方，换成屏幕单位后得到

$$E_{px} \le 2.16\,(18\pi/n)^2/8.$$

解得等分段数 n 至少取 42 才能用这个上界保证精度。这里假定高度采样能还原连续波形，点按等距排布。设备预算只够 18 段时，可先滤掉位移图里的细波，把剩余起伏交给着色法线。再横移一次高度图，比较轮廓和明暗各自还剩多少变化。

## 分割模式

即使 n 够大，因子本身还会随相机连续变化，小数部分怎么处理又带来一类跳变。

`partitioning` 决定细分因子的小数部分如何处理：

- `integer`：因子向上取整。因子跨越整数边界时，新顶点整排突然出现，产生可见跳变（Popping）；
- `fractional_odd`：保持奇数段数，小数部分体现为新边从零宽度平滑生长；
- `fractional_even`：同理但保持偶数段数。

fractional 模式能缓和细分因子变化时的顶点插入。整数模式会改变离散段数，若要平滑过渡还需形变或交叉淡化。是否可见取决于位移和投影大小。

### 两块曲面之间为什么还有光漏出来

模式选对了，裂缝还可能来自两侧不一致。先固定两侧分割模式和共享边因子，把位移设为零。若边仍然分开，检查控制点、边编号与方向。边方向相反时，同一点在两边的参数分别是 `t` 和 `1−t`。

再恢复位移，让两侧强制读相同的高度和 mip。若此时合拢，逐项恢复原 UV、采样级别和位移比例。若仍分开，显示位移方向。硬边两侧即使同读 2 cm 高度，沿不同法线移动也会拉开缺口。可沿共享边另存连续的位移方向，保留两套着色法线。

## 参数域坐标

Tessellator 把新顶点以参数坐标交给 Domain Shader，形式随 Domain 类型变化：

- `quad` 与 `isoline`：二维 UV 坐标；
- `tri`：三维重心坐标 $(u,v,w)$，满足 $u+v+w=1$。

Domain Shader 对每个新顶点执行一次，用这些参数坐标在控制点之间插值。它的调用次数随生成点数增加，所需顶点属性也在此求值，并完成到裁剪空间的变换。实际瓶颈还可能来自细分单元、纹理访问或后续光栅化，应分别计时。

### Domain Shader 的插值与位移

以下三角形示例在对象空间插值位置与单位法线，要求插值后的法线非零。位移量用对象空间长度。高度图按线性数据读取，通过 `SampleLevel` 指定 mip，最后用行向量乘 `gWorld` 和 `gViewProj`。

*在 tri Domain Shader 中插值属性并采样显式 Mip 位移（HLSL 片段）*

```hlsl
// @title: tri 域求值 + 显式 mip 位移 | 先减去零位面偏置再乘强度
[domain("tri")]
DomainOut DS(PatchTess patchTess,
             float3 bary : SV_DomainLocation,
             const OutputPatch<HullOut, 3> tri)
{
    float3 posL = tri[0].PosL * bary.x
                + tri[1].PosL * bary.y
                + tri[2].PosL * bary.z;
    float3 nrmL = normalize(tri[0].NrmL * bary.x
                          + tri[1].NrmL * bary.y
                          + tri[2].NrmL * bary.z);
    float2 uv   = tri[0].UV * bary.x
                + tri[1].UV * bary.y
                + tri[2].UV * bary.z;

    float h = gHeight.SampleLevel(gSampler, uv, gHeightMip).r;
    posL += nrmL * ((h - gDisplaceBias) * gDisplaceScale);

    DomainOut dout;
    dout.PosH = mul(mul(float4(posL, 1.0), gWorld), gViewProj);
    return dout;
}
```

在控制点形成平面三角形、属性线性插值且没有其他变形时，去掉位移会回到原三角形表面；浮点与光栅化差异仍可能改变少量像素。形状变化来自 Domain Shader 对位置的修改，或来自 Bezier 等高阶曲面求值。

位移方向用插值法线时，法线必须在插值后重新归一化。`gDisplaceBias` 是高度图单位下的零位面，先减偏置再乘强度。这样强度归零时位移也归零。验证方法是把 `gDisplaceScale` 设为 0，几何位置应回到未位移的线性表面。选择gHeightMip时还要保证共享边读取同一高度信号；始终采mip0可能放大远景高频几何。阴影和深度预通道应使用一致位移，并扩展剔除Bounds。

## Unity URP 中的写法

Unity6.0允许通过hull/domain入口声明细分阶段，并要求对应GPU特性。下列只是阶段入口示意，URP的Pass标签、光照、阴影和顶点结构仍需与目标包匹配：

*Unity 6.0 声明细分着色器阶段的编译指示（HLSL 接口示意）*

```hlsl
// @title: Unity 6.0 细分阶段声明 | 仅是入口示意，Pass 标签与结构需匹配目标包
#pragma require tessellation tesshw
#pragma vertex TessVert
#pragma hull Hull
#pragma domain Domain
#pragma fragment Frag
```

顶点阶段输出控制点，Domain 阶段才写最终 `SV_POSITION`。`INTERNALTESSPOS` 是部分 Unity 生成代码的约定。手写 URP 着色器时，按当前包的结构声明输入，在目标设备上同时看颜色、深度和阴影是否使用相同位移。

## 几何生成与采样成本

看细分是否合算，可先固定镜头，比较因子 1、4、8 时的域着色器调用和像素耗时。

- 均匀提高二维tri/quad内外因子时，Domain求值和输出图元数量近似平方增长；原Vertex Shader仍按输入控制点运行；
- Domain Shader按生成的域点采样，通常需要显式LOD；采样次数随生成点数增加；
- 细分产生的大量小三角形会降低光栅化效率。亚像素三角形可能造成较多辅助调用和较低 Quad 利用率，具体比例取决于覆盖和硬件；
- 硬件细分单元在部分 GPU 上是独立的有限吞吐单元，可能成为新瓶颈。

因此细分因子应由屏幕空间尺寸驱动，使每个输出三角形落在若干像素的范围内，避免无条件拉满 64 级上限。

## 与其他 LOD 方案的关系

离散 LOD 切换整套网格，切换瞬间有跳变但运行时成本可预测。细分结合分数分割和一致的曲面求值可以缓和过渡，代价是每帧几何阶段开销。Nanite 等虚拟化几何方案则在 Cluster 层级做选择，绕开了固定细分单元。

位移贴图与视差映射解决相似的视觉问题。视差只改变采样 UV，不产生真实几何，几何轮廓保持原网格，自阴影需要另加高度场光线查询；位移改变真实顶点位置，轮廓逼近程度取决于几何采样密度和高度信号，成本则取决于生成点数、着色和覆盖。

## Phong细分曲面

线性重心插值得到点q，只增加采样密度。Phong细分将q分别投影到三个顶点的切平面，然后混合三个投影结果。对位置p_i与单位法线n_i：

$$q=\sum_i b_i p_i,\quad \pi_i(q)=q-[(q-p_i)\cdot n_i]n_i,$$

$$p_{phong}=\sum_i b_i\pi_i(q),\quad p=(1-\alpha)q+\alpha p_{phong}.$$

### Phong 切平面投影与混合

Phong 细分为什么能保住原来的三个顶点？设 $b$ 为重心坐标，所有位置和单位法线都在同一对象空间。将 $q$ 沿每根法线减去到相应切平面的有符号距离，再按重心坐标混合三个投影点。到达某个顶点时，只有该顶点的权重为 1，它到自身切平面的距离恰好为零。

再用平坦三角形检查。若三根法线一致且垂直于三角形，三个投影点都与 $q$ 重合，整片三角形保持原位。沿插值法线外推固定的非零距离会移动顶点和整个平面。

下段用 `bary` 表示重心坐标，`p0`、`p1`、`p2` 与 `n0`、`n1`、`n2` 分别给出三个顶点的位置和单位法线。`strength` 对应 $\alpha\in[0,1]$，从 0 调到 1 时，输出的对象空间位置 `position` 从线性插值点移到完整的投影混合结果。

*计算三顶点切平面正交投影与 Phong 曲面混合（HLSL 片段）*

```hlsl
// @title: Phong 曲面混合 | 三个切平面投影按重心坐标加权再插值
float3 q = bary.x*p0 + bary.y*p1 + bary.z*p2;
float3 a = q - dot(q-p0, n0)*n0;
float3 b = q - dot(q-p1, n1)*n1;
float3 c = q - dot(q-p2, n2)*n2;
float3 position = lerp(q, bary.x*a + bary.y*b + bary.z*c, strength);
```

曲面由顶点切平面局部近似得到，与原高模轮廓存在误差，且在凹陷区域可能出现局部折叠。共享边上的两端法线一致时，两侧投影计算能对应；硬边使用不同法线则需要边界约束。完整Domain入口见 [domain.hlsl](../examples/revision_06_08/domain.hlsl)，包含显式高度mip与对象空间位移。

## 参数点生成的API约定

固定细分阶段输出参数域坐标和拓扑，Domain Shader再赋予几何位置。Direct3D功能规范定义其精度和生成规则，不能把这一后端规则自动推广成所有API硬件实现。

三角域可按内部因子形成环，再用各边外部因子连接边界。具体拓扑和退化处理以目标API规范为准；应用只依赖域坐标、因子和一致共享边。

OpenGL的equal、fractional_even与fractional_odd分别向对应整数段数约束。fractional模式有少量短段参与连续过渡，短段长度和位置由规范决定，不能把“分数段数”直接当作世界距离。

## 验证方法

- 线框模式下拉近拉远相机，观察细分因子是否连续变化，`integer` 模式应能看到整排新顶点突现。
- 检查相邻 Patch 边界是否出现裂缝，同时检查因子、分割模式、边端点、位移UV与mip是否一致。
- 在帧捕获中查看 Domain Shader 调用次数与输出图元数，确认与预期细分因子相符。
- 在线性三角面求值模式中把位移强度归零，检查生成点仍落在原三角面；采用Phong或其他曲面求值时，先把曲面混合强度也归零。
- 统计输出三角形的平均屏幕面积；大量亚像素三角形提示检查细分是否过密，再结合轮廓与位移误差决定能否减少。

## 相关主题

**试一试**　两块地面共用一条边，仅让端点高度相同，为什么中间还有缝？

> [!question]- 展开看推理
> 两边的细分点和位移采样可能不同。先匹配共享边的切分规则，再比较对应位置的实际高度。

[[00_知识库说明/知识地图#网格与远景细节|返回专题，选择其他读法]]

- [[08_几何与网格/LOD选择|LOD选择]]、[[08_几何与网格/Heightfield地形|高度场地形]]、[[15_资产与工具管线/程序化资产生成|程序化资产生成]]、[[08_几何与网格/植被包裹法线|植被包裹法线]]、[[15_资产与工具管线/WFC|WFC]]
- [[06_纹理技术/视差映射|视差映射]]
- [[02_GPU与光栅化管线/光栅化可见性|光栅化可见性]]
- [[02_GPU与光栅化管线/Geometry Shader|Geometry Shader]]、[[02_GPU与光栅化管线/Stream Output|Stream Output]]
- [[26_GPU驱动与虚拟几何/GPU-Driven Rendering|GPU-Driven Rendering]]
- [[10_VFX与模拟/水面与海洋渲染|水面与海洋渲染]]

[示例检查](../examples/revision_06_08/verify.py) 中的 `phong_point` 用顶点、共面三角形和倾斜法线检查曲面求值。`domain.hlsl` 的 `DSMain` 已单独通过 DXC `ds_6_0` 编译。要看到位移，还需接入 Hull 阶段、绑定高度图并绘制。

## 参考资料

- [Boubekeur与Alexa，Phong Tessellation](https://perso.telecom-paristech.fr/boubek/papers/PhongTessellation/PhongTessellation.pdf)：2008论文第3节、公式(3)—(4)，切平面正交投影与重心混合。
- [Microsoft，Tessellation Stages](https://learn.microsoft.com/en-us/windows/win32/direct3d11/direct3d-11-advanced-stages-tessellation)：Hull/Tessellator/Domain职责和分割范围。
- [Unity6.0，GPU feature requirements](https://docs.unity3d.com/6000.0/Documentation/Manual/SL-Pragma-require.html)：tessellation与tesshw能力要求。
- [UE5渲染技术简介：Nanite篇](https://zhuanlan.zhihu.com/p/382687738)：用 cluster 层级替代固定细分单元的虚拟化思路。
- [风格化场景全流程学习记录：地形与材质](https://zhuanlan.zhihu.com/p/515603213)：位移高度图与材质分层在实际项目中的配合方式。
