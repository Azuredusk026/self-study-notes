# 文件IO

*[[00_知识库说明/知识地图#加载与热更新|加载与热更新专题]]　·　入门读 [[23_引擎运行系统/资源依赖与异步加载|资源依赖与异步加载]]*

加载材质时，应用请求的是一条完整记录，操作系统每次返回的却是一段字节。读取器要把几次返回拼成同一版本的记录，再把缓冲区交给解码器。解码器用完以前，这块内存还不能分配给下一次读取。

场景 7 的一条记录从偏移 3000 开始，含 8 字节头和 2992 字节负载。第一次只读到 3 字节，下一次就从 3003 继续读头部剩下的 5 字节。若此时清单从 g7/A 切到 g8/B，这次续读仍应使用 A。

## 文件、缓存页与应用缓冲

### 缓冲读取的数据路径

应用先打开路径得到**文件句柄**，再以偏移和长度发起读取。路径只用于定位，后续请求绑定已打开的文件对象。发布者更换同名路径时，已有句柄是否仍读旧对象、替换是否允许，由平台共享与重命名语义决定。要求完整版本一致的加载器先取得不可变版本清单，再固定打开该清单列出的文件对象。

缓冲 IO 把文件字节按页保存在操作系统缓存中。一次请求覆盖的页已经有效时，系统从这些页复制到应用目标缓冲。缺页时先安排存储设备读取，页就绪后再完成请求。请求跨过多个页，一部分命中、一部分缺失，最终完成时间仍受缺失部分影响。系统可按策略预读后续页到页缓存，应用侧的有效数据消费仍以实际发起并完成的读取请求为准。

假设页长为 4096 字节，负载请求偏移 3008、长度 2992，覆盖[3008,6000)，跨页 0 和页 1。第一页已缓存、第二页缺失时，系统仍须取得第二页。应用收到完整 2992 字节后，解码器才可按实际字节范围处理。这里的 4096 只用于解释分段，设备块、文件系统块、内存页和应用请求长度分别由目标平台确定。

页缓存由操作系统管理，应用缓冲由请求所有者管理，两者生命周期相互独立。释放应用缓冲后缓存页仍可驻留内核，缓存页被内核回收后已复制到应用缓冲的字节依然有效。因此连续读取同一文件时的耗时下降往往源于页缓存命中，度量真实存储带宽需区分冷读与热读，并记录实际缓存控制方法、文件集、请求大小和并发深度。

### 短读与完整输入

一次读取可能只返回请求的一部分。读取函数维护`done`，下一请求使用`fileOffset+done`和`buffer+done`，长度为`expected-done`。只把本次返回的有效字节计入 done。读取普通文件时，成功返回零字节表示末尾。平台错误沿错误分支单独处理，与正常 EOF 严格区分。

本例固定头为 8 字节，第一次得到 3、第二次得到 2，下一次仍需 3。三次偏移分别为 3000、3003 和 3005。此时遇到 EOF 应报告截断，缓冲尚未写入区域的旧值属于无效残留。头部完整后校验格式、版本和负载长度上限，再分配负载并继续循环。所有加法检查溢出。校验和或内容哈希必须覆盖实际读满的完整负载，严禁对短读缺口补零放行。

从字节偏移 `base_offset` 开始读取。每次只按实际返回的长度向前移动。

*按实际读取长度推进文件偏移并识别截断（C++ 片段）*

```cpp
#include <cstddef>
#include <cstdint>
#include <limits>

enum class ReadStatus { Ok, TruncatedEof, Overflow, SystemError };

// pread_fn(offset, buf, len) 返回 >0 表示本次有效字节数，0 表示 EOF，<0 表示系统错误
template <typename PreadFn>
ReadStatus read_exact_at(uint64_t base_offset, uint8_t* dst,
                         std::size_t expected, PreadFn&& pread_fn) {
    if (base_offset > std::numeric_limits<uint64_t>::max() - expected) {
        return ReadStatus::Overflow;
    }
    std::size_t done = 0;
    while (done < expected) {
        int64_t n = pread_fn(base_offset + done, dst + done, expected - done);
        if (n < 0) return ReadStatus::SystemError;
        if (n == 0) return ReadStatus::TruncatedEof; // 尚有剩余字节时遇到 EOF 即截断
        std::size_t got = static_cast<std::size_t>(n);
        if (got > expected - done) return ReadStatus::SystemError;
        done += got;
    }
    return ReadStatus::Ok;
}
```

不可变文件解决边读边改的问题。普通可变文件即使每次读取都成功，也可能先读到旧头、再读到新负载。文件句柄自身缺乏内容快照隔离能力。加载器应使用不可变版本文件，或在所有写入者共同遵守的锁内读取整份内容。长度检查仅能识别截断类异常，头与负载的一致性必须由版本隔离或写入锁保障。

即使版本固定，也要防止多个任务共享一个可变文件位置。甲要从 3000 读 8 字节，先定位到 3000。乙随后定位到 6000 并读走 4 字节。若两者共享文件位置，甲再执行普通读取时就会从 6004 开始，返回长度仍可能正好是 8。

上面的 `pread_fn` 要求每次请求都显式指定偏移。若底层只有定位和顺序读两步，就让所有共享该位置的调用者在同一把锁内完成这两步，每次续读都重新定位。把锁只加在读取上，仍挡不住另一个任务在定位之后改掉位置。

### 直接IO与内存映射

直接 IO 绕过部分系统缓存，通常要求文件偏移、缓冲地址和长度满足平台对齐。应用按对齐区间发起请求，再从返回范围取所需子区间。最后不足一个对齐块的尾部按平台支持的读取路径处理。它减少了页缓存层的冗余拷贝，设备请求队列、完成通知与应用缓冲寿命管理仍须照常维护。

内存映射把文件范围映射为虚拟地址。第一次访问未驻留页时产生缺页，由系统取得数据后继续执行。后续访问仍可能受页回收影响。解码器持有映射期间不能解除映射或让文件被不受控截断。映射避免显式复制接口，却把等待隐藏在普通加载指令内。需要可预测延迟的线程先准备驻留数据或将解码安排到允许等待的工作线程。

| 读取路径 | 内核页缓存参与 | 对齐与输入约束 | 延迟与阻塞特征 | 寿命管理与适用场景 |
|---|---|---|---|---|
| 缓冲 IO（Buffered IO） | 经操作系统页缓存复制至应用缓冲 | 任意字节偏移与长度。需处理短读续读 | 热读快、冷读与跨页缺页受存储延迟支配 | 内核页与应用缓冲寿命独立。通用资产读取与顺序预读 |
| 直接 IO（Direct IO） | 绕过部分内核页缓存，减少额外内存拷贝 | 偏移、缓冲地址与长度须满足平台块对齐 | 由应用自行管理队列深度与对齐尾部处理 | 仍须维护请求槽、完成通知与缓冲预算。大文件流式吞吐 |
| 内存映射（mmap） | 按虚拟页直接映射内核页缓存 | 映射区间内禁止文件被不受控截断或提前解除映射 | 缺页阻塞隐藏在普通内存加载指令内 | 解码器持有期间保持映射有效。适合工作线程大块只读访问 |
| 合并区间异步读 | 合并同不可变文件相邻区间，共享底层缓冲 | 限制合并跨度，保留高优先级小请求独立通道 | 减少小 IO 次数，受提交槽与待解码字节双背压控制 | 单子请求取消仅撤消费资格，整块缓冲等全批退出后释放 |

## 读取请求结束后谁还在使用缓冲区

### 提交、完成与取消

加载器维护两层对象。逻辑读取保存不可变文件版本、句柄、目标缓冲、起始偏移、期望长度和累计有效长度`done`。系统子请求只负责其中一个尚未读取的区间。一个逻辑读取同时最多拥有一个在途子请求，子请求以`逻辑请求ID、子请求代次`识别。这样晚到或重复的通知不能被当作下一次读取的结果。

A 的 8 字节头第一次成功返回 3 字节，系统子请求已经结束，逻辑读取仍处于 Reading。完成处理器增加`done=3`，归还这一次系统请求槽，再把逻辑读取送回等待队列。下一次取得槽后提交偏移 3003、长度 5 的子请求。整个 8 字节缓冲、文件版本引用和字节预算持续保留，直到完整输入交给消费者或逻辑读取失败后清理。短读期间归还字节预算会让调度器超额分配仍被占用的内存。

提交、完成和取消都经过同一逻辑请求锁。调度器在锁内检查取消标记和在途状态，再登记子请求并调用提交接口。立即失败也走同一终态处理。完成通知排队处理，不在提交接口内部重入这把锁。取消先设置永久取消标记。尚无在途子请求时直接结束逻辑读取。存在子请求时请求系统取消，并等它的唯一终态。Windows 的 CancelIoEx 可能与成功完成并发竞争，调用返回仅表明取消请求已投递，缓冲释放必须等待系统返回唯一终态。

完成处理器先核对子请求身份并清除在途登记，再判断逻辑请求。取消或业务代次失效时，即使系统成功也不重提。否则只累加有效字节，错误进入失败，未读满时零字节进入截断，正数短读重新排队。`done == expected`才结束逻辑读取并移交解码器。解码任务持有独立引用直到结束。系统完成仅表明设备写入停止，缓冲须持续保持引用至解码器退出，防止分配器提前复写。

一次逻辑读取可能对应多个系统请求。完成通知要找到正确的请求代次，再判断是否继续。

*核对请求代次并处理取消通知（C++ 片段）*

```cpp
#include <cstddef>
#include <cstdint>
#include <mutex>

enum class LogicalState : uint8_t { Queued, Reading, Complete, Cancelled, Failed };

struct LogicalRead {
    std::mutex mu;
    LogicalState state = LogicalState::Queued;
    bool cancel_requested = false, has_inflight = false;
    uint32_t active_sub_gen = 0;
    uint64_t base_offset = 3000;
    std::size_t expected = 8, done = 0;
};

// 返回 true 表示逻辑读取进入终态且已无在途系统子请求，可移交或回收缓冲
bool on_subrequest_done(LogicalRead& lr, uint32_t sub_gen, int64_t bytes_or_err) {
    std::scoped_lock lk(lr.mu);
    if (!lr.has_inflight || sub_gen != lr.active_sub_gen) return false; // 忽略过期或重复通知
    lr.has_inflight = false;
    if (lr.cancel_requested) { lr.state = LogicalState::Cancelled; return true; }
```

仍然有效的完成通知要按返回值处理。正数表示本次取得的字节数，读满前要保留已写入缓冲的内容。

*区分系统错误、提前结束和需要续读的请求（C++ 片段）*

```cpp
    if (bytes_or_err <= 0) {
        lr.state = LogicalState::Failed; // 系统错误或未读满即遇 EOF 截断
        return true;
    }
    lr.done += static_cast<std::size_t>(bytes_or_err);
    if (lr.done < lr.expected) {
        lr.state = LogicalState::Queued; // 短读保留缓冲与字节预算，重新排队续读
        return false;
    }
    lr.state = LogicalState::Complete;
    return true;
}
```

比较图中的短读、取消和读满三条分支。设备请求槽可以先归还，保存已读数据的缓冲却可能还要留给续读或解码。

```mermaid
flowchart TD
    Queued["逻辑读取 Queued\n锁内检查未取消且无在途子请求，登记子请求代次"] --> SubReq["提交系统子请求 (Pending)\n逻辑读取进入 Reading"]
    SubReq --> Notify["收取唯一系统最终完成通知\n核对子请求代次并归还请求槽"]
    Notify --> Branch{"判定完成结果与取消状态"}
    Branch -->|"已登记取消或代次失效"| Cancelled["逻辑读取结束 (Cancelled)\n无在途请求后释放读取方持有"]
    Branch -->|"系统错误或提前 EOF"| Failed["逻辑读取结束 (Failed)\n释放读取方持有与预算"]
    Branch -->|"正数短读，未达 expected"| ShortRead["更新 done，保留缓冲与字节预算"]
    ShortRead -->|"重新排队续读"| Queued
    Branch -->|"全部读满 (done == expected)"| Complete["逻辑读取完成 (Complete)\n移交持有给解码器，末位消费者退出后归还预算"]
```

*每次系统请求结束后，加载器根据有效字节数与取消状态决定续读、终止或移交。*

### 并发深度与背压

异步释放了调用线程的等待时间，整体吞吐仍受磁盘读取与解码消化速率的瓶颈约束。调度器分别限制在途请求数、在途字节和待解码字节。若磁盘每秒送入 200MB、解码器只能消化 100MB，持续五秒就可能多占 500MB 缓冲。仅限制设备请求数只控制提交端并发，还需对完成与待解码队列施加字节上限。

因此提交前预留缓冲预算，读取完成只归还请求槽，字节预算一直保留到最后消费者退出。待解码队列接近上限时暂停新的低优先级读取，消费者释放空间后再唤醒调度器。高优先级请求使用预留额度，防止大量后台资产占满全部槽位。等待时间参与优先级，避免大文件长期饥饿。取消尚未提交的低优先级工作可以立即释放其预算，已提交工作仍等终态。

一次读取既占设备请求槽，也占缓冲字节。优先级只能影响排队次序和可用配额。

*为读取请求预留设备槽和字节预算（C++ 片段）*

```cpp
#include <cstdint>

struct IoBackpressureBudget {
    uint32_t inflight_reqs = 0, max_reqs = 32;
    uint32_t high_prio_reserved_slots = 4;
    uint64_t inflight_bytes = 0, pending_decode_bytes = 0;
    uint64_t max_total_bytes = 128ULL * 1024 * 1024; // 在途 + 待解码缓冲总上限 (字节)

    bool try_reserve_submit(uint64_t bytes, bool high_priority) noexcept {
        const uint32_t limit = high_priority ? max_reqs : (max_reqs - high_prio_reserved_slots);
        if (inflight_reqs >= limit) return false;
        if (inflight_bytes + pending_decode_bytes + bytes > max_total_bytes) return false;
        ++inflight_reqs;
        inflight_bytes += bytes;
        return true;
    }
```

设备完成读取后可以立刻接收新请求，解码器却还持有这批字节。两项预算需要分别归还。

*将读取预算转交解码阶段并在消费后归还（C++ 片段）*

```cpp
    void on_io_finished_transfer_to_decode(uint64_t bytes) noexcept {
        --inflight_reqs;               // IO 完成立即归还设备请求槽
        inflight_bytes -= bytes;
        pending_decode_bytes += bytes; // 字节预算持续保留至解码与末位消费者退出
    }

    void on_last_consumer_exit(uint64_t bytes) noexcept {
        pending_decode_bytes -= bytes;
    }
};
```

可把同一不可变文件中相邻区间合成一个较大读取，减少小请求开销。合并记录保存每个子请求的偏移范围，完成后以共享缓冲切片交给消费者。单个子请求取消仅撤销自身消费资格，整块共享缓冲须保留至同批其余子请求全部退出后回收。合并过大也会让紧急的小区间等待无关数据，调度时限制合并跨度并保留单独高优先级通道。

## 文件解码完成后还能用这个版本吗

### 记录本次读取的版本

请求发出时捕获`资源ID、输入内容哈希、所有者代次`。系统完成后先校验字节，再检查代次，随后在私有结果中解码并检查格式不变量。场景 7 的 A 请求在场景 8 才完成时，只结清旧请求，不把 A 装进新场景。

即使场景仍为 7，清单切到 B 后旧版本 A 便失去采用资格。加载任务固定 A 以确保读取一致，资源发布入口则比较该任务捕获的目标资源代次。热更新先推进目标代次，再安排 B 加载。A 仍可完成读取和解码，但最终比较会拒绝它覆盖 B。

### 解码任务创建失败或结果过期时谁释放缓冲区

逻辑读取完成到解码排队也有交接失败。创建解码任务之前，读取方继续持有缓冲引用。任务创建失败时，由读取方释放引用。任务创建成功后才把引用交给任务，再尝试入队。队列关闭或投递失败时，由提交方销毁任务并释放任务持有的引用。成功入队以后，引用释放职责由任务执行结束或队列取消确认统一承担，IO 完成回调就此退出该份持有。预算随最后引用归还，避免队列拒绝时遗留一块永远没有消费者的缓冲。

解码期间也可能发生热更新或取消，因此发布时在资源锁或主线程提交队列内再次比较输入版本和所有者代次，再替换当前资源指针。取消和热更新通过同一入口更新代次。这个共同入口消除了“检查通过、随后取消、最后仍发布”的空隙。失败保留旧资源，日志分别独立记录 IO 成功、解码成功与资源已发布三个里程碑，便于逐段归因。

解码结果带回请求开始时的目标代次和内容哈希。资源槽已切换时，旧结果只能释放。

*在资源槽中保存目标版本与内容哈希（C++ 片段）*

```cpp
#include <cstdint>
#include <memory>
#include <mutex>

struct AssetSlot {
    std::mutex publish_mu;
    uint64_t target_gen = 7; // 场景 7 清单代次 g7，热更新或切场景时单调递增
    uint64_t current_hash = 0;
    std::shared_ptr<void> resource;
};
```

解码期间资源可能被替换或取消。提交结果时要在发布锁内重新核对当初捕获的版本和内容。

*拒绝过期的解码结果并发布匹配版本（C++ 片段）*

```cpp
struct DecodedPayload {
    uint64_t captured_gen;
    uint64_t content_hash;
    std::shared_ptr<void> decoded_obj;
};

// 发布、热更新与取消共用 publish_mu，消除校验后被取消却仍覆盖新版本的空隙
bool try_publish_decoded(AssetSlot& slot, DecodedPayload&& payload) {
    std::scoped_lock lk(slot.publish_mu);
    if (payload.captured_gen != slot.target_gen) {
        return false; // 清单已切至 g8/B 或场景切换，丢弃过期解码结果
    }
    slot.resource = std::move(payload.decoded_obj);
    slot.current_hash = payload.content_hash;
    return true;
}

void bump_generation_on_reload_or_cancel(AssetSlot& slot) {
    std::scoped_lock lk(slot.publish_mu);
    ++slot.target_gen;
}
```

新资源发布后，旧资源的使用者仍持有旧版本引用。渲染线程或 GPU 使用的对象另按其完成栅栏回收，释放边界独立于文件缓冲的释放时机。文件版本、压缩字节、解码对象和 GPU 对象各自拥有引用，交接时先建立下一消费者的持有，再释放上游持有。具体 GPU 回收见[[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]]。

## 读取期间的版本变化

假设场景 7 的头部已经从 A 读完，这时清单切到 B。加载器继续从 A 读负载，才能让头部声明的长度和实际数据相符。若场景现在只接受 B，A 解码成功也要丢弃。固定输入保证一条记录内部一致，检查目标版本则决定这条记录还能不能使用。

写入者先完整准备 B，再让新读者看见它。[[16_编程与数据结构/不可变文件发布|不可变文件发布]]讲两个发布者怎样竞争同一份清单。旧读者还在等最后一次续读时，A 的目录仍要保留。[[16_编程与数据结构/文件版本代理与回收|文件版本代理与回收]]说明多进程怎样登记这些读者，以及进程失去联系时怎样判定能否删除。

## 验证方法

### 核对每次短读

先逐步记录这份材质的状态。A 头部 3、2、3 字节到齐，再读取 2992 字节负载，读取引用移交解码。g8/B 发布使旧任务失去资源采用资格，A 的消费者退出后才释放字节预算。随后关闭 A 的新读取入口，等待 A 系统请求、续读和发送消费者全退，再解除版本保护并进入 Deleting。每一步分别检查字节预算、资源代次与版本状态，逐项验收各阶段终态。

用跨页和多次短读检查字节范围，给解码器降速检查提交背压是否限制内存，再在取消与成功完成竞争时确认缓冲仅在消费者结束后回收。版本测试让读者固定旧清单，发布新版本后继续读旧文件，确认不会混合依赖。

### 验证中断后的版本保护

分别在文件同步、清单提交、资源指针替换和删除登记之后注入退出。重启检查已提交版本可读、旧令牌被拒绝、仍失联的旧代理版本保持隔离，Deleting 能够继续收尾。冷缓存表现与平台持久性须在目标环境单独实测，协议数例用于验证状态机逻辑。

## 单文件替换实验

从仓库根目录运行 `python -B 知识库/examples/revision_16_21/test_reference.py`。[参考实现](../examples/revision_16_21/reference.py)与[测试输入](../examples/revision_16_21/test_reference.py)在临时目录中写入并替换文件，还会在替换前制造异常。观察正式文件的内容和临时文件是否清理，可以判断替换发生在哪一步。

异步驱动取消、断电恢复和网络文件系统的可见性需要在目标平台单独验证。

## 相关主题

**接着读**　[[16_编程与数据结构/不可变文件发布|不可变文件发布]]　·　[[00_知识库说明/知识地图#加载与热更新|回到专题自测]]

- [[15_资产与工具管线/资产构建与发布|资产构建与发布]]
- [[16_编程与数据结构/虚拟内存|虚拟内存]]
- [[16_编程与数据结构/进程与调度|进程与调度]]
- [[16_编程与数据结构/线程同步|线程同步]]

## 参考资料

- [Python3.11 os](https://docs.python.org/3.11/library/os.html)　os.fsync与os.replace。
- [Microsoft Canceling Pending I/O Operations](https://learn.microsoft.com/en-us/windows/win32/fileio/canceling-pending-i-o-operations)　取消请求与最终完成状态。
