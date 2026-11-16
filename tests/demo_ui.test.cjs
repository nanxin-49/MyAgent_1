/* Browser rendering and HTTP consumer tests; fake DOM/API, not live integration. */
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
// Same files the page loads, in the same order.
const source = ['../demo/static/app/core.js', '../demo/static/app/customer.js']
  .map(rel => fs.readFileSync(path.join(__dirname, rel), 'utf8')).join("\n");
class Element {
  constructor(tag) {this.tagName = tag; this.children = []; this.events = {}; this.textContent = ''; this.value = ''; this.attributes = {};}
  // Getter-only on purpose: browsers expose dataset as a read-only DOMStringMap, so
  // `el.dataset = {…}` throws in strict mode. The fake must behave the same or it
  // hides exactly the class of bug that broke page init.
  get dataset() {return this._dataset || (this._dataset = {});}
  setAttribute(name, value) {this.attributes[name] = String(value);}
  getAttribute(name) {return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;}
  append(...els) {this.children.push(...els);}
  prepend(el) {this.children.unshift(el);}
  addEventListener(event, handler) {this.events[event] = handler;}
}
function streamBody(chunks) {
  const parts = chunks.map(chunk => new TextEncoder().encode(chunk));
  let index = 0;
  return {getReader: () => ({read: async () => index < parts.length
    ? {value: parts[index++], done: false} : {value: undefined, done: true}})};
}
function browser(responses = [], browserOptions = {}) {
  const ids = Object.fromEntries(['chat-form','scenarios','message','user-id','conv-id','status','turns','new-conversation','customer-token','reviewer-token','admin-token','stream-mode','stream-progress','identity','credential-source','manual-credentials','empty-state'].map(id => [id, new Element(id)]));
  const replaced = [];
  const all = Object.values(ids), requests = [];
  const handlers = {};
  const context = {TextDecoder, atob, replaced, handlers,
    window: browserOptions.windowCreds ? {__CARTCARE_DEMO_CREDENTIALS__: browserOptions.windowCreds} : {},
    addEventListener: (name, handler) => {handlers[name] = handler;},
    location: {hash: browserOptions.hash || '', pathname: '/demo', search: ''},
    history: {replaceState: (state, title, url) => replaced.push(url)},
    document: {body: {classList: {toggle: () => {}}},
    getElementById: id => ids[id], createElement: tag => {
    const el = new Element(tag); all.push(el); return el;
  }, querySelectorAll: () => all}, fetch: async (url, init) => {
    requests.push({url, headers: init?.headers, body: init?.body ? JSON.parse(init.body) : undefined});
    const result = url.includes('scenarios.json') ? (browserOptions.scenarios || []) : responses.shift();
    if (result instanceof Error) throw result;
    if (result && result.stream) return {ok: true, status: 200, body: streamBody(result.stream)};
    return {ok: true, status: 200, json: async () => result, text: async () => JSON.stringify(result)};
  }};
  vm.runInNewContext(source, context);
  return {...context, ids, all, requests, replaced};
}
function text(el) {return [el.textContent, ...el.children.map(text)].join('\n');}
const citation = {reference: 'policy@v1#chunk-0', source: 'demo:refund', document_id: 'policy', chunk_index: 0, policy_version: 'v1'};
const chat = {request_id: 'req-1', conv_id: 'conv-1', response: '<img onerror=alert(1)>', topology: 'single', agent_type: 'support',
  primary_agent: null, supporting_agents: null, routing_reason: null, routing_confidence: null, latency_ms: 12,
  tools_used: ['search_knowledge_base'], retrieval_status: 'usable', citations: [citation]};
const trace = {found: true, trace: {memory: {read_status: 'completed'}, request_latency_ms: 15,
  tool_calls: [{tool_name: 'search_knowledge_base', risk_level: 'read', validated_input: {query: 'policy'},
    retrieval_status: 'usable', citations: [citation], retrieval_hits: [{...citation, title: 'Refund policy'}]}]}};
test('trace, citation title/source/version, nullable routing and safe text rendering', () => {
  const b = browser();
  const card = b.CartCareDemo.renderTurn({message: 'policy', user_id: 'customer-1'}, chat, trace);
  const rendered = text(card);
  for (const value of ['req-1', 'single / support', '12 ms', 'Refund policy', 'demo:refund', 'v1', 'validated_input', 'read_status', chat.response]) assert.ok(rendered.includes(value));
  assert.equal(b.all.filter(el => el.tagName === 'img').length, 0);
  assert.equal(b.ids['empty-state'].hidden, true, 'the placeholder retires after the first turn');
});
for (const status of ['low_confidence','no_answer','degraded', null]) {
  test(`${status}: no fabricated normal citation even if payload contains one`, () => {
    const b = browser();
    const card = b.CartCareDemo.renderTurn({message: 'policy', user_id: 'customer-1'}, {...chat, retrieval_status: status}, trace);
    assert.equal(b.CartCareDemo.view({...chat, retrieval_status: status}, trace).citations.length, 0);
    // Raw trace remains inspectable; citation panel alone contains no source.
    const panels = [];
    (function walk(node) {
      if ((node.className || '').split(' ').includes('citations')) panels.push(node);
      (node.children || []).forEach(walk);
    })(card);
    const ragPanel = panels[0];
    assert.ok(text(ragPanel).includes(status || 'not_requested'));
    assert.ok(!text(ragPanel).includes('demo:refund'));
  });
}
for (const command of ['Approve','Reject','Resume']) {
  test(`${command} consumes Action API and renders observed status`, async () => {
    const status = command === 'Reject' ? 'rejected' : command === 'Resume' ? 'awaiting_approval' : 'completed';
    const b = browser([{status, action_id: 'action-1', success: true}]);
    const envelope = {found: true, trace: {tool_calls: [{tool_name: 'request_refund', risk_level: 'dangerous',
      validated_input: {order_id: 'ORDER'}, action_result: {action_id: 'action-1', status: 'awaiting_approval',
        policy_decision: 'require_approval', reason_code: 'amount_requires_approval', policy_version: 'v1'}}]}};
    const card = b.CartCareDemo.renderTurn({message: 'refund', user_id: 'customer-1'}, chat, envelope);
    b.ids['user-id'].value = 'customer-2';
    b.ids['customer-token'].value = 'customer-credential';
    b.ids['reviewer-token'].value = 'reviewer-credential';
    await b.all.find(el => el.getAttribute('data-command') === command).events.click();
    const request = b.requests.at(-1);
    assert.equal(request.url, `/actions/action-1/${command.toLowerCase()}`);
    assert.equal(request.body.user_id, 'customer-1');
    assert.equal(request.body.request_id, 'req-1');
    assert.equal(request.headers.Authorization, command === 'Approve' ? 'Bearer reviewer-credential' : 'Bearer customer-credential');
    assert.ok(text(card).includes(`${command}: ${status}`));
    assert.ok(text(card).includes('require_approval'));
    assert.equal(envelope.trace.tool_calls[0].action_result.status, 'awaiting_approval');
  });
}
test('chat smoke fetches matching trace and retains answer if trace unavailable', async () => {
  const b = browser([chat, new Error('trace unavailable')]);
  b.ids.message.value = 'hello'; b.ids['user-id'].value = 'customer-1';
  b.ids['customer-token'].value = 'customer-credential';
  b.ids['admin-token'].value = 'admin-credential';
  await b.ids['chat-form'].events.submit({preventDefault() {}});
  // Find by URL: the page also probes /demo-config on load.
  const chatRequest = b.requests.find(r => r.url === '/chat');
  const traceRequest = b.requests.find(r => r.url === '/trace/tool/req-1');
  assert.equal(chatRequest.headers.Authorization, 'Bearer customer-credential');
  assert.equal(traceRequest.headers.Authorization, 'Bearer admin-credential');
  assert.equal(b.ids['conv-id'].value, 'conv-1');
  assert.ok(text(b.ids.turns).includes(chat.response));
  assert.ok(text(b.ids.turns).includes('trace unavailable'));
});
test('policy deny and completed simulated action render actual outcomes', () => {
  const b = browser();
  const envelope = {found: true, trace: {tool_calls: [
    {tool_name: 'request_refund', risk_level: 'dangerous', action_result: {status: 'rejected', policy_decision: 'deny', reason_code: 'unauthorized'}},
    {tool_name: 'request_cancel_order', risk_level: 'dangerous', action_result: {status: 'completed', policy_decision: 'allow', execution_simulated: true}}
  ]}};
  const card = b.CartCareDemo.renderTurn({message: 'action', user_id: 'customer-1'}, chat, envelope);
  for (const value of ['rejected', 'deny', 'unauthorized', 'completed', 'allow', 'execution_simulated']) assert.ok(text(card).includes(value));
  assert.equal(b.all.filter(el => ['Approve','Reject','Resume'].includes(el.textContent)).length, 0);
});
test('no trace cannot manufacture successful action from answer text', () => {
  const b = browser();
  const card = b.CartCareDemo.renderTurn({message: 'refund', user_id: 'customer-1'}, {...chat, response: 'refund completed'}, {found: false});
  assert.ok(text(card).includes('本次没有观测到状态变更动作'));
  assert.ok(text(card).includes('Trace 未找到'));
});
test('launcher credentials are prefilled from the fragment and the hash is cleared', () => {
  const creds = {'customer-1': 'cust-1-token', 'customer-2': 'cust-2-token',
    reviewer: 'reviewer-token', admin: 'admin-token'};
  const payload = Buffer.from(JSON.stringify(creds), 'utf8').toString('base64url');
  const b = browser([], {hash: '#demo-creds=' + payload});

  assert.equal(b.ids['customer-token'].value, 'cust-1-token');
  assert.equal(b.ids['reviewer-token'].value, 'reviewer-token');
  assert.equal(b.ids['admin-token'].value, 'admin-token');
  assert.ok(b.ids['credential-source'].textContent.includes('启动脚本已注入'));
  // The URL fragment must not linger in the address bar or history.
  assert.equal(b.replaced.at(-1), '/demo');
  // One dropdown entry per customer identity, carrying its token.
  const options = b.ids.identity.children;
  assert.equal(options.map(o => o.textContent).join(','), 'customer-1,customer-2');
  assert.equal(options[1].value, 'cust-2-token');
});

test('credentials inlined by the server are applied on load', () => {
  // This is the path that works everywhere: the server writes
  // window.__CARTCARE_DEMO_CREDENTIALS__ into the /demo response itself.
  const creds = {'customer-1': 'cust-1-token', 'customer-2': 'cust-2-token',
    reviewer: 'reviewer-token', admin: 'admin-token'};
  const b = browser([], {windowCreds: creds});

  assert.equal(b.ids['customer-token'].value, 'cust-1-token');
  assert.equal(b.ids['reviewer-token'].value, 'reviewer-token');
  assert.equal(b.ids['admin-token'].value, 'admin-token');
  assert.ok(b.ids['credential-source'].textContent.includes('启动脚本已注入'));
  assert.equal(b.ids.identity.children.map(o => o.textContent).join(','), 'customer-1,customer-2');
  assert.equal(b.requests.filter(r => r.url === '/demo-config').length, 0);
});

test('injecting credentials must not stop the rest of the page from initialising', async () => {
  // Regression: option.dataset = {…} throws in strict mode, which used to abort the
  // whole IIFE after the tokens were filled — the scenario buttons never rendered.
  const creds = {'customer-1': 'c1', 'customer-2': 'c2', reviewer: 'r', admin: 'a'};
  const scenarios = [{label: '场景 A', message: 'm', user_id: 'customer-1'}];
  const b = browser([], {windowCreds: creds, scenarios});
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(b.ids['customer-token'].value, 'c1');
  assert.equal(b.ids.identity.children.length, 2);
  assert.equal(b.ids.scenarios.children.length, 1);
  assert.equal(b.ids.scenarios.children[0].textContent, '场景 A');
  assert.equal(b.handlers.submit ? 'bound' : '', '');   // no-op: keeps the handler contract explicit
});

test('without inlined credentials the page stays on manual paste', () => {
  const b = browser();
  assert.equal(b.ids['customer-token'].value, '');
  assert.equal(b.ids['credential-source'].textContent, '');
  assert.equal(b.ids.identity.children.length, 0);
});

test('a same-document hash change also injects credentials', () => {
  // Reproduces the real failure: a tab already on /demo gets /demo#demo-creds=…
  // as a same-document navigation, so the load-time init never runs.
  const b = browser();
  assert.equal(b.ids['customer-token'].value, '');
  assert.ok(b.handlers.hashchange, 'page must listen for hashchange');

  const creds = {'customer-1': 'cust-1-token', 'customer-2': 'cust-2-token',
    reviewer: 'reviewer-token', admin: 'admin-token'};
  b.location.hash = '#demo-creds=' + Buffer.from(JSON.stringify(creds), 'utf8').toString('base64url');
  b.handlers.hashchange();

  assert.equal(b.ids['customer-token'].value, 'cust-1-token');
  assert.equal(b.ids.identity.children.map(o => o.textContent).join(','), 'customer-1,customer-2');
  assert.equal(b.replaced.at(-1), '/demo');
});

test('choosing an identity sets both user_id and the matching token', () => {
  const creds = {'customer-1': 'cust-1-token', 'customer-2': 'cust-2-token',
    reviewer: 'reviewer-token', admin: 'admin-token'};
  const payload = Buffer.from(JSON.stringify(creds), 'utf8').toString('base64url');
  const b = browser([], {hash: '#demo-creds=' + payload});
  const option = b.ids.identity.children.find(o => o.textContent === 'customer-2');
  assert.equal(option.getAttribute('data-identity'), 'customer-2');
  b.ids.identity.selectedOptions = [option];
  b.ids.identity.value = option.value;
  b.ids['identity'].events.change({target: b.ids.identity});

  assert.equal(b.ids['user-id'].value, 'customer-2');
  assert.equal(b.ids['customer-token'].value, 'cust-2-token');
  assert.equal(b.ids['conv-id'].value, '');
});

test('without an injected fragment the page stays on manual paste', () => {
  const b = browser();
  assert.equal(b.ids['customer-token'].value, '');
  // The fallback sentence lives in index.html; the script must not rewrite it,
  // and it must not call replaceState when there was no fragment.
  assert.equal(b.ids['credential-source'].textContent, '');
  assert.equal(b.ids.identity.children.length, 0);
  assert.equal(b.replaced.length, 0);
});

test('sse parser survives a frame split across chunks', () => {
  const b = browser();
  const first = b.CartCareDemo.parseSseFrames('event: step\ndata: {"step":1,"phase":"star');
  assert.equal(first.frames.length, 0);
  const second = b.CartCareDemo.parseSseFrames(first.rest + 'ted"}\n\nevent: tool\ndata: {}\n\n');
  // Arrays from the vm context have a different prototype, so compare by value.
  assert.equal(second.frames.map(f => f.event).join(","), 'step,tool');
  assert.equal(second.frames[0].data.phase, 'started');
});

test('streaming turn renders progress lines, then the final answer and trace', async () => {
  const frame = (event, data) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
  const stream = [
    frame('request', {request_id: 'req-1', conv_id: 'conv-1', topology: 'single', event_version: 1}),
    frame('step', {step: 1, phase: 'started'}),
    frame('step', {step: 1, phase: 'finished', latency_ms: 820, stop_reason: null}),
    frame('tool', {step: 1, tool_name: 'request_refund', risk_level: 'dangerous', success: true}),
    frame('policy', {tool_name: 'request_refund', decision: 'require_approval', status: 'awaiting_approval'}),
    frame('approval', {action_id: 'action-1', status: 'awaiting_approval'}),
    frame('stop', {stop_reason: 'awaiting_approval'}),
    frame('answer', {text: '退款申请已提交，等待审批。'}),
    frame('final', {...chat, response: '退款申请已提交，等待审批。'}),
  ];
  const b = browser([{stream}, trace]);
  b.ids['stream-mode'].checked = true;
  b.ids.message.value = 'refund'; b.ids['user-id'].value = 'customer-1';
  b.ids['customer-token'].value = 'customer-credential';
  b.ids['admin-token'].value = 'admin-credential';

  await b.ids['chat-form'].events.submit({preventDefault() {}});

  const streamRequest = b.requests.find(r => r.url === '/chat/stream');
  assert.ok(streamRequest, 'the turn must go through the streaming endpoint');
  assert.equal(streamRequest.headers.Authorization, 'Bearer customer-credential');
  assert.ok(b.requests.some(r => r.url === '/trace/tool/req-1'));

  const progress = text(b.ids['stream-progress']);
  for (const value of ['req-1', '第 1 步 · 调用模型', '820 ms',
    '调用工具 request_refund · dangerous · 成功',
    '策略判定 require_approval · awaiting_approval', '等待人工审批 · action-1',
    '停止原因 awaiting_approval', '回答已生成（已通过一致性检查）', '本轮结束']) {
    assert.ok(progress.includes(value), value);
  }
  assert.ok(text(b.ids.turns).includes('退款申请已提交，等待审批。'));
  assert.equal(b.ids['conv-id'].value, 'conv-1');
  // Progress lines must never render the raw answer before the validated frame.
  assert.ok(!progress.includes('退款申请已提交'));
});

test('parser reassembles frames recorded from a real model run', () => {
  const file = path.join(__dirname, '../evaluation/reports/H6-4/live-stream.json');
  // Committed evidence: fail loudly instead of silently skipping if it disappears.
  assert.ok(fs.existsSync(file), 'missing committed stream evidence: ' + file);
  const recorded = JSON.parse(fs.readFileSync(file, 'utf8')).turns[0].frames;
  const sse = recorded.map(f => `event: ${f.event}\ndata: ${JSON.stringify(f.data)}\n\n`).join('');
  const b = browser();
  let buffer = "";
  const parsed = [];
  for (const chunk of sse.match(/[\s\S]{1,37}/g)) {   // arbitrary chunk boundaries
    buffer += chunk;
    const out = b.CartCareDemo.parseSseFrames(buffer);
    buffer = out.rest;
    parsed.push(...out.frames);
  }
  assert.equal(parsed.map(f => f.event).join(','), recorded.map(f => f.event).join(','));
  assert.equal(parsed.at(-1).event, 'final');
});

test('stream error frame surfaces without rendering a turn', async () => {
  const b = browser([{stream: ['event: request\ndata: {"request_id":"req-9"}\n\n',
    'event: error\ndata: {"error_code":"memory_unavailable","message":"会话记忆暂不可用"}\n\n']}]);
  b.ids['stream-mode'].checked = true;
  b.ids.message.value = 'hello'; b.ids['user-id'].value = 'customer-1';
  await b.ids['chat-form'].events.submit({preventDefault() {}});
  assert.ok(b.ids.status.textContent.includes('memory_unavailable'));
  assert.equal(b.ids.turns.children.length, 0);
});

test('deterministic helper output is visible as tool evidence', () => {
  const b = browser();
  const card = b.CartCareDemo.renderTurn({message: 'help', user_id: 'customer-1'}, chat,
    {found: true, trace: {tool_calls: [{tool_name: 'create_handoff_summary', risk_level: 'read',
      helper_result: {reason: 'requires review', sensitive_data_required: false}}]}});
  assert.ok(text(card).includes('helper_result'));
  assert.ok(text(card).includes('requires review'));
});
