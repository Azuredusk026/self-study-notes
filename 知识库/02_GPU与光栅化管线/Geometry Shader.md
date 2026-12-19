# Geometry Shader

*[[00_知识库说明/知识地图#着色器与绘制状态|着色器与绘制状态专题]]　·　入门读 [[03_Shader编程/Shader接口与数据流|着色器接口与数据流]]*

要在模型上画一层等宽的三角形线框，每个像素都得知道自己离最近的边有多远。难处在于，同一个顶点常被好几个三角形共用。它在这片三角形里离对边两像素，在另一片里可能离对边十像素。把"离边距离"塞进顶点属性是行不通的：顶点根本不知道自己在下一片三角形里要回答哪个问题。

**几何着色器**（Geometry Shader，GS）一次能看到一个完整图元。它可以给这个三角形单独算出三条高，再把距离交给光栅器插值。它也能改变输出形状，例如把一个点展开成广告牌。这正是它与顶点着色器的本质区别：顶点阶段看单个顶点，几何阶段看整个图元，因此能做出"每片三角形各算各的"这类判断。

全文的约定是：输入/输出图元在原语拓扑层面统一（点、线、三角形、条带、列表、邻接），输出的位置必须是**齐次裁剪空间**坐标，插值发生在光栅化阶段；`maxvertexcount(N)` 里的 $N$ 是单次调用的输出顶点上限，D3D10 起还额外限制每次调用最多写出 1024 个 32 位标量；屏幕空间距离一律用 `noperspective` 插值，因为它要求按屏幕线性而非透视校正。

沿着"一次调用能看到什么—能发出什么—代价在哪"的顺序，全文依次拆解四个问题：

1. **同一个顶点在两个三角形里给出两个不同的距离**：为什么必须由 GS 用两倍面积除以边长现算三条高，而不是让 VS 提前算好。
2. **三顶点条带为什么会正反不一致**：相邻三角形绕序天然交替，接口语义按三角形序号交替调整，条带重启又怎样让第二张广告牌不连到第一张。
3. **两张广告牌变成六个三角形**：`RestartStrip()` 在 `A3` 之后的那一次调用究竟在装配器上做了什么事。
4. **为什么整片草地不该用 GS 做**：`maxvertexcount` 的静态资源预留、输出顺序重排压力，与实例化、Compute + 间接绘制、Mesh Shader 的取舍。

## 几何着色器的编程模型

几何着色器由 Direct3D 10 引入，随后进入 OpenGL 3.2 核心规范。它位于顶点着色器（或曲面细分）之后、光栅化之前，是可选阶段。

与顶点着色器的本质差异有两条：

- **输入单位是图元**。每次调用拿到一个完整图元的顶点数组：三角形 3 个、线段 2 个、点 1 个；带邻接信息时更多；
- **输出数量可变**。一次调用可以输出 0 到 N 个顶点，组成新的图元流。

```mermaid
flowchart LR
    Front["VS / Tessellation 输出<br/>(按完整图元装配)"] --> GS["Geometry Shader<br/>(单次输入 1 图元, 上限 maxvertexcount)"]
    GS -->|"0 顶点 (图元剔除)"| Drop["丢弃图元"]
    GS -->|"Append 与 RestartStrip"| Stream["PointStream / LineStream / TriangleStream<br/>(按输入顺序重排输出)"]
    Stream -->|"可选截留"| SO["Stream Output 缓冲"]
    Stream -->|"齐次裁剪空间顶点"| Rast["裁剪、透视除法与光栅化<br/>(属性插值)"]
```

### 从输入三角形到输出条带

HLSL 用输入数组接收三个顶点，用 `TriangleStream` 逐个发出顶点。

```hlsl
// @title: HLSL 几何着色器骨架 | 一次看 3 顶点，逐个 Append
[maxvertexcount(N)]
void GSMain(triangle VS_OUT input[3], inout TriangleStream<GS_OUT> outStream)
{
    // 可读取 input[0..2]，拥有整个三角形的上下文
    // 按需发射 0..N 个顶点
    outStream.Append(v);
    outStream.RestartStrip();
}
```

GLSL 在 `layout` 里指定输入图元、输出拓扑和上限。

```glsl
// @title: GLSL 几何着色器骨架 | layout 声明输入图元与最大顶点数
layout(triangles) in;
layout(triangle_strip, max_vertices = N) out;

void main() {
    gl_Position = f(gl_in[0].gl_Position);
    EmitVertex();
    EndPrimitive();
}
```

- `[maxvertexcount(N)]` 声明单次调用输出顶点的最大值，供编译器与硬件按最坏情况预留资源；
- 输出通过流类型表达：`PointStream`、`LineStream`、`TriangleStream`。线条与三角形的输出拓扑只有带（strip）形式；需要列表语义时用 `RestartStrip` 逐段切分。条带末端顶点数不足以构成图元的部分会被丢弃；
- 输出顶点的位置必须已经变换到齐次裁剪空间。顶点属性插值发生在光栅化阶段，几何着色器输出的每个顶点属性就是插值端点；
- 几何着色器阶段缺少屏幕空间导数信息，纹理采样需使用显式 mip 级别（如 `SampleLevel`）、显式梯度或 `Load`。

### 图元拓扑

GS 的输入类型要和前一阶段输出的图元一致。普通绘制可以提交点列表、线列表、线条带、三角形列表或三角形带。启用曲面细分后，输入装配阶段接收控制点组成的 patch，GS 接收细分生成的点、线或三角形。

列表与带的区别在顶点复用方式。三角形列表每三个顶点组成一个独立三角形；**三角形带**中每个后续顶点都与前两个顶点组成新三角形，$N$ 个顶点最多构成 $N-2$ 个三角形，退化图元和条带重启另计。索引三角形列表也能复用顶点；条带是否节省带宽或处理取决于索引排列、缓存和输出接口。

**绕序**。三角形带中相邻三角形共享边，顶点顺序天然交替，导致奇数位置与偶数位置的三角形绕序相反。图元装配规则按三角形序号交替调整有效绕序，使一个连续条带的正面方向保持一致；该规则定义的是接口语义，硬件只需保证正面判定结果等价，具体索引组织方式由微架构决定。

**邻接图元**。`lineadj`（4 顶点：线段本体加两端邻点）与 `triangleadj`（6 顶点：三角形本体加三条边的对顶点）只为几何着色器提供邻接信息，邻接顶点不会被绘制；即使管线没有启用几何着色器，邻接顶点也不会出现在画面上。轮廓检测等算法依赖这一输入形态。

在一次 GS 调用里画两张互不相连的广告牌，依次追加 `A0 A1 A2 A3 B0 B1 B2 B3`。第一个 B 顶点写出时，装配器还记着 A2 和 A3。把三角形按所用顶点分组，先忽略绕序，就能找到横跨两张牌的长三角形。

```text
连续追加    A0 A1 A2   A1 A2 A3   A2 A3 B0   A3 B0 B1   B0 B1 B2   B1 B2 B3
切开条带    A0 A1 A2   A1 A2 A3                         B0 B1 B2   B1 B2 B3
```

*在 A3 后调用 `RestartStrip()`，装配下一片时从 B0 重新攒够三个点。*

两种写法都调用八次 `Append`，`maxvertexcount(8)` 足以容纳这两张牌。抓帧看到六个三角形时，先检查两张牌之间的条带重启是否执行。分别由两次 GS 调用输出时，每次调用自然从新条带开始。

## 几何着色器的应用

线框只需要为原来的顶点补上距离，广告牌和曲线则需要生成新顶点。

先只画 [[02_GPU与光栅化管线/光栅化与属性插值|方格纸上的直角三角形]]。底边在 $y=0$，顶点 C 在 $y=8$。给两个底角写 0，给 C 写 8，沿屏幕线性插值。底边上方第一排像素中心得到 0.5，第二排得到 1.5。用小于 1 的条件挑出底边，正好留下第一排。

再把 C 降到 $y=4$。若仍给它写 8，第一排就会读到 1，原来的线消失了。每片三角形都得从自己的三个屏幕位置算高度。先把这一条边画对，再为另外两条边各留一个分量，取三者最小值就能沿整圈画线。

### 线框渲染：逐片元到边距离

在屏幕空间计算三条边长和两倍面积。两倍面积除以边长就得到对边上的高。给三个角点分别写入一个非零分量，插值后每个分量都表示到一条边的距离。

```hlsl
// @title: 线框距离 | 两倍面积除边长 = 三条高，noperspective 输出
[maxvertexcount(3)]
void GS(triangle VS_IN p[3], inout TriangleStream<GS_OUT> triStream)
{
    // 顶点已是裁剪空间坐标：先做透视除法到 NDC，再映射到屏幕像素
    float2 p0 = screenSize * (p[0].positionCS.xy / p[0].positionCS.w * 0.5 + 0.5);
    float2 p1 = screenSize * (p[1].positionCS.xy / p[1].positionCS.w * 0.5 + 0.5);
    float2 p2 = screenSize * (p[2].positionCS.xy / p[2].positionCS.w * 0.5 + 0.5);

    float2 e0 = p2 - p1, e1 = p2 - p0, e2 = p1 - p0;
    float area = abs(e1.x * e2.y - e1.y * e2.x);
    float3 d = float3(area / length(e0), area / length(e1), area / length(e2));
    // GS_OUT.edgeDistance必须声明为 noperspective float3
    for (int i = 0; i < 3; ++i) {
        GS_OUT o;
        o.positionCS = p[i].positionCS;
        o.edgeDistance = float3(0, 0, 0);
        o.edgeDistance[i] = d[i];
        triStream.Append(o);
    }
}
```

以屏幕三角形(0,0)、(4,0)、(0,3)为例，两倍面积为12，三条对边长度为5、3、4，对应三个顶点高度为2.4、4、3。把距离属性分别写为(2.4,0,0)、(0,4,0)、(0,0,3)，重心位置用屏幕线性权重各1/3插值得到(0.8,1.3333,1)。其最小值0.8就是到斜边的垂直距离。

片元着色器取三个距离的最小值，在线宽附近平滑衰减。这里的单位是屏幕像素，所以距离要用 `noperspective` 插值。用于光栅化的 `positionCS` 仍保留透视除法前的齐次位置。

### 广告牌：点扩展为四边形

**广告牌**（Billboard）要求一个面片始终朝向相机。把每个广告牌存成一个点，几何着色器在 GPU 端把它扩展为两个三角形组成的四边形，CPU 每帧只需提交点列表，省去 CPU 端重建与回写顶点缓冲的开销。

下面以世界空间的中心点、半宽和半高生成四个角点。世界上方向固定，水平方向由相机位置决定。

```hlsl
// @title: 点 → 面向相机的四边形 | 压平视方向 y 分量得到水平右向量
[maxvertexcount(4)]
void GS(point VS_IN input[1], inout TriangleStream<GS_OUT> triStream)
{
    float3 up = float3(0, 1, 0);
    float3 look = GetWorldSpaceViewDir(input[0].positionWS);
    look.y = 0.0;
    float lookLengthSq = dot(look, look);
    look = lookLengthSq > 1e-8 ? look * rsqrt(lookLengthSq) : float3(0, 0, 1);
    float3 right = cross(up, look);

    float2 corners[4] = { float2(-1,-1), float2(1,-1), float2(-1,1), float2(1,1) };
    for (int i = 0; i < 4; ++i) {
        float3 posWS = input[0].positionWS
                     + right * corners[i].x * halfWidth
                     + up * corners[i].y * halfHeight;
        GS_OUT o;
        o.positionCS = TransformWorldToHClip(posWS);
        o.uv = corners[i] * 0.5 + 0.5;
        triStream.Append(o);
    }
}
```

`look.y = 0` 是圆柱与球面广告牌的分界：压平视方向的竖直分量后，`right` 只随水平朝向变化，面片不俯仰。观察方向与世界上方向接近平行时 `look` 退化，需要另行处理。用 `SV_PrimitiveID` 作为索引采样纹理数组，可以让同一批点呈现不同外观。

### 法线可视化与调试几何

对每个三角形或每个顶点生成一条短线段表示法线，是检查法线数据的直接手段。线起点取三角形重心或顶点位置，终点沿法线偏移固定长度，用 `LineStream` 输出。这类调试几何放在独立的渲染通道中，配合图层或渲染队列与正常绘制区分。

### 视距驱动的曲线细分

折线段太少，靠近曲线就能看到折角。下面用 `lines_adjacency` 传入四个控制点，按观察距离选择三次贝塞尔曲线的分段数。控制点使用同一坐标系，64 个输出顶点最多连成 63 段。

三次贝塞尔求值 `bezier3(t,P0,P1,P2,P3)` 的完整定义是 $(1-t)^3P_0+3(1-t)^2tP_1+3(1-t)t^2P_2+t^3P_3$，输入t在[0,1]，输出仍是视空间位置。t为0和1时分别得到首尾控制点。下列片段省略属性接口及uniform声明：

```glsl
// @title: 视距驱动的贝塞尔细分 | 按中点距离选分段数，上限 63 段
layout(lines_adjacency) in;
layout(line_strip, max_vertices = 64) out;

void main() {
    vec3 mid = bezier3(0.5, P0, P1, P2, P3);
    float w = clamp((length(mid) - minDist) / (maxDist - minDist), 0.0, 1.0);
    int segments = clamp(int(round(mix(float(maxSeg), float(minSeg), w))), 1, 63);

    for (int i = 0; i <= segments; ++i) {
        gl_Position = proj * vec4(bezier3(float(i) / segments, P0, P1, P2, P3), 1.0);
        EmitVertex();
    }
    EndPrimitive();
}
```

贝塞尔曲线完全由控制点决定，对控制点做仿射变换曲线形状同步保持，因此控制点只需在顶点着色器变换一次，几何着色器直接在变换后的控制点上求值。

用曲线中点距离选择段数只是启发式：同一视距下，投影尺度和曲率仍会改变屏幕误差。质量要求更高时可按投影后的曲线与弦之间的偏差细分，并限制最大输出量。规模化的规则细分还可采用专用曲面细分阶段。

### 草地：两个阶段的组合

大规模草地演示常把两个阶段串起来用：曲面细分负责增密（把地面网格细分出大量顶点，按细分后的图元选择草叶基点），几何着色器负责成形（把每个细分出的图元扩展成一根弯曲的草叶）。

一根草叶的生成按执行顺序是若干几何操作的组合：

1. 以基点位移哈希为种子，用轴角公式构造三个旋转矩阵：朝向随机旋转、弯曲随机旋转与风力旋转（风力纹理在域着色器阶段用显式 mip 采样后传递，因为细分与几何阶段都没有屏幕导数）；
2. 由法线、切线、副切线建立切空间到世界的变换，与三个旋转矩阵依次相乘，得到这根草的完整姿态矩阵；
3. 沿高度分若干段，每段输出左右两个顶点形成条带：宽度随高度线性收窄，前向弯曲量按 $t^{curve}$ 增长，幂指数控制弯曲形状；
4. 对高度场地面，在每个顶点的水平位置采样地面高度，限制该顶点不低于地面。固定高度只适用于水平平面；悬崖与悬挑表面需要另外的碰撞表示，顶点约束也不能保证整片三角形均不穿透。

曲面细分器产生参数域采样点，域着色器求出位置，几何着色器再按图元生成叶片。两级放大量相乘后，应预算输出顶点、覆盖面积和阴影重复绘制。可与实例化叶片、计算着色器生成方案在相同草密度和画质下比较，性能结论由目标设备测量决定。

## 几何着色器的执行成本

每个图元调用一次，输出数量和属性宽度一起影响吞吐。可以分别改变输入图元数、声明的最大顶点数和实际发出的顶点数，观察哪一项更敏感。

- 不同调用输出的顶点数差异很大时，同批执行的通道可能相互等待。管线还要维持规定的图元顺序。
- `maxvertexcount` 影响输出资源的预留。Direct3D 10 每次调用最多输出 1024 个 32 位标量，增加属性会减少可发出的顶点数。
- 输入网格可以按索引复用顶点着色结果。相邻图元分别生成同一个位置时，GS 输出流中仍要写两次。

| 几何生成方案 | 处理粒度 | 输出与资源约束 | 缓存与执行特征 | 适用场景 |
|---|---|---|---|---|
| Geometry Shader | 单个完整图元 | 须静态声明 `maxvertexcount`，D3D10 单次上限 1024 个 32 位标量，按输入顺序重排 | 新顶点跳过后变换缓存；缺少线程组 barrier 协作 | 轮廓检测、少量线框/法线调试、有限放大的局部几何 |
| 硬件实例化 (Instancing) | 预制网格实例 | 网格拓扑固定，逐实例差异经实例缓冲或参数表传入 | 复用索引与后变换缓存，硬件执行批次均衡 | 大量广告牌、重复植被或结构一致的粒子面片 |
| Compute Shader + 间接绘制 | 线程组并行 | 输出写入通用缓冲，借助前缀和分配槽位与间接参数驱动绘制 | 支持共享内存与线程组同步，规避前端顺序重排压力 | 大规模程序化网格、粒子系统与密集草地生成 |
| Mesh Shader | Meshlet 任务块 | 单组输出顶点数与图元数受工作组局部存储约束 | 线程组内协同完成图元剔除与装配，替代固定输入前端 | 支持现代管线的桌面与主机端高密度动态几何 |

给已有模型补距离或法线时，逐图元处理很方便。若要绘制整片草地，可以让同一份叶片网格反复实例化，或由计算着色器先生成可见叶片列表。

## 相关主题

**接着读**　[[02_GPU与光栅化管线/Stream Output|流输出]]　·　[[00_知识库说明/知识地图#着色器与绘制状态|回到专题自测]]

- [[08_几何与网格/Billboard|Billboard]]
- [[08_几何与网格/Tessellation与位移|曲面细分与位移]]
- [[02_GPU与光栅化管线/Stream Output|Stream Output]]

**试一试**　一次 GS 调用里先后追加两张广告牌各四个顶点，`maxvertexcount(8)` 也够用，为什么抓帧却看到六个三角形？

> [!question]- 展开看推理
> 因为两张牌之间没有调用 `RestartStrip()`。装配器在写出 B0 时仍记着 A2 和 A3，于是多出 `A2 A3 B0` 和 `A3 B0 B1` 两个横跨两张牌的长三角形，加上各自的两个共六个。

## 参考资料

- [Microsoft HLSL Append](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/dx-graphics-hlsl-so-append)
- [Microsoft Geometry-Shader Stage](https://learn.microsoft.com/en-us/windows/win32/direct3d11/geometry-shader-stage)
- [Fabian Giesen: A trip through the Graphics Pipeline](https://fgiesen.wordpress.com/2011/07/09/a-trip-through-the-graphics-pipeline-2011-index/) 说明几何阶段在硬件前端中的位置与顺序约束。
- [从零开始软光栅04.在MVP之后 | 裁剪、三角形光栅化与深度测试](https://zhuanlan.zhihu.com/p/574019773) 对照理解 GS 输出为何必须是齐次裁剪空间位置。
