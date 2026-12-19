# C++模板与转发

*[[00_知识库说明/知识地图#语言与跨模块调用|语言与跨模块调用专题]]　·　入门读 [[16_编程与数据结构/C++工程边界|C++ 工程边界]]*

容器、工厂函数和日志包装器都要接收许多类型的参数。模板让编译器根据调用点生成具体实现，转发则让内层函数知道调用者交来的是要继续使用的对象，还是可以移动的临时量。

一个字符串左值和一个临时字符串经过同一层包装，直接把具名参数传下去，两次都会选中左值重载。用推导出的类型转发，第二次才能调用右值重载。

```mermaid
flowchart TD
    A["已有字符串"] --> B["推导为左值引用类型"]
    C["临时字符串"] --> D["推导为字符串类型"]
    B --> E["按推导类型转发"]
    D --> E
    E -->|"左值"| F["常量引用重载返回 1"]
    E -->|"右值"| G["右值引用重载返回 2"]
```

## 推导与实例化

类模板描述一族类型，函数模板描述一族可调用实现。通常在使用处需要定义可见，编译器按类型实例化。约束和替换失败可以排除无效候选。不能仅从“它是模板”推断运行时有动态分派。

显式特化为完整的具体参数提供另一实现，类模板允许偏特化，函数模板不允许偏特化。函数通常用重载和约束表达特殊情况。选择之前先看实例化点、重载候选与定义可见性。

## 引用折叠与值类别

### 推导转发引用

在函数模板中，由推导的类型参数形成的 `T&&` 可以是**转发引用**。左值传入时 T 推导为左值引用，引用折叠后参数仍是左值引用。右值传入时 T 为对象类型，参数为右值引用。显式固定类型、类模板自身参数形成的引用或 const 限定的形式不能都称为转发引用。

| 调用时的实参 | 推导出的 `T` | 折叠后的 `T&&` | `std::forward<T>` 的结果 |
|---|---|---|---|
| `std::string s` 中的 `s` | `std::string&` | `std::string&` | 左值 |
| `const std::string s` 中的 `s` | `const std::string&` | `const std::string&` | 常量左值 |
| `std::string{}` | `std::string` | `std::string&&` | 将亡值 |

若先写 `auto&& ref = std::string{}`，再把 `ref` 交给包装函数，表达式 `ref` 有名字，按第一行推导。

### 按调用者的值类别选择重载

有名字的参数表达式是左值，即使它的类型是右值引用。因此直接调用 `consume(value)` 会丢掉原来的右值类别。`std::forward<T>(value)`按推导类型恢复类别，`std::move(value)`则主动转换为右值，两者目的不同。

下面选取 C++17 值类别样例中的两个重载。输入左值和临时字符串，输出通过不同重载得到的 1 与 2。完整可编译文件见正式样例。

*用两个重载验证转发前后的值类别（C++ 片段）*

```cpp
int Category(const std::string&) { return 1; }
int Category(std::string&&) { return 2; }

template<class Value>
int ForwardCategory(Value&& value)
{
    return Category(std::forward<Value>(value));
}

std::string existing = "asset";
assert(ForwardCategory(existing) == 1);
assert(ForwardCategory(std::string("asset")) == 2);
```

转发不会延长临时对象寿命。包装若把引用存入延迟任务，函数返回后临时对象可能已经销毁。同步消费可以转发，异步持有需要按所有权复制、移动或受控借用。

把[样例](../examples/motion_matching/forwarding.cpp)中的 `named` 分两次传给 `ForwardCategory`。虽然声明是 `std::string&&`，表达式 `named` 本身是左值。第一次模板参数推导为 `std::string&`，折叠后形参仍是左值引用，转发给返回 1 的重载。第二次传 `std::move(named)`，模板参数才是 `std::string`，转发给返回 2 的重载。

再把 `constant` 转成右值。它仍带 `const`，无法绑定到可修改的 `std::string&&`，会选返回 1 的重载。这些重载只返回整数，整个过程没有搬走字符串内容。要判断是否真的发生资源转移，还得看被调函数内部如何使用参数。

## 迭代器能力与构造成本

### 按访问能力选择算法

算法通过迭代器访问容器，依赖迭代器声明的访问能力。连续或随机访问迭代器可以做差和跳跃，双向只能逐步前后，单向或输入范围的能力更有限。`iterator_traits`提供关联类型，算法需按所要求的能力选择。对链表调用排序数组所需的跳跃关系不成立。

### 容器尾部构造与扩容

`emplace_back`在容器位置用参数构造，`push_back`加入已有对象或临时对象。传入一个已经构造的对象时，emplace 也不自动免除移动。vector 扩容还可能移动或复制旧元素，构造方式不能替代容量和引用失效规则，见 [[16_编程与数据结构/容器选择|容器选择]]。

## 验证左值与右值选择的重载

[C++样例](../examples/motion_matching/forwarding.cpp)使用断言测试左值、右值、const左值、具名右值表达式与两种尾部构造。2026-11-09以MSVC19.44、C++17编译并运行，6项断言通过。

## 相关主题

**试一试**　声明成右值引用的参数在函数里直接按名字传出，会选择哪个重载？

> [!question]- 展开看推理
> 具名变量作为表达式是左值。转发引用需要结合推导出的类型使用 std::forward，才能保留调用者传入的值类别。

[[00_知识库说明/知识地图#语言与跨模块调用|返回专题，选择其他读法]]

- [[16_编程与数据结构/C++构建与对象模型|C++构建与对象模型]]
- [[16_编程与数据结构/容器选择|容器选择]]
- [[16_编程与数据结构/对象生命周期|对象生命周期]]

## 参考资料

- [std::forward](https://en.cppreference.com/w/cpp/utility/forward.html)、[Explicit specialization](https://en.cppreference.com/w/cpp/language/template_specialization.html)、[iterator_traits](https://en.cppreference.com/w/cpp/iterator/iterator_traits.html)。
- Kenny-hoho，侯捷 C++的 STL、容器与 C++11 笔记，提供模板、迭代器与转发的补充线索。具体编译器实现另核。
