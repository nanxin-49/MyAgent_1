/* Business Console and developer Trace with fake DOM and authorized API responses. */
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {makeBrowser, text, attr, tick, find} = require("./support/ui_dom.cjs");

const action = {action_id: "act-1", action_type: "refund", status: "awaiting_approval",
  user_id: "customer-1", order_id: "ORD-APPROVAL", amount: "800.00", policy_decision: "require_approval",
  reason_code: "amount_requires_approval", request_id: "req-1", created_at: "2026-11-16T10:00:00Z"};
const handoff = {items: [{owner: "customer-1", summary: "用户请求人工协助", status: "created", handoff_id: "handoff-1"}]};
function merchant(fetch) {
  return makeBrowser("console", {window: {__CARTCARE_DEMO_CREDENTIALS__: {reviewer: "reviewer-token"}}, fetch});
}

test("operations overview uses reviewer-scoped counts, with technical endpoints absent", async () => {
  const b = merchant(call => call.url.startsWith("/handoffs") ? handoff : {items: [action]});
  await tick();
  assert.match(text(b.ids.metrics), /待审批/);
  assert.match(text(b.ids.metrics), /近期 Agent 交接/);
  assert.match(text(b.ids["overview-queue"]), /ORD-APPROVAL/);
  assert.ok(b.requests.every(row => row.authorization === "Bearer reviewer-token"));
  assert.ok(b.requests.every(row => !row.url.startsWith("/monitor") && !row.url.startsWith("/trace")));
  assert.equal(b.ids["admin-token"], undefined);
});

for (const command of ["approve", "reject"]) {
  test("scoped " + command + " refetches the queue and shows actual history", async () => {
    let item = action;
    const b = merchant(call => {
      if (call.method === "POST") {
        item = {...action, status: command === "approve" ? "completed" : "rejected", reviewed_by: "reviewer"};
        return {...item, message: "审核回执已记录"};
      }
      if (call.url.startsWith("/handoffs")) return handoff;
      return {items: call.url.includes("awaiting_approval") && item.status !== "awaiting_approval" ? [] : [item]};
    });
    await b.CartCareConsole.selectPage("approvals");
    assert.match(text(b.ids["approval-detail"]), /ORD-APPROVAL/);
    const reason = attr(b.ids["approval-detail"], "aria-label", "拒绝原因 ORD-APPROVAL");
    reason.value = "材料不完整";
    await attr(b.ids["approval-detail"], "data-action", command).events.click();
    const post = b.requests.find(row => row.method === "POST");
    assert.equal(post.url, "/actions/act-1/" + command);
    assert.equal(post.authorization, "Bearer reviewer-token");
    assert.deepEqual(post.body, {...(command === "reject" ? {reason: "材料不完整"} : {}),
      user_id: "customer-1", request_id: "req-1"});
    assert.match(text(b.ids.approvals), /暂无记录/);
    await b.CartCareConsole.selectPage("history");
    assert.match(text(b.ids.history), command === "approve" ? /已完成/ : /已拒绝/);
    assert.match(text(b.ids["history-detail"]), /审核回执已记录/);
  });
}

test("a server 403 is visible and does not change the pending state", async () => {
  const b = merchant(call => call.method === "POST"
    ? {httpStatus: 403, payload: {detail: "无权审核该客户申请"}}
    : call.url.startsWith("/handoffs") ? handoff : {items: [action]});
  await b.CartCareConsole.selectPage("approvals");
  await attr(b.ids["approval-detail"], "data-action", "reject").events.click();
  assert.match(text(b.ids.status), /HTTP 403.*无权审核该客户申请/);
  assert.match(text(b.ids.approvals), /待商家审批/);
  await b.CartCareConsole.selectPage("handoffs");
  assert.match(text(b.ids.handoffs), /用户请求人工协助/);
  assert.match(text(b.ids.handoffs), /handoff-1/);
});

const trace = {request_id: "req-1", stop_reason: "awaiting_approval", latency_ms: 112,
  request_latency_ms: 145, model_call_count: 2, agent_type: "support", steps: [
    {step: 1, input_tokens: 9, output_tokens: 5, latency_ms: 90, tools: [
      {tool_name: "request_refund", success: true, parameter_summary: {amount: 800},
        result_summary: {action_status: "awaiting_approval"}},
    ]}], tool_calls: [{tool_name: "request_refund", action_result: {action_id: "act-1",
    status: "awaiting_approval", policy_decision: "require_approval"}},
  {tool_name: "search_knowledge_base", retrieval_status: "usable",
    citations: [{reference: "policy@v1", source: "demo:refund"}]}],
  model_calls: [{stage: "support", input_tokens: 9, output_tokens: 5, latency_ms: 90}],
  memory: {raw: "private memory"}, hidden_reasoning: "private reasoning"};

test("admin trace shows the execution snapshot, current action, citation, model and SSE comparison", async () => {
  const b = makeBrowser("trace", {url: "?t=key&request_id=req-1", window: {__CARTCARE_DEMO_CREDENTIALS__: {admin: "admin-token"}},
    fetch: ({url}) => {
      if (url.startsWith("/trace/tools")) return {items: [trace]};
      if (url === "/trace/tool/req-1") return {found: true, trace};
      return {items: [{...action, status: "completed"}]};
    }});
  await tick(); await tick();
  const detail = text(b.ids["trace-detail"]);
  for (const expected of ["req-1", "参数摘要", "结果摘要", "待商家审批", "已完成", "require_approval",
    "policy@v1", "模型调用", "9 in / 5 out", "SSE 对照", "Checkpoint"]) assert.ok(detail.includes(expected), expected);
  assert.doesNotMatch(detail, /private memory|private reasoning/);
  assert.equal(b.replaced[0], "/dev/trace?request_id=req-1");
  assert.ok(b.requests.every(row => row.authorization === "Bearer admin-token"));
  assert.ok(find(b.ids["trace-detail"], node => node.tagName === "details"));
});

test("Trace shell never fetches without credentials and a rejected credential cannot leave data visible", async () => {
  const b = makeBrowser("trace", {fetch: () => ({httpStatus: 403, payload: {detail: "需要管理权限"}})});
  await tick();
  assert.equal(b.requests.length, 0);
  assert.match(text(b.ids["trace-detail"]), /连接管理员/);
  b.ids["admin-token"].value = "reviewer";
  await b.CartCareTrace.load();
  assert.match(text(b.ids["trace-status"]), /403/);
  assert.match(text(b.ids["trace-detail"]), /无法读取/);
  assert.doesNotMatch(text(b.ids["trace-detail"]), /req-1/);
});