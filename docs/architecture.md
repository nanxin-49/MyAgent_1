# 架构与模块职责

## 请求与执行

```text
POST /chat 或 /chat/stream
  → AuthAdapter → 服务端 Principal
  → MemoryManager.get_context（Redis 工作记忆 + Chroma 过滤后的长期记录）
  → SupportRuntime.run → 每请求一个 SingleSupportAgent
      → 明确转人工 / 整条越界的确定性门控
      → BaseAgent 模型与工具循环
          → Tool Contract → RAG / Providers / ActionService / HandoffService
      → Output Consistency / 提示词回声检查 / 逐动作回执
  → Memory 回写 + Trace → JSON 或 SSE
```

生产入口不经过独立意图分类、specialist dispatch、Composer 或多 Agent 调度。默认最多 3 轮 Tool Calling，并执行步数/token/重复调用/单步超时约束。`core/harness.py` 的生产构造拒绝关闭护栏；组件开关只用于隔离测试。

## 模块地图

| 位置 | 职责 |
| --- | --- |
| `api/main.py` | 唯一 FastAPI app、lifespan 装配；聊天和 SSE 共用 `_handle_chat` |
| `agents/support_agent.py` | 单客服 Agent、确定性门控、结果契约 |
| `agents/agent_orchestrator.py` | 保留 BaseAgent 工具循环及共享请求/响应类型；文件名为兼容路径 |
| `agents/tools.py`、`core/tool_contract.py` | 工具注册、严格 schema、风险、typed errors、重试与审计 |
| `core/context_budget.py`、`core/harness.py` | 上下文估算/压缩与运行预算 |
| `core/auth.py` | Principal、AuthAdapter；默认拒绝，Demo 只允许回环环境 |
| `providers/`、`providers/fixtures/` | 归属校验后的实时事实；fixture 驱动的模拟商城 |
| `policies/engine.py` | 退款/取消资格、金额上限、时间窗口与活跃退款规则 |
| `actions/` | 动作状态机、幂等、审批、唯一执行边界、Redis 存储 |
| `core/checkpoint.py`、`core/checkpoint_resume.py` | 审批检查点、恢复、回执幂等与未知执行结果处理 |
| `core/handoff.py` | Principal/Policy/幂等校验后的进程内模拟交接记录 |
| `mcp/` | 自研 RAG：外部 Chroma HTTP、版本发布、检索/重排/fallback 与引用 |
| `mcp/knowledge_assets/` | 正式知识种子与批准元数据；字节哈希检查必须保留 |
| `memory/` | Redis 原始轮次/摘要、Chroma 长期记录与确定性偏好抽取 |
| `core/output_consistency.py`、`core/content_guard.py` | 成功宣称与回执比对、指令注入与回声检查 |
| `core/step_trace.py`、`core/model_observation.py` | 安全步骤摘要、usage、延迟与错误观测 |
| `core/stream_events.py`、`monitor/` | SSE 进度与运行监控；单 Agent 路由指标 N/A |
| `demo/static/app/` | 原生 JS，共用 `core.js`；用户端 `customer.js`，商家端 `console.js` |
| `scripts/`、`demo/*.py` | 本机启动、临时身份和两套仍在使用的演示 fixture/预检入口 |
| `skills/` | 解释和参数收集指导，不替代事实、Policy 或审批 |
| `tests/support/`、`tests/fixtures/` | 主线独立假模型、隔离业务状态与最小契约输入 |
| `mcp_server/` | 官方 MCP SDK 独立项目，通过窄 HTTP 桥复用现有工具 |
| `config/` | nginx 与 Prometheus 配置 |

## 不可改变的业务边界

身份只来自服务端 Principal。请求体 `user_id`、`X-User-Id` 或客户端 role 不能创建身份。

RAG 只用于 FAQ、政策和稳定商品说明；订单、库存、物流、退款状态及客户归属必须查 Provider。检索 `usable` 只表示来源/版本/评分/生命周期合格，不等于逐句事实核验。

LLM 负责理解、澄清、选择工具、收集参数和回复；退款/取消资格、金额限制、权限、状态转换、幂等与审批由确定性代码执行。动作路径是：Agent → Tool Contract → Principal / Policy → 必要时 HITL → Executor → ActionResult。不能凭模型文本宣称动作成功。

只读且幂等的工具才允许自动重试；读工具超时后也不自动重试，避免仍在执行的 worker 重叠。所有写动作必须保留归属与幂等检查。

## 持久化与恢复

- Redis 保存 PendingAction、审批检查点和恢复回执；读写模拟 backend 共享同一份 state 与锁。
- 审批后从检查点继续，回执以 `wm:once:` marker 最多写一次；重复批准不能重复执行。
- 执行已派发但没有回执时进入 `execution_unknown`，不自动重放。
- 锁是进程内锁，当前承诺单实例；模拟商城数据在内存中，重启从 fixture 重建。
- Trace 与 handoff 是进程内记录；不把它们描述为持久化工单系统。

## 可观测与接口

Trace 记录 request_id、工具、校验参数、结果摘要、检索引用、Policy、审批状态、每步 usage/延迟与停止原因。不保存隐藏推理、prompt 或原始 Memory。

SSE 实时推送执行进度；完整答案在输出一致性、回声检查和引用处理后只发一次。断连不取消业务执行。详见 [SSE](streaming-protocol.md) 与 [API](api.md)。

官方 `mcp` SDK 与自研 `mcp/` 顶层名冲突，必须保持 [网关独立环境](mcp-integration.md)。`POST /eval/run` 已退役；实验代码、报告与原始结果属于 [独立归档](evaluation.md)，不在应用装配或默认测试中。
