# UI绘制

滚动列表时仅更新受影响区域，保留静态控件的布局与网格缓存。UI绘制从布局失效范围生成矩形、裁剪和绘制命令，再按层级与兼容状态合批。输入命中使用同一布局，避免画面位置和可点击区域分离。

## 控件树与绘制列表

保留模式 UI 通常保存一棵控件树。布局阶段根据 Anchor、Size、Padding、字体和父节点约束计算最终矩形，再生成按层级排序的绘制命令。

即时模式 UI 每帧根据调用序列生成界面状态和绘制数据。两种模式最终都需要处理：

- 屏幕或世界空间坐标；
- Z Order 和层级裁剪；
- 纹理、字体和材质批次；
- 输入命中区域；
- DPI、分辨率和安全区。

布局和渲染可以分开更新。文本或尺寸不变时，缓存布局和网格能减少 CPU 工作；父级尺寸、字体回退或本地化内容变化时，需要让相关子树失效并重新排版。下面的流程图展示一次 UI 局部失效后，从布局计算、单次 DPI 缩放、裁剪求交到按画家顺序合批提交的完整流转，重点关注有效裁剪区如何同时约束输入命中与绘制命令。

```mermaid
flowchart LR
    U1["控件树局部失效\n尺寸 / 字体 / 本地化变更"] --> U2["布局阶段\nAnchor / Padding / 换行计算矩形"]
    U2 --> U3["单次 DPI 缩放\n布局单位转帧缓冲像素"]
    U3 --> U4["父子裁剪矩形求交\n生成有效区域 [L, T, R, B)"]
    U4 -->|"共用有效区域与局部变换"| U5["输入命中测试\n避免被裁控件响应点击"]
    U4 -->|"按画家顺序生成图元"| U6["相邻合批检查\n状态键一致且缓冲有余量"]
    U6 --> U7["动态顶点/索引环形缓冲\n按批次提交 GPU 绘制"]
```
*Fig. 01 · 流程图：UI 局部失效后经布局、单次 DPI 缩放与裁剪求交，同时驱动输入命中与按画家顺序的合批提交。*

## 控件提交与裁剪

### 裁剪、遮罩和九宫格

矩形裁剪适合使用Scissor，在光栅化输出阶段限制附件的像素覆盖范围，同时已提交顶点的着色工作仍正常执行。复杂圆角或任意形状可以使用 Stencil、Mask Texture 或 Shader Clip。

嵌套 Mask 需要维护层级和 Stencil 值。Stencil 位数有限，深层嵌套需要回退策略。频繁改变 Scissor、Stencil 和材质也会打断批次。

九宫格把矩形分成四角、四边和中心。例如源图宽 100 px、左右边框各 20 px，目标宽 160 px 时，横向切分位置为 `[0, 20, 140, 160]`，对应源图 UV 为 `[0, 0.2, 0.8, 1]`；纵轴同样分四个位置，再生成九个矩形。角的像素尺寸保持 20 px，中心由 60 px 拉伸成 120 px。若目标宽只有 30 px，边框总宽 40 px 已经放不下：一种明确策略是按 30 / 40 等比收缩左右边框到 15 px，中心宽度归零。直接继续使用 20 px 会产生倒置的中心四边形。选择保持角尺寸并允许溢出也是另一种布局策略，必须与裁剪及命中范围一致。

以下最小参考实现演示九宫格单轴切分坐标与 UV 的计算机制片段；输入原点、目标长度与源图边框（单位：像素），输出切分点与归一化 UV，当目标长度小于两侧边框之和时按比例收缩边框使中心段归零：

```cpp
// @title: 计算九宫格单轴切分坐标与归一化 UV | C++ 最小参考实现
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

例如父裁剪区域为 `[0, 0, 100, 80)`、子控件请求 `[30, -10, 150, 20)` 时，实际可绘制区域是交集 `[30, 0, 100, 20)`。区间使用左闭右开，边界相接但没有面积时直接跳过绘制。以下像素坐标伪代码输入父级与子级边界，输出交集裁剪矩形并跳过空区域：

```text
// @title: 计算父子左闭右开裁剪交集并剔除空矩形 | 像素坐标伪代码
clip.left   = max(parent.left, child.left)
clip.top    = max(parent.top, child.top)
clip.right  = min(parent.right, child.right)
clip.bottom = min(parent.bottom, child.bottom)
if clip.left >= clip.right or clip.top >= clip.bottom: skip
```

输入命中也使用这个有效区域。否则滚出窗口的按钮虽然被 Scissor 挡住，仍可能收到点击。旋转控件先把输入点变换到局部空间，矩形 Scissor 只负责屏幕上的保守范围，精确形状由局部命中与遮罩判定。

以下 C++ 参考实现输入左闭右开布局矩形（单位：布局像素）与指针坐标，先求父子有效裁剪交集，再在同一有效区内完成指针命中判定：

```cpp
// @title: 计算有效裁剪交集并执行同区命中测试 | C++ 最小参考实现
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

布局坐标下的有效裁剪区在提交渲染后端前需映射到物理帧缓冲像素。以下 C++ 片段输入有效裁剪矩形、视口原点（布局单位）、单次 `dpiScale` 与帧缓冲尺寸（像素），输出 OpenGL 左下原点整数 Scissor 矩形：

```cpp
// @title: 将布局裁剪区单次缩放到 OpenGL 左下原点 Scissor | C++ 最小参考实现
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

普通字形可以用四个顶点、六个索引表示。CPU 先把同一图集页、材质、裁剪状态和层级范围内的 Quad 写入动态 Buffer，再成批提交。

常见打断条件包括：

- 图集页或纹理改变；
- Blend、Stencil、Scissor 改变；
- 自定义材质或 Shader Variant；
- Z Order 要求穿插；
- 世界空间 UI 需要不同深度状态。

使用一个超大动态网格也有更新和上传成本。实践中按失效区域、Canvas 或绘制层级拆分，使静态部分能够缓存，动态数字和滚动列表只更新必要 Buffer。

绘制列表按画家顺序生成后，仅合并相邻且状态兼容的命令。状态键包括纹理页、Shader 与材质参数、混合状态、裁剪区域、模板引用及深度状态。半透明 A、B、A 三条命令即使两条 A 共用同一纹理，仍须严格保持画家顺序分批提交，防止跨过 B 合批导致重叠处混合结果错误。以下伪代码输入按画家顺序排列的绘制命令列表，按状态键兼容性与缓冲区余量合并相邻批次并输出 GPU 提交序列：

```text
// @title: 按画家顺序与状态键合并相邻绘制批次 | 伪代码流程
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

动态索引还要叠加当前批次顶点基址。16 位索引接近上限时主动拆批，或者使用受后端支持的 32 位索引；合批条件须同时满足状态兼容与缓冲区容量约束。临时顶点和索引区间在 GPU 完成读取之前保持有效，下一帧上传使用环形区间与完成值控制复用。

以下数据结构定义 UI 顶点属性（坐标、UV 与打包颜色）、用于比较合批兼容性的 6 维状态键 `BatchKey`，以及记录动态缓冲偏移的批次描述符：

```cpp
// @title: 定义 UI 顶点格式与合批状态键结构 | C++ 最小参考实现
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

状态键结构定义完成后，合批阶段还需结合缓冲区容量上限决定是否新建批次。以下 C++ 机制片段输入当前 `BatchKey` 与 4 个 Quad 顶点，在 16 位索引接近 65535 顶点数上限时主动拆批，并输出重定位后的批次内索引与缓冲区间：

```cpp
// @title: 按画家顺序合并 Quad 并处理 16 位索引上限拆批 | C++ 最小参考实现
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

DPI缩放在布局单位到帧缓冲像素的转换处执行一次。OpenGL常见Scissor原点在左下，需要用`framebufferHeight-bottom`转换y；其他后端按自身约定设置。缩放两次会让裁剪随着DPI偏移，漏减窗口原点则会在多视口时出错。

| 绘制机制或合批打断项 | 硬件与管线行为 | 对批次与开销的影响 | 工程约束与处理策略 |
| --- | --- | --- | --- |
| 矩形 Scissor 裁剪 | 光栅化输出阶段限制像素覆盖，顶点着色仍执行 | 裁剪矩形变化立刻触发拆批 | 父子裁剪在 CPU 求交；空交集直接跳过提交；OpenGL 转换左下原点 Y |
| Stencil / Mask 遮罩 | 借助模板缓冲或遮罩纹理实现圆角与异形裁剪 | 改变 Stencil 引用值或 Shader 变体并打断合批 | 控制嵌套层级与模板位宽上限，深层嵌套准备回退策略 |
| 半透明画家序 (A/B/A) | 严格按绘制顺序执行透明混合 | 两段 A 共用材质时仍须分批，防止越过 B 错混 | 仅合并相邻且状态键完全兼容的绘制命令，严守画家顺序 |
| 动态顶点与索引缓冲 | CPU 每帧写入 Quad 并上传至 GPU 环形区间 | 超大单一网格上传昂贵；16 位索引满额强制拆批 | 按 Canvas 或失效子树拆分静态缓存，索引叠加基址或启用 32 位索引 |
| DPI 与多视口坐标转换 | 布局单位向物理帧缓冲像素单次映射 | 重复缩放或漏减视口原点造成裁剪与点击偏移 | 在布局转像素边界执行一次缩放，命中测试与绘制共用有效裁剪区 |

### 高 DPI、本地化和输入

DPI 缩放应作用于布局单位，再映射到物理像素。文字基线和细线在最终像素网格上的位置会影响清晰度。动态分辨率只改变 3D 渲染时，屏幕 UI 通常保持显示分辨率。

本地化会改变文本长度、换行、阅读方向和字体回退。布局需要支持：

- CJK 自动换行和禁则；
- 从右到左文本与双向混排；
- 复数、数字和日期格式；
- 字体缺字与语言专用字体；
- 输入法组合文本、光标和选区。

命中测试应使用布局后的控件区域。旋转或世界空间 UI 需要把输入射线转换到对应局部空间，再按裁剪区域和层级判断目标。

## 验证方法

显示布局、裁剪与命中矩形，测试DPI、旋转、嵌套遮罩和长本地化文本。记录Batch Break、动态顶点上传和Overdraw，只在状态与层级兼容时合并。文字排版和字形纹理见独立专篇。

## 参考实验与证据

[CPU参考模型](../examples/revision_22_26/reference.py)检查嵌套裁剪交集、空交集、相邻合批和A/B/A保序。2026-10-22执行`python 知识库/examples/revision_22_26/test_reference.py`，21项通过，其中4项属于本页。完整布局引擎、命中处理、GPU缓冲上传和实际绘制尚未验证。

## 相关主题

- [[25_UI与文本/文字渲染]]
- [[13_渲染架构/Draw Call与合批]]

## 参考资料

- Dear ImGui [v1.91.9b OpenGL后端](https://github.com/ocornut/imgui/blob/v1.91.9b/backends/imgui_impl_opengl3.cpp)，`ImGui_ImplOpenGL3_RenderDrawData`中的裁剪坐标转换、空矩形检查、纹理绑定与索引偏移；2026-10-22核读。该源码展示了一种真实渲染后端的实现方式，不同UI框架的布局模型各自独立。
- 本页半透明保序与状态兼容关系见[[13_渲染架构/Draw Call与合批]]，字形塑形与图集见[[25_UI与文本/文字渲染]]。
