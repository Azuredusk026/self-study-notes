# CSharp运行模型

*[[00_知识库说明/知识地图#语言与跨模块调用|语言与跨模块调用专题]]　·　入门读 [[16_编程与数据结构/C++工程边界|C++ 工程边界]]*

在 Unity 或编辑器工具链里，C# 源代码到真正跑起来的对象中间隔着一整条流水线：编译成程序集与中间语言，由运行时 JIT 或提前编译成机器码，再由垃圾回收器管理对象的生死。这条流水线上有两类完全相反的故障让人焦头烂额——编辑器里用反射能查到的类型，打完包却被代码裁剪删掉了；反过来，场景里早就看不见的对象，因为挂了事件订阅而一直留在堆上不释放。两者都表现为"代码没错但行为不对"，只能靠理解运行时模型来定位。

下面的讨论统一约定：语义以 .NET 运行时（CLR）为准，Unity 侧差异单独标出；示例要求 .NET 7 及以上，Unity 的 Mono / IL2CPP 是否支持某个 API 要按目标构建实测。术语上把堆分配对象叫**托管对象**，把 `struct` 这类直接内联在栈或数组里的叫**值类型**。代码片段围绕一个具体场景：配置表里三种处理器，最后一种靠字符串反射创建。

沿着"类型在哪儿被找到、对象在哪儿被分配、资源在哪儿被释放"这条线，全文要解决四个具体问题：

1. **反射可达的代码为什么会被裁掉**：构建期靠哪些保留规则决定类型的留存，AOT 对环境又加了哪些额外限制？
2. **`struct` 为什么改不动**：从列表里取出来的那份值是副本，赋值后原元素为什么没变，什么时候必须用 `ref`？
3. **装箱和 GC 压力从哪儿来**：隐式装箱藏在哪些调用路径里，热循环里的分配怎样把 GC 尖峰抬起来？
4. **明确要释放的资源怎么才释放得掉**：`IDisposable` 与终结器的分工，`async` 状态机在等待期间持有什么，流的所有权该覆盖到哪一刻？

## 编译与程序集

### C# 的运行模型

C# 编译为 .NET 程序集与中间语言，随后由运行时 JIT 或 AOT 成本机代码。具体路径取决于平台和引擎。

Unity 中需要区分 Mono、IL2CPP 和平台 AOT。

- 编辑器/部分平台可使用 JIT。
- IL2CPP 把 IL 转换为 C++ 再编译。
- AOT 对运行时泛型实例、反射和动态代码生成有额外限制。
- 托管代码剥离可能删除只通过反射访问的类型。

编辑器环境下运行成功的反射与动态加载代码，在目标平台 AOT 构建中可能因泛型实例缺失或代码剥离而失效，必须通过链接器保留配置、显式引用与设备构建测试验证。

反射可达与代码剥离是构建问题。测试时为只经反射创建的类型写保留配置或显式注册，并在实际 AOT 构建里验证构造、泛型与调用路径，以目标构建产物为准确认类型留存。

假设配置表里有三种处理器，只有最后一种靠字符串反射创建。在目标平台逐项查找类型，再分别构造对象并调用实际使用的泛型方法。类型查找失败时先看程序集和裁剪设置。若能找到类型却无法调用某个泛型组合，再看提前编译（AOT）是否生成了对应代码。

### 程序集与模块边界

Unity 程序集定义（Assembly Definition）固定一组源码的编译与依赖边界。若运行时程序集引用编辑器类型，目标平台没有对应编辑器环境，打包就会失败。把适配器放进仅编辑器编译的程序集，再让运行时只依赖稳定接口，才能消除这条不合法依赖。测试程序集按需引用领域核心，UI 层的修改仅触发上层程序集重编译，核心源码保持增量复用。

目录拆分仅改变物理文件组织，程序集依赖由 asmdef 引用图决定。程序集之间形成环时，先识别共同接口或职责归属，再调整引用关系。将源码重新合并到同一程序集仅消除了显式环报错，模块改动仍会互相牵连。

## 值、引用与可达关系

### 赋值时复制的数据

`class` 是引用类型，变量保存对象引用。`struct` 是值类型，赋值和传参可能复制。

大结构体频繁复制会产生 CPU 成本。可变结构体也容易出现"修改了副本"的错误。小型、不可变、表达单值的数据更适合结构体。

### 装箱与拆箱的类型检查

**装箱**会把值类型包装为托管对象，例如通过非泛型接口或 `object` 使用。热循环中的装箱会产生分配和 GC 压力。

拆箱要求对象实际装箱的值类型与目标类型匹配。它先检查类型，再从包装对象中取出值。不能把装箱的 `int` 直接拆成 `long`。泛型集合和泛型接口让值类型使用专门实例，通常可以避免装箱。

值类型作为接口调用、传给 `object`、使用非泛型集合或某些格式化路径时可能发生隐式装箱。判断隐式装箱需结合 IL、性能分析器分配记录或生成代码核实。

把可变 struct 从列表索引器取出时得到一个值。修改这个局部副本仅影响副本本身，需显式赋回列表，或选择提供引用语义的访问接口。设列表中第 0 项结构体的生命值为 10，`var copy = list[0]`后执行`copy.hp = 0`，列表仍为 10。

执行`list[0] = copy`才变成 0。反之列表存类实例时，两变量指向同一实例，修改字段可见于另一引用。判断错误先画出两份值还是两个指向同一对象的引用。装箱则把值复制进一个独立托管对象，随后修改原值仅作用于原变量，已装箱副本保持旧值。

检查这两类错误时先追踪"哪一份数据被写入"，再讨论分配成本。

再让结构体里同时保存生命值和一个 `List<int>`。初值为 10，列表只含数字 1。把结构体复制到局部变量后，把局部生命值改为 0，再向局部变量的列表添加 2。回看原结构体，生命值仍为 10，列表却有两项。

```text
// @title: 浅复制结构体 | 值字段各自独立，引用字段仍指向同一堆对象
原结构体    hp 10    items ─┐
局部副本    hp  0    items ─┴─→ 同一个列表 [1, 2]
```

复制时，引用字段里保存的引用也被复制。若改为给副本的 `items` 赋一个新列表，原来的引用就不会跟着变。制作可回滚的快照时，要逐层检查其中可变的引用对象是否仍被共享。

### 委托与订阅关系

委托是类型安全的函数引用，可以组合多个调用目标。事件在委托外增加发布边界，订阅方只能订阅和取消，只有声明事件的类型能够触发。长生命周期发布者持有短生命周期订阅者时，未取消订阅会让对象保持可达。

### 泛型、延迟枚举与相等性

C# 泛型在编译和运行时保留类型信息，能提供类型安全，并减少值类型通过 `object` 传递产生的装箱。约束用于声明类型参数必须提供的能力，例如接口、引用类型、值类型或无参构造。

设查询 q 从列表筛选 hp>0，但尚未枚举。创建 q 后把某个生命值由 10 改为 0，第一次枚举看到的是改后的数据，重新枚举还会再次执行条件。调用 ToList 会在当前时刻生成结果列表快照。元素为类引用时，快照仅复制引用数组（浅复制），元素仍指向原有堆对象。

LINQ 提高表达力，但许多操作使用延迟执行、迭代器、委托和闭包。重复枚举会重复计算，捕获变量可能分配闭包对象，`ToList` 会立即分配结果。编辑器与离线工具可以优先可读性，实时热路径需要用性能分析器核对。

引用类型默认按引用身份比较，`string` 和实现了值相等的类型除外。自定义键若重写 `Equals`，必须提供一致的 `GetHashCode`。参与哈希的字段在放入 Dictionary 后不应变化。

同一个槽位可以先后装入不同资产。把 `Slot` 和 `Generation` 一起用于相等比较和哈希，才能在字典里区分它们。

*按对象标识和代次定义相等性与哈希（C# 片段）*

```csharp
// @title: 值类型复合键 | Slot + Gen 双字段定义相等性与哈希
using System;
using System.Collections.Generic;

public readonly struct AssetKey : IEquatable<AssetKey>
{
    public readonly int Slot;
    public readonly int Gen;

    public AssetKey(int slot, int gen) => (Slot, Gen) = (slot, gen);
    public bool Equals(AssetKey other) => Slot == other.Slot && Gen == other.Gen;
    public override bool Equals(object? obj) => obj is AssetKey k && Equals(k);
    public override int GetHashCode() => HashCode.Combine(Slot, Gen);
}
```

注意 `Equals(object? obj)` 这一行：它让 `AssetKey` 在多态比较或放进非泛型集合时也能正确工作，代价是那条路径会装箱。热路径里应优先使用 `EqualityComparer<AssetKey>.Default` 或 `IEquatable<AssetKey>` 的泛型比较，避免走到这个 `object` 重载。

判断两个标识是否相同后，还要区分取出结构体副本和直接引用数组元素这两种更新方式。

*通过数组元素引用更新结构体字段（C# 片段）*

```csharp
// @title: ref 局部引用数组槽位 | 写入直接落回原存储，不产生副本
public struct UnitStats { public int Hp; }

public static class ValueSemanticsDemo
{
    public static void ApplyDamageByRef(UnitStats[] units, int index, int damage)
    {
        ref UnitStats target = ref units[index]; // 直接引用数组槽位，写入落回原存储
        target.Hp = Math.Max(0, target.Hp - damage);
    }

    public static bool TryLookup<TKey, TVal>(Dictionary<TKey, TVal> map, TKey key, out TVal? val)
        where TKey : struct, IEquatable<TKey> => map.TryGetValue(key, out val);
}
```

`ref UnitStats target = ref units[index];` 里第一个 `ref` 声明这个局部是引用，第二个 `ref` 说明右侧取的是"槽位"而不是"值"。`List<T>` 的索引器是方法，返回的是值，所以对 `List<T>` 得用 `CollectionsMarshal.AsSpan` 拿到 `Span<T>` 再取 `ref`——这也是为什么后文会提到 `Span<T>` 在热路径上的价值。

| 语义与机制 | 读写与共享行为 | 分配与 GC 影响 | 典型风险与排查方式 |
|---|---|---|---|
| `struct` 值类型 | 赋值、传参、列表索引取值均生成副本 | 局部与数组内联存储。大结构体复制耗时 | 修改 `list[0]` 副本未回写原列表。用不可变小结构体或引用访问接口 |
| `class` 引用类型 | 多变量指向同一堆实例，字段修改互相可见 | 托管堆分配，靠可达性追踪回收 | 委托/事件未取消订阅导致短命对象滞留。查引用根链 |
| 装箱（转 `object`/非泛型接口） | 把值复制到独立托管对象，后续修改原值互不影响 | 触发堆分配并抬高 GC 压力 | 热循环隐式装箱、拆箱类型不匹配。核查 IL 与分配分析器 |
| LINQ 延迟查询 vs `ToList()` | 延迟查询在每次枚举时重算。`ToList()` 生成浅复制快照 | 迭代器与闭包可能分配托管对象 | 重复枚举产生多次遍历与堆分配。热路径以性能分析器实测核对 |
| `IDisposable` vs 终结器 | `using` 在作用域退出时确定性释放。终结器由运行时调度 | 终结器推迟对象回收并增加 GC 队列负担 | 原生句柄延迟释放或泄漏。优先 `SafeHandle` 与 `using var` |

## 异步状态与继续执行

### 等待与恢复位置

`async`/`await` 将异步方法的续体逻辑编译为状态机，由当前调度上下文推进状态流转。IO 等待期间挂起并归还线程，CPU 密集型计算则需通过线程池或专用任务显式调度。`Task` 表示未来结果，异常会保存在 Task 中，调用方应 `await` 或显式观察。

以读取配置为例，方法先打开流，调用异步读取。若读取尚未完成，编译后的状态机保存流、缓冲与恢复位置，把未完成 Task 返回给调用方。读取完成以后，继续执行部分取得实际结果，验证字节，再返回配置。调用方通过 `await` 等待该 Task 的完成结果，续体所在线程由同步上下文与调度器决定。

在读取操作完成的分支处，观察方法会直接继续还是先把任务交回调用者。两条路径最终都要释放流。

```mermaid
flowchart TD
    Start["开始，打开流并发起异步读取"] --> Check{"读取是否已完成？"}
    Check -->|"未完成"| Suspend["保存局部状态与恢复位置"]
    Suspend --> ReturnTask["返回未完成 Task"]
    ReturnTask -->|"IO 完成触发回调"| Resume["恢复状态机执行"]
    Check -->|"已完成 (同步快路径)"| Resume
    Resume --> Result["取得结果或异常并验证数据"]
    Result --> Finally["finally 路径释放流"]
    Finally --> Done["Task 进入完成或失败终态"]
```

*异步读取在等待期间保存局部状态，恢复后处理结果并在退出作用域时释放流。*

上图描述异步执行语义，具体状态机字段布局由编译器生成。当 `await` 遇到已完成的操作时，状态机沿同步快路径直接继续执行。续体的调度落点受 await 对象和同步上下文约定控制，目标线程需依据实际上下文规则确认。CPU 密集循环若在首次 `await` 之前执行，调用线程仍会被它阻塞。

### 流的所有权与取消

如果调用者没有等待 Task 就销毁流，后台读取可能仍借用这个句柄。如果用同步 Wait 阻塞一个需要处理继续执行的单线程上下文，又可能让完成路径无法运行。把资源作用域覆盖整个异步读取，并让调用链观察完成和异常，才能同时解释这两类故障。取消仍是请求，其终态与借用寿命见 [[16_编程与数据结构/文件IO|文件IO]]。

读取配置文件时，调用方传入路径、最大字节数和取消令牌。把流放在异步作用域中，保证退出时释放句柄。

*打开异步流并准备分块读取缓冲区（C# 片段）*

```csharp
// @title: 异步流与分块缓冲 | await using 把释放时机绑到方法退出
using System;
using System.IO;
using System.Threading;
using System.Threading.Tasks;

public static class AsyncConfigReader
{
    public static async Task<byte[]> ReadBoundedAsync(string path, int maxBytes, CancellationToken ct)
    {
        await using var stream = new FileStream(
            path, FileMode.Open, FileAccess.Read, FileShare.Read,
            bufferSize: 4096, useAsync: true);
        using var output = new MemoryStream();
        byte[] chunk = new byte[4096];
```

这里 `useAsync: true` 让读取真正走操作系统的异步路径，否则 `ReadAsync` 只会在同步 IO 外面套一层 Task。`await using` 与普通 `using` 的区别在于它调的是 `DisposeAsync`，状态机需要在挂起前后都保证释放能被执行。

每次读取都以实际返回的字节数为准。流的所有权要覆盖整个等待过程，直到读完、取消或超出长度上限。

*按字节上限累计读取结果并响应取消（C# 片段）*

```csharp
// @title: 有界读取循环 | 每次以实际返回字节数为准，超限直接抛
        while (true)
        {
            int read = await stream.ReadAsync(chunk.AsMemory(), ct).ConfigureAwait(false);
            if (read == 0) break;
            if (output.Length + read > maxBytes)
                throw new InvalidDataException($"Config exceeds {maxBytes} bytes.");
            output.Write(chunk, 0, read);
        }
        return output.ToArray();
    }
}
```

`ConfigureAwait(false)` 表示这次等待不需要回到原来的同步上下文，续体可以落在任意线程池线程上——对配置读取这种不碰 UI 的流程，它减少了一次上下文切换，也避免了在单线程上下文里被阻塞的风险。

## 读取与确定性释放

`IDisposable` 用于确定性释放文件句柄、原生缓冲、锁等非托管资源。`using`/`using var` 会在作用域结束时调用 `Dispose`。终结器的执行时间由运行时决定，等待终结还会增加 GC 成本。安全封装原生句柄时优先使用 `SafeHandle`。

C#机制片段使用 IDisposable 宿主，读取失败或正常退出都由 using 释放流。

*读取指定长度的数据并释放文件（C# 片段）*

```csharp
// @title: 固定长度读取 | using 保证异常路径也释放流
// 输入路径指向可读的普通文件。
// 示例要求读取期间文件内容稳定。
// 作用域结束时释放流。
using var stream = File.OpenRead(path);
// 长度按字节计。
// 转换越界会抛出异常。
var bytes = new byte[checked((int)stream.Length)];
// 读取从流起点开始。
// 提前到达末尾时报告错误。
stream.ReadExactly(bytes);
```

上面的读取片段面向.NET7 及以上提供的 `Stream.ReadExactly`，不能假定所有 Unity 运行时都支持。`checked`阻止长度转换溢出，但仍要先限制业务允许的最大文件大小。文件长度读出后若文件被截断，ReadExactly 会因未读满抛出异常，using 仍负责释放流。大文件使用固定大小缓冲分块读，避免一次分配整个长度。

## 验证方法

比较 IL 与性能分析器分配，测试 struct 副本、装箱、订阅释放和异常路径。Unity 接入同时检查 Mono/IL2CPP 与目标 AOT，尚未执行实际引擎运行。

读取示例使用 .NET 7 或更新版本。Unity 的裁剪与 AOT 行为还需用目标平台构建测试。

## 相关主题

**试一试**　把本地变量设为空，托管对象和它持有的文件句柄是否马上释放？

> [!question]- 展开看推理
> 其他引用仍能让对象存活，回收时刻也无法据此确定。需要按时关闭的资源应显式释放。

**试一试**　为什么 `ref UnitStats target = ref units[index]` 能改到原元素，而 `List<UnitStats>` 的索引器不行？

> [!question]- 展开看推理
> 数组索引是语言内建的槽位访问，`ref` 能直接指向那块存储；`List<T>` 的索引器是一个返回 `T` 的方法，返回的是副本，方法调用不可能成为可赋值的引用。要引用语义，就用 `CollectionsMarshal.AsSpan` 拿到 `Span<T>` 再取 `ref`，或者自己暴露 `ref T At(int)`。

[[00_知识库说明/知识地图#语言与跨模块调用|返回专题，选择其他读法]]

- [[16_编程与数据结构/对象生命周期|对象生命周期]]
- [[23_引擎运行系统/Unity对象生命周期|Unity对象生命周期]]
- [[16_编程与数据结构/C++工程边界|C++工程边界]]
- [[16_编程与数据结构/Python宿主集成|Python宿主集成]]
- [[16_编程与数据结构/跨语言接口|跨语言接口]]

## 参考资料

- [Microsoft异步编程场景](https://learn.microsoft.com/en-us/dotnet/csharp/asynchronous-programming/async-scenarios)　状态机、Task、IO与CPU工作区别。
- [Microsoft Boxing and Unboxing](https://learn.microsoft.com/en-us/dotnet/csharp/programming-guide/types/boxing-and-unboxing)　装箱复制与拆箱类型。
- [Microsoft Stream.ReadExactly](https://learn.microsoft.com/en-us/dotnet/api/system.io.stream.readexactly)　完整读取与EndOfStreamException。目标运行时需核对API可用性。
- [Unity ECS 内存分配器原理详解](https://zhuanlan.zhihu.com/p/378810090)　托管与原生内存边界上的分配器设计对照。
