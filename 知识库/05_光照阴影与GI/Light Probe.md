# Light Probe

角色走出阴影，不能直接读取墙面的Lightmap。Light Probe在空间点保存低频光照，角色根据位置插值这份表示。系数重建与墙体可见性不同，漏光往往来自探针无效或跨墙插值。

## 低频光照表示

Light Probe 在离散空间点保存低频环境光，常用 SH 表示。动态物体根据位置插值附近 Probe，再按表面法线求光照。

Probe 的主要工程难题集中在布点、可见性与表达能力上：

- Probe 放在墙内会记录错误环境；
- 墙两侧插值会漏光；
- 光照突变处需要更合理分布；
- 角色活动范围以外的 Probe 没有价值；
- 低阶 SH 不能表达锐利方向光和高频阴影。

### 存储与运行时读取

探针捕获线性HDR方向光照后，按 [[01_数学与采样/球谐光照]] 投影并卷积。运行时插值的是同一基底下的系数，空间有效性由探针系统保存。

保留 $l=0,1,2$ 三个频带时，共有 $1+3+5=9$ 个 SH 基函数。RGB 各保存 9 个系数，27 个浮点数按约定的基函数顺序排列，引擎通常打包成若干个 float4 传入 Shader。存储27个32位浮点数时，每个探针的原始系数占108字节，尚未计索引、对齐和可见性数据。均匀网格查询简单；稀疏布局可按光照变化密度分配探针，但会增加寻址与插值成本。空旷区域也可能有细窄光束，密度应按误差与活动范围确定。

以下 HLSL 机制片段给出 16 字节对齐的 7 个 `float4` 打包结构（含 27 个已卷积余弦核的线性 HDR 球谐系数与 1 个有效性标量）以及按世界空间单位法线 `normalWS` 求值漫反射辐照度的最小参考实现：

```hlsl
// @title: 16 字节对齐 SH9 打包结构与余弦卷积辐照度求值 | HLSL 机制片段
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

迁移球谐系数时再核对基函数顺序、符号和归一化常数，以及是否已经卷积余弦核。约定不一致会导致亮度缩放或光照方向错误。用单位白色环境和单方向光分别验证。

验证方法是在 Probe 影响区域放一个纯白漫反射球，与同位置的完整烘焙结果对比。低频部分应基本一致；高频方向的差异可能来自阶数截断，也可能来自采样或编码错误；可提高阶数、固定输入逐项比较来区分。

## 三线性 Probe 插值

Light Probe 从离线捕获投影到运行时着色查询的数据流如下，请重点追踪网格钳位、8 角点有效权重与全失效回退分支：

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
*Fig. 01 · 流程图：Light Probe 离线 SH9 投影与运行时三线性插值、可见性重归一化数据流。*

规则网格内的着色点输入世界空间坐标 `positionWS`、网格原点 `gridOriginWS`、单元尺寸 `cellSize`（长度单位一致）与维度 `gridSize`，先转为 Probe 网格坐标再对包围它的八个 Probe 做三线性插值，输出同一 SH9 基底下的插值系数：

```hlsl
// @title: 规则网格八角点三线性 SH9 探针插值 | HLSL 机制片段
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

这是 HLSL 机制函数，宿主先验证有限的世界位置、网格原点及正的`cellSize`，长度单位一致；`gridSize`每维在2到2²⁴之间，且`9*gridSize.x*gridSize.y*gridSize.z`能装入32位无符号索引并匹配实际缓冲容量。坐标先在浮点域钳位到网格，再转整数，极远的体积外位置因此不会先触发越界整数转换。缓冲按X最快、每探针9个`float3`排列，结构化缓冲元素步长为12字节。示例把体积外位置钳到边界；也可由宿主选择环境回退，需明确策略。得到9个系数后按 [[01_数学与采样/球谐光照]] 的同名实基求值；本页约定系数已做余弦卷积，输出为辐照度，Lambert材质再乘反照率并除π。

八角权重相加为 `(1-t.x+t.x)*(1-t.y+t.y)*(1-t.z+t.z)=1`，因此常量场保持不变，线性场在单元内可精确重建。简单三线性插值会穿过墙体漏光，可见性或有效性权重加入后，应对剩余权重重新归一化；总权重为零时使用明确回退，不能除以零。距离可见性估计见 [[05_光照阴影与GI/动态GI]]。把物体沿单元边界缓慢移动，亮度应连续；出现格子跳变时先检查索引 Clamp 和八角权重和是否为 1。

取单元局部坐标t=(0.25,0.5,0.75)，八角权重按x最快顺序为`[0.09375,0.03125,0.09375,0.03125,0.28125,0.09375,0.28125,0.09375]`，总和1。若某一SH系数在z=0四角均为2、z=1四角均为6，插值系数为`0.25*2+0.75*6=5`。其余八项也用同样权重，最后才在表面法线求值。

若z=1四角因隔墙被判无效，剩余权重总和为0.25，重新归一化后结果回到2；直接乘有效标记却不归一化会得到0.5，错误地把无效探针表现为吸收光能。全部无效时没有足够数据插值，应走回退。

## 验证方法

下表归纳了 Light Probe 运行时常见异常的根因、诊断手段与修复约束：

| 问题现象 | 典型根因 | 排查与诊断视图 | 工程应对机制 |
|---|---|---|---|
| 墙体两侧漏光 | 探针跨墙插值或探针落入墙体内部 | 输出有效标记与深度可见性，薄墙两侧放置纯白球 | 乘以可见性或有效权重，剔除墙内无效探针 |
| 墙边区域异常偏暗 | 屏蔽无效探针后直接乘 0，缺少剩余权重归一化 | 输出八角有效权重总和，检查总和是否低于 1 | 对剩余有效权重按总和重归一化，总和为 0 时走回退 |
| 跨单元边界亮度跳变 | 网格索引越界截断异常或权重和偏离 1 | 沿单元边界平移纯白球，核对 `baseCell` 与权重和 | 浮点域先钳位再转整数，`baseCell` 上限设为 `gridSize - 2` |
| 整体亮度错误或方向反转 | SH 基函数顺序、符号、归一化常数或余弦卷积约定不一致 | 用单位白色环境和单方向光逐项核对重建值 | 统一烘焙端与着色器端的 SH 基底及卷积契约 |
| 锐利方向光与高频阴影缺失 | 3 阶 9 项 SH 仅保留低频分量 | 与同位置完整烘焙或更高阶数结果逐项对比 | 由实时直接光阴影或动态 GI 承担高频方向项 |

用同一位置白色球对照参考积分，跨单元边界时亮度应连续。输出八角权重和、有效标记与深度可见性，在薄墙两侧检查漏光。SH基底定义与投影公式以球谐光照为主归属。

以下 HLSL 机制片段展示带有效权重重归一化、全失效回退与诊断着色的最小参考实现，输入为 8 个角点的原始三线性权重 `trilinearW`、可见性/有效掩码 `visMask` 及环境回退辐照度 `fallbackIrradiance`（线性 HDR）：

```hlsl
// @title: 八角有效权重重归一化与漏光失效诊断 | HLSL 最小参考实现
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

[test_gi.py](../examples/revision/test_gi.py) 检查权重和、角点选择及仿射光照场重建；正文插值函数完成DXC编译。捕获光照、探针布局和实际GPU数据尚未验证。

本机CPU验证：三线性权重和由 [completion_reference.py](../examples/mechanisms/completion_reference.py) 检查，运行 `python 知识库/examples/mechanisms/completion_reference.py`。这些检查验证插值模型，不包含GPU执行。

## 相关主题

- [[01_数学与采样/球谐光照]]
- [[04_光照模型与PBR/IBL]]
- [[05_光照阴影与GI/Lightmap]]
- [[05_光照阴影与GI/Reflection Probe]]
- [[05_光照阴影与GI/动态GI]]

## 参考资料

- [[01_数学与采样/球谐光照]]：9项基底、投影与余弦卷积的公式和原始资料。
- [Majercik 等：DDGI 算法说明](https://morgan3d.github.io/articles/2019-04-01-ddgi/algorithm.html)：空间探针的辐照度查询及可见性需求。
