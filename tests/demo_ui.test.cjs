/* Customer workspace contracts with fake DOM and HTTP. */
const {test} = require("node:test");
const assert = require("node:assert/strict");
const scenes = require("../demo/static/scenarios-v2.json");
const recorded = require("./fixtures/stream_events.json");
const {makeBrowser, text, attr, tick, frame, find} = require("./support/ui_dom.cjs");

const customer = {"customer-1": "A-token", "customer-2": "B-token"};
const config = {mode: "scripted", scenario_version: scenes.version, run_id: "a".repeat(32)};
const reply = {request_id: "req-1", conv_id: "conv-A", response: "<img onerror=alert(1)>"};
const pending = {action_id: "a-1", status: "awaiting_approval",
  action: {action_type: "refund", order_id: "ORD-1", amount: "800.00"}};
const rejected = {...pending, status: "rejected", message: "商家拒绝：<材料不完整>"};

function demo(options = {}) {
  return makeBrowser("customer", {
    window: {__CARTCARE_DEMO_CREDENTIALS__: customer, ...options.window},
    ...options, fetch: options.fetch,
  });
}

function submit(b, message) {b.ids.message.value = message; return b.CartCareDemo.submitTurn();}
const getScene = (b, id) => attr(b.ids.scenarios, "data-scenario-id", id);
const getCommand = (b, name) => attr(b.ids.turns, "data-command", name);

test("inline credentials are identity-bound and the ticket is removed from the URL", () => {
  const b = demo({url: "?t=synthetic"});
  assert.equal(b.replaced[0], "/demo");
  assert.equal(b.ids["admin-token"], undefined);
  assert.equal(b.ids["reviewer-token"], undefined);
  const option = attr(b.ids.identity, "data-identity", "customer-2");
  assert.equal(option.value, "customer-2");
  b.ids.identity.events.change({target: {value: option.value}});
  assert.equal(b.ids["user-id"].value, "customer-2");
  assert.equal(b.ids["customer-token"].value, "B-token");
});

test("fragment fallback is cleared and never transfers supplied credentials across an active conversation", () => {
  const b = demo();
  b.CartCareDemo.createConversation("customer-1");
  const payload = Buffer.from(JSON.stringify({"customer-1": "new-A", "customer-2": "new-B"})).toString("base64url");
  b.location.hash = "#demo-creds=" + payload;
  b.handlers.hashchange();
  assert.equal(b.replaced.at(-1), "/demo");
  assert.equal(b.ids["customer-token"].value, "A-token");
  b.CartCareDemo.createConversation("customer-2");
  assert.equal(b.ids["customer-token"].value, "new-B");
});

test("11 versioned scenes form five groups without exposing another user's preset", async () => {
  const b = demo({window: {__CARTCARE_DEMO_CREDENTIALS__: customer, __CARTCARE_DEMO_CONFIG__: config},
    fetch: () => scenes});
  await tick();
  assert.equal(b.ids["open-scenarios"].disabled, true);
  const id = b.CartCareDemo.createConversation("customer-1");
  assert.equal(b.ids.message.readOnly, true);
  b.ids["open-scenarios"].events.click();
  assert.equal(b.ids.scenarios.children.length, 5);
  assert.equal(getScene(b, "ownership"), undefined);
  getScene(b, "refund_approval").events.click();
  assert.equal(b.CartCareDemo.activeConversationId(), id);
  assert.equal(b.ids.message.value, scenes.scenarios.find(scene => scene.id === "refund_approval").message);
  assert.equal(b.ids["scenario-picker"].open, false);
  b.CartCareDemo.createConversation("customer-2");
  b.ids["open-scenarios"].events.click();
  assert.ok(getScene(b, "ownership"));
  assert.equal(getScene(b, "refund_approval"), undefined);
  assert.equal(b.requests.length, 1);
});

test("mismatched scenario versions fail explicitly and regular mode remains editable", async () => {
  const b = demo({window: {__CARTCARE_DEMO_CREDENTIALS__: customer,
    __CARTCARE_DEMO_CONFIG__: {...config, mode: "real"}}, fetch: () => ({...scenes, version: "old"})});
  await tick();
  b.CartCareDemo.createConversation("customer-1");
  b.ids["open-scenarios"].events.click();
  assert.match(text(b.ids.scenarios), /版本/);
  assert.equal(b.ids.message.readOnly, false);
});

test("each conversation preserves its draft, transcript, credential and server ID", async () => {
  let call = 0;
  const b = demo({fetch: request => {
    call += 1;
    return {...reply, conv_id: "server-" + call, response: request.body.message};
  }});
  const a = b.CartCareDemo.createConversation("customer-1");
  await submit(b, "A 第一条");
  b.ids.message.value = "A 草稿";
  const bId = b.CartCareDemo.createConversation("customer-2");
  await submit(b, "B 专属内容");
  assert.doesNotMatch(text(b.ids.turns), /A 第一条/);
  b.CartCareDemo.switchConversation(a);
  assert.equal(b.ids["conv-id"].value, "server-1");
  assert.equal(b.ids.message.value, "A 草稿");
  assert.match(text(b.ids.turns), /A 第一条/);
  assert.doesNotMatch(text(b.ids.turns), /B 专属内容/);
  const a2 = b.CartCareDemo.createConversation("customer-1");
  await submit(b, "A 第二会话");
  assert.notEqual(a2, a);
  assert.deepEqual(b.requests.map(row => [row.authorization, row.body.conv_id]),
    [["Bearer A-token", null], ["Bearer B-token", null], ["Bearer A-token", null]]);
  b.CartCareDemo.switchConversation(bId);
  assert.equal(b.ids["conv-id"].value, "server-2");
});

test("SSE shows progress and only renders the final answer, without requesting admin traces", async () => {
  let release;
  const waiting = new Promise(resolve => {release = resolve;});
  const frames = [
    frame("request", {request_id: "req-1", conv_id: "conv-A"}),
    frame("tool", {tool_name: "get_shipment", success: true,
      parameter_summary: {order_id: "ORD-SEARCH"}, result_summary: {result_success: true}}),
    frame("answer", {text: "intermediate"}),
    frame("final", reply),
  ].join("");
  const b = demo({streaming: true, fetch: async () => {await waiting; return {stream: [frames.slice(0, 94), frames.slice(94)]};}});
  b.CartCareDemo.createConversation("customer-1");
  const ongoing = submit(b, "物流在哪？");
  assert.equal(b.ids["stream-progress"].hidden, false);
  assert.equal(b.ids["send-message"].disabled, true);
  assert.equal(b.CartCareDemo.createConversation("customer-2"), null);
  await b.CartCareDemo.submitTurn();
  release(); await ongoing;
  assert.equal(b.requests.length, 1);
  assert.equal(b.requests[0].url, "/chat/stream");
  assert.equal(b.ids["stream-progress"].hidden, true);
  assert.match(text(b.ids.turns), /<img onerror=alert/);
  assert.doesNotMatch(text(b.ids.turns), /intermediate|get_shipment|Token|Trace/);
  assert.equal(find(b.ids.turns, node => node.tagName === "img"), undefined);
  assert.match(text(b.ids["business-context"]), /ORD-SEARCH/);
  assert.match(text(b.ids["business-context"]), /物流查询/);
});

test("partial frame parser reassembles the recorded SSE contract", () => {
  const b = demo();
  const sse = recorded.map(item => frame(item.event, item.data)).join("");
  let buffer = "";
  const events = [];
  for (const chunk of sse.match(/[\s\S]{1,37}/g)) {
    const parsed = b.CartCare.sse.parseSseFrames(buffer + chunk);
    buffer = parsed.rest; events.push(...parsed.frames.map(item => item.event));
  }
  assert.deepEqual(events, recorded.map(item => item.event));
  assert.equal(buffer, "");
});

test("SSE error preserves the user turn and bound server ID without retrying", async () => {
  const b = demo({streaming: true, fetch: () => ({stream: [
    frame("request", {request_id: "r", conv_id: "existing"}),
    frame("error", {error_code: "memory_unavailable", message: "会话服务暂不可用"}),
  ]})});
  b.CartCareDemo.createConversation("customer-1");
  await submit(b, "原始问题");
  assert.equal(b.requests.length, 1);
  assert.equal(b.ids["conv-id"].value, "existing");
  assert.match(text(b.ids.turns), /原始问题/);
  assert.match(text(b.ids.turns), /会话服务暂不可用/);
});

test("missing credentials and HTTP failure preserve the draft or submitted question", async () => {
  const missing = makeBrowser("customer");
  missing.CartCareDemo.createConversation("customer-1");
  await submit(missing, "draft");
  assert.equal(missing.ids.message.value, "draft");
  assert.equal(missing.requests.length, 0);
  const failure = demo({fetch: () => ({httpStatus: 503, payload: {detail: "服务未就绪"}})});
  failure.CartCareDemo.createConversation("customer-1");
  await submit(failure, "submitted");
  assert.match(text(failure.ids.turns), /submitted/);
  assert.match(text(failure.ids.turns), /HTTP 503/);
  assert.equal(failure.requests.length, 1);
});

test("ActionResult refresh updates both surfaces and recovery uses the original request", async () => {
  const b = demo({fetch: ({url}) => {
    if (url === "/chat") return {...reply, response: "订单正在等待审批", action_results: [pending]};
    if (url === "/actions/a-1") return rejected;
    if (url === "/checkpoints/req-1/resume") return {request_id: "req-1", conv_id: "conv-A",
      status: "rejected", response: "恢复结果：商家已拒绝", action_results: [rejected],
      memory_write_status: "completed"};
    throw new Error("unexpected " + url);
  }});
  const a = b.CartCareDemo.createConversation("customer-1");
  await submit(b, "退款");
  assert.match(text(b.ids.turns), /待商家审批/);
  assert.equal(getCommand(b, "Reject"), undefined);
  await getCommand(b, "Refresh").events.click();
  assert.match(text(b.ids.turns), /已拒绝/);
  assert.match(text(b.ids.turns), /当时回复/);
  assert.match(text(b.ids["business-context"]), /已拒绝/);
  b.CartCareDemo.createConversation("customer-2");
  assert.doesNotMatch(text(b.ids["business-context"]), /ORD-1/);
  b.CartCareDemo.switchConversation(a);
  await getCommand(b, "Resume").events.click();
  assert.equal(b.requests.at(-1).authorization, "Bearer A-token");
  assert.match(text(b.ids.turns), /审核结果已同步到原对话/);
  assert.doesNotMatch(text(b.ids.turns), /恢复结果：商家已拒绝/);
  assert.equal(getCommand(b, "Resume"), undefined);
});

for (const state of ["low_confidence", "no_answer", "degraded", "usable"]) {
  test("citation is shown only from a usable response: " + state, async () => {
    const b = demo({fetch: () => ({...reply, response: "退款完成", retrieval_status: state,
      citations: [{reference: "policy@v1#chunk-0"}]})});
    b.CartCareDemo.createConversation("customer-1");
    await submit(b, "退款政策");
    assert.equal(text(b.ids["business-context"]).includes("policy@v1"), state === "usable");
    assert.equal(getCommand(b, "Refresh"), undefined);
    assert.equal(b.CartCareDemo.businessLookup({data: {tool_name: "get_order", success: true,
      parameter_summary: {order_id: "ORD"}, result_summary: {result_success: false}}}), null);
  });
}
