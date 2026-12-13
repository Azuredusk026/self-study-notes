# 文件IO

读文件时收到一次完成通知，记录头却只到了一部分。加载器要按实际字节数续读，读满后再把缓冲交给解码器。

例如一份 3000 字节的材质记录含 8 字节头和 2992 字节负载。首次只读到 3 字节，记录头还缺 5 字节。若起始偏移是 3000，下次就要从偏移 3003 继续。

同一批字节进入系统页缓存后，重复读取可能更快。文件版本决定这些字节来自哪份内容，消费者的访问期间决定何时释放缓冲。以下沿场景 7 的材质加载追踪这两项条件。

读取开始时清单 g7 指向不可变版本 A。负载读完后，解码器可能仍在工作，发布者却已经把清单切到版本 B。发布冲突见[[16_编程与数据结构/不可变文件发布]]，服务重启与删除见[[16_编程与数据结构/文件版本代理与回收]]。

## 文件、缓存页与应用缓冲

### 缓冲读取的数据路径

应用先打开路径得到文件句柄，再以偏移和长度发起读取。路径只用于定位，后续请求绑定已打开的文件对象；发布者更换同名路径时，已有句柄是否仍读旧对象、替换是否允许，由平台共享与重命名语义决定。要求完整版本一致的加载器先取得不可变版本清单，再固定打开该清单列出的文件对象。

缓冲IO把文件字节按页保存在操作系统缓存中。一次请求覆盖的页已经有效时，系统从这些页复制到应用目标缓冲；缺页时先安排存储设备读取，页就绪后再完成请求。请求跨过多个页，一部分命中、一部分缺失，最终完成时间仍受缺失部分影响。系统可按策略预读后续页到页缓存，应用侧的有效数据消费仍以实际发起并完成的读取请求为准。

例如教学页长4096字节，本例负载请求偏移3008、长度2992，覆盖[3008,6000)，跨页0和页1。第一页已缓存、第二页缺失时，系统仍须取得第二页；应用收到完整2992字节后，解码器才可按实际字节范围处理。这里的4096只用于解释分段，设备块、文件系统块、内存页和应用请求长度分别由目标平台确定。

页缓存由操作系统管理，应用缓冲由请求所有者管理，两者生命周期相互独立：释放应用缓冲后缓存页仍可驻留内核，缓存页被内核回收后已复制到应用缓冲的字节依然有效。因此连续读取同一文件时的耗时下降往往源于页缓存命中，度量真实存储带宽需区分冷读与热读，并记录实际缓存控制方法、文件集、请求大小和并发深度。

### 短读与完整输入

一次读取可能只返回请求的一部分。读取函数维护`done`，下一请求使用`fileOffset+done`和`buffer+done`，长度为`expected-done`；只把本次返回的有效字节计入done。读取普通文件时，成功返回零字节表示末尾；平台错误沿错误分支单独处理，与正常 EOF 严格区分。

本例固定头为8字节，第一次得到3、第二次得到2，下一次仍需3；三次偏移分别为3000、3003和3005。此时遇到 EOF 应报告截断，缓冲尚未写入区域的旧值属于无效残留。头部完整后校验格式、版本和负载长度上限，再分配负载并继续循环；所有加法检查溢出。校验和或内容哈希必须覆盖实际读满的完整负载，严禁对短读缺口补零放行。

以下 C++ 机制片段（最小参考实现）以文件偏移 `base_offset`（字节）与目标缓冲切片 `(dst, expected)` 为输入，通过循环推进有效字节数 `done` 处理多次短读，显式检查偏移加法溢出并区分截断 EOF 与系统错误：

```cpp
// @title: 按实际读取长度推进文件偏移并识别截断 | C++ 机制片段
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

不可变文件解决边读边改的问题。普通可变文件即使每次读取都成功，也可能先读到旧头、再读到新负载；文件句柄自身缺乏内容快照隔离能力。加载器应使用不可变版本文件，或在所有写入者共同遵守的锁内读取整份内容。长度检查仅能识别截断类异常，头与负载的一致性必须由版本隔离或写入锁保障。

### 直接IO与内存映射

直接IO绕过部分系统缓存，通常要求文件偏移、缓冲地址和长度满足平台对齐。应用按对齐区间发起请求，再从返回范围取所需子区间；最后不足一个对齐块的尾部按平台支持的读取路径处理。它减少了页缓存层的冗余拷贝，设备请求队列、完成通知与应用缓冲寿命管理仍须照常维护。

内存映射把文件范围映射为虚拟地址。第一次访问未驻留页时产生缺页，由系统取得数据后继续执行；后续访问仍可能受页回收影响。解码器持有映射期间不能解除映射或让文件被不受控截断。映射避免显式复制接口，却把等待隐藏在普通加载指令内；需要可预测延迟的线程先准备驻留数据或将解码安排到允许等待的工作线程。

| 读取路径 | 内核页缓存参与 | 对齐与输入约束 | 延迟与阻塞特征 | 寿命管理与适用场景 |
|---|---|---|---|---|
| 缓冲 IO（Buffered IO） | 经操作系统页缓存复制至应用缓冲 | 任意字节偏移与长度；需处理短读续读 | 热读快、冷读与跨页缺页受存储延迟支配 | 内核页与应用缓冲寿命独立；通用资产读取与顺序预读 |
| 直接 IO（Direct IO） | 绕过部分内核页缓存，减少额外内存拷贝 | 偏移、缓冲地址与长度须满足平台块对齐 | 由应用自行管理队列深度与对齐尾部处理 | 仍须维护请求槽、完成通知与缓冲预算；大文件流式吞吐 |
| 内存映射（mmap） | 按虚拟页直接映射内核页缓存 | 映射区间内禁止文件被不受控截断或提前解除映射 | 缺页阻塞隐藏在普通内存加载指令内 | 解码器持有期间保持映射有效；适合工作线程大块只读访问 |
| 合并区间异步读 | 合并同不可变文件相邻区间，共享底层缓冲 | 限制合并跨度，保留高优先级小请求独立通道 | 减少小 IO 次数，受提交槽与待解码字节双背压控制 | 单子请求取消仅撤消费资格，整块缓冲等全批退出后释放 |

## 请求队列与消费者寿命

### 提交、完成与取消

加载器维护两层对象。逻辑读取保存不可变文件版本、句柄、目标缓冲、起始偏移、期望长度和累计有效长度`done`；系统子请求只负责其中一个尚未读取的区间。一个逻辑读取同时最多拥有一个在途子请求，子请求以`逻辑请求ID、子请求代次`识别。这样晚到或重复的通知不能被当作下一次读取的结果。

A的8字节头第一次成功返回3字节，系统子请求已经结束，逻辑读取仍处于Reading。完成处理器增加`done=3`，归还这一次系统请求槽，再把逻辑读取送回等待队列；下一次取得槽后提交偏移3003、长度5的子请求。整个8字节缓冲、文件版本引用和字节预算持续保留，直到完整输入交给消费者或逻辑读取失败后清理。短读期间归还字节预算会让调度器超额分配仍被占用的内存。

提交、完成和取消都经过同一逻辑请求锁。调度器在锁内检查取消标记和在途状态，再登记子请求并调用提交接口；立即失败也走同一终态处理。完成通知排队处理，不在提交接口内部重入这把锁。取消先设置永久取消标记：尚无在途子请求时直接结束逻辑读取；存在子请求时请求系统取消，并等它的唯一终态。Windows 的 CancelIoEx 可能与成功完成并发竞争，调用返回仅表明取消请求已投递，缓冲释放必须等待系统返回唯一终态。

完成处理器先核对子请求身份并清除在途登记，再判断逻辑请求。取消或业务代次失效时，即使系统成功也不重提；否则只累加有效字节，错误进入失败，未读满时零字节进入截断，正数短读重新排队。`done == expected`才结束逻辑读取并移交解码器。解码任务持有独立引用直到结束；系统完成仅表明设备写入停止，缓冲须持续保持引用至解码器退出，防止分配器提前复写。

以下 C++ 机制片段（参考实现）以逻辑读取状态 `LogicalRead`、系统子请求代次 `sub_gen` 及本次返回字节数或错误码为输入，在统一逻辑锁内过滤过期通知，短读时累加 `done` 并保留缓冲预算重新排队，读满或取消确认后结清终态：

```cpp
// @title: 核对请求代次并处理取消通知 | C++ 机制片段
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

```cpp
// @title: 区分系统错误、提前结束和需要续读的请求 | C++ 机制片段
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

*Fig. 01 · 流程图：每次系统请求结束后，加载器根据有效字节数与取消状态决定续读、终止或移交。*

### 并发深度与背压

异步释放了调用线程的等待时间，整体吞吐仍受磁盘读取与解码消化速率的瓶颈约束。调度器分别限制在途请求数、在途字节和待解码字节。若磁盘每秒送入200MB、解码器只能消化100MB，持续五秒就可能多占500MB缓冲；仅限制设备请求数只控制提交端并发，还需对完成与待解码队列施加字节上限。

因此提交前预留缓冲预算，读取完成只归还请求槽，字节预算一直保留到最后消费者退出。待解码队列接近上限时暂停新的低优先级读取，消费者释放空间后再唤醒调度器。高优先级请求使用预留额度，防止大量后台资产占满全部槽位；等待时间参与优先级，避免大文件长期饥饿。取消尚未提交的低优先级工作可以立即释放其预算，已提交工作仍等终态。

以下 C++ 机制片段（参考实现）以单次读取字节数与高优先级标记为输入，联合约束设备请求槽位、在途字节与待解码字节三项预算，提交前预留额度，IO 完成即释放设备槽并延续字节预算至末位消费者退出：

```cpp
// @title: 为读取请求预留设备槽和字节预算 | C++ 机制片段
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

```cpp
// @title: 将读取预算转交解码阶段并在消费后归还 | C++ 机制片段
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

可把同一不可变文件中相邻区间合成一个较大读取，减少小请求开销。合并记录保存每个子请求的偏移范围，完成后以共享缓冲切片交给消费者；单个子请求取消仅撤销自身消费资格，整块共享缓冲须保留至同批其余子请求全部退出后回收。合并过大也会让紧急的小区间等待无关数据，调度时限制合并跨度并保留单独高优先级通道。

## 解码与资源版本交接

### 记录本次读取的版本

请求发出时捕获`资源ID、输入内容哈希、所有者代次`。系统完成后先校验字节，再检查代次，随后在私有结果中解码并检查格式不变量。场景7的A请求在场景8才完成时，只结清旧请求，不把A装进新场景。即使场景仍为7，清单切到 B 后旧版本 A 便失去采用资格：加载任务固定A以确保读取一致，资源发布入口则比较该任务捕获的目标资源代次。热更新先推进目标代次，再安排B加载；A仍可完成读取和解码，但最终比较会拒绝它覆盖B。

### 交接失败与结果过期

逻辑读取完成到解码排队也有交接失败：创建解码任务之前，读取方继续持有缓冲引用；任务创建失败时，由读取方释放引用。任务创建成功后才把引用交给任务，再尝试入队；队列关闭或投递失败时，由提交方销毁任务并释放任务持有的引用。成功入队以后，引用释放职责由任务执行结束或队列取消确认统一承担，IO 完成回调就此退出该份持有。预算随最后引用归还，避免队列拒绝时遗留一块永远没有消费者的缓冲。

解码期间也可能发生热更新或取消，因此发布时在资源锁或主线程提交队列内再次比较输入版本和所有者代次，再替换当前资源指针；取消和热更新通过同一入口更新代次。这个共同入口消除了“检查通过、随后取消、最后仍发布”的空隙。失败保留旧资源，日志分别独立记录 IO 成功、解码成功与资源已发布三个里程碑，便于逐段归因。

以下 C++ 机制片段（参考实现）以目标资源槽 `AssetSlot` 及携带捕获代次与内容哈希的解码产物为输入，通过统一发布锁串行化资源发布、热更新与取消代次递增，拦截过期版本覆盖当前清单：

```cpp
// @title: 在资源槽中保存目标版本与内容哈希 | C++ 机制片段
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

```cpp
// @title: 拒绝过期的解码结果并发布匹配版本 | C++ 机制片段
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

新资源发布后，旧资源的使用者仍持有旧版本引用。渲染线程或 GPU 使用的对象另按其完成栅栏退休，释放边界独立于文件缓冲的释放时机。文件版本、压缩字节、解码对象和GPU对象各自拥有引用，交接时先建立下一消费者的持有，再释放上游持有。具体GPU退休见[[13_渲染架构/GPU资源生命周期]]。

## 不可变文件与持久清单

参见[[16_编程与数据结构/不可变文件发布#不可变文件与持久清单]]。

### 文件准备与正式入口

参见[[16_编程与数据结构/不可变文件发布#文件准备与正式入口]]。

### 发布任务登记与续行

参见[[16_编程与数据结构/不可变文件发布#发布任务登记与续行]]。

### 发布冲突与恢复

参见[[16_编程与数据结构/不可变文件发布#发布冲突与恢复]]。

### 读取固定版本

参见[[16_编程与数据结构/不可变文件发布#读取固定版本]]。

## 跨进程代理与回收

参见[[16_编程与数据结构/文件版本代理与回收#跨进程代理与回收]]。

### 令牌和在途读取

参见[[16_编程与数据结构/文件版本代理与回收#令牌和在途读取]]。

### 服务重启与旧操作

参见[[16_编程与数据结构/文件版本代理与回收#服务重启与旧操作]]。

### 运行中的版本排空

参见[[16_编程与数据结构/文件版本代理与回收#运行中的版本排空]]。

### 垃圾回收的状态转换

参见[[16_编程与数据结构/文件版本代理与回收#垃圾回收的状态转换]]。

## 验证方法

### 核对每次短读

先逐步记录这份材质的状态：A头部3、2、3字节到齐，再读取2992字节负载，读取引用移交解码；g8/B发布使旧任务失去资源采用资格，A的消费者退出后才释放字节预算。随后关闭A的新读取入口，等待A系统请求、续读和发送消费者全退，再解除版本保护并进入Deleting。每一步分别检查字节预算、资源代次与版本状态，逐项验收各阶段终态。

用跨页和多次短读检查字节范围，给解码器降速检查提交背压是否限制内存，再在取消与成功完成竞争时确认缓冲仅在消费者结束后回收。版本测试让读者固定旧清单，发布新版本后继续读旧文件，确认不会混合依赖。

### 验证中断后的版本保护

分别在文件同步、清单提交、资源指针替换和删除登记之后注入退出。重启检查已提交版本可读、旧令牌被拒绝、仍失联的旧代理版本保持隔离，Deleting能够继续收尾。冷缓存表现与平台持久性须在目标环境单独实测，协议数例用于验证状态机逻辑。

## 实现与证据

2026-10-22，以本机 Python 3.11 运行 `python 知识库/examples/revision_16_21/test_reference.py`，17项检查通过。[参考实现](../examples/revision_16_21/reference.py)与[测试输入](../examples/revision_16_21/test_reference.py)可复现本页注明的机制。 上述运行覆盖临时目录里的真实文件写入、替换与替换前异常，验证最终内容和临时文件清理，对应[[16_编程与数据结构/不可变文件发布]]的单文件样例；本页的短读调度、背压、解码交接与异步取消仍是机制推演。未执行断电、网络文件系统或异步驱动取消测试。

## 相关主题

- [[15_资产与工具管线/资产构建与发布]]
- [[16_编程与数据结构/虚拟内存]]
- [[16_编程与数据结构/进程与调度]]
- [[16_编程与数据结构/线程同步]]

## 参考资料

- [Python3.11 os](https://docs.python.org/3.11/library/os.html)：os.fsync与os.replace；2026-10-22核读。
- [Microsoft：Canceling Pending I/O Operations](https://learn.microsoft.com/en-us/windows/win32/fileio/canceling-pending-i-o-operations)：取消请求与最终完成状态；2026-10-22核读。
