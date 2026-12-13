# C++模板与转发

资产工具想提供一个通用包装，把构造参数交给不同资源类型。参数可能是需要借用的已有字符串，也可能是即将转移所有权的临时对象。模板负责为实际类型生成代码，转发负责保留调用者的值类别，两者必须一起理解。

## 推导与实例化

类模板描述一族类型，函数模板描述一族可调用实现。通常在使用处需要定义可见，编译器按类型实例化。约束和替换失败可以排除无效候选；不能仅从“它是模板”推断运行时有动态分派。

显式特化为完整的具体参数提供另一实现，类模板允许偏特化，函数模板不允许偏特化。函数通常用重载和约束表达特殊情况。选择之前先看实例化点、重载候选与定义可见性。

## 引用折叠与值类别

在函数模板中，由推导的类型参数形成的 `T&&` 可以是转发引用。左值传入时T推导为左值引用，引用折叠后参数仍是左值引用；右值传入时T为对象类型，参数为右值引用。显式固定类型、类模板自身参数形成的引用或const限定的形式不能都称为转发引用。

有名字的参数表达式是左值，即使它的类型是右值引用。因此直接调用 `consume(value)` 会丢掉原来的右值类别。`std::forward<T>(value)`按推导类型恢复类别，`std::move(value)`则主动转换为右值，两者目的不同。

下面是C++17完整数值类别样例的关键片段。输入左值和临时字符串，输出通过不同重载得到的1与2。完整可编译文件见正式样例。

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

## 迭代器能力与构造成本

算法通过迭代器访问容器，而不是硬编码容器布局。连续或随机访问迭代器可以做差和跳跃，双向只能逐步前后，单向或输入范围的能力更有限。`iterator_traits`提供关联类型，算法需按所要求的能力选择；对链表调用排序数组所需的跳跃关系不成立。

`emplace_back`在容器位置用参数构造，`push_back`加入已有对象或临时对象。传入一个已经构造的对象时，emplace也不自动免除移动。vector扩容还可能移动或复制旧元素，构造方式不能替代容量和引用失效规则，见 [[16_编程与数据结构/容器选择]]。

## 验证与证据

[C++样例](../examples/motion_matching/forwarding.cpp)使用断言测试左值、右值、const左值、具名右值表达式与两种尾部构造。2026-11-09以MSVC19.44、C++17编译并运行，6项断言通过。模板语义依据cppreference核读，标准库内部GCC2.9布局等历史材料只作为实现观察，不能推广为标准保证。

## 相关主题

- [[16_编程与数据结构/C++构建与对象模型]]
- [[16_编程与数据结构/容器选择]]
- [[16_编程与数据结构/对象生命周期]]

## 参考资料

- [std::forward](https://en.cppreference.com/w/cpp/utility/forward.html)、[Explicit specialization](https://en.cppreference.com/w/cpp/language/template_specialization.html)、[iterator_traits](https://en.cppreference.com/w/cpp/iterator/iterator_traits.html)，2026-11-09核读。
- Kenny-hoho，侯捷C++的STL、容器与C++11笔记，提供模板、迭代器与转发的补充线索；具体编译器实现另核。
