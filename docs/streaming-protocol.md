# `/chat/stream` 事件协议（H6-4）

`POST /chat/stream` 用 SSE 推送**一次对话**的进度事件。请求体与 `/chat` 完全相同，身份仍只来自服务端 Principal。

## 为什么答案不是逐 token 推送

模型正文产出后还要经过三道后处理：

1. `core/output_consistency` 会把「已退款/已取消/已转人工」这类没有回执的宣称整段替换；
2. `core/content_guard.prompt_marker_hits` 会把回声内部指令的回复整段换成固定拒绝话术；
3. `/chat` 会追加 RAG 引用。

如果按 token 推送，用户会先看到「您的退款已完成」，随后再被撤回——这与「模型不能自己宣称动作已完成」的规则直接冲突。所以：

- **进度事件是真流式的**：模型步、工具调用、Policy 决定、进入审批，发生时即推送；
- **答案文本只推送一次**，且发生在上述三道后处理之后。`answer` 事件的 `text` 与同一请求 `/chat` 的 `response` 完全相同（有测试保证）。

## 事件序列

```text
request → (step|tool|policy|approval)* → answer → final
                                       ↘ error（失败时替代 answer/final）
```

| event | 关键字段 | 说明 |
| --- | --- | --- |
| `request` | `request_id` `conv_id` `topology` `event_version` | 第一帧；客户端用它去 `/trace/view?request_id=` 查轨迹 |
| `step` | `step` `model` `phase`(started/finished) `input_tokens` `output_tokens` `latency_ms` `stop_reason` | 一次模型调用一帧 started、一帧 finished。`stop_reason` 是该步结束时的判断，工具循环选择工具时为 `null`；**轮级结论只看 `stop` 帧**（循环检测/预算中止发生在工具执行阶段，会晚于该步的 finished 帧） |
| `tool` | `step` `tool_name` `risk_level` `parameter_summary` `result_summary` `success` `error_code` `latency_ms` `attempts` | 字段复用 `core.step_trace.summarize_tool_trace`。`step=0` 表示确定性门控（如明确转人工）产生的调用，该轮没有模型步骤 |
| `policy` | `tool_name` `action_id` `decision` `reason_code` `status` | 只有危险动作才有 |
| `approval` | `action_id` `status` | 仅当 `status=awaiting_approval` |
| `stop` | `stop_reason` | `completed` / `needs_clarification` / `awaiting_approval` / `budget_exhausted` / `unrecoverable_error` / `loop_detected`。`ChatResponse` 没有这个字段，客户端不要从回答文本猜 |
| `answer` | `text` | 已校验、已渲染引用的完整回答，只出现一次 |
| `final` | 完整 `ChatResponse` | 与 `/chat` 响应体**整包相等**（除 `conv_id`/`request_id`/`latency_ms`），用 `model_dump(mode="json")` 序列化，datetime 是 ISO-8601 而不是 `str()` 形式 |
| `error` | `error_code` `message` `retryable` | `memory_unavailable` / `internal_error` 等 |

不推送：prompt、模型正文之外的文本、隐藏推理、原始 Memory 内容。`tool` 帧里的 `parameter_summary` 是 `core/step_trace.py` 已有的有界摘要（字符串截断到 120 字符、最多 12 个字段）。

工具参数由模型决定，所以它也可能藏着内部指令标记。发 `tool` 帧前会用 `core.content_guard.prompt_marker_hits` 检查整个帧，命中时把 `parameter_summary` 换成 `{"redacted": "prompt_marker"}`——回答侧的 H6-2 回声防护不再有「一帧宽」的缺口。Trace（admin-only）仍保留原参数。

## 状态码

| 情况 | 表现 |
| --- | --- |
| 身份/权限不匹配、服务未就绪 | **建流前**返回 403 / 401 / 503，与 `/chat` 一致 |
| 建流后依赖失败（`memory_unavailable` 等） | 200 + `error` 帧。SSE 头一旦发出就无法改状态码，这是 SSE 的固有限制 |
| 建流后未预期异常 | 200 + `error` 帧（`internal_error`），不泄露异常文本 |

监控/APM 不能只看 2xx 判断成功，必须检查是否收到 `final` 帧——这条写在这里就是因为它是真实陷阱。

## 客户端

`EventSource` 只支持 GET，所以浏览器要用 `fetch` + `ReadableStream`：

```js
const res = await fetch("/chat/stream", {
  method: "POST",
  headers: {"Content-Type": "application/json", "Authorization": `Bearer ${token}`},
  body: JSON.stringify({message: "帮我查订单 ORD-H23-ALLOW-1"}),
});
const reader = res.body.getReader();
const decoder = new TextDecoder();
let buffer = "";
for (;;) {
  const {value, done} = await reader.read();
  if (done) break;
  buffer += decoder.decode(value, {stream: true});
  const blocks = buffer.split("\n\n");
  buffer = blocks.pop();
  for (const block of blocks) {
    const event = /^event: (.+)$/m.exec(block)?.[1];
    const data = JSON.parse(/^data: (.+)$/m.exec(block)?.[1] ?? "{}");
    render(event, data);        // answer 帧之前不要展示任何"动作已完成"文案
  }
}
```

## 断连语义

客户端断开**不会**取消业务执行：pipelines 在独立 task 中运行，记忆写入、检查点记录和动作回执照常完成；事件队列有界（512），写不进去时丢弃并记 `stream_event_dropped` 日志，不阻塞 Agent。

## Demo UI

`/demo` 页面新增「流式进度（/chat/stream）」勾选：勾上后发送走 `streamRequest`，进度帧逐条渲染在 `#stream-progress` 面板，`final` 到达后再照旧查询 Trace 并渲染完整卡片。`answer` 帧只显示「回答已生成（已通过一致性检查）」，**不把正文提前塞进进度区**——否则又变成"先展示再撤回"。

`demo/static/app/core.js` 导出 `parseSseFrames` / `progressLine`（经 `CartCareDemo` 暴露），供 `tests/demo_ui.test.cjs` 用假 DOM 验证；其中一条用例把 `evaluation/reports/H6-4/live-stream.json` 里**真实模型跑出来的帧**按 37 字符切块喂进解析器，确认分块边界不会丢帧。

## 验证

- `tests/test_h6_4_chat_stream.py`：帧顺序、`answer` 只出现在后处理之后、`answer` 与 `/chat` 的 `response` 一致、失败帧、断连不取消。
- `tests/test_h6_4_stream_events.py`：事件来自工具循环，且不含 prompt / Memory 正文。
- `evaluation/h6_4/capture_stream.py`：跑真实 SSE 路径（脚本化模型，0 次模型调用），产出 `evaluation/reports/H6-4/stream-demo.md` 与 `.sse`。
