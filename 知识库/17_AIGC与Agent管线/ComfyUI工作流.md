# ComfyUI工作流

*[[00_知识库说明/知识地图#图像生成与条件控制|图像生成与条件控制专题]]　·　入门读 [[17_AIGC与Agent管线/扩散模型|扩散模型]]*

一次出图要把模型、提示词、噪声、采样和解码按顺序接起来。**ComfyUI** 用节点和连线保存这些依赖，方便替换某一步，也让另一台机器可以按同一份执行图发起请求。对美术生产来说，它的价值不在单点功能，而在把“这张图是怎么来的”变成一份可版本化、可复现的**执行图**（Execution Graph）：换 VAE、换 LoRA、加一路控制图，都只是改一条连线。

本文统一按 API 格式的执行图来讲：节点用字符串 ID 标识，每个节点记录 `class_type` 与 `inputs`，上游连接写成 `[节点ID, 输出槽位]` 这样的二元组；潜变量的空间步幅固定为 8 像素，因此 `width`、`height` 必须是 8 的倍数；时间线上只区分三个状态——服务器接纳的 Queued、设备实际开始的 Running、以及由产物校验决定的 Succeeded。下面所有排查都在这套约定下展开。

一个工作流有两个保存节点，服务器却只返回一个文件名。要判断另一张图卡在哪里，先沿连线核对两个分支的输入，再按请求编号查询执行历史，最后核对文件。界面里的连线、服务器执行记录和磁盘产物分别回答不同的问题。顺着一次提交走完，会依次撞上四个坑：

1. **VAE 与底模错配**：端口类型兼容，潜变量通道与缩放语义却对不上，图能出，颜色发灰发绿。
2. **共享上游的等待计数**：一个加载器连出两条线给同一节点，按连线数计数就会永远卡在等待态。
3. **参数与版本没锁住**：同名的权重文件被覆盖、自定义节点改了默认值，固定种子也复现不出同一张图。
4. **回执丢失与部分产物**：`/prompt` 响应丢了、WebSocket 断了、批量只回来一半，如何区分“未知”与“失败”。

## 执行图与数据语义

### 采样输入与解码器

检查点加载器可同时给出去噪模型、文本编码器和 VAE。正负文本分别编码为条件，初始潜变量提供空间尺寸与批量，采样器输出去噪潜变量，VAE 再解码成图像。

先看采样器接收哪些条件，再沿潜变量追到解码和保存节点。

```mermaid
flowchart LR
    CL["Checkpoint Loader"] -->|"Model"| SP["Sampler"]
    CL -->|"Text Encoder"| TE["Positive / Negative 条件"]
    TE --> SP
    EL["Empty Latent"] --> SP
    SP -->|"Denoised Latent"| VD["matching VAE Decode"]
    VD --> SI["Save Image"]
```

*文本编码器提供条件，采样器更新潜变量，匹配的 VAE 把结果解码成图像。*

图中的每条线都连接一个明确输出槽。例如模型、文本编码器和 VAE 即使来自同一加载器，也是不同输出。把 VAE 接到解码器只说明它接受该类型。不同模型使用的潜变量通道、尺度和训练语义仍须匹配。错误 VAE 有时仍能输出图片，须通过模型身份校验与视觉检查排查颜色异常。采样与条件模型机制分别见 [[17_AIGC与Agent管线/扩散模型|扩散模型]]、[[17_AIGC与Agent管线/生成条件控制|生成条件控制]]。

### 执行图与界面布局

编辑器保存的工作流还含节点位置等界面数据。API 执行图按节点 ID 记录类型与输入，上游连接表达为节点 ID 和输出槽。假设采样器引用加载器的模型输出，而解码器误引用另一加载器的 VAE，只按截图检查顺序就可能漏掉这份差异。提交前须检查实际节点引用关系与模型身份，连线颜色只反映端口类型。

从采样器和解码器沿连线向上查找，可以确定两者实际使用的模型和 VAE。

*沿节点连线找到模型与解码器的输入（Python 片段）*

```python
# @title: 沿连线回溯上游节点 | 把 inputs 里的 [节点ID, 槽位] 二元组解析成真实来源
from typing import Dict, Tuple

def _upstream_node(graph: Dict[str, Dict], node_id: str, input_key: str) -> Tuple[str, int]:
    ref = graph[node_id]["inputs"].get(input_key)
    if not isinstance(ref, list) or len(ref) != 2:
        raise ValueError(f"Missing link: {node_id}.{input_key}")
    return str(ref[0]), int(ref[1])

def verify_sampler_vae_binding(
    api_graph: Dict[str, Dict],
    sampler_id: str,
    vae_decode_id: str,
    ckpt_to_allowed_vaes: Dict[str, set],
) -> Tuple[str, str]:
    ckpt_node, model_slot = _upstream_node(api_graph, sampler_id, "model")
    vae_node, vae_slot = _upstream_node(api_graph, vae_decode_id, "vae")
```

找到上游节点后，再核对输出槽位和模型兼容表。节点名称相同也可能接入了不同的数据。

*检查模型与 VAE 的实际来源（Python 片段）*

```python
# @title: 检查模型与 VAE 的实际来源 | CheckpointLoaderSimple 的 VAE 必须是同一节点的 2 号槽
    if model_slot != 0:
        raise ValueError(f"Unexpected model output slot: {model_slot}")
    ckpt_name = api_graph[ckpt_node]["inputs"]["ckpt_name"]
    if api_graph[vae_node]["class_type"] == "CheckpointLoaderSimple":
        if vae_node != ckpt_node or vae_slot != 2:
            raise ValueError("VAEDecode references mismatched CheckpointLoaderSimple VAE")
        return ckpt_name, ckpt_name
    vae_name = api_graph[vae_node]["inputs"]["vae_name"]
    if vae_name not in ckpt_to_allowed_vaes.get(ckpt_name, set()):
        raise ValueError(f"Incompatible VAE {vae_name} for checkpoint {ckpt_name}")
    return ckpt_name, vae_name
```

### 一个节点连出两条线，要等几次完成

连线查完，接着看调度器怎么数等待。把检查点加载器输出的模型和编码器交给同一个自定义节点，再接一张控制图。假设输入都必须计算且没有缓存。插槽有三个，需要等待的上游任务只有两个。

```text
加载器 ┬─ 模型 ───┐
       └─ 编码器 ─┼→ 自定义节点
读图 ──── 控制图 ─┘
```

[ComfyUI v0.3.26 的 `add_strong_link`](https://github.com/comfyanonymous/ComfyUI/blob/v0.3.26/comfy_execution/graph.py#L101-L107)第一次见到这对上下游节点才增加 `blockCount`，再按输出插槽登记连接。如果按三条线加三次，每个上游完成时却只减一次，两个任务都结束后计数仍为 1。排查卡住的节点时，先按上游 ID 去重核对等待数，再逐个插槽核对数据类型。两条线可以共享一次完成通知，取值时仍要各自读取。

## 固定依赖与参数

### 模型版本

同一名称的检查点可能被另一份权重覆盖，所以任务保存模型、VAE、LoRA 与控制模型的内容哈希，并固定 ComfyUI 与自定义节点提交。模型登记库用逻辑 ID 映射工作进程的本地路径，启动时校验内容，避免工作流依赖某个人电脑的绝对目录。模型获取与许可登记在执行前完成，生成进程只读取已登记依赖。

### 请求参数与复现条件

一份完整请求需要记录文本、种子、宽高与批量、采样步数、CFG、采样器与调度器、去噪强度，以及适配器权重、活动窗口、参考图和遮罩。每个字段定义范围和单位，排队前拒绝不存在的模型、非法尺寸及不兼容组合。工作流哈希与请求参数一起进入任务记录，否则内部节点的默认值改变会成为未记录的输入变化。

固定种子只固定随机输入的一部分。框架、精度、计算核、GPU 和批量顺序还可能改变求值，基准输出因此附环境信息。自定义节点是可执行代码，依赖和文件访问也属于环境。固定版本、隔离工作目录和审查节点代码，才有可控制的升级范围。

把像素尺寸、采样设置和执行图放进同一个请求，再为工作流生成摘要。

*定义一次生成请求所需的参数（Python 片段）*

```python
# @title: 定义一次生成请求 | 用不可变数据类锁住尺寸、步数、CFG 与批量
import hashlib
import json
from dataclasses import dataclass
from typing import Dict

@dataclass(frozen=True)
class RenderRequest:
    ckpt_id: str
    vae_id: str
    width_px: int
    height_px: int
    steps: int
    cfg: float
    seed: int
    batch_size: int
```

请求入队前核对潜空间步幅和采样范围，并为执行图与模型依赖留下可复查的摘要。

*校验生成参数并固定工作流版本（Python 片段）*

```python
# @title: 校验生成参数并固定工作流版本 | 尺寸须为潜空间步幅整数倍，执行图按键排序后取哈希
def freeze_render_job(req: RenderRequest, workflow_api: Dict,
                      model_hashes: Dict[str, str], latent_stride_px: int = 8) -> Dict:
    for mid in (req.ckpt_id, req.vae_id):
        if mid not in model_hashes:
            raise KeyError(f"Unregistered model id: {mid}")
    if req.width_px <= 0 or req.height_px <= 0 or req.width_px % latent_stride_px or req.height_px % latent_stride_px:
        raise ValueError("Dimensions must be positive multiples of latent stride")
    if not (1 <= req.steps <= 150) or not (1.0 <= req.cfg <= 20.0) or req.batch_size < 1:
        raise ValueError("Sampling parameters out of allowed bounds")
    wf_bytes = json.dumps(workflow_api, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "workflow_sha256": hashlib.sha256(wf_bytes).hexdigest(),
        "ckpt_sha256": model_hashes[req.ckpt_id],
        "vae_sha256": model_hashes[req.vae_id],
        "params": req.__dict__,
    }
```

## 提交与完成确认

### 请求与执行记录

外围任务先保存请求，再向服务提交 API 图。自托管`/prompt`校验并接纳后返回`prompt_id`。任务记录把自己的 job ID 与该 ID 关联，随后通过`/ws`观察进度，并用`/history/{prompt_id}`查询完成记录。

*追踪请求编号并验证输出文件（伪代码）*

```text
// @title: 提交与确认的状态推进 | 先落盘可重建输入，再用产物校验决定终态
// 先保存可重建请求的输入。
job = persist(workflowHash, inputHashes, parameters, expectedOutputNodes)
// 服务器接收请求后返回标识。
reply = POST /prompt with API graph
persist mapping(job.id, reply.prompt_id)
// 进度事件用于观察执行。
observe /ws; recover status through /history/{prompt_id}
// 最终状态取决于产物校验。
validate every expected output
commit output manifest, then mark job Succeeded
```

这是接口协议伪代码，请求库、认证和服务地址由部署提供。收到提交响应时任务只是 Queued，服务实际开始后才是 Running。假设 job17 已保存 prompt_id=Q，WebSocket 在生成途中断开。恢复后继续查询 Q，避免另行提交 job18。连接断开仅表示通信中断，GPU 计算可能仍在继续，贸然重发新请求会引发重复执行。

把客户端任务号、服务返回的 `prompt_id` 和预期保存节点写在同一条记录里。例如需要节点 9 的预览图和节点 14 的成品，先检查历史中是否有两份输出。若节点 14 已返回路径但文件无法解码，重点检查写入是否结束和存储是否可读。只收到节点 9 的完成事件时，还应继续等待整个请求的终态。

### 回执丢失后的核对

更困难的情况是服务接纳了请求，提交响应却丢失，外围没有拿到 prompt_id。此时超时属于结果未知状态，服务本身也不会按外围 job ID 去重。执行层须依赖可查询的操作登记、受控输出标识与产物对账确认状态。缺少这些能力时先保持未知状态并在暂存区排查，防止重复发布。通用恢复边界见 [[17_AIGC与Agent管线/Agent资产管线|Agent资产管线]]。

断线后用原 `prompt_id` 找到执行历史，再按预期保存节点检查每一个输出文件。

*分块读取文件并计算 SHA-256（Python 片段）*

```python
# @title: 分块读取文件并计算 SHA-256 | 大图与视频逐块更新摘要，避免一次性读入内存
import hashlib
from pathlib import Path
from typing import Dict, List, Set, Tuple

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()
```

把文件摘要和历史记录里的输出节点一一对应。缺少任意预期文件时，清单仍然不完整。

*按请求历史逐项确认生成结果（Python 片段）*

```python
# @title: 按历史逐项确认产物 | 每张图数量、存在性、非空与摘要全通过才返回 Succeeded
def reconcile_history_outputs(
    history_record: Dict[str, Dict],
    expected_nodes: Set[str],
    staging_dir: Path,
    expected_batch_size: int,
) -> Tuple[str, List[Dict[str, str]]]:
    outputs = history_record.get("outputs", {})
    manifest: List[Dict[str, str]] = []
    for node_id in sorted(expected_nodes):
        images = outputs.get(node_id, {}).get("images", [])
        if len(images) != expected_batch_size:
            return "PartialFailed", manifest
        for item in images:
            file_path = staging_dir / item["subfolder"] / item["filename"]
            if not file_path.is_file() or file_path.stat().st_size == 0:
                return "PartialFailed", manifest
            manifest.append({
                "node_id": node_id,
                "path": str(file_path),
                "sha256": sha256_file(file_path),
            })
    return "Succeeded", manifest
```

## 产物清单与发布

历史完成记录只说明节点报告了输出。任务还需确认所有预期输出节点都有对应文件，文件可读取、尺寸和格式正确，再计算哈希。假设请求批量 2，清单只发现 1 张 512×512 图，任务保持部分失败。把这一张标成整个批量完成会丢失一个输出，而且重试时无法区分哪些文件属于旧尝试。

每次尝试使用任务 ID 与变体 ID 组织文件名和暂存目录。提示词仅作为清单内容保存，避免直接拼接路径，以防非法字符、私人信息或过长文本引发路径异常。清单记录输入、全部种子、工作流与依赖哈希、实际环境、输出哈希与颜色空间、父任务、后处理和审核状态。嵌入图片的元数据只是便捷副本，编辑软件清除它以后，独立清单仍能恢复来源。

正式入口在整组产物验证后切换，已批准关键帧则按内容版本锁定。视频任务若逐帧独立生成，可以按失败帧重跑。联合去噪或跨帧状态任务须从片段检查点恢复，直接替换单帧会破坏原有跨帧时序关系。

## 失败、取消与容量

### 显存与请求规模

OOM 反映当前请求与设备容量不匹配。相同参数持续重试会反复触发显存溢出并阻塞后续任务。调度器限制 GPU 并发与显存峰值，可改用更大设备，或按允许范围降低批量、分辨率与精度。改变生成参数后使用新变体 ID，原始请求与降级结果分别保留。

### 取消确认与失败验证

取消也先记录请求，再等待执行终态，之后才清理该尝试的临时文件。后台仍在写入时删除目录容易导致清理失败，或留下随后落盘的孤立文件。自定义节点异常保存输入、节点版本、堆栈和已生成文件，由调度器判断是否可重试。工作进程退出后，还要确认其外部子进程已停止写入。

验收覆盖缺模型、VAE 不匹配、提交响应丢失、WebSocket 中断、OOM、批量部分输出和取消后迟到写入。每个输入都能对应到图引用、任务状态或文件清单中的具体证据。模型画面质量另由固定验证集判断。

| 异常场景 | 根因与状态边界 | 调度器处置动作 | 核对与取证依据 |
|---|---|---|---|
| 缺模型或权重覆盖 | 逻辑名指向缺失或变更后的权重文件 | 排队前直接拒绝，按内容哈希校准模型登记库 | 检查点 / VAE / LoRA 的 SHA-256 与逻辑 ID 映射 |
| VAE 与底模不匹配 | 端口类型兼容但潜变量通道或缩放语义失配 | 终止当前变体，修正 API 图节点引用槽位 | API 执行图节点 ID 引用关系与视觉色偏检查 |
| WebSocket 中断 | 推送通道断开，GPU 端任务可能仍在运行 | 复用已持久化的 `prompt_id` 轮询 `/history/{prompt_id}` | 任务表中的 `job_id -> prompt_id` 映射记录 |
| `/prompt` 提交响应丢失 | 请求可能已被服务端入队，外围未获 `prompt_id` | 标记结果未知并冻结自动重发，转暂存区对账 | 操作登记表、受控输出前缀与服务端队列记录 |
| GPU OOM 显存溢出 | 批量、分辨率或精度超出当前设备容量上限 | 路由更大显存设备，或新建变体 ID 降级参数 | 显存峰值日志、设备规格与新旧变体参数记录 |
| 批量部分输出或迟到写入 | 部分输出节点缺图，或取消时后台进程仍在落盘 | 保持 `PartialFailed`。取消须等待终态后再清理暂存 | 预期输出节点集合、文件可读性校验与进程退出状态 |

## 示例的适用范围

自托管服务的 `/prompt`、`/history` 和 `/ws` 分别负责提交、查询和事件通知。部署时要核实历史保留时长以及自定义节点的输出字段。历史已清理时，仍需靠独立保存的文件清单确认结果。

## 相关主题

**试一试**　换一台机器打开同一个工作流，为什么固定种子仍可能出不同的图？

> [!question]- 展开看推理
> 还要对照模型权重、采样器、节点实现、精度和依赖版本。工作流记录连接关系，外部文件可能仍有差异。

[[00_知识库说明/知识地图#图像生成与条件控制|返回专题，选择其他读法]]

- [[17_AIGC与Agent管线/Agent资产管线|Agent资产管线]]
- [[17_AIGC与Agent管线/扩散模型|扩散模型]]
- [[17_AIGC与Agent管线/视频生成时序一致性|视频生成时序一致性]]

## 参考资料

- [ComfyUI Server Routes](https://docs.comfy.org/development/comfyui-server/comms_routes)　Routes、Core API Routes、WebSocket Communication。
- [扩散模型之 DDIM](https://zhuanlan.zhihu.com/p/565698027)　采样器内部的时间表与每步更新，解释步数与调度器为何必须一起锁定。
