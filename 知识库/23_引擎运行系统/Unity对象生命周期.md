# Unity对象生命周期

*[[00_知识库说明/知识地图#场景对象与组件|场景对象与组件专题]]　·　入门读 [[23_引擎运行系统/引擎世界与对象模型|引擎世界与对象模型]]*

销毁 Unity 对象后，脚本仍可能留着它的 C# 包装对象。判断原生对象能否继续使用时，要区分 Unity 的空值比较和**托管引用**检查。这一点在真实项目里能坑掉整个下午：Inspector 里对象已经标成 `Missing`、`GetComponent` 也取不到东西，脚本里那句 `if (go != null)` 却仍然为真，代码继续往下跑，然后在访问属性时抛异常——而且往往在帧末、在回调里，堆栈和"谁销毁了它"完全脱节。

约定：全文按 Unity 6000.0 的 `Object.operator ==` 与 `Object.Destroy` 说明；`wrapper` 指 C# 侧的托管包装对象，原生对象指它背后的引擎实例。凡说"空值检查"，默认指 Unity 重载的 `== null`，而非 `ReferenceEquals` 或 `?.`。对象池里用"借出代数" `_generation` 区分同一实例的两次借用。

假设 2 个变量指向同一个游戏对象，脚本通过其中 1 个变量调用 `Destroy`。等引擎完成销毁，2 个变量都失去了可用的原生对象。
在没有重新赋值的情况下，这 2 个变量仍引用同一个托管包装对象。此时 Unity 的 `== null` 返回真，`ReferenceEquals` 与空引用比较却返回假。

顺着"创建 → 使用 → 销毁 → 复用"这条链往下走，会依次遇到五个具体问题：

1. **一次 `Instantiate` 到底贵在哪**：八个环节里哪些该单独计时？GPU 上传算不算在内？
2. **`Destroy` 之后对象还"活"了多久**：为什么同帧的 Update 里检查它依然是有效的？
3. **销毁后的双标准空值**：`wrapper == null` 为真，`ReferenceEquals` 却为假，代码该用哪一个？
4. **对象被池子借了又还、还了又借**：原生对象一直有效，空值检查全通过，怎么识别"这是上一轮借出的回调"？
5. **批量销毁造成的帧末峰值**：能不能把销毁分摊到多帧，同时保证资源句柄一起归还？

## 版本与对象身份

以下按 Unity 6000.0 的 `Object.operator ==` 和 `Object.Destroy` 说明创建、销毁与复用。判断一次异步回调能否生效时，除了检查原生对象是否存活，还要确认它仍是发起请求时借出的那一次实例。

### Unity Object的两层身份

`GameObject`、`Component`、`Texture`、`Mesh` 等 UnityEngine.Object 通常有托管包装对象和引擎原生对象。C# 引用释放只影响托管对象可达性，原生资源的释放还由引擎对象与资源所有权决定。

Unity 特殊的 Null 比较会检查原生对象是否已被销毁。对象看似 `== null` 时托管包装对象仍可能存在，普通 C# `ReferenceEquals` 语义不同。

## Instantiate 的成本

身份搞清楚后，先看第一个环节：创建。设一个Prefab包含根节点、两个子节点、Renderer与用户脚本。实例化时，先要复制这组对象及序列化字段，让副本的层级和内部引用指向副本。随后对象进入相应子系统，启用回调又可能执行用户逻辑。排查一次创建的开销时，可以分开计时。

1. 托管包装对象与脚本对象分配。
2. 原生GameObject、Transform、Component 分配。
3. Prefab与序列化字段复制与引用解析。
4. 变换层级注册。
5. Renderer、Physics、Animation、Audio 等子系统注册。
6. `Awake`、`OnEnable` 等生命周期回调。
7. 脚本在回调中继续分配、查找和加载。
8. 后续渲染/物理结构更新。

Instantiate 的主要耗时集中在原生对象创建、Component 与子层级构建、子系统注册及生命周期回调，复杂 Prefab 的这些开销往往远高于单次 C# 托管对象分配。

GPU资源是否在此刻创建或上传取决于资产与引擎状态，需结合具体资产引用情况判断，每次 Instantiate 的实际上传开销因场景而异。

## Destroy 的成本

### 请求销毁与实际销毁

创建有成本，销毁同样有。Unity 的 `Destroy` 安排对象销毁。Unity 6000.0文档规定，实际销毁在当前Update循环结束以后、渲染以前发生。带延时参数时还要等待指定时间。排查销毁开销时，可以分别观察以下操作。

- `OnDisable`/`OnDestroy`。
- 层级关系和子系统注销。
- 原生资源引用变化。
- 托管包装对象随后由GC回收。
- 批量销毁造成帧末峰值。

`DestroyImmediate` 主要用于受控编辑器场景，运行时或遍历集合期间调用可能破坏状态。

### 按帧安排销毁与句柄释放

`Destroy` 本身要等帧末，批量调用就会把开销堆在同一处。原生资产是否卸载还取决于其他引用、AssetBundle/Addressables Handle 和资源管理策略。

以下 C# 机制片段展示按每帧配额分摊 `Object.Destroy` 并成对释放资源句柄的退场队列。输入 `maxPerFrame` 为单帧销毁上限，`releaseHandle` 负责归还关联资产句柄。

*把待销毁对象和句柄释放操作一起入队（C# 片段）*

```csharp
// @title: 退场队列条目 | 销毁目标与句柄归还操作绑成一条记录
public sealed class BudgetedDestroyQueue
{
    private readonly struct PendingItem
    {
        public readonly UnityEngine.Object Target;
        public readonly System.Action ReleaseHandle;
        public PendingItem(UnityEngine.Object t, System.Action release) { Target = t; ReleaseHandle = release; }
    }

    private readonly System.Collections.Generic.Queue<PendingItem> _queue = new();

    public void Enqueue(UnityEngine.Object target, System.Action releaseHandle)
    {
        if (target != null || releaseHandle != null)
            _queue.Enqueue(new PendingItem(target, releaseHandle));
    }
```

每条记录都携带资源归还操作。主循环传入本帧预算，队列只处理配额内的记录，剩余对象留待后续帧处理。

*按帧预算请求销毁并归还资源句柄（C# 片段）*

```csharp
    public int FlushBudget(int maxPerFrame)
    {
        int processed = 0;
        while (processed < maxPerFrame && _queue.Count > 0)
        {
            PendingItem item = _queue.Dequeue();
            if (item.Target != null) UnityEngine.Object.Destroy(item.Target);
            item.ReleaseHandle?.Invoke();
            processed++;
        }
        return processed;
    }
}
```

从激活状态分别沿停用和销毁两条路径观察。对象池保留原生对象，销毁路径则把原生释放和托管回收分成两个时刻。

```mermaid
flowchart TD
    A["Instantiate 创建\n分配托管包装与原生对象\n复制序列化字段并注册层级与子系统"] --> B["激活运行\n触发 Awake / OnEnable"]
    B -->|"对象池停用 / 禁用"| C["停用驻留\n托管包装与原生对象均存活\n复用时递增借出代数校验异步回调"]
    C -->|"重新借出激活"| B
    B -->|"调用 Object.Destroy"| D["标记待销毁\n等待当前 Update 结束且渲染之前"]
    D --> E["原生对象销毁\n触发 OnDisable / OnDestroy 并注销子系统\nwrapper == null 为 true\nReferenceEquals 仍为 false"]
    E -->|"C# 托管引用断开"| F["CLR GC 回收\n释放托管包装对象"]
```

*停用的实例可以再次激活，销毁后的包装对象要等托管引用断开后才可被垃圾回收。*

## 销毁后的有效性检查

### 核对原生对象和托管引用

图里"两个时刻"的分界，就是下面这个最小实验。把这个协程放在持续存活的 `MonoBehaviour` 中。协程调用 `Destroy` 销毁测试对象，下一帧再用 Unity 的相等运算符和 C# 的引用比较检查同一个变量。

*在下一帧核对 Unity 对象的两种空值判断（C# 片段）*

```csharp
// @title: 双标准空值探针 | 同一变量在 Unity == 与 ReferenceEquals 下结论相反
// 保留托管引用，跨帧观察原生对象销毁。
System.Collections.IEnumerator ProbeLifetime()
{
    var target = new UnityEngine.GameObject("LifetimeProbe");
    UnityEngine.Object wrapper = target;
    UnityEngine.Object.Destroy(target);
    yield return null;
    UnityEngine.Debug.Log(wrapper == null);                    // 预期true
    UnityEngine.Debug.Log(object.ReferenceEquals(wrapper, null)); // 预期false
}
```

协程保留包装引用，所以CLR仍能观察到它。Unity重载的比较还检查底层原生对象，因而判为无效。`?.`和`??`仅按C#托管引用空值语义求值，判断Unity对象有效性须使用Unity重载的空值比较。访问引擎属性以前显式判断Unity对象，可避免拿着尚存的包装引用调用已销毁对象。

### 复用实例与异步回调

空值检查能挡住"已销毁"，却挡不住"还活着但不是它"。头像控件第一次借给玩家甲，归还后又借给玩家乙。甲的图片此时才下载完，控件的原生对象仍然有效，空值检查自然会通过。若在借出和归还时都更新代次，回调就能凭借出时记录的代次识别过期结果，释放图片句柄并保留乙的界面。

对象停用后，托管包装与原生对象均保持存活，仅暂停激活状态与子系统参与。池中对象因此仍占有组件和资源，复用时要重置事件订阅、动画和物理状态，并按具体API管理协程和异步请求的结束。

以下 C# 机制片段在对象池复用时递增借出代次 `_generation`，异步头像回调中同时校验 Unity 重载有效性、代次匹配与旧请求句柄释放。

*在对象池借出时更新实例代数（C# 片段）*

```csharp
// @title: 借出代数 | 借出与归还各 +1，两次借用之间一定隔着一个新代数
public sealed class PooledEnemyAvatar : UnityEngine.MonoBehaviour
{
    private int _generation;
    private System.IDisposable _activeAvatarHandle;

    public void OnRentFromPool() { _generation++; gameObject.SetActive(true); }

    public void OnReturnToPool()
    {
        _generation++;
        _activeAvatarHandle?.Dispose();
        _activeAvatarHandle = null;
        gameObject.SetActive(false);
    }
```

加载请求捕获借出时的代次。结果返回时，只有原生对象仍然有效且代次一致，才能把头像交给当前实例。

*核对异步头像所属的借出批次（C# 片段）*

```csharp
    public int CaptureGeneration() => _generation;

    public void OnAvatarLoaded(int capturedGen, UnityEngine.Texture2D tex, System.IDisposable reqHandle)
    {
        if (this == null || _generation != capturedGen || tex == null)
        {
            reqHandle?.Dispose(); // 宿主已毁或已进入新一轮借出，仅释放本次请求的句柄
            return;
        }
        _activeAvatarHandle?.Dispose();
        _activeAvatarHandle = reqHandle;
        ApplyAvatarTexture(tex);
    }

    private void ApplyAvatarTexture(UnityEngine.Texture2D tex) { /* 写入当前敌人渲染槽位 */ }
}
```

把第 7 次借出和第 8 次借出之间的空档单独拉开。按片段默认从 0 开始，每次借出和归还各加 1，第 7 次借出捕获的是 13，归还变成 14，第 8 次借出变成 15。若只在借出时加一，旧回调在空档到达就还能通过，头像句柄会重新挂回空闲对象。

同一轮借出中连续请求两张头像时，两个请求捕获的 `_generation` 相同。这段代码默认一轮只有一个有效请求。要允许切换头像，另加一个每次请求都递增的序号，主线程回调同时核对两项。拒绝时只归还回调带来的句柄，避免释放已经显示的新头像。

| 对象生命周期阶段 | 原生对象状态 | `wrapper == null` | `ReferenceEquals(w, null)` | 工程语义与处理要点 |
| --- | --- | --- | --- | --- |
| `Instantiate` 激活运行 | 存活并已注册层级与子系统 | `false` | `false` | 主要耗时集中于原生创建、子系统注册与 `Awake/OnEnable` |
| 对象池停用驻留 | 存活但暂停激活与子系统参与 | `false` | `false` | 仍占组件与资源。借出复用需重置状态并递增借出代次拦截旧回调 |
| `Destroy` 同帧 Update 内 | 已标记待毁，原生尚未释放 | `false` | `false` | 实际销毁发生在当前 Update 结束后、渲染前（带延时按时间顺延） |
| `Destroy` 跨帧（仍有托管引用） | 已销毁并执行 `OnDisable/OnDestroy` | `true` | `false` | 必须用 Unity 重载空值检查，避开仅查托管引用的 `?.` 与 `??` |
| 托管引用清空并完成 GC | 已销毁 | `true` | `true` | 底层原生资产释放仍取决于外部引用与 AssetBundle / Addressables Handle |

## 验证方法

分别记录Instantiate、Activate、Destroy与原生资源释放时间。销毁后比较ReferenceEquals与引擎null检查，测试场景卸载和Asset句柄未释放。实际Unity运行尚未验证。

以下 C# 诊断参考实现以 `Stopwatch` 统计创建、激活与销毁耗时（单位毫秒），并输出托管引用与原生对象双层空值对比结果。

*创建实例并记录实例化耗时（C# 片段）*

```csharp
// @title: 生命周期计时 | 三段 Stopwatch 分开统计创建 / 激活 / 销毁调用
public struct LifetimeAuditSample
{
    public double InstantiateMs, ActivateMs, DestroyCallMs;
    public bool UnityNullAfterFrame, ManagedRefNullAfterFrame;
    public int LeakedHandleCount;
}

public static class LifetimeDiagnostics
{
    public static LifetimeAuditSample MeasureSpawnAndScheduleDestroy(
        UnityEngine.GameObject prefab, out UnityEngine.GameObject handle)
    {
        var sw = System.Diagnostics.Stopwatch.StartNew();
        handle = UnityEngine.Object.Instantiate(prefab);
        double instMs = sw.Elapsed.TotalMilliseconds;
        sw.Restart();
```

下一段分别计时激活和销毁调用。销毁调用返回后还需跨过引擎处理销毁的时机，才能核对原生对象与托管包装的状态。

*记录激活与销毁调用并在下一帧检查引用（C# 片段）*

```csharp
        handle.SetActive(true);
        double actMs = sw.Elapsed.TotalMilliseconds;
        sw.Restart();
        UnityEngine.Object.Destroy(handle);
        return new LifetimeAuditSample {
            InstantiateMs = instMs, ActivateMs = actMs, DestroyCallMs = sw.Elapsed.TotalMilliseconds
        };
    }

    public static void FinalizeNextFrame(ref LifetimeAuditSample s, UnityEngine.Object wrapper, int liveHandles)
    {
        s.UnityNullAfterFrame = (wrapper == null);
        s.ManagedRefNullAfterFrame = object.ReferenceEquals(wrapper, null);
        s.LeakedHandleCount = liveHandles;
    }
}
```

## 相关主题

**试一试**　对象被禁用后还收到全局事件，应该检查什么？

> [!question]- 展开看推理
> 禁用组件不会自动解除普通 C# 事件订阅。按订阅应持续的时间，在对应生命周期回调中成对注册和解绑。

[[00_知识库说明/知识地图#场景对象与组件|返回专题，选择其他读法]]

[[23_引擎运行系统/资源依赖与异步加载|资源依赖与异步加载]] 区分销毁实例与释放资源句柄。跨场景回调还需核对 [[23_引擎运行系统/引擎世界与对象模型|引擎世界与对象模型]] 里的世界身份。

## 参考资料

- Unity 6000.0 [Object.operator ==](https://docs.unity3d.com/6000.0/Documentation/ScriptReference/Object-operator_eq.html)，Description中的托管与原生对象检查。
- Unity 6000.0 [Object.Destroy](https://docs.unity3d.com/6000.0/Documentation/ScriptReference/Object.Destroy.html)，Description中的销毁时机、组件与子对象行为。
- [知乎专栏：都市开放世界的跨平台优化——流送与实体管理](https://zhuanlan.zhihu.com/p/2102820525357773748)，讨论大规模实体流送与实例复用，可与本页的对象池借出代数与批量销毁配额对照。
- [知乎专栏：Unity ECS 内存分配器原理详解](https://zhuanlan.zhihu.com/p/378810090)，解释托管/原生分离与内存布局，有助于理解本页"原生已销毁、托管包装还在"的两层身份模型。
