# UI绘制

*[[00_知识库说明/知识地图#界面与文字|专题与自测 · 界面与文字]]*

滚动背包列表后，按钮只露出上半截，点下面被遮住的区域却仍能选中物品。绘制用了父容器的裁剪范围，输入还在按按钮的完整矩形判断，两者看到的界面就不同了。这类"看着点不到、摸着却选中"的错位，几乎全出在同一份 UI 数据会被三套系统各取一份：布局算一遍、输入判一遍、渲染再合一遍批。任何一方偷偷换了个矩形，界面就会自相矛盾。

约定：坐标默认是**布局单位**（Layout Unit），带 `dpiScale` 之后才是物理帧缓冲像素；矩形一律用左闭右开区间 `[L, T, R, B)` 表示；绘制命令按画家顺序（Painter's Order）生成，合批只能在不改变这个顺序的前提下进行。三套系统共用同一份布局结果与有效裁剪区，不允许各自再算一遍。

控件树先算布局和可见区域。输入系统用它判断点击，渲染器用它生成绘制命令，再按显示顺序合并相邻批次。滚动时只要更新受影响的布局、裁剪和网格，静态控件仍可复用。

顺着"点一下"这条路径往下走，会依次遇到五个让界面穿帮的问题：

1. **文字多排一行，下面所有行的按钮都错位了**：按钮画在哪里、点在哪里，这两个答案能不能来自同一次计算？
2. **边框被压扁时四边形翻面**：九宫格的目标宽度小于两侧边框之和，中心段该拉伸还是该收缩？
3. **被裁掉的控件还在响应点击**：Scissor 挡住的是像素，不是命中测试。两者怎样共用同一个交集？
4. **A、B、A 三条命令被合成一批**：两条 A 共用同一张纹理，中间那个 B 被跨过去，重叠处颜色就错了。
5. **16 位索引爆了、DPI 又缩放了两次**：索引叠加基址怎么算，布局单位到物理像素的转换该在哪一层做一次？

## 控件树与绘制列表

**保留模式 UI** 通常保存一棵控件树。布局阶段根据 Anchor、Size、Padding、字体和父节点约束计算最终矩形，再生成按层级排序的绘制命令。

**即时模式 UI** 每帧根据调用序列生成界面状态和绘制数据。两种模式都要把布局结果交给绘制和输入系统，共用以下信息。

- 屏幕或世界空间坐标。
- Z Order 和层级裁剪。
- 纹理、字体和材质批次。
- 输入命中区域。
- DPI、分辨率和安全区。

**用两张纸试一次滚动和换行。**

在上层纸开一个窗口，纵向从 20 到 100，露出下面的背包清单。清单第一行从 20 到 60，第二行从 60 到 100。每行都是一个按钮，约定上边算在按钮内，下边归下一行。这里用界面布局单位量距离，暂时只看水平方向正好落在按钮中间的点击。

把第一行的"药水"换成"可恢复体力的药水"。如果[[25_UI与文本/文字渲染|文字排版]]量出一行放不下，再加一行需要 20 个单位，第一行底边就移到 80。让手指一直指着 70 的位置，先猜它会点到什么，再移动下层纸。

| 清单的变化 | 第一行占据的范围 | 第二行在窗口里露出的范围 | 点在 70 会选中谁 |
|---|---|---|---|
| 还没换文字 | `[20,60)` | `[60,100)` | 第二行 |
| 第一行多排了一行字 | `[20,80)` | `[80,100)` | 第一行 |
| 清单向上滚动 20 | `[0,60)` | `[60,100)` | 第二行 |

换字后没有滚动时，第二行的完整范围是 `[80,120)`。点在 110 虽然落在按钮内，却隔着上层纸，应该点不到。若 70 选错，先看文字换行以后有没有重新安排下面的行。若 110 也能选中，先看输入有没有用到窗口边界。最后把显示比例调成两倍，在同一坐标原点下，原来的 70 和 110 分别对应屏幕上的 140 和 220 像素，选中结果应保持不变。

这次换字会改变后续各行的位置，滚动只移动了清单相对窗口的位置。只要文字和可用宽度没变，就能沿用以前的断行结果，重新算可见范围即可。等按钮画在哪里、哪里能点都对了，再看哪些相邻的绘制命令可以合并。

```mermaid
flowchart LR
    U1["控件树局部失效\n尺寸 / 字体 / 本地化变更"] --> U2["布局阶段\nAnchor / Padding / 换行计算矩形"]
    U2 --> U3["单次 DPI 缩放\n布局单位转帧缓冲像素"]
    U3 --> U4["父子裁剪矩形求交\n生成有效区域 [L, T, R, B)"]
    U4 -->|"共用有效区域与局部变换"| U5["输入命中测试\n避免被裁控件响应点击"]
    U4 -->|"按画家顺序生成图元"| U6["相邻合批检查\n状态键一致且缓冲有余量"]
    U6 --> U7["动态顶点/索引环形缓冲\n按批次提交 GPU 绘制"]
```
*UI 局部失效后经布局、单次 DPI 缩放与裁剪求交，同时驱动输入命中与按画家顺序的合批提交。*

## 控件提交与裁剪

### 裁剪、遮罩和九宫格

矩形裁剪适合使用Scissor，在光栅化输出阶段限制附件的像素覆盖范围，同时已提交顶点的着色工作仍正常执行。复杂圆角或任意形状可以使用 Stencil、Mask Texture 或 Shader Clip。

嵌套 Mask 需要维护层级和 Stencil 值。Stencil 位数有限，深层嵌套需要回退策略。频繁改变 Scissor、Stencil 和材质也会打断批次。

九宫格把矩形分成四角、四边和中心。源图宽 100 px，左右边框各占 20 px，横向切分点对应的源图 UV 为 `[0, 0.2, 0.8, 1]`。目标宽度变化时，边框还能保留多宽？

| 目标宽度 | 横向切分位置（px） | 单侧边框 | 中心宽度 |
| --- | --- | --- | --- |
| 160 px | `[0, 20, 140, 160]` | 保持 20 px | 从 60 px 拉伸到 120 px |
| 30 px | `[0, 15, 15, 30]` | 按 `30/40` 缩至 15 px | 0 px |

目标只有 30 px 宽时，若两边仍各占 20 px，中心左端在 20，右端在 10，四边形就会翻转。布局也可以选择保持角尺寸并允许溢出，此时裁剪和命中范围须遵循同一规则。纵轴同样求四个切分位置，两轴组合生成九个矩形。

九宫格的横轴和纵轴可以分别计算切分点和 UV。输入原点、目标长度与源图边框（单位为像素），输出切分点与归一化 UV，当目标长度小于两侧边框之和时按比例收缩边框使中心段归零。

*计算九宫格单轴切分坐标与归一化 UV（C++ 示例）*

```cpp
// @title: 九宫格单轴切分 | 目标过窄时等比收缩双边框，中心段归零防翻转
struct SliceAxis {
    float pos[4]; // 目标控件单轴 4 个切分点 (像素)
    float uv[4];  // 对应源纹理单轴 4 个归一化 UV [0, 1]
};
SliceAxis ComputeNineSliceAxis(float origin, float targetSize,
                               float srcSize, float borderStart, float borderEnd) {
    SliceAxis out{};
    float safeSrc = (srcSize > 1e-6f) ? srcSize : 1.0f;
    float borderSum = borderStart + borderEnd;
    // 目标不足以容纳双边框时等比收缩，中心段归零
    float scale = (borderSum > targetSize && borderSum > 1e-6f) ? (targetSize / borderSum) : 1.0f;
    float b0 = borderStart * scale;
    float b1 = borderEnd * scale;
    out.pos[0] = origin;
    out.pos[1] = origin + b0;
    out.pos[2] = origin + targetSize - b1;
    out.pos[3] = origin + targetSize;
    out.uv[0] = 0.0f;
    out.uv[1] = borderStart / safeSrc;
    out.uv[2] = (safeSrc - borderEnd) / safeSrc;
    out.uv[3] = 1.0f;
    return out;
}
```

### 有效裁剪与命中

边框画对之后，要防止它画到窗口外面去。沿用背包按钮，先求子控件与父容器的交集，再把同一个结果交给命中测试和矩形裁剪。若按钮还带圆角或透明遮罩，矩形只能做第一轮筛选。

例如父裁剪区域为 `[0, 0, 100, 80)`、子控件请求 `[30, -10, 150, 20)` 时，实际可绘制区域是交集 `[30, 0, 100, 20)`。区间使用左闭右开，边界相接但没有面积时直接跳过绘制。以下像素坐标伪代码输入父级与子级边界，输出交集裁剪矩形并跳过空区域。

*计算父子左闭右开裁剪交集并剔除空矩形（像素坐标伪代码）*

```text
// @title: 裁剪交集 | 左闭右开区间求交，无面积立即跳过
clip.left   = max(parent.left, child.left)
clip.top    = max(parent.top, child.top)
clip.right  = min(parent.right, child.right)
clip.bottom = min(parent.bottom, child.bottom)
if clip.left >= clip.right or clip.top >= clip.bottom: skip
```

输入命中也使用这个有效区域。否则滚出窗口的按钮虽然被 Scissor 挡住，仍可能收到点击。旋转控件先把输入点变换到局部空间，矩形 Scissor 只负责屏幕上的保守范围，精确形状由局部命中与遮罩判定。

以下 C++ 参考实现输入左闭右开布局矩形（单位为布局像素）与指针坐标，先求父子有效裁剪交集，再在同一有效区内完成指针命中判定。

*计算有效裁剪交集并执行同区命中测试（C++ 示例）*

```cpp
// @title: 有效裁剪与命中同源 | 用同一个交集驱动绘制可见性与点击判定
struct RectF { float left, top, right, bottom; }; // 布局坐标，左闭右开 [L, T, R, B)

bool IntersectClip(RectF parent, RectF child, RectF& outClip) {
    outClip.left = std::max(parent.left, child.left);
    outClip.top = std::max(parent.top, child.top);
    outClip.right = std::min(parent.right, child.right);
    outClip.bottom = std::min(parent.bottom, child.bottom);
    return outClip.left < outClip.right && outClip.top < outClip.bottom;
}

bool HitTestClipped(float px, float py, RectF effectiveClip) {
    return px >= effectiveClip.left && px < effectiveClip.right
        && py >= effectiveClip.top && py < effectiveClip.bottom;
}
```

布局坐标下的有效裁剪区在提交渲染后端前需映射到物理帧缓冲像素。以下 C++ 片段输入有效裁剪矩形、视口原点（布局单位）、单次 `dpiScale` 与帧缓冲尺寸（像素），输出 OpenGL 左下原点整数 Scissor 矩形。

*将布局裁剪区单次缩放到 OpenGL 左下原点 Scissor（C++ 示例）*

```cpp
// @title: 布局裁剪区转 Scissor | 单次 DPI 缩放 + 左下原点 Y 翻转
struct ScissorGL { int x, y, w, h; };

bool ToOpenGLScissor(RectF clipLayout, float viewportOriginX, float viewportOriginY,
                     float dpiScale, int fbWidth, int fbHeight, ScissorGL& out) {
    int l = std::clamp(int(std::floor((clipLayout.left - viewportOriginX) * dpiScale)), 0, fbWidth);
    int r = std::clamp(int(std::ceil((clipLayout.right - viewportOriginX) * dpiScale)), 0, fbWidth);
    int t = std::clamp(int(std::floor((clipLayout.top - viewportOriginY) * dpiScale)), 0, fbHeight);
    int b = std::clamp(int(std::ceil((clipLayout.bottom - viewportOriginY) * dpiScale)), 0, fbHeight);
    if (l >= r || t >= b) return false; // 缩放裁剪后为空矩形时跳过提交
    out = {l, fbHeight - b, r - l, b - t};
    return true;
}
```

### 批处理和网格生成

可见性算清楚了，剩下的开销在提交次数上。背包底图与高亮框共用纹理 A，中间夹着文字纹理 B。若把两条 A 命令排在一起，高亮框可能被文字盖住。允许透明重叠时，先固定画家顺序，再尝试合并相邻命令。

普通字形可以用四个顶点、六个索引表示。CPU 先把同一图集页、材质、裁剪状态和层级范围内的 Quad 写入动态 Buffer，再成批提交。

下面这些变化都可能让下一条命令需要新批次。

- 图集页或纹理改变。
- Blend、Stencil、Scissor 改变。
- 自定义材质或 Shader Variant。
- Z Order 要求穿插。
- 世界空间 UI 需要不同深度状态。

使用一个超大动态网格也有更新和上传成本。实践中按失效区域、Canvas 或绘制层级拆分，使静态部分能够缓存，动态数字和滚动列表只更新必要 Buffer。

绘制列表按画家顺序生成后，仅合并相邻且状态兼容的命令。状态键包括纹理页、Shader 与材质参数、混合状态、裁剪区域、模板引用及深度状态。半透明 A、B、A 三条命令即使两条 A 共用同一纹理，仍须严格保持画家顺序分批提交，防止跨过 B 合批导致重叠处混合结果错误。以下伪代码输入按画家顺序排列的绘制命令列表，按状态键兼容性与缓冲区余量合并相邻批次并输出 GPU 提交序列。

*按画家顺序与状态键合并相邻绘制批次（伪代码）*

```text
// @title: 相邻合批 | 状态键完全相同且缓冲有余量才合并
for command in paintOrder:
    key = (texture, material, blend, scissor, stencil, depth)
    if currentBatch.key == key and buffersHaveCapacity:
        append vertices and rebased indices
    else:
        flush currentBatch
        begin batch with key
        append vertices and rebased indices
flush currentBatch
```

动态索引还要叠加当前批次顶点基址。16 位索引接近上限时主动拆批，或者使用受后端支持的 32 位索引。合批条件须同时满足状态兼容与缓冲区容量约束。临时顶点和索引区间在 GPU 完成读取之前保持有效，下一帧上传使用环形区间与完成值控制复用。

以下数据结构定义 UI 顶点属性（坐标、UV 与打包颜色）、用于比较合批兼容性的 6 维状态键 `BatchKey`，以及记录动态缓冲偏移的批次描述符。

*定义 UI 顶点格式与合批状态键结构（C++ 示例）*

```cpp
// @title: 顶点格式与状态键 | 6 维批次键决定能否合并
struct UiVertex { float x, y, u, v; uint32_t rgba; };
struct BatchKey {
    uint32_t textureId, materialId, blendMode, stencilRef, depthState;
    int scissor[4]; // 物理像素 Scissor 矩形 [x, y, w, h]
    bool operator==(const BatchKey& o) const = default;
};
struct UiDrawBatch {
    BatchKey key;
    uint32_t vertexOffset, vertexCount, indexOffset, indexCount;
};
```

状态键结构定义完成后，合批阶段还需结合缓冲区容量上限决定是否新建批次。下面的 C++ 代码输入当前 `BatchKey` 与 4 个 Quad 顶点，在 16 位索引接近 65535 顶点数上限时主动拆批，并输出重定位后的批次内索引与缓冲区间。

*按画家顺序合并 Quad 并处理 16 位索引上限拆批（C++ 示例）*

```cpp
// @title: Quad 入批 | 重定位批次内索引，顶点数触顶时强制拆批
void AppendQuadPainterOrder(const BatchKey& key, const UiVertex quad[4],
                            std::vector<UiVertex>& vtxBuf, std::vector<uint16_t>& idxBuf,
                            std::vector<UiDrawBatch>& batches) {
    constexpr uint32_t kMaxVertices16 = 65535;
    bool canMerge = !batches.empty()
        && batches.back().key == key
        && (batches.back().vertexCount + 4u) <= kMaxVertices16;
    if (!canMerge) {
        batches.push_back({key, static_cast<uint32_t>(vtxBuf.size()), 0u,
                           static_cast<uint32_t>(idxBuf.size()), 0u});
    }
    UiDrawBatch& b = batches.back();
    uint16_t base = static_cast<uint16_t>(b.vertexCount); // 配合 DrawIndexed 的 baseVertex=b.vertexOffset
    vtxBuf.insert(vtxBuf.end(), quad, quad + 4);
    const uint16_t localIdx[6] = {0, 1, 2, 0, 2, 3};
    for (uint16_t idx : localIdx) idxBuf.push_back(static_cast<uint16_t>(base + idx));
    b.vertexCount += 4u;
    b.indexCount += 6u;
}
```

DPI缩放在布局单位到帧缓冲像素的转换处执行一次。OpenGL常见Scissor原点在左下，需要用`framebufferHeight-bottom`转换y。其他后端按自身约定设置。缩放两次会让裁剪随着DPI偏移，漏减窗口原点则会在多视口时出错。

| 绘制机制或合批打断项 | 硬件与管线行为 | 对批次与开销的影响 | 工程约束与处理策略 |
| --- | --- | --- | --- |
| 矩形 Scissor 裁剪 | 光栅化输出阶段限制像素覆盖，顶点着色仍执行 | 裁剪矩形变化立刻触发拆批 | 父子裁剪在 CPU 求交。空交集直接跳过提交。OpenGL 转换左下原点 Y |
| Stencil / Mask 遮罩 | 借助模板缓冲或遮罩纹理实现圆角与异形裁剪 | 改变 Stencil 引用值或 Shader 变体并打断合批 | 控制嵌套层级与模板位宽上限，深层嵌套准备回退策略 |
| 半透明画家序 (A/B/A) | 严格按绘制顺序执行透明混合 | 两段 A 共用材质时仍须分批，防止越过 B 错混 | 仅合并相邻且状态键完全兼容的绘制命令，严守画家顺序 |
| 动态顶点与索引缓冲 | CPU 每帧写入 Quad 并上传至 GPU 环形区间 | 超大单一网格上传昂贵。16 位索引满额强制拆批 | 按 Canvas 或失效子树拆分静态缓存，索引叠加基址或启用 32 位索引 |
| DPI 与多视口坐标转换 | 布局单位向物理帧缓冲像素单次映射 | 重复缩放或漏减视口原点造成裁剪与点击偏移 | 在布局转像素边界执行一次缩放，命中测试与绘制共用有效裁剪区 |

#### 两个半透明像素能不能交换顺序

上一张表里"半透明画家序"这一行值得单独立个算例，因为最容易误判"不透明度一样就能合并"。在黑色背景上依次画红色和蓝色矩形，二者不透明度都为一半。只看重叠处，在线性颜色空间用预乘颜色合成。上层覆盖比例为 $a$，下层只剩 $1-a$ 能透过，所以输出颜色是 $C_{上}+(1-a)C_{下}$，这里的 $C_{上}$ 已乘过不透明度。

```python
# @title: 预乘 Alpha 合成 | 交换 A/B 顺序会改变主色
def over(src, alpha, dst):
    return tuple(s + (1-alpha)*d for s, d in zip(src, dst))

black = (0, 0, 0)
red, blue = (0.5, 0, 0), (0, 0, 0.5)
assert over(blue, 0.5, over(red, 0.5, black)) == (0.25, 0, 0.5)
assert over(red, 0.5, over(blue, 0.5, black)) == (0.5, 0, 0.25)
```

把这两个像素用作合批测试。即使最终不透明度相同，交换顺序也会改变主色。若合并前后只对比遮罩，就会漏掉这个错误。

再沿 [Dear ImGui 1.91.9b 的 `_TryMergeDrawCmds`](https://github.com/ocornut/imgui/blob/v1.91.9b/imgui_draw.cpp#L529-L543) 查实际提交。它比较裁剪矩形、纹理和顶点偏移，还要求前一条的索引起点加索引数等于后一条的索引起点，且两条都没有用户回调。

```text
索引区间     [0,6)  [6,12)        可连续读取 12 个索引
索引区间     [0,6)  [9,15)        中间隔着 3 个其他索引
```

第二种即使状态完全相同，直接把索引数相加也会读进空隙并丢掉末尾三个索引。若确实需要合并，先按原顺序重建索引区间，再核对顶点偏移。用户回调还可能改变渲染状态，不能用一次普通绘制吞掉它。

### 高 DPI、本地化和输入

DPI 缩放应作用于布局单位，再映射到物理像素。文字基线和细线在最终像素网格上的位置会影响清晰度。动态分辨率只改变 3D 渲染时，屏幕 UI 通常保持显示分辨率。

本地化会改变文本长度、换行、阅读方向和字体回退。控件重新计算尺寸时还要考虑以下情况。

- CJK 自动换行和禁则。
- 从右到左文本与双向混排。
- 复数、数字和日期格式。
- 字体缺字与语言专用字体。
- 输入法组合文本、光标和选区。

命中测试应使用布局后的控件区域。旋转或世界空间 UI 需要把输入射线转换到对应局部空间，再按裁剪区域和层级判断目标。

## 验证方法

显示布局、裁剪与命中矩形，测试DPI、旋转、嵌套遮罩和长本地化文本。记录Batch Break、动态顶点上传和Overdraw，只在状态与层级兼容时合并。文字排版和字形纹理见独立专篇。

运行 `python 知识库/examples/revision_22_26/test_reference.py`。[CPU 模型](../examples/revision_22_26/reference.py)的 4 项用例覆盖嵌套裁剪、空交集、相邻合批和 A/B/A 保序。滚动后的实际点击、网格上传与绘制还需在界面中对照。

## 相关主题

**试一试**　父容器把某块区域裁掉了，输入系统还用子控件的完整矩形做命中测试，会出现什么现象？

> [!question]- 展开看推理
> 画面里看不到的区域仍然能点。绘制在像素阶段被 Scissor 挡住，命中测试却按完整矩形通过，用户会在"空白处"选中隐藏的按钮。正确做法是先把父子矩形求交，再把同一个交集同时交给绘制与命中。

**接着读**　[[25_UI与文本/文字渲染|文字渲染]]　·　[[00_知识库说明/知识地图#界面与文字|回到专题自测]]

切换语言后按钮宽度不对时，从 [[25_UI与文本/文字渲染|文字渲染]] 查塑形后的前进量。批次过多时，结合 [[13_渲染架构/Draw Call与合批|Draw Call与合批]] 检查状态与顺序限制。

## 参考资料

- Dear ImGui [v1.91.9b OpenGL后端](https://github.com/ocornut/imgui/blob/v1.91.9b/backends/imgui_impl_opengl3.cpp)，`ImGui_ImplOpenGL3_RenderDrawData`中的裁剪坐标转换、空矩形检查、纹理绑定与索引偏移。该源码展示了一种真实渲染后端的实现方式，不同UI框架的布局模型各自独立。
- [Dear ImGui v1.91.9b 绘制命令合并 `_TryMergeDrawCmds`](https://github.com/ocornut/imgui/blob/v1.91.9b/imgui_draw.cpp#L529-L543)，裁剪矩形、纹理、顶点偏移与索引连续性四项合批前提，正是"仅合并相邻且状态键兼容命令"的落地依据。
- [知乎专栏：SDF 文字绘制原理](https://zhuanlan.zhihu.com/p/651108382)，讨论 UI 文本图集与采样方式，可与本页的图集页/纹理绑定打断合批一节对照阅读。
