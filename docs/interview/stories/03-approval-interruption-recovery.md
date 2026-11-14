# 故事 03：审批中间进程被杀——四个崩溃窗口的恢复语义

- 一句话：把"待审批动作"从进程内字典搬到 Redis，然后在审批前、审批中、执行中、执行后真实杀掉子进程，用新实例读回并恢复，证明三件事：状态不伪装、动作不重复执行、回执最多写一次。
- 原始证据：[H4-1](../../reports/H4-1.md)、[H4-2](../../reports/H4-2.md)、[H5-1](../../reports/H5-1.md)

## 问题

H4-1 做完检查点持久化后，剩下两个真实崩溃窗口：

1. **`executing` 无法对账**：`_execute_locked` 先落 `executing` 再调用 executor。如果 executor 已提交、状态还没回写 `completed` 时进程被杀，动作会永久停在 `executing`——既不能宣称成功，也不能重放（可能重复退款）。
2. **恢复回执不是幂等的**：`resume_checkpoint` 先 `add_message` 再 `mark_resumed`；两步之间崩溃会重复写一条助手回执，两个并发 resume 请求也都可能各写一次。

外加一个更大的问题：**没有证据**。所有恢复逻辑都只在单元测试里跑过，没人真的杀过进程。

## 根因

- 动作 JSON 里没有"是否已派发"的信息，重启后无法区分"还没派发"和"已派发但没回执"。
- 执行回执（`execution_result`）与状态（`status=completed`）是两次独立写，中间没有标记。
- 模拟业务表是进程内 fixture，重启后**没有订单/退款记录可以反查**到底执行没有——这意味着"查后端对账"这条路在这个项目里不存在。
- Memory 的 `add_message` 是纯追加（LPUSH），没有幂等键的概念。

## 取舍

| 决策 | 理由 | 代价 |
| --- | --- | --- |
| 已派发且无回执 → `failed` + `execution_unknown`，**不自动重放** | 自动重放可能造成第二次真实退款；宣称 completed 是伪造结果 | 动作卡死，需要人工核对或新请求；体验最差但语义最诚实 |
| 有回执但状态未落 → 直接用回执补 `completed`，不重跑 executor | 已有可审计证据 | executor 0 次执行，需要断言"没有第二次" |
| Memory 回执用 Lua 脚本 `add_message_once`（marker + LPUSH 同一原子脚本） | 崩溃与并发都能保证最多一次 | marker TTL 24h，与工作记忆一致；需要会话删除时同步清理 marker |
| 只持久化 action/checkpoint，不持久化模拟业务表 | 业务表是模拟后端，持久化它属于另一个项目 | 报告必须写清"动作/检查点持久化 ≠ 商城数据持久化" |
| 锁用进程内 `RLock`，不引入分布式锁 | 单实例是当前承诺范围 | 多 worker 并发不承诺，明确写进限制 |

## 修复

- `actions/models.py`：`execution_attempted_at` —— 区分"已派发"与"尚未派发"。
- `actions/service.py`：`_execute_locked()` 在调用 executor 前写入派发标记、返回后立即保存 `execution_result`；新增 `_recover_executing()`；`resume()` 处理 `executing` 的三个分支（有回执 → completed；无回执 + 未派发 → 重跑一次；无回执 + 已派发 → failed/`execution_unknown`）。
- `memory/conversation_memory.py`：`add_message_once()` + Lua 脚本 + `_once_key()`。
- `core/checkpoint.py`：`reconcile_checkpoint()` —— GET 时返回 ActionStore 的真实状态投影（只读，不写 Redis）。
- `core/checkpoint_resume.py`：抽出 `CheckpointResumer` / `ResumeOutcome`，API 与测试共用同一条恢复路径。
- `actions/redis_store.py`：`RedisActionStore` / `RedisCheckpointStore`，Lua 原子脚本绑定幂等键（同一 key 绑定两个 action 直接冲突）；Redis 不可用时启动失败，不静默回退内存。
- `api/main.py`：`/chat` 记录检查点；`GET /checkpoints/{request_id}`、`POST /checkpoints/{request_id}/resume`（owner-only）。

执行与恢复时序：

```text
awaiting_approval → approved → executing → execution_attempted_at → execution_result → completed
                                  A            B                        C              D
resume 时：
  A 已进入执行但未派发   → 重跑一次
  B 已派发但无回执       → failed / execution_unknown（不重跑）
  C 回执已落、状态未落   → 用回执补 completed（不重跑）
  D 状态已落             → 直接返回 completed 回执
```

## 证据

`tests/test_h4_2_live_crash.py`（opt-in，`CARTCARE_TEST_LIVE_ACTIONS=1` + 真实 Redis）：随机前缀启动 `python -m tests.h4_2_child`，子进程在目标点写 ready 文件后阻塞，父进程 `Popen.kill()`（Windows TerminateProcess / POSIX SIGKILL），再用全新 store/service 读回，并通过 `TestClient` 调用 GET 接口验证回执。

| 场景 | 重启后读回 | resume | 新进程 executor | Memory |
| --- | --- | --- | --- | --- |
| 审批前 | `awaiting_approval` | 批准 + resume → completed | 1 | 1 |
| 审批中 | `approved`（GET 投影 executing） | resume → completed | 1 | 1 |
| 执行中（已提交、无回执） | `executing` + 派发标记，无回执 | **failed / execution_unknown** | **0** | 1 |
| 执行中（回执已落、状态未落） | `executing` + 回执 | completed（用回执） | **0** | 1 |
| 执行后（状态已落） | `completed` | completed | 0 | 1 |
| 执行后（Memory 已写、未标记） | `completed` | completed，`already_written` | 0 | 1（不重复） |

测试计数：H4-2 新增确定性 **9 passed** + live **7 passed**（6 个杀进程场景 + 1 个 Memory 原子性）；H4-1 live **2 passed**（含两个独立 Python 子进程的重启读回）。H5-1 在干净克隆中复跑 live **9 passed**。

## 限制

- 没有启动完整 uvicorn lifespan 重启：恢复用新 store/service 实例 + `TestClient` 读接口；**真杀进程是真的**，应用 lifespan 未参与。
- 模拟业务表仍内存，所以"已提交但无回执"只能保守失败；真实后端应支持按 `action_id` 查询对账。
- `execution_unknown` 用原幂等键，同一请求重试会复用 failed 结果——需要人工核对或新 key。
- GET 对账是只读投影，存储的检查点可能暂时落后，resume 才修复。
- `wm:once:` marker TTL 24h；进程停机超过 24h 且 `mark_resumed` 未写，重试理论上可能重复。
- 单实例；`RLock` 不是分布式锁。孤立 idem 键（action 键被删而 idem 键仍在）会抛未捕获 `IdempotencyConflict` → HTTP 500，H4-2 未处理，已记为后续。

## 代码位置

| 关注点 | 位置 |
| --- | --- |
| 派发标记与恢复分支 | `actions/service.py:266`（`_execute_locked`）、`actions/service.py:322`（`_recover_executing`）、`actions/service.py:148`（`resume`） |
| Redis 存储与 Lua 幂等绑定 | `actions/redis_store.py` |
| Memory 回执最多一次 | `memory/conversation_memory.py:168`（`add_message_once`）、`:448`（`_once_key`） |
| 检查点与对账 | `core/checkpoint.py:84`（`reconcile_checkpoint`）、`:136`（`record_result`） |
| 恢复编排 | `core/checkpoint_resume.py:52`（`CheckpointResumer`） |
| 杀进程测试 | `tests/test_h4_2_live_crash.py`、`tests/h4_2_child.py` |

## 30 秒版

> 审批是高风险动作的必经门，所以我要证明的不是"能存下来"，而是"崩溃后语义正确"。我在四个时间点真杀子进程，用新实例读回：已派发但没回执的动作不给 completed、也不重放，直接 `execution_unknown` 失败——因为模拟业务表重启后没有记录可以反查，重放有第二次退款的风险。恢复回执用 Redis Lua 把 marker 和 LPUSH 放进同一原子脚本，崩溃和并发都最多写一次。代价是可能有动作卡死要人工核对，我接受这个代价。
