# CartCare

自研 Agent Harness 与一个电商客服 Agent。商城、支付、退款执行和人工交接使用明确标注的模拟后端。

CartCare 将模型工具调用与确定性业务控制接成同一条链路：政策问答查 RAG，实时订单/物流/库存查 Provider，退款与取消走 Policy、人工审批和幂等控制。回答里的执行结果必须有回执。

## 本地演示

需要 Python 3.12、uv、Docker；Node 24 用于前端测试。依赖以 `pyproject.toml` 与 `uv.lock` 为准。

```bash
uv sync --locked --dev --python 3.12
uv run python scripts/start_demo.py --open-console --open-trace
```

默认是无密钥的 **scripted 模式**。预设脚本生成模型工具请求，再由实际 Agent Runtime、Provider、Policy、Redis 与 Chroma 执行。此模式用于验证应用链路。用户端从五组演示场景选择预设输入。

启动器生成当天业务 fixture 与临时身份，创建本次专属 Redis/Chroma，并打印客户 `/demo`、商家 `/console` 和开发者 `/dev/trace` 的独立链接。链接包含各页面的临时权限，仅供本机使用。Ctrl+C 停止 API 并清理本次专属容器和网络。真实模型需要显式传 `--mode real` 并自行配置。 [运行与部署](docs/operations.md)

## 可观察的业务链路

按场景操作与核对结果见 [Demo 演示指南](docs/demo.md)。

- 单个 Support Agent 按需调用工具；有轮次、步数、token、超时与循环限制。
- RAG 只提供相对稳定的政策知识，带版本、状态与引用；使用外部 Chroma HTTP。
- 服务端 Principal 决定身份与权限，Provider 检查客户归属。
- ActionService / PolicyEngine / HITL 控制退款、取消及恢复；Redis 保存动作、检查点和 Memory。
- Trace、输出一致性检查与 SSE 展示实际进度和逐动作回执。
- 用户端与商家端调用同一套 API；官方 MCP SDK 网关保持独立环境。

```mermaid
flowchart LR
    Client --> API[FastAPI + Principal]
    API --> Memory[Redis / Chroma Memory]
    Memory --> Agent[Single Support Agent]
    Agent --> Tools[Tool Contract / Runtime]
    Tools --> RAG[Versioned knowledge]
    Tools --> Providers[Business facts]
    Tools --> Actions[Policy / HITL / ActionService]
    Agent --> Output[Consistency / Trace / SSE]
```

## 验证

```bash
uv lock --check
uv run python -m pytest -q
node --test tests/demo_ui.test.cjs tests/console_ui.test.cjs
git diff --check
```

默认回归使用假模型，不需要模型密钥；真实 Redis/Chroma 测试单独 opt-in，真实模型调用须单独授权。测试矩阵、证据层级和独立 MCP 检查见 [测试说明](docs/testing.md)。

## 范围与限制

这是可运行的演示应用，不是生产客服平台。模拟业务状态在进程内；恢复保证针对单实例；Trace/交接记录重启丢失；默认检索为字符 n-gram 词法向量。详情见 [已知限制](docs/limitations.md)。

实验工具、固定实验集、原始 JSON/JSONL、历史任务报告与旧 Wiki 已从主线移出。应用及默认测试不依赖它们；[归档定位](docs/evaluation.md) 说明原始证据的保存与获取边界，不代表当前模型质量测量。

| 文档 | 内容 |
| --- | --- |
| [架构](docs/architecture.md) | 调用路径、模块职责、业务边界与恢复 |
| [运行与部署](docs/operations.md) | 本机 Demo、Docker、配置与故障处理 |
| [API](docs/api.md) | 权限、核心端点与回执 |
| [MCP 接入](docs/mcp-integration.md) | 独立 SDK 网关 |
| [SSE 协议](docs/streaming-protocol.md) | 进度事件、答案与断连语义 |
| [测试](docs/testing.md) | 回归矩阵、真实服务与验证边界 |
| [限制](docs/limitations.md) | 当前承诺与已知缺口 |

贡献前阅读 [AGENTS.md](AGENTS.md) 的项目地图与 [CLAUDE.md](CLAUDE.md) 的协作规则。`CARTCARE_PLAN.md` 保留历史任务定义/状态，不是当前自动执行队列。
