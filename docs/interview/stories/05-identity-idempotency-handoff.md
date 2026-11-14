# 故事 05：先校验身份还是先复用旧动作；以及"回答里提到人工"不等于转人工成功

- 一句话：两个看起来无关的缺陷，根因是同一个——**用错误的信号当作事实**。幂等用"命中了旧动作"当事实，跳过了归属校验；转人工用"回复里出现'人工'二字"当事实，跳过了回执。
- 原始证据：[A04/N01 归档](../../../cash/archive-20261025/docs/hardening/A04-actions-idempotency.md)、[A02 交接归档](../../../cash/archive-20261025/docs/engineering/A02-handoff.md)（只读历史材料）

## 问题一：幂等复用发生在归属校验之前

审查观察到两个可复现行为：

1. 同一外部幂等键，把金额从 10 元改成 20 元，仍返回原来那个 10 元的动作；
2. 把响应里的内部 key 交给另一个用户，能取回原用户的动作数据。

同一份证据里 `backend_executions=1`，只能说明这次复现没有重复执行，**不能**证明参数绑定正确或没有越权泄露。

### 根因

- `_request()` 的顺序是"先按 supplied key 查 Store，命中就直接返回"，归属校验在后面——内部 key 因此成了越权读入口。
- 外部 key 的 hash 包含 action/user/supplied key，但**不绑定 order/amount**；命中后也没有冲突检查。
- 自动 key 直接用 `Decimal` 字符串，`10.00` 与 `1E1` 会形成两个不同 key。

### 取舍

| 决策 | 原因 | 代价 |
| --- | --- | --- |
| 重排为：输入校验 → 识别内部/外部 scoped key → **校验命中动作的 user** → Provider 校验订单归属并解析金额 → 查派生 key → `_reuse_action()` 比较 user/action/order/有效金额 | 身份必须在校验链最前面；"命中"不是事实，校验过的命中才是 | 多一次 Provider 调用，热路径变长 |
| 冲突返回 typed error（`unauthorized` / `idempotency_conflict`），不含旧 Action、`action_id`、`execution_result` | 冲突响应本身也是信息泄露面 | 客户端拿不到可重试提示，只能重新发起 |
| 保留 `RLock` + InMemory Store + 既有状态机，不引入 SQLite | 不替换存储、不扩范围 | 跨进程无唯一约束；重启即丢 |
| 金额比较用 `_canonical_amount()`（无指数、去尾零的 Decimal 字符串），指纹复用已有 `PendingAction` 字段 | 不改 Store/模型 schema | 自动 key 的金额编码改变，不承诺旧 Store 热升级兼容 |
| 不宣称 exactly-once | 模拟后端 + 内存 Store 提供不了 | 只能声称"同进程同参数单次执行" |

### 证据

| 阶段 | 结果 |
| --- | --- |
| 修复前，新增 10 条回归 | **7 failed / 3 passed**（派生金额规范化 1、外部/内部 key 异金额/异订单 4、跨用户内部 key 2） |
| 修复后专项（新增 14 例） | `test_action_service.py` **31 passed** |
| 完整回归（当时） | **164 passed / 2 skipped** |
| 并发 | 8 线程同一 Service 同时起跑，只执行一次 |
| 已通过的 3 例 | 并发重复请求、外部/内部 key 相同有效金额（修复前就通过，保留不删） |

### 限制

- 内存 Store 重启即丢；跨进程没有共享锁/事务/幂等唯一约束（此缺口后来由 H4-1/H4-2 的 Redis 持久化 + Lua 原子绑定补上，但多 worker 仍不承诺）。
- 当时的身份仍来自 demo `user_id`；Principal/审批权限后来由独立的认证轮次解决。
- 不解决 Provider 错误泄露、退款读后写一致、Memory 失败回执（分属其他问题）。
- 真实外部动作与落库没有原子事务，不宣称 exactly-once。

## 问题二：转人工误触发与"声称已转接"

原 `BaseAgent` 根据**回复文本**里的"转人工 / 人工客服 / 无法处理"等词设置 `escalated`：

- 否定句"您不需要人工客服"被误标为已升级；
- 明确的人工请求如果模型给了普通回复，`escalated` 仍为 false，且**没有任何创建逻辑或可查询的 `handoff_id`**；
- 故障场景下工具被策略拒绝，模型仍声称"已为您创建人工交接"。

### 根因

`escalated` 是一个从自然语言派生的布尔值，却被当成业务事实使用；创建动作是否存在与该布尔值没有强绑定。

### 取舍

| 决策 | 原因 | 代价 |
| --- | --- | --- |
| 状态拆成 `handoff_required` / `handoff_requested` / `handoff_created` / `handoff_failed` + `status` | 把"需要""已请求""已创建"分开，只有 created 才算事实 | 消费者要读完整结构，旧的 `escalated` 语义需要重新定义 |
| 明确请求走确定性门控（按句检测"转/找/联系人工"，带否定的子句不触发），仍复用同一 `request_handoff` Tool Contract | 明确请求不该依赖模型是否调工具；但仍走同一条 Policy/权限路径 | 语法规则是保守演示范围，不覆盖所有自然语言、双重否定、间接引语 |
| 模型只能提交 `reason_code`，不能传 owner/`handoff_id`/status/凭据/整段摘要 | 身份与状态由服务端决定 | 理由码范围受限，需要维护白名单 |
| 最终交接答复由后端固定渲染（成功含 ID + "模拟、非真实接单"，失败含错误码） | 不让模型自由表述业务事实 | 措辞规则可能误删正常的人工建议 |
| 越界请求可以合理拒绝，不强制升级 | 订票不在支持范围，`unsupported` 不能成为建单理由 | 需要人工判断"合理拒绝"的边界 |

### 证据

- 红测首跑 **6 failed**（人工请求缺回执、否定和越界拒绝误标 escalated、正常请求缺状态契约），故障回归再 **4 failed / 17 passed**（工具被拒但模型声称成功）；修复后全部通过。
- 交接专项 **26 passed**（HTTP/状态/故障/权限/并发/Eval 伪造回执）；`evaluation.run_handoff_eval` **7/7**，覆盖明确人工、否定人工、合理越界拒绝、真实需介入的投诉、创建失败、正常请求、重复请求；`created` 必须由实际 owner 查询记录证实，仅凭成功文本或伪造布尔字段不能通过。
- 幂等作用域 `(subject_id, customer_id, conv_id, handoff_key 或服务端 request_id)` 并绑定当前消息 SHA256；8 线程只建一条记录；跨 owner/不存在均 404。
- 沿用 N05 的边界：已创建交接后的 Memory 写故障返回 200 + `memory_write_status=failed`，保留可查询记录。

### 限制

- 模拟记录不等于真实客服接单；没有通知、分配、坐席、SLA、外部工单、持久化；进程内字典无 TTL，重启丢失，多 worker 不共享。
- 确定性门控是保守语法规则；复杂投诉与依赖故障仍依赖 Agent 选工具，Fake SDK 通过不证明模型的升级召回率。
- 措辞替换不产生业务状态，但可能删掉正常的人工建议；间接措辞的语义一致性仍需真实模型评测。

## 代码位置

| 关注点 | 位置 |
| --- | --- |
| 幂等请求顺序与冲突语义 | `actions/service.py:185`（`_request`）、`:258`（`_reuse_action`）、`:495`（`_canonical_amount`） |
| 交接状态与确定性门控 | `agents/support_agent.py:52`（`explicit_handoff` 门控）、`agents/tools.py:525`（`request_handoff`） |
| 交接服务与记录 | `core/handoff.py:82`（`HandoffService`）、`:95`（`request`） |
| 输出一致性改写 | `core/output_consistency.py`、`agents/agent_orchestrator.py` |
| 回归测试 | `tests/test_action_service.py`、`tests/test_handoff.py`、`tests/test_auth_boundary.py` |

> 注：归档材料里的 A04/N01、A02 报告写于 2026-10-11/12，当时的模块路径可能与当前略有差异；以 `actions/service.py`、`agents/`、`core/handoff.py` 的实际代码为准。

## 30 秒版

> 这两个问题看起来无关，其实是同一个错误：把"看起来像事实的信号"当事实。幂等命中不等于合法复用——所以我把归属校验提到复用之前，命中后还要比较 user/order/金额，冲突返回不含旧数据的 typed error；修复前 10 条新回归 7 条失败，修复后专项 31 passed。转人工也一样——回复里出现"人工"不等于建了单，我把状态拆成 required/requested/created/failed，明确请求走确定性门控但仍复用同一条工具与策略路径，且成功回执必须能按 owner 查到记录。
