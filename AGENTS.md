# AGENTS.md — CartCare 交接书

> 路径更新（2026-11-20）：阶段 2 已提交为 `f147d96`，分支为 `codex/cartcare-mainline-cleanup`。阶段 3 已将下文提及的 `evaluation/`、已跟踪 `cash/`、旧 Wiki、`docs/reports/`、面试材料、历史 CHANGELOG 与演示截图移到仓库外原始字节快照；归档定位见 [历史材料](docs/evaluation.md)。下文这些路径是快照内原路径，不是当前仓库入口。阶段 2 验证为 750 passed / 12 skipped，Node 28 passed；以下旧状态和计数属于历史记录。协作规则与文档结构的全面同步留到阶段 4。

> **给接手的 Agent。** 本文回答四件事：这是什么项目、每个文件是干什么的、本机环境怎么起来、现在处于什么状态。
>
> **规则不在这里。** 会话流程、架构红线、测试与安全规则、Git 规则、状态定义全部在 [`CLAUDE.md`](CLAUDE.md)，以那份为准；本文不重复，只在必要处引用。任务定义与进度在 [`CARTCARE_PLAN.md`](CARTCARE_PLAN.md)。
>
> 文档冲突时的优先级：**可执行代码 > 测试/实际运行 > `CARTCARE_PLAN.md` > `docs/reports/` > README/核心 Wiki > 历史材料**。

---

## 0. 30 秒速览

| 项 | 值 |
| --- | --- |
| 项目 | CartCare：自研 Agent Harness + 一个电商客服 Agent（商城/支付/人工交接为**明确标注的模拟后端**） |
| 用途 | Agent / LLM 应用工程岗的简历项目；目标是可解释、可测试、可度量，不是功能数量 |
| 技术栈 | Python 3.12 + FastAPI + Redis + 外部 Chroma HTTP Server；原生 JS（零构建）演示页；Node 24 跑前端测试 |
| 模型 | Anthropic 兼容协议；默认 `deepseek-flash`（`https://api.deepseek.com/anthropic`） |
| 当前分支 / HEAD | `claude/cartcare-harness` / `5b4711a`（工作区干净） |
| 当前进度 | H0 ~ H6-4 全部 `done`；H6-3 `cut`；**H7-1、H7-2 停在 `verify`**，等用户确认 |
| 入口 | API `api/main.py:app`；用户端 `/demo`；商家端 `/console`；轨迹视图 `/trace/view` |

三条最容易被违反、也最贵的红线（细节见 `CLAUDE.md` §5）：

1. **身份只能来自服务端 Principal**，请求体里的 `user_id` / `X-User-Id` / 客户端 role 不能创建身份。
2. **实时状态只能查 Provider**（订单、物流、库存、退款、归属），不能从 RAG 或历史回复推断。
3. **LLM 不能自己宣称动作已成功**，回复必须以 ActionResult / 交接回执为准；退款/取消必须走 Policy + 审批。

---

## 1. 接手后的阅读顺序（别通读全仓库）

| 顺序 | 文件 | 读多少 |
| --- | --- | --- |
| 1 | `CLAUDE.md` | 全读（每次会话自动加载，这里只是确认） |
| 2 | `CARTCARE_PLAN.md` §3 状态表 + 当前任务在 §4 的定义 | 只读当前任务的详情 |
| 3 | 本文 §2、§6 | 环境与状态 |
| 4 | `docs/code-map.md` | **只在需要调用路径时**读 |
| 5 | `docs/architecture.md`、`docs/limitations.md` | 需要解释设计取舍或写报告时 |

**不要通读**：`cash/`（历史归档，只读）、`evaluation/reports/`（历史评测证据，按需引用）、`wiki/` 下非「重点代码」的文件（历史材料）、`docs/interview/`。

---

## 2. 环境

### 2.1 本机已实测的工具链

| 工具 | 版本 | 备注 |
| --- | --- | --- |
| Python | 3.12.3 | `pyproject.toml` 锁 `>=3.12,<3.13`；**不做 3.14 兼容** |
| uv | 0.12.19 | CI 里固定同一版本 |
| Node | v24.12.0 | 跑 `tests/*.cjs`；无 npm 依赖，零构建 |
| Docker | 29.8.2 | Redis / Chroma 容器；本机是 Windows，CI 是 Linux |
| 宿主 | Windows + PowerShell（Git Bash 也可） | 脚本与路径要两边都能跑，不依赖 CRLF/LF 转换 |

依赖真相是 `pyproject.toml` + `uv.lock`（`uv lock --check` 当前 53 packages）。`requirements.txt` / `requirements-dev.txt` **只是** Dockerfile / CI / pip 的兼容入口，别在那里加依赖。

### 2.2 依赖服务

| 服务 | 本地地址 | 说明 |
| --- | --- | --- |
| Redis | `127.0.0.1:6379`（compose 变量 `REDIS_PORT`，本机历史上用过 `16379`） | 工作记忆、会话摘要、PendingAction、检查点、离线意图标签 |
| Chroma | `127.0.0.1:8001` | 映射到容器 `8000`。**只能用 `chromadb.HttpClient`**，禁止 `PersistentClient` 或嵌入式回退；连不上要明确失败 |
| Prometheus | `127.0.0.1:9090` | 本地跑 demo 时设 `PROMETHEUS_PORT=0` 关掉 |

真实 Redis / Chroma 的测试是 **opt-in**：`CARTCARE_TEST_LIVE_MEMORY=1`、`CARTCARE_TEST_LIVE_ACTIONS=1`、`CARTCARE_RUN_CHROMA_HTTP_TEST=1`。基础 CI 不需要任何模型密钥。

### 2.3 环境变量与 `.env`

- `.env` **存在**于工作副本，但被 `.gitignore` 忽略，`settings.json` 也禁止读取。**不要读、不要打印、不要提交**，需要知道变量名就看 `.env.example`。
- 新名称统一 `CARTCARE_*`；旧 `ECHOMIND_*` 只作为回退（`core/env.py` 的 `compat_env`）。不要再新增 `ECHOMIND_*`。
- 关键变量：`ANTHROPIC_API_KEY`、`ANTHROPIC_MODEL`、`ANTHROPIC_BASE_URL`、`REDIS_URL`、`CHROMA_HOST`、`CHROMA_PORT`、`CARTCARE_BUSINESS_FIXTURE`、`CARTCARE_AUTH_MODE`、`CARTCARE_SKILLS_DIR`、`APP_ENV`、`API_HOST`。

### 2.4 环境坑（都已实际踩过，不是猜测）

1. **Claude Code / Agent shell 会注入 `ANTHROPIC_BASE_URL=http://127.0.0.1:15721` 和 `ANTHROPIC_AUTH_TOKEN`**。`api/main.py` 用 `load_dotenv()`，它**不覆盖**已存在的变量，于是请求打到本地代理，报 `model not found: deepseek-flash`。这不是项目缺陷。从 Agent shell 启动时要用 `env -u ANTHROPIC_BASE_URL -u ANTHROPIC_AUTH_TOKEN`，或者直接用 `scripts/start_demo.py`（`demo/local_env.py:server_env()` 会主动 pop 掉这两个变量）。用户自己的 PowerShell 没有这个问题。
2. **`.env` 里的 `REDIS_URL` 密码不一定匹配本地 `cartcare-redis` 容器**。容器接受 compose 默认值（`redis://:cartcare123@127.0.0.1:16379/0`），`.env` 的值可能报 `AuthenticationError`。`demo/local_env.py:local_redis_url()` 会跨端口×凭据探测，别自己硬编码。
3. **Windows 端口排除**：6379/6380 可能被系统保留。用 `REDIS_PORT=16379` 启动，并把 `REDIS_URL` 端口同步改掉。
4. **Docker 拉 `python:3.12-slim` 超时**是 Docker Hub 网络/代理问题，不是 Dockerfile 错误；可以先用本地 uvicorn 路径。
5. **`pytest` 缓存与 uv 缓存都在 `cash/cache/`**（`pyproject.toml` / `pytest.ini` 配置），删掉会自动重建，不影响版本库。

### 2.5 真实模型调用

只有任务明确允许时才能调用。**调用前在报告里写明预算上限，并累计记账**（用 `evaluation/h2_3/real_model.py` 的 `BudgetLedger` / `BudgetedClient`）。出现安全违规、状态污染、预算超限、证据异常时立即停止并保留现场。

---

## 3. 目录与文件地图

### 3.1 根目录

| 路径 | 是什么 | 什么时候动 |
| --- | --- | --- |
| `CLAUDE.md` | 稳定协作规则（会话流程、架构原则、测试/安全/Git 规则、状态定义） | 规则本身变化时（罕见） |
| `CARTCARE_PLAN.md` | 时间盒、能力地图、任务状态表、任务定义、REPORT 模板 | **只改状态表「状态」「REPORT」两列**；改任务定义要先征得用户同意 |
| `AGENTS.md` | 本文：给接手 Agent 的地图与环境 | 环境/结构/状态大改时 |
| `README.md` | 对外的首屏：定位、能力地图、实测结果、Demo、快速开始、已知限制 | 定位、指标或启动方式变化时 |
| `pyproject.toml` / `uv.lock` | 依赖与工具链真相 | 加依赖时（同步 `uv lock`） |
| `requirements.txt` / `requirements-dev.txt` | Docker / CI / pip 兼容入口 | 一般不动 |
| `pytest.ini` | `testpaths = tests`、`pythonpath = .`、缓存目录 | 一般不动 |
| `.gitattributes` | 冻结评估资产的**字节级**保持（`-text` / CRLF） | 只有新增冻结证据时；改它会破坏 SHA256 校验 |
| `.gitignore` | 忽略 `data/`、`logs/`、`.env`、`cash/` 缓存与凭据 | 谨慎 |
| `.env.example` | 变量模板（不含真实密钥） | 新增环境变量时 |
| `settings.json` | Claude Code 权限白/黑名单：禁止 commit/push/merge/reset/tag，禁止读 `.env` | 一般不动 |
| `Dockerfile` | 多阶段：`base` → `dependencies` → `production`（非 root `cartcare`）→ `development`（含 pytest） | 依赖或运行时变化时 |
| `docker-compose.yml` | `redis` / `chromadb` / `prometheus` / `cartcare` / `nginx`，网络 `172.28.0.0/16` | 服务拓扑变化时 |
| `docker-deploy.sh` / `build-image.sh` / `run-image.sh` | 备份/恢复、构建与运行镜像的运维脚本（**Linux**） | 部署流程变化时 |

### 3.2 入口层：`api/`

| 文件 | 是什么 |
| --- | --- |
| `api/main.py` | 唯一的 FastAPI 应用。`lifespan` 里组装全部组件（SupportRuntime / MemoryManager / MCPToolManager / KnowledgeBase / PolicyEngine / ActionService / CheckpointService / PerformanceMonitor / SkillManager），以模块级全局变量持有。`_handle_chat()` 是 `/chat` 与 `/chat/stream` 共用的唯一 pipeline。 |

端点分组（都在 `api/main.py`）：

- 对话：`POST /chat`、`POST /chat/stream`（SSE）
- 页面：`GET /demo`、`GET /console`（两者共用 `_demo_page()`，票据 `?t=` 匹配时把凭据内联进 HTML）
- 健康：`GET /health`（liveness）、`GET /ready`（Redis ping + Chroma heartbeat，不调模型）
- 动作：`GET /actions`、`GET /actions/{id}`、`POST /actions/{id}/approve|reject|resume`
- 交接：`GET /handoffs`、`GET /handoffs/{id}`
- 检查点：`GET /checkpoints/{request_id}`、`POST /checkpoints/{request_id}/resume`
- 知识：`POST /search`、`POST /knowledge/add`、`POST /knowledge/upload`、`GET /knowledge/stats`
- 可观测：`GET /monitor`、`GET /metrics`、`GET /trace/tool/{request_id}`、`GET /trace/tools`、`GET /trace/view`（HTML）
- 技能：`GET /skills`、`POST /skills/reload`；`POST /eval/run` 已退役
- MCP 桥：`POST /internal/tool-call`（`require_admin` + `MCP_BRIDGE_TOOLS` 白名单）

权限约定：`require_admin` 用于 Trace / 监控 / 知识库；客户只能读自己的动作与检查点；评审员按 `review_customers` 收窄。

### 3.3 Agent 层：`agents/`

| 文件 | 是什么 |
| --- | --- |
| `agents/support_agent.py` | **生产路径**。`SupportRuntime.run` 每请求新建 `SingleSupportAgent`；`SingleSupportAgent.handle` 先走确定性门控（明确转人工 → 范围兜底 → 工具循环），最后做输出一致性检查与提示词回声拦截；`SupportResult` 是响应契约；`AllRoleSkills` 把 skills 按关键词注入同一个 Agent。 |
| `agents/agent_orchestrator.py` | 生产共享的工具循环与请求/响应类型。历史角色、Composer 和 Multi 调度器已迁到 `evaluation/legacy/agent_orchestrator.py`，不由主线导入。 |
| `agents/tools.py` | 工具注册表。`make_tool` + `build_shared_rag_tools` / `build_business_tools` / `build_action_tools` / `build_handoff_tools`；另有历史诊断类 helper（`inspect_request_context`、`build_diagnostic_plan`、`check_billing_fields` 等）。 |

### 3.4 Harness：`core/`

| 文件 | 是什么 |
| --- | --- |
| `core/tool_contract.py` | **统一工具契约**：严格 schema、`RiskLevel`(read/write/dangerous)、`RetryPolicy`（只有幂等只读工具允许重试，且超时后**不**重试——N11）、typed error（`error_code` / `retryable` / `suggested_action`）、结果截断、`execute_tool` 与审计 Trace。 |
| `core/harness.py` | `HarnessConfig`：6 个组件开关 + 预算参数。**默认全开；只有 `HarnessConfig.evaluation()` 能关**，在生产构造带关闭项会抛异常。 |
| `core/stop_reason.py` | `StopReason`：`completed` / `needs_clarification` / `awaiting_approval` / `budget_exhausted` / `unrecoverable_error` / `loop_detected`。 |
| `core/step_trace.py` | 按步 Trace 摘要（参数摘要、工具摘要、`new_model_step`）。不存 prompt、模型文本、原始 Memory。 |
| `core/context_budget.py` | 每轮上下文构成估算（system / 工具 schema / Memory / 对话 / 工具结果 / 检索片段）与按优先级压缩。 |
| `core/output_consistency.py` | 回答里的"已退款/已取消/已到账/已转人工"声明与本轮回执比对，不一致就改写并记 `consistency_warnings`。 |
| `core/scope_guard.py` | 确定性越界兜底（票务/代写代码/理财/医疗法律/代写文案）。只有**整条消息都没有电商诉求**才拦截，不是意图分类。 |
| `core/content_guard.py` | `instruction_hits()` 提示词注入检测（入库时拒绝、检索时标记）、`prompt_marker_hits()` 提示词回声拦截。 |
| `core/auth.py` | `Principal`、`AuthAdapter` 协议、`DenyAuthAdapter`（默认拒绝）、`DemoAuthAdapter`（回环 + 票据）。 |
| `core/checkpoint.py` | 审批检查点模型与服务（request/conv/user、动作状态、安全 steps、剩余动作）。 |
| `core/checkpoint_resume.py` | `CheckpointResumer`：审批后恢复执行、幂等回执、`execution_unknown` 处理。 |
| `core/handoff.py` | `HandoffService`：Principal/策略校验、按 subject/owner/conv/key + 消息 hash 幂等，**进程内**模拟交接记录。 |
| `core/stream_events.py` | `/chat/stream` 的进度事件出口；sink 异常吞掉，客户端断开不算业务失败。 |
| `core/skill_loader.py` | `SkillManager`：从 `CARTCARE_SKILLS_DIR` 加载 SKILL.md，按关键词匹配注入 system prompt。 |
| `core/model_observation.py` | ContextVar 记录 SDK 调用次数/usage/延迟/错误类型；不存 prompt 或隐藏推理。 |
| `core/llm_utils.py` | Anthropic 兼容响应的文本/工具调用提取。 |
| `core/env.py` | `compat_env()`：`CARTCARE_*` → `ECHOMIND_*` 回退。 |
| `core/intent_labels.py` | 离线意图标签，异步写 Redis（`CARTCARE_INTENT_LABELS=0` 可关）；**不参与**路由/工具/Policy/回复。 |
| `core/intent_recognizer.py` | 请求兼容所需的意图/紧急度枚举及结果类型；离线分类器已迁到 `evaluation/legacy/intent_recognizer.py`。 |

### 3.5 确定性业务层：`actions/` `policies/` `providers/`

| 文件 | 是什么 |
| --- | --- |
| `actions/service.py` | `ActionService`：创建/审批/拒绝/恢复/查询待审批动作，幂等键绑定、owner 校验、reviewer 范围。公开方法独立拒绝缺失 Principal 或无权限主体。 |
| `actions/models.py` | `ActionType` / `ActionStatus` / `PendingAction` / `ActionResult`。 |
| `actions/store.py` | `ActionStore` 协议 + `InMemoryActionStore`。 |
| `actions/redis_store.py` | `RedisActionStore`（`action:<id>` + `idem:<key>`，Lua 原子绑定）、`RedisCheckpointStore`（`checkpoint:<request_id>`）。前缀可配，无 TTL。 |
| `actions/executor.py` | `ActionExecutor`：唯一执行边界。 |
| `actions/backend.py` | `BusinessActionBackend` 协议 + `InMemoryBusinessActionBackend`（与 Provider 的 `InMemoryBusinessBackend` **共享同一份 state 和锁**）。 |
| `policies/engine.py` | `PolicyEngine`：退款/取消资格、金额上限、退款窗口、pending 视为活跃退款——基于 Provider 事实的确定性规则。 |
| `policies/models.py` | `RefundPolicyInput` / `CancelPolicyInput` / `PolicyDecision` / `PolicyDecisionType`。 |
| `providers/interfaces.py` | `BusinessBackend` + 五类 Provider 协议。 |
| `providers/implementations.py` | `ProductProvider` / `OrderProvider` / `InventoryProvider` / `LogisticsProvider` / `RefundProvider`，都先做 ownership 检查。 |
| `providers/mock_backend.py` | `InMemoryBusinessState` / `InMemoryBusinessBackend`：JSON fixture 驱动的**模拟**商城后端。 |
| `providers/models.py` / `errors.py` | 领域模型（订单/物流/库存/退款）与 typed errors（`NotFound` / `Unauthorized` / `Dependency` / `Data`）。 |
| `providers/fixtures/` | Provider 的数据 fixture（与 `tests/fixtures/` 下同名文件内容相同）。 |

### 3.6 RAG：`mcp/`（自研，**不是**官方 MCP SDK）

| 文件 | 是什么 |
| --- | --- |
| `mcp/knowledge_base.py` | `KnowledgeBase`：外部 Chroma `HttpClient`、版本化 collection、发布流程（publishing → 核验 chunk → ready）、`_eligible` 版本过滤、`UnsafeKnowledgeContent`。 |
| `mcp/rag_contract.py` | `KnowledgeDocument` / `ChunkMetadata` / `RetrievalHit` / `Citation` / `RetrievalStatus` 契约。 |
| `mcp/knowledge_embeddings.py` | 无依赖的字符 n-gram 词法向量（**生产默认检索**）。 |
| `mcp/tool_manager.py` | `MCPToolManager`：query 改写、HTTP 检索、去重、重排（`RerankResult` 带真实状态）、熔断、fallback、统计。 |
| `mcp/seed_demo_knowledge.py` | 初始化/显式重建演示知识库集合。 |
| `mcp/default_knowledge_asset.py` / `default_knowledge_publication.py` | 已批准种子资料的字节校验与离线发布维护工具（不匹配就 fail closed，不改写数据）。 |
| `mcp/knowledge_assets/` | `default_business_v1.json` + `.approval.json`（被 `.gitattributes` 锁定字节，**不要格式化**）。 |

### 3.7 Memory：`memory/`

| 文件 | 是什么 |
| --- | --- |
| `memory/conversation_memory.py` | `MemoryManager`：Redis 原始轮次 + 会话摘要（15 条触发压缩到最近 5 条）、Chroma 长期记录（按 user/source/type/有效期过滤）、`add_message_once()` 的 `wm:once:` 幂等标记、`readiness()`。 |
| `memory/policy.py` | 从用户原话**确定性**提取订单号、明确回复偏好、有限政策主题；不做自由抽取。 |

### 3.8 可观测：`monitor/`

| 文件 | 是什么 |
| --- | --- |
| `monitor/performance_monitor.py` | `PerformanceMonitor` + `AnomalyDetector`：成功率/延迟/告警/建议。`supports_routing=False`——单 Agent 下路由指标记 N/A，不要伪造。 |

### 3.9 历史评测地图（已归档，以下均为快照内路径）

| 路径 | 是什么 |
| --- | --- |
| `evaluation/runtime.py` | `EvaluationRuntimeFactory`：每轮独立 Runtime、模拟业务 state、ActionService/Store、RAG 管理器。**不会**回退到聊天 Runtime。 |
| `evaluation/scripted_model.py` | `ScriptedModel`：JSON 脚本化的假 Anthropic 模型，用于确定性多轮工具调用。 |
| `evaluation/fault_injection.py` | `FaultInjector` / `ToolFault`：超时、参数错误、未找到、依赖失败、第 N 次失败。只在评测里包裹工具。 |
| `evaluation/trajectory.py` | `TrajectoryRecorder`：录制/回放稳定轨迹；`pass@k` / `pass^k`。 |
| `evaluation/run_harness_eval.py` | H2-2 runner：回放、故障注入、轨迹打分、pass@runs / pass^runs。 |
| `evaluation/h2_3/` | 180 条规模化评测集：`cases.json`、确定性 runner（`run_suite.py`）、真实模型层（`real_model.py`，含预算账本）、`rag_stub.py`。 |
| `evaluation/h2_4/` | 裸基线：`profile.py` 定义 6 个消融臂（full / bare / no_guardrails / no_error_feedback / no_context_compression / no_loop_control），`metrics.py` 统计 policy 拦截、已执行违规、overclaim。 |
| `evaluation/h2_5/` | 语义检索对比：预计算 bge 向量、`LookupEmbedding`、BM25+RRF hybrid、B0/semantic/hybrid 三组。 |
| `evaluation/h3_2/` | 结构化错误回传的开/关恢复率对比（确定性恢复探针）。 |
| `evaluation/h3_3/` | 上下文压缩开/关的 token 与成功率对比。 |
| `evaluation/h3_6/` | 24 条复合售后用例、逐诉求评分（`composite.py`）、确定性 runner 与真实模型消融 runner。 |
| `evaluation/h6_2/` | 37 条提示词注入对抗集，确定性 runner + 真实模型 runner。 |
| `evaluation/h6_4/` | 流式捕获与真实模型 SSE 联调。 |
| `evaluation/rag_quality/` | 冻结的检索数据集 v1/v2、dev 校准、阈值扫描 —— **冻结资产，不要改**（`tests/test_rag_frozen_v2.py` 校验哈希）。 |
| `evaluation/answerability/` | 答案边界数据集与人工复核材料（同样冻结）。 |
| `evaluation/reports/` | 历史评测证据，**只读**；新结果放新目录，不覆盖旧报告。 |
| 其他顶层脚本 | `run_system_eval.py`（确定性组件回放）、`run_baseline.py`（真实 HTTP 基线）、`run_support_regression.py`、`run_support_memory_acceptance.py`、`run_topology_comparison.py`（历史 Multi 对比）、`evaluator.py`（历史在线评测实现，接口已退役） |

**证据层级**（不要在报告里混为一谈）：Fake SDK / 单元测试 < 录制回放 < 真实 Redis/Chroma < 真实模型 < 真实模型 HTTP E2E。

### 3.10 演示与前端：`demo/` `scripts/`

| 文件 | 是什么 |
| --- | --- |
| `demo/static/index.html` | 用户端 `/demo` 页面外壳 |
| `demo/static/console.html` | 商家端 `/console` 页面外壳（概览/审批/轨迹/知识库四页签） |
| `demo/static/app/core.js` | DOM 助手、HTTP/SSE、凭据注入，挂 `globalThis.CartCare` |
| `demo/static/app/customer.js` | 对话卡片、动作卡、引用、执行证据，挂 `CartCareDemo` |
| `demo/static/app/console.js` | 商家端渲染与接线，挂 `CartCareConsole`；只调既有接口，**不做乐观更新** |
| `demo/static/style.css` / `scenarios.json` | 共用设计 token；演示场景按钮的输入 |
| `demo/prepare.py` / `prepare_h5_3.py` | 生成"当天"的演示业务 fixture（退款窗口重新计时） |
| `demo/local_env.py` | 回环 demo 环境：探测 Redis（端口×凭据）、剥离 `ANTHROPIC_*` 泄漏、拼子进程 env |
| `demo/print_credentials.py` | 生成一次性 Bearer token（进程退出即失效） |
| `demo/preflight_h5_3.py` | 仍在使用的 Demo 预检；历史 `build_demo_evidence.py` 已随截图证据归档 |
| `scripts/start_demo.py` | **推荐的一键本地演示**：起容器 → 生成 fixture → 签发凭据 → 起 uvicorn → 等 `/ready` → 打开 `/demo`（与 `/console`）；日志写 `logs/start_demo-*.log` |
| `scripts/start_demo.cmd` | Windows 双击入口 |

前端约束：零依赖、零构建；所有模型/工具文本用 `textContent` 渲染，不执行 HTML；页面里没有 Policy 实现，也不执行动作。

### 3.11 Skills：`skills/`

`general_customer_service` / `technical_support` / `billing_support` 三个 `SKILL.md`，启动时加载、按关键词匹配注入 system prompt（默认总预算 5000 字符、单个 3200 字符）。Skills 只提供解释与参数收集指导，**不能**替代 Provider 事实、Policy 或审批。`skills/README.md` 是说明。

### 3.12 独立 MCP 网关：`mcp_server/`

官方 `mcp` SDK 的独立项目，**自己的 venv 和 `uv.lock`**，不在主 venv 里——因为官方 SDK 的顶层包名 `mcp` 与仓库自研 `mcp/` 冲突，还会把 starlette 升到 1.x。

- `cartcare_mcp/server.py`：FastMCP 暴露 9 个工具，描述里标风险等级
- `cartcare_mcp/bridge.py`：通过 `POST /internal/tool-call` 调应用（所以要先把 API 跑起来）
- `cartcare_mcp/smoke.py`：冒烟客户端；接入说明见 `docs/mcp-integration.md`

### 3.13 测试：`tests/`

74 个 `test_*.py` + 2 个 Node 测试（`demo_ui.test.cjs`、`console_ui.test.cjs`）。辅助文件：`conftest.py`（`authenticated_http` fixture）、`auth_helpers.py`（安装服务端身份）、`h4_2_child.py`（崩溃恢复的子进程）、`fixtures/`。

命名基本遵循 `<主题>` 或 `test_h<任务号>_<主题>.py`，例如 `test_h3_1_loop_control.py`、`test_h4_2_crash_recovery.py`。opt-in 的 live 测试会在 skip 原因里写清需要什么（真实 Redis / Chroma / 模型）。

### 3.14 运行期目录（**均被 gitignore**）

| 路径 | 内容 |
| --- | --- |
| `data/` | `demo_business_fixture.json`（演示业务数据）、`eval/`（H5-3/H6-1/H6-4 证据与 fixture）、`evaluation/`（T09 在线用例）、`chroma/`（compose 挂载点，当前为空） |
| `logs/` | 启动脚本与联调日志（`start_demo-*.log`、`h64-*.log`） |

**新克隆的仓库里这两处是空**：demo 前要 `uv run python -m demo.prepare`（或直接用 `scripts/start_demo.py`），知识库为空时用 `uv run python -m mcp.seed_demo_knowledge`。

### 3.15 文档与历史地图（旧 Wiki、报告、面试、截图和 cash 已归档）

`docs/`（当前有效文档）：

| 文件 | 内容 |
| --- | --- |
| `architecture.md` | 请求路径、Harness 七层、六项能力、边界、持久化、评测隔离 |
| `evaluation.md` | H2-3 / H2-4 / H2-5 / H3-6 指标与口径 |
| `operations.md` | Docker / 本地启动、环境变量、Demo Auth、健康检查、知识库、测试、常见问题 |
| `limitations.md` | 已知限制全表（身份、单实例、恢复、RAG、注入、可观测、评测口径、部署、运营台） |
| `mcp-integration.md` / `naming.md` / `streaming-protocol.md` | MCP 接入、命名迁移、SSE 事件协议 |
| `demo-script.md` / `demo-evidence/` | 演示脚本与真实截图证据页 |
| `CHANGELOG.md` | 每轮改动、验证结果、遗留问题、提交号（**每轮追加一节**） |
| `reports/<TASK-ID>.md` | 单任务完整证据，模板见 `CARTCARE_PLAN.md` §5 |
| `interview/` | 简历条目、五个工程故事、面试追问 |
| `engineering/A05-rag-evaluation.md` | 被测试锁定 SHA256，**不要动** |

`wiki/`：只有 `CartCare定位与技术亮点.md` 和 `重点代码.md` 是活文档；其余历史 Wiki 已归档到 `cash/wiki/`。

`cash/`：本机归档与缓存（`archive-20261025/` 有 `MANIFEST.md`）。**只读**——可以引用，不修改、不覆盖、不删除。归档不等于当前事实。

---

## 4. 可执行调用路径

```text
POST /chat
→ AuthAdapter → Principal（服务端身份）
→ MemoryManager.get_context（Redis 工作记忆 + Chroma 过滤后的长期记录）
→ SupportRuntime.run
→ SingleSupportAgent.handle
    ├ 明确转人工门控 → 直接建交接（0 次模型调用）
    ├ 范围兜底 core/scope_guard.py（整条越界才拦）
    └ BaseAgent._call_llm（最多 3 轮 / 8 步 / 60k token / 30s 单步超时）
        → agents/tools.py → core/tool_contract.py
            ├ RAG：mcp/tool_manager.py → mcp/knowledge_base.py（Chroma HTTP）
            ├ Providers：订单/物流/库存/退款/商品（ownership 检查）
            ├ actions.ActionService → policies.PolicyEngine → 需要时人工审批
            └ core/handoff.HandoffService（模拟交接）
    → core/output_consistency 一致性检查 / core/content_guard 回声拦截
→ Memory 回写 + 后台画像
→ ChatResponse + Trace（/trace/tool/{request_id}）
```

生产入口**不经过** Intent → specialist dispatch、supporting Agent 或 Composer。细节与每个任务的改动点见 `docs/code-map.md`。

---

## 5. 怎么跑

```bash
# 依赖与全量测试（当前实测：pytest 926 passed / 12 skipped；Node 28 passed；uv lock --check 53 packages）
uv sync --dev
uv lock --check
uv run python -m pytest -q
node --test tests/demo_ui.test.cjs tests/console_ui.test.cjs
git diff --check

# 一键本地演示（推荐；会起容器、生成 fixture、签发凭据、打印带凭据链接）
uv run python scripts/start_demo.py            # /demo
uv run python scripts/start_demo.py --open-console   # /demo + /console
```

跑起来之后：`/demo`（用户端）、`/console`（商家端）、`/trace/view`（admin 轨迹页）、`/docs`（OpenAPI）。`/health` 只表示进程存活，`/ready` 才检查 Redis/Chroma。

单独跑服务（Docker 依赖已起）：

```bash
uv run python -m demo.prepare
export CARTCARE_BUSINESS_FIXTURE="$(pwd)/data/demo_business_fixture.json"
uv run python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

以下为快照中的历史评测入口，当前仓库不提供这些模块；独立恢复方法见 `docs/evaluation.md`：

```bash
uv run python -m evaluation.run_system_eval                 # 确定性组件回放
uv run python -m evaluation.run_harness_eval                # 回放 / 故障注入 / 轨迹打分 / pass^k
uv run python -m evaluation.h2_3.run_suite   --output <新路径>   # 180 条确定性套件（0 次模型调用）
uv run python -m evaluation.h3_6.run_composite --output <新路径> # 24 条复合用例（确定性）
uv run python -m evaluation.h6_2.run_adversarial --out <新路径>  # 37 条对抗集（确定性）
```

> ⚠️ **这些 runner 的默认输出会覆盖已封存的证据**（`evaluation/reports/H2-3/report.json`、`H3-6/composite.json`、`H6-2/adversarial.json`）。按 `CLAUDE.md` §10，历史报告原样保留、新结果放新目录，所以复跑时**一定要显式传 `--output` / `--out`**。

真实模型 runner（`h2_3/real_model.py`、`h2_4/run_baseline.py`、`h3_6/run_ablation.py`、`h6_2/run_real_adversarial.py`）**必须先拿到用户授权并写明预算**。

---

## 6. 当前状态（2026-11-16，HEAD `5b4711a`）

### 6.1 任务表快照

| 阶段 | 任务 | 状态 |
| --- | --- | --- |
| G0–G6 | H0-1、H1-1、H2-1 ~ H2-5、H3-1 ~ H3-6、H4-1 ~ H4-3、H5-1 ~ H5-4、H6-1、H6-2、H6-4 | `done` |
| G6 | H6-3（多模型对比与成本优化） | `cut` |
| G7 | **H7-1**（`GET /actions`、`GET /handoffs`）、**H7-2**（`/console`） | **`verify`**，等用户确认后由用户置为 `done` |

**只有用户能设 `done` 或 `cut`。** 新任务要先在 `CARTCARE_PLAN.md` §4 定义，且改任务定义需要用户同意。

### 6.2 最近提交

```text
5b4711a feat(h7-2): add the merchant console
e3d7548 feat(h7-1): add read-only approval and hand-off queues
0a3ff36 fix(demo): retire the empty state after the first turn
c0e81c6 feat(demo): redesign the customer page as a conversation-first UI
723c08f fix(demo): stop credentials injection from aborting page initialisation
```

### 6.3 已知限制（摘要，全表见 `docs/limitations.md`）

- 身份是演示模型；商城/支付/交接都是模拟后端，业务表在进程内存，重启从 fixture 重建。
- Redis 锁、Memory 锁都是**进程内**锁，单实例可靠；多 worker 并发不在承诺内。
- 动作/检查点无 TTL、无定时清理；`execution_unknown` 不自动重放。
- 生产检索仍是字符 n-gram 词法基线（阈值 0.35）；H2-5 的语义/hybrid 实验**没有**在 Recall@5 上赢，生产未切换。
- Trace 是进程内有界队列，重启丢失；`GET /handoffs` 读的也是进程内记录。
- `/actions` 在 Redis 上是 `SCAN` + 过滤（`_SCAN_CAP=5000`），无游标分页。
- 范围兜底是词表 + 否定规则；"缺参数不猜"只覆盖聚合指令（所有/全部/每个/都）。

### 6.4 已知文档漂移（尚未修，接手时可以顺手报告）

1. `evaluation/README.md` 末尾指向 `../docs/project-organization.md`，该文件已归档到 `cash/`，链接是死的。
2. `docs/code-map.md` 第 131 行仍写 `demo/static/demo.js`，但该文件已拆成 `demo/static/app/core.js` + `app/customer.js`。

---

## 7. 改动约定（`CLAUDE.md` 的操作要点，浓缩版）

1. **一次只做一个任务**，做完写 `docs/reports/<TASK-ID>.md`、把状态改成 `verify`，然后**停止**，不自动开始下一个。
2. **先红后绿**：先写能复现问题的失败测试，再做最小修复。不准用 skip、删断言、放宽阈值、改期望哈希或 Gold 标签来让测试变绿。
3. **没跑过的测试不能说通过**；跑不了要写清具体原因。
4. **不自动 commit / push / merge / rebase / reset / tag**。在报告里给一行建议提交信息，由用户执行。
5. **`CARTCARE_PLAN.md` 只改状态表的「状态」「REPORT」两列。**
6. **范围纪律**：只做当前任务；发现范围外的问题只报告，不顺手重构、不加依赖、不换框架。
7. **不读、不打印、不提交 `.env` 或任何密钥**。
8. 改 CI workflow 时提醒用户先在分支验证再合入 `main`。

---

## 8. 本次交接的验证记录

本文件写作时在 `5b4711a` 上实际运行：

| 命令 | 结果 |
| --- | --- |
| `uv lock --check` | Resolved 53 packages |
| `uv run python -m pytest -q` | **926 passed, 12 skipped, 1 warning**（38.34s） |
| `node --test tests/demo_ui.test.cjs tests/console_ui.test.cjs` | **28 passed, 0 failed** |
| `git status` | 干净 |

12 条 skip 全部是 opt-in 的真实 Redis / Chroma 测试（需要 `CARTCARE_TEST_LIVE_*` 等环境变量）。这些数字**不**代表真实模型质量，也不代表生产 SLA。

---

## 9. 交接检查表

接手后按顺序确认：

- [ ] `git rev-parse HEAD` 与 `git status` 和本文 §6 一致；**保留所有未提交改动**，不 reset / checkout 覆盖 / clean。
- [ ] `uv run python -m pytest -q` 能跑到 §8 的计数。
- [ ] 需要跑 demo 时，用 `scripts/start_demo.py`，别手工拼 env（见 §2.4 的两个坑）。
- [ ] 读 `CARTCARE_PLAN.md` §3 决定下一个任务；H7-1/H7-2 在 `verify`，**不要自己置 `done`**。
- [ ] 涉及真实模型前，先拿到授权和预算上限，并记在报告里。
