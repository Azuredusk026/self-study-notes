# Virtual Texture

巨大纹理中只有少量区域可见，整级加载会带入大量暂时用不到的内容。虚拟纹理把每级mip切成页，让逻辑页映射到有限的物理槽位。采样地址、缺页回退和槽位寿命必须一起成立，否则会出现接缝、错误页面或闪烁。

## 逻辑页与物理槽

以下模型使用正方形纹理，基级有N×N页，N为2的幂；每页内部为B×B纹素，边框宽b。本文页网格模型只覆盖整数层级 `0 <= m <= log2(N)`。第m级有 `n=N/2^m` 页，单个物理槽的边长为 `S=B+2b`。所有坐标先限定到[0,1)，Wrap材质先取小数部分，Clamp材质则处理1处的页索引上界。

给定虚拟UV，目标页坐标和页内位置为：

$$p=\lfloor uv\,n\rfloor,\qquad f=uv\,n-p.$$

页表键是(m,p.x,p.y)，表项至少记录槽坐标、有效位与内容版本。若槽坐标为s、物理缓存尺寸为C纹素，归一化采样坐标为：

$$uv_{physical}=\frac{sS+b+fB}{C}.$$

除法逐分量执行。这采用连续纹素边界坐标，页内第一个纹素中心对应f=0.5/B；公式不能再额外加半纹素。例：N=2、B=4、b=1，UV=(0.5625,0.0625)落在基级页(1,0)的首个纹素中心。该页映射到槽(1,0)、缓存为12×12时，物理UV为(7.5/12,1.5/12)。

到 `m=log2(N)` 时，整张纹理缩成一页，但这一页仍有 B×B 个内部纹素。完整纹理链更粗的 B/2、B/4 至 1×1 级属于尾部 mip，需要单独存放、打包或采用能够隔离过滤的布局；不能把本页的整数页数公式继续除到小于一。本文地址模型对这些层级明确报超范围，不把它们误报为缺少驻留祖先。产品也可以选择截断最粗层：UE5.6文档说明最低分辨率mip受Tile尺寸限制，高频内容可能因此出现混叠；这属于具体实现的画质取舍。

以下 C++ 机制片段以归一化虚拟坐标 `u, v`、整数层级 `mip` 与纹素单位的页网布局为输入，执行 Wrap/Clamp 归约、尾部 Mip 范围校验与物理缓存 UV 换算：

```cpp
// 机制片段：逻辑页索引计算、尾部 Mip 边界校验与物理 UV 映射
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

std::pair<float, float> ToPhysicalUV(
    const VirtualPageLayout& cfg, uint32_t slotX, uint32_t slotY, float localU, float localV)
{
    float stride = float(cfg.pageSize + 2u * cfg.borderSize);
    float invC = 1.0f / float(cfg.cacheSize);
    return {(slotX * stride + cfg.borderSize + localU * cfg.pageSize) * invC,
            (slotY * stride + cfg.borderSize + localV * cfg.pageSize) * invC};
}
```

## 缺页回退

虚拟纹理从虚拟 UV 寻址、页表查询、缺页回退到显式梯度物理采样的完整数据流如下：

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

目标页未驻留时，记录该目标键用于反馈，然后依次查找更粗层。每到一层都按该层n重新计算p和f，不能保留细页的局部坐标。例如UV=(0.75,0.25)在基级页(1,0)内的局部位置是(0.5,0.5)，回退到唯一根页后却应读取根页的(0.75,0.25)。

系统必须钉住根页或定义始终可用的占位纹理。祖先存在是资源保证；查询所有祖先仍未命中时应报告非法驻留状态。反馈去重后才进入IO队列，上传完成前继续使用祖先。

以下 HLSL 机制片段以归一化虚拟坐标 `virtualUV`（已归约至 $[0,1)$）与整数目标层 `targetMip` 为输入，查询页表并在缺页时向反馈缓冲写入目标页键，随后逐层向上重算页坐标寻找驻留祖先：

```hlsl
// 机制片段：页表查询、缺页反馈记录与祖先逐层重算回退
struct PageFeedbackKey { uint mip; uint pageX; uint pageY; };

bool ResolveResidentPage(
    Texture2D<uint4> pageTable, // 每层存储 (slotX, slotY, residentMip, validFlag)
    float2 virtualUV,
    uint targetMip,
    uint rootMip,
    uint basePages,
    out PageEntry outEntry,
    out PageFeedbackKey outMissingKey,
    out bool hadPageFault)
{
    outEntry = (PageEntry)0;
    hadPageFault = false;
    uint clampedTarget = min(targetMip, rootMip);
    uint2 targetPage = uint2(floor(virtualUV * float(basePages >> clampedTarget)));
    outMissingKey.mip = clampedTarget;
    outMissingKey.pageX = targetPage.x;
    outMissingKey.pageY = targetPage.y;

    for (uint m = clampedTarget; m <= rootMip; ++m)
    {
        uint pagesPerSide = basePages >> m;
        uint2 p = min(uint2(floor(virtualUV * float(pagesPerSide))), uint2(pagesPerSide - 1, pagesPerSide - 1));
        uint4 raw = pageTable.Load(int3(p, m));
        if (raw.w != 0)
        {
            outEntry.slot = raw.xy;
            outEntry.mip = m;
            outEntry.valid = 1;
            hadPageFault = (m > clampedTarget);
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

过滤核的足迹必须留在正确填充的区域内。较宽的各向异性核可能超过边框，需限制各向异性、增加边框或拆分采样。不能对整个物理缓存直接生成普通mip链，因为相邻槽可能属于无关页面。三线性过滤通常分别查询相邻两个虚拟mip并混合，或由等价的专门布局处理；硬件跨物理槽缩小不能代替这一步。

物理UV包含页号跳变，直接对它求导会在页边界产生巨大梯度。先由原始虚拟UV求导，选定驻留层后将梯度按 `n*B/C` 缩放，再用显式梯度采样。若缓存只提供单级页图像，应采用与该布局一致的过滤策略。

以下 HLSL 机制片段约定 `virtualUV` 已在调用端按 Wrap/Clamp 规则归约至 $[0,1)$、`dUVdx/dUVdy` 由原始虚拟 UV 求导得到，`entry` 为页表查询或祖先回退后的有效驻留表项，尺寸参数均以纹素为单位：

```hlsl
// 机制片段：虚拟纹理物理坐标映射与显式梯度缩放采样
struct PageEntry {
    uint2 slot;       // 物理槽坐标 s
    uint  mip;        // 命中或回退到的驻留祖先层 m
    uint  valid;      // 有效位
};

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
    float2 gridCoord = virtualUV * pagesPerSide;
    float2 localFrac = frac(gridCoord); // 按实际驻留层重算页内局部坐标 f

    float slotStride = pageSize + 2.0 * border;
    float2 physTexel = float2(entry.slot) * slotStride + border + localFrac * pageSize;
    float2 physUV = physTexel / cacheSize;

    float gradScale = (pagesPerSide * pageSize) / cacheSize;
    return physicalCache.SampleGrad(linearSampler, physUV, dUVdx * gradScale, dUVdy * gradScale);
}
```

## 槽位发布与回收

槽位替换先更新未来页表以解除对旧内容的引用，再等待旧页表版本的录制保留退出，以及所有已提交的读取工作结束。已录制但尚未提交的命令仍可消费旧映射，完成值之外还要保留这份引用，具体协议见[[13_渲染架构/GPU资源生命周期]]。然后上传新页和边框，完成同步，最后发布带新版本的映射。仅等待上传完成不足以保护仍读取旧页的帧。

页表采用逐帧版本或双缓冲时，还要跟踪每个版本的完成值；CPU完成IO只代表主机侧源数据就绪，纹理仍需完成GPU上传与同步后才可采样。缓存容量、在途上传和等待回收槽分别记账，防止把同一槽重复分配。

### 运行时虚拟纹理

运行时虚拟纹理把地形、道路或材质结果渲染到页中。消费方的地址机制相同，生产方还要维护脏页、更新频率和依赖。源材质变化而页未失效时会读到陈旧结果；页级更新也需要与正在使用该页的消费者同步。

设页表版本7把逻辑页A指向槽3，GPU帧20仍在读取版本7。CPU想把槽3给B，先准备版本8移除A，但不能立刻覆盖槽3：帧20依然可能按旧表读取。等帧20的完成值到达，再上传B及其边框；上传完成并建立采样依赖后，版本9才发布B→槽3。版本8期间A回退祖先，B也继续缺页。

如果先上传B、再删除A的映射，A会短暂显示B的内容；如果只修改当前页表却忽略在途旧版本，也有相同风险。页表版本与槽内容版本共同决定一次采样的身份。

以下 C++ 最小参考实现刻画物理槽位的四态生命周期与页表版本推进协议，确保旧映射先在页表解绑并等待录制保留与 GPU Fence 全部完成后才允许覆写槽位：

```cpp
// 最小参考实现：物理槽位解绑、Fence 回收与新版本页表发布状态机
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

bool TryReuseRetiredSlot(PhysicalSlot& slot, uint64_t completedGpuFence, uint64_t newPageKey) {
    if (slot.state != SlotState::Retiring) return false;
    if (slot.recordingPinCount > 0 || completedGpuFence < slot.unmapFenceValue)
        return false; // 旧版本仍在录制或 GPU 读取中，禁止覆写槽位
    slot.logicalPageKey = newPageKey;
    slot.contentVersion += 1;
    slot.state = SlotState::Uploading;
    return true;
}
```

## 验证方法

下表汇总了虚拟纹理五个关键环节的设计契约与违背后的典型故障：

| 机制环节 | 核心约束与公式 | 常见错误实现 | 引发的视觉或运行异常 |
|---|---|---|---|
| 物理坐标与页边框 | $uv_{phys}=(sS+b+fB)/C$，边框复制同层逻辑邻页纹素 | 仅复制本页边缘或额外叠加半纹素偏移 | 跨页出现明显接缝或整体偏移半个纹素 |
| 缺页祖先回退 | 按实际驻留祖先层页数 $n$ 重新计算 $p$ 与 $f$，钉住根页 | 沿用细页的局部坐标 $f$ 采样粗祖先页 | 缺页区域纹理拉伸错位，或触发非法驻留 |
| 梯度与多级过滤 | 对虚拟 UV 求导后按 $nB/C$ 缩放，使用显式梯度采样 | 直接对含页号跳变的物理 UV 求导，或对缓存直接生 Mip | 页边界出现巨大梯度黑线，相邻无关槽串色 |
| 尾部 Mip 处理 | 整数页公式覆盖 $0 \le m \le \log_2(N)$，更粗层独立存放 | 继续把整数页数除到小于 1 或误判缺少祖先 | 地址超范围异常或远景高频内容出现混叠 |
| 槽位替换与版本同步 | 先在新页表解除旧映射，待录制保留与 GPU 帧完成后覆写槽位 | 先覆写物理槽再改页表，或忽略已录制未提交命令 | 旧帧短暂显示新页内容，画面出现闪烁串图 |

给每页填唯一颜色并叠加页号，分别检查页边界、父页回退和槽位循环替换。测试相机瞬移、反馈延迟与缓存不足，记录实际驻留层、缺页数量和从请求到可用的帧数。过滤测试使用逻辑上连续、物理上不相邻的页。

运行 `python -B 知识库/examples/revision_06_08/test_reference.py` 验证页首纹素中心、祖先局部坐标、无回退错误，以及非2的幂网格和超出模型尾部层级的拒绝。CPU模型只计算地址；页表纹理、GPU反馈、RVT写入、跨页过滤和性能均为尚未验证。

## 相关主题

- [[06_纹理技术/Texture Streaming]]、[[06_纹理技术/纹理图集]]
- [[13_渲染架构/GPU资源生命周期]]

## 参考资料

- [Epic，Streaming Virtual Texturing，UE5.6](https://dev.epicgames.com/documentation/en-us/unreal-engine/streaming-virtual-texturing-in-unreal-engine?application_version=5.6)：2026-10-22核读页面粒度、性能、Tile Border限制与反应式流送；本文地址公式是明确布局下的独立推导。
- [Epic，Runtime Virtual Texturing](https://dev.epicgames.com/documentation/en-us/unreal-engine/runtime-virtual-texturing-in-unreal-engine?application_version=5.6)：运行时页面内容生成与消费者关系；实际工程配置与捕获另验。
