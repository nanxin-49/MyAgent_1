/* Merchant console rendering; fake DOM/API, not live integration. */
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = ['../demo/static/app/core.js', '../demo/static/app/console.js']
  .map(rel => fs.readFileSync(path.join(__dirname, rel), 'utf8')).join("\n");

class Element {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.events = {}; this.textContent = '';
    this.value = ''; this.attributes = {}; this.hidden = false;
  }
  get dataset() {return this._dataset || (this._dataset = {});}
  setAttribute(name, value) {this.attributes[name] = String(value);}
  getAttribute(name) {return this.attributes[name] ?? null;}
  append(...els) {this.children.push(...els);}
  prepend(el) {this.children.unshift(el);}
  addEventListener(name, handler) {this.events[name] = handler;}
}

const IDS = ['status', 'credential-source', 'manual-credentials', 'reviewer-token', 'admin-token',
  'metrics', 'alerts', 'approvals', 'approval-status', 'refresh-overview', 'refresh-approvals',
  'traces', 'trace-detail', 'refresh-traces', 'knowledge', 'search-form', 'search-query',
  'search-results', 'refresh-knowledge', 'panel-overview', 'panel-approvals', 'panel-traces',
  'panel-knowledge', 'tab-overview', 'tab-approvals', 'tab-traces', 'tab-knowledge'];

function consoleBrowser(routes = [], options = {}) {
  const ids = Object.fromEntries(IDS.map(id => [id, new Element(id)]));
  ids['approval-status'].value = 'awaiting_approval';
  const all = Object.values(ids);
  const requests = [];
  const respond = data => ({ok: true, status: 200, json: async () => data,
    text: async () => JSON.stringify(data)});
  const context = {
    TextDecoder, atob, window: options.windowCreds
      ? {__CARTCARE_DEMO_CREDENTIALS__: options.windowCreds} : {},
    location: {hash: '', pathname: '/console', search: ''},
    history: {replaceState: () => {}}, addEventListener: () => {},
    document: {body: {classList: {toggle: () => {}}},
      getElementById: id => ids[id],
      createElement: tag => {const node = new Element(tag); all.push(node); return node;},
      querySelectorAll: () => all},
    fetch: async (url, init) => {
      requests.push({url, method: (init && init.method) || 'GET',
                     headers: (init && init.headers) || {},
                     body: init && init.body ? JSON.parse(init.body) : undefined});
      if (url.includes('/demo-config')) return {ok: false, status: 404, json: async () => ({}),
        text: async () => '{}'};
      for (const [needle, handler] of routes) {
        if (url.includes(needle)) return respond(await handler(url, init));
      }
      return {ok: false, status: 404, json: async () => ({}), text: async () => '{}'};
    },
  };
  vm.runInNewContext(source, context);
  return {...context, ids, all, requests};
}

function text(node) {
  if (!node) return '';
  return [node.textContent, ...(node.children || []).map(text)].join('\n');
}

const MONITOR = {
  agent_stats: {support_0: {success_rate: 0.96, avg_ms: 820, total: 50}},
  tool_stats: {get_order: {}, request_refund: {}},
  active_alerts: [{severity: 'warning', message: 'p95 超过阈值'}],
  suggestions: [{title: '缩短提示词', action: '精简 Skill', priority: 2}],
};

const ACTIONS = {items: [{
  action_id: 'act-1', action_type: 'refund', status: 'awaiting_approval',
  user_id: 'customer-1', order_id: 'ORD-DEMO-APPROVAL', amount: '800.00',
  policy_decision: 'require_approval', reason_code: 'amount_requires_approval',
  request_id: 'req-1', created_at: '2026-11-16T10:00:00Z',
}], count: 1};

test('overview renders metrics, alerts and suggestions', async () => {
  const b = consoleBrowser([['/monitor', async () => MONITOR]]);
  await new Promise(resolve => setImmediate(resolve));
  const metrics = text(b.ids.metrics);
  assert.ok(metrics.includes('96%'), metrics);
  assert.ok(metrics.includes('820 ms'));
  assert.ok(metrics.includes('工具数'));
  assert.equal(b.ids.metrics.children.length, 4);
  assert.ok(text(b.ids.alerts).includes('p95 超过阈值'));
  assert.ok(text(b.ids.alerts).includes('精简 Skill'));
});

test('approval row calls the existing endpoint and then refetches the queue', async () => {
  let listCalls = 0;
  const b = consoleBrowser([
    ['/monitor', async () => MONITOR],
    ['/actions/act-1/approve', async () => ({status: 'completed', action_id: 'act-1'})],
    ['/actions?', async () => {listCalls += 1; return ACTIONS;}],
  ]);
  b.ids['reviewer-token'].value = 'reviewer-credential';
  await new Promise(resolve => setImmediate(resolve));
  b.ids['tab-approvals'].events.click();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));

  const queue = text(b.ids.approvals);
  for (const value of ['refund', 'customer-1', 'ORD-DEMO-APPROVAL', '800.00', '等待审批']) {
    assert.ok(queue.includes(value), value);
  }
  assert.equal(listCalls, 1);

  const approveButton = b.all.find(el => el.getAttribute('data-action') === 'approve');
  assert.ok(approveButton, 'approve button must exist');
  approveButton.events.click();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));

  const post = b.requests.find(r => r.url === '/actions/act-1/approve');
  assert.equal(post.method, 'POST');
  assert.equal(post.headers.Authorization, 'Bearer reviewer-credential');
  assert.equal(post.body.user_id, 'customer-1');
  assert.equal(post.body.request_id, 'req-1');
  // No optimistic state: the queue is refetched after the command.
  assert.equal(listCalls, 2);
});

test('merchant rejection uses reviewer credentials and refetches actual queue state', async () => {
  let lists = 0;
  const b = consoleBrowser([
    ['/monitor', async () => MONITOR],
    ['/actions/act-1/reject', async () => ({status: 'rejected', action_id: 'act-1'})],
    ['/actions?', async () => {lists += 1; return ACTIONS;}],
  ]);
  b.ids['reviewer-token'].value = 'reviewer-credential';
  await new Promise(resolve => setImmediate(resolve));
  b.ids['tab-approvals'].events.click();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  b.all.find(e => e.getAttribute('data-action') === 'reject').events.click();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  const post = b.requests.find(r => r.url === '/actions/act-1/reject');
  assert.equal(post.method, 'POST');
  assert.equal(post.headers.Authorization, 'Bearer reviewer-credential');
  assert.equal(post.body.user_id, 'customer-1');
  assert.equal(post.body.request_id, 'req-1');
  assert.equal(lists, 2);
});

test('merchant rejection sends the entered reason using reviewer credentials', async () => {
  const b = consoleBrowser([
    ['/monitor', async () => MONITOR],
    ['/actions/act-1/reject', async () => ({status: 'rejected'})],
    ['/actions?', async () => ACTIONS],
  ]);
  b.ids['reviewer-token'].value = 'reviewer-credential';
  await new Promise(resolve => setImmediate(resolve));
  b.ids['tab-approvals'].events.click();
  await new Promise(resolve => setImmediate(resolve));
  const reason = b.all.find(e => e.getAttribute('aria-label') === '拒绝原因 ORD-DEMO-APPROVAL');
  assert.ok(reason);
  reason.value = '材料不完整';
  b.all.find(e => e.getAttribute('data-action') === 'reject').events.click();
  await new Promise(resolve => setImmediate(resolve));
  const post = b.requests.find(r => r.url.endsWith('/reject'));
  assert.equal(post.body.reason, '材料不完整');
  assert.equal(post.headers.Authorization, 'Bearer reviewer-credential');
});

test('failed reviewer command remains visible after refreshing the queue', async () => {
  let lists = 0;
  const b = consoleBrowser([
    ['/monitor', async () => MONITOR],
    ['/actions/act-1/reject', async () => {throw new Error('HTTP 403: customer identity required');}],
    ['/actions?', async () => {lists += 1; return ACTIONS;}],
  ]);
  await new Promise(resolve => setImmediate(resolve));
  b.ids['tab-approvals'].events.click();
  await new Promise(resolve => setImmediate(resolve));
  b.all.find(e => e.getAttribute('data-action') === 'reject').events.click();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(lists, 2);
  assert.match(text(b.ids.status), /HTTP 403/);
  assert.ok(text(b.ids.approvals).includes('等待审批'));
});

test('trace list opens a per-step timeline', async () => {
  const trace = {found: true, trace: {request_id: 'req-1', stop_reason: 'completed',
    latency_ms: 900, tools_used: ['get_order'], steps: [
      {step: 1, latency_ms: 300, input_tokens: 10, output_tokens: 2, stop_reason: null,
        tools: [{tool_name: 'get_order', risk_level: 'read', success: true, latency_ms: 12}]},
      {step: 2, latency_ms: 600, input_tokens: 20, output_tokens: 3, stop_reason: 'completed',
        tools: []},
    ]}};
  const b = consoleBrowser([
    ['/monitor', async () => MONITOR],
    ['/trace/tool/req-1', async () => trace],
    ['/trace/tools', async () => ({items: [{request_id: 'req-1', tools_used: ['get_order'],
                                            stop_reason: 'completed'}]})],
  ]);
  b.ids['admin-token'].value = 'admin-credential';
  await new Promise(resolve => setImmediate(resolve));
  b.ids['tab-traces'].events.click();
  await new Promise(resolve => setImmediate(resolve));

  const row = b.all.find(el => el.getAttribute('data-request-id') === 'req-1');
  assert.ok(row, 'trace row must exist');
  row.events.click();
  await new Promise(resolve => setImmediate(resolve));

  const detail = text(b.ids['trace-detail']);
  for (const value of ['req-1', '第 1 步', 'get_order', '第 2 步', 'completed']) {
    assert.ok(detail.includes(value), value);
  }
  const fetchDetail = b.requests.find(r => r.url === '/trace/tool/req-1');
  assert.equal(fetchDetail.headers.Authorization, 'Bearer admin-credential');
});

test('tabs switch panels and knowledge search renders results', async () => {
  const b = consoleBrowser([
    ['/monitor', async () => MONITOR],
    ['/knowledge/stats', async () => ({total_chunks: 6})],
    ['/search', async () => ({retrieval_status: 'usable', results: [
      {title: '退款政策', content: '7 天无理由', citation: 'policy@v1#0'}]})],
  ]);
  b.ids['admin-token'].value = 'admin-credential';
  await new Promise(resolve => setImmediate(resolve));
  b.ids['tab-knowledge'].events.click();
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(b.ids['panel-knowledge'].hidden, false);
  assert.equal(b.ids['panel-overview'].hidden, true);
  assert.ok(text(b.ids.knowledge).includes('6'));

  b.ids['search-query'].value = '退款到账';
  b.ids['search-form'].events.submit({preventDefault() {}});
  await new Promise(resolve => setImmediate(resolve));
  const results = text(b.ids['search-results']);
  assert.ok(results.includes('退款政策') && results.includes('usable'));
  assert.ok(b.requests.some(r => r.url.includes('/search?query=')));
});

test('injected credentials fill the console token fields', () => {
  const creds = {'customer-1': 'c1', 'customer-2': 'c2', reviewer: 'rv', admin: 'ad'};
  const b = consoleBrowser([['/monitor', async () => MONITOR]], {windowCreds: creds});
  assert.equal(b.ids['reviewer-token'].value, 'rv');
  assert.equal(b.ids['admin-token'].value, 'ad');
  assert.ok(b.ids['credential-source'].textContent.includes('启动脚本已注入'));
});
