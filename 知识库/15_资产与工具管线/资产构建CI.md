# 资产构建CI

构建机拿到 LFS 指针时，导入器可能把一份文本当成损坏的贴图。资产 CI 要先核对文件内容，再沿依赖关系确定重建范围。

假设有 2 个材质引用同一张贴图，1 个资源包同时包含这两个材质。修改贴图后，反向追踪会两次走到同一个包。按资产标识去重，待检查的对象共 4 个，资源包只需检查一次。

## 资产 CI

### 从检出到发布

一次资产变更可执行：

1. 检出正确 Commit/Changelist 和 LFS/Depot 内容；
2. 恢复锁定的工具与依赖版本；
3. 计算受影响资产；
4. 运行验证器/导入器/Cook；
5. 比较预算、引用和 Golden Result；
6. 发布 Report、产物和清单；
7. 失败时阻止合入或发布。

### 服务账号与工具许可

CI 要使用专用服务账号，最小权限，并处理 DCC 与引擎许可。脚本中严禁硬编码个人账号与 Token，凭证通过 CI 密钥管理注入。

沿缓存命中和重新构建两条路径走到汇合点。复用产物也要检查元数据，并与构建预算和基准结果比对。

```mermaid
flowchart LR
    Checkout["1. 检出 Commit 与 LFS 实体\n(核对指针与对象完整性)"] --> Env["2. 恢复锁定工具版本\n与最小权限凭证"]
    Env --> Dep["3. 基于依赖图计算\n受影响资产闭包"]
    Dep --> Cache{"4. 内容哈希缓存命中?\n(源+设置+工具+平台+依赖)"}
    Cache -->|"命中"| MetaCheck["校验缓存元数据并复用产物"]
    Cache -->|"未命中"| Build["执行验证器 / 导入器 / Cook\n并写回共享缓存"]
    MetaCheck --> Gate["5. 比对预算、引用与 Golden"]
    Build --> Gate
    Gate -->|"通过"| Publish["6. 发布报告、产物与清单"]
    Gate -->|"失败"| Block["阻断合入或发布并保留现场"]
```

*Fig. 01 · 流程图：构建机校验输入并计算受影响的资产，验证通过后发布产物和清单。*

## 缓存

### 缓存键的输入

DCC 转换、纹理压缩、着色器编译和 Cook 都昂贵。缓存键应包含源内容哈希、设置、工具版本、Platform 和依赖。

### 校验缓存产物

缓存命中结果仍要验证元数据。错误缓存键会复用过期产物，比没有缓存更难查。

缓存应有容量、淘汰、命中率和污染恢复策略。CI 日志记录缓存命中与未命中及耗时，才能判断收益。

下方 Python 机制片段演示构建缓存键生成、命中后元数据与产物哈希双重校验及命中率统计采集：输入为源内容、配置与依赖哈希、工具版本及目标平台标识，校验失败时计入损坏统计并回退至重新构建：

```python
# @title: 计算资产的内容缓存键 | Python 机制片段
import hashlib
import json
from dataclasses import dataclass

@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    corrupted: int = 0

def make_ci_cache_key(src_sha: str, cfg_sha: str, tool_ver: str,
                      platform: str, dep_shas: dict[str, str]) -> str:
    body = {"src": src_sha, "cfg": cfg_sha, "tool": tool_ver,
            "platform": platform, "deps": sorted(dep_shas.items())}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
```

相同的键只说明找到了候选条目。还要检查元数据和产物哈希，确认这份缓存可以复用。

```python
# @title: 校验缓存内容并统计命中与损坏次数 | Python 机制片段
def fetch_verified_cache(cache_store: dict[str, dict], key: str,
                         expected_tool: str, expected_platform: str,
                         stats: CacheStats) -> bytes | None:
    entry = cache_store.get(key)
    if entry is None:
        stats.misses += 1
        return None
    # 命中后复核工具版本、目标平台与产物内容哈希，拦截脏缓存复用
    actual_sha = hashlib.sha256(entry["payload"]).hexdigest()
    if (entry.get("tool") != expected_tool or entry.get("platform") != expected_platform
            or actual_sha != entry.get("output_sha256")):
        stats.corrupted += 1
        return None
    stats.hits += 1
    return entry["payload"]
```

## 变更范围与依赖

只检查本次直接修改文件可能漏掉下游。纹理改变会影响材质、Prefab、关卡和资源包。需要资产依赖图或导入数据库计算受影响集合。

全库检查最可靠但反馈慢。实践中：

- Pre-submit 检查直接资产和关键反向依赖；
- 合并检查构建受影响资源包/场景；
- 夜间任务做全库 Cook 与预算扫描；
- 发布做目标平台完整构建。

| CI 触发阶段 | 校验与构建范围 | 依赖边与缓存策略 | 拦截目标与反馈定位 |
|---|---|---|---|
| Pre-submit（提交前） | 直接改动资产与关键反向依赖 | 快速查 LFS 指针首行、规则校验与热缓存复用 | 分钟级反馈，拦截断链、非 LFS 大文件与超预算改动 |
| Merge（合入队列） | 受影响资源包与关联场景增量构建 | 按内容依赖边精准失效，运行时引用仅刷新清单 | 阻断合入破坏主干一致性，保证合并后基线可构建 |
| Nightly（夜间任务） | 全库 Cook、预算趋势与 Golden 回归 | 对照干净工作区与缓存工作区输出哈希 | 暴露隐藏缓存污染、跨模块依赖漏报与长期内存漂移 |
| Release（发布构建） | 目标平台全量干净构建与清单签发 | 冻结工具链与依赖版本，校验实体与清单完整哈希 | 产出可追溯、可回滚的正式发布包与完整血缘报告 |

## CI 中检查 LFS 指针

### 识别指针文本

大型二进制文件应在仓库中保存为 LFS 指针。下面的 Bash 机制片段检查暂存区中常见大型资产是否具有 LFS 指针首行。`-z` 与 `read -d ''` 用 NUL 分隔文件名，保留中文、空格和换行；`pipefail` 把枚举命令及检查管道的失败传回调用方：

```bash
# @title: 逐个检查受管资产的 LFS 指针首行 | Bash 机制片段
set -o pipefail
git diff --cached --name-only -z --diff-filter=ACM | while IFS= read -r -d '' path; do
  case "$path" in
    *.psd|*.fbx|*.wav|*.mp4)
      if ! git show ":$path" \
        | head -n 1 \
        | grep -qx 'version https://git-lfs.github.com/spec/v1'; then
        echo "应由 Git LFS 跟踪: $path" >&2
        exit 1
      fi
      ;;
  esac
done
```

该片段以NUL分隔路径，可以保留文件名中的换行；外层必须正确传播循环的失败退出码。管道直接检查暂存 Blob 的首行，不把二进制内容放入 Shell 变量。规则中的扩展名应与项目 `.gitattributes` 和资产类型表一致。仅凭扩展名容易漏检改名文件或自定义容器，CI 还可结合文件大小阈值与文件头特征共同校验。验证时分别提交一个 LFS 文件和一个普通 Blob，确保失败能指向具体路径。

首行匹配只是一项快速筛查，真实指针还包含合法对象哈希和大小。发布前应使用 Git LFS 自身的指针与对象校验能力，并确认工作区已经取得真实内容：Git 暂存区应保存指针，导入器读到的工作区文件应保存资产，两者目标相反。缺失对象时先报告 LFS 下载或权限错误，再阻止导入，避免把存储故障误报成模型损坏。

### 沿依赖关系验证变更

增量验收也要检查依赖闭包。例如材质引用贴图，修改贴图后，只有直接依赖内容的节点需要重新转换，打包节点仍需更新引用的内容身份。把所有反向引用无条件重建会浪费工作，完全忽略依赖变化又会发布旧包；依赖边应明确表示内容输入、元数据输入或仅运行时引用。

## 验证方法

在干净工作区与缓存工作区构建同一输入，对比输出hash和诊断。修改依赖、工具版本或导入设置应触发正确节点；缺LFS、部分失败与发布中断保留可诊断状态。完整发布机制以资产构建与发布为主归属。

实现状态：正文片段用于解释本页数据流与边界条件；完整宿主的编译、运行及性能测量尚未执行。可运行的独立模型以本页列出的具体测试为准。

本机验证：[独立样例](../examples/revision_09_15/README.md) 的五项 Git 暂存区检查已通过，直接运行正文 Bash 片段，覆盖中文与空格文件名、英文及中文非指针拒绝，以及暂存内容与工作区内容不同的情况。该本地测试仅校验 Git 暂存区指针首行，尚未连接 LFS 服务器，完整指针格式与对象存在性校验需在服务端构建环境中执行。

## 相关主题

- [[15_资产与工具管线/资产构建与发布]]
- [[15_资产与工具管线/大型资产版本控制]]

## 参考资料

- [Git：git-diff](https://git-scm.com/docs/git-diff)：`-z` 选项规定 NUL 文件名分隔及路径不转义；本文 Bash 检查采用此约定。

- [Git LFS：Pointer file specification](https://raw.githubusercontent.com/git-lfs/git-lfs/main/docs/spec.md)：指针格式和对象身份；正文首行检查仅作快速筛查，完整性需对照实体内容。
