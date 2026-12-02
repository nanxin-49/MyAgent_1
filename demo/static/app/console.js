/* CartCare merchant console: approvals, traces, knowledge.
 * Strictly a consumer of the public APIs: it never decides policy, never executes an
 * action, and never renders optimistic state — every mutation is followed by a refetch.
 */
(function (root) {
  "use strict";
  const {el, clear, pretty, json} = root.CartCare.dom;
  const {request} = root.CartCare.api;
  const credentials = root.CartCare.credentials;
  const $ = id => document.getElementById(id);

  function token(kind) {
    const id = kind === "reviewer" ? "reviewer-token" : "admin-token";
    const node = $(id);
    return node ? node.value.trim() : "";
  }

  function status(text) {
    const node = $("status");
    if (node) node.textContent = text;
  }

  // ── overview ───────────────────────────────────────────────────────────────
  function metric(label, value, hint) {
    const box = el("div", undefined, "metric");
    box.append(el("span", label, "metric-label"), el("strong", String(value), "metric-value"));
    if (hint) box.append(el("span", hint, "metric-hint"));
    return box;
  }

  function renderOverview(summary) {
    const host = clear($("metrics"));
    const agents = Object.values(summary.agent_stats || {});
    const success = agents.length
      ? Math.round(agents.reduce((sum, a) => sum + (a.success_rate || 0), 0) / agents.length * 1000) / 10
      : null;
    const avgMs = agents.length
      ? Math.round(agents.reduce((sum, a) => sum + (a.avg_ms || 0), 0) / agents.length)
      : null;
    host.append(
      metric("Agent 成功率", success === null ? "未观测" : `${success}%`),
      metric("平均延迟", avgMs === null ? "未观测" : `${avgMs} ms`),
      metric("工具数", Object.keys(summary.tool_stats || {}).length),
      metric("活跃告警", (summary.active_alerts || []).length),
    );
    const alerts = clear($("alerts"));
    if (!(summary.active_alerts || []).length) {
      alerts.append(el("p", "当前没有活跃告警。", "meta"));
    }
    for (const alert of summary.active_alerts || []) {
      alerts.append(el("p", `[${alert.severity || "info"}] ${alert.message || ""}`, "meta"));
    }
    for (const suggestion of summary.suggestions || []) {
      alerts.append(el("p", `建议 · ${suggestion.title} → ${suggestion.action}`, "meta"));
    }
    return host;
  }

  // ── approvals ──────────────────────────────────────────────────────────────
  const ACTION_LABEL = {awaiting_approval: "等待审批", completed: "已完成", rejected: "已拒绝",
                        failed: "失败", approved: "已批准", pending: "处理中"};

  function renderApprovals(payload, onCommand) {
    const host = clear($("approvals"));
    const items = (payload && payload.items) || [];
    if (!items.length) {
      host.append(el("p", "队列为空。客户提交的退款/取消会在需要时出现在这里。", "meta"));
      return host;
    }
    const table = el("table", undefined, "queue");
    const head = el("tr");
    for (const label of ["动作", "客户", "订单", "金额", "策略", "状态", "操作"]) {
      head.append(el("th", label));
    }
    table.append(head);
    for (const item of items) {
      const row = el("tr");
      row.append(
        el("td", item.action_type),
        el("td", item.user_id),
        el("td", item.order_id),
        el("td", item.amount === null ? "-" : item.amount),
        el("td", `${item.policy_decision}${item.reason_code ? " · " + item.reason_code : ""}`),
        el("td", ACTION_LABEL[item.status] || item.status),
      );
      const cell = el("td");
      if (item.status === "awaiting_approval") {
        const reason = el("input");
        reason.type = "text";
        reason.maxLength = 500;
        reason.placeholder = "拒绝原因（选填）";
        reason.setAttribute("aria-label", `拒绝原因 ${item.order_id}`);
        cell.append(reason);
        for (const command of ["approve", "reject"]) {
          const button = el("button", command === "approve" ? "批准" : "拒绝", "btn");
          button.type = "button";
          button.setAttribute("data-action", command);
          button.setAttribute("data-action-id", item.action_id);
          button.addEventListener("click", () => onCommand(command, item, reason.value.trim()));
          cell.append(button);
        }
      } else {
        cell.append(el("span", "—", "meta"));
      }
      row.append(cell);
      table.append(row);
    }
    host.append(table,
      el("p", "批准会直接走既有 ActionService；页面不做乐观更新，操作后重新拉取队列。", "meta"));
    return host;
  }

  async function approve(actionId, item, command, reason) {
    const current = token("reviewer");
    const body = {user_id: item.user_id, request_id: item.request_id};
    if (command === "reject" && reason) body.reason = reason;
    return request(`/actions/${encodeURIComponent(actionId)}/${command}`, body, current);
  }

  // ── traces ─────────────────────────────────────────────────────────────────
  function renderTraceList(payload, onSelect) {
    const host = clear($("traces"));
    const items = (payload && payload.items) || [];
    if (!items.length) {
      host.append(el("p", "还没有请求记录。", "meta"));
      return host;
    }
    for (const trace of items) {
      const row = el("button", `${trace.request_id} · ${(trace.tools_used || []).join("、") || "无工具"} · ${trace.stop_reason || "-"}`, "row");
      row.type = "button";
      row.setAttribute("data-request-id", trace.request_id);
      row.addEventListener("click", () => onSelect(trace.request_id));
      host.append(row);
    }
    return host;
  }

  function renderTraceDetail(trace) {
    const host = clear($("trace-detail"));
    if (!trace) {
      host.append(el("p", "选择左侧一次会话来查看按步轨迹。", "meta"));
      return host;
    }
    host.append(el("h3", `request ${trace.request_id}`));
    host.append(el("p", `停止原因 ${trace.stop_reason || "-"} · 总延迟 ${trace.latency_ms} ms · ` +
                        `工具 ${(trace.tools_used || []).join("、") || "无"}`, "meta"));
    for (const step of trace.steps || []) {
      const card = el("div", undefined, "step");
      const head = el("div", undefined, "step-head");
      head.append(el("strong", `第 ${step.step} 步`),
                  el("span", `${step.latency_ms} ms · in ${step.input_tokens} / out ${step.output_tokens}`, "meta"));
      if (step.stop_reason) head.append(el("span", step.stop_reason, "badge ok"));
      card.append(head);
      for (const tool of step.tools || []) {
        card.append(el("p", `${tool.tool_name} · ${tool.risk_level} · ` +
                            `${tool.success ? "成功" : (tool.error_code || "失败")} · ${tool.latency_ms} ms`, "meta"));
      }
      host.append(card);
    }
    return host;
  }

  // ── knowledge ──────────────────────────────────────────────────────────────
  function renderKnowledge(stats) {
    const host = clear($("knowledge"));
    host.append(metric("已入库片段", stats.total_chunks), metric("检索模式", "B0 词面"),
                metric("说明", "引用只证明检索来源，不代表逐句事实核验", ""));
    return host;
  }

  function renderSearch(payload) {
    const host = clear($("search-results"));
    host.append(el("p", `检索状态 ${payload.retrieval_status || "-"} · ${(payload.results || []).length} 条`, "meta"));
    for (const result of payload.results || []) {
      const card = el("div", undefined, "step");
      card.append(el("strong", result.title || result.document_id || "未命名片段"),
                  el("p", (result.content || "").slice(0, 200), "meta"),
                  el("p", `citation: ${result.citation || result.reference || "-"}`, "meta"));
      host.append(card);
    }
    return host;
  }

  // ── wiring ─────────────────────────────────────────────────────────────────
  const PANELS = {overview: "panel-overview", approvals: "panel-approvals",
                  traces: "panel-traces", knowledge: "panel-knowledge"};

  function selectTab(name) {
    for (const [key, panelId] of Object.entries(PANELS)) {
      const panel = $(panelId);
      if (panel) panel.hidden = key !== name;
      const tab = $("tab-" + key);
      if (tab && tab.setAttribute) tab.setAttribute("aria-selected", String(key === name));
    }
    return name;
  }

  async function loadOverview() {
    status("加载概览…");
    try {
      renderOverview(await request("/monitor", undefined, token("admin")));
      status("概览已更新");
    } catch (error) { status(error.message); }
  }

  async function loadApprovals() {
    status("加载审批队列…");
    try {
      const chosen = $("approval-status");
      const query = ["limit=50"];
      if (chosen && chosen.value) query.push(`status=${encodeURIComponent(chosen.value)}`);
      const payload = await request(`/actions?${query.join("&")}`, undefined, token("reviewer"));
      renderApprovals(payload, async (command, item, reason) => {
        status(`提交 ${command}…`);
        let outcome;
        try {
          const result = await approve(item.action_id, item, command, reason);
          outcome = `${command}: ${result.status}`;
        } catch (error) { outcome = error.message; }
        await loadApprovals();          // no optimistic state: always refetch
        status(`${outcome} · ${$("status").textContent}`);
      });
      status("审批队列已更新");
    } catch (error) { status(error.message); }
  }

  async function loadTraces() {
    status("加载会话…");
    try {
      const payload = await request("/trace/tools?limit=20", undefined, token("admin"));
      renderTraceList(payload, async requestId => {
        try {
          const envelope = await request(`/trace/tool/${encodeURIComponent(requestId)}`,
                                         undefined, token("admin"));
          renderTraceDetail(envelope.found ? envelope.trace : null);
        } catch (error) { status(error.message); }
      });
      renderTraceDetail(null);
      status("会话已更新");
    } catch (error) { status(error.message); }
  }

  async function loadKnowledge() {
    status("加载知识库…");
    try {
      renderKnowledge(await request("/knowledge/stats", undefined, token("admin")));
      status("知识库已更新");
    } catch (error) { status(error.message); }
  }

  function bind() {
    const tabs = {overview: "tab-overview", approvals: "tab-approvals",
                  traces: "tab-traces", knowledge: "tab-knowledge"};
    const loaders = {overview: loadOverview, approvals: loadApprovals,
                     traces: loadTraces, knowledge: loadKnowledge};
    for (const [name, id] of Object.entries(tabs)) {
      const button = $(id);
      if (button) button.addEventListener("click", () => {
        selectTab(name);
        loaders[name]();
      });
    }
    for (const [id, loader] of [["refresh-overview", loadOverview],
                                ["refresh-approvals", loadApprovals],
                                ["refresh-traces", loadTraces],
                                ["refresh-knowledge", loadKnowledge]]) {
      const button = $(id);
      if (button) button.addEventListener("click", loader);
    }
    const filter = $("approval-status");
    if (filter) filter.addEventListener("change", loadApprovals);

    const search = $("search-form");
    if (search) search.addEventListener("submit", async event => {
      event.preventDefault();
      const query = $("search-query").value.trim();
      if (!query) return;
      status("检索中…");
      try {
        renderSearch(await request(`/search?query=${encodeURIComponent(query)}`,
                                   undefined, token("admin")));
        status("检索完成");
      } catch (error) { status(error.message); }
    });
  }

  function initCredentials() {
    try {
      const injected = credentials.applyWindowCredentials() ||
                       credentials.applyFragmentCredentials();
      if (injected) credentials.fillIdentityOptions(injected);
      return injected;
    } catch (error) {
      const note = $("credential-source");
      if (note) note.textContent = "凭据自动填入失败：" + error.message;
      return null;
    }
  }

  root.CartCareConsole = {
    renderOverview, renderApprovals, renderTraceList, renderTraceDetail,
    renderKnowledge, renderSearch, selectTab, loadOverview, loadApprovals,
    loadTraces, loadKnowledge, approve,
  };

  initCredentials();
  bind();
  selectTab("overview");
  loadOverview();
})(typeof globalThis !== "undefined" ? globalThis : this);
