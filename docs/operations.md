# 运行与部署

## 一键本机 Demo

需要 Python 3.12、uv、Docker。模型采用 Anthropic 兼容协议，示例模板为 deepseek-flash；模型是否可用由服务商与用户配置决定。

用户自行从 `.env.example` 准备本机 `.env`，填写自己的 `ANTHROPIC_API_KEY`、`ANTHROPIC_MODEL`、`ANTHROPIC_BASE_URL`；不要提交或在日志/报告中输出凭据。Agent 验证任务不得读取本机 `.env`，应使用隔离合成配置。

```bash
uv sync --locked --dev --python 3.12
uv run python scripts/start_demo.py --open-console
```

PowerShell 命令相同；也可双击 `scripts/start_demo.cmd`。启动器会：启动 Redis/Chroma → 生成当天 fixture → 签发临时身份 → 启动回环 API → 等待 `/ready` → 打开页面。它打印的链接包含本次 Demo 凭据，不要分享。

```bash
# 依赖已经由用户管理时，跳过容器启动；只打印链接，不打开浏览器
uv run python scripts/start_demo.py --no-docker --no-browser --port 8010
```

Ctrl+C 停止本次 API，依赖容器和数据保留。先停止旧 API 或选空闲端口；不要强制终止不属于本任务的进程。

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

上面的 Redis 密码仅为 Compose 模板默认值，必须与用户自己的实例一致。不要通过重置已有数据卷来解决认证错误。`demo.prepare` 生成通用场景 fixture；启动器使用 `demo.prepare_h5_3` 的退款/审批演示 fixture，两者都有独立回归保护。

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

- Agent shell 的 `ANTHROPIC_BASE_URL` / `ANTHROPIC_AUTH_TOKEN` 可能覆盖本机配置。启动器会移除这两项继承值；不要在报告里打印完整环境。
- Redis 认证失败：核对用户选择的实际实例、端口和凭据；启动器有本机端口/凭据探测，不通过清库修复。
- Windows 6379/6380 被排除：选未占用端口，例如 16379，并同步 REDIS_URL。
- Docker Hub 元数据/鉴权超时：基础镜像未下载，不能声称应用镜像已构建。修复用户网络后重试；保持 Python 3.12，不为绕过网络换到其他运行版本。
- 固定网络 172.28.0.0/16 与已有网络重叠：先辨明归属，不自动删除其他网络或数据卷。
- 新会话不重置模拟业务 state；重复退款/取消会触发幂等或 Policy。重置演示须由用户有意识地重启隔离实例。

备份入口为 `docker-deploy.sh backup` / `restore`，使用 cartcare 容器名；恢复是覆盖操作，执行前确认目标。更多验证见 [测试](testing.md)、[API](api.md)、[MCP](mcp-integration.md) 与 [限制](limitations.md)。
