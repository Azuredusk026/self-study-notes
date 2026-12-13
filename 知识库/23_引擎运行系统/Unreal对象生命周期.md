# Unreal对象生命周期

缓存里还存着 UObject 的地址，一次垃圾回收后再访问却可能崩溃。要判断对象能否存活，先沿 GC 能追踪的强引用查找可达路径。

例如缓存里有 2 个普通裸指针指向同一资产，两者均未登记到 GC，能从这两项找到的强引用路径就是 0 条。
若存活的宿主通过 1 个受 GC 追踪的强引用字段持有资产，回收器就能沿这条路径找到它。玩法退出后是否还能接受回调，则要另查请求所属的会话。

## 版本与GC模型

本页采用UE5.6的Object Pointers与Incremental Garbage Collection文档，2026-10-22核读。增量可达性分析在该版本文档中为实验特性，实际启用设置、模块代码与运行时表现分别核验。

Unreal 在 C++ 之上为 `UObject` 建立了一套独立的自动内存管理，与原生 C++ 的 RAII 并行存在。两套机制的边界是工程中最容易出错的地方。

### 标记—清除

核心算法是标记—清除：以 Root 集合中的对象为起点，递归遍历引用链，能到达的标记为可达；清理阶段回收所有未标记对象。

标记遍历引用关系，清理执行对象销毁。两者耗时都受对象数量、引用边、cluster与配置影响。UE5部分版本提供增量可达性分析，不能把标记永久描述为单帧不可拆。目标源码、GC配置与实际时间线要一起核对。

### 可追踪引用

引用链只认引擎能够识别的引用，普通的 C++ 指针不在其列：

- `UObject*` 成员被 `UPROPERTY` 宏标记，自动纳入引用链；
- 对象实现 `AddReferencedObjects` 接口，手动登记引用；
- 未由反射系统追踪的非UObject宿主，可以通过FGCObject等机制显式收集引用。反射结构体中的UPROPERTY引用是否可达，还取决于其宿主是否被追踪。

未经反射标记或显式登记的裸 `UObject*` 成员无法维持对象的可达性。对象被回收后，持有者可能仍保留悬垂指针。崩溃发生在后续访问时，排查时还要回查保存指针的位置和中间发生的 GC。

可达性可由Root、被追踪的强引用、`FGCObject`引用收集或`TStrongObjectPtr`保持。容器中的强引用仍依赖其宿主被追踪；单独在普通C++结构里写一个`TObjectPtr`字段，不会自动把结构纳入对象图。

以下 UE C++ 参考实现演示非 `UObject` 宿主通过 `FGCObject::AddReferencedObjects` 将内部 `TObjectPtr` 数组显式登记到 GC 引用图，并在释放时主动断开保活边：

```cpp
// @title: 向垃圾回收器登记普通 C++ 缓存持有的资产 | C++ 机制片段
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

Unreal 有两套并行的生命周期管理，用错会同时失去两者的保障：

| 对象类型 | 管理方式 |
|---|---|
| `UObject` 派生类 | GC管理，反射字段中的UPROPERTY/TObjectPtr或显式引用收集 |
| 非 UObject 的 C++ 类 | 原生所有权智能指针；Shared/Weak属于共享引用计数体系，Unique表示独占所有权 |
| Slate 控件 | 引用计数智能指针 |

UObject 的存活由 GC 引用图管理。原生共享指针独立计算引用数，适用于由 C++ 管理的普通对象。

引用计数侧的经典问题同样存在：两个对象互相持有强引用会形成循环，引用计数永不归零，需要其中一方改为弱引用。对象要在自己的成员函数中获得指向自身的共享指针时，必须通过专门的自引用机制，且该对象必须已经被共享指针持有。在构造函数中调用会失败，因为此时引用计数尚未建立。

## 强引用、弱引用与软引用

强引用表示当前确实需要对象存活，弱引用用于观察，软引用保存资产路径并允许稍后加载。软引用仅保存资产定位路径，资产是否已驻留内存须额外核查；`Get()`返回空时，要区分尚未加载、加载失败和对象已经失效。

以下为UE5.6的UCLASS成员片段，宿主由存活世界持有。模块头、`GENERATED_BODY`和类型注册由工程提供，调用发生在游戏线程。

```cpp
// @title: 建立强弱引用并解除对象的强引用 | C++ 机制片段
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

创建后，宿主到`OwnedObject`的反射字段构成强引用。清空该字段只删除这一条边；如果没有其他强引用，对象才有资格在GC中回收。`ObservedObject`便于在回收后拒绝访问，它不保持对象存活。`Outer`表达对象归属，不能用它替代从存活宿主出发的可追踪强引用。

验证时在存活宿主上创建对象，先触发GC确认强引用仍在，再清空强引用并触发GC，检查弱引用有效性变化。若对象仍存活，沿引用链查找其他持有者。测试结果需要同时记录宿主的存活方式，否则宿主与目标一同回收会掩盖设计问题。

## 创建、加载与玩法就绪

构造成功仅完成对象实例本身的数据建立，世界注册、组件初始化与玩法依赖的就绪状态须在后续初始化阶段确认。普通UObject通过NewObject进入引擎对象系统，Actor由世界的SpawnActor路径创建；用NewObject创建Actor无法代替世界注册、组件初始化和玩法启动。构造阶段建立类的默认属性与默认子对象，依赖具体世界、玩家或关卡对象的逻辑放到相应的实例初始化或BeginPlay阶段。

UE5.6中，磁盘加载Actor在反序列化后走PostLoad，用于数据版本修正；运行时生成Actor则走PostActorCreated与构造流程。二者是不同入口，不能假定同一实例必定都执行一遍。组件完成初始化后，Actor进入PostInitializeComponents，世界准备开始或生成条件满足时才进入BeginPlay。PIE还存在复制编辑器对象到运行世界的入口，因此缓存中的世界身份要与当前运行世界匹配。

延迟生成返回一个已经存在但尚未完成构造的Actor。调用方先填写需要在构造脚本中读取的参数，再调用FinishSpawning继续构造与初始化；如果先绑定要求完整组件的玩法逻辑，就可能读取尚未生成的组件。请求取消时结束这次生成并清理临时引用，不能把未完成实例当成正常就绪Actor留在系统中。

把这些入口接到同一业务状态机可以避免重复注册：初始为未就绪，初始化完成且世界有效后允许BeginPlay建立订阅和计时器；EndPlay将业务状态切到已退出，并使异步请求代数失效。流式关卡卸载再快速加载时，实例可能尚未被GC回收而重新进入世界，成员变量也可能保留，所以BeginPlay应按新的玩法代数重新安装订阅，EndPlay成对解除。对象尚留在内存仅说明尚未经历GC回收，玩法会话归属须由当前玩法代数界定。

## 增量标记与写屏障

GC把可达性扫描分散到多帧以后，游戏逻辑可能在两段扫描之间新增引用。假设A已经扫描，后来A又引用B，而B还没有标记；若GC看不到这次赋值，就可能把本来可达的B当成垃圾。`TObjectPtr`写屏障把这种新增关系通知给回收器，维持扫描期间的可达性。

图中的循环与原生引用计数也要区分：仅由反射强字段互相连接的UObject A、B，若根再也到不了二者，标记阶段不会把它们标成可达，循环本身不阻止回收；某非UObject宿主持续持有TStrongObjectPtr则相当于另一个保活来源，必须释放它才能断开该来源。GC图与独立强持有不能混为同一类循环。

因此使用增量可达性分析时，需要按目标版本要求迁移可追踪字段并检查显式引用收集。把字段类型改完只完成了接口准备，帧预算是否满足、写屏障是否覆盖项目自定义引用，还要用实际GC压力场景确认。对象保持GC可达仅保证内存不被回收，跨线程字段访问的并发安全仍须由线程所有权与同步机制控制。

## 加载完成与销毁状态

### 核对加载请求与会话

软引用只保存资产定位信息。教学流程先保留TSoftObjectPtr路径，发起异步加载并保存请求句柄；回调在游戏线程检查宿主弱引用和本次请求代数。若玩家已切换选择，请求代数落后，即使资产加载成功也不安装。接受结果时写入存活宿主的UPROPERTY TObjectPtr强字段，随后按加载系统契约释放请求句柄。否则只拿到临时裸指针，后续GC仍可能回收资产。

每次请求保存`(requestGeneration,worldGeneration,playGeneration,path,handle,status)`，状态由Pending转为Installed、Failed或Cancelled。回调先确认宿主、世界、玩法和请求代数均匹配，再取加载结果；空结果进入Failed，成功则先装入强字段再释放本次句柄。新的选择先递增代数，再取消并释放旧句柄；即使旧回调已排入游戏线程，也会因为代数不匹配而退出。旧回调只能清理自己保存的句柄，保持宿主当前的新请求句柄完整。取消操作用于在回调侧拒绝采用过期结果，底层I/O任务则按自身调度异步收尾。

例如对象在玩法代数4请求资产A，EndPlay后又以代数5开始并请求B。A回调晚到时按代数失配直接退出，确保新会话状态与B的请求句柄均不受影响。请求记录持有自己的句柄和代数，接受B时先建立反射强引用再释放该句柄；释放句柄仅解除本次加载请求的保活引用，资产长期存活仍由宿主的反射强引用字段负责。退出后的临时资源归旧请求清理，新的订阅由新代数成对建立。

以下游戏线程 C++ 机制片段校验宿主弱引用及 `(requestGen, worldGen, playGen)` 三重代数，验证通过后再写入 `UPROPERTY` 强字段并释放本次请求句柄：

```cpp
// @title: 校验宿主和请求代数后安装加载结果 | C++ 机制片段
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

观察异步加载完成和玩法退出两条路径。前者要核对请求、世界和玩法代数，后者先使旧回调失效，再按资源的使用进度清理。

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

*Fig. 01 · 流程图：Actor 在玩法期间按请求身份安装资产，退出后分阶段撤销订阅、释放引用并等待渲染资源清理。*

### 退出玩法与释放原生资源

GC 检查对象可达性，玩法系统检查当前会话是否仍在运行。Actor收到Destroy后先进入玩法退出流程，EndPlay先使玩法代数失效，再解绑事件、停止计时器并取消或释放旧代数的请求句柄，底层内存由后续生命周期处理。异步回调除弱引用有效性外，还要检查本任务仍允许在当前世界和玩法状态执行。直接delete UObject绕过引擎生命周期；在GC阶段做跨世界玩法操作也容易访问已经退出的对象。

EndPlay处理玩法退出；BeginDestroy开始底层资源释放，例如向渲染线程提交代理清理。若其他线程仍使用资源，IsReadyForFinishDestroy返回未就绪，等完成信号后才允许FinishDestroy及最终内存释放。

直接在BeginDestroy之后立即释放仍在队列中的渲染资源，会让已经提交的命令访问失效内存；等待完成时也不能把依赖游戏线程继续推进的任务永久阻塞在同一线程上。具体资源使用引擎提供的线程释放与栅栏接口，按所属线程确认完成。请求代数挡住迟到业务回调，资源栅栏挡住仍在执行的原生访问；二者分别记录，不能因为回调被拒绝就提前释放仍由其他线程使用的内存。

以下 UE C++ 机制片段展示 `BeginDestroy` 提交渲染线程代理清理、`IsReadyForFinishDestroy` 轮询栅栏并在 `FinishDestroy` 回收原生状态的跨线程销毁顺序：

```cpp
// @title: 等待渲染线程清理完成后释放原生状态 | C++ 机制片段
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

构造持有、释放与弱引用用例，强制GC后检查可达对象和销毁状态。UE5版本可支持增量可达性分析，标记不能写成永久单帧保证；阶段配置、TObjectPtr写屏障与引用收集按目标版本源码检查，实际运行尚未验证。

## 相关主题

- [[16_编程与数据结构/对象生命周期]]
- [[23_引擎运行系统/引擎世界与对象模型]]
- [[16_编程与数据结构/内存布局与分配]]
- [[23_引擎运行系统/Unity对象生命周期]]
- [[16_编程与数据结构/对象池]]

## 参考资料

- Epic Games，[UE5.6 Actor Lifecycle](https://dev.epicgames.com/documentation/en-us/unreal-engine/unreal-engine-actor-lifecycle?application_version=5.6)：2026-10-23核读EndPlay与GC阶段职责。
- Epic Games，[UE5.6 Asynchronous Asset Loading](https://dev.epicgames.com/documentation/en-us/unreal-engine/asynchronous-asset-loading-in-unreal-engine?application_version=5.6)：2026-10-23核读软引用与StreamableManager持有；请求代数为本文教学策略。

- Epic Games，[UE5.6 Unreal Smart Pointer Library](https://dev.epicgames.com/documentation/en-us/unreal-engine/smart-pointers-in-unreal-engine?application_version=5.6)，Smart Pointer Types；2026-10-22核读。Shared/Weak与Unique的所有权差异及UObject适用边界由此核对。

- Epic Games，[UE5.6 Object Pointers](https://dev.epicgames.com/documentation/en-us/unreal-engine/object-pointers-in-unreal-engine?application_version=5.6)，指针对照表、TObjectPtr、TWeakObjectPtr、TSoftObjectPtr与TStrongObjectPtr；2026-10-22核读。
- Epic Games，[UE5.6 Incremental Garbage Collection](https://dev.epicgames.com/documentation/en-us/unreal-engine/incremental-garbage-collection-in-unreal-engine?application_version=5.6)，Incremental Reachability Analysis、Enable Incremental Reachability Analysis；2026-10-22核读。用于说明写屏障支持及实验状态；本项目尚未执行实际引擎GC运行时实验。
