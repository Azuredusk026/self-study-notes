# Texture Streaming

相机走近物体，着色器需要更细的mip，而上传可能还没有结束。纹理流送因此要分别记录采样需求、预算目标和实际驻留状态。只有理解这三个状态的差距，才能区分低清来自估计错误、预算不足还是加载延迟。

## 需求层级与实际驻留

mip编号0表示基级，编号越大越粗。本文把“驻留mip”定义为可采样的最细层r，r之后的粗层连续保留；这是一种按完整mip流送的模型。按页处理的系统见[[06_纹理技术/Virtual Texture]]。

设一段表面的世界长度为L米，UV跨度为q，纹理横向宽度为W纹素，这段表面投影为P像素，则每屏幕像素约覆盖 `rho = q*W/P` 个纹素，需求层级约为 `log2(rho)`。例如1024纹素覆盖256屏幕像素，需求为mip2。实现可向更细一侧取整并限制到有效范围；三线性过滤还要使相邻层可用。

L可以通过投影估计P，也可由几何UV密度估计q/L。各向异性、透视变化和不可见区域让对象级估计偏保守。像素反馈能更贴近实际采样，却增加读回和调度延迟。需求来自多个对象或相机时，按所需最细层合并，再参与预算分配。

### 需求估计误差

材质把UV乘4，同一屏幕区域会容纳更多次平铺，每像素覆盖的源纹素数也乘4，需求编号增加2级，即使用更粗mip。UV缩小到四分之一则需要更细2级。密度估计错误可能浪费驻留内存，也可能选出过粗层；各相机需求合并错误还可能让主视图被次视图降级。动态图集、粒子和程序UV需要显式提供密度或请求层级，不能仅由Bounds推断。

## 预算分配

令第k级的实际块载荷为B[k]，从r级开始驻留的载荷是 `S(r)=sum(B[r:])`。提升一层需要额外B[r-1]字节。块数按纹理尺寸向上取整，细长纹理和小mip都应逐级计算，见[[06_纹理技术/纹理压缩格式]]。

### 优先级调度模型

一个可解释的优先级调度器先为所有纹理保留最粗回退层，再按优先级分配更细层（输入各纹理的回退层与优先级列表，输出目标驻留层级 `target`）：

```text
// @title: 优先级预算分配调度器伪代码 | 算法伪代码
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

这是明确偏向高优先级资源的教学策略。它可能让低优先级资源长期停在粗层；实际产品还可加入等待时间、可见面积和每字节画质收益。两张纹理每级成本均为[64,16,4,1]字节、总预算22字节时，高优先级纹理能驻留1—3级共21字节，另一张仅保留3级1字节。

以下 Python 最小参考实现对应上述纹素密度层级估算（输入 UV 跨度 `uv_span`、基级纹素宽 `tex_width` 与屏幕投影像素 `screen_px`）及字节预算优先级分配（`mip_bytes` 按从 mip 0 到最粗回退层排列）：

```python
# @title: 纹素密度需求层级估算与优先级预算分配 | Python 最小参考实现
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

## 上传发布与回收

### 三态流转与峰值账本

流送系统由 `desired`、`target`、`resident` 三态驱动升级发布与降级回收，下列流程图重点标出了上传完成同步点与录制引用退出门禁：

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
*Fig. 01 · 流程图：纹理流送三态驱动的升级发布与降级回收机制。*

预算目标仅代表调度器期望的驻留层级，需要经过异步加载与上传才能变为可采样资源。请求应按“资源、mip、内容版本”去重，读取与解码完成后提交上传。GPU完成上传并满足采样访问状态后，才发布能访问新层的视图或页映射。发布前仍采样旧的有效层。

降低目标层级时，先让未来绘制停止访问被淘汰层，再等待旧视图的录制保留全部退出、已提交GPU使用全部结束，随后释放对应物理存储。尚未提交的命令也可能引用旧层，不能只检查已提交完成值；三态保留与回收协议见[[13_渲染架构/GPU资源生命周期]]。仅提高Sampler的最小LOD只会限制采样层级，实际显存释放需要通过普通资源重建、可驻留资源或稀疏绑定对应的接口执行。

预算还要扣除上传暂存、等待回收的旧资源及同时在途的请求。如果旧纹理与新纹理短时并存，只统计目标载荷会低估峰值。升降级使用不同阈值或延时，能避免相机在边界徘徊时反复读盘。

假设旧资源驻留21字节，新目标载荷也是21字节，重建期间还需要8字节上传暂存。上传与切换前的峰值至少为`21+21+8=50`字节，不能只按最终21字节判断预算充足。发布新视图后，旧资源仍可能被两帧前的命令引用；它只能在对应完成值达到以后从等待回收账本移除。降低target而resident暂未降低时，预算管理应反映这份实际差额。

### 安全回收门禁

以下 C++ 机制片段先定义按资源、Mip 与内容版本去重的上传请求键 `StreamUploadKey`，以及记录字节数、已提交 Fence 与录制引用计数的待回收分配 `RetiredAllocation`：

```cpp
// @title: 流送上传去重键与待回收资源记录 | C++ 机制片段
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

把请求身份与淘汰记录拆出后，预算账本只需维护四类字节池的即时守恒：升级前校验叠加在途暂存与待回收旧层的峰值是否超出 `budgetBytes`，回收时核对 `recordingRefCount` 归零且 `completedGpuFence` 追上 `lastSubmittedFence`：

```cpp
// @title: 流送峰值显存账本与安全回收检查 | C++ 机制片段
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

### 三态差值诊断

下表按 `desired`、`target`、`resident` 三态差值汇总流送低清与抖动问题的定位路径：

| 诊断状态差 | 直观画面表现 | 优先排查原因 | 关键观测指标与应对 |
|---|---|---|---|
| `desired` 偏粗 | 近距离表面持续糊化，预算尚有余量 | UV 密度或平铺倍率估算失准、次视图覆盖主视图 | 可视化 `desired` 层级，为动态图集与程序 UV 显式注入密度 |
| `target` 粗于 `desired` | 局部或低优先级纹理长期停在粗层 | 总显存预算不足、高优先级抢占、暂存与待回收峰值挤占 | 核对目标载荷 + 上传暂存 + 待回收峰值，引入等待时长权重 |
| `resident` 粗于 `target` | 相机走近或瞬移后迟缓变清晰 | 磁盘 IO 或解码积压、上传阻塞或新视图尚未同步发布 | 记录请求到发布耗时帧数、去重命中率与上传完成值 |
| 边界反复清晰与模糊切换 | 纹理周期性重读盘、带宽持续抖动 | 升降级沿用同一阈值引发临界震荡 | 为升降级设置滞回阈值或延迟回收窗口 |

同时显示desired、target、resident三个层级。desired过粗先查UV密度与投影；target比desired粗先查预算竞争；resident比target粗再查IO、解码、上传完成值和发布状态。瞬移、多个相机、动态材质与预算耗尽分别测试，并记录低清持续帧数。

以下 HLSL 最小参考实现将像素对应的 `desiredMip`、`targetMip` 与 `residentMip` 整数层级映射为屏幕诊断叠色，用于区分预算短缺、上传延迟与过度驻留：

```hlsl
// @title: 三态层级差值屏幕诊断着色 | HLSL 最小参考实现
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

[reference.py](../examples/revision_06_08/reference.py)的`stream_targets`实现上述预算分配，运行 `python -B 知识库/examples/revision_06_08/test_reference.py` 检查回退超预算、优先级分配与达到目标后的停止。模型未创建纹理或执行IO；引擎运行与GPU驻留测量为尚未验证。

## 相关主题

- [[23_引擎运行系统/资源依赖与异步加载]]
- [[06_纹理技术/纹理压缩格式]]、[[06_纹理技术/Virtual Texture]]
- [[13_渲染架构/GPU资源生命周期]]

## 参考资料

- [Unity 6.0，Mipmap streaming](https://docs.unity3d.com/6000.0/Documentation/Manual/TextureStreaming-introduction.html)：2026-10-22核读纹理内存预算、所需层级与流送限制；本文优先级算法为独立教学模型，与Unity内部实现区分。
- [Epic，Streaming Virtual Texturing，UE5.6](https://dev.epicgames.com/documentation/en-us/unreal-engine/streaming-virtual-texturing-in-unreal-engine?application_version=5.6)：传统整mip流送与基于可见页反馈的粒度区别。
