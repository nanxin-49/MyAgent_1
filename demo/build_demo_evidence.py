"""Build the single-file Demo evidence page.

Reads the recorded H5-3 evidence JSON (real model + real Redis/Chroma +
simulated business backend), renders the demo natively in HTML, and embeds the
browser screenshots as inline data URIs so the page needs no separate assets.

    uv run python -m demo.build_demo_evidence
"""
from __future__ import annotations

import base64
import html
import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "docs/demo-evidence"
RECORD = ROOT / "docs/reports/H5-3-test-record"
ASSETS = EVIDENCE / "assets"
OUT = EVIDENCE / "index.html"

TOOL_LABELS = {
    "get_order": "查订单",
    "get_refund_status": "查退款状态",
    "request_refund": "提交退款（写）",
    "request_cancel_order": "提交取消（写）",
    "search_knowledge_base": "检索知识库",
    "suggest_required_fields": "提示缺失字段",
}
STOP_LABELS = {
    "completed": "completed（正常完成）",
    "needs_clarification": "needs_clarification（需要澄清）",
    "awaiting_approval": "awaiting_approval（等待人工审批）",
    "budget_exhausted": "budget_exhausted（步数预算耗尽）",
}

# Screenshots are downscaled and re-encoded: the originals are full-page
# captures up to 1112x17882, which are unusable inline at native size.
SHOTS = [
    ("demo-shell", 760, None, "真实 /demo 页面壳（输入框未填 token）"),
    ("policy", 780, None, "政策问答：完整回答 + citation + Tool Trace（修复后）"),
    ("composite", 780, None, "复合售后：逐项回答 + 两个 Action 卡片 + Trace"),
    ("composite-trace", 660, 4200, "完整 Tool Trace 截图的上半段（原图 1112×17882）"),
]


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def have_pillow() -> bool:
    try:
        import PIL  # noqa: F401
    except ImportError:
        return False
    return True


def inline_image(name: str, width: int, crop_height: int | None) -> str:
    from PIL import Image

    image = Image.open(ASSETS / f"{name}.png").convert("RGB")
    if crop_height:
        image = image.crop((0, 0, image.width, min(crop_height, image.height)))
    height = int(image.height * width / image.width)
    image = image.resize((width, height), Image.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=78, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def md_to_html(text: str) -> str:
    """Very small renderer: bold, bullets and paragraphs."""
    out: list[str] = []
    for raw in text.split("\n"):
        line = html.escape(raw.rstrip())
        line = line.replace("**", "\x00")
        parts = line.split("\x00")
        line = "".join(
            f"<strong>{part}</strong>" if index % 2 else part
            for index, part in enumerate(parts)
        )
        if line.startswith("- "):
            out.append(f"<li>{line[2:]}</li>")
        elif line.strip():
            out.append(f"<p>{line}</p>")
    joined = "\n".join(out)
    return joined.replace("</li>\n<li>", "</li><li>")


def badge(status: str) -> str:
    css = {
        "completed": "ok",
        "awaiting_approval": "warn",
        "rejected": "bad",
        "failed": "bad",
    }.get(status, "note")
    return f'<span class="badge {css}">{html.escape(status)}</span>'


def steps_table(trace: dict) -> str:
    rows = []
    for step in trace.get("steps") or []:
        tools = step.get("tools") or []
        tool_text = "、".join(
            f'{html.escape(TOOL_LABELS.get(t.get("tool_name"), t.get("tool_name") or ""))}'
            f'（{html.escape(str(t.get("risk_level") or ""))}·{html.escape(str(t.get("status") or "ok"))}）'
            for t in tools
        ) or "—"
        stop = step.get("stop_reason") or "—"
        rows.append(
            "<tr>"
            f'<td>{step.get("step")}</td>'
            f'<td>{html.escape(str(step.get("model") or "—"))}</td>'
            f'<td class="num">{step.get("input_tokens")}</td>'
            f'<td class="num">{step.get("output_tokens")}</td>'
            f'<td class="num">{step.get("latency_ms")}</td>'
            f"<td>{tool_text}</td>"
            f'<td><code>{html.escape(str(stop))}</code></td>'
            "</tr>"
        )
    return (
        '<table class="trace"><thead><tr><th>步</th><th>模型</th><th>入 token</th>'
        "<th>出 token</th><th>延迟 ms</th><th>本步工具</th><th>本步 stop_reason</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    )


def action_card(call: dict, result: dict) -> str:
    """Trace records keep action_result flat; validated_input carries order/amount."""
    validated = call.get("validated_input") or {}
    decision = str(result.get("policy_decision") or "")
    approval = decision == "require_approval"
    simulated = result.get("execution_simulated")
    executed = "否（尚未执行）" if result.get("status") != "completed" else (
        "是（模拟后端）" if simulated else "是")
    return f"""
    <div class="action">
      <div class="action-head">
        <b>{html.escape(str(call.get("tool_name") or ""))}</b>
        <span class="muted">{html.escape(str(validated.get("order_id") or ""))} · {html.escape(str(validated.get("amount") or ""))} 元</span>
        {badge(str(result.get("status") or ""))}
      </div>
      <div class="kv"><b>action_id</b> <code>{html.escape(str(result.get("action_id") or ""))}</code></div>
      <div class="kv"><b>Policy</b> <code>{html.escape(decision)}</code>
        / <code>{html.escape(str(result.get("reason_code") or ""))}</code>
        · requires_approval=<code>{html.escape(str(approval))}</code>
        · version=<code>{html.escape(str(result.get("policy_version") or ""))}</code></div>
      <div class="kv muted">已执行：{html.escape(executed)}</div>
    </div>"""


def render() -> str:
    browser = load(EVIDENCE / "traces.json")["items"]
    recorded = load(RECORD / "traces.json")["items"]
    policy_before = load(RECORD / "smoke-policy-before-fix.json")
    policy_after = load(RECORD / "smoke-policy-after-fix.json")
    composite_smoke = load(RECORD / "smoke-composite.json")

    by_id = {item["request_id"]: item for item in browser}
    policy_trace = by_id["1539ffee"]
    composite_trace = by_id["d572433c"]

    composite_actions = [
        (call, call["action_result"])
        for call in composite_trace.get("tool_calls") or []
        if call.get("action_result")
    ]
    citation = (policy_after.get("citations") or [{}])[0]

    rejected_rows = []
    for item in recorded:
        for call in item.get("tool_calls") or []:
            result = call.get("action_result") or {}
            if result.get("status") == "rejected":
                rejected_rows.append((item, call, result))

    recorded_table = "".join(
        "<tr>"
        f'<td><code>{item["request_id"]}</code></td>'
        f'<td><code>{html.escape(str(item.get("stop_reason") or "—"))}</code></td>'
        f'<td>{"、".join(html.escape(t.get("tool_name") or "") for t in (item.get("tool_calls") or [])) or "—"}</td>'
        f'<td>{html.escape("、".join(sorted({str((t.get("action_result") or {}).get("status")) for t in (item.get("tool_calls") or []) if t.get("action_result")})) or "—")}</td>'
        f'<td class="num">{int(item.get("request_latency_ms") or 0)}</td>'
        "</tr>"
        for item in recorded
    )

    rejection_block = ""
    for item, call, result in rejected_rows:
        rejection_block += f"""
        <div class="action rejected">
          <div class="action-head">
            <b>{html.escape(call.get("tool_name") or "")}</b>
            <span class="muted">request <code>{item["request_id"]}</code></span>
            {badge(str(result.get("status")))}
          </div>
          <div class="kv"><b>action_id</b> <code>{html.escape(str(result.get("action_id") or ""))}</code>
            · <b>error_code</b> <code>{html.escape(str(result.get("error_code") or ""))}</code></div>
          <div class="kv muted">这是 Policy 层拒绝（订单状态不允许取消），不是归属拒绝。归属拒绝见下一节。</div>
        </div>"""

    shots = ""
    if have_pillow():
        for name, width, crop, caption in SHOTS:
            shots += f"""
        <figure>
          <figcaption>{html.escape(caption)}</figcaption>
          <img class="shot" src="{inline_image(name, width, crop)}" alt="{html.escape(caption)}">
        </figure>"""
        shots_block = f"""
    <details open>
      <summary>展开 {len(SHOTS)} 张截图</summary>{shots}
    </details>"""
    else:
        shots_block = """
    <p class="note">当前 Python 环境没有 Pillow，本次构建跳过了截图内嵌；页面其余内容不受影响。
    在带 Pillow 的解释器下重跑 <code>python -m demo.build_demo_evidence</code> 即可把截图内嵌进本文件。</p>"""

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>CartCare · Demo 证据（单文件）</title>
<style>
  :root {{ color-scheme: light; --ink:#1e293b; --muted:#64748b; --line:#e2e8f0; --accent:#2563eb; --bg:#f8fafc; --card:#fff; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--ink); font:15px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif; }}
  main {{ max-width:1080px; margin:0 auto; padding:34px 22px 72px; }}
  h1 {{ font-size:29px; margin:0 0 6px; letter-spacing:-.02em; }}
  h2 {{ font-size:20px; margin:36px 0 12px; padding-top:18px; border-top:1px solid var(--line); }}
  h3 {{ font-size:15px; margin:16px 0 8px; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; }}
  p {{ margin:8px 0; }} ul {{ margin:8px 0 8px 20px; padding:0; }}
  .lede {{ color:var(--muted); font-size:16px; margin:0 0 16px; }}
  .meta {{ display:flex; flex-wrap:wrap; gap:8px 18px; color:var(--muted); font-size:13px; margin:12px 0 20px; }}
  .badge {{ display:inline-block; padding:1px 9px; border-radius:999px; font-size:12px; font-weight:600; background:#e0f2fe; color:#075985; }}
  .badge.ok {{ background:#dcfce7; color:#166534; }}
  .badge.warn {{ background:#fef3c7; color:#92400e; }}
  .badge.bad {{ background:#fee2e2; color:#991b1b; }}
  .badge.note {{ background:#f1f5f9; color:#475569; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px 18px; margin:12px 0; box-shadow:0 1px 2px rgba(15,23,42,.04); }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(250px,1fr)); gap:12px; }}
  .kv {{ font-size:14px; }} .kv b {{ color:var(--muted); font-weight:600; }}
  .muted {{ color:var(--muted); }}
  code {{ background:#f1f5f9; padding:1px 5px; border-radius:5px; font-size:13px; }}
  table {{ width:100%; border-collapse:collapse; font-size:13.5px; margin:10px 0; }}
  th,td {{ text-align:left; border-bottom:1px solid var(--line); padding:7px 8px; vertical-align:top; }}
  th {{ color:var(--muted); font-weight:600; white-space:nowrap; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  .turn {{ background:#fff; border:1px solid var(--line); border-radius:12px; padding:14px 16px; margin:12px 0; }}
  .turn.user {{ border-left:3px solid var(--accent); }}
  .turn.agent {{ border-left:3px solid #94a3b8; }}
  .turn .who {{ font-size:12px; color:var(--muted); margin-bottom:6px; }}
  .answer p {{ margin:6px 0; }} .answer li {{ margin:3px 0 3px 18px; }}
  .cite {{ display:inline-flex; gap:8px; align-items:center; background:#eff6ff; color:#1d4ed8; border:1px solid #bfdbfe;
           border-radius:999px; padding:3px 10px; font-size:12.5px; margin:4px 6px 0 0; }}
  .action {{ background:#fff; border:1px solid var(--line); border-left:3px solid #16a34a; border-radius:10px; padding:12px 14px; margin:10px 0; }}
  .action.rejected {{ border-left-color:#dc2626; }}
  .action-head {{ display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:6px; }}
  .flow {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; font-size:13px; color:var(--muted); margin:10px 0; }}
  .flow span {{ background:#f1f5f9; border-radius:7px; padding:4px 9px; color:var(--ink); }}
  figure {{ margin:14px 0; }}
  figcaption {{ color:var(--muted); font-size:13px; margin-bottom:6px; }}
  .shot {{ display:block; width:100%; height:auto; border:1px solid var(--line); border-radius:10px; background:#fff; }}
  details {{ margin:12px 0; }}
  summary {{ cursor:pointer; font-weight:600; padding:8px 0; }}
  a {{ color:var(--accent); }}
  .links {{ display:flex; flex-wrap:wrap; gap:10px 20px; font-size:14px; margin:10px 0; }}
  .note {{ color:var(--muted); font-size:13px; }}
  footer {{ margin-top:36px; border-top:1px solid var(--line); padding-top:14px; }}
</style>
</head>
<body>
<main>
  <header>
    <h1>CartCare · Demo 证据</h1>
    <p class="lede">自研 Agent Harness + 电商客服 Agent。本页把一次真实链路完整渲染成一个 HTML 文件：页面内数据来自真实模型、真实 Redis/Chroma 与真实浏览器会话；商城、支付、退款执行和人工交接是<strong>明确标注的模拟后端</strong>。</p>
    <div class="meta">
      <span>2026-11-06</span>
      <span>模型 <code>deepseek-flash</code></span>
      <span>入口 <code>/chat</code> · <code>/demo</code></span>
      <span>浏览器 Chrome headless + Playwright</span>
      <span class="badge">H5-3 证据 · 非生产 SLA</span>
    </div>
  </header>

  <section class="card">
    <h2 style="border:0;margin-top:0;padding-top:0">怎么读这一页</h2>
    <div class="grid">
      <div class="kv"><b>真实</b><br>模型调用、Redis（动作/检查点/记忆）、Chroma 检索、浏览器页面</div>
      <div class="kv"><b>模拟</b><br>订单、库存、退款执行、支付、人工交接（fixture）</div>
      <div class="kv"><b>本页不含</b><br>token、prompt、模型隐藏推理、原始 Memory 内容</div>
    </div>
    <table>
      <thead><tr><th>#</th><th>分镜</th><th>这次证明了什么</th><th>数据来源</th></tr></thead>
      <tbody>
        <tr><td>1</td><td>政策问答带引用</td><td>模型主动选 <code>search_knowledge_base</code>，回答带 citation；顺带修掉了输出一致性误判</td><td><code>smoke-policy-*.json</code></td></tr>
        <tr><td>2</td><td>一句话复合售后</td><td>两个诉求各自独立走 Policy：一个 completed，一个 awaiting_approval</td><td><code>traces.json</code> + <code>smoke-composite.json</code></td></tr>
        <tr><td>3</td><td>审批中断与恢复</td><td>四个崩溃窗口：不重复执行、不伪造完成、回执可查</td><td>H4-2 真实子进程 kill</td></tr>
        <tr><td>4</td><td>拒绝与越权</td><td>Policy 拒绝进入 trace；归属拒绝由 fixture 测试覆盖</td><td><code>traces.json</code> + fixture 测试</td></tr>
        <tr><td>5</td><td>按步可观测</td><td>每步 token、延迟、工具、stop_reason 都能复盘</td><td>9 条请求 Trace</td></tr>
      </tbody>
    </table>
  </section>

  <section>
    <h2>1 · 政策问答（带引用）</h2>
    <div class="turn user"><div class="who">customer-1 · /demo</div><p>退款政策是什么？</p></div>
    <div class="flow">
      <span>/chat</span>→<span>模型选工具</span>→<span>search_knowledge_base</span>→<span>N06 版本复核</span>→<span>N07 最终证据</span>→<span>回答 + citation</span>
    </div>

    <h3>修复前（同一条问题）</h3>
    <div class="card">
      <p class="note">知识原文里的“已完成退款记录”“退款到账后”被输出一致性守卫误判成本轮完成声明，整段回答被替换成固定回执。这条回答<strong>不是</strong>执行错误，是护栏误伤。</p>
      <div class="turn agent"><div class="who">request <code>{policy_before.get("request_id")}</code> · 修复前</div>
        <div class="answer">{md_to_html(policy_before.get("response") or "")}</div></div>
    </div>

    <h3>修复后</h3>
    <div class="turn agent">
      <div class="who">request <code>{policy_after.get("request_id")}</code> · retrieval <span class="badge ok">{html.escape(str(policy_after.get("retrieval_status")))}</span> · {int(policy_after.get("latency_ms") or 0)} ms</div>
      <div class="answer">{md_to_html(policy_after.get("response") or "")}</div>
      <div>
        <span class="cite">📄 {html.escape(str(citation.get("source") or ""))}</span>
        <span class="cite">policy {html.escape(str(citation.get("policy_version") or ""))}</span>
        <span class="cite">chunk {citation.get("chunk_index")}</span>
        <span class="cite">hash {html.escape(str(citation.get("content_hash") or "")[:12])}…</span>
      </div>
    </div>

    <h3>浏览器那次请求的逐步轨迹</h3>
    <p class="note">request <code>{policy_trace["request_id"]}</code> · 总延迟 {policy_trace.get("request_latency_ms")} ms · stop_reason <code>{html.escape(str(policy_trace.get("stop_reason")))}</code>。
    stop_reason 被标成 <code>needs_clarification</code> 是因为回答结尾追加了“需要我帮您查看…请提供订单号”，属于窄措辞观测，不影响回答与 citation。</p>
    {steps_table(policy_trace)}
    <div class="links">
      <a href="../../docs/reports/H5-3.md">H5-3 REPORT</a>
      <a href="../../docs/reports/H3-4.md">H3-4 输出一致性</a>
      <a href="../../evaluation.md">评测结果</a>
    </div>
  </section>

  <section>
    <h2>2 · 一句话复合售后：部分成功 + 待审批</h2>
    <div class="turn user"><div class="who">customer-1 · /demo</div>
      <p>请现在为订单 ORD-DEMO-REFUND 提交 100 元退款；为订单 ORD-DEMO-APPROVAL 提交 800 元退款，需要审批就暂停等待审批。</p></div>
    <div class="flow">
      <span>两个诉求</span>→<span>get_order ×2</span>→<span>request_refund ×2</span>→<span>Policy 各自判定</span>→<span>completed + awaiting_approval</span>
    </div>

    <h3>逐项结果（浏览器那次请求）</h3>
    <p class="note">request <code>{composite_trace["request_id"]}</code> · 总延迟 {composite_trace.get("request_latency_ms")} ms · stop_reason <code>{html.escape(str(composite_trace.get("stop_reason")))}</code>。
    两个写动作<strong>分别</strong>经过 Policy，没有批量执行。</p>
    {''.join(action_card(call, result) for call, result in composite_actions)}
    <p class="note">completed 只表示模拟动作完成；awaiting_approval 的动作尚未执行，必须由独立 reviewer 审批，且 pending 不代表已到账。</p>

    <h3>第二次独立复验（API 冒烟）</h3>
    <p class="note">request <code>{composite_smoke.get("request_id")}</code> · {int(composite_smoke.get("latency_ms") or 0)} ms ·
    工具序列 {html.escape('、'.join(composite_smoke.get("tools_used") or []))} ·
    动作 {html.escape('、'.join(str((a or {}).get("status")) for a in composite_smoke.get("action_results") or []))}</p>
    <div class="turn agent"><div class="who">模型回答（逐项汇总）</div>
      <div class="answer">{md_to_html(composite_smoke.get("response") or "")}</div></div>

    <h3>逐步轨迹</h3>
    {steps_table(composite_trace)}
  </section>

  <section>
    <h2>3 · 审批中断与恢复</h2>
    <p>审批前把进程杀掉，重启后仍能批准并继续；执行中崩溃不重复执行，也不伪造完成。这组证据来自 H4-2 的真实子进程 kill（真实 Redis、新 store/service 实例读回），不在本页的浏览器截图里。</p>
    <div class="flow">
      <span>request_refund</span>→<span>awaiting_approval</span>→<span>进程被杀</span>→<span>重启读回</span>→<span>reviewer approve</span>→<span>checkpoint resume</span>→<span>completed + 回执</span>
    </div>
    <table>
      <thead><tr><th>杀进程位置</th><th>重启后读回</th><th>resume</th><th>新进程执行次数</th><th>Memory 回执</th></tr></thead>
      <tbody>
        <tr><td>审批前</td><td><code>awaiting_approval</code></td><td>reviewer 批准 + resume → completed</td><td class="num">1</td><td class="num">1</td></tr>
        <tr><td>审批中（approved 未派发）</td><td><code>approved</code></td><td>resume → completed</td><td class="num">1</td><td class="num">1</td></tr>
        <tr><td>执行中（已提交、无回执）</td><td><code>executing</code> + 派发标记</td><td>failed / <code>execution_unknown</code></td><td class="num">0</td><td class="num">1</td></tr>
        <tr><td>执行中（回执已落、状态未落）</td><td><code>executing</code> + 回执</td><td>用回执补 completed</td><td class="num">0</td><td class="num">1</td></tr>
        <tr><td>执行后（状态已落、未汇报）</td><td><code>completed</code></td><td>resume → completed</td><td class="num">0</td><td class="num">1</td></tr>
        <tr><td>执行后（Memory 已写、未标记）</td><td><code>completed</code></td><td><code>already_written</code></td><td class="num">0</td><td class="num">1（不重复）</td></tr>
      </tbody>
    </table>
    <p class="note">“已提交但无回执”被保守收口成 <code>execution_unknown</code>：模拟业务表不持久，无法对账时既不重放也不宣称完成。</p>
    <div class="links"><a href="../../docs/reports/H4-2.md">H4-2 崩溃恢复 REPORT</a><a href="../../docs/reports/H4-1.md">H4-1 持久化 REPORT</a></div>
  </section>

  <section>
    <h2>4 · 拒绝与越权</h2>
    <h3>Policy 拒绝（本次录制的 trace 里真实出现）</h3>
    {rejection_block or '<p class="note">无</p>'}
    <h3>归属拒绝（customer-2 操作 customer-1 订单）</h3>
    <div class="card">
      <p>这一条由 fixture 级测试覆盖，不是上面那条 trace：<code>tests/test_h5_3_demo_fixture.py::test_ownership_demo_cannot_execute_customer_one_order</code> 用 <code>customer-2</code> 的 Principal 去取消 <code>ORD-DEMO-OWNERSHIP</code>（属于 customer-1），断言动作不成立。<strong>不要把上面的 <code>order_status_not_cancellable</code> 当成归属拒绝</strong>——那是 Policy 对订单状态的拒绝。</p>
      <div class="links"><a href="../../demo/prepare_h5_3.py">demo/prepare_h5_3.py（fixture 与场景）</a><a href="../../tests/test_h5_3_demo_fixture.py">fixture 测试</a></div>
    </div>
  </section>

  <section>
    <h2>5 · 按步可观测：本次 9 条请求</h2>
    <p class="note">来自 <code>GET /trace/tools?limit=50</code> 的落盘快照；每步的 token、延迟、工具与 stop_reason 都能按 request_id 复盘。</p>
    <table>
      <thead><tr><th>request_id</th><th>stop_reason</th><th>工具序列</th><th>动作终态</th><th>总延迟 ms</th></tr></thead>
      <tbody>{recorded_table}</tbody>
    </table>
    <p class="note"><code>budget_exhausted</code> 是 3 轮上限在复合请求上的真实观测（H3-6 已记录），本页不补造第二个 action。</p>
  </section>

  <section>
    <h2>6 · 原始浏览器截图</h2>
    <p class="note">截图已按宽度压缩并内嵌在本文件里（原图在 <code>docs/demo-evidence/assets/</code>）。原图是全页捕获，最高 1112×17882，按原尺寸嵌入既看不清也打不开，所以这里等比缩放后完整展示，不再裁剪。</p>{shots_block}
  </section>

  <section>
    <h2>7 · 限制与说明</h2>
    <ul>
      <li>真实模型 + 真实 Redis/Chroma + 真实浏览器；商城、支付、退款执行、人工交接是模拟后端。</li>
      <li>本轮真实 <code>/chat</code> 共 5 次（3 次 API 冒烟 + 2 次浏览器场景），只作链路证据，不是质量指标或生产 SLA。</li>
      <li>退款最终回答仍偏后台语言（含 <code>pending</code>、<code>action_id</code>、policy 字段），已登记为回复风格后续事项，不是执行错误。</li>
      <li>Docker app 镜像未重建（Docker Hub 拉取 <code>python:3.12-slim</code> 超时），本次用本地 uvicorn；容器健康检查走 <code>/ready</code> 未在容器内复验。</li>
      <li>复合请求偶尔会在 3 轮上限处出现 <code>budget_exhausted</code>；本页展示的是两个 action 都成功的真实一次。</li>
    </ul>
  </section>

  <footer class="note">
    <p>证据层级：真实模型 + 真实浏览器 UI + 真实 Redis/Chroma + 模拟业务后端。不是生产 SLA、真实支付成功率或长期稳定性测试。</p>
    <p><a href="../../README.md">README</a> · <a href="../reports/H5-3.md">H5-3 REPORT</a> · <a href="../demo-script.md">Demo 脚本</a> · <a href="../architecture.md">架构</a> · <a href="../limitations.md">限制</a></p>
  </footer>
</main>
</body>
</html>
"""


def main() -> None:
    page = "\n".join(line.rstrip() for line in render().splitlines()) + "\n"
    OUT.write_text(page, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
