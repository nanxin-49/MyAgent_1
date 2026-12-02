/* Admin Trace workspace. Only the existing admin endpoints supply execution data. */
(function (root) {
  "use strict";
  const {el, clear, pretty} = root.CartCare.dom;
  const {actionBadge, formatTime} = root.CartCare.business;
  const {request} = root.CartCare.api;
  const $ = id => document.getElementById(id);
  let activeId = "", list = [], serial = 0, listSerial = 0;
  const token = () => $("admin-token").value.trim();
  const value = (given, suffix = "") => given == null ? "—" : String(given) + suffix;

  function status(text, error = false) {
    const target = $("trace-status");
    target.textContent = text;
    target.className = "inline-status" + (error ? " error" : "");
  }

  function empty(parent, heading, text) {
    const box = el("div", undefined, "empty-panel trace-empty");
    box.append(el("h2", heading), el("p", text, "meta"));
    parent.append(box);
  }

  function section(parent, title, description) {
    const block = el("section", undefined, "surface trace-section");
    const header = el("header", undefined, "section-bar");
    const group = el("div"); group.append(el("h2", title));
    if (description) group.append(el("p", description));
    header.append(group); block.append(header);
    const body = el("div", undefined, "trace-section-body"); block.append(body);
    parent.append(block);
    return body;
  }

  function renderList() {
    const host = clear($("traces"));
    if (!list.length) {
      host.append(el("p", "暂无可查看的记录。", "meta rail-empty"));
      return;
    }
    for (const item of list) {
      const button = el("button", undefined, "trace-row" + (activeId === item.request_id ? " selected" : ""));
      button.type = "button";
      button.setAttribute("data-request-id", item.request_id);
      button.setAttribute("aria-current", String(activeId === item.request_id));
      button.append(el("strong", item.request_id, "mono"), el("span",
        (item.stop_reason || "状态未记录") + " · " + value(item.latency_ms, " ms"), "meta"),
        el("span", formatTime(item.timestamp), "meta"));
      button.addEventListener("click", () => openTrace(item.request_id));
      host.append(button);
    }
  }

  function renderSteps(parent, trace) {
    const body = section(parent, "执行步骤", "按模型调用排序。展开工具可查看参数摘要、结果与错误代码。");
    if (!trace.steps?.length) body.append(el("p", "本次请求没有模型步骤记录。", "meta"));
    for (const step of trace.steps || []) {
      const row = el("div", undefined, "trace-step");
      const heading = el("div", undefined, "step-heading");
      heading.append(el("strong", "步骤 " + step.step + " · " + (step.model || "Agent")),
        el("span", value(step.input_tokens) + " in / " + value(step.output_tokens) +
          " out · " + value(step.latency_ms, " ms"), "meta mono"));
      row.append(heading);
      if (step.error_type || step.stop_reason) row.append(el("p", [step.stop_reason, step.error_type].filter(Boolean).join(" · "), "meta"));
      for (const tool of step.tools || []) {
        const detail = el("details", undefined, "trace-tool");
        detail.append(el("summary", tool.tool_name + " · " + (tool.success ? "已返回" : tool.error_code || "失败")));
        const signals = [tool.risk_level, value(tool.latency_ms, " ms"), tool.error_type, tool.error_code].filter(Boolean);
        detail.append(el("p", signals.join(" · "), "meta"),
          el("h3", "参数摘要"), el("pre", pretty(tool.parameter_summary || {}), "code-box"),
          el("h3", "结果摘要"), el("pre", pretty(tool.result_summary || {}), "code-box"));
        row.append(detail);
      }
      body.append(row);
    }
  }

  function renderRag(parent, calls) {
    const host = section(parent, "RAG 与引用");
    const rag = calls.filter(call => call.tool_name === "search_knowledge_base");
    if (!rag.length) host.append(el("p", "本次请求未记录知识检索。", "meta"));
    for (const call of rag) {
      host.append(el("p", [call.retrieval_status, call.rerank_status, call.error_code].filter(Boolean).join(" · ") || "未记录检索状态"));
      const citations = el("ul", undefined, "citations");
      for (const item of call.citations || []) {
        const hit = (call.retrieval_hits || []).find(record => record.document_id === item.document_id && record.chunk_index === item.chunk_index);
        const row = el("li");
        if (hit?.title) row.append(el("strong", hit.title));
        row.append(el("p", item.reference, "mono"), el("p", item.source, "meta"));
        citations.append(row);
      }
      if (citations.children.length) host.append(citations);
    }
  }

  function renderActions(parent, calls, current) {
    const host = section(parent, "策略、回执与恢复", "Trace 保存调用时快照。当前业务状态如果可读，来自审批队列。");
    const actions = calls.filter(call => call.action_result);
    if (!actions.length) host.append(el("p", "本次请求没有状态变更回执。", "meta"));
    for (const call of actions) {
      const snapshot = call.action_result;
      const observed = current.find(item => item.action_id === snapshot.action_id);
      const row = el("section", undefined, "trace-action");
      row.append(el("strong", call.tool_name), el("p", snapshot.action_id, "meta mono"),
        el("p", ["Policy", snapshot.policy_decision, snapshot.reason_code, snapshot.policy_version].filter(Boolean).join(" · "), "meta"));
      const comparison = el("div", undefined, "trace-comparison");
      for (const [label, state] of [["执行时快照", snapshot.status], ["队列当前状态", observed?.status]]) {
        const cell = el("div"); cell.append(el("span", label, "meta"));
        cell.append(state ? actionBadge(state) : el("span", "未读取", "meta"));
        comparison.append(cell);
      }
      row.append(comparison);
      if (snapshot.status === "awaiting_approval") {
        row.append(el("p", "该步骤曾等待人工审批。Checkpoint 状态与恢复结果由客户在原对话查看。", "meta"));
      }
      host.append(row);
    }
  }

  function renderEvents(parent, trace) {
    const host = section(parent, "SSE 对照", "根据已保存的步骤与工具快照重建。现有 Trace API 不提供原始 SSE 回放或断流记录。");
    const events = el("ol", undefined, "event-list");
    const add = (kind, description) => {
      const row = el("li"); row.append(el("code", kind), el("span", description)); events.append(row);
    };
    add("request", trace.request_id);
    for (const step of trace.steps || []) {
      add("step", "步骤 " + step.step + " · " + value(step.latency_ms, " ms"));
      for (const tool of step.tools || []) {
        add("tool", tool.tool_name + (tool.error_code ? " · " + tool.error_code : ""));
        if (tool.result_summary?.action_status === "awaiting_approval") add("approval", "执行时等待商家审批");
      }
    }
    if (trace.stop_reason) add("stop", trace.stop_reason);
    host.append(events);
  }

  function renderCalls(parent, calls) {
    const host = section(parent, "模型调用");
    if (!calls.length) host.append(el("p", "本次请求没有模型调用明细。", "meta"));
    for (const call of calls) {
      const row = el("div", undefined, "call-row");
      row.append(el("strong", call.stage || "model"),
        el("span", value(call.input_tokens) + " in / " + value(call.output_tokens) +
          " out · " + value(call.latency_ms, " ms"), "meta mono"));
      if (call.error_type) row.append(el("span", call.error_type, "error"));
      host.append(row);
    }
  }

  function renderTrace(trace, current) {
    const host = clear($("trace-detail"));
    const intro = el("header", undefined, "trace-intro");
    intro.append(el("p", "请求详情", "eyebrow"), el("h2", trace.request_id, "mono"), el("p",
      [formatTime(trace.timestamp), trace.stop_reason, trace.agent_type].filter(Boolean).join(" · "), "meta"));
    host.append(intro);
    const stats = el("div", undefined, "metrics trace-metrics");
    for (const [label, entry] of [["Agent 步骤", value(trace.step_count ?? trace.steps?.length)],
      ["模型调用", value(trace.model_call_count)], ["Agent 延迟", value(trace.latency_ms, " ms")],
      ["请求延迟", value(trace.request_latency_ms, " ms")]]) {
      const block = el("div", undefined, "metric");
      block.append(el("span", label, "metric-label"), el("strong", entry, "metric-value"));
      stats.append(block);
    }
    host.append(stats);
    const calls = trace.tool_calls || [];
    const columns = el("div", undefined, "trace-grid");
    const primary = el("div"), secondary = el("div");
    renderSteps(primary, trace);
    renderActions(primary, calls, current);
    renderRag(secondary, calls);
    renderCalls(secondary, trace.model_calls || []);
    renderEvents(secondary, trace);
    columns.append(primary, secondary);
    host.append(columns);
  }

  async function openTrace(id) {
    const credential = token();
    if (!credential || !id) return;
    const requestVersion = ++serial;
    activeId = id;
    renderList();
    const host = clear($("trace-detail"));
    status("正在读取请求…");
    try {
      const result = await request("/trace/tool/" + encodeURIComponent(id), undefined, credential);
      if (requestVersion !== serial || credential !== token()) return;
      if (!result.found) {
        empty(host, "未找到该请求", "请核对 Request ID。进程重启或保留上限也可能使记录不可用。");
        status("");
        return;
      }
      const hasActions = (result.trace.tool_calls || []).some(call => call.action_result?.action_id);
      let current = [];
      if (hasActions) {
        const queue = await request("/actions?limit=100", undefined, credential).catch(() => null);
        current = queue?.items || [];
      }
      if (requestVersion !== serial || credential !== token()) return;
      status("");
      renderTrace(result.trace, current);
    } catch (error) {
      if (requestVersion === serial && credential === token()) status(error.message, true);
    }
  }

  function disconnect() {
    ++serial; ++listSerial;
    list = []; activeId = "";
    renderList();
    clear($("trace-detail"));
  }

  async function load() {
    const credential = token(), version = ++listSerial;
    if (!credential) {
      disconnect();
      status("");
      empty($("trace-detail"), "连接管理员以查看执行记录", "使用启动器的开发者链接，或在左侧填写管理员凭据。");
      return;
    }
    status("正在读取执行记录…");
    try {
      const result = await request("/trace/tools?limit=50", undefined, credential);
      if (version !== listSerial || credential !== token()) return;
      list = result.items || [];
      renderList();
      const id = activeId || list[0]?.request_id;
      if (id) await openTrace(id);
      else {
        status("");
        empty(clear($("trace-detail")), "暂无执行记录", "先在客服中心发起对话，然后刷新此页。");
      }
    } catch (error) {
      if (version !== listSerial || credential !== token()) return;
      disconnect();
      status(error.message, true);
      empty($("trace-detail"), "无法读取执行记录", "Trace API 需要有效的管理员凭据。");
    }
  }

  const credentials = root.CartCare.credentials;
  credentials.applyWindowCredentials() || credentials.applyFragmentCredentials();
  const initial = new URLSearchParams(root.location.search).get("request_id");
  if (initial) {activeId = initial; $("request-search").value = initial;}
  $("refresh-traces").addEventListener("click", load);
  $("trace-connect").addEventListener("submit", event => {event.preventDefault(); load();});
  $("trace-search").addEventListener("submit", event => {
    event.preventDefault();
    if (!token()) {load(); return;}
    openTrace($("request-search").value.trim());
  });
  $("admin-token").addEventListener("input", () => {disconnect(); status("确认凭据后点击连接。");});
  root.CartCareTrace = {load, openTrace};
  load();
})(typeof globalThis !== "undefined" ? globalThis : this);
