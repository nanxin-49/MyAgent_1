"""
CartCare 智能客服系统 — FastAPI 入口

启动时打印 CartCare 启动标识。
所有核心组件在 lifespan 中初始化，通过环境变量配置。
"""
import asyncio
import hmac
import html
import json
import logging
import os
import pathlib
import sys
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional


_ROOT = str(pathlib.Path(__file__).parent.parent.resolve())
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response, UploadFile, File, Depends
from core.auth import Principal, get_principal, require_admin, require_reviewer, customer_identity
from core.checkpoint import ActionCheckpoint, CheckpointService, reconcile_checkpoint
from core.checkpoint_resume import CheckpointResumer
from core.env import compat_env
from core.intent_labels import IntentLabelStore, label_turn, record_intent_label
from core.stream_events import EVENT_VERSION, STOP, EventSink, emit as emit_event
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               RedirectResponse, StreamingResponse)
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from actions import ActionResult
from actions.models import ActionStatus
from core.handoff import HandoffResult

load_dotenv()

logging.basicConfig(
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO")),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

BANNER = """========================================
 CartCare
 E-commerce Support Agent
========================================
"""

# ── 全局组件（lifespan 中初始化）─────────────────────────────────────────────
_orchestrator = None
_memory       = None
_tool_manager = None
_monitor      = None
_evaluator    = None
_skill_manager = None
_action_service = None
_checkpoint_service = None
_action_store = None
_checkpoint_store = None
_intent_label_store = None  # H6-2: analytics-only labels, never used for decisions

# Demo launcher hand-off (set by scripts/start_demo.py through CARTCARE_DEMO_LAUNCH).
# Disabled unless the launcher supplies a one-time ticket.


def _demo_launch() -> Optional[Dict[str, Any]]:
    """Parsed launcher payload, or None when the server was not started by it."""
    raw = os.getenv("CARTCARE_DEMO_LAUNCH", "")
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        return None
    ticket = payload.get("ticket")
    tokens = payload.get("tokens")
    if not isinstance(ticket, str) or len(ticket) < 32 or not isinstance(tokens, dict):
        return None
    required = {"customer-1", "customer-2", "reviewer", "admin"}
    if not required <= set(tokens) or not all(isinstance(v, str) and v for v in tokens.values()):
        return None
    return {"ticket": ticket, "tokens": tokens}


def _anthropic_cfg() -> Dict[str, Any]:
    key = os.getenv("ANTHROPIC_API_KEY", "")
    if not key:
        raise RuntimeError("未设置 ANTHROPIC_API_KEY")
    cfg: Dict[str, Any] = {
        "api_key":  key,
        "model":    os.getenv("ANTHROPIC_MODEL", "claude-3-5-sonnet-20241022").strip(),
    }
    base_url = os.getenv("ANTHROPIC_BASE_URL", "").strip()
    if base_url:
        cfg["base_url"] = base_url
    return cfg


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _orchestrator, _memory, _tool_manager, _monitor, _evaluator, _skill_manager, _action_service
    global _checkpoint_service, _action_store, _checkpoint_store, _intent_label_store

    print(BANNER, flush=True)

    from agents.support_agent import SupportRuntime
    from agents.tools import build_shared_rag_tools
    from agents.tools import build_action_tools, build_business_tools
    from actions import (ActionService, InMemoryBusinessActionBackend,
                         RedisActionStore, RedisCheckpointStore)
    from core.checkpoint import CheckpointService
    from core.intent_recognizer import IntentRecognizer
    from evaluation.evaluator import EndToEndEvaluator
    from evaluation.runtime import EvaluationRuntimeFactory, EVALUATION_PRINCIPAL
    from mcp.knowledge_base import KnowledgeBase
    from mcp.tool_manager import MCPToolManager, Tool
    from core.tool_contract import RetryPolicy
    from memory.conversation_memory import MemoryManager
    from monitor.performance_monitor import PerformanceMonitor
    from core.skill_loader import SkillManager
    from providers.mock_backend import InMemoryBusinessBackend

    cfg = _anthropic_cfg()
    logger.info(f"模型: {cfg['model']}  base_url: {cfg.get('base_url', '(官方)')}")

    # 可选意图诊断，仅用于显式请求的评测，不参与 /chat dispatch。
    recognizer = IntentRecognizer(
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
    )

    # Skills：启动时从目录加载业务能力说明，并在 Agent 调用 LLM 时动态注入。
    skills_dir = compat_env("CARTCARE_SKILLS_DIR", "ECHOMIND_SKILLS_DIR",
                            str(pathlib.Path(_ROOT) / "skills"))
    _skill_manager = SkillManager(
        root_dir=skills_dir,
        max_prompt_chars=int(compat_env(
            "CARTCARE_SKILLS_MAX_PROMPT_CHARS", "ECHOMIND_SKILLS_MAX_PROMPT_CHARS", "5000")),
    )
    _skill_manager.load()

    # 单客服 Agent runtime
    _orchestrator = SupportRuntime(
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
        skill_manager=_skill_manager,
    )

    # 记忆管理器（Redis 工作记忆 + ChromaDB 情景记忆/用户画像）
    _memory = MemoryManager(
        redis_url=os.getenv("REDIS_URL", "redis://redis:6379/0"),
        chroma_host=os.getenv("CHROMA_HOST", "chromadb"),
        chroma_port=int(os.getenv("CHROMA_PORT", "8000")),
        chroma_path=os.getenv("CHROMA_PERSIST_DIRECTORY", "/app/data/chroma"),
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
    )

    # MCP 工具管理器 + RAG 知识库（基于 ChromaDB 的真实检索）
    _tool_manager = MCPToolManager(
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
    )
    kb = KnowledgeBase(
        chroma_host=os.getenv("CHROMA_HOST", "chromadb"),
        chroma_port=int(os.getenv("CHROMA_PORT", "8000")),
        chroma_path=os.getenv("CHROMA_PERSIST_DIRECTORY", "/app/data/chroma"),
    )
    logger.info(f"知识库已加载: {await kb.doc_count_async()} 个文档片段")

    def knowledge_fallback(params: Dict[str, Any], context: Optional[Dict[str, Any]], error: str):
        query = params.get("query", "")
        return [{
            "title": "知识库降级结果",
            "content": f"知识库暂时不可用，未能完成对“{query}”的语义检索。请稍后重试，或转人工客服确认。",
            "score": 0.0,
            "fallback": True,
            "error": error,
        }]

    knowledge_tool = Tool(
        name="knowledge_search",
        description="搜索知识库（基于 ChromaDB 向量检索）",
        handler=kb.search_handler,
        schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1},
                "top_k": {"type": "integer"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        cache_ttl=300.0,
        supports_rerank=True,
        fallback=knowledge_fallback,
        retry_policy=RetryPolicy(max_attempts=2),
    )
    _tool_manager.register(knowledge_tool)
    from core.model_observation import ObservedClient
    _tool_manager._client = ObservedClient(_tool_manager._client, "rag_rewrite_or_rerank")

    business_fixture = os.getenv(
        "CARTCARE_BUSINESS_FIXTURE",
        str(pathlib.Path(_ROOT) / "providers" / "fixtures" / "business_provider_data.json"),
    )
    with open(business_fixture, "r", encoding="utf-8") as handle:
        business_data = json.load(handle)
    business_backend = InMemoryBusinessBackend(business_data)
    action_backend = InMemoryBusinessActionBackend(business_backend.state)
    redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
    _action_store = RedisActionStore(
        redis_url,
        prefix=os.getenv("CARTCARE_ACTION_PREFIX", "cartcare:actions"),
    )
    _action_service = ActionService(
        business_backend=business_backend,
        action_backend=action_backend,
        store=_action_store,
    )
    _checkpoint_store = RedisCheckpointStore(
        redis_url,
        prefix=os.getenv("CARTCARE_CHECKPOINT_PREFIX", "cartcare:checkpoints"),
    )
    _checkpoint_service = CheckpointService(_checkpoint_store)
    # H6-2: analytics labels share the Memory Redis client; disabled with CARTCARE_INTENT_LABELS=0.
    if os.getenv("CARTCARE_INTENT_LABELS", "1") != "0" and getattr(_memory, "_redis", None) is not None:
        _intent_label_store = IntentLabelStore(
            _memory._redis,
            key=os.getenv("CARTCARE_INTENT_LABEL_KEY", "cartcare:intent_labels"),
        )
    business_tools = build_business_tools(business_backend)
    business_tools.update(build_action_tools(_action_service))
    logger.info(
        "业务工具已加载（测试/演示 backend）: %s",
        ", ".join(sorted(business_tools)),
    )

    if _orchestrator is not None:
        shared_tools = build_shared_rag_tools(_tool_manager)
        shared_tools.update(business_tools)
        _orchestrator.set_shared_tools(shared_tools)

    # 性能监控（可选启动 Prometheus）
    prom_port = int(os.getenv("PROMETHEUS_PORT", "0")) or None
    _monitor = PerformanceMonitor(
        orchestrator=_orchestrator,
        tool_manager=_tool_manager,
        interval_s=float(os.getenv("MONITOR_INTERVAL", "10")),
        webhook_url=os.getenv("ALERT_WEBHOOK_URL") or None,
        prometheus_port=prom_port,
    )
    await _monitor.start()

    # 评测器
    _evaluator = EndToEndEvaluator(
        orchestrator=None,
        recognizer=recognizer,
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
        baseline_path=os.getenv("EVAL_BASELINE_PATH", "/app/data/eval/baseline.json"),
        runtime_factory=EvaluationRuntimeFactory(
            fixture_data=business_data, cfg=cfg, knowledge_tool=knowledge_tool,
            skills_dir=skills_dir,
            max_prompt_chars=int(compat_env(
                "CARTCARE_SKILLS_MAX_PROMPT_CHARS", "ECHOMIND_SKILLS_MAX_PROMPT_CHARS", "5000")),
        ),
        evaluation_principal=EVALUATION_PRINCIPAL,
    )

    logger.info("CartCare 已就绪")
    yield

    await _monitor.stop()
    if _memory is not None:
        await _memory.close()
    if _action_store is not None:
        _action_store.close()
    if _checkpoint_store is not None:
        _checkpoint_store.close()
    if _orchestrator is not None:
        await _orchestrator.close()
    logger.info("CartCare 已关闭")


# ── FastAPI ───────────────────────────────────────────────────────────────────
app = FastAPI(
    title="CartCare E-commerce Support Agent",
    version="2.0.0",
    lifespan=lifespan,
    docs_url="/docs",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_DEMO = pathlib.Path(_ROOT) / "demo" / "static"
app.mount("/demo-assets", StaticFiles(directory=_DEMO), name="demo-assets")


def _demo_page(filename: str, ticket: Optional[str]):
    """Serve a demo page, inlining credentials when the launcher's ticket matches.

    The fragment and cookies both proved unreliable in at least one browser setup
    (fragments dropped by the opener, cookies not persisted), while a query string
    always arrives. So the ticket travels in ``?t=`` and the tokens are written into
    the HTML body of that one response — no browser state required.
    """
    path = _DEMO / filename
    launch = _demo_launch()
    if launch is None or not ticket or not hmac.compare_digest(ticket, launch["ticket"]):
        return FileResponse(path)
    page = path.read_text(encoding="utf-8")
    # ``</`` inside a JSON string would close the script element early.
    payload = json.dumps(launch["tokens"], ensure_ascii=False).replace("</", "<\\/")
    script = ("<script>window.__CARTCARE_DEMO_CREDENTIALS__ = "
              f"{payload};</script>\n</head>")
    return HTMLResponse(page.replace("</head>", script, 1),
                        headers={"Cache-Control": "no-store"})


@app.get("/demo", include_in_schema=False)
async def demo_ui(t: Optional[str] = None):
    """Customer side of the demo."""
    return _demo_page("index.html", t)


@app.get("/console", include_in_schema=False)
async def console_ui(t: Optional[str] = None):
    """Merchant side: approval queue, traces and knowledge status.

    Read/write goes through the existing APIs only — this page never implements
    policy and never executes an action itself.
    """
    return _demo_page("console.html", t)


# ── 请求/响应模型 ─────────────────────────────────────────────────────────────
class ChatRequest(BaseModel):
    message:     str
    user_id:     Optional[str] = None
    conv_id:     Optional[str] = None
    handoff_key: Optional[str] = Field(default=None, min_length=1, max_length=128)


class ToolCallRequest(BaseModel):
    """H6-1 bridge: identity comes from the server Principal, never from the body."""

    model_config = ConfigDict(extra="forbid")

    tool: str = Field(min_length=1, max_length=64)
    args: Dict[str, Any] = Field(default_factory=dict)


# Tools the external MCP gateway may call. Helpers and internal probes stay unexposed.
MCP_BRIDGE_TOOLS = frozenset({
    "get_product", "get_order", "get_shipment", "check_inventory", "get_refund_status",
    "search_knowledge_base",
    "request_refund", "request_cancel_order", "request_handoff",
})


class ChatResponse(BaseModel):
    conv_id:     str
    request_id:  str = ""
    response:    str
    topology: str = "single"
    intent: Optional[str] = None
    intent_group: Optional[str] = None
    agent_type:  str
    agent_types: List[str] = Field(default_factory=list)
    primary_agent: Optional[str] = Field(default=None, deprecated=True)
    supporting_agents: Optional[List[str]] = Field(default=None, deprecated=True)
    tools_used: List[str] = Field(default_factory=list)
    routing_reason: Optional[str] = Field(default=None, deprecated=True)
    routing_confidence: Optional[float] = Field(default=None, deprecated=True)
    escalated:   bool
    latency_ms:  float
    knowledge_used: bool = False
    retrieval_status: Optional[str] = None
    citations: List[Dict[str, Any]] = Field(default_factory=list)
    entities: Dict[str, List[str]] = Field(default_factory=dict)
    intent_confidence: Optional[float] = None
    intent_source_scores: Optional[Dict[str, float]] = None
    model_call_count: int = 0
    model_observation_scope: str = "support + RAG SDK calls; excludes Memory/profile"
    action_results: List[ActionResult] = Field(default_factory=list)
    memory_write_status: str = "completed"
    warning_codes: List[str] = Field(default_factory=list)
    handoff: HandoffResult = Field(default_factory=HandoffResult)


def _observed_action_results(tool_traces: List[Dict[str, Any]], user_id: str,
                             principal: Principal) -> List[ActionResult]:
    """Reconfirm request-local tool receipts through the existing owned read gate."""
    if _action_service is None:
        return []
    receipts = {}
    for call in tool_traces:
        observed = call.get("action_result") or {}
        action_id = observed.get("action_id")
        if call.get("risk_level") != "dangerous" or not action_id:
            continue
        if observed.get("status") == "completed" and not (
            call.get("success") and call.get("result_success")
        ):
            continue
        receipt = _action_service.get(action_id, user_id=user_id, principal=principal)
        if receipt.action is None or receipt.status.value != observed.get("status"):
            continue
        receipts[action_id] = receipt.model_copy(deep=True,
            update={"reused": bool(observed.get("reused"))})
    return list(receipts.values())


def collect_rag_evidence(tool_traces: List[Dict[str, Any]]) -> tuple[Optional[str], List[Dict[str, Any]]]:
    """Expose only usable retrieval citations; trace retrieval is not claim verification."""
    rag_traces = [trace for trace in tool_traces if trace.get("tool_name") == "search_knowledge_base"]
    citations = list({citation["reference"]: citation
                      for trace in rag_traces if trace.get("retrieval_status") == "usable"
                      for citation in trace.get("citations", []) if citation.get("reference")}.values())
    return ("usable" if citations else rag_traces[-1].get("retrieval_status") if rag_traces else None), citations


def render_rag_citations(response: str, citations: List[Dict[str, Any]]) -> str:
    """Make validated retrieval references visible without citing degraded text."""
    references = [item["reference"] for item in citations if item.get("reference")]
    missing = [reference for reference in references if reference not in response]
    return response + ("\n\n知识库引用：" + "；".join(missing) if missing else "")


class ActionCommandRequest(BaseModel):
    user_id: Optional[str] = None
    request_id: Optional[str] = None


class ToolTraceResponse(BaseModel):
    request_id: str
    found: bool
    trace: Dict[str, Any] = Field(default_factory=dict)


class RecentToolTracesResponse(BaseModel):
    items: List[Dict[str, Any]] = Field(default_factory=list)


class CheckpointResumeResponse(BaseModel):
    request_id: str
    conv_id: str
    status: str
    response: str
    action_results: List[ActionResult] = Field(default_factory=list)
    memory_write_status: str = "not_attempted"
    already_resumed: bool = False


# ── 路由 ──────────────────────────────────────────────────────────────────────
@app.get("/health")
async def health():
    """Liveness only; dependency readiness is exposed by /ready."""
    if _orchestrator is None:
        raise HTTPException(503, "服务未就绪")
    return {"status": "ok", "agents": _orchestrator.get_stats()}


@app.get("/ready")
async def ready():
    """Readiness for Redis and Chroma without calling the model."""
    checks = {"orchestrator": _orchestrator is not None,
              "redis": False, "chroma": False}
    probe = getattr(_memory, "readiness", None)
    if callable(probe):
        try:
            dependencies = await probe()
        except Exception:
            dependencies = {}
        if isinstance(dependencies, dict):
            checks["redis"] = bool(dependencies.get("redis"))
            checks["chroma"] = bool(dependencies.get("chroma"))
    ready_now = all(checks.values())
    body = {"status": "ready" if ready_now else "not_ready", "checks": checks}
    return body if ready_now else JSONResponse(status_code=503, content=body)


@app.get("/skills", tags=["Skills"], dependencies=[Depends(require_admin)])
async def skills_summary():
    """查看当前已加载的 Skills，便于确认热加载结果和排查解析错误。"""
    if _skill_manager is None:
        raise HTTPException(503, "Skills 未初始化")
    return _skill_manager.summary()


@app.post("/skills/reload", tags=["Skills"], dependencies=[Depends(require_admin)])
async def reload_skills():
    """运行时重新扫描 Skill 目录，不需要重启服务。"""
    if _skill_manager is None:
        raise HTTPException(503, "Skills 未初始化")
    _skill_manager.reload()
    if _orchestrator is not None:
        _orchestrator.set_skill_manager(_skill_manager)
    return _skill_manager.summary()


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, principal: Principal = Depends(get_principal)):
    """
    主对话接口。完整流程：
      记忆读取 → SingleSupportAgent / Tool Contract → 记忆写入
    """
    return await _handle_chat(req, principal)


async def _handle_chat(req: ChatRequest, principal: Principal, *,
                       conv_id: Optional[str] = None,
                       request_id: Optional[str] = None,
                       on_event: Optional[EventSink] = None) -> ChatResponse:
    """Shared turn pipeline for ``/chat`` and ``/chat/stream``.

    ``on_event`` only receives progress events from the tool loop (H6-4); the
    answer text is produced here, after every post-processing step, so both
    endpoints return and stream exactly the same turn.
    """
    user_id = customer_identity(principal, req.user_id)
    if _orchestrator is None or _memory is None:
        raise HTTPException(503, "服务未就绪")

    request_start = time.monotonic()

    from agents.agent_orchestrator import Request as OrcReq
    from memory.conversation_memory import MsgRole

    conv_id = conv_id or req.conv_id or str(uuid.uuid4())

    # 1. 读取记忆上下文
    from redis.exceptions import RedisError
    try:
        mem_ctx = await _memory.get_context(user_id, conv_id, query=req.message)
    except RedisError as exc:
        raise HTTPException(status_code=503, detail={"error_code": "memory_unavailable",
            "message": "会话记忆暂不可用"}) from exc
    read_ms = (time.monotonic() - request_start) * 1000

    # 2. 构建客服请求；历史直接提供给 Agent。
    history = [
        {"role": m.role.value, "content": m.content}
        for m in mem_ctx.recent_messages[-5:]
    ] if mem_ctx.recent_messages else None

    full_context = mem_ctx.to_prompt_text()

    orch_req = OrcReq(
        message=req.message,
        user_id=user_id,
        principal=principal,
        conv_id=conv_id,
        context=full_context,
        history=history,
        handoff_key=req.handoff_key,
        on_event=on_event,
    )
    if request_id is not None:
        orch_req.request_id = request_id

    # 3. 执行
    result = await _orchestrator.run(orch_req)
    action_results = _observed_action_results(result.tool_traces, user_id, principal)
    confirmed_completed = any(
        receipt.success and receipt.status.value == "completed" and receipt.action.execution_result
        for receipt in action_results
    )
    confirmed_completed = confirmed_completed or result.handoff.handoff_created
    warning_codes = []
    if _checkpoint_service is not None:
        try:
            _checkpoint_service.record_result(result, conv_id=conv_id, user_id=user_id)
        except Exception:
            logger.warning("checkpoint_write_failed request_id=%s", result.request_id)
            warning_codes.append("checkpoint_write_failed")

    # Extend the existing bounded trace with counts, never raw memory or prompts.
    trace = _orchestrator.get_tool_trace(result.request_id)
    memory_observation = {
        "read_status": "completed", "read_latency_ms": round(read_ms, 1),
        "recent_message_count": len(mem_ctx.recent_messages),
        "relevant_history_count": len(getattr(mem_ctx, "relevant_history", [])),
        "profile_field_count": len(getattr(mem_ctx, "user_profile", {})),
        "summary_present": bool(getattr(mem_ctx, "summary", "")),
        "write_status": "started", "profile_update_status": "not_scheduled",
        "messages_written": 0,
    }
    if trace is not None:
        trace["memory"] = memory_observation

    # 4. 写入记忆
    write_start = time.monotonic()
    write_role = "user"
    try:
        await _memory.add_message(user_id, conv_id, MsgRole.USER, req.message)
        memory_observation["messages_written"] = 1
        write_role = "assistant"
        await _memory.add_message(user_id, conv_id, MsgRole.ASSISTANT, result.response)
        memory_observation["messages_written"] = 2
        memory_observation["write_status"] = "completed"
    except Exception:
        memory_observation["write_status"] = "failed"
        memory_observation["write_failed_role"] = write_role
        memory_observation["error_code"] = "memory_write_failed"
        # Do not log exception text/traceback, prompts, or business payloads.
        logger.warning("memory_write_failed request_id=%s role=%s confirmed_completed=%s",
                       result.request_id, write_role, bool(confirmed_completed))
        if not confirmed_completed:
            raise
        warning_codes.append("memory_write_failed")
    finally:
        memory_observation["write_latency_ms"] = round((time.monotonic() - write_start) * 1000, 1)
        if trace is not None:
            trace["request_latency_ms"] = round((time.monotonic() - request_start) * 1000, 1)
            trace["latency_scope"] = "latency_ms: Agent runtime; request_latency_ms: Memory read + Agent + Memory write, before serialization; excludes background profile"

    # 5. 异步更新用户画像（不阻塞响应）
    if memory_observation["write_status"] == "completed":
        asyncio.create_task(_memory.update_profile(user_id, conv_id, req.message))
        memory_observation["profile_update_status"] = "scheduled_unobserved"

    retrieval_status, citations = collect_rag_evidence(result.tool_traces)

    # Structured stop reason for the streaming client; ChatResponse has no such
    # field, and inferring it from the answer text would be guesswork.
    await emit_event(on_event, STOP, {"stop_reason": result.stop_reason})

    # 6. 异步记录离线意图标签（H6-2）。标签不参与路由、工具、Policy 或回复；
    #    写失败只记日志，不影响已生成的响应。
    if _intent_label_store is not None:
        scope_trace = (trace or {}).get("scope_guard") or {}
        asyncio.create_task(record_intent_label(_intent_label_store, label_turn(
            message=req.message,
            response=result.response,
            tools_used=result.tools_used,
            handoff_created=bool(getattr(result.handoff, "handoff_created", False)),
            scope_categories=scope_trace.get("categories") or (),
            request_id=result.request_id,
        )))
        if trace is not None:
            trace["intent_label_status"] = "scheduled_unobserved"

    return ChatResponse(
        conv_id=conv_id,
        request_id=result.request_id,
        response=render_rag_citations(result.response, citations),
        topology="single",
        agent_type="support",
        agent_types=["support"],
        tools_used=result.tools_used,
        model_call_count=len(result.model_calls),
        escalated=result.escalated,
        latency_ms=round(result.latency_ms, 1),
        knowledge_used=bool(citations),
        retrieval_status=retrieval_status,
        citations=citations,
        action_results=action_results,
        memory_write_status=memory_observation["write_status"],
        warning_codes=warning_codes,
        handoff=result.handoff,
    )


# ── 流式进度（H6-4）───────────────────────────────────────────────────────────
# 进度事件在发生时推送；答案文本在全部后处理（输出一致性、提示词拦截、引用渲染）
# 之后整段推送，因此流式路径永远不会先让用户看到随后被撤回的动作宣称。

_stream_tasks: set = set()


def _sse_frame(event: str, payload: Dict[str, Any], seq: int) -> str:
    body = json.dumps(payload, ensure_ascii=False, default=str)
    return f"id: {seq}\nevent: {event}\ndata: {body}\n\n"


async def _sse_frames(queue: "asyncio.Queue", task: "asyncio.Task",
                      request_id: str, conv_id: str):
    """Forward queued progress events until the turn finishes.

    Closing this generator (client disconnect) must not cancel ``task``:
    memory writes, checkpoints and action receipts still have to complete.
    """
    seq = 0
    try:
        # Inside the try: a client that disconnects before reading anything must hit
        # the same keep-alive path as one that disconnects mid-stream.
        seq += 1
        yield _sse_frame("request", {"request_id": request_id, "conv_id": conv_id,
                                     "topology": "single", "event_version": EVENT_VERSION}, seq)
        while True:
            getter = asyncio.ensure_future(queue.get())
            try:
                await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
                item = getter.result() if getter.done() and not getter.cancelled() else None
            finally:
                # Cancellation of this generator must not orphan a pending queue read:
                # it would hold the queue (and its buffered payloads) until shutdown.
                if not getter.done():
                    getter.cancel()
            if item is None:
                while not queue.empty():
                    event, payload = queue.get_nowait()
                    seq += 1
                    yield _sse_frame(event, payload, seq)
                break
            event, payload = item
            seq += 1
            yield _sse_frame(event, payload, seq)
    finally:
        if not task.done():
            _stream_tasks.add(task)


@app.post("/chat/stream", tags=["Chat"])
async def chat_stream(req: ChatRequest, principal: Principal = Depends(get_principal)):
    """一次对话的 SSE 进度流。

    事件：request → step/tool/policy/approval… → stop → answer → final（失败为 error）。
    ``answer`` 与 ``/chat`` 的 ``response`` 完全相同，且只推送一次；``stop`` 携带
    轮级停止原因，因为 ``ChatResponse`` 没有该字段。
    """
    if _orchestrator is None or _memory is None:
        raise HTTPException(503, "服务未就绪")
    # Fail as a normal HTTP status, not as a 200 stream with an error frame: an SSE
    # client that ignores frames would otherwise read an auth failure as success.
    customer_identity(principal, req.user_id)

    request_id = uuid.uuid4().hex[:8]
    conv_id = req.conv_id or str(uuid.uuid4())
    queue: asyncio.Queue = asyncio.Queue(maxsize=512)

    async def emit(event: str, payload: Dict[str, Any]) -> None:
        try:
            queue.put_nowait((event, payload))
        except asyncio.QueueFull:
            # A slow or disconnected client must not block the turn.
            logger.warning("stream_event_dropped request_id=%s event=%s", request_id, event)

    async def pipeline() -> None:
        try:
            chat_response = await _handle_chat(req, principal, conv_id=conv_id,
                                               request_id=request_id, on_event=emit)
        except HTTPException as exc:
            detail = exc.detail
            code = detail.get("error_code", "http_error") if isinstance(detail, dict) else "http_error"
            message = detail.get("message", detail) if isinstance(detail, dict) else detail
            await emit("error", {"error_code": code, "message": str(message),
                                 "retryable": False})
            return
        except Exception as exc:  # noqa: BLE001 - report a typed frame, leak nothing
            logger.warning("chat_stream_failed request_id=%s error_type=%s",
                           request_id, type(exc).__name__)
            await emit("error", {"error_code": "internal_error",
                                 "message": "处理您的请求时出现问题，请稍后重试。",
                                 "retryable": False})
            return
        await emit("answer", {"text": chat_response.response})
        # JSON mode, not python mode: python-mode leaves datetime/Decimal objects that
        # json.dumps(default=str) renders as "2026-10-02 00:00:00+00:00", which is not
        # what /chat returns and not parseable by a strict ISO client.
        await emit("final", chat_response.model_dump(mode="json"))

    task = asyncio.create_task(pipeline())
    _stream_tasks.add(task)
    task.add_done_callback(_stream_tasks.discard)
    return StreamingResponse(
        _sse_frames(queue, task, request_id, conv_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/internal/tool-call", tags=["MCP"])
async def internal_tool_call(body: ToolCallRequest, principal: Principal = Depends(require_admin)):
    """Narrow bridge for the external MCP gateway (H6-1).

    Identity is the server-verified Principal; the request body cannot name a customer.
    Tools execute through the same contract, Policy and ActionService as the Agent path,
    so write tools still pause for approval and never execute here.
    """
    if _orchestrator is None:
        raise HTTPException(503, "服务未就绪")
    if principal.customer_id is None:
        raise HTTPException(403, {"error_code": "customer_identity_required",
                                  "message": "MCP 桥接需要客户身份"})
    if body.tool not in MCP_BRIDGE_TOOLS:
        raise HTTPException(403, {"error_code": "tool_not_exposed",
                                  "message": "该工具未通过 MCP 桥接开放"})
    tools = _orchestrator.make_agent().get_tools()
    spec = tools.get(body.tool)
    if spec is None:
        raise HTTPException(404, {"error_code": "tool_not_found", "message": "工具不存在"})

    from agents.agent_orchestrator import Request as OrcRequest
    from core.tool_contract import execute_tool

    request = OrcRequest(request_id=f"mcp-{uuid.uuid4().hex[:12]}",
                         message="", user_id=principal.customer_id,
                         conv_id=f"mcp-{uuid.uuid4().hex[:8]}", principal=principal)
    execution = await execute_tool(spec, body.args, lambda: spec.handler(request, body.args))
    return {
        "tool": body.tool,
        "risk_level": spec.risk_level.value,
        "success": execution.success,
        "error_code": execution.error_code,
        "retryable": execution.retryable,
        "suggested_action": execution.suggested_action,
        "result": execution.agent_payload(),
    }


# ── 运营只读队列（H7-1）────────────────────────────────────────────────────────
# 审批队列与交接队列。两者都只返回摘要：足够审批和跳转，不暴露执行载荷。

def _require_operator(principal: Principal = Depends(get_principal)) -> Principal:
    if not ({"admin", "reviewer"} & principal.roles):
        raise HTTPException(403, "需要审核或管理权限")
    return principal


def _action_summary(action) -> Dict[str, Any]:
    decision = action.policy_decision
    return {
        "action_id": action.action_id,
        "action_type": action.action_type.value,
        "status": action.status.value,
        "user_id": action.user_id,
        "order_id": action.order_id,
        "amount": None if action.amount is None else str(action.amount),
        "policy_decision": decision.decision.value if hasattr(decision.decision, "value")
                           else str(decision.decision),
        "reason_code": decision.reason_code,
        "policy_version": action.policy_version,
        "request_id": action.request_id,
        "created_at": action.created_at.isoformat(),
        "updated_at": action.updated_at.isoformat(),
        "reviewed_by": action.reviewed_by,
        "execution_attempted_at": (action.execution_attempted_at.isoformat()
                                   if action.execution_attempted_at else None),
    }


@app.get("/actions", tags=["Actions"])
async def list_actions(status: Optional[str] = None, limit: int = 50,
                       principal: Principal = Depends(_require_operator)):
    """Approval queue. A reviewer only sees their ``review_customers``."""
    if _action_service is None:
        raise HTTPException(503, "服务未就绪")
    if status is not None and status not in {value.value for value in ActionStatus}:
        raise HTTPException(422, {"error_code": "invalid_status",
                                  "message": f"未知的 status：{status}"})
    scope = None if "admin" in principal.roles else set(principal.review_customers)
    actions = _action_service.list_actions(status=status, limit=limit, customer_ids=scope)
    return {"items": [_action_summary(action) for action in actions],
            "count": len(actions)}


@app.get("/handoffs", tags=["Handoff"])
async def list_handoffs(limit: int = 50,
                        principal: Principal = Depends(_require_operator)):
    """Hand-off records. Process-local by design; see docs/limitations.md."""
    service = getattr(_orchestrator, "handoff_service", None)
    if service is None or not hasattr(service, "list_recent"):
        raise HTTPException(503, "服务未就绪")
    scope = None if "admin" in principal.roles else set(principal.review_customers)
    records = service.list_recent(limit=limit, owners=scope)
    return {"items": records, "count": len(records)}


@app.get("/handoffs/{handoff_id}", tags=["Handoff"])
async def get_handoff(handoff_id: str, principal: Principal = Depends(get_principal)):
    customer_identity(principal)
    if _orchestrator is None:
        raise HTTPException(503, "服务未就绪")
    record = _orchestrator.handoff_service.get(handoff_id, principal)
    if record is None:
        raise HTTPException(404, "交接记录不存在")
    return record


@app.post("/actions/{action_id}/approve", response_model=ActionResult, tags=["Actions"])
async def approve_action(action_id: str, req: ActionCommandRequest,
                         principal: Principal = Depends(require_reviewer)):
    """Approve an awaiting demo action; repeated approvals are idempotent."""
    if _action_service is None:
        raise HTTPException(503, "服务未就绪")
    result = _action_service.approve(
        action_id=action_id,
        user_id=req.user_id or "",
        principal=principal,
        request_id=req.request_id or str(uuid.uuid4()),
    )
    _update_checkpoint_for_result(action_id, result)
    return _action_http_result(result)


@app.post("/actions/{action_id}/reject", response_model=ActionResult, tags=["Actions"])
async def reject_action(action_id: str, req: ActionCommandRequest,
                        principal: Principal = Depends(get_principal)):
    """Reject an awaiting demo action; rejection is terminal."""
    if _action_service is None:
        raise HTTPException(503, "服务未就绪")
    user_id = customer_identity(principal, req.user_id)
    result = _action_service.reject(
        action_id=action_id,
        user_id=user_id,
        principal=principal,
        request_id=req.request_id or str(uuid.uuid4()),
    )
    _update_checkpoint_for_result(action_id, result)
    return _action_http_result(result)


@app.post("/actions/{action_id}/resume", response_model=ActionResult, tags=["Actions"])
async def resume_action(action_id: str, req: ActionCommandRequest,
                        principal: Principal = Depends(get_principal)):
    """Resume an approved demo action; completed actions are returned unchanged."""
    if _action_service is None:
        raise HTTPException(503, "服务未就绪")
    user_id = customer_identity(principal, req.user_id)
    result = _action_service.resume(
        action_id=action_id,
        user_id=user_id,
        principal=principal,
        request_id=req.request_id or str(uuid.uuid4()),
    )
    _update_checkpoint_for_result(action_id, result)
    return _action_http_result(result)


@app.get("/actions/{action_id}", response_model=ActionResult, tags=["Actions"])
async def get_action(action_id: str, user_id: Optional[str] = None,
                     principal: Principal = Depends(get_principal)):
    if _action_service is None:
        raise HTTPException(503, "服务未就绪")
    owner = customer_identity(principal, user_id)
    return _action_http_result(_action_service.get(action_id, user_id=owner, principal=principal))


def _action_http_result(result: ActionResult) -> ActionResult:
    statuses = {"unauthenticated": 401, "forbidden": 403, "unauthorized": 404, "not_found": 404}
    if result.error_code in statuses:
        raise HTTPException(statuses[result.error_code], "未找到可访问的动作" if statuses[result.error_code] == 404 else result.message)
    return result


def _update_checkpoint_for_result(action_id: str, result: ActionResult) -> None:
    if _checkpoint_service is None or result.action_id is None:
        return
    try:
        _checkpoint_service.update_for_action(
            result.action_id, result.status.value, result.error_code)
    except Exception:
        logger.warning("checkpoint_update_failed action_id=%s", action_id)


@app.get("/checkpoints/{request_id}", response_model=ActionCheckpoint, tags=["Checkpoints"])
async def get_checkpoint(request_id: str, principal: Principal = Depends(get_principal)):
    """Read an owner-visible approval checkpoint; never exposes Memory or prompts."""
    if _checkpoint_service is None:
        raise HTTPException(503, "服务未就绪")
    user_id = customer_identity(principal)
    checkpoint = _checkpoint_service.get(request_id)
    if checkpoint is None or checkpoint.user_id != user_id:
        raise HTTPException(404, "检查点不存在")
    observed: Dict[str, tuple[str, Optional[str]]] = {}
    if _action_service is not None:
        for item in checkpoint.actions:
            result = _action_service.get(
                item.action_id, user_id=user_id, principal=principal)
            if result.action is not None:
                observed[item.action_id] = (result.status.value, result.error_code)
    return reconcile_checkpoint(checkpoint, observed)


@app.post("/checkpoints/{request_id}/resume", response_model=CheckpointResumeResponse,
          tags=["Checkpoints"])
async def resume_checkpoint(request_id: str, principal: Principal = Depends(get_principal)):
    """Resume a checkpoint after approval and report back to the original conversation.

    Awaiting actions are not executed here; an independent reviewer must approve them.
    APPROVED actions execute through ActionService.resume; EXECUTING actions are
    reconciled from their persisted receipt or failed as execution_unknown.
    """
    if _checkpoint_service is None or _action_service is None:
        raise HTTPException(503, "服务未就绪")
    user_id = customer_identity(principal)
    checkpoint = _checkpoint_service.get(request_id)
    if checkpoint is None or checkpoint.user_id != user_id:
        raise HTTPException(404, "检查点不存在")
    resumer = CheckpointResumer(_checkpoint_service, _action_service, _memory)
    outcome = await resumer.resume(
        request_id, user_id=user_id, principal=principal)
    if outcome is None:
        raise HTTPException(404, "检查点不存在")
    return CheckpointResumeResponse(
        request_id=request_id,
        conv_id=outcome.checkpoint.conv_id,
        status=outcome.status,
        response=outcome.response,
        action_results=outcome.action_results,
        memory_write_status=outcome.memory_write_status,
        already_resumed=outcome.already_resumed,
    )


async def _build_knowledge_context(message: str, intent=None, top_k: int = 3) -> tuple[str, bool]:
    """
    为 /chat 主链路构建 RAG 知识上下文。

    这里复用 MCPToolManager 的查询改写、并行召回、重排、fallback 能力。
    """
    if _tool_manager is None:
        return "", False
    if not _should_use_knowledge(message, intent=intent):
        return "", False
    try:
        result = await _tool_manager.search_with_rewrite("knowledge_search", message, top_k=top_k)
        if result.retrieval_status != "usable" or not isinstance(result.data, list) or not result.data:
            return "", False

        parts = ["[知识库检索结果]"]
        used = False
        for i, item in enumerate(result.data[:top_k], start=1):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title", "未命名文档"))
            content = str(item.get("content", "")).strip()
            score = item.get("score", "")
            if not content:
                continue
            used = True
            parts.append(f"{i}. 标题: {title}\n   相关度: {score}\n   内容: {content[:600]}")

        if not used:
            return "", False
        parts.append("请优先依据以上知识库内容回答；如果知识库内容不足，再结合通用客服能力说明。")
        return "\n".join(parts), True
    except Exception as ex:
        logger.warning(f"构建知识库上下文失败: {ex}")
        return "", False


def _should_use_knowledge(message: str, intent=None) -> bool:
    """跳过纯寒暄，业务类问题才检索知识库，避免无关 RAG 干扰回复。"""
    msg = (message or "").strip().lower()
    if not msg:
        return False
    intent_value = getattr(intent, "value", intent)
    if intent_value in {"greeting", "feedback", "escalation", "human_handoff", "other"}:
        return False
    if intent_value in {
        "query", "request", "technical", "billing", "account", "complaint",
        "order_status", "logistics", "refund", "invoice", "payment_issue",
        "account_security", "technical_login", "technical_crash",
    }:
        return True
    greetings = {"你好", "您好", "嗨", "hi", "hello", "hey", "早上好", "晚上好"}
    if msg in greetings:
        return False
    business_keywords = [
        "退款", "订单", "物流", "配送", "发票", "扣款", "支付", "账单", "订阅",
        "登录", "报错", "错误", "崩溃", "会员", "积分", "账户", "密码", "地址",
        "refund", "order", "invoice", "payment", "error", "login",
    ]
    return len(msg) >= 4 or any(kw in msg for kw in business_keywords)


@app.get("/monitor", dependencies=[Depends(require_admin)])
async def monitor_summary():
    """实时监控摘要：Agent 成功率、工具统计、告警、优化建议。"""
    if _monitor is None:
        raise HTTPException(503, "服务未就绪")
    return _monitor.summary()


@app.get("/trace/tool/{request_id}", response_model=ToolTraceResponse, dependencies=[Depends(require_admin)])
async def get_tool_trace(request_id: str):
    """查看某次请求的工具调用明细。"""
    if _orchestrator is None:
        raise HTTPException(503, "服务未就绪")
    trace = _orchestrator.get_tool_trace(request_id)
    return ToolTraceResponse(
        request_id=request_id,
        found=trace is not None,
        trace=trace or {},
    )


# ── Trace 视图（H6-4）────────────────────────────────────────────────────────
# 只读渲染已有 trace：不新增采集、不引入外部依赖，也不显示 prompt、模型正文或
# 原始 Memory 内容。

_TRACE_STYLE = """
body{font:14px/1.5 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;
margin:0;padding:24px;background:#0f1115;color:#e6e6e6}
h1{font-size:18px;margin:0 0 16px}h2{font-size:14px;margin:0 0 6px}
a{color:#7cc4ff;text-decoration:none}a:hover{text-decoration:underline}
table{border-collapse:collapse;width:100%;margin-top:8px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #262b36;vertical-align:top}
th{color:#9aa4b2;font-weight:500;font-size:12px;text-transform:uppercase}
.meta{color:#9aa4b2;margin:0 0 16px}
.step{border:1px solid #262b36;border-radius:8px;padding:12px 16px;margin:0 0 12px;
background:#151922}
.tag{display:inline-block;padding:1px 8px;border-radius:999px;background:#1d2532;
color:#9aa4b2;font-size:12px;margin-left:8px}
.warn{color:#ffb86b}code{background:#1d2532;padding:1px 5px;border-radius:4px}
"""


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _trace_page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            f"<title>{_esc(title)}</title><style>{_TRACE_STYLE}</style></head>"
            f"<body><h1>{_esc(title)}</h1>{body}</body></html>")


def _render_trace_list(traces: List[Dict[str, Any]]) -> str:
    if not traces:
        return _trace_page("CartCare Trace", "<p class=\"meta\">当前没有可显示的请求。</p>")
    rows = "".join(
        "<tr>"
        f"<td><a href=\"/trace/view?request_id={_esc(t.get('request_id'))}\">"
        f"{_esc(t.get('request_id'))}</a></td>"
        f"<td>{_esc(t.get('timestamp'))}</td>"
        f"<td>{_esc(t.get('stop_reason'))}</td>"
        f"<td>{_esc(t.get('latency_ms'))}</td>"
        f"<td>{_esc(len(t.get('steps') or []))}</td>"
        f"<td>{_esc(', '.join(t.get('tools_used') or []))}</td>"
        "</tr>"
        for t in traces
    )
    body = ("<p class=\"meta\">最近请求（按 request_id 查看按步轨迹）</p>"
            "<table><thead><tr><th>request_id</th><th>时间</th><th>停止原因</th>"
            "<th>延迟 ms</th><th>步数</th><th>工具</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>")
    return _trace_page("CartCare Trace", body)


def _render_tools(tools: List[Dict[str, Any]]) -> str:
    if not tools:
        return "<p class=\"meta\">本步没有工具调用。</p>"
    rows = "".join(
        "<tr>"
        f"<td>{_esc(t.get('tool_name'))}</td>"
        f"<td>{_esc(t.get('risk_level'))}</td>"
        f"<td><code>{_esc(json.dumps(t.get('parameter_summary') or {}, ensure_ascii=False))}</code></td>"
        f"<td>{_esc(t.get('success'))}</td>"
        f"<td>{_esc(t.get('error_code') or '')}</td>"
        f"<td>{_esc(t.get('latency_ms'))}</td>"
        f"<td>{_esc(t.get('attempts'))}</td>"
        "</tr>"
        for t in tools
    )
    return ("<table><thead><tr><th>工具</th><th>风险</th><th>参数摘要</th><th>成功</th>"
            "<th>错误码</th><th>延迟 ms</th><th>尝试</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>")


def _render_step(step: Dict[str, Any]) -> str:
    tags = [f"{step.get('latency_ms')} ms",
            f"in {step.get('input_tokens')} / out {step.get('output_tokens')}"]
    # Only the step that ended the turn carries a stop reason; intermediate steps
    # legitimately have none, so do not label them "in progress" forever.
    if step.get("stop_reason"):
        tags.append(str(step["stop_reason"]))
    tag_html = "".join(f"<span class=\"tag\">{_esc(tag)}</span>" for tag in tags)
    return ("<section class=\"step\">"
            f"<h2>step {_esc(step.get('step'))}{tag_html}</h2>"
            f"{_render_tools(step.get('tools') or [])}"
            "</section>")


def _render_trace(trace: Dict[str, Any]) -> str:
    steps = trace.get("steps") or []
    cards = "".join(_render_step(step) for step in steps)
    if not steps:
        cards = "<p class=\"meta\">该请求没有记录到按步轨迹。</p>"
    warning = ""
    if trace.get("consistency_warnings"):
        codes = [w.get("code") for w in trace["consistency_warnings"] if isinstance(w, dict)]
        warning = f"<p class=\"warn\">一致性告警：{_esc(', '.join(str(c) for c in codes))}</p>"
    meta = (f"<p class=\"meta\">request_id {_esc(trace.get('request_id'))} · "
            f"停止原因 {_esc(trace.get('stop_reason'))} · "
            f"总延迟 {_esc(trace.get('latency_ms'))} ms · "
            f"步数 {_esc(trace.get('step_count') or len(steps))} · "
            f"工具 {_esc(', '.join(trace.get('tools_used') or []) or '无')}</p>")
    return _trace_page(f"CartCare Trace · {trace.get('request_id')}", meta + warning + cards)


@app.get("/trace/view", dependencies=[Depends(require_admin)], include_in_schema=False)
async def trace_view(request_id: Optional[str] = None):
    """按步轨迹的只读视图：列表或单次请求的时间线。"""
    if _orchestrator is None:
        raise HTTPException(503, "服务未就绪")
    if request_id:
        trace = _orchestrator.get_tool_trace(request_id)
        if trace is None:
            raise HTTPException(404, "未找到该 request_id 的 trace")
        return HTMLResponse(_render_trace(trace))
    return HTMLResponse(_render_trace_list(_orchestrator.get_recent_tool_traces(limit=50)))


@app.get("/trace/tools", response_model=RecentToolTracesResponse, dependencies=[Depends(require_admin)])
async def list_recent_tool_traces(limit: int = 20):
    """查看最近 N 次请求的工具调用明细。"""
    if _orchestrator is None:
        raise HTTPException(503, "服务未就绪")
    return RecentToolTracesResponse(items=_orchestrator.get_recent_tool_traces(limit=limit))


@app.get("/metrics", dependencies=[Depends(require_admin)])
async def prometheus_metrics():
    """Prometheus 指标入口。"""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/search", dependencies=[Depends(require_admin)])
async def search(query: str, top_k: int = 5):
    """
    演示检索优化链路：查询改写 → 并行召回 → 重排 → Top-K。
    展示 MCP 工具调用的核心亮点。
    """
    if _tool_manager is None:
        raise HTTPException(503, "服务未就绪")
    if top_k < 1:
        raise HTTPException(422, "top_k 必须大于 0")
    result = await _tool_manager.search_with_rewrite("knowledge_search", query, top_k=top_k)
    return {"query": query, "results": result.data, "reranked": result.reranked,
            "rerank_status": getattr(result, "rerank_status", "not_requested"),
            "retrieval_status": result.retrieval_status, "citations": result.citations,
            "success": result.success, "error_code": result.error_code}


class DocInput(BaseModel):
    """单篇文档输入。"""
    model_config = ConfigDict(extra="forbid")
    document_id: Optional[str] = None
    title: str
    content: str
    source: str = "api:knowledge/add"
    doc_type: str = "guide"
    policy_version: Optional[str] = None
    effective_at: Optional[str] = None
    expires_at: Optional[str] = None
    publication_status: str = "active"
    supersedes: List[str] = Field(default_factory=list)


class BatchDocInput(BaseModel):
    """批量文档导入请求体。"""
    documents: List[DocInput]


class EvalIntentInput(BaseModel):
    """意图识别评测用例。"""
    message: str
    expected_intent: str
    context: Optional[Dict[str, Any]] = None


class EvalDialogInput(BaseModel):
    """对话质量评测用例。question 单轮，turns 多轮。"""
    question: Optional[str] = None
    turns: Optional[List[str]] = None
    user_id: Optional[str] = None
    conv_id: Optional[str] = None


class EvalRunInput(BaseModel):
    """评测请求。为空时使用内置默认用例。"""
    intent_cases: Optional[List[EvalIntentInput]] = None
    dialog_cases: Optional[List[EvalDialogInput]] = None


@app.post("/knowledge/add", tags=["知识库"], dependencies=[Depends(require_admin)])
async def add_knowledge(body: BatchDocInput):
    """
    批量导入文档到知识库。

    文档会自动切片（每片 500 字），使用应用端版本化显式向量后存入 Chroma HTTP。

    示例请求体：
    ```json
    {
      "documents": [
        {"title": "演示退款政策", "content": "示例政策内容...", "source": "demo:manual-policy",
         "doc_type": "policy", "policy_version": "demo-v1", "effective_at": "2026-09-30T00:00:00Z"},
        {"title": "配送说明", "content": "标准配送 3-5 个工作日..."}
      ]
    }
    ```
    """
    tool = _tool_manager._tools.get("knowledge_search") if _tool_manager else None
    if tool is None:
        raise HTTPException(503, "知识库未初始化")
    kb = tool.handler.__self__
    try:
        count = await kb.add_documents_async([d.model_dump(exclude_none=True) for d in body.documents])
    except (ValidationError, ValueError) as exc:
        detail = exc.errors(include_input=False, include_context=False) if isinstance(exc, ValidationError) else str(exc)
        raise HTTPException(422, {"error": "文档 metadata 无效", "details": detail}) from exc
    except Exception as exc:
        _tool_manager._cache.clear()
        raise HTTPException(503, {"error": "knowledge_publication_failed", "retry_required": True}) from exc
    _tool_manager._cache.clear()
    total = await kb.doc_count_async()
    return {"message": f"成功导入 {count} 个文档片段", "added_chunks": count, "total_chunks": total}


@app.post("/knowledge/upload", tags=["知识库"], dependencies=[Depends(require_admin)])
async def upload_knowledge(file: UploadFile = File(...)):
    """
    上传文件导入知识库。

    支持格式：
    - `.txt` / `.md`：整个文件作为一篇文档，文件名作为标题
    - `.json`：JSON 数组格式 `[{"title": "...", "content": "..."}, ...]`

    文件大小限制：10MB
    """
    tool = _tool_manager._tools.get("knowledge_search") if _tool_manager else None
    if tool is None:
        raise HTTPException(503, "知识库未初始化")
    kb = tool.handler.__self__

    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(413, "文件大小超过 10MB 限制")

    text = content.decode("utf-8", errors="ignore")
    filename = file.filename or "unknown"

    if filename.endswith(".json"):
        import json as _json
        try:
            docs = _json.loads(text)
            if not isinstance(docs, list):
                raise HTTPException(400, "JSON 文件应为数组格式: [{title, content}, ...]")
        except _json.JSONDecodeError as e:
            raise HTTPException(400, f"JSON 解析失败: {e}")
        for doc in docs:
            if not isinstance(doc, dict):
                raise HTTPException(422, "JSON 文档必须是对象")
            doc.setdefault("source", f"upload:{filename}")
            doc.setdefault("doc_type", "guide")
    else:
        # txt / md：整个文件作为一篇文档
        title = filename.rsplit(".", 1)[0] if "." in filename else filename
        docs = [{"title": title, "content": text, "source": f"upload:{filename}",
                 "doc_type": "guide"}]

    try:
        count = await kb.add_documents_async(docs)
    except (ValidationError, ValueError) as exc:
        detail = exc.errors(include_input=False, include_context=False) if isinstance(exc, ValidationError) else str(exc)
        raise HTTPException(422, {"error": "文档 metadata 无效", "details": detail}) from exc
    except Exception as exc:
        _tool_manager._cache.clear()
        raise HTTPException(503, {"error": "knowledge_publication_failed", "retry_required": True}) from exc
    _tool_manager._cache.clear()
    total = await kb.doc_count_async()
    return {
        "message": f"文件 {filename} 导入成功",
        "added_chunks": count,
        "total_chunks": total,
    }


@app.get("/knowledge/stats", tags=["知识库"], dependencies=[Depends(require_admin)])
async def knowledge_stats():
    """查看知识库统计信息（文档片段总数）。"""
    tool = _tool_manager._tools.get("knowledge_search") if _tool_manager else None
    if tool is None:
        raise HTTPException(503, "知识库未初始化")
    kb = tool.handler.__self__
    return {"total_chunks": await kb.doc_count_async()}


@app.post("/eval/run", dependencies=[Depends(require_admin)])
async def run_eval(body: Optional[EvalRunInput] = None):
    """运行内置评测用例，返回评测报告。"""
    if _evaluator is None:
        raise HTTPException(503, "服务未就绪")
    from evaluation.evaluator import DEFAULT_DIALOG_CASES, DEFAULT_INTENT_CASES, IntentTestCase

    if body and body.intent_cases is not None:
        intent_cases = [
            IntentTestCase(
                message=c.message,
                expected_intent=c.expected_intent,
                context=c.context,
            )
            for c in body.intent_cases
        ]
    else:
        intent_cases = []

    if body and body.dialog_cases is not None:
        dialog_cases = [
            c.model_dump(exclude_none=True)
            for c in body.dialog_cases
        ]
    else:
        dialog_cases = DEFAULT_DIALOG_CASES

    from evaluation.runtime import EVALUATION_PRINCIPAL
    if any(case.get("user_id") not in (None, "", EVALUATION_PRINCIPAL.customer_id)
           for case in dialog_cases):
        raise HTTPException(422, "评测只允许配置的模拟 fixture 身份 customer-1")

    report = await _evaluator.run(
        intent_cases=intent_cases,
        dialog_cases=dialog_cases,
    )
    return {
        "pass_rate":       report.pass_rate,
        "total":           report.total,
        "passed":          report.passed,
        "avg_scores":      report.avg_scores,
        "regressions":     report.regressions,
        "recommendations": report.recommendations,
        "results": [
            {
                "test_id": r.test_id,
                "passed": r.passed,
                "scores": r.scores,
                "detail": r.detail,
                "metadata": r.metadata,
            }
            for r in report.results
        ],
    }


# ── 交互式 CLI ────────────────────────────────────────────────────────────────
async def _cli():
    """CLI shares production initialization and the same guarded chat path."""
    print("CartCare CLI — 输入 quit 退出\n")
    from starlette.requests import Request as HttpRequest
    from core.auth import get_auth_adapter
    token = os.getenv("CARTCARE_CLI_TOKEN", "")
    local_request = HttpRequest({"type": "http", "method": "POST", "path": "/chat",
        "scheme": "http", "server": ("127.0.0.1", 8000), "client": ("127.0.0.1", 0),
        "headers": [(b"host", b"localhost"), (b"authorization", ("Bearer " + token).encode())], "app": app})
    principal = get_auth_adapter(local_request).verify(local_request)
    user_id = customer_identity(principal)
    async with lifespan(app):
        conv_id = str(uuid.uuid4())
        while True:
            try:
                msg = input("你: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n再见")
                break
            if not msg or msg.lower() in ("quit", "exit", "退出"):
                print("再见")
                break
            result = await chat(ChatRequest(message=msg, user_id=user_id, conv_id=conv_id), principal=principal)
            print(f"\nCartCare [{result.agent_type}]: {result.response}\n")


if __name__ == "__main__":
    if "--cli" in sys.argv:
        asyncio.run(_cli())
    else:
        uvicorn.run(
            "api.main:app",
            host=os.getenv("API_HOST", "0.0.0.0"),
            port=int(os.getenv("API_PORT", "8000")),
            reload=os.getenv("APP_ENV") == "development",
        )
