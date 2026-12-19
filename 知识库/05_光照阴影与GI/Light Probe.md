# Light Probe

*[[00_知识库说明/知识地图#间接光与环境遮蔽|间接光与环境遮蔽专题]]　·　入门读 [[05_光照阴影与GI/GI方案选择|全局光照方案选择]]*

角色从窗边走到背光的走廊，白衬衫怎样逐渐暗下来？同一位置的肩膀朝上、胸口朝前，又为什么会有不同的亮度？这两个问题里藏着一个常见的误解：很多人以为探针存的是「这个位置有多亮」的一个标量，于是拿它乘上去就完事——那样衬衫只会整体变暗，肩膀和胸口不会有差别。事实上探针存的是**入射光的方向分布**，空间插值决定「周围有什么光」，法线求值才决定「表面接收其中多少」。

**Light Probe**（光照探针）把这两步分开：先在角色所在位置插值附近探针记录的光照，再按每块表面的法线求出它接收的光。全文约定世界空间 $+Y$ 朝上，存储用线性 HDR 数值（普通 8 位 RGBA 装不下大于 1 的辐射值），探针按 $l=0,1,2$ 三阶共 9 项实球谐基存储、系数已预先卷积余弦核，所以按法线求出的值直接就是辐照度 $E$，Lambert 材质再乘 $\rho/\pi$。

抛开数学，这条插值链路里会依次冒四个技术关节：

1. **每个探针要花多少字节**：为什么恰好是 27 个浮点数、为什么可以排成 7 个 `float4`，以及两种内存布局为什么不能互换。
2. **八个角点怎么连线**：三线性权重如何从网格坐标拆成三段小数，权重和恒为 1 保证了什么。
3. **薄墙两侧的漏光**：距离最近的探针可能在隔壁房间，加权后为什么必须重新归一化，而不是直接乘 0。
4. **先插值还是先求值**：点积的分配律允许把顺序调换，但 `max(irradiance, 0)` 这一行钳位会打破两条路径的一致性。

## 低频光照表示

漫反射会把半球内许多方向的来光加在一起。窗格等细节被平滑后，只要少量球谐（SH）系数就能保留主要的明暗和色彩变化。若想在衬衫上看到清晰的窗格投影，还需要直接光的阴影信息。这也解释了为什么探针永远配着实时直射光一起用：它只负责低频那一半。

### 存储与运行时读取

探针捕获线性HDR方向光照后，按 [[01_数学与采样/球谐光照|球谐光照]] 投影并卷积。运行时插值的是同一基底下的系数，空间有效性由探针系统保存。

保留 $l=0,1,2$ 三个频带时，共有 $1+3+5=9$ 个 SH 基函数。RGB 各保存 9 个系数，27 个浮点数按约定的基函数顺序排列，引擎通常打包成若干个 float4 传入 Shader。存储27个32位浮点数时，每个探针的原始系数占108字节，尚未计索引、对齐和可见性数据。均匀网格查询简单；稀疏布局可按光照变化密度分配探针，但会增加寻址与插值成本。空旷区域也可能有细窄光束，密度应按误差与活动范围确定。

加上一个浮点有效性标记，恰好可以排成 7 个 `float4`，每个探针共 112 字节。下例的系数已卷积余弦核，按世界空间法线 `normalWS` 求出的值是辐照度。

*16 字节对齐 SH9 打包结构与余弦卷积辐照度求值（HLSL 片段）*

```hlsl
// @title: SH9 探针打包与求值 | 7 个 float4 覆盖 27 个系数 + 1 个有效性标记
struct PackedSH9Probe {
    float4 r0, r1; // R 通道 SH 系数 cR[0..7]
    float4 g0, g1; // G 通道 SH 系数 cG[0..7]
    float4 b0, b1; // B 通道 SH 系数 cB[0..7]
    float4 tail;   // (cR[8], cG[8], cB[8], validity)
};

float3 EvaluateSH9Irradiance(PackedSH9Probe p, float3 normalWS) {
    float3 n = normalize(normalWS);
    float4 b0 = float4(0.282095, 0.488603 * n.y, 0.488603 * n.z, 0.488603 * n.x);
    float4 b1 = float4(1.092548 * n.x * n.y, 1.092548 * n.y * n.z,
                       0.315392 * (3.0 * n.z * n.z - 1.0), 1.092548 * n.x * n.z);
    float b8 = 0.546274 * (n.x * n.x - n.y * n.y);
    float3 irradiance;
    irradiance.r = dot(p.r0, b0) + dot(p.r1, b1) + p.tail.x * b8;
    irradiance.g = dot(p.g0, b0) + dot(p.g1, b1) + p.tail.y * b8;
    irradiance.b = dot(p.b0, b0) + dot(p.b1, b1) + p.tail.z * b8;
    return max(irradiance, 0.0); // 钳位 3 阶截断振铃产生的负值
}
```

烘焙时先确认 Cubemap 保存的是线性 HDR 数据。普通 8 位归一化 RGBA 格式不能直接保存大于 1 的辐射值，需使用浮点格式或明确的 HDR 编码。

把探针放进单位白色环境，按这里的约定，任意方向的辐照度都应接近 π。再让环境只从上方照亮，朝上的表面应比朝下的亮。前者能看出余弦卷积和归一化的差异，后者能发现基函数顺序或符号错误。

## 三线性 Probe 插值

在走廊中间，最近的八个探针通常都能用。靠近薄墙时，距离最近的探针可能在隔壁房间。此时位置只能给出初始权重，是否让这个探针参与插值还取决于墙体遮挡。

```mermaid
flowchart LR
    Cap["线性 HDR Cubemap 捕获"] --> Proj["SH9 投影与余弦卷积\n(每探针 27 float / 108 字节)"]
    Proj --> Grid["世界坐标转网格单元\n(浮点 Clamp 后取整)"]
    Grid --> W8["计算 8 角点三线性权重"]
    W8 --> Vis["乘以有效性或墙体可见性权重"]
    Vis --> Check{"有效权重和为正"}
    Check -->|"是"| Norm["权重重归一化并合并 SH9 系数"]
    Check -->|"否"| Fall["使用环境回退值"]
    Norm --> Eval["按表面法线求值辐照度\n(Lambert: albedo * E / pi)"]
    Fall --> Eval
```
*若一个探针在墙后，降低它的权重后还要重新分配其他探针的权重，避免墙边忽然变暗。*

这张图的重点是最后那两步归一化和回退：整条链路上，最容易被漏掉、也最容易造成「墙边莫名发黑」的就是它们。先看无遮挡的规则网格。将 `positionWS` 减去网格原点 `gridOriginWS`，再除以单元尺寸 `cellSize`。整数部分定位单元，小数部分给出沿三条轴的插值比例。

*规则网格八角点三线性 SH9 探针插值（HLSL 片段）*

```hlsl
// @title: 八角点三线性 SH9 插值 | 紧凑 float3 布局，X 方向探针相邻
struct SH9 { float3 c[9]; };
StructuredBuffer<float3> ProbeCoefficients : register(t0);

SH9 InterpolateProbes(float3 positionWS, float3 gridOriginWS,
    float3 cellSize, uint3 gridSize)
{
    float3 grid = (positionWS - gridOriginWS) / cellSize;
    grid = clamp(grid, float3(0,0,0), float3(gridSize)-1.0);
    int3 baseCell = min((int3)floor(grid), int3(gridSize)-2);
    float3 t = saturate(grid - float3(baseCell));
    SH9 sh;
    for (uint k=0; k<9; ++k) sh.c[k]=0.0;
    for (uint corner=0; corner<8; ++corner) {
        int3 bit = int3(corner&1, (corner>>1)&1, (corner>>2)&1);
        float3 w = lerp(1.0-t, t, float3(bit));
        float weight = w.x*w.y*w.z;
        uint3 index = uint3(baseCell+bit);
        uint probe = index.x + gridSize.x*(index.y+gridSize.y*index.z);
        for (uint k=0; k<9; ++k)
            sh.c[k] += ProbeCoefficients[probe*9+k] * weight;
    }
    return sh;
}
```

这里改用紧凑布局，每个探针连续存 9 个 `float3`，步长 12 字节，X 方向的探针相邻。上面的 7 个 `float4` 不能原样绑定到这个缓冲。插值后按 [[01_数学与采样/球谐光照|球谐光照]] 中的同一组实基求辐照度，Lambert 材质再乘反照率并除以 π。

网格外的位置先在浮点域钳到边界，再转整数，因此越过边界后会一直沿用边缘的光照。位置和原点应为有限值，单元尺寸取正值且单位一致。`gridSize` 每维在 2 到 2²⁴ 之间，9 倍探针总数应能用 32 位无符号索引表示，缓冲容量也要容纳这些系数。

八角权重相加为 `(1-t.x+t.x)*(1-t.y+t.y)*(1-t.z+t.z)=1`，因此常量场保持不变，线性场在单元内可精确重建。简单三线性插值会穿过墙体漏光，可见性或有效性权重加入后，应对剩余权重重新归一化；总权重为零时使用明确回退，不能除以零。距离可见性估计见 [[05_光照阴影与GI/动态GI|动态GI]]。把物体沿单元边界缓慢移动，亮度应连续；出现格子跳变时先检查索引 Clamp 和八角权重和是否为 1。

取单元局部坐标t=(0.25,0.5,0.75)，八角权重按x最快顺序为`[0.09375,0.03125,0.09375,0.03125,0.28125,0.09375,0.28125,0.09375]`，总和1。若某一SH系数在z=0四角均为2、z=1四角均为6，插值系数为`0.25*2+0.75*6=5`。其余八项也用同样权重，最后才在表面法线求值。

若z=1四角因隔墙被判无效，剩余权重总和为0.25，重新归一化后结果回到2；直接乘有效标记却不归一化会得到0.5，错误地把无效探针表现为吸收光能。全部无效时没有足够数据插值，应走回退。

探针很多时，可以把求值和插值的顺序调换吗？固定表面法线，把九个基函数连同卷积因子记成向量 $b$，第 $i$ 个探针的系数记成 $c_i$。若九个系数共用一组角点权重 $w_i$，利用点积对加权和的**分配律**，可以得到

$$
b\cdot\left(\sum_i w_i c_i\right)=\sum_i w_i(b\cdot c_i).
$$

同一位置要试多根法线，可以先混合一次系数。只求一根法线时，也可以逐探针点乘再累加。注意前面函数末尾的 `max(irradiance, 0.0)`。取两个等权探针，某通道求值分别为 −0.2 和 0.6。先混合再钳制得到 0.2，分别钳制再混合却得到 0.3。把这行移到加权求和之后，两条路径就能对齐。

## 验证方法

如果衬衫在门口跳亮，先停住角色转动法线，再固定法线穿过门口。前者隔离方向重建的误差，后者更容易暴露空间插值的问题。

| 问题现象 | 典型根因 | 排查与诊断视图 | 工程应对机制 |
|---|---|---|---|
| 墙体两侧漏光 | 探针跨墙插值或探针落入墙体内部 | 输出有效标记与深度可见性，薄墙两侧放置纯白球 | 乘以可见性或有效权重，剔除墙内无效探针 |
| 墙边区域异常偏暗 | 屏蔽无效探针后直接乘 0，缺少剩余权重归一化 | 输出八角有效权重总和，检查总和是否低于 1 | 对剩余有效权重按总和重归一化，总和为 0 时走回退 |
| 跨单元边界亮度跳变 | 网格索引越界截断异常或权重和偏离 1 | 沿单元边界平移纯白球，核对 `baseCell` 与权重和 | 浮点域先钳位再转整数，`baseCell` 上限设为 `gridSize - 2` |
| 整体亮度错误或方向反转 | SH 基函数顺序、符号、归一化常数或余弦卷积约定不一致 | 用单位白色环境和单方向光逐项核对重建值 | 让烘焙与着色使用相同的 SH 基底和余弦卷积约定 |
| 锐利方向光与高频阴影缺失 | 3 阶 9 项 SH 仅保留低频分量 | 与同位置完整烘焙或更高阶数结果逐项对比 | 由实时直接光阴影或动态 GI 承担高频方向项 |

把八个角点的三线性权重 `trilinearW` 乘以各自的可见性 `visMask`。剩余权重过小时，改用环境辐照度 `fallbackIrradiance`。这样角色走进没有可用探针的位置时，仍有确定的光照。

*八角有效权重重归一化与漏光失效诊断（HLSL 示例）*

```hlsl
// @title: 权重诊断视图 | 叠加层显示有效权重和比例，回退时标红
float3 DiagnoseProbeWeights(
    float trilinearW[8], float visMask[8], float3 cornerIrradiance[8],
    float3 fallbackIrradiance, bool showDiagnosticOverlay)
{
    float weightSum = 0.0;
    float3 accum = 0.0;
    [unroll]
    for (uint i = 0; i < 8; ++i) {
        float w = trilinearW[i] * saturate(visMask[i]);
        weightSum += w;
        accum += cornerIrradiance[i] * w;
    }
    bool useFallback = (weightSum <= 1e-5);
    float3 resolved = useFallback ? fallbackIrradiance : (accum / weightSum);
    if (!showDiagnosticOverlay)
        return resolved;

    // 诊断编码：红=触发全失效回退，黄->绿=有效权重和比例，供薄墙与边界排查
    return useFallback ? float3(1.0, 0.0, 0.0)
        : lerp(float3(1.0, 0.85, 0.0), float3(0.0, 0.85, 0.2), saturate(weightSum));
}
```

可用[权重算例](../examples/mechanisms/completion_reference.py)复算单元内的插值，再用[仿射光照场](../examples/revision/test_gi.py)对照角点选择和连续性。

## 相关主题

**试一试**　肩膀和胸口采到同一组光照系数，为什么亮度仍然能不同？

> [!question]- 展开看推理
> 探针还保存入射方向的信息。用不同朝向的法线求值，会得到不同的漫反射照明。

[[00_知识库说明/知识地图#间接光与环境遮蔽|返回专题，选择其他读法]]

- [[01_数学与采样/球谐光照|球谐光照]]
- [[04_光照模型与PBR/IBL|IBL]]
- [[05_光照阴影与GI/Lightmap|Lightmap]]
- [[05_光照阴影与GI/Reflection Probe|Reflection Probe]]
- [[05_光照阴影与GI/动态GI|动态GI]]

## 参考资料

- [[01_数学与采样/球谐光照|球谐光照]]：9项基底、投影与余弦卷积的公式和原始资料。
- [Majercik 等：DDGI 算法说明](https://morgan3d.github.io/articles/2019-04-01-ddgi/algorithm.html)：空间探针的辐照度查询及可见性需求。
- 知乎专栏，《[物理的全局光照实现：PRT与球谐/IBL](https://zhuanlan.zhihu.com/p/398821283)》：球谐投影、余弦卷积与预计算辐射传输的推导来源。
