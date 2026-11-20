# 主线代码地图

本页只定位当前应用的执行路径。设计边界见 [架构说明](architecture.md)，运行方法见 [运行与部署](operations.md)。旧 Wiki 的完整原文已随 [历史快照](evaluation.md) 归档。

## 入口与工具循环

| 位置 | 职责 |
| --- | --- |
| `api/main.py` | 唯一 FastAPI app；lifespan 装配依赖，`_handle_chat` 共用聊天与 SSE pipeline |
| `agents/support_agent.py` | 每请求一个 SingleSupportAgent；明确人工/范围门控、工具选择、输出检查 |
| `agents/agent_orchestrator.py` | BaseAgent 模型与工具循环、步数/token/超时/循环控制及共享类型 |
| `agents/tools.py` | RAG、Provider、动作、人工交接工具注册 |
| `core/tool_contract.py` | schema 校验、风险、typed errors、幂等只读重试与 Trace |
| `core/context_budget.py`、`core/harness.py` | 上下文预算与压缩、生产默认全开配置 |

## 业务与身份

| 位置 | 职责 |
| --- | --- |
| `core/auth.py` | 服务端 Principal 与 AuthAdapter；客户端字段不能创建身份 |
| `providers/` | ownership 检查后的实时订单、物流、库存、商品与退款事实 |
| `providers/fixtures/` | 运行时模拟后端数据；不是历史实验数据 |
| `policies/engine.py` | 退款/取消资格、金额、窗口和活跃退款规则 |
| `actions/service.py`、`actions/executor.py` | 审批、权限、幂等与唯一执行边界 |
| `actions/redis_store.py` | PendingAction 与检查点持久化 |
| `core/checkpoint.py`、`core/checkpoint_resume.py` | 审批中断恢复、回执幂等、execution_unknown 不重放 |
| `core/handoff.py` | 模拟交接记录及 Principal/Policy/幂等校验 |
| `core/output_consistency.py`、`core/content_guard.py` | 成功宣称与回执一致性、指令注入与提示词回声检查 |

## RAG、Memory 与可观测

| 位置 | 职责 |
| --- | --- |
| `mcp/knowledge_base.py` | 外部 Chroma HTTP、版本发布及片段可用性 |
| `mcp/tool_manager.py`、`mcp/rag_contract.py` | query/retrieval/rerank/fallback 与引用契约 |
| `mcp/knowledge_assets/` | 正式种子与批准元数据，字节校验必须保留 |
| `mcp/seed_demo_knowledge.py` | 显式初始化/重建演示知识集合 |
| `memory/conversation_memory.py`、`memory/policy.py` | Redis 轮次与摘要、Chroma 长期记录、确定性记忆抽取 |
| `core/step_trace.py`、`core/model_observation.py` | 安全步骤摘要、SDK usage/延迟/错误观测 |
| `core/stream_events.py`、`monitor/performance_monitor.py` | SSE 进度事件、成功率/延迟；单 Agent 路由指标 N/A |

## Demo、测试与 MCP 网关

- `demo/static/app/core.js`：两端共用 HTTP/SSE 与凭据接线；`customer.js` 和 `console.js` 分别处理用户端、商家端。
- `scripts/start_demo.py`、`demo/local_env.py`：本机演示启动与依赖探测。`demo/prepare.py` / `demo/prepare_h5_3.py` 为两个仍在使用的演示入口准备 fixture。
- `tests/support/`、`tests/fixtures/`：独立的假模型、隔离业务状态及最小回归输入；不读取历史报告。
- `tests/test_h6_1_mcp_bridge.py`：应用侧 MCP 核心契约；独立网关项目为 `mcp_server/`，始终使用自己的 venv 和锁文件，见 [MCP 接入](mcp-integration.md)。

没有生产路径导入离线实验；`POST /eval/run` 已退役。当前契约、权限、恢复和 UI 行为以代码与对应测试为准。
