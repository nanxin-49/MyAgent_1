# AGENTS.md — CartCare 项目地图

协作、安全、测试与 Git 规则见 [CLAUDE.md](CLAUDE.md)。本文只说明当前项目、环境与文件职责，不重复维护规则。事实以可执行代码与实际验证为准；历史材料不是当前运行状态。

## 从哪里开始

1. 读用户当前请求和 `CLAUDE.md`，运行 `git status`、`git rev-parse HEAD`；保留未提交改动。
2. 根据任务查看 [架构与代码地图](docs/architecture.md)、[运行](docs/operations.md)、[API](docs/api.md) 或 [测试](docs/testing.md)，不通读历史归档。
3. `CARTCARE_PLAN.md` 暂留原历史任务定义/状态，H7-1/H7-2 仍待用户验收；不作为自动推进队列，不自行修改定义或置 done/cut。

## 项目与环境

CartCare 是自研 Harness 与一个电商客服 Agent。商城、支付、退款执行和人工交接均为模拟后端。生产链路保持 Single Support Agent + Tools，不恢复旧 Multi-Agent。

| 项 | 当前约束 |
| --- | --- |
| Python / uv | Python 3.12；依赖真相 `pyproject.toml` + `uv.lock`，CI 固定 uv 0.12.19 |
| 前端 | 原生 JS，无构建与 npm 依赖；Node 24 跑桌面 Demo 的 UI 测试 |
| 服务 | Redis 与外部 Chroma HTTP；禁止嵌入式 Chroma fallback |
| 模型 | Anthropic 兼容；示例模型 deepseek-flash，真实调用需用户另行授权 |
| 主入口 | `api/main.py:app`；`/demo` 客户端，`/console` 商家端，`/dev/trace` 开发者界面及管理员 Trace API |
| 身份 | 服务端 Principal；默认拒绝，本机启动器签发回环临时身份 |
| 工具缓存 | pytest `.pytest_cache/`；uv 默认缓存；旧 cash 忽略文件不自动清理 |

`.env` 与凭据不读、不打印、不提交；变量名看 `.env.example`。启动器默认 scripted，无模型密钥、不读 `.env`、使用本次专属 Redis/Chroma；只在显式 `--mode real` 时沿用用户本机模型配置。配置与清理语义见 [运行说明](docs/operations.md)。

## 目录职责

| 位置 | 用途 |
| --- | --- |
| `api/` | FastAPI 装配；chat 与 SSE 同一 pipeline |
| `agents/` | SingleSupportAgent、共享工具循环和注册表；旧类不在主线 |
| `core/` | Harness、Principal、Tool Contract、预算、输出检查、Trace、恢复与流事件 |
| `actions/`、`policies/`、`providers/` | 确定性业务执行、Policy/HITL、归属和模拟 Provider state |
| `providers/fixtures/` | 运行必需的模拟业务输入，不是历史实验数据 |
| `mcp/` | 自研知识库/工具管理层；正式种子与 approval 字节保护必须保留 |
| `memory/` | Redis 工作记忆/摘要、Chroma 长期记录与确定性记忆策略 |
| `monitor/` | 运行观测；单 Agent 路由指标为 N/A |
| `demo/`、`scripts/` | 零构建客户、商家和开发者页面，本机启动、动态 fixture、临时身份和预检 |
| `demo/scenarios_v2.py`、`demo/scripted_client.py`、`demo/scripted_runtime.py`、`demo/isolated_services.py` | v2 场景/fixture 同源、脚本 SDK、安全启动与专属依赖；生产 uvicorn 不安装脚本 SDK |
| `mcp_server/` | 官方 MCP SDK 独立 uv 项目、独立 venv/锁；通过 HTTP 窄桥调应用 |
| `skills/` | 启动时加载的解释/参数收集指导，不代替事实、Policy 或审批 |
| `tests/` | 主线回归；辅助模型/状态在 support，最小输入在 fixtures |
| `config/` | nginx / Prometheus 配置 |
| `docs/` | 架构、运行、API/MCP/SSE、测试、限制及简短归档定位 |

`requirements*.txt` 是 Docker/pip 兼容入口，不在那里新增依赖。`.gitattributes` 保护正式知识种子原字节；不可格式化或改期望哈希。

## 最短执行路径

```text
Principal → Memory → SupportRuntime → SingleSupportAgent
  → 明确人工/越界门控，或 BaseAgent 工具循环
  → Tool Contract → RAG / Provider / Policy / ActionService / Handoff
  → Output Consistency → Memory 回写 / Trace → JSON 或 SSE
```

实时状态只查 Provider；退款/取消走 Policy 与必要审批；模型成功宣称必须以 ActionResult/交接回执为准。模拟 backend 的读写共享 state。Redis 保存动作与检查点，Trace/交接仍是内存记录，当前只承诺单实例。

## 常用命令

```bash
uv sync --locked --dev --python 3.12
uv lock --check
uv run --no-sync python -m pytest -q
node --test tests/demo_ui.test.cjs tests/console_ui.test.cjs
git diff --check
uv run python scripts/start_demo.py --open-console
```

Demo 命令默认生成 fixture、临时凭据并运行脚本模型；正常退出清理本次专属容器和网络，保留忽略的 fixture/日志。真实模型只有显式 `--mode real` 才启用；Agent 不因命令列在此处而获得模型授权。真实 Redis/Chroma 测试 opt-in，隔离要求见 [测试说明](docs/testing.md)。MCP 必须在 `mcp_server` 目录运行，不能在主 venv 安装官方 `mcp`。

## 历史与维护记录

实验、原始结果、旧 Wiki、任务/面试报告与历史归档已移出主线；定位见 [归档说明](docs/evaluation.md)。不恢复整个研发过程，不创建仓库内 archive，也不清理忽略规则下的本机数据。

本次整理按批准阶段执行，维护报告位于仓库外 `CartCare-archives/c886c89-mainline-cleanup/phaseN/`。不要把未运行的测试、真实模型质量、Docker 构建、远程 CI 或浏览器人工验收写成通过。当前分支、HEAD 与验证计数每次读取实际记录，不在交接书里维护过时快照。
