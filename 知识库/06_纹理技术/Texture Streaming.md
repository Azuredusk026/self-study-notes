# Texture Streaming

*[[00_知识库说明/知识地图#纹理压缩和显存|纹理压缩和显存专题]]　·　入门读 [[06_纹理技术/纹理压缩格式|纹理压缩格式]]*

相机已经停在招牌前，字却还糊着。等几帧会变清楚吗？有时高分辨率纹理正在上传，有时系统压根没打算加载它。这两种情况在画面上表现一模一样——都是糊——但排查方向完全相反：一个是**预算问题**（显存不够、优先级排在自己后面），另一个是**时序问题**（已经决定加载，但异步读盘、解码、上传还没跑完）。

把同一张纹理的三个 Mip 编号放在一起看，就能把这两件事分开。`desired` 表示画面需要哪一级，`target` 表示预算允许加载到哪一级，`resident` 表示着色器眼下能读到哪一级。沿着一次靠近招牌的过程，就能看出清晰度卡在哪一步。全文约定：mip 编号 0 为基级，编号越大越粗；字节数均指按块向上取整后的块载荷，不含上传对齐与驱动元数据；文中算例的层级与预算都按「可采样最细层」这一单一编号记账。

沿着一帧一帧的时间线，有四个环节会依次卡住清晰度：

1. **需求估计为什么会错**：UV 平铺倍率一变，`log2(rho)` 就要跟着挪两级；只看包围盒估密度会低估局部需求。
2. **预算分配为什么偏心**：一个按优先级排序的贪心算法，如何把 22 字节的余额全给排在前面的那张招牌，另一张永远只能读最粗一级。
3. **优先级反复横跳**：两张招牌体积交替领先一点点，预算同样合规，上传字节却一直在烧——滞回阈值要花多少清晰度时间去买。
4. **旧纹理什么时候敢释放**：已录制未提交的命令可能还引用旧视图，`recordingRefCount` 和 GPU Fence 两个条件缺一不可。

## 需求层级与实际驻留

mip编号0表示基级，编号越大越粗。本页把“**驻留mip**”定义为可采样的最细层r，r之后的粗层连续保留；这是一种按完整mip流送的模型。按页处理的系统见[[06_纹理技术/Virtual Texture|Virtual Texture]]。

设一段表面的世界长度为L米，UV跨度为q，纹理横向宽度为W纹素，这段表面投影为P像素，则每屏幕像素约覆盖 `rho = q*W/P` 个纹素，需求层级约为 `log2(rho)`。例如1024纹素覆盖256屏幕像素，需求为mip2。实现可向更细一侧取整并限制到有效范围；三线性过滤还要使相邻层可用。

L可以通过投影估计P，也可由几何UV密度估计q/L。各向异性、透视变化和不可见区域让对象级估计偏保守。像素反馈能更贴近实际采样，却增加读回和调度延迟。需求来自多个对象或相机时，按所需最细层合并，再参与预算分配。

### 需求估计误差

材质把UV乘4，同一屏幕区域会容纳更多次平铺，每像素覆盖的源纹素数也乘4，需求编号增加2级，即使用更粗mip。UV缩小到四分之一则需要更细2级。密度估计错误可能浪费驻留内存，也可能选出过粗层；各相机需求合并错误还可能让主视图被次视图降级。动态图集、粒子和程序UV需要显式提供密度或请求层级，不能仅由Bounds推断。

## 预算分配

令第k级的实际块载荷为B[k]，从r级开始驻留的载荷是 `S(r)=sum(B[r:])`。提升一层需要额外B[r-1]字节。块数按纹理尺寸向上取整，细长纹理和小mip都应逐级计算，见[[06_纹理技术/纹理压缩格式|纹理压缩格式]]。

### 镜头已经停住，为什么还差一级

拿 [[06_纹理技术/纹理采样与过滤|红线棋盘]] 做一段可重复的推镜头实验。让它从第 2 级开始驻留，靠近后短边方向需要第 0 级。1024 × 1024 的 BC1 基级占 512 KiB，第 1 级占 128 KiB。先假设只按块载荷计费，其他纹理的占用保持不变，上传也要花时间。

| 观察时刻 | 画面需要的最细级 | 预算允许的最细级 | 已经能读的最细级 |
|---|---|---|---|
| 远处静止 | 2 | 2 | 2 |
| 推近，余量 200 KiB | 0 | 1 | 2 |
| 第 1 级上传并发布 | 0 | 1 | 1 |
| 再腾出 500 KiB | 0 | 0 | 1 |
| 第 0 级上传并发布 | 0 | 0 | 0 |

第一次上传后还剩 72 KiB，停再久也装不下 512 KiB 的基级。又腾出 500 KiB，才有了 572 KiB 的余量。此时若仍然模糊，就检查请求、上传和发布各到了哪一步。三列都回到 0 后，斜视红线仍糊，再回头看过滤范围。

若镜头只看得见红线周围一小块，想在那 200 KiB 里先把局部看清，可以改算 [[06_纹理技术/Virtual Texture|一页纹理]] 的成本。对整级流送，下一步先看多张招牌同时争用这笔余量时怎样分配。

### 优先级调度模型

先算出保住所有纹理最粗一层需要多少字节。若连这部分都放不下，调整优先级也无济于事。若有余额，再依次给优先级高的纹理补上更细的层级，直到满足需求或余额不足。

*按优先级把显存分给最需要细节的纹理（伪代码）*

```text
target[i] = lastMip[i]
used = sum(bytes[i][target[i]])
若 used > budget：报告回退资源本身超出预算
按 priority 降序、资源ID升序遍历纹理 i：
    当 target[i] > desired[i]：
        added = bytes[i][target[i]-1]
        若 used + added > budget：结束当前纹理提升
        target[i] -= 1
        used += added
```

假设两张纹理各级的成本都是 `[64,16,4,1]` 字节，总预算 22 字节，两张都想读第 0 级。先给每张留 1 字节，再把剩下的 20 字节全部给优先级高的那张。它能读第 1 至 3 级，另一张只能读第 3 级。若招牌一直排在后面，等再久也不会变清楚。

可以把等待时间、可见面积或每字节带来的清晰度提升纳入排序。下面的 Python 示例保留固定优先级，便于复算需求和预算分别怎样影响结果。

*纹素密度需求层级估算与优先级预算分配（Python 示例）*

```python
# @title: 需求估算 + 优先级预算 | 先保回退层，再按优先级逐级加到 desired
import math

def estimate_desired_mip(uv_span: float, tex_width: int, screen_px: float, max_mip: int) -> int:
    texels_per_pixel = (uv_span * tex_width) / max(screen_px, 1e-6)
    mip = math.floor(math.log2(max(texels_per_pixel, 1.0)))
    return max(0, min(mip, max_mip))

def allocate_mip_targets(textures: list[dict], budget_bytes: int) -> dict[int, int]:
    # 每个纹理项含 id, priority, desired, mip_bytes (从 mip 0 到最粗回退层)
    targets = {t["id"]: len(t["mip_bytes"]) - 1 for t in textures}
    used = sum(t["mip_bytes"][targets[t["id"]]] for t in textures)
    if used > budget_bytes:
        raise ValueError("回退层总占用已超出显存预算")

    ordered = sorted(textures, key=lambda t: (-t["priority"], t["id"]))
    for tex in ordered:
        tid = tex["id"]
        while targets[tid] > tex["desired"]:
            added = tex["mip_bytes"][targets[tid] - 1]
            if used + added > budget_bytes:
                break
            targets[tid] -= 1
            used += added
    return targets
```

两张招牌在镜头里差不多大，投影面积交替领先一点点，可能让上传队列一直忙。沿用 22 字节的例子，[预算参考](../examples/revision_06_08/reference.py)的 `stream_targets` 先按 `(-priorities[i],i)` 排序。A 领先时目标是 `[1,3]`，下一帧 B 领先就变为 `[3,1]`。假设被挤掉的层立即丢弃，两帧之间又要为 B 取回 $16+4=20$ 字节。驻留量始终合规，传输量却随每次换位增加。

可以给排序加一点**滞回**，让挑战者领先到一定程度才换位。例如 A 已占用细层时，B 的投影面积要超过 A 的 1.1 倍才接替。两者在 100 和 102 像素之间交换时保留 A，B 增至 111、A 为 100 时再换。回放同一段镜头，同时记下上传字节和 B 从变大到清晰的时间，就能衡量这个门槛的代价。

## 上传发布与回收

### 目标确定后，什么时候能读到新层级

预算定下 `target` 之后，还隔着一次异步搬运。走近招牌时，屏幕上的字先变大，纹理需求随之改变。即使立刻分到了预算，新数据也得经过读取、解码和 GPU 上传。走远时顺序不同，系统要先让后续绘制改用粗层，再等先前的绘制用完细层。

```mermaid
flowchart LR
    Est["UV 密度投影或像素反馈\n计算需求层级 desired"] --> Merge["合并多对象与多相机需求\n(取最细所需层)"]
    Merge --> Budget["优先级预算调度器\n保留回退层后确定目标 target"]
    Budget --> Diff{"比较 target 与 resident"}
    Diff -->|"target 更细 (升级)"| Load["按资源/Mip/版本去重入队\n异步 IO 解码与暂存上传"]
    Load --> Sync["等待 GPU 上传完成并满足采样状态"]
    Sync --> Pub["发布新视图或页映射\n更新驻留层级 resident"]
    Diff -->|"target 更粗 (降级)"| Retire["未来绘制停止引用旧层\n等待录制保留退出与 GPU 完成"]
    Retire --> Free["释放旧物理存储\n更新实际占用与预算账本"]
```
*相机靠近物体时，需要更清晰的纹理。留意发出请求、上传完成和材质真正能采到细节这三个时刻。*

预算目标仅代表调度器期望的驻留层级，需要经过异步加载与上传才能变为可采样资源。请求应按“资源、mip、内容版本”去重，读取与解码完成后提交上传。GPU完成上传并满足采样访问状态后，才发布能访问新层的视图或页映射。发布前仍采样旧的有效层。

已经录好却尚未提交的命令也可能引用旧视图。等这些命令取消或提交，并等 GPU 执行完所有相关读取，才能释放旧存储。具体时序见 [[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]]。提高采样器的最小 LOD 只能改变读取范围，要腾出显存还得重建普通纹理、调整资源驻留或解除稀疏绑定。

预算还要扣除上传暂存、等待回收的旧资源及同时在途的请求。如果旧纹理与新纹理短时并存，只统计目标载荷会低估峰值。升降级使用不同阈值或延时，能避免相机在边界徘徊时反复读盘。

假设旧纹理占 21 字节，重建后的纹理也占 21 字节，上传暂存还要 8 字节。若三者共用同一预算，切换前峰值至少为 `21+21+8=50` 字节。若暂存区在独立的主机内存池，则应分别估算 42 字节纹理和 8 字节暂存。

### 旧纹理何时可以释放

同一纹理的同一级 Mip 可能刚刚换过内容，所以请求去重还要比较内容版本。待回收的分配则记录占用字节数、尚在录制的引用数和最后一次提交的 Fence 值。

*流送上传去重键与待回收资源记录（C++ 片段）*

```cpp
// @title: 去重键与回收记录 | 内容版本参与去重，回收同时盯录制引用与 Fence
struct StreamUploadKey {
    uint64_t resourceId;
    uint32_t targetMip;
    uint32_t contentVersion;
    bool operator==(const StreamUploadKey& o) const = default;
};

struct RetiredAllocation {
    uint64_t bytes;                 // 待释放物理存储字节数
    uint64_t lastSubmittedFence;    // 最后一次读取该旧层的 GPU Fence
    uint32_t recordingRefCount;     // 已录制但未提交的命令列表引用计数
};
```

下例假设每笔分配只统计一次。把旧资源移到 `pendingRetireBytes` 时，要从 `residentBytes` 扣除相同的字节数。若有引用旧视图的命令稍后才提交，还要更新 `lastSubmittedFence`，再减少录制引用计数。

*流送峰值显存账本与安全回收检查（C++ 片段）*

```cpp
// @title: 峰值账本与安全回收 | 升级前把在途暂存与待回收都算进峰值，回收要过两道关
struct StreamingBudgetLedger {
    uint64_t budgetBytes = 0;
    uint64_t residentBytes = 0;
    uint64_t inFlightStagingBytes = 0;
    uint64_t pendingRetireBytes = 0;

    bool CanStartUpgrade(uint64_t newTargetBytes, uint64_t stagingBytes) const {
        // 峰值须同时计入旧驻留、待回收与在途暂存，避免切换期超预算
        uint64_t peak = residentBytes + pendingRetireBytes
                      + inFlightStagingBytes + newTargetBytes + stagingBytes;
        return peak <= budgetBytes;
    }

    bool TryReclaim(const RetiredAllocation& alloc, uint64_t completedGpuFence) {
        if (alloc.recordingRefCount > 0 || completedGpuFence < alloc.lastSubmittedFence)
            return false;
        pendingRetireBytes -= alloc.bytes;
        return true;
    }
};
```

## 验证与诊断

假设走近后 `desired=0`、`target=1`、`resident=3`。上传完成可以让招牌从第 3 级变清晰到第 1 级，但要读到第 0 级，还需等预算腾出空间。

| 诊断状态差 | 直观画面表现 | 优先排查原因 | 关键观测指标与应对 |
|---|---|---|---|
| `desired` 偏粗 | 近距离表面持续糊化，预算尚有余量 | UV 密度或平铺倍率估算失准、次视图覆盖主视图 | 可视化 `desired` 层级，为动态图集与程序 UV 显式注入密度 |
| `target` 粗于 `desired` | 局部或低优先级纹理长期停在粗层 | 总显存预算不足、高优先级抢占、暂存与待回收峰值挤占 | 核对目标载荷 + 上传暂存 + 待回收峰值，引入等待时长权重 |
| `resident` 粗于 `target` | 相机走近或瞬移后迟缓变清晰 | 磁盘 IO 或解码积压、上传阻塞或新视图尚未同步发布 | 记录请求到发布耗时帧数、去重命中率与上传完成值 |
| 边界反复清晰与模糊切换 | 纹理周期性重读盘、带宽持续抖动 | 升降级沿用同一阈值引发临界震荡 | 为升降级设置滞回阈值或延迟回收窗口 |

下面的调试视图优先显示上传延迟。上例起初为蓝色，上传追上目标后转为黄红色。两种限制可以同时存在，要看每个阶段持续了多久，可以逐帧记录三个编号。

*三态层级差值屏幕诊断着色（HLSL 示例）*

```hlsl
// @title: 三态诊断着色 | 蓝青=上传滞后，黄红=预算受限，紫=驻留比需求更细
float3 VisualizeStreamingState(int desiredMip, int targetMip, int residentMip)
{
    int budgetGap = targetMip - desiredMip;   // >0 表示预算不足，目标层粗于需求层
    int uploadLag = residentMip - targetMip;  // >0 表示加载/上传尚未追上目标层

    if (uploadLag > 0)
    {
        float t = saturate(float(uploadLag) / 4.0);
        return lerp(float3(0.1, 0.7, 0.9), float3(0.0, 0.2, 1.0), t); // 蓝青：IO/上传滞后
    }
    if (budgetGap > 0)
    {
        float t = saturate(float(budgetGap) / 4.0);
        return lerp(float3(1.0, 0.75, 0.1), float3(0.95, 0.1, 0.1), t); // 黄红：预算受限
    }
    if (residentMip < desiredMip)
        return float3(0.7, 0.2, 0.85); // 紫：实际驻留细于需求（可回收余量）

    return float3(0.15, 0.75, 0.25); // 绿：三态一致，正常驻留
}
```

[预算分配示例](../examples/revision_06_08/reference.py)中的 `stream_targets` 可以复算两张纹理竞争预算的结果。运行 `python -B 知识库/examples/revision_06_08/test_reference.py` 还可对照最粗层超出预算时的行为。

## 相关主题

**试一试**　两张招牌在镜头里几乎一样大，投影面积每帧只差一两个像素。为什么显存没超预算，上传带宽却一直在抖？

> [!question]- 展开看推理
> 优先级排序每帧都在换位，被挤掉的层级立即丢弃，下一帧又要重新取回（见 22 字节的算例：$16+4=20$ 字节来回复传）。给排序加滞回阈值或延迟回收窗口，用「清晰得晚一点」换掉这笔抖动。

**接着读**　[[06_纹理技术/Virtual Texture|虚拟纹理]]　·　[[00_知识库说明/知识地图#纹理压缩和显存|回到专题自测]]

- [[23_引擎运行系统/资源依赖与异步加载|资源依赖与异步加载]]
- [[06_纹理技术/纹理压缩格式|纹理压缩格式]]、[[06_纹理技术/Virtual Texture|Virtual Texture]]
- [[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]]

## 参考资料

- [Unity 6.0，Mipmap streaming](https://docs.unity3d.com/6000.0/Documentation/Manual/TextureStreaming-introduction.html)：2026-10-22核读纹理内存预算、所需层级与流送限制；本页优先级算法为独立教学模型，与Unity内部实现区分。
- [Epic，Streaming Virtual Texturing，UE5.6](https://dev.epicgames.com/documentation/en-us/unreal-engine/streaming-virtual-texturing-in-unreal-engine?application_version=5.6)：传统整mip流送与基于可见页反馈的粒度区别。
- [浅谈 Virtual Texture](https://zhuanlan.zhihu.com/p/138484024)：整 Mip 流送的下一步——把粒度缩到页，同样的预算与驻留三段账照旧成立。
- [Unity实现移动平台超大地形RVT](https://zhuanlan.zhihu.com/p/300731406)：运行时按需绘制而非读盘时的流送时序差异。
