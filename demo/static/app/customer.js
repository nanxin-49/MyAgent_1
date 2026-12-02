/* Customer workspace. A conversation owns its credentials, draft, messages and receipts. */
(function (root) {
  "use strict";
  const {el, clear} = root.CartCare.dom;
  const {actionBadge, actionLabel} = root.CartCare.business;
  const {request, streamChat} = root.CartCare.api;
  const credentials = root.CartCare.credentials;
  const config = root.CartCare.demoConfig;
  const $ = id => document.getElementById(id);
  const users = {"customer-1": "演示用户 A", "customer-2": "演示用户 B"};
  const groups = [
    ["订单与物流", ["order", "logistics"]],
    ["商品与政策", ["inventory", "policy"]],
    ["退款与审批", ["refund_allow", "refund_approval", "refund_deny"]],
    ["订单取消与权益", ["cancel", "ownership"]],
    ["人工协助与复合售后", ["handoff", "composite"]],
  ];
  const conversations = [];
  let identities = {}, activeId = null, nextId = 0, scenes = [], sceneError = "", busy = false;
  const active = () => conversations.find(item => item.id === activeId);
  const terminal = new Set(["completed", "rejected", "failed"]);
  const needsReview = new Set(["awaiting_approval", "approved", "executing"]);

  function setBusy(value) {
    busy = value;
    for (const id of ["new-conversation", "start-first", "identity", "customer-token", "stream-mode"]) {
      $(id).disabled = value;
    }
    $("message").disabled = value || !active();
    updateSendButton();
    $("open-scenarios").disabled = value || !active();
    $("message").readOnly = Boolean(config && config.mode === "scripted");
    document.body.classList.toggle("busy", value);
  }

  function saveDraft() {
    const session = active();
    if (session) session.draft = $("message").value;
  }

  function updateSendButton() {
    $("send-message").disabled = busy || !active() || !$("message").value.trim();
  }

  function renderList(session) {
    const host = clear($("conversation-list"));
    if (!conversations.length) host.append(el("p", "暂无对话", "meta rail-empty"));
    for (const item of [...conversations].reverse()) {
      const button = el("button", undefined, "conversation-item" + (item === session ? " selected" : ""));
      button.type = "button";
      button.setAttribute("data-conversation-id", item.id);
      button.setAttribute("aria-current", String(item === session));
      button.append(el("strong", item.title), el("span", users[item.userId], "conversation-user"));
      button.disabled = busy;
      button.addEventListener("click", () => switchConversation(item.id));
      host.append(button);
    }
  }

  function renderScenarios(session) {
    const host = clear($("scenarios"));
    if (!session) return;
    if (!config || sceneError || !scenes.length) {
      host.append(el("p", sceneError || (!config ? "请通过启动器打开匹配的演示场景。" : "场景加载中…"), "meta"));
      return;
    }
    for (const [label, ids] of groups) {
      const matching = scenes.filter(scene => ids.includes(scene.id) && scene.user_id === session.userId);
      if (!matching.length) continue;
      const section = el("section", undefined, "scenario-group");
      section.append(el("h3", label));
      for (const scene of matching) {
        const button = el("button", scene.label, "scenario-option");
        button.type = "button";
        button.setAttribute("data-scenario-id", scene.id);
        button.addEventListener("click", () => {
          if (busy || active() !== session) return;
          session.draft = scene.message;
          $("message").value = scene.message;
          updateSendButton();
          $("scenario-picker").close();
          status(session, "示例已填入");
          $("message").focus?.();
        });
        section.append(button);
      }
      host.append(section);
    }
    if (!host.children.length) host.append(el("p", "当前身份没有可用的演示场景。", "meta"));
  }

  function status(session, value) {
    session.status = value;
    if (session === active()) $("status").textContent = value;
  }

  function renderProgress(session) {
    const panel = clear($("stream-progress"));
    const turn = session && session.turns.at(-1);
    panel.hidden = !turn?.pending;
    if (!panel.hidden) {
      panel.append(el("span", undefined, "working-indicator"), el("p", turn.progress));
    }
  }

  function businessLookup(frame) {
    const data = frame.data || {};
    const name = data.tool_name;
    const kind = {get_order: "订单查询", get_shipment: "物流查询", get_refund_status: "退款查询"}[name];
    if (!kind || !data.success || !data.result_summary?.result_success) return null;
    const params = data.parameter_summary || {};
    const identifier = params.order_id || params.tracking_number || params.refund_id;
    return typeof identifier === "string" ? {kind, identifier} : null;
  }

  function saveReceipt(session, receipt, turn) {
    if (!receipt?.action_id) return;
    const previous = session.actions.get(receipt.action_id);
    const oldStatus = previous?.receipt.status;
    const oldTime = previous?.receipt.action?.updated_at;
    const newTime = receipt.action?.updated_at;
    if ((oldTime && newTime && newTime < oldTime) ||
        (terminal.has(oldStatus) && oldStatus !== receipt.status)) return;
    if (previous) previous.receipt = receipt;
    else session.actions.set(receipt.action_id, {
      receipt, initialStatus: receipt.status, requestId: turn.requestId, turn,
    });
  }

  async function updateAction(session, record, resume, feedback) {
    if (busy) return;
    const receipt = record.receipt;
    if (!session.token) {feedback.textContent = "缺少当前客户凭据。"; return;}
    setBusy(true);
    renderList(active());
    feedback.textContent = resume ? "正在恢复…" : "正在核对回执…";
    try {
      if (resume) {
        const result = await request("/checkpoints/" + encodeURIComponent(record.requestId) + "/resume", {}, session.token);
        if (result.request_id !== record.requestId || (session.convId && result.conv_id !== session.convId)) {
          throw new Error("恢复响应与当前会话不匹配。");
        }
        for (const item of result.action_results || []) {
          if (session.actions.get(item.action_id)?.requestId === record.requestId) saveReceipt(session, item, record.turn);
        }
        record.turn.recoveryStatus = result.status;
        const memoryStatus = result.memory_write_status;
        record.turn.recoveryWarning = memoryStatus === "failed" || memoryStatus === "not_available"
          ? "业务回执已返回，会话记录尚未写入。" : "";
        record.turn.restored = Boolean(result.already_resumed ||
          ["completed", "already_written", "already_resumed"].includes(memoryStatus));
        status(session, "已核对恢复结果");
      } else {
        const result = await request("/actions/" + encodeURIComponent(receipt.action_id), undefined, session.token);
        if (result.action_id !== receipt.action_id) throw new Error("服务端回执与当前申请不匹配。");
        saveReceipt(session, result, record.turn);
        status(session, "业务状态已更新");
      }
      record.turn.error = "";
    } catch (error) {
      record.turn.error = error.message;
    } finally {
      setBusy(false);
      if (session === active()) displaySession();
    }
  }

  function renderAction(session, record) {
    const {receipt, turn, initialStatus} = record;
    const action = receipt.action || {};
    const box = el("section", undefined, "action-card");
    const head = el("div", undefined, "action-head");
    head.append(el("strong", actionLabel(action.action_type)), actionBadge(receipt.status));
    box.append(head);
    const description = [action.order_id, action.amount == null ? null : "¥" + action.amount].filter(Boolean);
    if (description.length) box.append(el("p", description.join(" · "), "meta"));
    const reason = action.rejection_reason;
    if (receipt.message) box.append(el("p", receipt.message, "action-message"));
    if (reason && !(receipt.message || "").includes(reason)) box.append(el("p", "拒绝原因：" + reason, "action-message"));
    if (receipt.status === "completed") box.append(el("p", "已完成模拟业务处理", "meta"));
    if (receipt.status === "awaiting_approval") box.append(el("p", "商家审核后，可在这里恢复处理。", "meta"));
    const controls = el("div", undefined, "toolbar");
    const feedback = el("p", "", "meta");
    const check = el("button", "查看进展", "btn");
    check.type = "button"; check.disabled = busy;
    check.setAttribute("data-command", "Refresh");
    check.addEventListener("click", () => updateAction(session, record, false, feedback));
    controls.append(check);
    if (record.requestId && !turn.restored && (needsReview.has(initialStatus) || needsReview.has(receipt.status))) {
      const resume = el("button", "恢复处理", "btn emphasis");
      resume.type = "button"; resume.disabled = busy;
      resume.setAttribute("data-command", "Resume");
      resume.addEventListener("click", () => updateAction(session, record, true, feedback));
      controls.append(resume);
    }
    box.append(controls, feedback);
    return box;
  }

  function renderTurn(session, turn) {
    const card = el("article", undefined, "turn");
    const question = el("div", undefined, "bubble user");
    question.append(el("p", turn.input.message));
    card.append(question);
    if (turn.pending) return card;
    const reply = el("div", undefined, "bubble agent");
    reply.append(el("span", "CartCare 客服", "speaker"));
    if (turn.error && !turn.chat) reply.append(el("p", turn.error, "error"));
    if (turn.chat) {
      const records = [...session.actions.values()].filter(item => item.turn === turn);
      if (records.some(item => item.receipt.status !== item.initialStatus)) {
        reply.append(el("span", "当时回复 · 当前状态见下方回执", "meta snapshot-label"));
      }
      reply.append(el("div", turn.chat.response, "answer"));
      for (const record of records) reply.append(renderAction(session, record));
      if (turn.recoveryStatus) {
        const recovery = el("section", undefined, "recovery-note");
        recovery.append(el("strong", "恢复处理结果"), el("p", turn.restored && !turn.recoveryWarning
          ? "审核结果已同步到原对话。"
          : turn.recoveryStatus === "awaiting_approval" ? "仍在等待商家审核。" : "业务状态见上方回执。"));
        if (turn.recoveryWarning) recovery.append(el("p", turn.recoveryWarning, "error"));
        reply.append(recovery);
      }
      if (turn.error) reply.append(el("p", turn.error, "error"));
    }
    card.append(reply);
    return card;
  }

  function renderContext(session) {
    const host = clear($("business-context"));
    if (!session) {
      host.append(el("span", "▤", "context-symbol"), el("h3", "没有关联业务"),
        el("p", "对话中的订单、物流查询和售后回执会显示在这里。", "meta"));
      return;
    }
    const actionRecords = [...session.actions.values()].reverse();
    const recent = [...session.turns].reverse();
    const lookups = [];
    for (const turn of recent) {
      for (const lookup of turn.lookups) {
        if (!lookups.some(item => item.kind === lookup.kind)) lookups.push(lookup);
      }
    }
    const handoff = recent.find(turn => turn.chat?.handoff?.handoff_created)?.chat.handoff;
    const sources = recent.find(turn => turn.chat?.retrieval_status === "usable" && turn.chat.citations?.length)?.chat.citations;
    if (!actionRecords.length && !lookups.length && !handoff && !sources) {
      host.append(el("span", "▤", "context-symbol"), el("h3", "没有关联业务"),
        el("p", "发起业务查询或售后申请后，可在此查看相关信息。", "meta"));
      return;
    }
    if (actionRecords.length) {
      host.append(el("h3", "售后回执", "rail-label"));
      for (const {receipt} of actionRecords) {
        const row = el("div", undefined, "context-row");
        row.append(el("strong", actionLabel(receipt.action?.action_type)), actionBadge(receipt.status));
        if (receipt.action?.order_id) row.append(el("p", receipt.action.order_id, "meta mono"));
        host.append(row);
      }
    }
    for (const lookup of lookups) {
      const item = el("div", undefined, "context-row");
      item.append(el("strong", lookup.kind), el("p", lookup.identifier, "mono"), el("p", "查询已返回", "meta"));
      host.append(item);
    }
    if (handoff?.handoff_created) {
      const item = el("div", undefined, "context-row");
      item.append(el("strong", "人工交接已登记"), el("p", handoff.handoff_id, "meta mono"));
      host.append(item);
    }
    if (sources) {
      const citations = el("details", undefined, "context-row");
      citations.append(el("summary", "参考来源"));
      for (const cite of sources) citations.append(el("p", cite.reference, "meta mono"));
      host.append(citations);
    }
  }

  function displaySession(scroll = false) {
    const session = active();
    const scroller = $("chat-scroll");
    const scrollTop = scroller.scrollTop;
    const turns = clear($("turns"));
    if (session) for (const turn of session.turns) turns.append(renderTurn(session, turn));
    $("empty-state").hidden = Boolean(session?.turns.length);
    $("start-first").hidden = Boolean(session);
    $("conversation-title").textContent = session?.title === "新对话" || !session ? "CartCare 智能客服" : session.title;
    $("current-user").textContent = session ? users[session.userId] : "在线客服";
    $("identity").value = session?.userId || "";
    $("user-id").value = session?.userId || "";
    $("conv-id").value = session?.convId || "";
    $("customer-token").value = session?.token || "";
    $("message").value = session?.draft || "";
    $("message").placeholder = !session ? "先选择身份，再开始对话"
      : config?.mode === "scripted" ? "从演示场景选择一条消息…" : "输入你的问题…";
    $("status").textContent = session?.status || "请选择身份开始";
    $("composer-hint").textContent = session && !session.token
      ? "请通过启动器链接或连接设置加载当前身份。" : "商城、退款及人工交接均为模拟业务。";
    renderList(session); renderContext(session); renderProgress(session); setBusy(busy);
    if (scroll) scrollToEnd();
    else scroller.scrollTop = scrollTop;
  }

  function scrollToEnd() {
    $("stream-progress").hidden
      ? $("turns").lastElementChild?.scrollIntoView({block: "end"})
      : $("stream-progress").scrollIntoView?.({block: "end"});
  }

  function createConversation(userId) {
    if (busy || !Object.hasOwn(users, userId)) return null;
    saveDraft();
    const previous = active();
    const session = {
      id: "local-" + (++nextId), userId, token: identities[userId] || (previous?.userId === userId ? previous.token : ""),
      convId: null, title: "新对话", draft: "", turns: [], actions: new Map(), status: "可以开始提问",
    };
    conversations.push(session);
    activeId = session.id;
    if ($("conversation-picker").open) $("conversation-picker").close();
    displaySession();
    return session.id;
  }

  function switchConversation(id) {
    if (busy || !conversations.some(session => session.id === id)) return;
    saveDraft();
    activeId = id;
    displaySession(true);
  }

  async function submitTurn(event) {
    event?.preventDefault();
    const session = active();
    if (busy || !session) return;
    saveDraft();
    if (!session.token) {status(session, "缺少当前客户凭据"); return;}
    const input = {message: session.draft.trim(), user_id: session.userId, conv_id: session.convId};
    if (!input.message) return;
    const turn = {input, pending: true, progress: "已收到消息，正在处理", requestId: null, lookups: []};
    session.turns.push(turn);
    session.draft = "";
    if (session.title === "新对话") session.title = Array.from(input.message).slice(0, 24).join("");
    status(session, "正在处理");
    setBusy(true);
    displaySession(true);
    try {
      const chat = $("stream-mode").checked ? await streamChat("/chat/stream", input, session.token, frame => {
        if (frame.event === "request") {
          turn.requestId = frame.data.request_id;
          session.convId = frame.data.conv_id || session.convId;
          $("conv-id").value = session.convId || "";
        }
        if (frame.event === "tool") {
          const lookup = businessLookup(frame);
          if (lookup) turn.lookups.push(lookup);
          turn.progress = "正在核对业务信息";
        }
        if (frame.event === "approval") turn.progress = "正在登记待审核申请";
        if (frame.event === "answer") turn.progress = "正在确认回复";
        renderProgress(session);
      }) : await request("/chat", input, session.token);
      session.convId = chat.conv_id;
      turn.requestId = chat.request_id;
      turn.chat = chat;
      for (const receipt of chat.action_results || []) saveReceipt(session, receipt, turn);
      status(session, "已收到回复");
    } catch (error) {
      turn.error = error.message;
      status(session, "本轮未完成");
    } finally {
      turn.pending = false;
      setBusy(false);
      displaySession(true);
    }
  }

  function initCredentials(fromHash = false) {
    const injected = fromHash ? credentials.applyFragmentCredentials()
      : credentials.applyWindowCredentials() || credentials.applyFragmentCredentials();
    if (!injected) return;
    identities = injected;
    const select = clear($("identity"));
    const blank = el("option", "选择演示身份"); blank.value = ""; select.append(blank);
    credentials.fillIdentityOptions(injected);
    if (active()) {
      select.value = active().userId;
      $("customer-token").value = active().token;
    }
  }

  function bind() {
    if (typeof addEventListener === "function") addEventListener("hashchange", () => initCredentials(true));
    $("chat-form").addEventListener("submit", submitTurn);
    $("message").addEventListener("input", () => {saveDraft(); updateSendButton();});
    $("customer-token").addEventListener("input", () => {
      if (!busy && active()) active().token = $("customer-token").value.trim();
    });
    $("identity").addEventListener("change", event => {
      if (busy) return;
      const user = event.target.value;
      if (!Object.hasOwn(users, user)) return;
      const latest = [...conversations].reverse().find(item => item.userId === user);
      if (latest) switchConversation(latest.id);
      else createConversation(user);
    });
    for (const id of ["new-conversation", "start-first"]) {
      $(id).addEventListener("click", () => {if (!busy) $("conversation-picker").showModal();});
    }
    $("choose-customer-1").addEventListener("click", () => createConversation("customer-1"));
    $("choose-customer-2").addEventListener("click", () => createConversation("customer-2"));
    $("cancel-conversation").addEventListener("click", () => $("conversation-picker").close());
    $("open-scenarios").addEventListener("click", () => {
      if (!busy && active()) {renderScenarios(active()); $("scenario-picker").showModal();}
    });
    $("close-scenarios").addEventListener("click", () => $("scenario-picker").close());
    displaySession();
    if (!config) return;
    fetch("/demo-assets/scenarios-v2.json").then(response => {
      if (!response.ok) throw new Error("场景加载失败");
      return response.json();
    }).then(manifest => {
      if (manifest.version !== config.scenario_version || !Array.isArray(manifest.scenarios)) {
        throw new Error("场景版本与本次演示不一致。");
      }
      scenes = manifest.scenarios;
      if ($("scenario-picker").open) renderScenarios(active());
    }).catch(error => {
      sceneError = error.message;
      if ($("scenario-picker").open) renderScenarios(active());
    });
  }

  root.CartCareDemo = {submitTurn, createConversation, switchConversation,
    activeConversationId: () => activeId, businessLookup};
  initCredentials();
  bind();
})(typeof globalThis !== "undefined" ? globalThis : this);
