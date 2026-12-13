# LoRA训练

训练图里的人物总在同一堵墙前，换到室外仍会生成那堵墙。LoRA 能学到哪些特征，既受训练样本影响，也受可训练矩阵的容量限制。

例如一个线性层有 8 个输入和 8 个输出，完整权重有 64 个元素。取秩 2，两块矩阵分别含 16 个元素，一共训练 32 个。
参数减半仍能编码反复出现的背景。把角色放到未见过的背景中验证，才能检查模型学到的是哪种关联。

## 低秩适配与训练数据

### LoRA

Low-Rank Adaptation（LoRA）把权重增量近似为低秩分解：

$$
W'=W+\lambda BA
$$

$A/B$ 的秩远小于原矩阵维度，训练和文件规模较小。训练常冻结基础权重，只优化低秩增量。推理时可以合并增量，也可以在前向计算中应用适配器；式中的 $\lambda$ 合并了所采用的 `alpha/r`缩放与用户强度约定。

LoRA 可学习角色、服装、材质、物体或风格，效果高度依赖训练数据质量与图像描述准确性；来源混乱、构图单一或错误标注会直接劣化模型表现。

### LoRA 数据

先定义目标概念和非目标因素。数据应：

- 有明确授权和来源；
- 覆盖希望泛化的视角、光照和背景；
- 避免所有图片同一姿势/构图；
- 去除水印、重复、低质量和错误样本；
- 记录裁剪与缩放/图像描述处理；
- 划分训练与固定验证集。

若所有角色图都在白背景，LoRA 可能把白背景当概念一部分。若图像描述没区分服装和角色，特征也会纠缠。

以下 Python 机制片段（参考实现）以样本清单（含来源分组 ID、图像 SHA-256 与授权标志）和验证集比例为输入，按原图组做确定性切分与哈希去重：

```python
# @title: 记录样本来源、内容哈希与授权状态 | Python 机制片段
import hashlib
from dataclasses import dataclass
from typing import Dict, List, Set, Tuple

@dataclass(frozen=True)
class SampleItem:
    sample_id: str
    source_group: str   # 角色/拍摄批次/原图组标识，防止裁剪变体跨集泄漏
    image_sha256: str
    caption: str
    authorized: bool
```

同一原图的裁切版本需要进入同一组。按来源分组，再用内容哈希识别完全相同的图像。

```python
# @title: 按原图分组划分训练集与验证集 | Python 机制片段
def split_lora_dataset(
    items: List[SampleItem], val_ratio: float = 0.2
) -> Tuple[List[SampleItem], List[SampleItem]]:
    seen_hashes: Set[str] = set()
    groups: Dict[str, List[SampleItem]] = {}
    for item in items:
        if not item.authorized or not item.caption.strip() or item.image_sha256 in seen_hashes:
            continue
        seen_hashes.add(item.image_sha256)
        groups.setdefault(item.source_group, []).append(item)
    train_set, val_set = [], []
    for group_id in sorted(groups):
        bucket = int(hashlib.sha256(group_id.encode("utf-8")).hexdigest()[:8], 16) / 0xFFFFFFFF
        target = val_set if bucket < val_ratio else train_set
        target.extend(groups[group_id])
    return train_set, val_set
```

### 图像描述与标签

图像描述记录内容与可变因素；触发词指向目标概念。是否标注某个特征取决于希望模型把它当可控变量还是概念固有部分。

自动图像描述可生成初稿，但要人工检查身份、颜色、数量和构图。错误图像描述会稳定地教给模型错误关系。

标签顺序、打乱、随机丢弃和自然语言/标签风格与训练脚本相关，应锁定配置并做对照实验。

### 训练与过拟合

训练配置先固定基础模型、分辨率和数据分桶，再确定适配秩r、缩放参数alpha、学习率、批量与优化器。训练步数和是否更新文本编码器也需记录，方便区分数据变化与参数变化的影响。

过拟合表现：

- 构图和背景重复；
- 提示词难以改变姿势/服装；
- 训练图细节被直接复现；
- 高权重才像，降低权重就失去概念；
- 与其他 LoRA/控制组合崩坏。

选型须结合固定提示词矩阵，在多个检查点和权重下同步比较相似度、可控性、泛化和副作用，训练损失仅作过程参考。

| 评估维度 | 可观测信号 | 底层机制成因 | 调优与控制动作 |
|---|---|---|---|
| 秩 `r` 容量边界 | 复杂造型或材质细节持续欠拟合，或参数冗余过快记忆 | 单层增量矩阵 `BA` 的秩上限固定为 `r` | 固定数据集后对照 `r=4/8/16`，同步监控泛化提示词 |
| 缩放 `alpha/r` 与权重强度 | 低权重即失去目标特征，高权重引发画面伪影 | 训练缩放约定与推理强度共同放大低秩分支幅度 | 统一记录训练 `alpha/r` 与推理强度，在多档权重下扫图 |
| 背景与构图污染 | 更换场景词后仍残留白底、固定机位或单一姿态 | 训练集缺乏多视角、多光照与背景多样性 | 补齐跨背景/姿态样本，剔除重复图与水印样本 |
| 标注漏写或错写 | 提示词修改服装或动作时角色身份同步漂移 | 未标出的可变特征被模型归入触发词固有概念 | 人工复核自动描述，显式拆分固有身份与可变属性 |
| 过拟合与多适配器崩坏 | 复现训练图局部细节，与 ControlNet 或其他 LoRA 组合失真 | 训练步数过长导致低秩方向过度特化 | 选取早中期检查点，在固定组合矩阵中按组划分验证 |

## 资产化

### 基础模型与适配器版本

模型与适配器应像资产管理：

- 模型ID、文件哈希、许可/来源；
- 兼容基础模型与架构；
- 训练集清单；
- 配置、脚本与库版本；
- 触发词与建议权重；
- 验证图表；
- 已知失效/使用限制；
- 负责人、审核、退役状态。

来源不明的模型/LoRA 不进入正式生产。文件名写“final_v2”无法替代版本和血缘。

### 训练配置的保存

以下 JSON 参考实现展示可追溯的 LoRA 适配器资产清单，记录文件 SHA-256、兼容底模哈希、秩与缩放约定、触发词、推荐权重区间及审核状态：

```json
// @title: 登记适配器的基础模型与缩放约定 | JSON 数据示例
{
  "adapter_id": "lora_char_kestrel_v1",
  "file_sha256": "sha256:4d8e91c0b7a2f631",
  "license_source": "internal_art_approved_2026Q3",
  "base_model": {
    "arch": "sdxl_unet",
    "base_sha256": "sha256:81b4c02e9d17a5f4"
  },
  "training_contract": {
    "rank": 8,
    "alpha": 8.0,
    "scale_convention": "alpha_over_r",
    "resolution_px": 1024,
    "train_text_encoder": false,
    "dataset_manifest_sha256": "sha256:3c7a1f05e920b18c"
  },
  "usage": {
    "trigger_token": "kestrel_pilot",
    "recommended_strength": [0.65, 0.85],
    "known_limits": ["high strength (>1.0) hardens cloth folds under backlit scenes"]
  },
  "review_status": "Approved",
  "owner": "tech_art_aigc"
}
```

## 基线评估

模型评估须建立覆盖以下维度的提示词矩阵：

- 角色/物体身份；
- 正侧背与远近景；
- 不同光照、背景、材质；
- 手部、文字、重复结构等高风险内容；
- 与 ControlNet/IP-Adapter/多个 LoRA 的组合；
- 项目禁止内容和来源风险。

评估阶段保存全部种子的生成结果，完整保留失败样本。统计失败类型、人工选择率和精修时间，才能判断新模型/LoRA 是否实际改善生产效率。

自动指标用于衡量图文对齐、参考相似度或结构误差，最终资产质量评估还须综合提示词可控性、跨种子稳定性、管线兼容性、许可状态与人工返工成本。

## 数据与隐私

训练、参考图和提示词可能包含未公开角色、项目截图或个人数据。外部 API 前应经过数据分类和批准，明确服务是否保存输入、用于训练、部署区域和删除策略。

日志与样例图同样需要访问控制。用于复现的完整提示词须限制在受控存储中，进入公开报告前应脱敏或剥离。

## 低秩增量

数学机制伪代码中W为冻结基础矩阵，A、B维数使BA与W相同，scale匹配训练时的`alpha/r`缩放及用户强度。

前向计算为 `output = W*x + scale*B*(A*x)`。训练在获授权的数据上更新 A 和 B，验证时使用留出的提示词、视角与条件组合。

## 矩阵维数与训练更新

### 参数量与矩阵形状

设基础权重W形状为d×k，输入x为k维，选择秩r后，A为r×k，B为d×r。可训练参数量是r(k+d)，而全量矩阵是dk。训练时冻结W，只让损失通过B(Ax)更新A与B；减少的是可训练权重与相关优化器状态，基础权重和前向激活仍需要内存。取d=k=1024、r=8，完整权重有1048576个参数，适配器只有16384个。前向先把1024维x映到8维，再映回1024维，与基础输出相加；它能表达的单层增量秩最多8。增加数据不能让这层固定秩增量表达任意满秩变化，这也是秩限制的具体含义。

原始LoRA使用随机初始化A、零初始化B，使初始增量为零。对本页的纯线性增量BA，令损失对增量矩阵的梯度为G，则`dL/dA=BᵀG`、`dL/dB=GAᵀ`。A与B同时为零时，两份梯度都为零，单靠这条损失路径的梯度更新无法启动学习；随机A与零B则允许B先得到梯度。原论文使用alpha/r缩放，工具的训练缩放和推理用户强度分别记录，导出和合并时使用同一约定。

### 单次训练的更新范围

一次扩散LoRA训练步骤是：读取图像和描述，编码图像潜变量，采样噪声与时间，构造含噪输入，计算条件预测与目标的误差，反向传播到选定适配层，再由优化器更新。验证集按角色、镜头或来源组划分，避免同一原图的裁剪版本同时进入训练和验证，造成虚假的泛化表现。

沿同一输入的两条支路观察哪些权重固定，哪些权重接收梯度。

```mermaid
flowchart LR
    X["输入特征 x (k 维)"] --> FrozenW["冻结基础权重 W (d x k)"]
    X --> MatA["低秩矩阵 A (r x k)\n随机初始化 / 可训练"]
    MatA --> MatB["低秩矩阵 B (d x r)\n零初始化 / 可训练"]
    MatB --> Scale["缩放系数 lambda\n(alpha / r 与推理强度)"]
    FrozenW --> Add["输出特征 y (d 维)"]
    Scale --> Add
    Add --> Loss["扩散噪声预测损失 L"]
    Loss -.->|"梯度回传更新 B"| MatB
    Loss -.->|"梯度回传更新 A"| MatA
```

*Fig. 01 · 架构图：低秩分支产生缩放后的增量，与冻结分支的输出相加。*

以下 Python（PyTorch）机制片段展示单层线性 LoRA 适配器的前向计算、非对称初始化（`A` 高斯随机、`B` 零初始化）与权重合并公式（输入张量 `x` 形状为 `(batch, in_features)`，基础权重 `weight` 形状为 `(out_features, in_features)`，用于说明低秩增量结构）：

```python
# @title: 固定基础线性层并保存低秩参数 | Python 机制片段
import math
import torch
import torch.nn as nn

class LoRALinear(nn.Module):
    def __init__(self, base: nn.Linear, rank: int, alpha: float) -> None:
        super().__init__()
        self.base = base
        self.base.weight.requires_grad_(False)
        if self.base.bias is not None:
            self.base.bias.requires_grad_(False)
        out_features, in_features = base.weight.shape
        self.rank = rank
```

低秩分支使用相同的输入。把两个小矩阵按执行顺序相乘，就能检查增量与原权重的形状是否一致。

```python
# @title: 计算低秩增量与合并权重 | Python 机制片段
        self.train_scale = alpha / float(rank)
        self.lora_a = nn.Parameter(torch.empty(rank, in_features))
        self.lora_b = nn.Parameter(torch.zeros(out_features, rank))
        nn.init.kaiming_uniform_(self.lora_a, a=math.sqrt(5))

    def forward(self, x: torch.Tensor, strength: float = 1.0) -> torch.Tensor:
        base_out = self.base(x)
        low_rank = (x @ self.lora_a.t()) @ self.lora_b.t()
        return base_out + (self.train_scale * strength) * low_rank

    @torch.no_grad()
    def merged_weight(self, strength: float = 1.0) -> torch.Tensor:
        delta = (self.train_scale * strength) * (self.lora_b @ self.lora_a)
        return self.base.weight + delta
```

## 验证方法

保存训练配置、数据清单与检查点，依据固定提示词/种子矩阵的整体表现筛选模型。检查身份、背景纠缠、其他LoRA组合和低权重表现，许可与敏感数据独立记录。


## 实现与证据

LoRA矩阵与初始化依据原论文第4.1节；扩散训练流程为应用推导。未训练适配器、读取私有训练集或生成验证网格，效果与显存收益需实际记录。

## 相关主题

- [[17_AIGC与Agent管线/扩散模型]]
- [[17_AIGC与Agent管线/生成条件控制]]

## 参考资料

- [LoRA](https://arxiv.org/html/2106.09685v2)：第4.1节低秩更新、参数与初始化；2026-10-22核读。
- [DDPM](https://arxiv.org/html/2006.11239v2)：Algorithm 1的噪声训练目标。
