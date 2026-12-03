# 运行与部署

## 一键本机 Demo

需要 Python 3.12、uv、Docker。默认 `--mode scripted` 不需要模型配置，也不读取 `.env`。脚本 SDK 只提供预设工具请求与中性文本；实际工具、Provider、Policy/HITL、Memory、Checkpoint 与 RAG 仍走主线实现。SDK 不替业务层制造成功回执，不代表模型质量。

```bash
uv sync --locked --dev --python 3.12
uv run python scripts/start_demo.py --open-console --open-trace
```

PowerShell 命令相同；也可双击 `scripts/start_demo.cmd`。默认启动器会：创建 UUID 标识的专属 Redis/Chroma 容器与网络（回环随机端口、无共享卷）→ 在忽略的 `data/demo/<run_id>/` 生成当天 fixture → 签发临时身份 → 启动回环 API → 等待 `/ready` → 打开页面。它打印的链接包含本次 Demo 凭据，不要分享。

在全新签出验证启动时，使用仓库内新建的虚拟环境和单独的 uv 缓存。首次安装需要访问锁文件中的依赖源。Docker Engine 需要能够启动 Redis 和 Chroma 依赖镜像，首次拉取镜像需要访问镜像仓库。验证时记录三个角色入口与 `/ready` 的结果，退出后按本轮 run_id 核对资源清理。

客户点击“新建对话”，选择演示用户 A（customer-1）或 B（customer-2）。每个对话固定用户并绑定其凭据。左侧切换时恢复消息、草稿和进度。客户可从输入框内的“演示场景”选择该身份的示例。scripted 模式输入只读，real 模式允许自由输入。手动客户凭据位于“连接设置”，身份仍由服务端验证。

对话列表和凭据保留在当前页面内存。刷新清空列表，新会话继续使用同一实例的业务数据。等待审批时到商家端处理，再回客户原对话查看进展或恢复处理。商家端使用独立审核员凭据读取分配范围内的审批和交接记录。开发者页通过管理员凭据读取受保护的 Trace API。三个启动链接各自只注入本页面所需的角色凭据。

场景、工具请求和 fixture 同源于 `demo/static/scenarios-v2.json`；11 个场景使用独立写订单，涵盖政策引用、订单、物流、库存澄清、退款、审批、规则拒绝、取消、归属保护、转人工和复合售后。归属保护场景位于用户 B 下。旧 `scenarios.json` 与 H5-3 fixture 保留兼容，不用于新启动器。

Ctrl+C 会先停止 API，再删除拥有匹配 run_id 标签的专属容器和网络；已有 Compose 服务不受影响。本次 fixture 与日志保留在忽略的 `data/demo/<run_id>/`、`logs/demo-<run_id>.log`。强制结束进程或 Docker 故障可能阻止清理，需核对精确名称及所有权标签后人工处理，不执行全局 prune 或 `down -v`。

```bash
# 默认模式，只打印链接，不打开浏览器
uv run python scripts/start_demo.py --no-browser --port 8010
# 自行准备的专属、空闲 Redis/Chroma；不会探测或清理这些服务
uv run python scripts/start_demo.py --no-docker --redis-url redis://127.0.0.1:16380/0 --chroma-port 18002 --no-browser
```

scripted 模式的 `--no-docker` 必须显式指定回环 `--redis-url` 与 `--chroma-port`，可选 `--chroma-host`；不能指向已有业务环境。动作/检查点前缀独立，但 Memory 与知识集合仍要求专属服务。子进程屏蔽继承的模型/业务配置，并拒绝凭据文件和非指定回环连接；不会在依赖失败时回退到真实模型或共享服务。已有 API 占用端口时明确失败，用户另选端口。

### 显式真实模型模式

用户自行从 `.env.example` 准备本机 `.env`，配置 `ANTHROPIC_API_KEY`、`ANTHROPIC_MODEL`、`ANTHROPIC_BASE_URL`，再执行：

```bash
uv run python scripts/start_demo.py --mode real --open-console
```

模型采用 Anthropic 兼容协议。real 模式允许自由输入，每轮启动专属 Redis/Chroma，退出时先停止 API 再清理本轮容器和网络。子进程从本机 `.env` 只取模型配置项，存储端点由启动器指定。Docker 或依赖启动失败时终止启动。real 模式要求 Docker，`--no-docker` 和自定义 Redis/Chroma 端点仅用于 scripted 模式。

使用带预算的 DeepSeek Flash 验收入口时，指定账本路径：

```bash
uv run python scripts/start_demo.py --mode real --ledger data/demo/acceptance-usage.jsonl --open-console
```

账本累计最多 30 次 SDK 请求和 5 美元费用上界，包含客服和 RAG 调用。同一个账本只允许一个验收进程使用，重启后继续记账。传输失败保留全额预留。Usage 缺失、格式无效或超出本次预留时，丢弃响应、停止当前轮的剩余工具，并停止该账本的后续模型请求。RAG 查询改写或重排遇到此类异常时也终止当前轮。重启时发现未结算的预留也会拒绝继续调用。保留现有账本供复查。本机配置和预算须在用户实际启动真实验收前确认，避免提交或输出凭据。

## 手工启动

先启动依赖：`docker compose up -d redis chromadb`。默认 Redis 宿主端口 6379，Chroma 8001。Windows 端口保留时，先设 `$env:REDIS_PORT='16379'` 再起 Redis。

需要业务聊天和审批时优先使用启动器配置临时身份。单独运行 uvicorn 默认拒绝业务请求，`/demo` 页面可打开并不代表已经获得客户权限。

bash 示例：

```bash
uv run python -m demo.prepare
export CARTCARE_BUSINESS_FIXTURE="$(pwd)/data/demo_business_fixture.json"
export REDIS_URL='redis://:cartcare123@127.0.0.1:6379/0'
export CHROMA_HOST=127.0.0.1 CHROMA_PORT=8001 PROMETHEUS_PORT=0
uv run python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

PowerShell：

```powershell
uv run python -m demo.prepare
$env:CARTCARE_BUSINESS_FIXTURE=(Resolve-Path data/demo_business_fixture.json).Path
$env:REDIS_URL='redis://:cartcare123@127.0.0.1:6379/0'
$env:CHROMA_HOST='127.0.0.1'
$env:CHROMA_PORT='8001'
$env:PROMETHEUS_PORT='0'
uv run python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

上面的 Redis 密码仅为 Compose 模板默认值，必须与用户自己的实例一致。不要通过重置已有数据卷来解决认证错误。`demo.prepare` 生成通用场景 fixture；新启动器使用 `demo.scenarios_v2.prepare` 生成匹配 v2 场景的 fixture。手工启动不会注入匹配模式/版本；页面会提示使用启动器加载预设，用户仍可自行配置身份并输入。

## Docker 部署

```bash
# 用户自行准备 .env；不能把本机数据或凭据复制进镜像
cp .env.example .env
docker compose up -d --build
curl -fsS http://127.0.0.1:8000/ready
```

Compose 包含 API、Redis、Chroma、Prometheus 和 nginx；生产镜像只复制运行模块，不包含测试、文档、独立 MCP SDK、本机运行数据或 `.env`。开发镜像使用 `--target development`，包含主项目测试依赖。

默认 `APP_ENV=production` 与 DenyAuthAdapter 不提供可登录的公共客服服务。生产接入需要实现并安装真实 AuthAdapter；本机 Demo Auth 需要同时满足 development、回环绑定/来源和服务端临时身份映射。不要为方便容器演示放宽这些检查。容器启动成功不能代替身份接入验收。

知识和 Memory 通过 Chroma HTTP 使用命名卷；不需要嵌入式 `data/chroma` 挂载。模拟业务默认读取镜像内 `providers/fixtures/`；要使用自定义动态 fixture，显式挂载该文件并设置 `CARTCARE_BUSINESS_FIXTURE`。示例 fixture 的历史订单日期不保证仍在退款窗口内，本机演示应重新准备当天 fixture。

应用健康检查用 `/ready`；nginx 使用镜像自带 wget 请求 `/health`。Prometheus 的独立 HTTP 端口和 API admin `/metrics` 是不同入口；当前模板未配置受保护 API 指标的抓取凭据，详见 [限制](limitations.md)。

## 配置与身份

| 变量 | 用途 |
| --- | --- |
| `ANTHROPIC_API_KEY`、`ANTHROPIC_MODEL`、`ANTHROPIC_BASE_URL` | 模型连接；仅用户本机或授权环境配置 |
| `REDIS_URL` | Memory、动作和检查点存储 |
| `REDIS_PORT`、`REDIS_PASSWORD` | Compose 宿主映射与 Redis 模板配置 |
| `CHROMA_HOST`、`CHROMA_PORT` | 外部 Chroma HTTP；本机通常 127.0.0.1:8001，容器内 chromadb:8000 |
| `CARTCARE_BUSINESS_FIXTURE` | 模拟业务输入；未设置时使用 providers fixture |
| `CARTCARE_AUTH_MODE`、`APP_ENV`、`API_HOST` | AuthAdapter 模式与回环 Demo 约束 |
| `CARTCARE_DEMO_CREDENTIALS` | 服务端临时 Bearer 身份映射；不写入版本库 |
| `CARTCARE_DEMO_MODE`、`CARTCARE_DEMO_LAUNCH` | 启动器内部模式与一次性票据/页面元数据；不要复制到公共配置或日志 |
| `CARTCARE_SKILLS_DIR`、`CARTCARE_SKILLS_MAX_PROMPT_CHARS` | 指导材料与总预算 |
| `CARTCARE_TOOL_TRACE_MAX`、`PROMETHEUS_PORT` | Trace 容量与可选监控端口；0 关闭独立端口 |
| `CARTCARE_ACTION_PREFIX`、`CARTCARE_CHECKPOINT_PREFIX` | 隔离动作/检查点命名空间 |
| `CARTCARE_INTENT_LABELS` | 离线标签开关；不参与聊天决策 |

新部署使用 `CARTCARE_*`；`core/env.py` 仍为现有配置保留 `ECHOMIND_*` 回退，不新增旧前缀。旧 Compose service/container/network 名称的 echomind 对应 cartcare；旧数据迁移前先备份，不删除共享卷，不直接执行 `down -v`。

## 知识与健康

首次打开空知识集合会验证正式资产并加载获批种子；可单独检查：

```bash
uv run python -m mcp.seed_demo_knowledge --check-assets
uv run python -m mcp.seed_demo_knowledge
```

非空集合的 `--reset` 需要停写、备份及 `--backup-file` 校验。不能为了演示格式化种子或修改批准哈希。

`/health` 表示进程组件已初始化；`/ready` 检查 Redis ping 与 Chroma heartbeat，不调用模型。它们不验证真实模型可用、业务表完整恢复或所有知识条目的有效性。

## 常见问题

- scripted 模式清除继承的模型/业务配置，不读取 `.env`。real 模式会移除 Agent shell 的 `ANTHROPIC_BASE_URL` / `ANTHROPIC_AUTH_TOKEN` 继承值，使用用户本机配置；不要在报告里打印完整环境。
- Redis 认证失败：核对实际实例、端口和凭据；只有 real 模式沿用本机端口/凭据探测，scripted 不自动选择共享实例，不通过清库修复。
- Windows 6379/6380 被排除：选未占用端口，例如 16379，并同步 REDIS_URL。
- Docker Hub 元数据/鉴权超时：基础镜像未下载，不能声称应用镜像已构建。修复用户网络后重试；保持 Python 3.12，不为绕过网络换到其他运行版本。
- 固定网络 172.28.0.0/16 与已有网络重叠：先辨明归属，不自动删除其他网络或数据卷。
- 新会话不重置模拟业务 state；重复退款/取消会触发幂等或 Policy。重置演示须由用户有意识地重启隔离实例。

备份入口为 `docker-deploy.sh backup` / `restore`，使用 cartcare 容器名；恢复是覆盖操作，执行前确认目标。更多验证见 [测试](testing.md)、[API](api.md)、[MCP](mcp-integration.md) 与 [限制](limitations.md)。
