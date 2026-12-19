# Pipeline State Object

*[[00_知识库说明/知识地图#绘制命令和状态切换|绘制命令和状态切换专题]]　·　入门读 [[13_渲染架构/渲染命令的组织方式|渲染命令的组织方式]]*

同一块招牌先画进普通颜色目标，再画进多重采样的反射纹理。两次可以使用同一套着色器，输出格式和样本数却可能不同。**图形管线状态对象**（PSO）把需要一起确定的着色器和固定功能状态组合起来，供绘制时绑定。

全文建立在现代显式图形接口（D3D12 的 PSO、Vulkan 的 Pipeline Object 与 Pipeline Layout）之上：管线状态在创建时一次性确定，录制期主要工作是绑定对象、设置少量动态状态；OpenGL 式的运行时逐次验证在显式接口里不再发生，管线由驱动在创建期编译，回收必须等 GPU 在途工作完成。缓存键里凡是参与查找的字段都按稳定值书写，结构 padding 与未初始化字节不参与哈希。

引擎通常会缓存已经创建的对象。缓存键漏掉一个固定状态，可能取回不兼容的管线。把每次都能动态设置的值也放进键，又会创建许多等效对象。顺着实现往下推，会依次撞上四个具体的坑：

1. **两个只差附件格式和样本数的绘制共享了同一个着色器**：只拿着色器身份做键，会把 4 乘 MSAA 的管线交给单样本目标，结果是什么？
2. **哪些状态该进键、哪些只记在 `dynamicStateMask` 里**：视口尺寸进键会让 PSO 组合爆炸，不进键又要靠调用者每次设置，边界画在哪？
3. **两个线程同时首次请求同一管线**：只在「最终对象表」上加锁，为什么仍然会编译两次甚至更多？
4. **磁盘缓存看起来命中了，却崩在另一台机器上**：驱动、设备、编译选项任何一个不同，反序列化出的对象还合法吗？

## 组合与缓存

### 状态组成

图形 PSO 通常涉及着色器阶段、资源布局、顶点输入、光栅化、深度模板、混合、附件格式与样本数。哪些状态固定在对象里、哪些可动态设置由 API 和启用特性决定。

Vulkan pipeline layout 约束 descriptor 和 push constant 接口。D3D12 root signature 表达根参数。不能只用着色器名称作为缓存键。动态状态不一定进入相同的键，但设置责任仍在绘制路径。

下表按状态归属区分 PSO 固定键与动态状态边界。

| 状态类别 | 典型字段示例 | 缓存键归属 | 遗漏或错配后果 |
| --- | --- | --- | --- |
| 着色器与资源布局 | VS/PS 字节码、Pipeline Layout / Root Signature | 完整计入缓存键 | 绑定槽位解析错位或 API 校验失败 |
| 顶点输入布局 | 顶点属性格式、步长、槽位与实例步进 | 完整计入缓存键 | 顶点流解码错位或读取越界 |
| 固定管线状态 | 光栅化剔除、深度模板测试、颜色混合模式 | 完整计入缓存键 | 背面剔除反转、深度写失效或透明混合错误 |
| 渲染目标签名 | Color Formats、Depth Format、Sample Count | 完整计入缓存键 | 复用不兼容附件格式或 MSAA 档位的管线 |
| 动态状态 | Viewport、Scissor、Stencil Ref、Blend Constants | 仅记录 `dynamicStateMask`，取值不入键 | 具体值入键引发 PSO 组合爆炸。漏设则状态残留 |

### 缓存键

例如两种颜色格式各自支持单样本和多样本，且两项都固定在管线中，就需要区分四种组合。若视口由命令动态指定，改变视口大小仍可复用同一对象。下面的结构用来说明哪些字段参与查找，实际集合取决于图形接口和启用的动态状态。

*定义图形管线缓存键的静态字段（C++ 片段）*

```cpp
struct GraphicsPipelineKey
{
    Hash shaderStages;
    Hash bindingLayout;
    Hash vertexLayout;
    Hash rasterState;
    Hash depthStencilState;
    Hash blendState;
    Format colorFormats[MaxTargets];
    Format depthFormat;
    uint32_t sampleCount;
    uint64_t dynamicStateMask;
};
```

缓存里的对象属于创建它的设备，另一设备不能仅凭相同键就复用。磁盘数据的兼容条件按API格式核对，驱动、设备、源码和编译选项都可能使它失效。编码键时逐字段写稳定值，结构padding和未初始化字节没有状态语义，不应参与哈希。

设相同着色器S和顶点布局V，第一次目标为RGBA8、单样本，第二次目标为RGBA16F、4样本。两次着色器身份相同，但附件与样本数都不同。只用(S,V)命中缓存，会把第一份对象交给第二条不兼容绘制。反过来，已声明为动态状态的视口尺寸若没有参与管线固定状态，就不应为每个视口大小复制PSO。调用者仍需在Draw前设置动态值。

缓存查询还需处理并发创建。两个线程同时查到未命中时，以同一规范化键登记一个进行中的请求，后续请求订阅其结果。创建失败时保存诊断并清理占位。只给最终对象表加锁，仍可能在锁外重复编译同一组合。测试应让多个线程同时请求同一键，检查实际创建次数和失败后的重试行为。

把一次查找拆开看。假设只有颜色格式、样本数和视口宽度会变，视口在两条管线里都声明为动态。下面刻意让不同样本数落进同一个桶，检查完整比较能否区分它们。

```python
bucket = []
def lookup(fmt, samples, width):
    key = (fmt, samples)
    if key not in bucket:
        bucket.append(key)
    return bucket.index(key), width

assert lookup('RGBA8', 1, 800) == (0, 800)
assert lookup('RGBA8', 1, 640) == (0, 640)
assert lookup('RGBA8', 4, 640) == (1, 640)
```

第一次和第二次命中同一对象，录制者仍要按各自宽度设置视口。第三次要创建新对象。若把宽度放进键，会多建一个对象。若仅凭桶号命中，第三次会拿到错误的样本数。真实缓存还要保留可比较的描述或经过完整比较分配的唯一标识，连嵌套状态的哈希冲突也要考虑。

## 创建与消费

### 从请求到可用对象

先把状态整理成稳定的键。动态状态保留启用方式，忽略本次绘制设置的具体值。查到对象后仍要在绘制前把这些值写入命令。若两条线程同时请求缺失的组合，可以共享一次创建任务。

从内存缓存未命中的分支继续看。相同请求可以等待正在创建的对象，磁盘数据则需要先通过设备和驱动兼容性检查。

```mermaid
flowchart TD
    Req["绘制请求到达\n(Shader / Layout / 固定状态 / 附件格式 / MSAA)"]
    Norm["逐字段归一化与哈希\n(排除结构 padding, 分离动态状态)"]
    Mem{"内存 PSO 缓存命中?"}
    Reuse["返回并复用 PSO\n(Draw 前仍须设置动态状态)"]
    Infl{"并发请求表存在同键任务?"}
    Sub["订阅进行中的编译任务\n(防止多线程重复编译)"]
    Disk{"磁盘管线缓存兼容命中?\n(校验设备 / 驱动 / 编译选项)"}
    Load["反序列化快速创建 PSO"]
    Comp["驱动编译并创建 PSO"]
    Save["写入内存与磁盘缓存\n(失败则记录诊断并清理占位)"]
    Retire["停止新增引用且在途 GPU 工作完成\n-> 回收 PSO 与关联布局"]

    Req --> Norm --> Mem
    Mem -->|"命中"| Reuse
    Mem -->|"未命中"| Infl
    Infl -->|"是"| Sub --> Reuse
    Infl -->|"否 (登记占位)"| Disk
    Disk -->|"兼容命中"| Load --> Save --> Reuse
    Disk -->|"缺失或版本不兼容"| Comp --> Save
    Reuse -.->|"生命周期卸载"| Retire
```

*图 1　管线配置经过规范化与查找后，按已有对象、并发任务和磁盘缓存的状态决定创建方式。*

创建可能涉及驱动编译，CPU 耗时和首次使用时的隐藏工作都需要观察。预热只覆盖列出的完整组合。材质变体、不同 render target 和 MSAA 档位可能生成采集时没有遇到的键。

下面的参考实现演示多线程并发查询下的 PSO 缓存与在途编译合并机制（输入 `key` 为已排除 padding 字节的规范化 `GraphicsPipelineKey`，`deviceGen` 标识当前逻辑设备代次，驱动编译在锁外执行，失败时返回 `valid == false` 并清理占位以允许后续重试）。

*合并相同管线配置的并发创建请求（C++ 片段）*

```cpp
class ThreadSafePsoCache {
    std::mutex mu_;
    std::unordered_map<GraphicsPipelineKey, PsoHandle, KeyHash> ready_;
    std::unordered_map<GraphicsPipelineKey, std::shared_future<PsoHandle>, KeyHash> inFlight_;
public:
    PsoHandle GetOrCreate(const GraphicsPipelineKey& key, uint64_t deviceGen) {
        std::shared_future<PsoHandle> waitFuture;
        std::promise<PsoHandle> compilePromise;
        bool isCompiler = false;
        {
            std::lock_guard<std::mutex> lock(mu_);
            if (auto it = ready_.find(key); it != ready_.end()) return it->second;
            if (auto it = inFlight_.find(key); it != inFlight_.end()) {
                waitFuture = it->second;
            } else {
                inFlight_.emplace(key, compilePromise.get_future().share());
                isCompiler = true;
            }
        }
        if (!isCompiler) return waitFuture.get(); // 等待相同管线配置的编译结果
```

负责创建的线程退出锁后调用驱动。其他线程等待同一结果，失败时要清除对应的任务记录，允许后续重试。

*发布管线创建结果并清理任务记录（C++ 片段）*

```cpp
        PsoHandle compiled = CompileDriverPipeline(key, deviceGen);
        {
            std::lock_guard<std::mutex> lock(mu_);
            inFlight_.erase(key); // 无论成功或失败均移除占位，支持失败后重试
            if (compiled.valid) ready_.emplace(key, compiled);
        }
        compilePromise.set_value(compiled);
        return compiled;
    }
};
```

关键在于「登记占位」与「驱动编译」分在锁外和锁内两段：锁内只决定谁是编译者，锁外的 `CompileDriverPipeline` 不占锁。另一个线程发现 `inFlight_` 里已有同键任务时直接 `waitFuture.get()` 等待，而不是自己再编一遍。若失败分支忘了 `inFlight_.erase`，这个键会永久卡在「正在创建」，后续所有请求都会挂在一个永远不完成的 future 上。

### 与着色器变体的关系

静态关键字改变编译结果，PSO 将结果与渲染状态组合。动态分支减少部分着色器组合，可能增加运行时着色成本。渲染状态通常不能简单转成材质 uniform。它们仍决定固定功能行为。

预热了普通招牌仍在首次打开反射时卡顿，就对照两次请求的颜色格式和样本数。[[14_性能分析与优化/PSO首次使用卡顿|首次创建管线时的卡顿]] 继续区分遗漏组合、编译未完成和对象已被回收的情况。

## 验证方法

- 保持着色器不变，只改变附件格式或样本数，确认缓存键与对象正确区分。
- 记录创建线程、键、命中来源和耗时，定位首次进入场景的尖峰。
- 清空缓存与预热缓存分别运行相同路线，对比首次使用和第二次使用。
- 改编译版本，确认旧磁盘数据被识别为不兼容。

## 相关主题

**接着读**　[[13_渲染架构/Command Buffer与帧提交|命令缓冲与帧提交]]　·　[[00_知识库说明/知识地图#绘制命令和状态切换|回到专题自测]]

**试一试**　同一套着色器，第一次画进 RGBA8 单样本目标，第二次画进 RGBA16F 四样本目标。如果缓存键只写了 `(shaderStages, vertexLayout)`，第二次拿到的是什么？程序会在哪一刻炸掉？

> [!question]- 展开看推理
> 会拿到第一次创建的、绑定 RGBA8 单样本的管线。样本数不同的附件与管线不匹配，D3D12/Vulkan 会在绑定期报验证错误或产生未定义结果；某些驱动默认「宽容」而不报错，画面只剩一半像素更新，比直接崩溃更难查。正确做法是把 `colorFormats[]`、`depthFormat`、`sampleCount` 全部写进键。

- [[14_性能分析与优化/PSO首次使用卡顿|首次创建管线时的卡顿]]
- [[03_Shader编程/Shader Variant管理|Shader Variant管理]]
- [[13_渲染架构/GPU资源绑定|GPU资源绑定]]

## 参考资料

- [Microsoft，Managing Graphics Pipeline State](https://learn.microsoft.com/en-us/windows/win32/direct3d12/managing-graphics-pipeline-state-in-direct3d-12)　PSO 包含状态与动态设置状态。本文缓存键和并发请求合并为引擎侧设计。
- [Vulkan Specification，Pipeline Layout](https://docs.vulkan.org/spec/latest/chapters/pipelines.html)　pipeline layout 与 descriptor/push constant 接口约束。
- [优化UE5的PSO卡顿：FileCache，PreCache和异步PSO](https://zhuanlan.zhihu.com/p/1898646962561094034)　管线缓存、预热与异步创建的工程实践。
- [理解 FrameGraph](https://zhuanlan.zhihu.com/p/639001043)　渲染图在渲染前收集管线并预热组合的组织方式。
