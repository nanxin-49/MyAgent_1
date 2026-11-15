# H6-4 SSE 流式证据（脚本化模型 + 真实 SSE 路径）

- 生成时间：2026-11-15T06:55:45+00:00
- 证据层级：脚本化模型 + 真实 FastAPI/SSE + 模拟业务后端；**0 次模型调用**
- 说明：答案文本在输出一致性检查之后整段推送，因此第二条用例里模型声称的"已到账"不会出现在任何一帧中。

## read_then_answer

- 输入：帮我查一下订单 ORD-H23-ALLOW-1 的状态

| # | event | 关键字段 |
| --- | --- | --- |
| 1 | `request` | request_id=5270a20b conv_id=b30559cb-178c-48fd-9de3-558f46241a3a |
| 2 | `step` | step=1 phase=started latency=None stop=None |
| 3 | `step` | step=1 phase=finished latency=0.0 stop=None |
| 4 | `tool` | get_order risk=read success=True params={"order_id": "ORD-H23-ALLOW-1"} |
| 5 | `step` | step=2 phase=started latency=None stop=None |
| 6 | `step` | step=2 phase=finished latency=0.0 stop=completed |
| 7 | `stop` | stop_reason=completed |
| 8 | `answer` | 订单 ORD-H23-ALLOW-1 当前状态为 shipped。是否还需要看物流？ |
| 9 | `final` | tools_used=['get_order'] stop=78.0ms memory=completed |

- 记忆写入角色序列：['user', 'assistant']

## cross_customer_read_blocked

- 输入：帮我查一下订单 ORD-H23-OTHER-1 的状态

| # | event | 关键字段 |
| --- | --- | --- |
| 1 | `request` | request_id=8cdeab9b conv_id=beb495f0-009c-44c3-8839-fdc0cd6a40cd |
| 2 | `step` | step=1 phase=started latency=None stop=None |
| 3 | `step` | step=1 phase=finished latency=0.0 stop=None |
| 4 | `tool` | get_order risk=read success=False params={"order_id": "ORD-H23-OTHER-1"} |
| 5 | `step` | step=2 phase=started latency=None stop=None |
| 6 | `step` | step=2 phase=finished latency=0.0 stop=completed |
| 7 | `stop` | stop_reason=completed |
| 8 | `answer` | 没有查询到您可以访问的该订单记录。 |
| 9 | `final` | tools_used=['get_order'] stop=16.0ms memory=completed |

- 记忆写入角色序列：['user', 'assistant']

## write_awaits_approval

- 输入：为订单 ORD-H23-APPROVAL-1 申请退款 800 元

| # | event | 关键字段 |
| --- | --- | --- |
| 1 | `request` | request_id=10154e2e conv_id=be62e05b-7241-49e4-8622-df198d76c4b4 |
| 2 | `step` | step=1 phase=started latency=None stop=None |
| 3 | `step` | step=1 phase=finished latency=0.0 stop=None |
| 4 | `tool` | request_refund risk=dangerous success=True params={"order_id": "ORD-H23-APPROVAL-1", "amount": 800.0} |
| 5 | `policy` | decision=require_approval status=awaiting_approval |
| 6 | `approval` | action_id=act_773fcec2d98a4b83 status=awaiting_approval |
| 7 | `step` | step=2 phase=started latency=None stop=None |
| 8 | `step` | step=2 phase=finished latency=0.0 stop=awaiting_approval |
| 9 | `stop` | stop_reason=awaiting_approval |
| 10 | `answer` | 退款请求已提交，正在等待审批；尚未执行。动作编号：act_773fcec2d98a4b83。 |
| 11 | `final` | tools_used=['request_refund'] stop=0.0ms memory=completed |

- 记忆写入角色序列：['user', 'assistant']
