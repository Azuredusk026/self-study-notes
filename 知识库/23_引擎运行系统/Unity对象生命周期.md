# Unity对象生命周期

Unity对象比较为null时，C#包装引用仍可能存在，因为原生对象已经销毁。创建与Destroy涉及引擎注册、回调和资源引用，其语义远超出普通C#的new分配与托管GC回收。理解两层身份才能正确判断释放与复用。

## 版本与对象身份

本文按Unity 6000.0的`Object.operator ==`和`Object.Destroy`文档解释生命周期，2026-10-22核读。C#示例为机制片段，完整Unity工程编译与运行尚未执行。

### Unity Object的两层身份

`GameObject`、`Component`、`Texture`、`Mesh` 等 UnityEngine.Object 通常有托管包装对象和引擎原生对象。C# 引用释放只影响托管对象可达性，原生资源的释放还由引擎对象与资源所有权决定。

Unity 特殊的 Null 比较会检查原生对象是否已被销毁。对象看似 `== null` 时托管包装对象仍可能存在，普通 C# `ReferenceEquals` 语义不同。

## Instantiate 的成本

设一个Prefab包含根节点、两个子节点、Renderer与用户脚本。实例化时，先要复制这组对象及序列化字段，让副本的层级和内部引用指向副本；随后对象进入相应子系统，启用回调又可能执行用户逻辑。因此一次创建可以沿下面几类工作定位：

1. 托管包装对象与脚本对象分配；
2. 原生GameObject、Transform、Component 分配；
3. Prefab与序列化字段复制与引用解析；
4. 变换层级注册；
5. Renderer、Physics、Animation、Audio 等子系统注册；
6. `Awake`、`OnEnable` 等生命周期回调；
7. 脚本在回调中继续分配、查找和加载；
8. 后续渲染/物理结构更新。

Instantiate 的主要耗时集中在原生对象创建、Component 与子层级构建、子系统注册及生命周期回调，复杂 Prefab 的这些开销往往远高于单次 C# 托管对象分配。

GPU资源是否在此刻创建或上传取决于资产与引擎状态，需结合具体资产引用情况判断，每次 Instantiate 的实际上传开销因场景而异。

## Destroy 的成本

Unity `Destroy`安排对象销毁。Unity 6000.0文档规定，实际销毁在当前Update循环结束以后、渲染以前发生；带延时参数时还要等待指定时间。销毁可能触发：

- `OnDisable`/`OnDestroy`；
- 层级关系和子系统注销；
- 原生资源引用变化；
- 托管包装对象随后由GC回收；
- 批量销毁造成帧末峰值。

`DestroyImmediate` 主要用于受控编辑器场景，运行时或遍历集合期间调用可能破坏状态。

原生资产是否卸载还取决于其他引用、AssetBundle/Addressables Handle 和资源管理策略。

以下 C# 机制片段展示按每帧配额分摊 `Object.Destroy` 并成对释放资源句柄的退场队列；输入 `maxPerFrame` 为单帧销毁上限，`releaseHandle` 负责归还关联资产句柄：

```csharp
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

下图概括了 `UnityEngine.Object` 从 `Instantiate` 创建、停用复用、`Destroy` 帧末原生释放到 CLR GC 回收的双层身份流转：

```mermaid
flowchart TD
    A["Instantiate 创建\n分配托管包装与原生对象\n复制序列化字段并注册层级与子系统"] --> B["激活运行\n触发 Awake / OnEnable"]
    B -->|"对象池停用 / 禁用"| C["停用驻留\n托管包装与原生对象均存活\n复用时递增借出代数校验异步回调"]
    C -->|"重新借出激活"| B
    B -->|"调用 Object.Destroy"| D["标记待销毁\n等待当前 Update 结束且渲染之前"]
    D --> E["原生对象销毁\n触发 OnDisable / OnDestroy 并注销子系统\nwrapper == null 为 true\nReferenceEquals 仍为 false"]
    E -->|"C# 托管引用断开"| F["CLR GC 回收\n释放托管包装对象"]
```

## 销毁后的有效性检查

保存一个`UnityEngine.Object`引用，销毁它，再跨过销毁处理时机，能够观察两种身份的区别。以下C#协程片段放在一个持续存活的`MonoBehaviour`中；它只销毁自己创建的测试对象，不销毁协程宿主。

```csharp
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

协程保留包装引用，所以CLR仍能观察到它；Unity重载的比较还检查底层原生对象，因而判为无效。`?.`和`??`仅按C#托管引用空值语义求值，判断Unity对象有效性须使用Unity重载的空值比较。访问引擎属性以前显式判断Unity对象，可避免拿着尚存的包装引用调用已销毁对象。

对象停用后，托管包装与原生对象均保持存活，仅暂停激活状态与子系统参与。池中对象因此仍占有组件和资源，复用时要重置事件订阅、动画和物理状态，并按具体API管理协程和异步请求的结束。

假设池中敌人E在第7次借出期间请求头像，请求尚未完成就归还；第8次借出又把同一对象分配给另一个敌人。旧请求完成时，E仍有效，Unity空值检查当然通过，却会把旧头像覆盖到新敌人。让借出代数每次递增，请求捕获7，完成时要求`target仍有效 && currentGeneration==7`。当前已为8就丢弃交付，并释放该请求自己的资源句柄。取消用于减少无用工作，代数检查用于拒绝迟到结果，二者承担不同职责。

以下 C# 机制片段在对象池复用时递增借出代数 `_generation`，异步头像回调中同时校验 Unity 重载有效性、代数匹配与旧请求句柄释放：

```csharp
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

| 对象生命周期阶段 | 原生对象状态 | `wrapper == null` | `ReferenceEquals(w, null)` | 工程语义与处理要点 |
| --- | --- | --- | --- | --- |
| `Instantiate` 激活运行 | 存活并已注册层级与子系统 | `false` | `false` | 主要耗时集中于原生创建、子系统注册与 `Awake/OnEnable` |
| 对象池停用驻留 | 存活但暂停激活与子系统参与 | `false` | `false` | 仍占组件与资源；借出复用需重置状态并递增借出代数拦截旧回调 |
| `Destroy` 同帧 Update 内 | 已标记待毁，原生尚未释放 | `false` | `false` | 实际销毁发生在当前 Update 结束后、渲染前（带延时按时间顺延） |
| `Destroy` 跨帧（仍有托管引用） | 已销毁并执行 `OnDisable/OnDestroy` | `true` | `false` | 必须用 Unity 重载空值检查，避开仅查托管引用的 `?.` 与 `??` |
| 托管引用清空并完成 GC | 已销毁 | `true` | `true` | 底层原生资产释放仍取决于外部引用与 AssetBundle / Addressables Handle |

## 验证方法

分别记录Instantiate、Activate、Destroy与原生资源释放时间。销毁后比较ReferenceEquals与引擎null检查，测试场景卸载和Asset句柄未释放。实际Unity运行尚未验证。

以下 C# 诊断参考实现以 `Stopwatch` 统计创建、激活与销毁耗时（单位毫秒），并输出托管引用与原生对象双层空值对比结果：

```csharp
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

- [[16_编程与数据结构/对象生命周期]]
- [[16_编程与数据结构/对象池]]
- [[16_编程与数据结构/内存布局与分配]]
- [[23_引擎运行系统/Unreal对象生命周期]]

## 参考资料

- Unity 6000.0 [Object.operator ==](https://docs.unity3d.com/6000.0/Documentation/ScriptReference/Object-operator_eq.html)，Description中的托管与原生对象检查；2026-10-22核读。
- Unity 6000.0 [Object.Destroy](https://docs.unity3d.com/6000.0/Documentation/ScriptReference/Object.Destroy.html)，Description中的销毁时机、组件与子对象行为；2026-10-22核读。
