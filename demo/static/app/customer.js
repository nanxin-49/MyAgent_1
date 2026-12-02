/* CartCare customer demo page: conversation first, evidence alongside.
 * Reads only through the same public APIs the agent uses; no policy decisions here.
 */
(function (root) {
  "use strict";
  const {el, clear, pretty, json} = root.CartCare.dom;
  const {parseSseFrames, progressLine} = root.CartCare.sse;
  const {request, streamChat} = root.CartCare.api;
  const credentials = root.CartCare.credentials;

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
      actions: calls.filter(t => t.action_result).map(t => t.action_result),
    };
  }

  const STATUS_TEXT = {
    completed: "已完成（模拟）", awaiting_approval: "等待审批",
    rejected: "已拒绝", failed: "失败", pending: "处理中",
  };

  function badge(status) {
    const cls = status === "completed" ? "badge ok"
      : status === "awaiting_approval" || status === "pending" ? "badge warn"
      : "badge err";
    return el("span", STATUS_TEXT[status] || status || "未观测", cls);
  }

  function renderAction(parent, initial, userId, requestId) {
    const box = el("div", undefined, "action");
    const head = el("div", undefined, "action-head");
    head.append(el("strong", "状态变更动作"), badge(initial.status));
    box.append(head);
    const summary = el("p", undefined, "meta");
    summary.textContent = [
      initial.action_id ? `编号 ${initial.action_id}` : null,
      initial.policy_decision ? `策略 ${initial.policy_decision}` : null,
      initial.reason_code || null,
    ].filter(Boolean).join(" · ") || "未观测到策略判定";
    box.append(summary);

    const state = el("pre", pretty(initial), "raw");
    const commands = el("div", undefined, "toolbar");
    const log = el("div");
    box.append(state, commands, log);
    parent.append(box);
    if (!initial.action_id) return;

    for (const command of ["Approve", "Reject", "Resume", "Refresh"]) {
      const button = el("button", {Approve: "批准", Reject: "拒绝", Resume: "恢复", Refresh: "刷新"}[command]);
      button.type = "button";
      button.className = "btn";
      button.setAttribute("data-command", command);
      button.addEventListener("click", async () => {
        if (busy) return;
        setBusy(true);
        try {
          const path = `/actions/${encodeURIComponent(initial.action_id)}`;
          const reviewer = $("reviewer-token") ? $("reviewer-token").value.trim() : "";
          const customer = $("customer-token") ? $("customer-token").value.trim() : "";
          const token = command === "Approve" ? reviewer : customer;
          const result = command === "Refresh"
            ? await request(`${path}?user_id=${encodeURIComponent(userId)}`, undefined, token)
            : await request(`${path}/${command.toLowerCase()}`,
                            {user_id: userId, request_id: requestId}, token);
          state.textContent = pretty(result);
          log.append(el("p", `${command}: ${result.status} · ${result.error_code || ""}`, "meta"));
        } catch (error) {
          log.append(el("p", error.message, "error"));
        } finally {
          setBusy(false);
        }
      });
      commands.append(button);
    }
    box.append(el("p", "按钮只调用既有 API；批准可能直接完成执行。上方显示的是本次请求的原始快照。",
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

  function renderTurn(input, chat, envelope, traceError) {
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
    reply.append(meta, el("div", chat.response, "answer"));

    const grid = el("div", undefined, "turn-grid");
    const left = el("div", undefined, "turn-col");
    const actions = el("div", undefined, "panel");
    actions.append(el("h3", "动作与审批"));
    if (!data.actions.length) {
      actions.append(el("p", "本次没有观测到状态变更动作；不能从回答文字推定动作成功。", "meta"));
    }
    data.actions.forEach(action => renderAction(actions, action, input.user_id, chat.request_id));
    left.append(actions);
    const right = el("div", undefined, "turn-col");
    renderCitations(right, data);
    grid.append(left, right);
    reply.append(grid, renderEvidence(reply, data, traceError));
    card.append(reply);

    const empty = $("empty-state");
    if (empty) empty.hidden = true;          // first turn retires the placeholder
    $("turns").append(card);
    card.scrollIntoView && card.scrollIntoView({block: "nearest", behavior: "smooth"});
    return card;
  }

  // ── Page wiring ───────────────────────────────────────────────────────────
  let busy = false;
  function setBusy(value) {
    busy = value;
    document.querySelectorAll("button,input,textarea,select").forEach(node => {
      if (node.id === "stream-mode") return;      // keep the toggle usable
      node.disabled = value;
    });
    document.body.classList.toggle("busy", value);
  }

  function customerToken() {
    const node = $("customer-token");
    return node ? node.value.trim() : "";
  }

  function showProgress(panel) {
    if (!panel) return () => {};
    panel.hidden = false;
    clear(panel);
    panel.append(el("h4", "实时进度"));
    const list = el("ol", undefined, "progress-list");
    panel.append(list);
    return frame => {
      const item = el("li", progressLine(frame));
      item.dataset.event = frame.event;
      list.append(item);
    };
  }

  async function submitTurn(event) {
    if (event) event.preventDefault();
    if (busy) return;
    const input = {
      message: $("message").value.trim(),
      user_id: $("user-id").value.trim(),
      conv_id: $("conv-id").value.trim() || null,
    };
    if (!input.message || !input.user_id) {
      $("status").textContent = "请先填写用户输入和 user_id";
      return;
    }
    const streaming = Boolean($("stream-mode") && $("stream-mode").checked);
    const progress = $("stream-progress");
    setBusy(true);
    $("status").textContent = streaming ? "流式处理中…" : "处理中…";
    if (progress) {clear(progress); progress.hidden = !streaming;}

    try {
      let chat;
      if (streaming) {
        const onFrame = showProgress(progress);
        chat = await streamChat("/chat/stream", input, customerToken(), onFrame);
        if (progress) progress.append(el("p", "本轮结束", "meta"));
      } else {
        chat = await request("/chat", input, customerToken());
      }
      $("conv-id").value = chat.conv_id;
      let envelope = null, traceError = null;
      const admin = $("admin-token") ? $("admin-token").value.trim() : "";
      try {
        envelope = await request(`/trace/tool/${encodeURIComponent(chat.request_id)}`,
                                 undefined, admin);
      } catch (error) {
        traceError = error.message;
      }
      renderTurn(input, chat, envelope, traceError);
      $("message").value = "";
      $("status").textContent = "已收到响应";
    } catch (error) {
      $("status").textContent = error.message;
    } finally {
      setBusy(false);
    }
  }

  function applyScenarios(scenarios) {
    const host = $("scenarios");
    if (!host) return;
    clear(host);
    for (const scenario of scenarios) {
      const button = el("button", scenario.label, "chip");
      button.type = "button";
      button.addEventListener("click", () => {
        $("message").value = scenario.message;
        $("user-id").value = scenario.user_id;
        $("conv-id").value = "";
        $("status").textContent = "已填入场景，发送后以真实结果为准";
      });
      host.append(button);
    }
  }

  function initCredentials() {
    try {
      const injected = credentials.applyWindowCredentials() ||
                       credentials.applyFragmentCredentials();
      credentials.fillIdentityOptions(injected);
      return injected;
    } catch (error) {
      const note = $("credential-source");
      if (note) note.textContent = "凭据自动填入失败，请手动粘贴：" + error.message;
      return null;
    }
  }

  function bind() {
    // Fragment fallback: a tab already on /demo would otherwise never re-read the hash.
    if (typeof addEventListener === "function") addEventListener("hashchange", initCredentials);

    const form = $("chat-form");
    if (form) form.addEventListener("submit", submitTurn);

    const identity = $("identity");
    if (identity) identity.addEventListener("change", event => {
      const select = event.target;
      const chosen = select.selectedOptions && select.selectedOptions[0];
      const name = chosen && chosen.getAttribute && chosen.getAttribute("data-identity");
      if (!name) return;
      $("user-id").value = name;
      $("customer-token").value = select.value;
      $("conv-id").value = "";
      $("status").textContent = `已切换身份 ${name}`;
    });

    const fresh = $("new-conversation");
    if (fresh) fresh.addEventListener("click", () => {
      $("conv-id").value = "";
      $("status").textContent = "下一条消息将新建会话";
    });

    const user = $("user-id");
    if (user) user.addEventListener("change", () => { $("conv-id").value = ""; });

    fetch("/demo-assets/scenarios.json")
      .then(r => {if (!r.ok) throw new Error("场景加载失败"); return r.json();})
      .then(applyScenarios)
      .catch(error => { $("status").textContent = error.message; });
  }

  root.CartCareDemo = {
    view, renderTurn, parseSseFrames, progressLine,
    decodeCredentials: credentials.decodeCredentials,
    applyInjectedCredentials: credentials.applyWindowCredentials,
    submitTurn, applyScenarios,
  };

  initCredentials();
  bind();
})(typeof globalThis !== "undefined" ? globalThis : this);
