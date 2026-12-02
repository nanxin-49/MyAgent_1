# 核心 API

以运行中 `/openapi.json` / `/docs` 的 schema 为准。入口为 `api/main.py:app`。

## 身份

默认 AuthAdapter 拒绝业务调用；生产接入须显式安装真实验证器。受控本机 Demo 由启动器签发临时 Bearer 身份。客户只能操作自己的业务，reviewer 还受 `review_customers` 限定；admin 并不替代动作审批所需的 reviewer 身份。

请求体中的 `user_id` 是待核对声明，不能替代 Principal。MCP 桥要求含 customer 身份的 admin Principal，不能在请求中切换客户。

## 端点

| 端点 | 权限与行为 |
| --- | --- |
| `GET /health`、`GET /ready` | 存活与 Redis/Chroma 就绪；不调用模型 |
| `GET /demo`、`GET /console`、`GET /dev/trace` | 客户、商家和开发者界面。业务数据仍由各 API 校验身份和权限 |
| `POST /chat` | customer；统一 Memory → 单 Agent → 工具 → 回执 pipeline |
| `POST /chat/stream` | 与聊天相同的身份和业务流程；[SSE 协议](streaming-protocol.md) |
| `GET /actions` | admin/reviewer 队列；reviewer 按 review_customers 过滤 |
| `GET /actions/{id}` | customer，只读本人动作 |
| `POST /actions/{id}/approve` | 独立 reviewer 与受审客户范围校验 |
| `POST /actions/{id}/reject` | 独立 reviewer 拒绝审核范围内待审批动作；customer 撤回本人申请 |
| `POST /actions/{id}/resume` | 经身份、审批状态及幂等校验恢复动作 |
| `GET /checkpoints/{request_id}`、`POST /checkpoints/{request_id}/resume` | 检查点所有者/授权主体；不绕过审批 |
| `GET /handoffs` | admin/reviewer，按客户范围过滤队列 |
| `GET /handoffs/{id}` | customer，只读本人模拟交接记录 |
| `POST /search`、`POST /knowledge/add`、`POST /knowledge/upload`、`GET /knowledge/stats` | admin；检索/入库/版本与内容校验 |
| `GET /trace/tool/{request_id}`、`GET /trace/tools`、`GET /trace/view` | admin；工具与步骤证据 |
| `GET /monitor`、`GET /metrics` | admin；监控与指标 |
| `GET /skills`、`POST /skills/reload` | admin；查看/重载指导材料 |
| `POST /internal/tool-call` | admin + customer；MCP 白名单工具，复用同一权限/Policy/执行路径 |

`POST /eval/run` 已移除，返回 404。

## 示例与结果

用本机启动器生成的凭据调用：

```bash
curl http://127.0.0.1:8000/chat   -H "Authorization: Bearer <customer-token>"   -H 'Content-Type: application/json'   -d '{"message":"查询订单 ORD-DEMO-REFUND"}'
```

回复以 `request_id`、`conv_id`、回答、工具与动作回执为准。写动作的 `awaiting_approval` 表示尚未执行；`completed` 表示模拟命令完成，退款 `pending` 不是资金到账。重复提交须遵守幂等契约，不能只凭 HTTP 200 或自然语言判断成功。

拒绝接口兼容原请求，可选 `reason`（最多 500 字符）。商家拒绝采用与批准相同的审核范围和独立审核约束；同时具有 reviewer/customer 的身份按 reviewer 校验，不能审核自身申请。客户身份只能撤回本人待审批动作。拒绝不执行退款/取消，写入 `rejected_by`、`rejection_reason`；商家审核另写入 `reviewed_by`。未填写原因时记录对应默认原因。拒绝为终态，重复拒绝、批准和恢复均返回已有结果，不覆盖原原因；已完成动作不会被拒绝撤销。用户查看动作或恢复 Checkpoint 可见实际结果和原因。

权限失败、依赖失败、参数校验、状态冲突与未知执行结果均需按实际状态码和 typed error 处理。SSE 建流后的失败通过 error 帧返回，不能只看 HTTP 2xx。更多约束见 [架构](architecture.md) 和 [限制](limitations.md)。
