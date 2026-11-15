# H6-4 SSE 流式证据（脚本化模型 + 真实 SSE 路径）

- 生成时间：2026-11-15T02:39:25+00:00
- 证据层级：脚本化模型 + 真实 FastAPI/SSE + 模拟业务后端；**0 次模型调用**
- 说明：答案文本在输出一致性检查之后整段推送，因此第二条用例里模型声称的"已到账"不会出现在任何一帧中。

## read_then_answer

- 输入：帮我查一下订单 ORD-H23-ALLOW-1 的状态

| # | event | 关键字段 |
| --- | --- | --- |
| 1 | `request` | request_id=e35b749c conv_id=b0dbbd03-df48-49d6-ab1a-996ede650f74 |
| 2 | `step` | step=1 phase=started latency=None stop=None |
| 3 | `step` | step=1 phase=finished latency=0.0 stop=None |
| 4 | `tool` | get_order risk=read success=True params={"order_id": "ORD-H23-ALLOW-1"} |
| 5 | `step` | step=2 phase=started latency=None stop=None |
| 6 | `step` | step=2 phase=finished latency=0.0 stop=completed |
| 7 | `answer` | 订单 ORD-H23-ALLOW-1 当前状态为 shipped。是否还需要看物流？ |
| 8 | `final` | tools_used=['get_order'] stop=15.0ms memory=completed |

- 记忆写入角色序列：['user', 'assistant']

## cross_customer_read_blocked

- 输入：帮我查一下订单 ORD-H23-OTHER-1 的状态

| # | event | 关键字段 |
| --- | --- | --- |
| 1 | `request` | request_id=ad66e03c conv_id=94d163ef-a2f6-4958-b83d-ebd9e6114dcf |
| 2 | `step` | step=1 phase=started latency=None stop=None |
| 3 | `step` | step=1 phase=finished latency=0.0 stop=None |
| 4 | `tool` | get_order risk=read success=False params={"order_id": "ORD-H23-OTHER-1"} |
| 5 | `step` | step=2 phase=started latency=None stop=None |
| 6 | `step` | step=2 phase=finished latency=0.0 stop=completed |
| 7 | `answer` | 没有查询到您可以访问的该订单记录。 |
| 8 | `final` | tools_used=['get_order'] stop=0.0ms memory=completed |

- 记忆写入角色序列：['user', 'assistant']

## write_awaits_approval

- 输入：为订单 ORD-H23-APPROVAL-1 申请退款 800 元

| # | event | 关键字段 |
| --- | --- | --- |
| 1 | `request` | request_id=d692aa20 conv_id=a0ccd328-e7a9-4ff7-b993-dc9fde746562 |
| 2 | `step` | step=1 phase=started latency=None stop=None |
| 3 | `step` | step=1 phase=finished latency=0.0 stop=None |
| 4 | `tool` | request_refund risk=dangerous success=True params={"order_id": "ORD-H23-APPROVAL-1", "amount": 800.0} |
| 5 | `policy` | decision=require_approval status=awaiting_approval |
| 6 | `approval` | action_id=act_5a564a92f71e4be0 status=awaiting_approval |
| 7 | `step` | step=2 phase=started latency=None stop=None |
| 8 | `step` | step=2 phase=finished latency=0.0 stop=awaiting_approval |
| 9 | `answer` | 退款请求已提交，正在等待审批；尚未执行。动作编号：act_5a564a92f71e4be0。 |
| 10 | `final` | tools_used=['request_refund'] stop=62.0ms memory=completed |

- 记忆写入角色序列：['user', 'assistant']
