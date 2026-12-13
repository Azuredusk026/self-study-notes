# DCC资产交换

模型导入后尺寸正确，开门动画却绕错了轴。交换文件时，顶点、枢轴和骨骼必须采用同一套坐标约定。

假设门宽 100 cm，铰链离门中心 50 cm。导入以米计量的场景后，门宽应为 1 m，铰链偏移应为 0.5 m。只缩放顶点会把铰链留在 50 m 外，旋转时门就会沿大圆弧扫过场景。

## 制作源、交换格式与运行时格式

### 源文件与交付产物

三类数据职责不同：

- **Authoring 源数据**：`.ma/.mb`、`.blend`、`.hip`、`.spp` 等，保留历史、节点、图层和制作信息；
- **Interchange Format**：FBX、USD、glTF 等，在工具间传递约定范围的数据；
- **运行时资产**：引擎 Cook 后的网格、纹理、Animation、材质和资源包，针对加载、内存和平台优化。

### 交换格式与重建成本

FBX 适合作为工具间的交换边界；游戏运行时则由引擎将交换文件 Cook 为目标平台专用的网格、纹理与资源包，完成预转换布局、压缩和分包。

制作源应保留以便返修，构建机器通常会按需跳过完整的 DCC 历史重算。是否提交导出中间产物取决于团队能否稳定、快速、合法地在 CI 重建。

沿图中的导出和导入两步，分别检查哪个环节转换了单位和坐标轴。两端都做一次换算，同样会改变尺寸。

```mermaid
flowchart LR
    A["Authoring 源数据\n(.ma/.blend/.hip/.spp)"] -->|"Preset 导出 (坐标系/枢轴/切线/骨架)"| B["Interchange 交换层\n(FBX / glTF / OpenUSD)"]
    B -->|"附属清单 + SDK 校验"| C["引擎导入与 Cook\n(层级遍历/纹理去重/材质映射)"]
    C --> D["运行时资产\n(平台优化网格/贴图/资源包)"]
```

*Fig. 01 · 流程图：制作软件导出交换文件，引擎按附属清单核对数据并构建运行时资产。*

## 交换数据契约

### DCC 的职责

制作流程常由多种工具协作。Maya 和 Blender 可承担建模、绑定与动画；Houdini 适合程序化几何和批处理；Substance 工具常用于材质与烘焙。工具分工应按项目资产类型和团队流程确定。

管线允许各软件保留自身内部结构，核心在于统一跨工具的交付契约：

- 哪些对象进入导出集；
- 名称、类型和稳定 ID；
- 单位、轴向、枢轴和变换；
- 法线、切线、UV、顶点色；
- 骨架、绑定姿态、Animation Range；
- 材质槽、贴图语义与颜色空间；
- LOD、碰撞、Socket 和元数据。

### 坐标系

交换前要明确：

- Left-handed / Right-handed；
- 向上轴是 Y 还是 Z；
- 前向轴的正负方向；
- 一单位表示米、厘米还是其他；
- 矩阵使用行/列向量约定；
- UV 原点和纹理 V 方向；
- 三角形绕序与正面。

例如采用列向量，以正交矩阵C把源坐标变到目标坐标，位置按p目标=Cp源，节点变换按M目标=CM源C逆转换。源子节点先局部变换再父变换，转换后仍应满足这个复合关系。若只交换顶点坐标而保留原关节旋转矩阵，静态网格可能正确，播放动画就绕错轴。长度从厘米到米再乘0.01，方向向量只做方向变换并归一化。

轴转换覆盖所有空间量：位置、法线、切线、Animation、相机、光源、约束和 Negative 缩放均须按同一变换矩阵统一处理。

若坐标转换改变手性，三角形绕序与切线手性需要分别按目标约定转换。否则会出现背面剔除、法线贴图方向和动画镜像错误。

下方 C++ 机制片段演示带单位换算（例如厘米到米 `unitScale = 0.01f`）与手性检测的正交基转换：同步变换顶点、节点矩阵与法线切线，并在 `det(C) < 0` 时翻转三角形绕序与切线手性符号：

```cpp
// @title: 定义换轴和单位换算矩阵 | C++ 机制片段
struct AxisConversion {
    Mat3 C;               // 正交基转换矩阵（源空间 -> 目标空间），C^-1 == transpose(C)
    float unitScale;      // 长度单位换算系数，例如 cm -> m 取 0.01f
    bool flipsHandedness; // Determinant(C) < 0.0f 时为 true
};

Mat4 ConvertNodeTransform(const Mat4& srcM, const AxisConversion& conv) {
    Mat4 C4 = FromMat3(conv.C);
    Mat4 dstM = C4 * srcM * Transpose(C4); // 列向量约定：M_dst = C * M_src * C^-1
    dstM.col3.xyz *= conv.unitScale;       // 仅平移分量按长度单位缩放
    return dstM;
}
```

同一组基向量也决定了坐标系的手性。转换顶点时还要同步更新法线、切线和三角形绕序。

```cpp
// @title: 按目标坐标系转换网格属性与绕序 | C++ 机制片段
void ConvertMeshGeometry(std::vector<Vec3>& positions, std::vector<Vec3>& normals,
                         std::vector<Vec4>& tangents, std::vector<uint32_t>& indices,
                         const AxisConversion& conv) {
    for (size_t i = 0; i < positions.size(); ++i) {
        positions[i] = (conv.C * positions[i]) * conv.unitScale;
        Vec3 n = conv.C * normals[i];
        normals[i] = (LengthSq(n) > 1e-12f) ? Normalize(n) : Vec3{0.0f, 1.0f, 0.0f};
        Vec3 t = conv.C * tangents[i].xyz;
        tangents[i].xyz = (LengthSq(t) > 1e-12f) ? Normalize(t) : Vec3{1.0f, 0.0f, 0.0f};
        if (conv.flipsHandedness) tangents[i].w = -tangents[i].w;
    }
    if (conv.flipsHandedness) {
        for (size_t i = 0; i + 2 < indices.size(); i += 3)
            std::swap(indices[i + 1], indices[i + 2]); // 反转绕序以维持正面朝向
    }
}
```

### 变换与枢轴

Freeze/Apply 变换会把对象变换烘进几何，但也可能改变子层级、Rig 和动画语义。工具需要区分静态网格、蒙皮网格、Socket 和组节点，按对象类型分别执行清理命令。

枢轴决定摆放、旋转、物理和工具交互。常见约定：

- 建筑模块使用网格角点或对齐基准；
- 道具使用重心或接地点；
- 角色 Root 在脚底中心；
- 门、轮子等使用实际旋转轴；
- 程序化资产输出稳定的枢轴/包围范围。

导出前自动移动到原点再恢复场景是一种高风险操作。更稳妥的是在临时副本或导出矩阵中转换，保证失败也不污染源文件。

### 几何语义

交换内容至少包括位置、索引、法线、切线、UV、颜色、材质槽和 Skin 数据。

DCC 的一个 Point 可能因硬边、UV 缝或材质边界在引擎拆成多个顶点。导出前统计与导入后统计应分别记录，运行时顶点预算必须以引擎导入后的实测顶点数为准。

是否三角化需要明确。不同 DCC/导入器对 N-gon 的三角化可能不同，导致法线、烘焙和形状目标不一致。关键资产通常在受控步骤三角化，并保留可编辑源版本。

### 法线与切线

法线可以导入、重新计算或混合处理。切线必须和 UV、法线贴图编码及引擎切线基一致。

若烘焙器使用 MikkTSpace，而引擎重新生成另一套切线，接缝处会产生误差。管线应记录：

- 法线导入策略；
- 切线生成器与版本；
- DirectX/OpenGL 法线贴图的 Y 通道约定；
- 硬边与 UV 接缝规则；
- 负缩放/镜像的切线手性。

### 骨骼与动画

交换骨架时需要稳定关节 Name、Parent、绑定姿态、逆绑定矩阵和蒙皮权重。重名、额外组、命名空间清理和非均匀缩放都可能破坏绑定。

动画导出应明确：

- 帧率与起止帧；
- 是否烘焙约束/IK 到关节轨道；
- 根运动轨道；
- Euler Filter 与四元数插值；
- 是否包含缩放；
- 动画片段划分、事件/曲线的额外传递方式。

FBX 能保存动画曲线，但自定义 Rig Graph、控制器逻辑和 DCC 约束不会自动成为引擎运行时 Rig。交付前一般烘焙到约定骨架。

## 格式与数据模型

### FBX

FBX 生态广、DCC 与引擎支持成熟，适合网格/骨架/Animation 交换。但它的数据模型和 SDK 复杂，不同软件版本与选项可能产生不同结果。

稳定 FBX 管线应固定：

- 导出器/导入器版本；
- 二进制/ASCII 与 FBX 版本；
- Axis/Unit Conversion；
- Triangulate、Smoothing、切线；
- 动画烘焙与采样；
- Embed Media 是否禁止；
- 导出选择集和命名。

导出流程应通过工具固化 Preset，避免艺术家每次手工勾选选项；导出后自动生成清单，并在引擎侧验证实际结果。

### glTF

glTF 面向高效传输和运行时场景表达，常见内容包括网格、PBR 材质、纹理、Skin、Animation、相机和节点层级。`.glb` 可把 JSON 与缓冲/纹理打包为单文件。

它的金属度-粗糙度材质语义较清楚，适合 Viewer、Web 和跨工具预览。但复杂 DCC 历史、项目自定义着色器、完整 Rig 和引擎特性仍需要扩展或额外数据。

使用扩展前要确认生产端、消费端和验证器都支持。文件通过 glTF 数据模式校验与目标引擎正确实现对应扩展属于两件独立事项，均需分别验证。

### USD

OpenUSD 定位为面向大型内容协作与非破坏组合的场景描述框架，提供层、Reference、Payload、Variant、Composition 和数据模式。

典型价值：

- 布局层直接引用建模资产，保持几何数据源唯一；
- LookDev 层通过独立覆盖层调整材质，保持模型层原样；
- Variant Set 切换造型、LOD 或材质；
- Payload 延迟加载重内容；
- 命名空间和 Prim 路径提供稳定场景地址；
- 多部门通过层栈组合意见。

USD 的强项在于场景组合与数据治理；不同 DCC 与引擎对数据模式、MaterialX、Rig 和实时行为的支持范围存在差异，项目需要明确支持子集和 Flatten/Cook 边界。

### 材质与贴图

DCC 着色器图很少能一比一转换成引擎着色器。交换时传递有明确语义的参数和纹理，如基础色、法线、金属度、粗糙度、遮挡、自发光与透明度。引擎再按统一模板创建材质实例，避免把制作工具内部节点直接当成运行时接口。

同时记录：

- 颜色贴图使用 sRGB，数据贴图使用 Linear；
- 法线贴图类型与通道；
- 通道打包布局；
- UDIM、纹理集和 Tile 命名；
- 使用 Relative 路径或稳定资产 ID，确保跨机器可解析；
- 源数据纹理与平台压缩产物的关系。

#### Assimp 场景遍历与纹理去重

Assimp 的 `aiScene` 保存根节点、网格数组、材质数组和动画。节点构成场景层级，每个节点通过索引引用 `scene->mMeshes`。导入器应递归累积节点变换，再处理节点引用的网格；只遍历全局网格数组会丢失实例关系和节点局部变换。

输入节点与父节点的世界矩阵，递归时把组合后的变换传给子节点。

```cpp
// @title: 递归累积节点变换并访问网格实例 | C++ 机制片段
void VisitNode(const aiScene& scene, const aiNode& node,
               const Matrix4& parentToRoot)
{
    Matrix4 nodeToRoot = parentToRoot * Convert(node.mTransformation);
    for (unsigned i = 0; i < node.mNumMeshes; ++i) {
        const aiMesh& mesh = *scene.mMeshes[node.mMeshes[i]];
        ImportMesh(mesh, *scene.mMaterials[mesh.mMaterialIndex], nodeToRoot);
    }
    for (unsigned i = 0; i < node.mNumChildren; ++i)
        VisitNode(scene, *node.mChildren[i], nodeToRoot);
}
```

矩阵乘法顺序取决于库与引擎的向量约定。导入后可用一个带父子旋转和非均匀缩放的测试层级核对结果。Assimp 材质纹理类型是来源格式的语义提示，例如 Diffuse、Normals、Metalness；不同来源格式的语义定义存在差异，与项目 PBR 槽位往往需要显式映射，同时保留无法识别的属性供诊断。

同一纹理可能被多个网格和材质引用。去重键应使用规范化后的资源标识，例如模型目录加相对路径、内嵌纹理 ID 和颜色空间语义。只按文件名缓存会把不同目录的同名纹理合并；只按完整路径缓存又可能把同图的基础色与 Linear 数据视图错误复用。验证时统计场景声明的纹理引用数、唯一资源数和实际 GPU 资源数。

### Houdini 的属性模型

Houdini 的程序化流程常把几何组织为带属性的数据：点、顶点、图元和整体各有对应的属性层级。读取和写入前先确定属性归属，才能避免同名属性落到错误层级。

四个层级各有作用域：

| 层级 | 作用域 | 典型属性 |
|---|---|---|
| Point | 单个点 | `P` 位置、`N` 法线、`Cd` 颜色、`pscale` 半径 |
| 顶点 | 图元上的一个角 | UV、可分裂的法线与颜色 |
| 图元 | 单个面或曲线 | 材质名、分组标记 |
| Detail | 整个几何体 | 全局参数、统计量 |

Point 与顶点的区别直接影响导出结果：Point 保存位置，也能保存法线、颜色等任意点属性。顶点表示图元上的角，能为共享同一 Point 的各个角保存不同 UV 与法线。硬边和 UV 接缝正是靠“多个顶点共享一个 Point 但携带不同法线或 UV”来表达的。把 UV 放在 Point 层会丢失接缝信息。

属性可以在层级间提升或下降。从 Point 提升到图元需要一个聚合规则（取最大、平均等），这个过程是有损的。
 
几个约定俗成的属性名会被系统识别并影响行为：`P`、`N`、`Cd`、`pscale`、`orient`、`width`。`orient` 是四元数，类型为 float 且 size 为 4。手动创建时应同时核对类型和分量数。

#### VEX

VEX 是逐元素并行执行的表达式语言。Wrangle 节点根据运行模式逐点或逐图元执行代码，这个执行模型与计算着色器的逐线程模型相通。

本例按点运行，以标量属性 `@a` 和界面阈值为输入，输出两个互斥的点组。

```c
// @title: 根据阈值把点分配到两个组 | VEX 机制片段
// 输入 a 是当前元素的标量属性。
// 界面参数和属性采用同一尺度。
// 按阈值分组，阈值由界面参数控制
// 两个组共享一个分界值。
float t = chf("threshold");
// 下组使用严格小于。
// 阈值相等时进入上组。
@group_low = (@a < t);
// 比较以有限数值为前提。
@group_high = (@a >= t);
```

`@` 是支持属性绑定的代码上下文语法，常见于 Wrangle；普通 VEX 函数不能脱离宿主绑定规则直接读取任意几何属性。`chf` 读取节点浮点参数；Wrangle 的创建备用参数操作可根据通道引用生成控件，这是把程序化逻辑暴露成美术可调参数的标准做法。

分组的写法值得单记：给 `@group_名称` 赋非零值即加入该组，赋零则移出。

几个容易踩的语言细节：函数参数按引用传递；函数会被自动内联因而无法递归；不同维度的向量运算时，低维向量会被补齐为 `{0,0,0,1}` 形式，导致 `{1,2} + {1,2,3,4}` 得到 `{2,4,3,5}` 这类反直觉结果。

这里同时给两个组赋值，保证阈值改变或上游已存在同名组时，元素会从旧组移出。只在某个分支写 1、另一组不写 0，会让多次操作残留双重归属。属性提升同样需要指定冲突规则：UV 从顶点角聚合到点时，同一位置的多个 UV 值必然被选取或平均，接缝信息因此可能丢失。

#### HDA 与参数暴露

Houdini 数字资产（HDA）把一个节点网络封装成可复用资产，只暴露选定参数。它是 Houdini 与引擎之间的交付单元。

设计 HDA 时的核心判断是**暴露哪些参数**。暴露过少则美术无法调整，暴露过多则工具退化为难用的节点面板。合理的做法是将底层节点属性封装在内部，对外暴露具有明确美术含义的参数，如楼层数、密度、风格档位。

引擎侧的对接需要确认：单位与坐标系转换、材质与属性名的映射约定、生成结果是烘焙成静态资产还是保持实时求值、以及 HDA 版本与引擎插件版本的兼容关系。跨版本兼容是实践中最常见的问题来源，工具链版本应当与项目版本一同锁定。

## 来源与版本

### 元数据与附属文件

交换格式无法稳定表达的项目数据，可使用自定义属性、USD 数据模式或附属文件清单。清单可保存：

- 资产 ID、类型、版本；
- 源数据/导出器/工具版本；
- 输出文件和哈希；
- LOD/碰撞/材质映射；
- 依赖列表；
- 作者、时间和发布状态。

元数据名称与类型应有数据模式。随意塞字符串会把解析和兼容问题推迟到下游。

下方 JSON 参考实现给出跨 DCC 导出附属清单的数据模式示例，用于固化来源版本、坐标契约、产物哈希与贴图色彩空间语义：

```json
// @title: 记录导出版本、坐标约定和贴图色彩空间 | JSON 数据示例
{ "schema_version": "1.2",
  "asset_id": "chr_hero_01",
  "asset_type": "skeletal_mesh",
  "provenance": {
    "source_file": "art/characters/hero/chr_hero_01.ma",
    "dcc_version": "Maya-2025.2",
    "exporter_preset": "fbx_binary_2020_mikkt",
    "exported_utc": "2026-11-28T00:00:00Z"
  },
  "coordinate_contract": {
    "handedness": "left_handed",
    "up_axis": "+Y",
    "unit_scale_to_meter": 0.01,
    "tangent_space": "MikkTSpace",
    "normal_y_convention": "DirectX"
  },
  "outputs": [
    { "path": "interchange/chr_hero_01.fbx", "sha256": "<hex-digest>" }
  ],
  "material_slots": [
    { "slot": "M_Hero_Body", "base_color_space": "sRGB", "orm_color_space": "Linear" }
  ],
  "dependencies": ["rig_humanoid_v3", "tex_hero_body_set"]
}
```

### 引用、复制与往返转换

跨工具传递时先决定是引用还是复制。Reference 保留来源关系、文件小，但下游必须能解析路径、版本和权限；Copy/Snapshot 自包含，适合交付，却容易与原始资产分叉。

跨工具格式转换通常伴随语义损耗：FBX 从 Maya 导入 Blender、修改后再回 Maya，节点、约束、材质和切线可能已经改变。每类数据应指定唯一维护源和单向发布方向，例如绑定由 DCC 工程维护，贴图由材质工具发布，引擎保存导入设置与运行时实例。修改应返回对应维护源，再生成派生产物。

确实需要双向编辑时，应依靠稳定 ID 与明确冲突规则建立映射，避开易变的名称匹配。每次回写生成变更预览，区分新增、修改、删除和无法表达的数据。

### 版本兼容

DCC 场景、插件与交换格式都存在版本。新版本保存的源文件可能无法被旧构建机打开；导出器升级也可能改变三角化、动画采样或材质输出。

项目应记录 DCC/插件版本矩阵，并让 Launcher 或环境脚本启动正确版本。升级先在副本上用基准资产批量转换和回归，确认可回滚后再更新项目锁定版本。

## 验证方法

- 建立基准资产：带硬边、镜像 UV、负缩放、骨骼、动画、Morph、多个材质和 LOD。
- 在 DCC 导出后与引擎导入后比较包围范围、顶点、法线、UV、骨骼、动画片段和材质槽。
- 输出坐标轴、切线标架、骨架和根运动可视化。
- 固定 DCC、插件、导出器和导入器版本，在升级前批量回归基准资产。
- 对 FBX/glTF/USD 使用官方验证器或 SDK 执行结构读取测试，同时验证文件存在性与数据完整性。

## 相关主题

- [[08_几何与网格/网格数据与GPU访问]]
- [[09_动画系统/骨骼动画与蒙皮]]
- [[15_资产与工具管线/资产构建与发布]]

## 参考资料

- [SideFX：Geometry attributes](https://www.sidefx.com/docs/houdini/model/attributes.html)：Point、Vertex、Primitive、Detail 属性层级。
- [SideFX：VEX language reference](https://www.sidefx.com/docs/houdini/vex/lang.html)：VEX 类型、函数及参数规则；正文 @ 属性绑定针对支持该语法的节点上下文。
