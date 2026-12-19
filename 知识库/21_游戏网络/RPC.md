# RPC

*[[00_知识库说明/知识地图#多人游戏通信|多人游戏通信专题]]　·　入门读 [[21_游戏网络/对局服务器架构|对局服务器架构]]*

客户端通过**远程过程调用**（RPC）请求领取奖励。服务端已经加了金币，响应却在途中丢失。玩家再点一次时，怎样把原结果交给他，又避免发两份奖励？

例如账号原有 20 枚金币，事务 17 发放 5 枚。首次提交后余额为 25。即使客户端又发来 1 次相同请求，服务端按事务号返回已有结果，余额仍为 25。

## 请求与执行语义

### 请求标识与重试语义

RPC 由 IDL/结构约束描述可调用消息，生成或手写 Stub 负责序列化、发送和分发。网络 RPC 不具有本地调用的可靠语义，它可能延迟、超时、重复执行，也可能在响应回来前连接断开。

每个请求应有请求ID、权限上下文和超时。自动重试只适合**幂等操作**，或服务端用唯一事务号去重。`SetName(A)` 可以设计成幂等，`AddGold(100)` 若重复执行就会出错。关键交易最好表达为“提交事务 X”，并保存处理结果。

客户端发起的 RPC 仅代表调用请求，服务端必须重新验证位置、冷却、资源和身份。即使接口命名为 `ServerDealDamage`，传入的伤害参数仍须经过服务端规则校验。

### 传输协议与对象同步

HTTP/HTTPS 适合登录、配置、商城和内容清单等控制面请求。高频状态同步通常使用长连接或数据报形成实时数据面。两类流量可以采用不同的超时、重试、扩缩容和观测策略。

TLS 在传输之上提供身份认证、机密性和完整性。客户端验证证书链与域名，握手协商密钥和算法，之后使用对称加密传输。应用层权限校验与作弊防范须由业务服务端独立执行，已持有合法会话的客户端同样受业务规则约束。

Mirror 等引擎网络库把 RPC、对象生成和 SyncVar 封装为组件接口。SyncVar 负责同步声明的数据变化。对象所有权、客户端预测、权限校验和带宽预算须由项目显式设计。使用框架时仍要查看实际发送频率、序列化字节和服务端验证路径。

## 消息分发与超时

### 请求封套与分发

一份请求封套保存协议版本、消息类型、请求ID、会话凭证、截止时间及有长度边界的载荷。接收端先验证封套和大小，再按版本选择结构解析器，解析后才分发到白名单处理函数。未知类型返回明确错误，消息分发严格限定在显式注册的处理函数范围内。应答携带同一请求ID、结果或结构化错误。客户端待处理表以请求ID找到等待者，已结束请求的迟到应答直接丢弃。同一连接上的其他请求不受它影响。

### 本地时钟与截止时间

截止时间先明确时钟域。客户端与服务器各自维护独立的单调时钟域，客户端绝对时刻无法跨主机直接比较。本协议传递有上限的剩余处理预算，服务器接收时以自己的单调时钟建立截止点，依赖调用再扣除本地已用时间。客户端自己的等待截止在本地独立生效，网络传输时间可能已经耗尽客户端预算，客户端可能在服务端截止前即已放弃等待。业务有效期由服务端订单或票据时间控制，与这份处理预算分别检查。

截止时间用于限制排队和依赖调用预算。处理器开始前发现已过期，可跳过执行并返回过期。执行中收到取消请求则在安全点检查。业务已经持久提交后，取消仅结束调用方等待，已提交结果保持不变。客户端超时后进入“结果未知”状态，须使用相同的业务事务ID查询或重试，触发服务端幂等去重，禁止更换新ID重复提交。连接重建会切换传输会话，已提交业务请求继续按账号与事务ID查询。旧连接的数据包会被传输层拒绝，已提交的业务交易仍持久保留。

### 重试时的业务身份

请求ID与业务事务ID可以相同，也可以分别记录，但映射必须稳定。传输重试沿用业务ID和载荷摘要，保持业务身份一致。去重窗口结束以后，服务端须依据业务有效期拒绝过期操作，防止去重记录清理后旧请求被重新接纳。例如把交易有效期写入经服务端签发的交易票据，或只允许服务端已登记的未过期订单。这样有限去重缓存与合法操作寿命相互对应。

下面的 C++ 代码接收字节流请求封套与本机单调时钟当前毫秒数 `nowMs`，执行版本、载荷长度上限、白名单分发与处理预算钳制（时间单位均为毫秒）。

*定义请求封套与处理器接口（C++ 片段）*

```cpp
struct RpcEnvelope {
    uint16_t version;
    uint16_t msgType;
    uint64_t requestId;
    uint32_t remainingBudgetMs;
    std::vector<uint8_t> payload;
};

struct DispatchContext { uint64_t sessionId; uint64_t deadlineMs; };
using RpcHandler = std::function<RpcReply(const DispatchContext&, const std::vector<uint8_t>&)>;
```

接收方核对协议版本和载荷长度，再按消息类型查找允许的处理器。处理截止时间以本机单调时钟为准。

*校验请求并限制处理器的时间预算（C++ 片段）*

```cpp
RpcReply DispatchRequest(const RpcEnvelope& env, uint64_t sessionId, uint64_t nowMs,
                         const std::unordered_map<uint16_t, RpcHandler>& whitelist) {
    constexpr uint32_t kMaxPayloadBytes = 64 * 1024;
    constexpr uint32_t kMaxBudgetMs = 5000;
    if (env.version != 1 || env.payload.size() > kMaxPayloadBytes)
        return RpcReply::Error(env.requestId, RpcCode::InvalidEnvelope);
    if (env.remainingBudgetMs == 0)
        return RpcReply::Error(env.requestId, RpcCode::DeadlineExceeded);
    auto it = whitelist.find(env.msgType);
    if (it == whitelist.end())
        return RpcReply::Error(env.requestId, RpcCode::UnknownMethod);
    uint32_t clampedBudget = std::min(env.remainingBudgetMs, kMaxBudgetMs);
    DispatchContext ctx{sessionId, nowMs + clampedBudget};
    return it->second(ctx, env.payload);
}
```

## 安全边界

### 身份检查与解析限制

握手阶段验证版本与身份，传输层按需要使用成熟的加密和认证协议。不要自创密码学。解析器限制包大小、频率和嵌套深度，网关按连接与账号做限流。错误日志避免回显令牌和敏感载荷。

### 数据报与会话恢复

UDP 需要额外防止地址伪造与放大攻击。建立会话前不要对小请求返回巨大数据，关键消息带会话验证信息。断线重连时旧连接和重放包也必须失效。

## 幂等请求

模型伪代码由服务端以账号与事务ID共同去重，结果记录与状态变化位于一致的事务边界。

*在写事务内检查并保存请求结果（伪代码）*

```text
// 进入事务前校验请求权限。
validate session, schema and permission
// 同一事务标识只接受一致的载荷。
begin serialized write transaction
if transaction already committed: validate payload; return stored result
// 业务状态和请求结果一起落盘。
apply validated state change
// 提交成功后才能确认执行。
store result under transactionId
commit
```

## 并发重试的事务边界

两次重试同时到达时，两个处理器都可能先读到“事务 17 不存在”。若它们随后各自加 5 枚金币，余额会从 20 变成 30。唯一键只有和余额更新放在同一个事务里，才能让冲突的一方连同自己的加款一起撤销。

### 并发写入与唯一键

在事务外查询“请求是否执行过”，两个并发重试可能同时查到空，然后各自增加一次余额。去重检查和状态写入必须由同一原子边界保护。单数据库实现可以用 `(accountId,requestId)` 唯一键，并在写事务内读取记录、修改状态和写入结果。

以 SQLite 为例，`BEGIN IMMEDIATE` 取得写事务后查询 `requests`。记录存在时核对载荷并返回已保存的结果。首次请求更新 `balance` 并写入 `requests(account,id,payload,result)`。两项写入都成功才执行 `COMMIT`。

这是 SQLite 事务机制片段。`BEGIN IMMEDIATE` 取得写事务资格，其他写者按超时策略等待或失败重试。[完整实验](../examples/revision_16_21/reference.py)的 `credit` 在同一事务内更新余额与结果。同ID不同金额拒绝，避免错误复用请求号。测试在更新后、记录前注入异常，重试仍只增加一次。

### 外部通知的事务范围

数据库提交与向外部服务发消息属于两个副作用。本地数据库事务的原子边界仅覆盖库内写入，须把待发送消息写进同一数据库事务的发件箱，再由发送器重试。接收方仍按消息ID幂等处理。去重记录的保留时间也要覆盖允许重试的最长时间，过期会话的旧ID按失效策略拒绝。

### 重试返回领取时的余额，还是今天的余额

[教学账本的 `credit`](../examples/revision_16_21/reference.py)把本次写入后的余额保存到请求记录。拿一个初始余额为零的测试账号，事务甲加 5，响应丢失。事务乙再加 2，随后甲重试。三个调用对应的业务结果依次为 5、7、5，最后账户余额为 7。

```text
请求记录   甲 → 加 5 后为 5     乙 → 加 2 后为 7
账户记录   0 ─────→ 5 ─────────────→ 7
```

若重试时直接查询余额，甲的结果会随乙改变。若界面收到迟到的甲回执就把余额改回 5，存储正确也会显示倒退。把领取结果和余额刷新分开，或给余额附上递增的账户版本。还可以在甲第一次写入时打开 `fail_before_record`，验证异常回滚后重试才产生第一笔有效入账。

## 发件箱的交付状态

### 发送与接收确认

一笔奖励同时需要更新余额并通知成就服务时，事务内写入余额、请求结果和outbox消息，三者一起提交。发送器只扫描已提交且未确认的消息。假设消息17已经被成就服务处理，但确认在网络中丢失，发送器仍会重发17。接收方以消息17为唯一键，把成就变化和接收记录放在同一事务中，第二次返回原结果。发送器收到确认后才标记完成。

追踪事务号和消息号各自在哪个服务被检查。客户端重试与发件箱重发都可能发生，两个接收方分别记录自己已处理的请求。

```mermaid
sequenceDiagram
    participant Client as 客户端
    participant Svc as 业务服务
    participant DB as 本地事务库
    participant Relay as 发件箱发送器
    participant Downstream as 成就服务

    Client->>Svc: 提交请求 txId=17 与载荷摘要
    Svc->>DB: 开启写事务 BEGIN IMMEDIATE
    DB-->>Svc: 校验唯一键后原子写入余额、结果与 outbox#17
    Note over Client,Svc: 首次应答在网络中丢失，客户端超时进入结果未知态
    Client->>Svc: 沿用原 txId=17 与载荷摘要重试
    Svc->>DB: 事务内查询已提交记录并核对载荷
    DB-->>Svc: 返回已保存结果，保持余额单次变更
    Svc-->>Client: 返回首次提交结果
    Relay->>Downstream: 扫描已提交 outbox 投递 msgId=17
    Downstream-->>Relay: 同事务去重落库后返回确认
    Note over Relay,Downstream: 若确认丢失则重发 msgId=17，接收方按唯一键幂等返回
    Relay->>DB: 收到确认后将 outbox#17 标记完成
```

*业务服务在事务内保存余额、结果和待发通知，成就服务按消息编号去重。*

### 消息清理条件

发送前标记完成会在崩溃时丢通知。发送后标记完成则允许重复，因此需要接收方幂等。清理outbox之前，要确认完成状态持久化。接收方去重记录的寿命覆盖发送方允许的重试窗口。这里得到的是可重试交付与一次业务效果，传输本身仍可能发送多次。

## 去重与业务验证的顺序

第一次领取后活动已结束。此时同一玩家重试事务 17，应能取回先前的成功结果。另一次全新的领取才需要按当前活动时间判断。这要求服务端先确认调用者有权查看这笔交易，再区分旧结果和新请求。

### 已有结果与首次执行

重试查询与首次执行使用不同的状态判断。会话认证、账号归属和查询权限每次都验证。事务内先查稳定业务ID，存在时核对不可变载荷并返回保存结果，只有不存在时才检查余额、冷却和订单的当前有效期并执行。否则一次消费已扣完余额，响应丢失后重试会因“余额不足”失败，客户端便无法得到原来的成功结果。返回旧结果仍要求当前主体有读取该交易的权限，撤销会话不会变成越权查询入口。

| 请求场景与阶段 | 优先校验顺序 | 服务端执行行为 | 持久与退休边界 |
|---|---|---|---|
| 首次执行（新 `txId`） | 认证与权限 → 业务有效期 → 余额与冷却 → 写入 | 原子事务更新状态、保存结果并写 outbox | 唯一键 `(accountId, requestId)` 锁定单次提交 |
| 丢应答后同 ID 重试 | 认证与权限 → 查 `txId` → 核对不可变载荷摘要 | 直接返回已保存结果，跳过余额与冷却复检 | 同 ID 载荷摘要冲突时直接拒绝 |
| 过期订单首次请求 | 认证与权限 → 查 `txId` 未命中 → 查业务有效期 | 拒绝首次执行并返回过期错误 | 防止去重缓存清理后旧请求重新生效 |
| 记录退休后查询 | 认证与权限 → 查关闭纪元或订单终态区间 | 返回历史已归档提示，拒绝当作新请求执行 | 先停发件箱重试，确认迟到包无法生效后再清去重表 |
| 跨服务发件箱重投 | 接收端校验消息 ID 与可执行窗口 | 同事务落库业务变更与接收去重记录 | 发送端收到确认并持久标记完成后再清理 outbox |

### 结果保留期与消息寿命

有效期也分为执行与查询两种。过期订单禁止首次执行，已提交订单仍可按结果保留期查询。结果清理之后返回明确的“历史已归档/结果不可在线查询”，同时保留阻止再次执行的订单终态或关闭区间。不能把记录不存在解释成一个可重新执行的新请求。

发件箱同理，发送重试结束与接收去重退休需要约定消息寿命，先停止所有发送者的旧ID重试，再退休接收记录。

停止发送仍不能清除在途旧包，因此接收端还保存不可后退的关闭纪元或已关闭序号区间，并在查询去重表之前拒绝该范围的首次效果执行。另一种做法是在可信消息封套中给出执行到期时间，接收端按自己的可信时间拒绝过期首次执行。查历史结果仍沿独立查询入口。接收端只有确认旧ID即使迟到也不会重新执行，才删除逐条结果。

以下 Python 参考实现以账号 ID、业务事务 ID、不可变载荷摘要与服务器单调时间戳 `now_ms`（毫秒）为输入，按“权限校验 → 去重查表 → 关闭区间与有效期校验 → 同事务写结果与发件箱”的顺序执行扣款。

*按账号和事务编号去重并在扣款时保存结果与通知（Python 片段）*

```python
def execute_idempotent_spend(tx, account_id: int, tx_id: int, payload_digest: str,
                             amount: int, order_expire_ms: int, now_ms: int,
                             closed_max_tx_id: int) -> dict:
    if not tx.has_permission(account_id, "spend"):
        return {"status": "forbidden"}
    stored = tx.get_tx_result(account_id, tx_id)
    if stored is not None:
        if stored["digest"] != payload_digest:
            return {"status": "payload_conflict"}
        return stored["result"]
    if tx_id <= closed_max_tx_id:
        return {"status": "archived_history"}
    if now_ms > order_expire_ms:
        return {"status": "order_expired"}
    balance = tx.get_balance(account_id)
    if amount <= 0 or balance < amount:
        return {"status": "insufficient_balance"}
    new_balance = balance - amount
    result = {"status": "ok", "balance": new_balance}
    tx.set_balance(account_id, new_balance)
    tx.insert_tx_result(account_id, tx_id, payload_digest, result)
    tx.append_outbox(msg_id=tx_id, topic="spend_done", payload=result)
    return result
```

## 验证方法

在执行前后和响应前注入断线，重试应返回同一结果。测试权限、版本、非法长度及重复事务。TLS 仅保护传输通道，业务权限与合法性校验须独立覆盖。

SQLite 文件事务实验覆盖重复ID、载荷冲突与提交前异常。没有进行多机消息投递或服务进程崩溃实验。

在 Python 3.11 下运行 `python 知识库/examples/revision_16_21/test_reference.py`，可对照[模型](../examples/revision_16_21/reference.py)与[测试输入](../examples/revision_16_21/test_reference.py)复算。

## 相关主题

**试一试**　领取奖励的响应丢失，再次调用时如何避免重复增加金币？

> [!question]- 展开看推理
> 为同一次领取保留稳定标识，服务端在提交奖励时一并记录结果。重复请求返回已保存的结果。

[[00_知识库说明/知识地图#多人游戏通信|返回专题，选择其他读法]]

游戏画面可以提前响应，奖励仍要等 [[21_游戏网络/对局服务器架构|对局服务器架构]] 确认。若服务端已经保存结果，优先按事务号查询。连接和消息边界见 [[21_游戏网络/游戏网络传输|游戏网络传输]]。

## 参考资料

- [SQLite Transaction](https://www.sqlite.org/lang_transaction.html)，2.1单写事务、2.2 BEGIN IMMEDIATE。
