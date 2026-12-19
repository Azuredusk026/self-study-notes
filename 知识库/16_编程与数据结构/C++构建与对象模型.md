# C++构建与对象模型

*[[00_知识库说明/知识地图#语言与跨模块调用|语言与跨模块调用专题]]　·　入门读 [[16_编程与数据结构/C++工程边界|C++ 工程边界]]*

C++ 程序由多个可以独立编译的源文件组成。为了不让改动一个解码算法就触发全工程重编，团队通常把实现藏进 `.cpp`，只在公共头里留下声明；可代价是调用者虽然不再需要读实现，却仍然得知道函数签名是什么样、自己要在栈上构造的对象有多大、以及销毁它时该调用哪个模块里的析构函数。链接器只负责把名字对上，运行时双方还必须按完全一致的方式访问这块内存。

本文统一按这样的前提讨论：编译单元是 GCC/Clang/MSVC 这类"一个 `.cpp` 一个目标文件"的常规模型；对象布局按 Itanium C++ ABI 与 MSVC 的常见实现来描述（虚表指针放在对象起始、继承基类子对象按声明顺序排列）；所有跨模块接口最终都收敛到 C ABI 结构体与不透明句柄。示例沿用资产插件的语境：`editor.cpp` 是宿主，`asset.cpp` 是插件，二者只共享一个公共头。

把"编译通过但运行时读错字段"这条链拆开，会依次经过四个环节：

1. **声明与定义怎么进目标文件**：预处理器、编译器、链接器、归档工具各管哪一段，同一个符号在两个源文件里各定义一次时谁先出声？
2. **头文件里到底该放什么**：为什么把 `#include <vector>` 写进公共头会拖垮所有人的增量构建，前置声明、PImpl 和 `extern template` 各自能省掉哪一层依赖？
3. **运行时的对象长什么样**：虚表指针在哪、为什么多继承下转型会改地址、基类析构函数不带 `virtual` 时 `delete` 会发生什么？
4. **资源由谁接管**：复制、移动、异常保证与 `swap` 提交之间是什么关系，为什么容器扩容时会挑复制而不是移动？

## C++构建与模块边界

先看构建过程本身：声明和定义分别怎样进入产物，动态加载以后调用双方又凭什么解释同一段字节。

### C++ 构建链

插件的 asset.cpp 和宿主的 editor.cpp 分别编译，二者通过公共头约定 CreateAsset。两份源文件分别经过预处理和编译。

从目标文件处分开看两条路径。直接链接时就要解析外部符号，归档进静态库的目标文件则留到使用该库时再链接。

```mermaid
flowchart LR
    Src["Source"] --> Pre["Preprocess"]
    Pre --> Comp["Compile"]
    Comp --> Obj["Object File"]
    Obj --> LinkStep["Link"] --> Out["Executable / Dynamic Library"]
    Obj --> Arch["Archive"] --> SLib["Static Library"] --> Consumer["后续消费方的 Link"]
```

*源文件分别编译为目标文件，链接器把需要的定义组合成可执行文件或动态库。*

预处理器展开 `#include`、宏和条件编译。编译器对每个翻译单元生成目标文件。链接器解析跨文件符号、库依赖和最终地址。静态库由归档工具汇集目标文件，符号解析留到消费它的最终链接。

若 editor.cpp 看不到参数类型，编译阶段就失败。声明可见而链接器找不到 CreateAsset 定义，会产生 Unresolved External。两个目标文件都提供同一强符号则可能产生 Multiple Definition。生成程序后找不到插件或导出入口，属于运行加载问题。入口存在但双方解释参数不同，则已经进入 ABI 不匹配，错误可能直到调用时才暴露。

排错应先按构建阶段定位故障环节，区分编译、链接、动态加载与 ABI 问题后再着手修改。

### 头文件与翻译单元

资产接口头同时被宿主和插件包含，通常保存声明、必要类型以及需要在调用侧实例化的内联与模板。实现放在`.cpp`，修改解码算法时仅需重编该翻译单元。公共头改变则使包含它的翻译单元重新构建。

公共头引入的文件会影响所有使用者的编译。缩小依赖范围可以从声明开始。

- 能前置声明时不引入完整定义。
- 私有实现可使用 PImpl 隔离依赖。
- 稳定公共接口与高频变化实现分开。
- 隐式实例化通常需要模板定义可见。对支持的具体类型显式实例化后，可以把相应定义放在 `.cpp`，并用 `extern template` 抑制调用侧的重复实例化。

包含保护/`#pragma once` 作用域限于单个翻译单元内的重复包含。跨翻译单元的单一定义规则（ODR）仍需依靠声明与定义分离来满足。

例如 a.cpp 与 b.cpp 都包含定义了普通全局变量的公共头，各自编译都能成功，链接时却可能产生重复定义。包含保护只在单个翻译单元内起作用，不能合并这两份定义。让头只声明`extern int counter`，并在一个.cpp 提供定义，才使两个调用方引用同一实体。C++17 的内联变量则遵循另一套允许多处定义的契约。

资产解码器的使用者只需知道接口。前置声明和显式实例化可以把实现所需的头文件留在实现文件里。

*用前置声明和显式实例化隔离实现依赖（C++ 片段）*

```cpp
// @title: 稳定公共头 | 前置声明 + PImpl + extern template 三层隔离
// asset_decoder.h 是稳定公共头，仅暴露前置声明与不透明实现指针
#pragma once
#include <cstddef>
#include <cstdint>
#include <memory>

extern int g_decoder_instance_count; // 仅声明，唯一定义位于 asset_decoder.cpp

template <typename PixelT>
class PixelConverter {
public:
    void convert(const PixelT* src, uint8_t* dst, std::size_t count);
};
extern template class PixelConverter<uint16_t>; // 抑制调用侧重复隐式实例化

class AssetDecoder {
public:
    AssetDecoder();
    ~AssetDecoder(); // 在 .cpp 中定义，确保 Impl 为完整类型
    int32_t decode(const uint8_t* bytes, std::size_t byte_len);
private:
    struct Impl;     // 隐藏内部 STL 容器与第三方解码器头依赖
    std::unique_ptr<Impl> impl_;
};
```

这里两处细节都容易写漏。`~AssetDecoder()` 必须声明在头里、定义在 `.cpp` 里，因为析构时 `std::unique_ptr<Impl>` 需要 `Impl` 的完整定义，而头文件里的 `Impl` 只是一个不完全类型。`extern template` 只抑制"隐式实例化"，若实现文件里也没有显式实例化，链接期照样会缺符号。

例如头文件声明了 `decode<T>`，实现文件只生成了 `decode<float>`。调用方若还用 `double`，能看到声明却找不到相应定义。可以在实现文件里为 `double` 增加显式实例化，或把通用定义放到调用方可见的位置。推导和重载选择见[[16_编程与数据结构/C++模板与转发|C++模板与转发]]。

### 静态与动态库

静态库在链接时把所需目标文件合入最终产物。部署简单，但多个程序可能各自包含一份，更新需要重新链接。

这里的资产处理器采用动态库，宿主按受控搜索路径加载插件及依赖，再解析导出入口。双方必须匹配调用约定和参数布局。创建对象后，还要保证它的析构函数所在模块一直加载到对象销毁。独立替换因此要求先排空旧模块的调用、对象与回调，[[16_编程与数据结构/插件关闭与卸载|插件关闭与卸载]]沿这条顺序关闭插件。

跨 DLL 分配、另一侧释放若使用不同堆/CRT，可能崩溃。边界常提供成对 `Create/Destroy`，由分配方负责释放。

### ABI 与 C接口

若直接让 CreateAsset 返回 std::string 或 C++对象，宿主就同时依赖插件的类布局、标准库实现和异常约定。这里用 C ABI 导出入口，整数规定宽度，字节缓冲配长度，对象以不透明句柄返回。接口头提供版本和结构大小，失败返回错误码。消息写入调用方缓冲，或由插件提供对应释放函数。宿主由此直接消费明确的接口字段，与插件内部对象布局解耦。

除非所有模块严格锁定同一工具链，跨边界接口统一采用 C ABI 结构体与不透明句柄传递数据，避免暴露 `std::string`、`std::vector` 或编译器私有对象。

| 构建与边界环节 | 决议时机与产物 | 典型故障现象 | 工程隔离与排查手段 |
|---|---|---|---|
| 头文件与翻译单元 | 编译期生成 `.obj` / `.o` | 类型未定义、包含链放大导致全量重编 | 前置声明、PImpl、`extern template` 显式实例化 |
| 静态库归档与链接 | 最终链接期合并符号 | Unresolved External、Multiple Definition | 严格分离声明与定义，单处提供强符号定义 |
| 动态库加载与解析 | 运行期按搜索路径加载 | 缺依赖 DLL、找不到导出符号、跨堆释放崩溃 | 受控搜索路径、成对 `Create/Destroy` 归属分配方 |
| C ABI 字节契约 | 运行期跨模块调用 | 参数解释错位、静默内存破坏或调用时崩溃 | 固定宽度整数、`struct_size` 与版本号校验、`sizeof`/`offsetof` 断言 |

## 类型布局与资源语义

接口字段的字节布局决定调用双方读到什么，对象的复制、移动和析构则决定资源由谁保留。两者共同约束插件内部实现怎样接到公共入口。

### C++ 类型与布局

插件内部仍可用 STL 容器、迭代器和算法保存资产。模板在编译期生成具体类型代码，实现细节限定在插件内部，对外保持稳定的公共接口。继承与虚函数支持运行时多态，但会引入对象布局、间接调用和 ABI 约束。数据导向热路径更常用显式数据与批处理。

结构体的填充字节由成员对齐要求决定，成员顺序会改变 `sizeof`。联合体让多个成员共享同一段存储，必须记录当前有效成员。现代 C++ 更适合用 `std::variant` 表达带标签联合。任何跨文件、网络、GPU 或插件边界的数据结构都必须显式固定宽度、对齐布局和版本号，以显式契约定义内存表示。

### C++ 对象模型与虚函数

资产插件内部可以用基类管理不同解码器。普通非虚成员函数不存放在每个对象内。对象主要保存非静态数据成员和编译器需要的隐藏信息。含虚函数的对象通常带一个虚表指针，指向该动态类型的虚函数表。通过基类指针或引用调用虚函数时，程序根据动态类型查表完成运行时分派。

把这条布局落到具体字节上：一个只含 `virtual` 函数和 `std::vector<uint8_t> scratch_` 的 `PngDecoder`，在 64 位常见实现下占 8 字节的虚表指针加 24 字节的 `vector`，共 32 字节；若它同时从两个带虚函数的基类继承，对象里会有两个虚表指针，且第二个基类子对象的地址相对对象起始有非零偏移，于是从 `ISecond*` 转回 `Derived*` 时编译器必须对 `this` 做一次加法修正。这就是为什么跨模块传递基类指针很危险：偏移修正规则属于 ABI 细节，各编译器虽大同小异，却不能在契约里靠猜。

C++ 标准规定了多态行为，虚表的具体内存布局属于各编译器自身实现。常见实现模型有助于估算调用成本，跨编译器模块边界仍需以显式 ABI 契约通信。

解码器的派生实现与虚调用边界需遵守四条核心约束。

- **签名与析构**　派生类用 `override` 让编译器核对重写签名，稳定终点用 `final` 限制扩展，纯虚函数 `=0` 要求具体解码器提供实现。宿主若通过普通基类指针 `delete` 解码器，基类必须提供虚析构，派生资源才能按正确类型释放。
- **构造与析构层级**　构造和析构期间，虚调用只到当前构造层级。基类构造函数不能调用虚函数来初始化尚未构造的派生缓冲。
- **对象切片防范**　解码器以指针或引用传递。把派生对象按值赋给基类会切掉派生部分，后续再调用已经无法恢复原解码器状态。
- **开销与选型**　虚调用的主要代价是一次间接调用，并可能限制内联，真正风险通常是对象分散、指针追逐和所有权不清。稳定扩展点适合接口多态，海量同构对象的热循环更适合连续数据与显式类型分组。

解码器接收只读字节和长度。通过基类引用调用时，派生类仍然保留自己的缓冲和解码逻辑。

*声明解码接口并分离构造和初始化（C++ 片段）*

```cpp
// @title: 解码器接口 | 虚析构 + 删除复制，阻断切片
#include <cstddef>
#include <cstdint>
#include <memory>
#include <vector>

class IAssetDecoder {
public:
    virtual ~IAssetDecoder() = default; // 基类指针 delete 时按动态类型析构派生资源
    virtual bool init(std::size_t reserve_bytes) = 0;
    virtual int32_t decode_block(const uint8_t* data, std::size_t len) = 0;
protected:
    IAssetDecoder() = default;
    IAssetDecoder(const IAssetDecoder&) = delete;            // 阻止按值复制引发对象切片
    IAssetDecoder& operator=(const IAssetDecoder&) = delete;
};
```

把复制构造删掉而不是留给编译器生成，是因为生成的复制构造只处理基类子对象；派生类那部分缓冲要么被静默丢弃，要么在复制后出现两份指针指向同一块内存。

基类定义初始化顺序，派生类在对象构造完成后才接收字节缓冲和长度。

*实现具体的图像解码器并约束虚函数覆盖（C++ 片段）*

```cpp
// @title: 派生解码器 | final 封死扩展，override 让签名错配编译期报错
class PngDecoder final : public IAssetDecoder {
public:
    bool init(std::size_t reserve_bytes) override {
        scratch_.resize(reserve_bytes);
        return !scratch_.empty();
    }
    int32_t decode_block(const uint8_t* data, std::size_t len) override {
        return (data && len > 0) ? 0 : -1;
    }
private:
    std::vector<uint8_t> scratch_;
};
```

### 复制、移动与异常安全

解码器获得文件和输出缓冲后，失败路径也必须释放它们。资源类型应优先遵守零法则（Rule of Zero），交由标准容器和智能指针管理资源，类型自身免于手写析构、复制和移动。直接持有资源的 C++ 类型，需要一起设计析构、复制构造、复制赋值、移动构造和移动赋值。这是五法则（Rule of Five）。优先用标准资源包装类型承担所有权，减少手写这些操作的需要。

移动操作按类型契约转移或重建资源。标准库类型的移后对象通常处于有效但未指定的状态，具体可执行哪些操作仍取决于操作前提。自定义资源类型也要明确移后状态与允许的操作。`std::move` 仅将表达式转换为右值引用。实际是否执行资源搬运，取决于目标类型是否实现了移动构造或移动赋值操作。

容器和工具代码常讨论三种**异常保证**。基本保证要求失败后没有资源泄漏且对象不变量成立，值可以变化。强保证要求因异常失败时状态不变。不抛异常保证要求异常不会离开函数。RAII、先构造临时结果再交换，以及不抛异常的移动能帮助实现更强保证。

例如赋值要同时更新缓冲与长度，先释放旧缓冲再分配新缓冲，分配失败就无法保持旧值。先用 RAII 临时对象分配并复制全部数据，成功后以不抛异常的交换提交，失败则临时对象释放自身，原对象保持不变。强保证依赖提交动作不失败。若交换还要分配，这条推理便不成立。

C++17 可以用静态断言检查跨模块结构的大小和字段偏移，单位为字节。

*在编译期核对跨模块头部的字段偏移（C++ 片段）*

```cpp
// @title: 布局断言 | 把偏移契约在编译期钉死
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <memory>
#include <utility>

struct alignas(4) AssetHeaderABI {
    uint8_t  format_tag;
    uint8_t  pad[3];          // 显式补齐 3 字节，固定后续字段偏移
    uint32_t payload_bytes;
};
static_assert(sizeof(AssetHeaderABI) == 8, "ABI header size mismatch");
static_assert(offsetof(AssetHeaderABI, payload_bytes) == 4, "offset mismatch");
```

`pad` 数组不能省。省掉它，编译器也会在 `payload_bytes` 前留出 3 字节填充，但那段填充是什么值、能不能被安全读写都不确定；显式写出来，两边就有一致的契约，且可以用 `memset` 整块清零。

确认头部布局后，还要处理字节缓冲的所有权。先准备副本再交换内容，可以在复制失败时保留原值。

*通过复制与交换实现缓冲区赋值（C++ 片段）*

```cpp
// @title: 复制并交换赋值 | 分配失败时原对象状态保持不变
class ByteBuffer {
public:
    ByteBuffer(const uint8_t* src, std::size_t n)
        : data_(n ? std::make_unique<uint8_t[]>(n) : nullptr), size_(n) {
        if (n) std::memcpy(data_.get(), src, n);
    }
    ByteBuffer& operator=(const ByteBuffer& rhs) {
        if (this == &rhs) return *this;
        ByteBuffer tmp(rhs.data_.get(), rhs.size_); // 分配失败时原对象状态保持不变
        swap(tmp);
        return *this;
    }
    void swap(ByteBuffer& other) noexcept {
        std::swap(data_, other.data_);
        std::swap(size_, other.size_);
    }
private:
    std::unique_ptr<uint8_t[]> data_;
    std::size_t size_ = 0;
};
```

设动态数组要把 A、B、C 搬到新存储，处理 B 时构造抛出异常。若先复制 A，清理新存储里的 A 后，原来的三项仍在。若先从 A 移走唯一文件句柄，旧 A 已经改变，销毁新 A 还可能顺带关闭句柄，恢复原状就难得多。

这解释了 `std::move_if_noexcept` 的选择。移动构造可能抛出且可以复制时，返回常量左值引用以便复制。移动有不抛出保证或类型无法复制时，返回右值引用。只有可能抛出的移动可用时，要核对具体容器操作对异常的保证。给会抛出的函数硬加 `noexcept`，异常逃出时会触发 `std::terminate`。

### 布局与边界字节

固定字段宽度仅约束单字段所占字节，结构体整体布局还受成员对齐与填充字节影响。例如 uint8_t 后接 uint32_t，在第二字段按 4 字节对齐的常见 ABI 下，中间会插入 3 字节填充。

调用双方对结构尺寸、字段偏移、对齐和调用约定使用同一契约，并在各自构建中检查 sizeof 与 offsetof。`extern "C"` 仅约束符号的语言链接规则，结构填充、字节序与指针有效性仍须由接口协议显式约定。文件和网络因此逐字段编码。

同进程插件才在已锁定的 ABI 下共享结构内存。

## Win32 与 COM 边界

### 窗口线程与清理顺序

插件 M 中的解码器 A 在界面线程 T 创建窗口并注册消息来源。Win32 GUI 程序从消息队列取出事件，经`TranslateMessage`和`DispatchMessage`送到窗口过程`WndProc`。`WPARAM`、`LPARAM`的含义由消息类型决定，平台层据此解码为稳定事件，宿主跳板再按模块代次决定能否交给 M。来源注册、已排队事件和正在执行的窗口过程分别持有状态，关闭时才能分别注销、取消和排空。

### 接口引用与释放

COM 用接口与二进制契约连接组件。对象通过`QueryInterface`查询接口，用`AddRef/Release`管理引用计数，接口以 GUID 标识。资产解码器持有的 COM 接口也属于关闭资源。智能指针只管理引用释放，还需遵守接口的 Apartment、线程模型与封送要求。STA 中的直接调用限定于所属线程。同一 MTA 允许多个线程按对象的同步契约直接调用。

COM 引用也按交接点计数。成功的`QueryInterface`给调用者一份需要 Release 的接口引用。借用指针只在原所有者保证寿命期间使用，要留到异步任务就取得独立引用。Release 降到零后对象可立即销毁，不能继续通过该指针查询状态。

线程先初始化所需 Apartment，释放自己持有的接口后再结束对应 COM 初始化。跨 Apartment 传递接口须按契约封送，由代理维护目标线程访问权限，直接复制裸指针仅复制地址值。

这个封装同时保存 COM 接口指针和所属线程，使引用转移和释放都能检查调用位置。

*保存 COM 接口指针和所属线程（C++ 片段）*

```cpp
// @title: STA 接口封装上半部 | 成员里带上创建时线程标识
#include <cassert>
#include <thread>
#include <utility>

struct IUnknownLite {
    virtual unsigned long AddRef() = 0;
    virtual unsigned long Release() = 0;
};

template <typename T>
class StaComPtr {
    T* ptr_ = nullptr;
    std::thread::id sta_tid_;
```

独立持有一份接口引用需要配对增加和释放引用计数。封装类借助线程标识检查调用位置。

*检查线程并管理 COM 引用的转移和释放（C++ 片段）*

```cpp
// @title: STA 接口封装下半部 | 移动转移所有权，释放前断言线程
public:
    explicit StaComPtr(T* ptr = nullptr)
        : ptr_(ptr), sta_tid_(std::this_thread::get_id()) {}
    StaComPtr(const StaComPtr& rhs) : ptr_(rhs.ptr_), sta_tid_(rhs.sta_tid_) {
        assert(std::this_thread::get_id() == sta_tid_);
        if (ptr_) ptr_->AddRef();
    }
    StaComPtr(StaComPtr&& rhs) noexcept
        : ptr_(std::exchange(rhs.ptr_, nullptr)), sta_tid_(rhs.sta_tid_) {}
    StaComPtr& operator=(const StaComPtr&) = delete;
    ~StaComPtr() { reset(); }
    void reset(T* next = nullptr) {
        if (ptr_) {
            assert(std::this_thread::get_id() == sta_tid_); // STA 释放须在所属线程执行
            ptr_->Release();
        }
        ptr_ = next;
    }
};
```

移动构造刻意不加线程断言：移动只是把指针和线程标识一起搬走，不触碰引用计数，回到所属线程再决定是释放还是继续持有都来得及。

## 运行条件

动态加载还应单独测试漏掉依赖库、接口版本不兼容和跨线程释放。窗口关闭次序见[[16_编程与数据结构/在指定线程释放资源|在指定线程释放资源]]。

## 相关主题

**试一试**　`PngDecoder` 加了 `final` 之后，如果插件侧只想替换其中一个虚函数，还能怎么扩展？

> [!question]- 展开看推理
> `final` 封的是"被继承"，不是"被实现"。要换行为，就把该函数再抽出一层接口，或者改为注入策略对象（如函数指针 + 上下文指针），让派生与替换分开。直接改公共头里的类定义则会让所有包含它的翻译单元重编，也破坏跨模块的 ABI 契约。

**按问题选读**　[[16_编程与数据结构/C++模板与转发|C++ 参数与构造]] · [[16_编程与数据结构/CSharp运行模型|C# 对象和回调]] · [[16_编程与数据结构/跨语言接口|跨语言传参和嵌入 Python]]　·　[[00_知识库说明/知识地图#语言与跨模块调用|专题自测]]

- [[16_编程与数据结构/插件接口与对象借用|插件接口与对象借用]]
- [[16_编程与数据结构/插件关闭与卸载|插件关闭与卸载]]
- [[16_编程与数据结构/在指定线程释放资源|在指定线程释放资源]]
- [[16_编程与数据结构/对象生命周期|对象生命周期]]

## 参考资料

- [Microsoft 引用计数规则](https://learn.microsoft.com/en-us/windows/win32/com/rules-for-managing-reference-counts)、[进程、线程与Apartment](https://learn.microsoft.com/en-us/windows/win32/com/processes--threads--and-apartments)　接口引用的获取释放与跨Apartment传递。

- [Microsoft单线程Apartment](https://learn.microsoft.com/en-us/windows/win32/com/single-threaded-apartments)、[DestroyWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-destroywindow)　所属线程、跨Apartment封送、消息循环及窗口销毁线程限制。协调者、步骤执行权和关闭通道是本文定义的宿主协议。

- [Microsoft异常安全](https://learn.microsoft.com/en-us/cpp/cpp/how-to-design-for-exception-safety?view=msvc-170)　The three exception guarantees，基本、强与不抛异常保证。
- [C++标准草案 temp.explicit](https://eel.is/c++draft/temp.explicit)　显式实例化声明与定义。

- [C++ Core Guidelines](https://isocpp.github.io/CppCoreGuidelines/CppCoreGuidelines)　I.26、C.35与R资源管理。
- [Microsoft Dynamic-Link Libraries](https://learn.microsoft.com/en-us/windows/win32/dlls/dynamic-link-libraries)　模块加载与导出边界。

- [Microsoft LIB Reference](https://learn.microsoft.com/en-us/cpp/build/reference/lib-reference?view=msvc-170)　LIB汇集COFF目标文件，与最终链接分别承担构建职责。
- [Unity ECS 内存分配器原理详解](https://zhuanlan.zhihu.com/p/378810090)　引擎侧对象布局与槽位管理的工程对照。
