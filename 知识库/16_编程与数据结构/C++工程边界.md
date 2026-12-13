# C++工程边界

用户关闭了解码器，后台任务却还在访问插件的缓存页。卸载模块之前，宿主要确认谁还在用对象，以及哪条线程能完成清理。

假设缓存 B 有 2 个借用者。一个借用者退出后，计数从 2 降为 1，解码器 A 仍持有缓存页。待 A 也归还借用，计数才归零。宿主还要检查是否有任务正在执行插件代码。

以编辑器加载资产插件 M 为例，先创建缓存 B，再在界面线程 T 创建解码器 A。A 借用 B 的缓存页，后台任务 W 处理资产。T 还管理 A 的窗口和 COM 接口。编译和链接时双方约定声明和字节布局，运行时则按对象依赖安排关闭顺序。

## 阅读顺序

| 技术问题 | 主归属 |
|---|---|
| C++源文件怎样形成可加载模块，对象布局与资源操作又受到哪些约束？ | [[16_编程与数据结构/C++构建与对象模型]] |
| 宿主怎样创建插件对象、建立借用关系并安全交接单对象关闭权？ | [[16_编程与数据结构/插件接口与对象借用]] |
| 模块怎样停止工作、排空访问并按依赖销毁对象，最终卸载代码？ | [[16_编程与数据结构/插件关闭与卸载]] |
| 宿主怎样在指定线程完成异步撤销、窗口销毁和接口释放，并确认每个步骤的结果？ | [[16_编程与数据结构/线程受限资源的关闭]] |

对象借用决定B必须保留多久，模块关闭决定代码何时能卸载，资源收尾决定操作在哪个线程、按什么次序完成。阅读关闭协议前，先掌握接口篇的对象表、使用令牌、依赖边和唯一关闭记录。

图中的关闭流程把停止接收工作与卸载模块分开。对照后台任务 W 的退出时刻和界面线程 T 的清理时刻，检查缓存 B 能在哪一步释放。

```mermaid
flowchart LR
    S1["1. 构建与 ABI 契约\n固定宽度结构体 / 版本与尺寸校验"] --> S2["2. 对象表与借用登记\n缓存 B 借用计数 / 唯一关闭记录"]
    S2 --> S3["3. 模块停止与排空\n阻断新入口 / 等待后台任务 W 退出"]
    S3 --> S4["4. 受限线程收尾\n线程 T 撤销异步 / 销毁窗口与 COM"]
    S4 --> S5["5. 依赖逆序销毁与卸载\n销毁解码器 A → 释放缓存 B → 卸载模块 M"]
```

*Fig. 01 · 架构图：宿主按接口约定登记借用，等待任务退出，在指定线程清理资源并按依赖顺序销毁对象。*

## C++构建与模块边界

详见 [[16_编程与数据结构/C++构建与对象模型#C++构建与模块边界]]。

### C++ 构建链

详见 [[16_编程与数据结构/C++构建与对象模型#C++ 构建链]]。

### 头文件与翻译单元

详见 [[16_编程与数据结构/C++构建与对象模型#头文件与翻译单元]]。

### 静态与动态库

详见 [[16_编程与数据结构/C++构建与对象模型#静态与动态库]]。

### ABI 与 C接口

详见 [[16_编程与数据结构/C++构建与对象模型#ABI 与 C接口]]。

## 类型布局与资源语义

详见 [[16_编程与数据结构/C++构建与对象模型#类型布局与资源语义]]。

### C++ 类型与布局

详见 [[16_编程与数据结构/C++构建与对象模型#C++ 类型与布局]]。

### C++ 对象模型与虚函数

详见 [[16_编程与数据结构/C++构建与对象模型#C++ 对象模型与虚函数]]。

### 复制、移动与异常安全

详见 [[16_编程与数据结构/C++构建与对象模型#复制、移动与异常安全]]。

### 布局与边界字节

详见 [[16_编程与数据结构/C++构建与对象模型#布局与边界字节]]。

### Win32 与 COM 边界

详见 [[16_编程与数据结构/C++构建与对象模型#Win32 与 COM 边界]]。

## 所有权与模块接口

详见 [[16_编程与数据结构/插件接口与对象借用#所有权与模块接口]]。

### C ABI契约

详见 [[16_编程与数据结构/插件接口与对象借用#C ABI契约]]。

以下为跨模块 C ABI 入口与不透明句柄契约的最小参考实现，约定调用方填写结构体字节尺寸 `struct_size` 与接口版本号 `abi_version`，所有跨边界对象均以带代次的 16 字节句柄传递并成对创建与销毁：

```cpp
// @title: 声明带版本信息和对象句柄的 C 接口 | C++ 机制片段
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
    uint32_t reserved;      // 显式填充以保持 16 字节对齐
};

// 返回 0 表示成功，非 0 返回稳定错误码；分配方提供成对释放入口
int32_t plugin_create_decoder(const AssetDecoderCreateDesc* desc,
                              AssetDecoderHandle* out_handle);
int32_t plugin_destroy_decoder(AssetDecoderHandle handle);

} // extern "C"
```

### 接口结构的版本协商

详见 [[16_编程与数据结构/插件接口与对象借用#接口结构的版本协商]]。

## 对象使用与关闭

详见 [[16_编程与数据结构/插件接口与对象借用#对象使用与关闭]]。

### 调用入口与依赖登记

详见 [[16_编程与数据结构/插件接口与对象借用#调用入口与依赖登记]]。

### 普通销毁与对象借用

详见 [[16_编程与数据结构/插件接口与对象借用#普通销毁与对象借用]]。

### 关闭记录与执行权

详见 [[16_编程与数据结构/插件接口与对象借用#关闭记录与执行权]]。

以下宿主对象表与唯一关闭记录机制片段（最小参考实现）以对象槽位 `object_id`、代次 `generation` 与缓存依赖标识 `dep_cache_id` 为输入，在同一互斥锁内维护借用计数并确保并发关闭请求中仅首个调用取得唯一关闭执行权：

```cpp
// @title: 记录对象代次、借用计数和关闭状态 | C++ 机制片段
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

对象表在同一把锁下读取这些字段，只有第一个通过检查的调用者能接管关闭操作。

```cpp
// @title: 在锁内核对对象身份并分配关闭执行权 | C++ 机制片段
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
        slots_[id].closing = true; // 唯一关闭记录：仅首个调用取得执行权
        out_dep_id = slots_[id].dep_cache_id;
        return true;
    }
};
```

## 模块关闭与停止请求

详见 [[16_编程与数据结构/插件关闭与卸载#模块关闭与停止请求]]。

### 工作排空与清理准备

详见 [[16_编程与数据结构/插件关闭与卸载#工作排空与清理准备]]。

## 清理线程与关闭派发

详见 [[16_编程与数据结构/线程受限资源的关闭#清理线程与关闭派发]]。

以下受限线程关闭派发机制片段（最小参考实现）以目标线程标识 `owner_thread_id` 与模块代次 `module_gen` 为输入，核对当前线程亲和性与模块代次后执行窗口与接口收尾，并将步骤结果写入对账表：

```cpp
// @title: 保存目标线程与模块代次 | C++ 机制片段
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

关闭请求交到目标线程后，还要核对当前模块代次，防止把旧请求应用到重新加载的模块。

```cpp
// @title: 核对线程归属并记录资源清理结果 | C++ 机制片段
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

### 异步撤销的结果对账

详见 [[16_编程与数据结构/线程受限资源的关闭#异步撤销的结果对账]]。

### 窗口与接口收尾

详见 [[16_编程与数据结构/线程受限资源的关闭#窗口与接口收尾]]。

### 关闭期间的依赖清理调用

详见 [[16_编程与数据结构/插件关闭与卸载#关闭期间的依赖清理调用]]。

### 依赖销毁与卸载续行

详见 [[16_编程与数据结构/插件关闭与卸载#依赖销毁与卸载续行]]。

## 验证方法

分别制造缺符号、ABI版本不匹配与加载缺库，确认诊断阶段准确。测试空指针、字段size和成对释放；编译器私有容器不跨稳定插件接口。通用所有权见对象生命周期。

## 实现与证据

C ABI声明是接口片段。版本前缀、错误输出、模块引用与线程要求按正文资料解释；关闭步骤、协调者代次、结果收件表及清理授权是本文定义的宿主协议。正文沿A、B、T推演关闭与接管，未编译动态库、加载宿主或执行实际COM异步撤销。

## 相关主题

- [[16_编程与数据结构/对象生命周期]]
- [[15_资产与工具管线/资产构建CI]]
- [[16_编程与数据结构/CSharp运行模型]]
- [[16_编程与数据结构/Python宿主集成]]
- [[16_编程与数据结构/跨语言接口]]

## 参考资料

- [Microsoft：引用计数规则](https://learn.microsoft.com/en-us/windows/win32/com/rules-for-managing-reference-counts)、[进程、线程与Apartment](https://learn.microsoft.com/en-us/windows/win32/com/processes--threads--and-apartments)：2026-10-23核读接口引用的获取释放与跨Apartment传递。

- [Microsoft单线程Apartment](https://learn.microsoft.com/en-us/windows/win32/com/single-threaded-apartments)、[DestroyWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-destroywindow)：2026-10-24核读所属线程、跨Apartment封送、消息循环及窗口销毁线程限制。协调者、步骤执行权和关闭通道是本文定义的宿主协议。

- [Microsoft异常安全](https://learn.microsoft.com/en-us/cpp/cpp/how-to-design-for-exception-safety?view=msvc-170)：The three exception guarantees，基本、强与不抛异常保证；2026-10-22核读。
- [C++标准草案 temp.explicit](https://eel.is/c++draft/temp.explicit)：显式实例化声明与定义；2026-10-22核读。

- [C++ Core Guidelines](https://isocpp.github.io/CppCoreGuidelines/CppCoreGuidelines)：I.26、C.35与R资源管理。
- [Microsoft Dynamic-Link Libraries](https://learn.microsoft.com/en-us/windows/win32/dlls/dynamic-link-libraries)：模块加载与导出边界。
