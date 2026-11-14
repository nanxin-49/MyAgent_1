# 故事 04：退款已执行成功，但会话回写失败——HTTP 500 差点让用户再退一次

- 一句话：动作 completed、后端执行 1 次，返回给用户的却是 HTTP 500——用户据此重试危险动作。修法是把"动作回执"和"会话写入"解耦，用结构化回执而不是模型文字来表达业务终态。
- 原始证据：[N05 归档报告](../../../cash/archive-20261025/docs/engineering/N05-action-memory-consistency.md)（只读历史材料）

## 问题

原 `/chat` 顺序：

```text
Principal/owner 校验 → Memory.get_context → SupportRuntime/SingleSupportAgent
→ guarded ActionService（动作已执行完成）
→ Memory.add_message(USER) → Memory.add_message(ASSISTANT)
→ ChatResponse
```

只要两条 Memory 写入任一抛异常，异常被原样抛出，HTTP 变成 500。此时：

- 退款已 `completed`，模拟后端执行 1 次；
- 用户看到 500，合理推断"没成功"→ 重试；
- 进程内幂等能挡住"同参数重试"，但挡不住用户改金额或换说法，也无法消除"HTTP 与业务结果不一致"这件事本身。

## 根因

- **HTTP 状态被当成业务结果的唯一信号**，而它实际只反映"链路有没有抛异常"。
- 动作的成功事实只存在于进程内的 `ActionResult` 与 Trace 里，没有出现在响应体中；模型文本是唯一"看得见"的东西，但模型文本不可信。
- Memory 是辅助写入，却和业务动作共享同一个失败域。

## 取舍

| 决策 | 理由 | 代价 |
| --- | --- | --- |
| 只有"经 ActionService 确认 completed 且 `execution_result` 非空"才允许降级为 200 + `memory_write_status=failed` | 不能让所有异常都变成功，否则掩盖真正的失败 | 判定条件要严：必须重新 `ActionService.get(action_id, user_id, principal)` 确认归属与状态，深复制回执，不能从模型文字/历史会话/Store 全表搜索推断 |
| 其他路径保留原错误：只读请求写失败仍 500、动作失败/待审批写失败仍 500、上下文读失败仍 503 | 边界不能一起松 | 用户仍可能看到 500，只是不会在"已完成动作"上看到 |
| 不引入 Outbox / 队列 / 分布式事务 | 会带进超出范围的存储与恢复机制 | 不保证会话完整、不自动补写；恢复能力后来由 H4-1/H4-2 在动作层单独补上 |
| 响应新增 `action_results` / `memory_write_status` / `warning_codes` | 让"可判断的结果"结构化可见 | 契约扩展，需要测试锁死空列表 ≠ 成功 |

## 修复

`api/main.py`：

- 新增 `_observed_action_results`：只接受本请求危险工具的动作编号；completed 候选必须有工具执行成功 + 业务结果成功标记；通过 `ActionService.get()` 重新确认归属与状态，且与 Trace 一致；`execution_result` 非空才可能触发降级。
- `/chat` 新增字段：

| 字段 | 意义 |
| --- | --- |
| `action_results` | 本次工具调用经 ActionService 确认的回执列表；**空列表不证明执行成功**；每项保留真实状态、`action_id`、`execution_result`、`reused` |
| `memory_write_status` | `completed` / `failed`，仅指本次 Memory 写入 |
| `warning_codes` | 正常为空；已确认完成动作遇到 Memory 故障时为 `["memory_write_failed"]` |

- Trace 追加 `memory.write_failed_role`、`messages_written`、`error_code=memory_write_failed` 与耗时；不记录 Memory 异常原文、用户消息、凭据或隐藏推理。

行为矩阵：

| 场景 | 处理 |
| --- | --- |
| 动作完成，Memory 正常 | 原文本 + 200，返回回执 |
| 动作完成，用户/助手消息写入异常 | **200**，动作仍 completed，`memory_write_status=failed` + 固定 warning，跳过画像调度 |
| 动作失败，Memory 正常 | 200 聊天响应，回执 `success=false/status=failed` |
| 动作失败/待审批/未确认完成，Memory 写入异常 | **保留 500**，不伪造成功 |
| 必要上下文读取失败 | 503 / `memory_unavailable`，模型与危险动作不执行 |
| 只读请求，Memory 写入异常 | 保留 500，Trace 标 failed |
| 同身份同参数重复提交 | 复用原 `action_id`、`reused=true`，副作用一次 |

## 证据

- 修复前红测：`tests/test_action_memory_consistency.py` 17 项中 **7 failed / 10 passed**——4 个用户/助手写入及 `RuntimeError`/`RedisError` 用例、2 个重复提交用例因"预期 200 实际 500"失败，另 1 项因 `action_results` 尚不存在失败。动作本身仍 completed、仅执行一次（这是安全行为红测，不是"缺陷成立即通过"）。
- 修复后：该文件 **22 passed**；`test_action_service.py` 31 passed；完整回归 **235 passed / 2 skipped**（当时基线）。
- 新增覆盖：模型前/后故障、缺失/不一致回执、复合动作、跨客户拒绝。

## 限制

- `messages_written` 计数的是 `add_message` **成功返回**次数，不保证异常调用没有部分写入（例如 LPUSH 完成后 EXPIRE/压缩失败）。
- 不保证故障后会话完整，也不自动补写。
- 当时的恢复保证仍是进程内（`ActionStore` 在内存）；这个问题后来由 H4-1（Redis 持久化）与 H4-2（崩溃窗口）在动作层解决，但**业务表仍不持久**。
- HTTP 200 只表示"交付了可判断的结果"，不代表所有诉求成功；复合请求可以同时包含 completed 与 awaiting_approval。
- 模拟 `completed` 不代表资金到账。
- 网络断开、响应序列化失败、客户端改幂等键不在保障范围。

## 代码位置

| 关注点 | 位置 |
| --- | --- |
| 回执确认与降级判定 | `api/main.py`（`_observed_action_results`）、`actions/service.py`（`get` / `_reuse_action`） |
| 回执模型 | `actions/models.py`（`ActionResult`） |
| Trace 字段 | `core/` Trace 写入、`api/main.py` 的 warning 组装 |
| 回归测试 | `tests/test_action_memory_consistency.py`、`tests/test_action_service.py` |

## 30 秒版

> 动作已经执行成功，但因为会话回写失败返回了 500，用户完全可能据此重试第二次退款。根因是把 HTTP 状态当成业务结果的唯一信号。我的修法很窄：只有经过 ActionService 重新确认归属和状态、且有非空执行回执的动作，才允许把 Memory 写入失败降级成 200 + `memory_write_status=failed` + 固定 warning；其他失败路径原样保留。响应里加 `action_results`，明确"空列表不等于成功"。边界写清楚：不保证会话完整、不自动补写、不引入 Outbox。
