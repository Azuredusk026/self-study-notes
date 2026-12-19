# Virtual Texture

*[[00_知识库说明/知识地图#纹理压缩和显存|纹理压缩和显存专题]]　·　入门读 [[06_纹理技术/纹理压缩格式|纹理压缩格式]]*

一张地形贴图覆盖整座城市，镜头却只看得到脚下一小段人行道。能不能只加载这一段路的高清细节？如果还没加载好，路面该显示什么？前面的 [[06_纹理技术/Texture Streaming|纹理流送]] 回答的是「整级 Mip 要不要加载」，而这里的问题更细一层：最细一级本身大到装不进去，但其中的一小块才是真正用到的——所以要连**层级内部**都按空间切分。

**虚拟纹理**（Virtual Texture）把每一级 Mip 切成小页。着色器先用地形 UV 找到逻辑页，再查**页表**，得知它在物理缓存中的位置。细页缺失时，可以临时读覆盖同一块地面的粗页。这个过程必须始终指向同一块地面，连页边缘参与过滤的几个纹素也要算在内。全文的页网格模型约定：正方形纹理，基级有 $N\times N$ 页、$N$ 为 2 的幂；每页内部 $B\times B$ 纹素，边框宽 $b$；物理槽边长 $S=B+2b$；页表覆盖 $0\le m\le\log_2 N$，更粗的层级称为尾部 Mip；所有坐标先限定到 $[0,1)$。

从「虚拟地址」到「屏幕上正确的像素」，有四个环节紧密咬合：

1. **页表怎么寻址**：页表键是 $(m,p_x,p_y)$，表项记槽坐标、有效位与内容版本；页内位置的换算为什么不能再多叠加半个纹素。
2. **跟着红线跨过一条页边**：红线画在第 127 列，向右走一个纹素页号就变成 1、页内横坐标又回到开头，此时页边框保存的是谁的纹素。
3. **缺页时退回哪一张**：回退到粗页必须按粗层的页数 $n$ 重算 $p$ 与 $f$，沿用细页的局部坐标会整块错位。
4. **页边界上导数为什么会炸**：物理 UV 里含页号跳变，直接对它求导会在页边画出黑线，正确顺序是先对虚拟 UV 求导再按 $nB/C$ 缩放。

## 逻辑页与物理槽

### 页坐标与物理槽映射

以下模型使用正方形纹理，基级有N×N页，N为2的幂；每页内部为B×B纹素，边框宽b。本页页网格模型只覆盖整数层级 `0 <= m <= log2(N)`。第m级有 `n=N/2^m` 页，单个物理槽的边长为 `S=B+2b`。所有坐标先限定到[0,1)，Wrap材质先取小数部分，Clamp材质则处理1处的页索引上界。

给定虚拟UV，目标页坐标和页内位置为：

$$p=\lfloor uv\,n\rfloor,\qquad f=uv\,n-p.$$

页表键是(m,p.x,p.y)，表项至少记录槽坐标、有效位与内容版本。若槽坐标为s、物理缓存尺寸为C纹素，归一化采样坐标为：

$$uv_{physical}=\frac{sS+b+fB}{C}.$$

除法逐分量执行。这采用连续纹素边界坐标，页内第一个纹素中心对应f=0.5/B；公式不能再额外加半纹素。例：N=2、B=4、b=1，UV=(0.5625,0.0625)落在基级页(1,0)的首个纹素中心。该页映射到槽(1,0)、缓存为12×12时，物理UV为(7.5/12,1.5/12)。

### 跟着红线跨过一条页边

在 [[06_纹理技术/纹理采样与过滤|1024 × 1024 的棋盘]] 上，每页内部取 128 × 128 个纹素，一行 8 页。把红线画在第 127 列，列号从零开始。它的中心在 $u=127.5/1024$，乘 8 后略小于 1，所以仍在第 0 页。向右走一个纹素，$u=128.5/1024$，页号变成 1，页内横坐标又回到开头。

故意把这两页放在物理缓存中相距最远的两个槽里。沿着棋盘横向移动，地面上的颜色应该与两页相邻存放时一致。若红线旁冒出远处的花纹，先在两侧纹素中心用点采样检查页号和槽号。中心正确，走到两列中间才出错，就去检查边框是否保存了逻辑相邻页的颜色。

每页内部按 BC1 计为 8 KiB。四边各补 4 个纹素，槽宽就变成 136，载荷为 $34\times34\times8=9248$ 字节。边框也占缓存。把页切得更小可以少加载看不见的区域，同样宽的边框却会占更大比例。

### 尾部 Mip 边界与地址换算

到 `m=log2(N)` 时，整张纹理缩成一页，但这一页仍有 B×B 个内部纹素。完整纹理链更粗的 B/2、B/4 至 1×1 级属于尾部 mip，需要单独存放、打包或采用能够隔离过滤的布局；不能把本页的整数页数公式继续除到小于一。本页地址模型对这些层级明确报超范围，不把它们误报为缺少驻留祖先。产品也可以选择截断最粗层：UE5.6文档说明最低分辨率mip受Tile尺寸限制，高频内容可能因此出现混叠；这属于具体实现的画质取舍。

下面先把坐标按 Wrap 或 Clamp 处理，再将它拆成整数页号和页内小数。`mip` 超过根页层级时，调用端需要按尾部 Mip 的存储方式另行寻址。

*逻辑页索引计算与尾部 Mip 边界校验（C++ 片段）*

```cpp
// @title: 逻辑页寻址 | 先归约坐标，再拆整数页号与页内小数，非 2 的幂/尾部 mip 直接报超界
struct VirtualPageLayout {
    uint32_t basePages, pageSize, borderSize, cacheSize; // 页数与纹素尺寸
};

struct PageAddressResult { bool valid; uint32_t pageX, pageY; float localU, localV; };

PageAddressResult ComputePageAddress(
    const VirtualPageLayout& cfg, float u, float v, uint32_t mip, bool wrapMode)
{
    bool isPow2 = cfg.basePages > 0 && (cfg.basePages & (cfg.basePages - 1)) == 0;
    if (!isPow2 || mip > uint32_t(std::countr_zero(cfg.basePages)))
        return {false, 0, 0, 0.0f, 0.0f}; // 非 2 的幂网格或尾部 Mip 显式返回超界
    auto reduce = [wrapMode](float c) {
        if (wrapMode) { float f = c - std::floor(c); return f >= 1.0f ? 0.0f : f; }
        return std::clamp(c, 0.0f, std::nextafter(1.0f, 0.0f));
    };
    uint32_t n = cfg.basePages >> mip;
    float su = reduce(u) * float(n), sv = reduce(v) * float(n);
    uint32_t px = std::min(uint32_t(std::floor(su)), n - 1u);
    uint32_t py = std::min(uint32_t(std::floor(sv)), n - 1u);
    return {true, px, py, su - float(px), sv - float(py)};
}
```

取得逻辑页与局部坐标后，再由页表查询到的物理槽坐标 `(slotX, slotY)` 结合槽步长 `B + 2b` 与物理缓存尺寸 `cacheSize`（单位：纹素），换算为最终的归一化物理采样坐标：

*物理槽坐标与局部 UV 转物理缓存 UV（C++ 片段）*

```cpp
// @title: 物理 UV 换算 | 槽步长含两侧边框，+b 跳过左边框进入有效纹素区
std::pair<float, float> ToPhysicalUV(
    const VirtualPageLayout& cfg,
    uint32_t slotX, uint32_t slotY,
    float localU, float localV)
{
    // 步长包含两侧边框 2*b，偏移 +b 跳过左边框进入有效页纹素区
    float stride = float(cfg.pageSize + 2u * cfg.borderSize);
    float invC = 1.0f / float(cfg.cacheSize);
    return {
        (slotX * stride + cfg.borderSize + localU * cfg.pageSize) * invC,
        (slotY * stride + cfg.borderSize + localV * cfg.pageSize) * invC
    };
}
```

## 缺页回退

### 为什么换到粗页后要重算坐标

请求加载的页和这一帧读到的页可能不同。反馈队列需要原来想读的细页编号，采样器需要当前可用的粗页编号。若把两者都改成粗页，系统就收不到加载人行道细节的请求。

```mermaid
flowchart LR
    VUV["虚拟 UV 与屏幕导数\nddx(uv), ddy(uv)"] --> Key["按目标层 m 计算页键\np = floor(uv * n)"]
    Key --> LUT["查询页表 (m, p.x, p.y)"]
    LUT --> Hit{"目标页是否驻留"}
    Hit -->|"命中"| Map["读取物理槽坐标 s 与有效版本"]
    Hit -->|"缺页"| FB["写入去重反馈队列\n触发异步 IO 或 RVT 绘制"]
    FB --> Anc["逐级向更粗层查找驻留祖先\n(按祖先层 n 重算 p 与 f)"]
    Anc --> Map
    Map --> PUV["计算物理采样坐标与显式梯度\nuv_phys = (s*S + b + f*B) / C\nd_phys = d_virt * (n*B / C)"]
    PUV --> Sample["使用显式梯度采样物理缓存\n(页边框保障过滤足迹安全)"]
```
*请求的细节尚未到达时，沿页表找到覆盖同一区域的粗略版本。切换到更精细的页后，物体表面的图案应留在原位。*

目标页未驻留时，记录该目标键用于反馈，然后依次查找更粗层。每到一层都按该层n重新计算p和f，不能保留细页的局部坐标。例如UV=(0.75,0.25)在基级页(1,0)内的局部位置是(0.5,0.5)，回退到唯一根页后却应读取根页的(0.75,0.25)。

根页常驻可以保证搜索最终命中。也可以准备一张始终可读的占位纹理。若约定根页常驻却一直查不到它，应该检查页表初始化和淘汰过程。

在查找粗页之前，先用 `targetMip` 和归入 `[0,1)` 的 `virtualUV` 生成反馈键。多个像素缺少同一页时，可以合并请求再读盘。

*定义页表结构并构造目标层反馈页键（HLSL 片段）*

```hlsl
// @title: 反馈页键 | 用目标层（不是回退层）计算缺页请求，供去重队列使用
struct PageEntry {
    uint2 slot;   // 物理槽坐标 s
    uint  mip;    // 命中或回退到的驻留祖先层 m
    uint  valid;  // 有效位
};

struct PageFeedbackKey { uint mip; uint pageX; uint pageY; };

PageFeedbackKey MakeTargetPageKey(float2 virtualUV, uint targetMip, uint rootMip, uint basePages)
{
    uint clampedTarget = min(targetMip, rootMip);
    uint pagesPerSide = basePages >> clampedTarget;
    uint2 p = min(uint2(floor(virtualUV * float(pagesPerSide))), uint2(pagesPerSide - 1, pagesPerSide - 1));
    PageFeedbackKey key = { clampedTarget, p.x, p.y };
    return key;
}
```

确定反馈页键后，在存储 `(slotX, slotY, residentMip, validFlag)` 的页表 `pageTable` 中从目标层向根页 `rootMip` 逐层重算页坐标，直至命中有效驻留表项并记录是否发生缺页：

*逐层向上重算页坐标寻找驻留祖先（HLSL 片段）*

```hlsl
// @title: 祖先页搜索 | 每层用该层页数重算 p，命中即返回并标记是否发生过缺页
bool ResolveResidentPage(
    Texture2D<uint4> pageTable, float2 virtualUV, uint targetMip, uint rootMip,
    uint basePages, out PageEntry outEntry, out PageFeedbackKey outMissingKey, out bool hadPageFault)
{
    outEntry = (PageEntry)0;
    outMissingKey = MakeTargetPageKey(virtualUV, targetMip, rootMip, basePages);
    for (uint m = outMissingKey.mip; m <= rootMip; ++m)
    {
        uint pagesPerSide = basePages >> m;
        uint2 p = min(uint2(floor(virtualUV * float(pagesPerSide))), uint2(pagesPerSide - 1, pagesPerSide - 1));
        uint4 raw = pageTable.Load(int3(p, m));
        if (raw.w != 0)
        {
            outEntry.slot = raw.xy; outEntry.mip = m; outEntry.valid = 1;
            hadPageFault = (m > outMissingKey.mip);
            return true;
        }
    }
    hadPageFault = true;
    return false; // 根页未钉住时返回非法驻留状态
}
```

[reference.py](../examples/revision_06_08/reference.py)的`vt_address`展开了目标页、祖先搜索与物理地址计算。页表可直接保存最佳可用祖先以减少查询，但每次发布新映射时都要维护这项一致性。

## 过滤与页边框

逻辑邻页在缓存中通常不相邻。每页边框应复制同一级mip的逻辑邻接纹素；仅重复本页边缘会改变跨页信号，产生接缝。纹理外边界再按全局Wrap或Clamp规则生成。边框开销为 `(B+2b)^2/B^2-1`，B=128、b=4时约为12.9%。

过滤核的足迹必须留在正确填充的区域内。较宽的各向异性核可能超过边框，需限制各向异性、增加边框或拆分采样。不能对整个物理缓存直接生成普通mip链，因为相邻槽可能属于无关页面。**三线性过滤**通常分别查询相邻两个虚拟mip并混合，或由等价的专门布局处理；硬件跨物理槽缩小不能代替这一步。

在虚拟 LOD 为 1.25 的位置做三线性过滤，需要给第 1、2 级分别分配 0.75 和 0.25 的权重。若这两页都缺失，离它们最近的常驻祖先恰好都是第 3 级，会读到什么？

```text
第 1 级请求 ── 缺页 ── 第 2 级缺页 ──┐
                                     ├─ 第 3 级同一页同一位置
第 2 级请求 ─────────── 缺页 ────────┘
```

*两次 `vt_address` 返回的 `wanted` 不同，`key` 和 `physical` 相同。若过滤参数也相同，一次颜色读取就能供两路使用，反馈仍保留各自的请求。*

假设该点第 3 级的红色为 0.2。第 2 级先到且红色为 0.6 时，两路都会读到 0.6。等第 1 级的 1.0 也到齐，结果才变成 $0.75×1+0.25×0.6=0.9$。固定镜头还能看见两次亮度变化，可以逐帧对照页表发布的次序。

### 显式梯度缩放与采样

物理UV包含页号跳变，直接对它求导会在页边界产生巨大梯度。先由原始虚拟UV求导，选定驻留层后将梯度按 `n*B/C` 缩放，再用显式梯度采样。若缓存只提供单级页图像，应采用与该布局一致的过滤策略。

`virtualUV` 用于查页，可以先按 Wrap 或 Clamp 处理。`dUVdx` 和 `dUVdy` 要从处理前的连续坐标计算。若 `entry` 指向更粗的祖先页，梯度也要按该页所在层级的页数缩放。

*虚拟纹理物理坐标映射与显式梯度缩放采样（HLSL 片段）*

```hlsl
// @title: 物理采样 | 按实际驻留层重算 f，梯度按 nB/C 缩放后 SampleGrad
float4 SampleVirtualTexture(
    Texture2D<float4> physicalCache,
    SamplerState linearSampler,
    float2 virtualUV,
    float2 dUVdx,
    float2 dUVdy,
    PageEntry entry,
    uint basePages,
    float pageSize,
    float border,
    float cacheSize)
{
    float pagesPerSide = float(basePages >> entry.mip);
    float2 localFrac = frac(virtualUV * pagesPerSide); // 按实际驻留层重算页内局部坐标 f
    float slotStride = pageSize + 2.0 * border;
    float2 physTexel = float2(entry.slot) * slotStride + border + localFrac * pageSize;
    float2 physUV = physTexel / cacheSize;
    float gradScale = (pagesPerSide * pageSize) / cacheSize;
    return physicalCache.SampleGrad(linearSampler, physUV, dUVdx * gradScale, dUVdy * gradScale);
}
```

## 槽位发布与回收

假设页表版本 7 把人行道 A 指向槽 3，第 20 帧仍在使用这张表。现在要把槽 3 腾给屋顶 B，可以分三步完成。

1. 准备版本 8，移除 A 的映射。后续查询 A 和 B 时都暂用粗页。
2. 等使用版本 7 的命令全部取消或提交，并等 GPU 完成相关读取。若此时提前把 B 写入槽 3，第 20 帧就可能在人行道上画出屋瓦。
3. 上传 B 及其边框，建立上传与采样之间的同步，再让版本 9 把 B 指向槽 3。

双缓冲页表也需要跟踪各版本的使用时间，详见 [[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]]。

### 运行时虚拟纹理

运行时虚拟纹理把地形、道路或材质结果渲染到页中。消费方的地址机制相同，生产方还要维护脏页、更新频率和依赖。源材质变化而页未失效时会读到陈旧结果；页级更新也需要与正在使用该页的消费者同步。

例如路面新画了一条标线，渲染到缓存里的旧路面不会自动出现标线。除了标线覆盖的页面，还要更新从这些页面复制边框的相邻页，否则接缝处可能残留旧颜色。

### 槽位状态与安全回收

下例把等待旧读取结束的槽标为 `Retiring`。此时槽位仍占用缓存容量。递增 `pageTableVersion` 只记录版本变化，调用端还需实际移除旧映射。

*定义物理槽位状态并推进页表版本解绑旧映射（C++ 示例）*

```cpp
// @title: 槽位淘汰 | 推进页表版本移除旧映射，槽进入 Retiring 而不是立刻空闲
enum class SlotState : uint8_t { Free, Resident, Retiring, Uploading };

struct PhysicalSlot {
    SlotState state = SlotState::Free;
    uint64_t logicalPageKey = 0;
    uint64_t contentVersion = 0;
    uint64_t unmapFenceValue = 0;   // 旧页表版本最后一次被提交读取的 Fence
    uint32_t recordingPinCount = 0; // 引用旧页表版本的在录命令计数
};

bool BeginSlotEviction(PhysicalSlot& slot, uint64_t currentSubmitFence, uint64_t& pageTableVersion) {
    if (slot.state != SlotState::Resident) return false;
    pageTableVersion += 1; // 版本推进：新页表移除旧映射，待读帧继续走旧版本
    slot.unmapFenceValue = currentSubmitFence;
    slot.state = SlotState::Retiring;
    return true;
}
```

如果有旧命令在淘汰开始后才提交，`unmapFenceValue` 也要更新到覆盖最后一次读取的完成值。只有 `recordingPinCount` 归零且 GPU 已执行到该值，才可以进入 `Uploading`。

*检查录制计数与 GPU Fence 后复用物理槽位（C++ 示例）*

```cpp
// @title: 槽位复用 | 录制引用归零且 GPU 跑到 Fence 之后才允许覆写
bool TryReuseRetiredSlot(PhysicalSlot& slot, uint64_t completedGpuFence, uint64_t newPageKey) {
    if (slot.state != SlotState::Retiring) return false;
    if (slot.recordingPinCount > 0 || completedGpuFence < slot.unmapFenceValue)
        return false; // 旧版本仍在录制或 GPU 读取中，禁止覆写槽位
    slot.logicalPageKey = newPageKey;
    slot.contentVersion += 1;
    slot.state = SlotState::Uploading; // 推进内容版本并进入安全上传态
    return true;
}
```

## 验证方法

页边有细线、整块路面错位和短暂闪过屋瓦，分别指向过滤、地址换算和槽位复用。

| 机制环节 | 核心约束与公式 | 常见错误实现 | 引发的视觉或运行异常 |
|---|---|---|---|
| 物理坐标与页边框 | $uv_{phys}=(sS+b+fB)/C$，边框复制同层逻辑邻页纹素 | 仅复制本页边缘或额外叠加半纹素偏移 | 跨页出现明显接缝或整体偏移半个纹素 |
| 缺页祖先回退 | 按实际驻留祖先层页数 $n$ 重新计算 $p$ 与 $f$，钉住根页 | 沿用细页的局部坐标 $f$ 采样粗祖先页 | 缺页区域纹理拉伸错位，或触发非法驻留 |
| 梯度与多级过滤 | 对虚拟 UV 求导后按 $nB/C$ 缩放，使用显式梯度采样 | 直接对含页号跳变的物理 UV 求导，或对缓存直接生 Mip | 页边界出现巨大梯度黑线，相邻无关槽串色 |
| 尾部 Mip 处理 | 整数页公式覆盖 $0 \le m \le \log_2(N)$，更粗层独立存放 | 继续把整数页数除到小于 1 或误判缺少祖先 | 地址超范围异常或远景高频内容出现混叠 |
| 槽位替换与版本同步 | 先在新页表解除旧映射，等旧命令不再引用该槽且 GPU 读取结束后再覆写 | 先覆写物理槽再改页表，或忽略已录制未提交命令 | 旧帧短暂显示新页内容，画面出现闪烁串图 |

给逻辑页画上连续的道路标线和独立页号，再把相邻页分到不相邻的物理槽。先强制缺一页，标线应变模糊但仍接得上。再限制缓存容量，反复在路面和屋顶之间切换镜头。细节晚几帧出现可以来自上传延迟，页号短暂变成另一处的编号则要追踪旧映射。

运行 `python -B 知识库/examples/revision_06_08/test_reference.py` 可以复算首个纹素中心和祖先页坐标，也能查看没有可用回退页、页网格尺寸无效或进入尾部 Mip 时的处理。

## 相关主题

**试一试**　镜头走到路边，高清页还没到达。怎样让地砖图案留在原位？

> [!question]- 展开看推理
> 查找覆盖同一区域且已经驻留的较粗层级，用原来的虚拟坐标换算页内位置。清晰度可以暂时降低，图案位置应保持连续。

[[00_知识库说明/知识地图#纹理压缩和显存|返回专题，选择其他读法]]

- [[06_纹理技术/Texture Streaming|Texture Streaming]]、[[06_纹理技术/纹理图集|纹理图集]]
- [[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]]

## 参考资料

- [Epic，Streaming Virtual Texturing，UE5.6](https://dev.epicgames.com/documentation/en-us/unreal-engine/streaming-virtual-texturing-in-unreal-engine?application_version=5.6)：2026-10-22核读页面粒度、性能、Tile Border限制与反应式流送；本页地址公式是明确布局下的独立推导。
- [Epic，Runtime Virtual Texturing](https://dev.epicgames.com/documentation/en-us/unreal-engine/runtime-virtual-texturing-in-unreal-engine?application_version=5.6)：运行时页面内容生成与消费者关系；实际工程配置与捕获另验。
- [浅谈 Virtual Texture](https://zhuanlan.zhihu.com/p/138484024)：逻辑页/物理槽、页表与页边框的中文实现笔记，可与本页的地址公式逐项对照。
- [UE4中的虚拟纹理 Virtual Texturing](https://zhuanlan.zhihu.com/p/392599610)：RVT 的脏页标记与生产者/消费者同步，对应「运行时虚拟纹理」一节。
- [Unity实现移动平台超大地形RVT](https://zhuanlan.zhihu.com/p/300731406)：移动端落地时页尺寸、物理缓存与反馈裁剪的取舍。
