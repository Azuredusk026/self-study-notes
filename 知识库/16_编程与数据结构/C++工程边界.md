# C++工程边界

*[[00_知识库说明/知识地图#语言与跨模块调用|专题与自测 · 语言与跨模块调用]]*

在大型游戏引擎里，素材解码器、第三方中间件和编辑器插件通常各自编成独立的动态库，再被同一个宿主进程加载。每加载一个模块，编译器能检查的范围就缩小一圈：宿主编译时只看得见自己那份头文件，插件编译时也只看得见自己那份，两边对同一块内存的解释、对某个对象的销毁义务、以及卸载前还有哪些调用没返回，全靠一份对外接口协议来保证。协议写漏一个字，表现往往不是编译报错，而是第三次读字段时读出垃圾值，或者退出时在另一个模块的堆上调用 `free` 直接崩溃。

下面统一约定三件事：指针与 `uint64_t` 都是 8 字节且 8 字节对齐、`uint32_t` 是 4 字节且 4 字节对齐；所有跨模块入口都用 `extern "C"` 导出、整数一律固定宽度；对象的分配与释放必须落在同一模块内，宿主通过成对的 `create` / `destroy` 归还。以资产插件 M 为例：宿主先创建缓存 B，再在界面线程 T 创建解码器 A，后台任务 W 用 A 读取 B 的缓存页，T 还要处理窗口消息。

顺着这次解码从构建追到卸载，会依次撞上五个具体关节：

1. **头文件里的声明能不能真正对上**：宿主与插件各自编译，字段次序、对齐和结构大小怎么被编译器悄悄改掉？
2. **一份结构体到底量几次**：同一条记录在两端算出来的字节偏移不一致时，怎么用可执行的检查把差异挡在加载之前？
3. **谁有权销毁对象**：后台任务 W 还在读缓存 B，关闭请求却已经到达，靠什么记录分辨"还在借"与"可以关"？
4. **最后一次调用落在哪个线程**：窗口销毁会回调插件，清理请求必须回到界面线程 T，怎么防止旧消息落到重新加载后的新模块上？
5. **卸载前还要等什么**：事件订阅、在途回调与 GPU 提交各自何时结束，才能安全卸载动态库？

## 从接口声明到最后一次调用

先看全貌，再逐层拆开。

```mermaid
flowchart LR
    S1["1. 构建与 ABI 契约\n固定宽度结构体 / 版本与尺寸校验"] --> S2["2. 对象表与借用登记\n缓存 B 借用计数 / 唯一关闭记录"]
    S2 --> S3["3. 模块停止与排空\n阻断新入口 / 等待后台任务 W 退出"]
    S3 --> S4["4. 受限线程收尾\n线程 T 撤销异步 / 销毁窗口与 COM"]
    S4 --> S5["5. 依赖逆序销毁与卸载\n销毁解码器 A → 释放缓存 B → 卸载模块 M"]
```

五步里每一步的失败都对应一类不同的症状。第三步最容易和第一、二步混淆：头和结构体都对得上，崩溃却发生在加载之后，原因是关闭顺序本身没定下来。

### 让两边读到相同的字段

编译器按各自看到的头文件生成访存指令。函数名一致时，链接器未必能发现结构**对齐**和字段次序的差异。[[16_编程与数据结构/C++构建与对象模型|C++构建与对象模型]]说明声明如何变成可加载模块，[[16_编程与数据结构/C++模板与转发|C++模板与转发]]解释哪些定义要在实例化时可见。

下面的 C++ 接口只公开固定宽度的字段、版本和句柄。调用者提供结构大小，插件先确认能写的范围。创建和销毁成对出现，宿主通过接口归还对象，避免在另一套分配器中释放它。

*声明带版本信息和对象句柄的 C 接口（C++ 片段）*

```cpp
// @title: 版本化 C 接口契约 | struct_size 与句柄代次共同锁住布局
#include <cstdint>

extern "C" {

struct AssetDecoderCreateDesc {
    uint32_t struct_size;   // 调用方写入 sizeof(AssetDecoderCreateDesc)
    uint32_t abi_version;   // 宿主与插件协商的 ABI 版本号
    uint64_t cache_handle;  // 宿主管理的缓存 B 不透明句柄
    void*    owner_window;  // 界面线程 T 的宿主窗口上下文
};

struct AssetDecoderHandle {
    uint64_t object_id;     // 宿主对象表槽位标识
    uint32_t generation;    // 防悬空复用的对象代次
    uint32_t reserved;      // 保留 4 字节，示例布局的总大小为 16 字节
};

// 返回 0 表示成功，非 0 返回稳定错误码。分配方提供成对释放入口
int32_t plugin_create_decoder(const AssetDecoderCreateDesc* desc,
                              AssetDecoderHandle* out_handle);
int32_t plugin_destroy_decoder(AssetDecoderHandle handle);

} // extern "C"
```

这两个结构都没有成员函数、没有虚函数、没有标准库容器，只看字节。只要字段宽度和次序固定，两侧生成的偏移就一致。

### 让宿主和插件各量一次结构大小

假设宿主与插件约定指针和 `uint64_t` 都占 8 字节并按 8 字节对齐，`uint32_t` 占 4 字节并按 4 字节对齐。先不用编译器，试着把 `AssetDecoderCreateDesc` 四个字段依次排在纸上。前两个数占满头 8 字节，缓存句柄从偏移 8 开始，窗口指针从 16 开始，整条记录占 24 字节。

现在只在插件一侧交换后两个字段的位置。结构仍占 24 字节，读出的窗口指针却成了缓存编号。做一次无须加载插件的检查，在两边各自的构建目标中记录 `sizeof`、`alignof` 和每个字段的 `offsetof`，逐项对照。这个改动会让最后两个偏移从 8、16 变成 16、8，接口版本也应随之更新。[[16_编程与数据结构/跨语言接口|跨语言接口]] 把同样的检查扩展到字符串和变长缓冲。

再看 `AssetDecoderHandle`。按上述约定，`reserved` 占据末尾 4 字节，整个句柄长 16 字节，类型对齐要求仍为 8 字节。若接口要求每个起始地址都是 16 的倍数，两端还要显式约定对齐，并检查实际分配地址。

再给 `AssetDecoderCreateDesc` 末尾加一个 32 位选项。沿用 8 字节对齐，字段从 24 开始，写到 28 前，结构尾部补 4 字节，新数组步长为 32。旧插件即使能忽略新字段，遍历数组时也要知道新步长。

```text
// @title: 步长变化对旧寻址的影响 | 旧插件会把新选项读成下一条大小
新数组   0 [旧前缀 24][选项 4][填充 4] 32 [第二条前缀] 64
旧步长   0 ──────────────────→ 24  把选项读成下一条大小
```

用 Python 模拟已经协商好兼容前缀的小端字节流。选项填 7，第二条大小填 32，就能观察两种寻址的差异。

```python
# @title: 小端偏移模拟 | 新旧步长读到同一字节位置的不同值
from struct import pack_into, unpack_from
buf = bytearray(64)
for start in (0, 32):
    pack_into('<II', buf, start, 32, 1)
    pack_into('<I', buf, start + 24, 7)
assert unpack_from('<I', buf, 24)[0] == 7
assert unpack_from('<I', buf, 32)[0] == 32
```

这里仅模拟偏移，没有构造可解引用的窗口指针。若要增加批量入口，可以单独传总字节数、记录数和步长。先验证步长至少能容纳必需前缀，再检验 `记录数 ≤ 总字节数整除步长`，最后按字节偏移逐条核对版本和大小。只接收旧类型数组且内部固定按旧步长移动的接口，需要在调用前逐条转换。

### 把调用和借用分开记录

字节布局对齐之后，问题转到寿命。W 每次进入解码器都要核对槽位与代次。即使 W 退出，A 仍可能保留 B 的页面。[[16_编程与数据结构/插件接口与对象借用|插件接口与对象借用]]说明怎样把这种跨调用的依赖记进对象表，关掉 B 之前先检查谁还在使用它。

*记录对象代次、借用计数和关闭状态（C++ 片段）*

```cpp
// @title: 宿主对象表槽位 | 槽位键 + 代次 + 借用计数三者同行
#include <cstdint>
#include <mutex>
#include <vector>

struct HostObjectSlot {
    uint64_t object_id = 0;
    uint32_t generation = 0;
    uint32_t borrow_count = 0;
    uint64_t dep_cache_id = 0;  // 解码器 A 借用的缓存 B 标识
    bool     closing = false;
};
```

为什么要把 `generation` 和 `borrow_count` 放在同一个结构里，而不是分两张表？因为核验身份与增加借用必须是一个原子动作：如果中间有别的线程释放槽位并重新分配，检查通过的调用者就会借到一个已经换主人的对象。

*在锁内核对对象身份并分配关闭执行权（C++ 片段）*

```cpp
// @title: 借用与关闭执行权 | 同一把锁内完成身份核验与状态切换
class HostObjectTable {
    std::mutex mu_;
    std::vector<HostObjectSlot> slots_;
public:
    bool try_borrow(uint64_t id, uint32_t gen) {
        std::lock_guard lk(mu_);
        if (id >= slots_.size() || slots_[id].generation != gen || slots_[id].closing) return false;
        ++slots_[id].borrow_count;
        return true;
    }
    bool claim_unique_close(uint64_t id, uint32_t gen, uint64_t& out_dep_id) {
        std::lock_guard lk(mu_);
        if (id >= slots_.size() || slots_[id].generation != gen || slots_[id].closing) return false;
        slots_[id].closing = true; // 唯一关闭记录，仅首个调用取得执行权
        out_dep_id = slots_[id].dep_cache_id;
        return true;
    }
};
```

`claim_unique_close` 成功表示这个调用者负责后续关闭。它只阻止新的借用。已有借用仍须逐一归还，计数归零后才能销毁对象。模块整体退出时，还要按[[16_编程与数据结构/插件关闭与卸载|插件关闭与卸载]]等待工作线程和回调都离开插件代码。

### 把最后一次调用交给正确的线程

W 停止了，A 的窗口却还可能在销毁时回调插件。宿主把清理请求发给界面线程 T，并在真正执行前再次核对模块代次，防止旧消息落到重新加载的插件上。

*保存目标线程与模块代次（C++ 片段）*

```cpp
// @title: 清理票据 | 目标线程与模块代次随请求一起投递
#include <atomic>
#include <cstdint>
#include <functional>
#include <thread>

struct CloseStepTicket {
    uint64_t module_gen;
    std::thread::id owner_thread_id;
    std::function<int32_t()> teardown_fn; // 在目标线程 T 执行窗口与 COM 释放
};
```

票据里同时带线程和代次，是因为这两项都可能过期：线程可能已经退出，模块可能已经卸载又被重新加载。

*核对线程归属并记录资源清理结果（C++ 片段）*

```cpp
// @title: 线程亲和派发器 | 代次不符直接拒绝并记账
class AffinityCloseDispatcher {
    std::atomic<uint64_t> active_module_gen_{1};
    std::function<void(std::function<void()>)> post_to_ui_;
    std::function<void(uint64_t, int32_t)> record_receipt_;
public:
    void dispatch_teardown(CloseStepTicket ticket) {
        const std::thread::id target_tid = ticket.owner_thread_id;
        auto run = [this, t = std::move(ticket)]() {
            if (active_module_gen_.load(std::memory_order_acquire) != t.module_gen) {
                record_receipt_(t.module_gen, -1); // 过时代次直接拒绝并记账
                return;
            }
            record_receipt_(t.module_gen, t.teardown_fn());
        };
        if (std::this_thread::get_id() == target_tid) {
            run();
        } else {
            post_to_ui_(std::move(run));
        }
    }
};
```

`acquire` 语义保证先读到的最新代次，之后才检查模块是否还存在。若当前线程已经是 T，就直接同步执行，省掉一次消息往返——但这也意味着调用方可能停在 T 的消息循环里，后续那段关于死锁的说明正是针对这种情况。

[[16_编程与数据结构/在指定线程释放资源|在指定线程释放资源]]展开窗口消息和 COM 订阅的顺序。需要留意两个等待方向。若 T 阻塞等待 W，W 同时等待 T 处理清理消息，双方都会停住。可以让 T 提交关闭请求后返回消息循环，在完成通知到达时继续。

## 定位模块故障

前面五步各自留下一类可以区分开的症状。按下表把故障归到具体阶段，比逐个加日志更快。

| 现象 | 从哪里开始查 |
|---|---|
| 链接时找不到函数 | 核对目标文件、声明、导出名和链接输入 |
| 加载时找不到依赖 | 核对动态库路径、目标架构和依赖版本 |
| 第一次调用就读错字段 | 对比接口版本、结构大小和字段偏移 |
| 第二次加载后才崩溃 | 检查旧回调、旧句柄和仍被借用的缓存 |

示例只展示宿主如何维护状态。接入动态库时，还要在实际加载器和窗口线程上测试销毁期间的重入。

## 相关主题

**试一试**　宿主给结构体末尾加了一个 32 位选项，新旧插件还共用同一个 `abi_version`，会出什么事？

> [!question]- 展开看推理
> 旧插件按旧步长 24 遍历数组，会把新选项当成下一条记录的 `struct_size`。同一条描述里字段的语义悄悄变了，代次与版本号都没变，插件也就没理由拒绝。要么在版本号上体现这次布局变化，要么让新入口改用带显式步长与记录数的批量签名。

**接着读**　[[16_编程与数据结构/C++构建与对象模型|C++ 构建与对象模型]]　·　[[00_知识库说明/知识地图#语言与跨模块调用|回到专题自测]]

- [[16_编程与数据结构/对象生命周期|对象生命周期]]
- [[16_编程与数据结构/跨语言接口|跨语言接口]]
- [[16_编程与数据结构/CSharp运行模型|C# 运行模型]]
- [[16_编程与数据结构/Python宿主集成|Python宿主集成]]

## 参考资料

- [Microsoft 引用计数规则](https://learn.microsoft.com/en-us/windows/win32/com/rules-for-managing-reference-counts)、[进程、线程与Apartment](https://learn.microsoft.com/en-us/windows/win32/com/processes--threads--and-apartments)　接口引用的获取释放与跨Apartment传递。

- [Microsoft单线程Apartment](https://learn.microsoft.com/en-us/windows/win32/com/single-threaded-apartments)、[DestroyWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-destroywindow)　所属线程、跨Apartment封送、消息循环及窗口销毁线程限制。协调者、步骤执行权和关闭通道是本文定义的宿主协议。

- [Microsoft异常安全](https://learn.microsoft.com/en-us/cpp/cpp/how-to-design-for-exception-safety?view=msvc-170)　The three exception guarantees，基本、强与不抛异常保证。
- [C++标准草案 temp.explicit](https://eel.is/c++draft/temp.explicit)　显式实例化声明与定义。

- [C++ Core Guidelines](https://isocpp.github.io/CppCoreGuidelines/CppCoreGuidelines)　I.26、C.35与R资源管理。
- [Microsoft Dynamic-Link Libraries](https://learn.microsoft.com/en-us/windows/win32/dlls/dynamic-link-libraries)　模块加载与导出边界。
- [Unity ECS 内存分配器原理详解](https://zhuanlan.zhihu.com/p/378810090)　对象表、槽位与代次管理在引擎内存分配器里的同构思路。
