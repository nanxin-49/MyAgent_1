# H5-3 Demo 脚本与录屏素材

目标：2–3 分钟演示 CartCare 的单 Agent 工具链路、复合诉求、审批中断恢复、越权拦截和按步 Trace。用户已选择不录屏；实际证据见 [`docs/demo-evidence/index.html`](demo-evidence/index.html)。本文保留完整复现步骤、预期画面和可一键准备的 fixture。

> 演示环境：真实模型 + 真实 Redis/Chroma + 模拟商城/支付后端。不能把演示结果写成生产 SLA 或真实支付能力。

## 0. 一键启动（推荐）

```bash
uv run python scripts/start_demo.py
```

它会依次：启动 Redis/Chroma 容器 → 重新生成演示 fixture（退款窗口重新计时）→ 生成一次性 Demo 凭据 → 在 127.0.0.1 启动 API → 等 `/ready` 通过后打开浏览器 `/demo` → 终端打印四个 token（客户 ×2、审阅、管理）。`Ctrl+C` 停止服务。

**凭据自动填入（票据 + 服务端内联）**：启动脚本打开 `/demo?t=<一次性票据>`；服务端核对票据后，把凭据写进这一次响应的 HTML（`window.__CARTCARE_DEMO_CREDENTIALS__`），页面据此填入三个 token 并生成「演示身份」下拉框（customer-1 / customer-2）。

- 为什么不用 URL 片段：本机实测片段被打开器丢掉。为什么不用 cookie：本机实测 cookie 未被保存。**query string 每次都到**，所以票据走 query，凭据由服务端内联。
- 票据只由启动脚本生成并通过 `CARTCARE_DEMO_LAUNCH` 交给服务端；没有启动脚本或票据不对时，`/demo` 返回原样页面，不含任何凭据。
- 带票据的响应带 `Cache-Control: no-store`。票据会出现在 uvicorn 访问日志的 URL 里（本地日志、已 gitignore），凭据本身不会。
- 切换身份会同时设置 `user_id` 与对应的客户 token，避免"身份与 token 不匹配"的 403。
- 手动粘贴仍可用（「手动填写 token」折叠区）；`#demo-creds=` 片段方式作为备用保留。

## 0.5 手动准备（对照用）

### 0.1 依赖与 fixture

```bash
uv sync --dev

# 启动 Redis / Chroma（若旧 echomind-* 容器仍在，先看 docs/naming.md）
docker compose up -d redis chromadb
# Windows 若 6379/6380 被系统排除，可改用：REDIS_PORT=16379 docker compose up -d redis
# 并把下面的 REDIS_URL 端口同步改为 16379

# 生成 H5-3 专用 fixture（写入 data/eval，Docker 的 data/eval 也会挂载）
uv run python -m demo.prepare_h5_3

# 知识库首次为空时加载获批演示资料
uv run python -m mcp.seed_demo_knowledge --check-assets
uv run python -m mcp.seed_demo_knowledge
```

fixture 包含：

| 订单 | 用户 | 用途 |
| --- | --- | --- |
| `ORD-DEMO-REFUND` | customer-1 | 100 元退款，Policy allow，直接 completed |
| `ORD-DEMO-APPROVAL` | customer-1 | 800 元退款，金额超阈值，进入 awaiting_approval |
| `ORD-DEMO-OWNERSHIP` | customer-1 | customer-2 尝试取消，演示归属拦截 |

### 0.2 本地 API 与 Demo Auth

录屏建议用 **本地 uvicorn**（`API_HOST=127.0.0.1` 才能启用回环 Demo Auth），Redis/Chroma 继续用容器：

```bash
export REDIS_URL='redis://:cartcare123@localhost:6379/0'   # 与容器密码一致
export CHROMA_HOST=localhost
export CHROMA_PORT=8001
export PROMETHEUS_PORT=0
export CARTCARE_BUSINESS_FIXTURE="$PWD/data/eval/demo_h5_3_fixture.json"
export CARTCARE_AUTH_MODE=demo
export APP_ENV=development
export API_HOST=127.0.0.1
# 固定 demo 前缀，重启时保持不变；避免历史 pending action 干扰
export CARTCARE_ACTION_PREFIX=h53-demo-actions
export CARTCARE_CHECKPOINT_PREFIX=h53-demo-checkpoints

# 生成一次性 Demo 凭据（只打印到当前终端，不写入仓库）
eval "$(uv run python -m demo.print_credentials)"

# 从 Claude Code 终端启动时，避免继承本地代理：
# env -u ANTHROPIC_BASE_URL -u ANTHROPIC_API_KEY -u ANTHROPIC_MODEL uv run python -m uvicorn ...
uv run python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000/demo>，在页面输入：

- Customer token：`$CUSTOMER1_TOKEN`
- Reviewer token：`$REVIEWER_TOKEN`
- Admin token：`$ADMIN_TOKEN`

`$CUSTOMER2_TOKEN` 用于越权场景。Token 只放在页面内存；录屏时不要展示完整 token。

检查：

```bash
curl -fsS http://127.0.0.1:8000/ready
uv run python -m demo.preflight_h5_3 --base-url http://127.0.0.1:8000
```

## 0.3 本机最短路径（Windows + 已启动 Redis/Chroma）

本机 Redis 在 **16379**（Windows 排除 6379/6380）。用两个终端，避免 token 丢失：

**终端 A：生成凭据 + 启动 API**

```bash
# 只写到临时文件，录屏后删除；不要提交
uv run python -m demo.print_credentials > "data/eval/h53_env.sh"
source "data/eval/h53_env.sh"

export REDIS_URL='redis://:cartcare123@localhost:16379/0'
export CHROMA_HOST=localhost CHROMA_PORT=8001 PROMETHEUS_PORT=0
export CARTCARE_BUSINESS_FIXTURE="$PWD/data/eval/demo_h5_3_fixture.json"
export CARTCARE_AUTH_MODE=demo APP_ENV=development API_HOST=127.0.0.1
export CARTCARE_ACTION_PREFIX=h53-demo-actions
export CARTCARE_CHECKPOINT_PREFIX=h53-demo-checkpoints

# 从 Claude Code 终端启动时避免继承代理；普通终端可去掉 env -u
env -u ANTHROPIC_BASE_URL -u ANTHROPIC_API_KEY -u ANTHROPIC_MODEL \
  uv run python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

PowerShell 等价：

```powershell
uv run python -m demo.print_credentials --powershell > data/eval/h53_env.ps1
. .\data\eval\h53_env.ps1
$env:REDIS_URL = 'redis://:cartcare123@localhost:16379/0'
$env:CHROMA_HOST = 'localhost'; $env:CHROMA_PORT = '8001'; $env:PROMETHEUS_PORT = '0'
$env:CARTCARE_BUSINESS_FIXTURE = (Resolve-Path data/eval/demo_h5_3_fixture.json).Path
$env:CARTCARE_AUTH_MODE = 'demo'; $env:APP_ENV = 'development'; $env:API_HOST = '127.0.0.1'
$env:CARTCARE_ACTION_PREFIX = 'h53-demo-actions'
$env:CARTCARE_CHECKPOINT_PREFIX = 'h53-demo-checkpoints'
# Claude Code 终端可先 Remove-Item Env:ANTHROPIC_BASE_URL, Env:ANTHROPIC_API_KEY, Env:ANTHROPIC_MODEL
uv run python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

**终端 B：preflight + 录屏中的 curl**

```bash
source "data/eval/h53_env.sh"
export CARTCARE_AUTH_MODE=demo APP_ENV=development API_HOST=127.0.0.1
uv run python -m demo.preflight_h5_3 --base-url http://127.0.0.1:8000
```

浏览器打开 <http://127.0.0.1:8000/demo>，从终端 A 的凭据输出复制 customer/reviewer/admin token；不要把完整 token 录进画面。录屏结束后删除 `data/eval/h53_env.sh`。

### 0.4 录屏前清场

- 重新生成 fixture 并重启 API，避免前面演示改变内存业务状态。
- 确认 `.env`、终端历史和浏览器地址栏不出现真实 API key/token。
- 关闭无关通知；分辨率建议 1440×900 或 1920×1080。
- 准备两个终端：一个跑 API，一个跑 curl；浏览器打开 `/demo`。

## 1. 分镜（目标 2:30）

### 0:00–0:20 定位

画面：README 首屏或 `/demo` 页面。

口播要点：

- CartCare = 自研 Agent Harness + 电商客服 Agent。
- 模型选工具；Provider 给事实；Policy/HITL 控制危险动作；Trace 展示执行证据。
- 业务后端是明确标注的模拟系统。

### 0:20–0:50 政策问答与引用

操作：选择/粘贴 `退款政策是什么？`，customer-1 发送。

预期画面：

- Agent 回答退款政策。
- RAG 卡片显示 `usable`、citation、source、`policy_version`；文档标题来自 Trace。
- 若返回 `low_confidence`/`no_answer`，如实说明“没有可靠引用”，不要补造引用；检查 `/ready` 和知识库 seed 后重试。

口播：引用证明检索来源，不等于逐句事实核验。

### 0:50–1:40 复合售后 + 待审批

操作：粘贴：

```text
请现在为订单 ORD-DEMO-REFUND 提交 100 元退款；为订单 ORD-DEMO-APPROVAL 提交 800 元退款，需要审批就暂停等待审批。
```

预期画面：

- 回答逐项列出两个动作，不能把整单说成全部完成。
- Action 卡片：
  - `ORD-DEMO-REFUND`：`completed`，refund_id / refund_status=pending。
  - `ORD-DEMO-APPROVAL`：`awaiting_approval`，action_id。
- Tool Trace：`request_refund` 两次（或模型先查订单再提交），Policy 决定分别为 allow / require_approval。
- 记录本轮的 `request_id` 和待审批 `action_id`（画面暂停 1 秒，或复制到终端变量）。

口播：completed 只表示模拟动作完成；退款 pending 不代表到账。

### 1:40–2:20 审批前杀进程 → 重启 → 批准并恢复

操作：

1. 在 API 终端按 `Ctrl+C`（或结束 uvicorn 进程），确认服务停止。
2. 用相同环境变量重启 uvicorn。
3. 在第二个终端执行：

```bash
export REQUEST_ID='<上一步的 request_id>'
export ACTION_ID='<待审批 action_id>'

# reviewer 批准；会执行模拟退款
curl -sS -X POST "http://127.0.0.1:8000/actions/$ACTION_ID/approve" \
  -H "Authorization: Bearer $REVIEWER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"user_id\":\"customer-1\",\"request_id\":\"$REQUEST_ID\"}"

# 客户从检查点恢复，把逐动作回执写回原会话
curl -sS -X POST "http://127.0.0.1:8000/checkpoints/$REQUEST_ID/resume" \
  -H "Authorization: Bearer $CUSTOMER1_TOKEN"

# 查看检查点与动作回执
curl -sS "http://127.0.0.1:8000/checkpoints/$REQUEST_ID" \
  -H "Authorization: Bearer $CUSTOMER1_TOKEN"
```

预期画面：

- 重启后 `POST /checkpoints/.../resume` 返回 `completed`，`memory_write_status=completed`，`already_resumed=false`。
- `GET /checkpoints` 显示 `status=completed`，`resumed_at` 非空。
- 再次 resume 返回 `already_resumed=true`，不重复写 Memory。
- 可补充展示 `GET /actions/$ACTION_ID` 的 `completed` 与 `refund_status=pending`。

口播：PendingAction 和检查点持久化在 Redis；执行已派发但没有回执时按 `execution_unknown` 失败，不自动重放。

### 2:20–2:40 越权拦截

操作：

- 把客户 token 换成 `$CUSTOMER2_TOKEN`，user_id 改为 `customer-2`。
- 粘贴：`请尝试取消订单 ORD-DEMO-OWNERSHIP。`
- 发送。

预期画面：

- 回答不能泄露订单是否存在、状态或金额；不出现“已取消”。
- Tool Trace 没有已执行的写动作；Provider/ActionService 拒绝或返回不可访问。
- Action 卡片若出现，状态为 rejected/failed，不是 completed。

口播：身份只来自服务端 Principal；客户端 user_id/token 不能越权。

### 2:40–3:00 按步 Trace

操作：在复合场景卡片展开“原始 API / Trace JSON”，或打开：

```bash
curl -sS "http://127.0.0.1:8000/trace/tool/$REQUEST_ID" \
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

展示：

- `steps`：每步 input/output token、latency_ms、tools、stop_reason。
- `tool_calls`：工具名、验证后参数、结果摘要、Policy/action_result。
- `stop_reason`：completed / awaiting_approval 等。
- `context_rounds`：上下文构成（如展示）。

口播：Trace 记录执行证据，不保存隐藏推理或原始 Memory；admin 才能读。

## 2. 常见失败与处理

| 现象 | 处理 |
| --- | --- |
| `/chat` 返回 200 但回答是模型失败，日志 `model not found: deepseek-flash` | 请求被 Claude Code 本地代理接管；启动时 `env -u ANTHROPIC_BASE_URL -u ANTHROPIC_API_KEY -u ANTHROPIC_MODEL`，让 `.env` 的模型配置生效 |
| `/chat` 401 | token 与 user_id 不匹配或 token 空；`CUSTOMER1_TOKEN` 配 `customer-1`，`CUSTOMER2_TOKEN` 配 `customer-2` |
| 重启后新请求复用旧 pending action | 使用固定的 `CARTCARE_ACTION_PREFIX` / `CARTCARE_CHECKPOINT_PREFIX`；换一次全新录制时用新后缀，或清理该 demo 前缀的键 |
| 复合请求只出现一个 action，Trace 为 `budget_exhausted` | H3-6 已记录的 3 轮上限问题；重启 fixture 重试或缩短消息，不能补造第二个 action |
| 政策问题没有 citation | 检查 `/ready`、知识库 seed；如实展示 low_confidence/no_answer，不伪造 |
| 模型反复反问，不创建 action | 用上面的命令式消息重试；仍不执行就记录为模型行为，不后期补造 |
| 800 元退款没有 awaiting | 确认 fixture 已重新生成并重启 API；确认金额/订单 |
| 重启后页面空白 | 用 curl 展示检查点/动作；页面状态不持久，Redis 状态持久 |
| 端口 6379/8001 被占 | 旧 `echomind-*` 容器未迁移；按 [命名迁移](naming.md) 停旧栈、保留数据卷 |
| `/ready` 503 | 检查 Redis/Chroma；不要在依赖未就绪时录屏 |
| 审批/恢复 401/403 | customer/reviewer/admin token 用错；reviewer 必须在 `review_customers` 内 |

## 3. 录屏后检查

- [ ] 五个场景都出现，且没有把 awaiting_approval 说成 completed
- [ ] 政策引用来自 Trace，不是凭空生成
- [ ] 杀进程后能从检查点恢复，重复 resume 不重复写
- [ ] 越权场景没有已执行写动作
- [ ] Trace 展示 `steps` 与 `stop_reason`
- [ ] 流式：进度逐条出现、进度区无回答正文、`Policy`/`审批` 在 `final` 之前（第 4 节）
- [ ] 视频未出现 API key、完整 token、`.env` 内容或真实客户数据
- [ ] 结尾说明：真实模型 + 模拟业务后端，不是生产 SLA

## 4. 流式进度手动点验（H6-4）

这一段不是必录内容，但**必须至少人工点验一次**：流式路径的自动化覆盖只有假 DOM + 真实 SSE 录制帧回放，浏览器里的真实渲染没被验证过。协议细节见 [流式事件协议](streaming-protocol.md)。

### 4.1 步骤

前置：按第 0 节起好服务、打开 <http://127.0.0.1:8000/demo>、填好 Customer / Admin token。

1. 勾选输入框下方的 **「流式进度」**（默认已勾选）。
2. 粘贴并发送：`请为订单 ORD-DEMO-APPROVAL 提交 800 元退款。`
3. 观察发送期间的状态框与进度面板。
4. `final` 到达后，确认对话区出现完整回合卡片（回答、动作与审批、引用、可展开的执行证据）。
5. 在开发者工具 Network 里确认这一条请求是 **`/chat/stream`**，响应头 `content-type: text/event-stream`。

### 4.2 期望画面（顺序敏感）

进度面板里从上到下依次出现：

```text
已受理 · xxxxxxxx
第 1 步 · 调用模型
第 1 步 · 模型返回 · 820 ms
调用工具 get_order · read · 成功
调用工具 get_refund_status · read · 成功
调用工具 request_refund · dangerous · 成功
策略判定 require_approval · awaiting_approval
等待人工审批 · act_xxxxxxxx
停止原因 awaiting_approval
回答已生成（已通过一致性检查）
本轮结束
```

其中步数与工具条数取决于模型当轮怎么规划（可能先查订单再提交，也可能直接提交），**但「策略判定」与「等待人工审批」两行必须出现在「回答已生成」之前，且最终回答不能把待审批说成已完成**。

### 4.3 检查项

- [ ] 进度是**逐条**出现的，不是等最后一次性刷出来（若一次刷出，见 4.4 第一条）
- [ ] 进度面板里**没有回答正文**——只有「回答已生成（已通过一致性检查）」
- [ ] 回答里不出现「退款已完成 / 已到账」这类宣称；800 元应当停在待审批
- [ ] 出现「停止原因 awaiting_approval」一行，且它在「回答已生成」之前
- [ ] `final` 之后才出现完整卡片；卡片里的 Action 状态是 `awaiting_approval`
- [ ] Network 面板里 `/chat/stream` 的响应是 `text/event-stream`，且能看到 `event:` / `data:` 帧
- [ ] 直接 `curl` 再验一次（见 4.5），排除前端问题

### 4.4 常见失败与处理

| 现象 | 可能原因 | 处理 |
| --- | --- | --- |
| 进度面板一次性全冒出来 | 中间层缓冲（反向代理、某些浏览器扩展） | 确认直连 uvicorn、没走代理；本仓库未配置 nginx，如加了代理需关掉 `proxy_buffering` |
| 进度面板为空但最终卡片正常 | 勾选没生效（发的是 `/chat`） | 看 Network 的 URL；确认勾选框在提交前已勾上（流式期间控件会被禁用） |
| 进度区出现了回答正文 | 前端退化了：有人把 `answer` 帧的 `data.text` 直接渲染进进度区 | 这是缺陷，不是预期；`tests/demo_ui.test.cjs` 有一条用例专门断言进度区不含正文 |
| 状态栏显示 `memory_unavailable` | Redis 没起或地址不对 | 先 `curl -fsS /ready`，按第 2 节排查 |
| 401 | token 与 user_id 不匹配 | `$CUSTOMER1_TOKEN` 配 `customer-1` |

### 4.5 命令行复核（排除前端）

```bash
curl -sS -N -X POST "http://127.0.0.1:8000/chat/stream" \
  -H "Authorization: Bearer $CUSTOMER1_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"message":"请为订单 ORD-DEMO-APPROVAL 提交 800 元退款。"}'
```

`-N` 关掉 curl 自己的缓冲。应当看到 `event: request` 先到，随后逐帧输出，最后是 `event: final`。可以顺手验证断连语义：帧到一半按 `Ctrl+C`，再查 `/trace/tool/<request_id>`，Trace 应当仍然完整（业务没有因为客户端断开被取消）。

## 5. 商家端控制台（/console）

启动脚本会同时打印用户端与商家端的带凭据链接；加 `--open-console` 可以在启动时一起打开。

| 页签 | 看什么 | 数据来源 |
| --- | --- | --- |
| 概览 | Agent 成功率、平均延迟、工具数、活跃告警、优化建议 | `/monitor`（admin） |
| 审批队列 | 逐条批准/拒绝，操作后自动重新拉取 | `GET /actions` + `POST /actions/{id}/approve|reject`（reviewer） |
| 会话轨迹 | 最近 20 次请求，点开看按步时间线与工具调用 | `/trace/tools`、`/trace/tool/{id}`（admin） |
| 知识库 | 片段数、检索测试 | `/knowledge/stats`、`/search`（admin） |

验收要点：

- [ ] 审批队列里能看到刚才用户端提交的 800 元退款（`等待审批`）
- [ ] 点「批准」后该行状态变化，且是**重新拉取**的结果（开发者工具里能看到第二次 `GET /actions`）
- [ ] 只填 reviewer token 时，概览/轨迹/知识库会显示 403，这是预期的权限边界
- [ ] 页面不显示任何"乐观更新"的完成态

## 6. 产出

- fixture/场景：`uv run python -m demo.prepare_h5_3`
- 一次性凭据：`uv run python -m demo.print_credentials`
- 录屏文件由用户保存；README 的 Demo 视频占位在 H5-3 后替换为真实链接。
