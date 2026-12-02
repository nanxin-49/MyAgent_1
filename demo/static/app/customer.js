/* CartCare customer demo page: conversation first, evidence alongside.
 * Reads only through the same public APIs the agent uses; no policy decisions here.
 */
(function (root) {
  "use strict";
  const {el, clear, pretty, json} = root.CartCare.dom;
  const {parseSseFrames, progressLine} = root.CartCare.sse;
  const {request, streamChat} = root.CartCare.api;
  const credentials = root.CartCare.credentials;
  const config = root.CartCare.demoConfig;
  let injectedIdentities = null;
  const conversations = [];
  let activeId = null, nextId = 0, sceneList = [], sceneError = "";
  const USER_LABELS = {"customer-1": "演示用户 A", "customer-2": "演示用户 B"};

  const $ = id => document.getElementById(id);

  /** Normalise a chat response plus its trace into what the view needs. */
  function view(chat, traceEnvelope) {
    const trace = traceEnvelope && traceEnvelope.found ? traceEnvelope.trace : null;
    const calls = (trace && trace.tool_calls) || [];
    const citations = chat.retrieval_status === "usable" ? (chat.citations || []).map(c => {
      const hit = calls.flatMap(t => t.retrieval_hits || []).find(h =>
        h.document_id === c.document_id && h.chunk_index === c.chunk_index);
      return {...c, title: (hit && hit.title) || "文档标题未观测"};
    }) : [];
    return {
      request_id: chat.request_id,
      topology: chat.topology,
      agent_type: chat.agent_type,
      tools_used: chat.tools_used || [],
      latency_ms: chat.latency_ms,
      retrieval_status: chat.retrieval_status || "not_requested",
      citations,
      calls,
      trace,
      steps: (trace && trace.steps) || [],
      stop_reason: (trace && trace.stop_reason) || null,
      actions: chat.action_results && chat.action_results.length ? chat.action_results
        : calls.filter(t => t.action_result).map(t => t.action_result),
    };
  }

  const STATUS_TEXT = {
    completed: "已完成（模拟）", awaiting_approval: "等待商家审批",
    rejected: "已拒绝", failed: "失败", pending: "处理中",
  };

  function badge(status) {
    const cls = status === "completed" ? "badge ok"
      : status === "awaiting_approval" || status === "pending" ? "badge warn"
      : "badge err";
    return el("span", STATUS_TEXT[status] || status || "未观测", cls);
  }

  function renderAction(parent, initial, userId, requestId, token) {
    const box = el("div", undefined, "action");
    const head = el("div", undefined, "action-head");
    head.append(el("strong", "状态变更动作"), badge(initial.status));
    box.append(head);
    const summary = el("p", undefined, "meta");
    const policy = initial.action && initial.action.policy_decision;
    summary.textContent = [
      initial.action && initial.action.order_id ? `订单 ${initial.action.order_id}` : null,
      policy ? `策略 ${policy.decision}` : initial.policy_decision ? `策略 ${initial.policy_decision}` : null,
      policy ? policy.reason_code : initial.reason_code,
    ].filter(Boolean).join(" · ") || "未观测到策略判定";
    box.append(summary);
    const message = el("p", initial.message || "", "meta");
    box.append(message);

    const detail = el("details");
    detail.append(el("summary", "查看动作回执"));
    const state = el("pre", pretty(initial), "raw");
    detail.append(state);
    const commands = el("div", undefined, "toolbar");
    const log = el("div");
    box.append(detail, commands, log);
    parent.append(box);
    if (!initial.action_id) return;

    for (const command of ["Refresh", "Resume"]) {
      const button = el("button", {Resume: "恢复处理", Refresh: "查看进展"}[command]);
      button.type = "button";
      button.className = "btn";
      button.setAttribute("data-command", command);
      button.addEventListener("click", async () => {
        if (busy) return;
        setBusy(true);
        try {
          const path = `/actions/${encodeURIComponent(initial.action_id)}`;
          if (!token) throw new Error("此对话缺少客户凭据，请重新通过启动器链接进入。");
          const checkpoint = command === "Resume" && initial.status === "awaiting_approval";
          const outcome = command === "Refresh"
            ? await request(`${path}?user_id=${encodeURIComponent(userId)}`, undefined, token)
            : checkpoint ? await request(`/checkpoints/${encodeURIComponent(requestId)}/resume`, {}, token)
            : await request(`${path}/${command.toLowerCase()}`,
                            {user_id: userId, request_id: requestId}, token);
          const result = checkpoint ? (outcome.action_results || []).find(a => a.action_id === initial.action_id) : outcome;
          if (!result) throw new Error("恢复接口未返回此动作回执，请查看请求详情后再处理。");
          state.textContent = pretty(result);
          message.textContent = result.message || "";
          clear(head).append(el("strong", "状态变更动作"), badge(result.status));
          if (checkpoint && outcome.response) log.append(el("p", outcome.response, "meta"));
          if (checkpoint && outcome.memory_write_status === "failed") log.append(el("p", "业务回执已返回，但恢复结果写入会话失败，请保留回执。", "error"));
          log.append(el("p", `${command}: ${result.status} · ${result.error_code || ""}`, "meta"));
        } catch (error) {
          log.append(el("p", error.message, "error"));
        } finally {
          setBusy(false);
        }
      });
      commands.append(button);
    }
    box.append(el("p", "需要审批时请到商家端审核，再查看进展或恢复处理。执行结果以服务端回执为准。",
                  "meta"));
  }

  function renderCitations(parent, data) {
    const panel = el("div", undefined, "panel citations");
    const head = el("div", undefined, "panel-head");
    head.append(el("h3", "引用来源"),
                el("span", data.retrieval_status,
                   data.retrieval_status === "usable" ? "badge ok" : "badge warn"));
    panel.append(head);
    if (!data.citations.length) {
      panel.append(el("p", "没有可用引用；未检索、低置信度、无答案和降级状态都不作为可靠来源。", "meta"));
    }
    for (const c of data.citations) {
      panel.append(el("p", c.title, "citation-title"),
                   el("p", `citation: ${c.reference}\nsource: ${c.source}\n` +
                           `policy_version: ${c.policy_version || "不适用"}`, "meta"));
    }
    parent.append(panel);
  }

  function renderEvidence(parent, data, traceError) {
    const details = el("details", undefined, "panel evidence");
    const summary = el("summary");
    summary.textContent = `执行证据 · ${data.tools_used.length} 个工具 · ` +
      `${data.steps.length} 步` + (data.stop_reason ? ` · ${data.stop_reason}` : "");
    details.append(summary);

    if (!data.trace) {
      details.append(el("p", traceError || "Trace 未找到（有界内存记录可能已淘汰）。", "error"));
    }
    for (const call of data.calls) {
      json(details, `${call.tool_name} · ${call.risk_level} · ${call.latency_ms} ms`, {
        validated_input: call.validated_input, success: call.success,
        result_success: call.result_success, business_result: call.business_result,
        action_result: call.action_result, helper_result: call.helper_result,
        retrieval_status: call.retrieval_status, citations: call.citations,
        error_code: call.error_code, error_type: call.error_type, error: call.error});
    }
    if (data.trace) {
      json(details, "Memory / Request timing", {
        memory: data.trace.memory || "未观测",
        request_latency_ms: data.trace.request_latency_ms,
        latency_scope: data.trace.latency_scope,
        model_call_count: data.trace.model_call_count,
        model_observation_scope: data.trace.model_observation_scope});
    }
    const raw = el("details", undefined, "raw-block");
    raw.append(el("summary", "原始 API / Trace JSON"),
               el("pre", pretty({turn: data.rawChat, trace: data.rawEnvelope}), "raw"));
    details.append(raw);
    return details;
  }

  function renderTurn(input, chat, envelope, traceError, options = {}) {
    const data = view(chat, envelope);
    data.rawChat = chat;
    data.rawEnvelope = envelope;

    const card = el("article", undefined, "turn");
    const question = el("div", undefined, "bubble user");
    question.append(el("p", input.message));
    card.append(question);

    const reply = el("div", undefined, "bubble agent");
    const meta = el("p", undefined, "turn-meta");
    meta.textContent = [data.request_id, `${data.topology} / ${data.agent_type}`,
                        `Agent ${data.latency_ms} ms`,
                        data.tools_used.length ? `工具：${data.tools_used.join("、")}` : "未调用工具"]
      .join(" · ");
    reply.append(el("span", "CartCare 客服", "speaker"), el("div", chat.response, "answer"));

    // Render only fields actually returned by a successful Provider tool.
    const states = {pending: "待处理", paid: "已支付", processing: "处理中", shipped: "已发货",
      delivered: "已送达", completed: "已完成", cancelled: "已取消", refund_pending: "退款处理中",
      refunded: "已退款", in_transit: "运输中", preparing: "备货中", exception: "物流异常",
      returned: "已退回", requested: "已申请", approved: "已批准", rejected: "已拒绝", failed: "失败"};
    for (const call of data.calls) {
      const fact = call.business_result;
      if (!call.success || !call.result_success || !fact) continue;
      const panel = el("div", undefined, "business-facts");
      const label = call.tool_name === "get_shipment" ? "物流状态" : call.tool_name === "get_order" ? "订单状态" : "当前状态";
      for (const key of ["order_id", "product_id", "shipment_id", "refund_id"]) {
        if (fact[key] != null) panel.append(el("p", String(fact[key]), "meta"));
      }
      if (fact.status != null) panel.append(el("p", `${label}：${states[fact.status] || fact.status}`));
      if (fact.total_amount != null) panel.append(el("p", `订单金额：${fact.total_amount}`));
      if (fact.amount != null) panel.append(el("p", `退款金额：${fact.amount}`));
      if (fact.available_quantity != null) panel.append(el("p", `可用库存：${fact.available_quantity}`));
      reply.append(panel);
    }

    const grid = el("div", undefined, "turn-grid");
    const left = el("div", undefined, "turn-col");
    const actions = el("div", undefined, "panel");
    const token = options.token || (injectedIdentities && injectedIdentities[input.user_id]) ||
      (input.user_id === $("user-id").value ? customerToken() : "");
    if (data.actions.length) {
      actions.append(el("h3", "处理结果"));
      data.actions.forEach(action => renderAction(actions, action, input.user_id, chat.request_id, token));
      left.append(actions);
    }
    const right = el("div", undefined, "turn-col");
    if (data.citations.length) renderCitations(right, data);
    if (data.actions.length) grid.append(left);
    if (data.citations.length) grid.append(right);
    if (data.actions.length || data.citations.length) reply.append(grid);
    if (chat.handoff && chat.handoff.handoff_created) reply.append(el("p", "已创建人工交接（模拟），以交接回执为准。", "handoff-note"));
    const evidence = renderEvidence(reply, data, traceError);
    evidence.append(meta);
    if (!data.actions.length) evidence.append(el("p", "本次没有观测到状态变更动作；不能从回答文字推定动作成功。", "meta"));
    if (!data.citations.length) renderCitations(evidence, data);
    reply.append(evidence);
    card.append(reply);

    const empty = $("empty-state");
    if (empty) empty.hidden = true;          // first turn retires the placeholder
    if (options.append !== false) $("turns").append(card);
    card.scrollIntoView && card.scrollIntoView({block: "nearest", behavior: "smooth"});
    return card;
  }

  // ── In-page conversations: no browser storage and no client-created identity.
  let busy = false;
  const active = () => conversations.find(c => c.id === activeId);

  function customerToken() {
    return $("customer-token") ? $("customer-token").value.trim() : "";
  }

  function setBusy(value) {
    busy = value;
    document.querySelectorAll("button,input,textarea,select").forEach(node => { node.disabled = value; });
    const session = active();
    $("message").disabled = value || !session;
    $("send-message").disabled = value || !session;
    $("message").readOnly = Boolean(config && config.mode === "scripted");
    document.body.classList.toggle("busy", value);
  }

  function saveDraft() {
    const session = active();
    if (session) session.draft = $("message").value;
  }

  function renderList() {
    const host = clear($("conversation-list"));
    for (const session of conversations) {
      const button = el("button", undefined, "conversation-item" + (session.id === activeId ? " selected" : ""));
      button.type = "button";
      button.setAttribute("data-conversation-id", session.id);
      button.setAttribute("aria-current", session.id === activeId ? "true" : "false");
      button.append(el("span", USER_LABELS[session.userId], "conversation-user"), el("strong", session.title));
      button.disabled = busy;
      button.addEventListener("click", () => switchConversation(session.id));
      host.append(button);
    }
  }

  function renderProgress(session) {
    const panel = clear($("stream-progress"));
    const turn = session && session.turns[session.turns.length - 1];
    panel.hidden = !turn || !turn.frames.length;
    if (panel.hidden) return;
    const frames = turn.frames;
    const brief = turn.pending ? "客服正在处理…" : turn.error ? "本轮处理未完成" : "本轮处理结束";
    panel.append(el("p", brief, "progress-brief"));
    const detail = el("details");
    detail.append(el("summary", "查看执行进度"));
    const list = el("ol", undefined, "progress-list");
    for (const frame of frames) {
      const item = el("li", frame.event === "ui-finish" ? "本轮结束" : progressLine(frame));
      item.dataset.event = frame.event;
      list.append(item);
    }
    detail.append(list); panel.append(detail);
  }

  function renderScenarios() {
    const host = clear($("scenarios")), session = active();
    if (!config) {
      host.append(el("p", "请使用启动器加载匹配的演示场景；当前可手动输入。", "meta"));
      return;
    }
    if (sceneError) {host.append(el("p", sceneError, "error")); return;}
    if (!session) return;
    for (const scene of sceneList.filter(s => s.user_id === session.userId)) {
      const button = el("button", scene.label, "chip");
      button.type = "button"; button.disabled = busy;
      button.setAttribute("data-scenario-id", scene.id || scene.label);
      button.addEventListener("click", () => {
        if (busy || active() !== session) return;
        session.draft = scene.message;
        $("message").value = session.draft;
        session.status = "示例已填入，点击发送。";
        $("status").textContent = session.status;
      });
      host.append(button);
    }
  }

  function displaySession() {
    const session = active();
    clear($("turns"));
    if (session) session.turns.forEach(turn => $("turns").append(turn.node));
    $("empty-state").hidden = Boolean(session && session.turns.length);
    $("start-first").hidden = Boolean(session);
    $("conversation-title").textContent = session ? session.title === "新对话" ? "有什么可以帮你？" : session.title : "开始一段客服对话";
    $("current-user").textContent = session ? USER_LABELS[session.userId] + " · 客服对话" : "在线客服 · 模拟业务";
    $("user-id").value = session ? session.userId : "";
    $("conv-id").value = session ? session.convId || "" : "";
    if (session) $("customer-token").value = session.token;
    $("message").value = session ? session.draft : "";
    $("message").placeholder = !session ? "先新建对话，再选择示例问题" : config && config.mode === "scripted" ? "点击上方示例，再发送消息" : "输入你的问题…";
    $("composer-hint").textContent = !session ? "身份自动匹配，无需填写凭据。" : !session.token ? "未加载客户凭据，请使用启动器链接或在高级调试中填写。" : config && config.mode === "scripted" ? "脚本模式：选择示例发送，无真实模型请求。" : "当前对话身份已固定，可自由输入。";
    $("status").textContent = session ? session.status : "请选择用户开启对话";
    renderList(); renderScenarios(); renderProgress(session); setBusy(busy);
  }

  function createConversation(userId) {
    if (busy) return null;
    if (!Object.prototype.hasOwnProperty.call(USER_LABELS, userId)) return null;
    saveDraft();
    // Only launcher-signed credentials or an explicitly supplied token are used.
    const token = (injectedIdentities && injectedIdentities[userId]) ||
      (active() && active().userId === userId ? active().token : "");
    const session = {id: "local-" + (++nextId), userId, token, convId: null, title: "新对话",
      draft: "", turns: [], status: "已创建对话，选择示例或输入问题。"};
    conversations.push(session); activeId = session.id;
    $("conversation-picker").close(); displaySession();
    return session.id;
  }

  function switchConversation(id) {
    if (busy || !conversations.some(s => s.id === id)) return;
    saveDraft(); activeId = id; displaySession();
  }

  function pendingTurn(input) {
    const node = el("article", undefined, "turn");
    const question = el("div", undefined, "bubble user"); question.append(el("p", input.message));
    const reply = el("div", undefined, "bubble agent"); reply.append(el("p", "客服正在处理…", "meta"));
    node.append(question, reply);
    return {node, reply, input, pending: true, frames: [], error: null, requestId: null};
  }

  async function submitTurn(event) {
    if (event) event.preventDefault();
    if (busy) return;
    const session = active();
    if (!session) {$("status").textContent = "请先新建对话并选择用户。"; return;}
    saveDraft();
    // Read only the active session's matching token; user_id/conv_id debug fields are display-only.
    const token = session.token;
    if (!token) {session.status = "缺少当前客户凭据，请通过启动器链接进入或打开高级调试。"; $("status").textContent = session.status; return;}
    const input = {message: session.draft.trim(), user_id: session.userId, conv_id: session.convId};
    if (!input.message) return;
    const admin = $("admin-token") ? $("admin-token").value.trim() : "";
    const streaming = Boolean($("stream-mode") && $("stream-mode").checked);
    const turn = pendingTurn(input); session.turns.push(turn);
    if (session.title === "新对话") session.title = Array.from(input.message).slice(0, 22).join("");
    session.status = "客服正在处理…"; session.draft = "";
    setBusy(true); displaySession();
    try {
      let chat;
      if (streaming) {
        chat = await streamChat("/chat/stream", input, token, frame => {
          turn.frames.push(frame);
          if (frame.event === "request") {
            turn.requestId = frame.data.request_id;
            if (frame.data.conv_id) session.convId = frame.data.conv_id;
            $("conv-id").value = session.convId || "";
          }
          renderProgress(session);
        });
      } else chat = await request("/chat", input, token);
      session.convId = chat.conv_id;
      let envelope = null, traceError = null;
      if (admin) {
        try {envelope = await request(`/trace/tool/${encodeURIComponent(chat.request_id)}`, undefined, admin);}
        catch (error) {traceError = error.message;}
      } else traceError = "未提供管理员凭据；仍可查看本轮回复、引用与业务回执。";
      turn.node = renderTurn(input, chat, envelope, traceError, {append: false, token});
      turn.frames.push({event: "ui-finish"});
      session.status = "已收到回复";
    } catch (error) {
      turn.error = error.message;
      clear(turn.reply).append(el("p", error.message, "error"), el("p", "未自动重发；已发生的业务动作请先核对回执。", "meta"));
      session.status = error.message;
    } finally {
      turn.pending = false; setBusy(false); displaySession();
      if (turn.node.scrollIntoView) turn.node.scrollIntoView({block: "nearest", behavior: "auto"});
    }
  }

  function applyScenarios(scenarios) {sceneList = scenarios; renderScenarios();}

  function initCredentials() {
    try {
      const injected = credentials.applyWindowCredentials() || credentials.applyFragmentCredentials();
      if (injected) {
        injectedIdentities = injected;
        const select = $("identity"); clear(select);
        const blank = el("option", "选择身份"); blank.value = ""; select.append(blank);
        credentials.fillIdentityOptions(injected);
        // Re-entry with a fresh ticket must not overwrite credentials already bound to conversations.
        const session = active(); if (session) $("customer-token").value = session.token;
      }
      return injected;
    } catch (error) {
      $("credential-source").textContent = "凭据自动填入失败：" + error.message;
      return null;
    }
  }

  function bind() {
    if (typeof addEventListener === "function") addEventListener("hashchange", initCredentials);
    $("chat-form").addEventListener("submit", submitTurn);
    $("message").addEventListener("input", saveDraft);
    $("customer-token").addEventListener("input", () => {
      const session = active();
      if (!busy && session) {session.token = customerToken(); $("composer-hint").textContent = "当前对话凭据已更新；身份仍由服务端验证。";}
    });
    $("identity").addEventListener("change", event => {
      const chosen = event.target.selectedOptions && event.target.selectedOptions[0];
      const name = chosen && chosen.getAttribute("data-identity");
      if (name) createConversation(name);
    });
    const openPicker = () => {if (!busy) $("conversation-picker").showModal();};
    $("new-conversation").addEventListener("click", openPicker);
    $("start-first").addEventListener("click", openPicker);
    $("choose-customer-1").addEventListener("click", () => createConversation("customer-1"));
    $("choose-customer-2").addEventListener("click", () => createConversation("customer-2"));
    $("cancel-conversation").addEventListener("click", () => $("conversation-picker").close());
    displaySession();
    if (!config) return;
    fetch("/demo-assets/scenarios-v2.json")
      .then(r => {if (!r.ok) throw new Error("场景加载失败"); return r.json();})
      .then(manifest => {
        if (!manifest || manifest.version !== config.scenario_version || !Array.isArray(manifest.scenarios)) {
          throw new Error("场景版本不匹配，未加载预设按钮。");
        }
        applyScenarios(manifest.scenarios);
      }).catch(error => {sceneError = error.message; $("status").textContent = sceneError; renderScenarios();});
  }

  root.CartCareDemo = {view, renderTurn, parseSseFrames, progressLine,
    decodeCredentials: credentials.decodeCredentials, applyInjectedCredentials: credentials.applyWindowCredentials,
    submitTurn, applyScenarios, createConversation, switchConversation, activeConversationId: () => activeId};
  initCredentials(); bind();
})(typeof globalThis !== "undefined" ? globalThis : this);
