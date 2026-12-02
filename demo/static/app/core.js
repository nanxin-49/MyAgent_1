/* CartCare demo core: DOM helpers, HTTP/SSE transport, credential injection.
 * Classic script (no bundler, no imports) so the same files can be loaded by the
 * page and concatenated by the Node test harness. No policy or business logic here.
 */
(function (root) {
  "use strict";
  const CartCare = root.CartCare || {};
  const injectedConfig = root.window && root.window.__CARTCARE_DEMO_CONFIG__;
  const config = injectedConfig && ["scripted", "real"].includes(injectedConfig.mode) &&
    injectedConfig.scenario_version === "cartcare-demo-v2" ? injectedConfig : null;

  // ── DOM ──────────────────────────────────────────────────────────────────
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }

  function clear(node) {
    if (!node) return node;
    node.textContent = "";
    return node;
  }

  function pretty(value) {
    return JSON.stringify(value, null, 2);
  }

  function json(parent, title, data) {
    parent.append(el("h4", title), el("pre", pretty(data)));
  }

  // ── SSE ──────────────────────────────────────────────────────────────────
  /** Split complete SSE blocks out of a buffer; the tail stays for the next chunk. */
  function parseSseFrames(buffer) {
    const parts = String(buffer).split("\n\n");
    const rest = parts.pop();
    const frames = [];
    for (const block of parts) {
      let event = null, data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (!event) continue;
      let payload = {};
      try { payload = data ? JSON.parse(data) : {}; } catch { payload = {raw: data}; }
      frames.push({event, data: payload});
    }
    return {frames, rest};
  }

  /** One line per progress frame. Never renders answer text. */
  function progressLine(frame) {
    const d = frame.data || {};
    switch (frame.event) {
      case "request": return `已受理 · ${d.request_id}`;
      case "step": return `第 ${d.step} 步 · ${d.phase === "started" ? "调用模型" : "模型返回"}` +
        (d.latency_ms === null || d.latency_ms === undefined ? "" : ` · ${d.latency_ms} ms`);
      case "tool": return `调用工具 ${d.tool_name} · ${d.risk_level} · ` +
        (d.success ? "成功" : (d.error_code || "失败"));
      case "policy": return `策略判定 ${d.decision} · ${d.status}`;
      case "approval": return `等待人工审批 · ${d.action_id}`;
      case "stop": return `停止原因 ${d.stop_reason}`;
      case "answer": return "回答已生成（已通过一致性检查）";
      default: return frame.event;
    }
  }

  // ── HTTP ─────────────────────────────────────────────────────────────────
  async function request(path, body, token) {
    const headers = {"Content-Type": "application/json"};
    if (token) headers.Authorization = "Bearer " + token;
    const response = await fetch(path, body === undefined ? {headers} : {
      method: "POST", headers, body: pretty(body)});
    const text = await response.text();
    let data;
    try { data = JSON.parse(text); } catch {
      throw new Error(`HTTP ${response.status}: ${text.slice(0, 200)}`);
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}: ${pretty(data.detail || data)}`);
    return data;
  }

  async function streamChat(path, body, token, onFrame) {
    const headers = {"Content-Type": "application/json"};
    if (token) headers.Authorization = "Bearer " + token;
    const response = await fetch(path, {method: "POST", headers, body: pretty(body)});
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "", final = null;
    for (;;) {
      const chunk = await reader.read();
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, {stream: true});
      const parsed = parseSseFrames(buffer);
      buffer = parsed.rest;
      for (const frame of parsed.frames) {
        if (frame.event === "final") final = frame.data;
        else if (frame.event === "error") {
          throw new Error(`${frame.data.error_code}: ${frame.data.message}`);
        } else if (onFrame) onFrame(frame);
      }
    }
    if (!final) throw new Error("流式响应未收到 final 帧");
    return final;
  }

  // ── Credentials ──────────────────────────────────────────────────────────
  function decodeCredentials(value) {
    const normalised = String(value).replace(/-/g, "+").replace(/_/g, "/");
    const padded = normalised + "=".repeat((4 - (normalised.length % 4)) % 4);
    const binary = atob(padded);
    const bytes = Uint8Array.from(binary, character => character.charCodeAt(0));
    return JSON.parse(new TextDecoder().decode(bytes));
  }

  function applyCredentials(creds, noteText) {
    if (!creds) return null;
    const fill = (id, value) => {const node = root.document.getElementById(id); if (node) node.value = value || "";};
    fill("customer-token", creds["customer-1"]);
    fill("reviewer-token", creds.reviewer);
    fill("admin-token", creds.admin);
    const note = root.document.getElementById("credential-source");
    if (note && noteText) note.textContent = noteText;
    const details = root.document.getElementById("manual-credentials");
    if (details) details.open = false;
    return creds;
  }

  /** Preferred path: the server inlined the credentials into this very page. */
  function applyWindowCredentials() {
    const creds = typeof root.window !== "undefined" ? root.window.__CARTCARE_DEMO_CREDENTIALS__ : null;
    if (!creds) return null;
    return applyCredentials(creds, "启动脚本已注入一次性凭据，无需粘贴。");
  }

  /** Fallback: `#demo-creds=<base64url>` in the URL. */
  function applyFragmentCredentials() {
    if (typeof root.location === "undefined" || !root.location.hash) return null;
    const match = /(?:^#|&)demo-creds=([^&]+)/.exec(root.location.hash);
    if (!match) return null;
    let creds = null;
    try { creds = decodeCredentials(match[1]); } catch {
      const note = root.document.getElementById("credential-source");
      if (note) note.textContent = "注入的凭据无法解析，请手动粘贴。";
      return null;
    }
    applyCredentials(creds, "启动脚本已注入一次性凭据，无需粘贴。");
    if (root.history && root.history.replaceState) {
      root.history.replaceState(null, "", root.location.pathname + root.location.search);
    }
    return creds;
  }

  function fillIdentityOptions(creds) {
    const select = root.document.getElementById("identity");
    if (!select || !creds) return;
    for (const [name, token] of Object.entries(creds)) {
      if (!name.startsWith("customer-")) continue;
      const option = el("option", name);
      option.value = token;
      option.setAttribute("data-identity", name);
      select.append(option);
    }
  }

  CartCare.dom = {el, clear, pretty, json};
  CartCare.sse = {parseSseFrames, progressLine};
  CartCare.api = {request, streamChat};
  CartCare.credentials = {
    decodeCredentials, applyCredentials, applyWindowCredentials,
    applyFragmentCredentials, fillIdentityOptions,
  };
  CartCare.demoConfig = config;
  const modeNote = root.document.getElementById("demo-mode");
  if (modeNote && config) modeNote.textContent = config.mode === "scripted"
    ? "脚本模型演示 · 无真实模型请求" : "真实模型模式 · 由用户配置";
  root.CartCare = CartCare;
})(typeof globalThis !== "undefined" ? globalThis : this);
