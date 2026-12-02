/* Merchant workspace. Lists and decisions use the scoped reviewer credential. */
(function (root) {
  "use strict";
  const {el, clear} = root.CartCare.dom;
  const {actionBadge, actionLabel, formatTime} = root.CartCare.business;
  const {request} = root.CartCare.api;
  const $ = id => document.getElementById(id);
  const pages = {
    overview: ["运营概览", "查看审核范围内的售后申请和交接记录。"],
    approvals: ["待审批", "核对订单和客户信息，然后批准或拒绝申请。"],
    history: ["处理历史", "查看已有结果的售后申请及审核记录。"],
    handoffs: ["Agent 交接", "查看分配范围内的模拟人工交接。"],
  };
  const pendingStatus = "awaiting_approval";
  let page = "overview", selected = null, version = 0, busy = false, connectedToken = "";
  const documents = new Map();
  const reviewer = () => $("reviewer-token").value.trim();

  function status(text, error = false) {
    const box = $("status");
    box.textContent = text;
    box.className = "inline-status" + (error ? " error" : "");
  }

  function empty(host, title, subtitle) {
    const block = el("div", undefined, "empty-panel");
    block.append(el("strong", title));
    if (subtitle) block.append(el("p", subtitle, "meta"));
    host.append(block);
  }

  function metric(label, value) {
    const box = el("div", undefined, "metric");
    box.append(el("span", label, "metric-label"), el("strong", String(value), "metric-value"));
    return box;
  }

  function table(host, headers) {
    const table = el("table", undefined, "record-table");
    const thead = el("thead"), head = el("tr"), body = el("tbody");
    for (const label of headers) {const cell = el("th", label); cell.scope = "col"; head.append(cell);}
    thead.append(head); table.append(thead, body); host.append(table);
    return body;
  }

  function renderActions(host, items, select) {
    clear(host);
    if (!items.length) {
      empty(host, "暂无记录", "有新的售后申请或处理结果时，会出现在这里。");
      return;
    }
    const body = table(host, ["申请 / 订单", "客户", "金额", "状态"]);
    for (const item of items) {
      const row = el("tr", undefined, item.action_id === selected ? "selected-row" : "");
      const first = el("td");
      const button = el("button", actionLabel(item.action_type), "table-link");
      button.type = "button";
      button.setAttribute("data-action-id", item.action_id);
      button.setAttribute("aria-current", String(item.action_id === selected));
      button.addEventListener("click", () => select(item.action_id));
      first.append(button, el("div", item.order_id || "—", "meta mono"));
      const state = el("td"); state.append(actionBadge(item.status));
      row.append(first, el("td", item.user_id || "—", "mono"),
        el("td", item.amount == null ? "—" : "¥" + item.amount), state);
      body.append(row);
    }
  }

  function fields(parent, values) {
    const list = el("dl", undefined, "fact-list");
    for (const [key, value] of values) list.append(el("dt", key), el("dd", value || "—"));
    parent.append(list);
  }

  async function runCommand(item, command, reason, controls) {
    if (busy || !reviewer()) return;
    busy = true;
    const credential = reviewer();
    for (const button of controls) button.disabled = true;
    status(command === "approve" ? "正在提交批准…" : "正在提交拒绝…");
    try {
      const body = {user_id: item.user_id, request_id: item.request_id};
      if (command === "reject" && reason) body.reason = reason;
      const result = await request("/actions/" + encodeURIComponent(item.action_id) + "/" + command, body, credential);
      if (credential !== reviewer()) return;
      documents.set(item.action_id, result);
      await load();
      if (credential === reviewer()) {
        const label = result.status === "rejected" ? "拒绝结果已记录" : "审批结果已记录";
        status(label + "。客户可回到原对话查看进展或恢复处理。");
      }
    } catch (error) {
      if (credential === reviewer()) {
        status(error.status === 403
          ? error.message + "。请核对审核员身份、客户审核范围及独立审核要求。" : error.message, true);
      }
    } finally {
      busy = false;
      for (const button of controls) button.disabled = false;
    }
  }

  function renderDetail(host, item, isPending) {
    clear(host);
    if (!item) {
      empty(host, "选择一条申请", "在这里查看订单、客户信息和审批结果。");
      return;
    }
    const head = el("div", undefined, "record-heading");
    head.append(el("h2", actionLabel(item.action_type)), actionBadge(item.status));
    host.append(head);
    fields(host, [["订单编号", item.order_id], ["客户编号", item.user_id],
      ["申请金额", item.amount == null ? null : "¥" + item.amount], ["提交时间", formatTime(item.created_at)],
      ["最近更新", formatTime(item.updated_at)], ["处理人", item.reviewed_by]]);
    if (item.status === pendingStatus) host.append(el("p", item.reason_code === "amount_requires_approval"
      ? "退款金额达到人工审核条件。" : "此申请需由独立审核员处理。", "meta"));
    const result = documents.get(item.action_id);
    if (result?.message) host.append(el("p", result.message, "result-note"));
    if (!isPending || item.status !== pendingStatus) return;
    const form = el("div", undefined, "review-controls");
    const label = el("label", "拒绝原因（选填）");
    const reason = el("textarea"); reason.rows = 2; reason.maxLength = 500;
    reason.placeholder = "说明本次拒绝的原因";
    reason.setAttribute("aria-label", "拒绝原因 " + item.order_id);
    label.append(reason);
    const buttons = el("div", undefined, "toolbar"), controls = [];
    for (const command of ["reject", "approve"]) {
      const button = el("button", command === "approve" ? "批准申请" : "拒绝申请",
        command === "approve" ? "btn primary" : "btn danger-button");
      button.type = "button";
      button.setAttribute("data-action", command);
      button.addEventListener("click", () => runCommand(item, command, reason.value.trim(), controls));
      controls.push(button); buttons.append(button);
    }
    form.append(label, buttons); host.append(form);
  }

  function renderHandoffs(items) {
    const host = clear($("handoffs"));
    if (!items.length) {empty(host, "暂无 Agent 交接", "客户请求人工协助后，可在这里查看模拟交接记录。"); return;}
    const body = table(host, ["交接摘要", "客户", "状态", "交接编号"]);
    for (const item of items) {
      const row = el("tr"), state = el("td");
      state.append(el("span", item.status === "created" ? "已登记" : "状态未确认", "badge neutral"));
      row.append(el("td", item.summary || "—"), el("td", item.owner || "—", "mono"), state,
        el("td", item.handoff_id || "—", "mono meta"));
      body.append(row);
    }
  }

  function renderQueue(items, pending) {
    const host = $(pending ? "approvals" : "history");
    const detail = $(pending ? "approval-detail" : "history-detail");
    const update = id => {
      selected = id;
      renderActions(host, items, update);
      renderDetail(detail, items.find(item => item.action_id === selected), pending);
    };
    update(items.some(item => item.action_id === selected) ? selected : items[0]?.action_id);
  }

  function renderOverview(pending, history, handoffs) {
    const stats = clear($("metrics"));
    stats.append(metric("待审批", pending.length),
      metric("近期已完成", history.filter(item => item.status === "completed").length),
      metric("近期已拒绝", history.filter(item => item.status === "rejected").length),
      metric("近期 Agent 交接", handoffs.length));
    renderActions($("overview-queue"), pending.slice(0, 6), id => selectPage("approvals", id));
  }

  function clearRecords() {
    for (const id of ["metrics", "overview-queue", "approvals", "approval-detail", "history", "history-detail", "handoffs"]) clear($(id));
  }

  async function load() {
    const serial = ++version;
    const credential = reviewer();
    if (credential !== connectedToken) {
      clearRecords();
      documents.clear();
      selected = null;
      connectedToken = credential;
    }
    if (!credential) {
      status("请使用商家启动链接或连接审核员凭据。");
      return;
    }
    const current = page;
    const valid = () => serial === version && credential === reviewer();
    const get = route => request(route, undefined, credential);
    const pending = "/actions?status=awaiting_approval&limit=50";
    const all = "/actions?limit=50";
    const handoffs = "/handoffs?limit=50";
    status("正在读取运营记录…");
    try {
      if (current === "overview") {
        const [queue, recent, records] = await Promise.all([get(pending), get(all), get(handoffs)]);
        if (valid()) renderOverview(queue.items, recent.items, records.items);
      } else if (current === "handoffs") {
        const result = await get(handoffs);
        if (valid()) renderHandoffs(result.items);
      } else {
        const result = await get(current === "approvals" ? pending : all);
        if (valid()) renderQueue(current === "history"
          ? result.items.filter(item => item.status !== pendingStatus) : result.items, current === "approvals");
      }
      if (valid()) status("");
    } catch (error) {
      if (valid()) {
        clearRecords();
        status(error.message, true);
      }
    }
  }

  function selectPage(name, id) {
    page = name; selected = id || null;
    const [title, description] = pages[name];
    $("page-title").textContent = title; $("page-description").textContent = description;
    for (const key of Object.keys(pages)) {
      $("panel-" + key).hidden = key !== name;
      $("tab-" + key).setAttribute("aria-current", key === name ? "page" : "false");
    }
    return load();
  }

  const credentials = root.CartCare.credentials;
  credentials.applyWindowCredentials() || credentials.applyFragmentCredentials();
  for (const name of Object.keys(pages)) $("tab-" + name).addEventListener("click", () => selectPage(name));
  $("view-approvals").addEventListener("click", () => selectPage("approvals"));
  $("refresh-queue").addEventListener("click", load);
  $("reviewer-token").addEventListener("input", () => {
    ++version; documents.clear(); clearRecords(); selected = null;
    status("点击连接后读取该审核员的记录。");
  });
  $("connect-reviewer").addEventListener("click", load);
  root.CartCareConsole = {selectPage, load};
  selectPage("overview");
})(typeof globalThis !== "undefined" ? globalThis : this);
