# Unreal对象生命周期

*[[00_知识库说明/知识地图#场景对象与组件|场景对象与组件专题]]　·　入门读 [[23_引擎运行系统/引擎世界与对象模型|引擎世界与对象模型]]*

缓存里还存着 UObject 的地址，一次垃圾回收后再访问却可能崩溃。要判断对象能否存活，先沿 GC 能追踪的**强引用**查找可达路径。麻烦之处在于 Unreal 里同时跑着两套内存管理：C++ 的 RAII 与智能指针管普通对象，反射系统的 GC 管 `UObject`；把其中一套的规矩用到另一套上，既不会编译报错，也不会立刻出事——直到某次 GC 之后，指针变成了悬垂地址。

约定：全文以 Unreal Engine 5.6 的对象指针与垃圾回收（GC）规则为准。凡说"可达"，指的是从 **Root 集合**出发、沿引擎能识别的引用边能走到的对象；凡说"会话"，指由世界代次与玩法代次共同界定的当前运行阶段。代码片段运行在游戏线程，模块头与 `GENERATED_BODY` 由工程提供。

例如缓存里有 2 个普通裸指针指向同一资产，两者均未登记到 GC，能从这两项找到的强引用路径就是 0 条。
若存活的宿主通过 1 个受 GC 追踪的强引用字段持有资产，回收器就能沿这条路径找到它。玩法退出后是否还能接受回调，则要另查请求所属的会话。

顺着"谁能让它活下来"往下推，会依次撞上五个崩溃或泄漏点：

1. **裸指针存着 `UObject*` 就不该被回收吗**：什么样的引用边才算"引擎能追踪到的"，`UPROPERTY`、`AddReferencedObjects` 与 `TObjectPtr` 各管哪一段？
2. **构造成功了，但玩法还没就绪**：`PostLoad`、`PostActorCreated`、`BeginPlay` 是不同入口，同一个实例并不保证都走一遍。订阅与计时器该在哪挂？
3. **增量标记期间新加的引用被漏掉**：扫描过 A 之后 A 才指向 B，而 B 还未标记，回收器会把可达对象当垃圾吗？
4. **对象其实还在内存里，玩法早已结束**：流式关卡卸载又快速加载，`BeginPlay` 会被重新调用，成员变量可能还留着上一轮的值。
5. **`BeginDestroy` 里直接释放渲染资源**：渲染线程的命令队列里还用着它。谁来等、等多久？

## 版本与GC模型

以下采用 Unreal Engine 5.6 的对象指针与垃圾回收（GC）规则。先看引擎能否沿引用找到对象，再看它是否仍属于当前世界和玩法会话。该版本的增量可达性分析仍是实验特性。

Unreal 在 C++ 之上为 `UObject` 建立了一套独立的自动内存管理，与原生 C++ 的 RAII 并行存在。两套机制的边界是工程中最容易出错的地方。

### 标记—清除

核心算法是标记—清除，以 Root 集合中的对象为起点，递归遍历引用链，能到达的标记为可达。清理阶段回收所有未标记对象。

标记遍历引用关系，清理执行对象销毁。两者耗时都受对象数量、引用边、cluster与配置影响。UE5部分版本提供增量可达性分析，不能把标记永久描述为单帧不可拆。目标源码、GC配置与实际时间线要一起核对。

### 可追踪引用

引用链只认引擎能够识别的引用，普通的 C++ 指针不在其列。

- `UObject*` 成员被 `UPROPERTY` 宏标记，自动纳入引用链。
- 对象实现 `AddReferencedObjects` 接口，手动登记引用。
- 未由反射系统追踪的非UObject宿主，可以通过FGCObject等机制显式收集引用。反射结构体中的UPROPERTY引用是否可达，还取决于其宿主是否被追踪。

未经反射标记或显式登记的裸 `UObject*` 成员无法维持对象的可达性。对象被回收后，持有者可能仍保留悬垂指针。崩溃发生在后续访问时，排查时还要回查保存指针的位置和中间发生的 GC。

可达性可由Root、被追踪的强引用、`FGCObject`引用收集或`TStrongObjectPtr`保持。容器中的强引用仍依赖其宿主被追踪。单独在普通C++结构里写一个`TObjectPtr`字段，不会自动把结构纳入对象图。

以下 UE C++ 参考实现演示非 `UObject` 宿主通过 `FGCObject::AddReferencedObjects` 将内部 `TObjectPtr` 数组显式登记到 GC 引用图，并在释放时主动断开保活边。

*向垃圾回收器登记普通 C++ 缓存持有的资产（C++ 片段）*

```cpp
// @title: FGCObject 显式登记 | 普通 C++ 缓存把自己持有的资产加入引用图
class FNonUObjectAssetCache final : public FGCObject
{
public:
    void Retain(UObject* Asset)
    {
        if (Asset) RetainedAssets.AddUnique(Asset);
    }

    void ReleaseAll() { RetainedAssets.Reset(); }

    virtual void AddReferencedObjects(FReferenceCollector& Collector) override
    {
        Collector.AddReferencedObjects(RetainedAssets);
    }

    virtual FString GetReferencerName() const override
    {
        return TEXT("FNonUObjectAssetCache");
    }

private:
    TArray<TObjectPtr<UObject>> RetainedAssets;
};
```

### 与智能指针的分工

Unreal 有两套并行的生命周期管理，用错会同时失去两者的保障。

| 对象类型 | 管理方式 |
|---|---|
| `UObject` 派生类 | GC管理，反射字段中的UPROPERTY/TObjectPtr或显式引用收集 |
| 非 UObject 的 C++ 类 | 原生所有权智能指针。Shared/Weak属于共享引用计数体系，Unique表示独占所有权 |
| Slate 控件 | 引用计数智能指针 |

UObject 的存活由 GC 引用图管理。原生共享指针独立计算引用数，适用于由 C++ 管理的普通对象。

引用计数侧的经典问题同样存在，两个对象互相持有强引用会形成循环，引用计数永不归零，需要其中一方改为弱引用。对象要在自己的成员函数中获得指向自身的共享指针时，必须通过专门的自引用机制，且该对象必须已经被共享指针持有。在构造函数中调用会失败，因为此时引用计数尚未建立。

## 强引用、弱引用与软引用

强引用表示当前确实需要对象存活，弱引用用于观察，软引用保存资产路径并允许稍后加载。软引用仅保存资产定位路径，资产是否已驻留内存须额外核查。`Get()`返回空时，要区分尚未加载、加载失败和对象已经失效。

以下为UE5.6的UCLASS成员片段，宿主由存活世界持有。模块头、`GENERATED_BODY`和类型注册由工程提供，调用发生在游戏线程。

*建立强弱引用并解除对象的强引用（C++ 片段）*

```cpp
// @title: 强弱引用对照 | 反射字段是强边，弱指针只观察
UPROPERTY()
TObjectPtr<UObject> OwnedObject;
TWeakObjectPtr<UObject> ObservedObject;

void CreateOwned()
{
    OwnedObject = NewObject<UObject>(this);
    ObservedObject = OwnedObject;
}
void ReleaseOwned()
{
    OwnedObject = nullptr;
}
```

创建后，宿主到`OwnedObject`的反射字段构成强引用。清空该字段只删除这一条边。如果没有其他强引用，对象才有资格在GC中回收。`ObservedObject`便于在回收后拒绝访问，它不保持对象存活。`Outer`表达对象归属，不能用它替代从存活宿主出发的可追踪强引用。

验证时在存活宿主上创建对象，先触发GC确认强引用仍在，再清空强引用并触发GC，检查弱引用有效性变化。若对象仍存活，沿引用链查找其他持有者。测试结果需要同时记录宿主的存活方式，否则宿主与目标一同回收会掩盖设计问题。

## 创建、加载与玩法就绪

即便引用关系写对了，也不等于对象已经可用。构造成功仅完成对象实例本身的数据建立，世界注册、组件初始化与玩法依赖的就绪状态须在后续初始化阶段确认。普通UObject通过NewObject进入引擎对象系统，Actor由世界的SpawnActor路径创建。用NewObject创建Actor无法代替世界注册、组件初始化和玩法启动。构造阶段建立类的默认属性与默认子对象，依赖具体世界、玩家或关卡对象的逻辑放到相应的实例初始化或BeginPlay阶段。

UE5.6中，磁盘加载Actor在反序列化后走PostLoad，用于数据版本修正。运行时生成Actor则走PostActorCreated与构造流程。二者是不同入口，不能假定同一实例必定都执行一遍。组件完成初始化后，Actor进入PostInitializeComponents，世界准备开始或生成条件满足时才进入BeginPlay。PIE还存在复制编辑器对象到运行世界的入口，因此缓存中的世界身份要与当前运行世界匹配。

延迟生成返回一个已经存在但尚未完成构造的Actor。调用方先填写需要在构造脚本中读取的参数，再调用FinishSpawning继续构造与初始化。如果先绑定要求完整组件的玩法逻辑，就可能读取尚未生成的组件。请求取消时结束这次生成并清理临时引用，不能把未完成实例当成正常就绪Actor留在系统中。

为避免重复注册，这些入口共用一个业务状态机。初始为未就绪，初始化完成且世界有效后允许BeginPlay建立订阅和计时器。EndPlay将业务状态切到已退出，并使异步请求代次失效。流式关卡卸载再快速加载时，实例可能尚未被GC回收而重新进入世界，成员变量也可能保留，所以BeginPlay应按新的玩法代次重新安装订阅，EndPlay成对解除。对象尚留在内存仅说明尚未经历GC回收，玩法会话归属须由当前玩法代次界定。

## 增量标记与写屏障

订阅该挂在哪已经清楚，再回头看回收器那一侧：单帧标记如果被拆到多帧，还有别的问题。GC把可达性扫描分散到多帧以后，游戏逻辑可能在两段扫描之间新增引用。假设A已经扫描，后来A又引用B，而B还没有标记。若GC看不到这次赋值，就可能把本来可达的B当成垃圾。`TObjectPtr`写屏障把这种新增关系通知给回收器，维持扫描期间的可达性。

图中的循环与原生引用计数也要区分，仅由反射强字段互相连接的UObject A、B，若根再也到不了二者，标记阶段不会把它们标成可达，循环本身不阻止回收。某非UObject宿主持续持有TStrongObjectPtr则相当于另一个保活来源，必须释放它才能断开该来源。GC图与独立强持有不能混为同一类循环。

因此使用增量可达性分析时，需要按目标版本要求迁移可追踪字段并检查显式引用收集。把字段类型改完只完成了接口准备，帧预算是否满足、写屏障是否覆盖项目自定义引用，还要用实际GC压力场景确认。对象保持GC可达仅保证内存不被回收，跨线程字段访问的并发安全仍须由线程所有权与同步机制控制。

用一条移动中的引用看漏标怎样发生。开始时根能到 A、C，只有 C 指向 B。回收器先扫描完 A，把 C 留到下一批。游戏逻辑先让 A 指向 B，再清空 C 的那条引用。

```text
扫描 A 时      根 → A       根 → C → B
扫描 C 时      根 → A → B   根 → C
```

两张图里 B 都可达，可是只沿扫描当时看见的边走，两次都碰不到 B。增量标记需要在写入新引用时让回收器有机会发现 B。这个例子只描述必须维持的可达关系，没有假定具体版本的标记队列结构或每帧扫描次序。

## 加载完成与销毁状态

### 核对加载请求与会话

内存能否保住是一件事，业务能不能执行是另一件事。角色退出关卡后，资源管理器还可能持有角色引用。旧请求的弱指针能解析成功，回调却属于上一场游戏。将请求编号、世界代次和玩法会话分别核对，就能让过期加载只释放自己的句柄。

软引用只保存资产定位信息。教学流程先保留TSoftObjectPtr路径，发起异步加载并保存请求句柄。回调在游戏线程检查宿主弱引用和本次请求代次。若玩家已切换选择，请求代次落后，即使资产加载成功也不安装。接受结果时写入存活宿主的UPROPERTY TObjectPtr强字段，随后按加载系统契约释放请求句柄。否则只拿到临时裸指针，后续GC仍可能回收资产。

异步加载回调晚到时，该释放哪个句柄？每次请求单独保存 `(requestGeneration,worldGeneration,playGeneration,path,handle,status)`。回调先核对宿主是否存活，世界、玩法和请求代次是否匹配。通过检查后才取加载结果。

| 请求从 `Pending` 结束的原因 | 终态 | 句柄处理 |
| --- | --- | --- |
| 加载成功 | `Installed` | 先将结果写入宿主的强引用字段，再释放本次句柄 |
| 加载结果为空 | `Failed` | 释放本次句柄 |
| 玩家切换选择 | `Cancelled` | 先递增请求代次，再取消旧请求并释放旧句柄 |

取消后，底层 I/O 按自身调度收尾。已排入游戏线程的旧回调看到代次失配就退出，只能清理自己仍持有的句柄，不能碰宿主当前的新请求句柄。

例如对象在玩法代次4请求资产A，EndPlay后又以代次5开始并请求B。A回调晚到时按代次失配直接退出，确保新会话状态与B的请求句柄均不受影响。请求记录持有自己的句柄和代次，接受B时先建立反射强引用再释放该句柄。释放句柄仅解除本次加载请求的保活引用，资产长期存活仍由宿主的反射强引用字段负责。退出后的临时资源归旧请求清理，新的订阅由新代次成对建立。

以下游戏线程 C++ 机制片段校验宿主弱引用及 `(requestGen, worldGen, playGen)` 三重代次，验证通过后再写入 `UPROPERTY` 强字段并释放本次请求句柄。

*校验宿主和请求代数后安装加载结果（C++ 片段）*

```cpp
// @title: 三重代次校验 | 宿主弱指针 + 请求/世界/玩法代次全中才安装资产
struct FLoadRequestToken {
    uint64 RequestGen = 0, WorldGen = 0, PlayGen = 0;
    TSharedPtr<FStreamableHandle> Handle;
};

void UAssetHost::OnSoftAssetLoaded(TWeakObjectPtr<UAssetHost> WeakSelf, FLoadRequestToken Token)
{
    UAssetHost* Self = WeakSelf.Get();
    const bool bValid = Self && Self->GetWorld()
        && Self->RequestGen == Token.RequestGen
        && Self->WorldGen == Token.WorldGen
        && Self->PlayGen == Token.PlayGen;
    if (!bValid) {
        if (Token.Handle) Token.Handle->ReleaseHandle(); // 仅释放本次过期请求的句柄
        return;
    }

    UObject* Loaded = Token.Handle ? Token.Handle->GetLoadedAsset() : nullptr;
    if (Loaded) {
        Self->InstalledAsset = Loaded; // 写入 UPROPERTY TObjectPtr 强字段接管长期存活
    }
    if (Token.Handle) Token.Handle->ReleaseHandle();
    if (Self->ActiveHandle == Token.Handle) Self->ActiveHandle.Reset();
}
```

观察异步加载完成和玩法退出两条路径。前者要核对请求、世界和玩法代次，后者先使旧回调失效，再按资源的使用进度清理。

```mermaid
flowchart TD
    U1["创建入口分流\n磁盘加载 PostLoad\n运行时生成 SpawnActor / PostActorCreated"] --> U2["组件初始化与玩法就绪\nPostInitializeComponents 进入 BeginPlay\n建立当前玩法代数 playGeneration"]
    U2 --> U3["软引用异步加载请求\n记录 request / world / play 代数与 Handle"]
    U3 --> U4{"游戏线程回调\n宿主存活且三类代数匹配?"}
    U4 -->|"代数失配或已取消"| U4C["跳过安装并仅清理本次旧 Handle\n保持宿主新请求完整"]
    U4 -->|"全部匹配且加载成功"| U4S["写入 UPROPERTY TObjectPtr 强字段\n随后释放本次请求 Handle"]
    U2 -->|"Actor 销毁或流式关卡卸载"| U5["EndPlay 玩法退出\n令 playGeneration 失效, 解绑事件并取消旧请求"]
    U5 -->|"无剩余可达强引用进入 GC"| U6["BeginDestroy\n向渲染等线程提交底层代理清理"]
    U6 --> U7{"IsReadyForFinishDestroy\n跨线程资源栅栏就绪?"}
    U7 -->|"仍有线程访问"| U6
    U7 -->|"全部完成"| U8["FinishDestroy 并回收底层内存"]
```

*Actor 在玩法期间按请求身份安装资产，退出后分阶段撤销订阅、释放引用并等待渲染资源清理。*

### 退出玩法与释放原生资源

业务回调被拒之后，还有一层更底层的收尾。GC 检查对象可达性，玩法系统检查当前会话是否仍在运行。Actor收到Destroy后先进入玩法退出流程，EndPlay先使玩法代次失效，再解绑事件、停止计时器并取消或释放旧代次的请求句柄，底层内存由后续生命周期处理。异步回调除弱引用有效性外，还要检查本任务仍允许在当前世界和玩法状态执行。直接delete UObject绕过引擎生命周期。在GC阶段做跨世界玩法操作也容易访问已经退出的对象。

EndPlay处理玩法退出。BeginDestroy开始底层资源释放，例如向渲染线程提交代理清理。若其他线程仍使用资源，IsReadyForFinishDestroy返回未就绪，等完成信号后才允许FinishDestroy及最终内存释放。

直接在BeginDestroy之后立即释放仍在队列中的渲染资源，会让已经提交的命令访问失效内存。等待完成时也不能把依赖游戏线程继续推进的任务永久阻塞在同一线程上。具体资源使用引擎提供的线程释放与栅栏接口，按所属线程确认完成。请求代次挡住迟到业务回调，资源栅栏挡住仍在执行的原生访问。二者分别记录，不能因为回调被拒绝就提前释放仍由其他线程使用的内存。

以下 UE C++ 机制片段展示 `BeginDestroy` 提交渲染线程代理清理、`IsReadyForFinishDestroy` 轮询栅栏并在 `FinishDestroy` 回收原生状态的跨线程销毁顺序。

*等待渲染线程清理完成后释放原生状态（C++ 片段）*

```cpp
// @title: 跨线程销毁 | BeginDestroy 投递代理清理，栅栏完成后才 FinishDestroy
void UCustomRenderAsset::BeginDestroy()
{
    Super::BeginDestroy();
    if (RenderProxy) {
        FCustomProxy* ProxyToRelease = RenderProxy;
        RenderProxy = nullptr;
        ENQUEUE_RENDER_COMMAND(ReleaseCustomProxy)(
            [ProxyToRelease](FRHICommandListImmediate&) { delete ProxyToRelease; });
        ReleaseFence.BeginFence(); // 记录渲染线程完成栅栏
    }
}

bool UCustomRenderAsset::IsReadyForFinishDestroy()
{
    return Super::IsReadyForFinishDestroy() && ReleaseFence.IsFenceComplete();
}

void UCustomRenderAsset::FinishDestroy()
{
    CpuMetadata.Reset();
    Super::FinishDestroy();
}
```

## 验证方法

分别保留强引用、只留弱引用和断开所有已知引用，在测试关卡触发 GC，比较对象可达性与销毁状态。启用增量分析时再观察标记期间写入新引用的情况。上述用例尚未在目标工程运行。

## 相关主题

**试一试**　把 UObject 地址保存在普通原生指针里，就能保证它不被垃圾回收吗？

> [!question]- 展开看推理
> 回收器需要能追踪到强引用。单独保存一个裸地址不会建立这样的可达路径。

[[00_知识库说明/知识地图#场景对象与组件|返回专题，选择其他读法]]

[[23_引擎运行系统/资源依赖与异步加载|资源依赖与异步加载]] 解释何时可以释放异步请求句柄。回调能否写入当前世界则取决于 [[23_引擎运行系统/引擎世界与对象模型|引擎世界与对象模型]] 的对象身份和更新阶段。

## 参考资料

- Epic Games，[UE5.6 Actor Lifecycle](https://dev.epicgames.com/documentation/en-us/unreal-engine/unreal-engine-actor-lifecycle?application_version=5.6)，EndPlay与GC阶段职责。
- Epic Games，[UE5.6 Asynchronous Asset Loading](https://dev.epicgames.com/documentation/en-us/unreal-engine/asynchronous-asset-loading-in-unreal-engine?application_version=5.6)，软引用与StreamableManager持有。请求代次为本文教学策略。

- Epic Games，[UE5.6 Unreal Smart Pointer Library](https://dev.epicgames.com/documentation/en-us/unreal-engine/smart-pointers-in-unreal-engine?application_version=5.6)，Smart Pointer Types。Shared/Weak与Unique的所有权差异及UObject适用边界由此核对。

- Epic Games，[UE5.6 Object Pointers](https://dev.epicgames.com/documentation/en-us/unreal-engine/object-pointers-in-unreal-engine?application_version=5.6)，指针对照表、TObjectPtr、TWeakObjectPtr、TSoftObjectPtr与TStrongObjectPtr。
- Epic Games，[UE5.6 Incremental Garbage Collection](https://dev.epicgames.com/documentation/en-us/unreal-engine/incremental-garbage-collection-in-unreal-engine?application_version=5.6)，Incremental Reachability Analysis、Enable Incremental Reachability Analysis。用于说明写屏障支持及实验状态。本项目尚未执行实际引擎GC运行时实验。
- [知乎专栏：都市开放世界的跨平台优化——流送与实体管理](https://zhuanlan.zhihu.com/p/2102820525357773748)，讨论流式加载下的实体与资源生命周期，可与本页的玩法代次与会话失效一节对照。
