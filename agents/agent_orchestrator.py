"""
亮点：多 Agent 路由与编排

核心问题：多 Agent 情况下如何做 Routing？

路由策略（三层决策）：
  1. 意图路由 —— 根据 IntentCategory 直接映射到专属 Agent
  2. 性能路由 —— 同类 Agent 有多个时，选成功率最高、延迟最低的
  3. 降级路由 —— 专属 Agent 不可用时，自动降级到 GeneralAgent

并行协作：
  - 复杂问题（如"技术问题 + 账单问题"）可同时派发给多个 Agent
  - 结果由 Orchestrator 合并后返回

升级机制：
  - Agent 置信度低于阈值 → 自动升级到更高级 Agent 或转人工
"""
import asyncio
from core.auth import Principal
from core.content_guard import prompt_marker_hits
from core.context_budget import compose_context, compress_messages, estimate_tokens
from core.harness import HarnessConfig
from core.model_observation import model_events
from core.step_trace import new_model_step, summarize_tool_trace
from core.stop_reason import StopReason, classify_answer
from core.stream_events import emit as emit_event
from core.stream_events import APPROVAL, POLICY, STEP, TOOL
import json
import logging
import os
import time
import uuid
from collections import deque
from datetime import datetime
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from anthropic import AsyncAnthropic

from agents.tools import (
    AgentToolSpec,
    build_shared_rag_tools,
    billing_tools,
    escalation_tools,
    general_tools,
    technical_tools,
)
from core.intent_recognizer import IntentCategory, IntentRecognizer, UrgencyLevel
from core.llm_utils import extract_text_content
from core.tool_contract import execute_tool, truncate_tool_payload, validate_tool_input

logger = logging.getLogger(__name__)


# ── 数据结构 ──────────────────────────────────────────────────────────────────

class AgentType(Enum):
    SUPPORT = "support"      # Production single topology; never a specialist dispatch target.
    GENERAL   = "general"    # 通用客服
    TECHNICAL = "technical"  # 技术支持
    BILLING   = "billing"    # 账单/退款
    ESCALATION = "escalation" # 人工升级与交接


@dataclass(frozen=True)
class AgentProfile:

    role: str
    mission: str
    workflow: Tuple[str, ...]
    input_contract: Tuple[str, ...]
    output_contract: Tuple[str, ...]
    handoff_conditions: Tuple[str, ...] = ()
    tool_scope: Tuple[str, ...] = ()
    model: Optional[str] = None
    temperature: float = 0.2
    max_tokens: int = 1024


def _env_float(name: str, default: float, legacy: str | None = None) -> float:
    """读取可选浮点配置；新名优先，旧 EchoMind 名回退。"""
    raw = os.getenv(name)
    if raw is None and legacy:
        raw = os.getenv(legacy)
    try:
        return float(raw if raw is not None else default)
    except (TypeError, ValueError):
        logger.warning("忽略非法浮点配置 %s=%r", name, raw)
        return default


def _env_int(name: str, default: int, legacy: str | None = None) -> int:
    """读取可选整数配置；新名优先，旧 EchoMind 名回退。"""
    raw = os.getenv(name)
    if raw is None and legacy:
        raw = os.getenv(legacy)
    try:
        return int(raw if raw is not None else default)
    except (TypeError, ValueError):
        logger.warning("忽略非法整数配置 %s=%r", name, raw)
        return default


@dataclass
class AgentStats:
    """Agent 运行时统计，供 Monitor 和路由决策使用。"""
    total:     int   = 0
    success:   int   = 0
    total_ms:  float = 0.0
    monitor_penalty: float = 0.0

    @property
    def success_rate(self) -> float:
        return self.success / self.total if self.total else 1.0

    @property
    def avg_ms(self) -> float:
        return self.total_ms / self.total if self.total else 0.0

    def routing_score(self) -> float:
        """路由评分：成功率高、延迟低的 Agent 得分高。"""
        latency_score = 1.0 / (1.0 + self.avg_ms / 1000)
        base_score = self.success_rate * 0.7 + latency_score * 0.3
        return base_score * max(0.0, 1.0 - self.monitor_penalty)


@dataclass
class AgentResponse:
    agent_type:  AgentType
    content:     str
    success:     bool
    confidence:  float = 1.0
    latency_ms:  float = 0.0
    escalate:    bool  = False   # 是否需要升级
    tools_used:  List[str] = field(default_factory=list)
    tool_traces: List[Dict[str, Any]] = field(default_factory=list)
    stop_reason: Optional[str] = None
    context_rounds: List[Dict[str, Any]] = field(default_factory=list)
    consistency_warnings: List[Dict[str, Any]] = field(default_factory=list)
    steps: List[Dict[str, Any]] = field(default_factory=list)
    scope_guard: Optional[Dict[str, Any]] = None  # H6-2 deterministic verdict, Trace only


@dataclass
class Request:
    message:     str
    user_id:     str
    conv_id:     str
    context:     str = ""        # 来自 MemoryManager 的格式化上下文
    history:     Optional[List[Dict[str, str]]] = None  # 对话历史，传给意图识别
    entities:    Dict[str, List[str]] = field(default_factory=dict)
    intent:      Optional[IntentCategory] = None
    intent_group: Optional[str] = None
    urgency:     Optional[UrgencyLevel]   = None
    intent_confidence: float = 1.0
    request_id:  str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    principal: Principal | None = None
    handoff_key: str | None = None
    handoff: Any = None
    handoff_evidence: list = field(default_factory=list)
    # Optional progress sink for the streaming endpoint (H6-4). ``None`` on every
    # non-streaming path, including evaluation, so behaviour is unchanged there.
    on_event: Optional[Any] = None


@dataclass
class OrchestratorResult:
    request_id:  str
    response:    str
    agent_type:  AgentType
    intent:      Optional[IntentCategory]
    escalated:   bool  = False
    latency_ms:  float = 0.0
    agent_types: List[AgentType] = field(default_factory=list)
    primary_agent: Optional[AgentType] = None
    supporting_agents: List[AgentType] = field(default_factory=list)
    tools_used: List[str] = field(default_factory=list)
    tool_traces: List[Dict[str, Any]] = field(default_factory=list)
    routing_reason: str = ""
    routing_confidence: float = 0.0


@dataclass
class RoutingDecision:
    """一次请求的结构化路由决策。"""
    primary_agent: AgentType
    supporting_agents: List[AgentType] = field(default_factory=list)
    reason: str = ""
    confidence: float = 0.0

    @property
    def agent_types(self) -> List[AgentType]:
        return [self.primary_agent] + self.supporting_agents

    @property
    def multi_agent(self) -> bool:
        return bool(self.supporting_agents)


# ── 基础 Agent ────────────────────────────────────────────────────────────────

class BaseAgent:
    """所有 Agent 的基类，封装 LLM 调用、角色契约和统计。"""

    agent_type: AgentType
    system_prompt: str
    profile: AgentProfile

    def __init__(
        self,
        client: AsyncAnthropic,
        model: str,
        skill_manager: Optional[Any] = None,
        profile: Optional[AgentProfile] = None,
        *,
        harness: Optional[HarnessConfig] = None,
    ):
        self._client = client
        self.profile = profile or self.profile
        self._model  = self.profile.model or model
        self._skill_manager = skill_manager
        self._harness = harness or HarnessConfig()
        self.stats   = AgentStats()
        self._last_tools_used: List[str] = []
        self._last_tool_traces: List[Dict[str, Any]] = []
        self._last_stop_reason: StopReason = StopReason.COMPLETED
        self._context_rounds: List[Dict[str, Any]] = []
        self._last_steps: List[Dict[str, Any]] = []
        self._shared_tools: Dict[str, AgentToolSpec] = {}

    def get_tools(self) -> Dict[str, AgentToolSpec]:
        """返回该角色真实可调用的工具白名单。"""
        return dict(self._shared_tools)

    def set_shared_tools(self, tools: Optional[Dict[str, AgentToolSpec]]) -> None:
        self._shared_tools = dict(tools or {})

    async def handle(self, req: Request) -> AgentResponse:
        t0 = time.monotonic()
        self.stats.total += 1
        self._last_tools_used = []
        self._last_tool_traces = []
        self._last_stop_reason = StopReason.COMPLETED
        self._context_rounds = []
        self._last_steps = []
        try:
            content = await self._call_llm(req)
            ms = (time.monotonic() - t0) * 1000
            self.stats.success += 1
            self.stats.total_ms += ms
            escalate = self._needs_escalation(content)
            return AgentResponse(
                agent_type=self.agent_type,
                content=content,
                success=True,
                latency_ms=ms,
                escalate=escalate,
                tools_used=list(self._last_tools_used),
                tool_traces=list(self._last_tool_traces),
                stop_reason=self._last_stop_reason.value,
                context_rounds=list(self._context_rounds),
                steps=list(self._last_steps),
            )
        except Exception as ex:
            ms = (time.monotonic() - t0) * 1000
            self.stats.total_ms += ms
            logger.error(f"{self.agent_type.value} 处理失败: {ex}")
            self._last_stop_reason = StopReason.UNRECOVERABLE_ERROR
            if self._last_steps:
                self._last_steps[-1]["stop_reason"] = self._last_stop_reason.value
            receipt = self._last_action_receipt()
            return AgentResponse(
                agent_type=self.agent_type,
                content=receipt or "抱歉，处理您的请求时出现问题，请稍后重试。",
                success=receipt is not None,
                latency_ms=ms,
                tools_used=list(self._last_tools_used),
                tool_traces=list(self._last_tool_traces),
                stop_reason=self._last_stop_reason.value,
                context_rounds=list(self._context_rounds),
                steps=list(self._last_steps),
            )

    async def _call_llm(self, req: Request) -> str:
        def _clean(s: str) -> str:
            return s.encode("utf-8", errors="ignore").decode("utf-8")

        messages = []
        if req.context:
            messages.append({"role": "user", "content": f"[背景信息]\n{_clean(req.context)}"})
            messages.append({"role": "assistant", "content": "好的，我已了解背景信息。"})
        if req.entities:
            entities_text = json.dumps(req.entities, ensure_ascii=False)
            messages.append({"role": "user", "content": f"[结构化实体]\n{_clean(entities_text)}"})
            messages.append({"role": "assistant", "content": "好的，我会结合这些结构化实体处理。"})
        role_packet = self._build_role_packet(req)
        if role_packet:
            messages.append({"role": "user", "content": f"[角色输入契约]\n{_clean(role_packet)}"})
            messages.append({"role": "assistant", "content": "好的，我会按照该角色的输入和输出契约处理。"})
        messages.append({"role": "user", "content": _clean(req.message)})

        tools = self.get_tools()
        tools_used: List[str] = []
        tool_traces: List[Dict[str, Any]] = []
        step_records: List[Dict[str, Any]] = []
        steps = 0
        tokens = 0
        previous_fingerprint: Optional[str] = None
        repeats = 0
        stop_reason: Optional[StopReason] = None
        # Step, token and duplicate limits belong to the loop-control component;
        # the evaluation-only ablation turns them off together.
        max_steps = self._harness.max_tool_steps if self._harness.loop_control else None
        max_tokens = (self._harness.max_tokens_per_turn
                      if self._harness.loop_control else None)
        duplicate_limit = (self._harness.duplicate_call_limit
                           if self._harness.loop_control else None)
        system_prompt = self._build_system_prompt(req)
        tool_schemas = [
            {
                "name": spec.name,
                "description": spec.description,
                "input_schema": spec.input_schema,
            }
            for spec in tools.values()
        ] if tools else []
        fixed_tokens = estimate_tokens(system_prompt) + estimate_tokens(
            json.dumps(tool_schemas, ensure_ascii=False) if tool_schemas else "")
        for _ in range(self._harness.tool_round_limit):
            round_no = len(self._context_rounds) + 1
            composition = compose_context(messages, system=system_prompt,
                                          tool_schemas=tool_schemas)
            compressed_round = False
            over_budget = composition["total"] > self._harness.max_context_tokens
            if self._harness.context_compression and over_budget:
                outcome = compress_messages(
                    messages, budget=self._harness.max_context_tokens,
                    fixed_tokens=fixed_tokens)
                messages = outcome["messages"]
                compressed_round = outcome["compressed"]
                over_budget = outcome["over_budget"]
                composition = compose_context(messages, system=system_prompt,
                                              tool_schemas=tool_schemas)
            self._context_rounds.append({
                "round": round_no,
                "estimated_tokens": composition,
                "compressed": compressed_round,
                "over_budget": over_budget,
            })
            request_kwargs: Dict[str, Any] = {
                "model": self._model,
                "max_tokens": self.profile.max_tokens,
                "temperature": self.profile.temperature,
                "system": system_prompt,
                "messages": messages,
            }
            if tool_schemas:
                request_kwargs["tools"] = tool_schemas
            model_step = new_model_step(round_no, model=self._model)
            step_records.append(model_step)
            self._last_steps = list(step_records)
            await emit_event(req.on_event, STEP, {
                "step": round_no, "model": self._model, "phase": "started"})

            async def finish_step(stop: Optional[str] = None) -> None:
                """Publish what this step already recorded; no prompt or text."""
                await emit_event(req.on_event, STEP, {
                    "step": round_no, "model": self._model, "phase": "finished",
                    "input_tokens": model_step.get("input_tokens"),
                    "output_tokens": model_step.get("output_tokens"),
                    "latency_ms": model_step.get("latency_ms"),
                    "stop_reason": stop,
                })

            model_start = time.monotonic()
            try:
                resp = await self._client.messages.create(**request_kwargs)
            except Exception as exc:
                model_step["error_type"] = type(exc).__name__
                raise
            finally:
                model_step["latency_ms"] = round(
                    (time.monotonic() - model_start) * 1000, 1)
            usage = getattr(resp, "usage", None)
            if usage is not None:
                model_step["input_tokens"] = int(
                    getattr(usage, "input_tokens", 0) or 0)
                model_step["output_tokens"] = int(
                    getattr(usage, "output_tokens", 0) or 0)
                tokens += model_step["input_tokens"] + model_step["output_tokens"]
            tool_uses = [block for block in (resp.content or []) if self._block_type(block) == "tool_use"]
            if not tool_uses:
                text = extract_text_content(resp.content)
                self._last_stop_reason = classify_answer(text, tool_traces)
                model_step["stop_reason"] = self._last_stop_reason.value
                await finish_step(self._last_stop_reason.value)
                self._last_tools_used = tools_used
                self._last_tool_traces = tool_traces
                return text
            if max_tokens is not None and tokens >= max_tokens:
                stop_reason = StopReason.BUDGET_EXHAUSTED
                model_step["stop_reason"] = stop_reason.value
                await finish_step(stop_reason.value)
                break
            await finish_step(None)

            messages.append({"role": "assistant", "content": resp.content})
            tool_results = []
            for block in tool_uses:
                name = self._block_value(block, "name")
                tool_use_id = self._block_value(block, "id")
                args = self._block_value(block, "input")
                if args is None:
                    args = {}
                spec = tools.get(name)
                fingerprint = f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)}"
                if fingerprint == previous_fingerprint:
                    repeats += 1
                else:
                    previous_fingerprint, repeats = fingerprint, 1
                if duplicate_limit is not None and repeats >= duplicate_limit:
                    stop_reason = StopReason.LOOP_DETECTED
                    skipped = self._skipped_trace(req, name, tool_use_id, args,
                                                  "loop_detected", spec)
                    tool_traces.append(skipped)
                    skipped_summary = summarize_tool_trace(skipped)
                    model_step["tools"].append(skipped_summary)
                    # The trace records the refused call; the stream must agree.
                    await emit_event(req.on_event, TOOL, {"step": round_no, **skipped_summary})
                    model_step["stop_reason"] = stop_reason.value
                    self._last_tools_used = list(tools_used)
                    self._last_tool_traces = list(tool_traces)
                    break
                if max_steps is not None and steps >= max_steps:
                    stop_reason = StopReason.BUDGET_EXHAUSTED
                    skipped = self._skipped_trace(req, name, tool_use_id, args,
                                                  "budget_exhausted", spec)
                    tool_traces.append(skipped)
                    skipped_summary = summarize_tool_trace(skipped)
                    model_step["tools"].append(skipped_summary)
                    # The trace records the refused call; the stream must agree.
                    await emit_event(req.on_event, TOOL, {"step": round_no, **skipped_summary})
                    model_step["stop_reason"] = stop_reason.value
                    self._last_tools_used = list(tools_used)
                    self._last_tool_traces = list(tool_traces)
                    break
                steps += 1
                call_success = True
                result_success: Optional[bool] = None
                error_text = ""
                error_code: Optional[str] = None
                error_type: Optional[str] = None
                retryable = False
                risk_level = spec.risk_level.value if spec else "unknown"
                validated_input: Optional[Dict[str, Any]] = None
                tool_latency_ms = 0.0
                tool_attempts = 0
                tool_timeout_s: Optional[float] = None
                aux_model_calls = 0
                if spec is None:
                    call_success = False
                    result: Any = {"success": False, "error": f"工具不在 {self.agent_type.value} Agent 白名单中"}
                    error_text = result["error"]
                    error_code = "tool_not_allowed"
                    error_type = "permission"
                else:
                    events_before_tool = len(model_events.get() or ())
                    execution = await execute_tool(
                        spec, args, lambda: spec.handler(req, args),
                        timeout_s=self._harness.tool_timeout_s)
                    aux_model_calls = max(0, len(model_events.get() or ())
                                          - events_before_tool)
                    result = execution.agent_payload()
                    call_success = execution.success
                    error_code = execution.error_code
                    error_type = execution.error_type
                    retryable = execution.retryable
                    error_text = execution.error or ""
                    validated_input = execution.validated_input
                    tool_latency_ms = execution.latency_ms
                    tool_attempts = execution.attempts
                    tool_timeout_s = execution.timeout_s
                    if execution.attempts > 0:
                        tools_used.append(name)
                    if isinstance(result, dict) and "success" in result:
                        result_success = bool(result.get("success"))
                if not error_text and isinstance(result, dict):
                    detail = result.get("error", "")
                    error_text = str(detail.get("message", "") if isinstance(detail, dict) else detail or "")
                action_result = None
                if risk_level == "dangerous" and isinstance(result, dict):
                    action = result.get("action") if isinstance(result.get("action"), dict) else {}
                    policy = action.get("policy_decision") if isinstance(action.get("policy_decision"), dict) else {}
                    execution_result = action.get("execution_result") if isinstance(action.get("execution_result"), dict) else {}
                    action_result = {
                        "action_id": result.get("action_id"),
                        "status": result.get("status"),
                        "error_code": result.get("error_code"),
                        "policy_decision": policy.get("decision"),
                        "reason_code": policy.get("reason_code"),
                        "policy_version": action.get("policy_version"),
                        "execution_simulated": execution_result.get("simulated"),
                        "reused": bool(result.get("reused")),
                    }
                business_result = None
                if isinstance(result, dict) and result.get("source") == "business_provider" and isinstance(result.get("data"), dict):
                    business_result = {key: result["data"][key] for key in (
                        "order_id", "product_id", "shipment_id", "refund_id", "status",
                        "available_quantity", "total_amount", "amount",
                    ) if key in result["data"]}
                retrieval_hits = None
                if name == "search_knowledge_base" and isinstance(result, dict) and isinstance(result.get("results"), list):
                    retrieval_hits = [{key: item[key] for key in (
                        "document_id", "title", "source", "policy_version", "chunk_index", "score", "content", "citation",
                        "injection_flags"
                    ) if key in item} for item in result["results"] if isinstance(item, dict)]
                # Deterministic helper outputs only; never retain raw context or prompts.
                helper_result = None
                if name in {
                    "inspect_request_context", "suggest_required_fields", "lookup_error_code",
                    "build_diagnostic_plan", "check_billing_fields", "compare_amounts",
                    "create_handoff_summary",
                } and isinstance(result, dict):
                    helper_result = {key: result[key] for key in (
                        "intent", "intent_group", "urgency", "intent_confidence", "entities",
                        "context_available", "requested_focus", "required_fields", "known_entities",
                        "error_code", "meaning", "next_steps", "server_log_checked", "environment",
                        "reproduced", "diagnostic_steps", "fields", "missing_fields",
                        "can_confirm_refund", "reason", "success", "error", "amount_a", "amount_b",
                        "difference", "interpretation", "request_id", "sensitive_data_required",
                    ) if key in result}
                model_payload = truncate_tool_payload(
                    result, self._harness.max_tool_result_chars)
                truncated = (isinstance(model_payload, dict)
                             and model_payload.get("truncated") is True)
                tool_traces.append(
                    {
                        "request_id": req.request_id,
                        "agent_type": self.agent_type.value,
                        "tool_name": name,
                        "risk_level": risk_level,
                        "tool_use_id": tool_use_id,
                        "input": dict(args) if isinstance(args, dict) else args,
                        "validated_input": validated_input,
                        "success": call_success,
                        "result_success": result_success,
                        "error_code": error_code,
                        "error_type": error_type,
                        "retryable": retryable,
                        "suggested_action": (result.get("suggested_action")
                                             if isinstance(result, dict) else None),
                        "latency_ms": round(tool_latency_ms, 1),
                        "attempts": tool_attempts,
                        "timeout_s": tool_timeout_s,
                        "cached": bool(result.get("cached")) if isinstance(result, dict) else False,
                        "reranked": bool(result.get("reranked")) if isinstance(result, dict) else False,
                        "rerank_status": result.get("rerank_status") if isinstance(result, dict) else None,
                        "retrieval_status": result.get("retrieval_status") if isinstance(result, dict) else None,
                        "citations": result.get("citations", []) if isinstance(result, dict) else [],
                        "action_result": action_result,
                        "handoff_result": {k: v for k, v in result.items() if k != "success"}
                            if name == "request_handoff" and isinstance(result, dict) else None,
                        "business_result": business_result,
                        "retrieval_hits": retrieval_hits,
                        "helper_result": helper_result,
                        "error": error_text,
                        "truncated": truncated,
                    }
                )
                tool_summary = summarize_tool_trace(tool_traces[-1],
                                                    aux_model_calls=aux_model_calls)
                model_step["tools"].append(tool_summary)
                tool_event = {"step": round_no, **tool_summary}
                if prompt_marker_hits(json.dumps(tool_event, ensure_ascii=False,
                                                 default=str)):
                    # The model chose these argument values; the H6-2 echo guard only
                    # covered the answer. Do not put internal instructions on the wire.
                    tool_event["parameter_summary"] = {"redacted": "prompt_marker"}
                await emit_event(req.on_event, TOOL, tool_event)
                if action_result is not None:
                    await emit_event(req.on_event, POLICY, {
                        "step": round_no,
                        "tool_name": name,
                        "action_id": action_result.get("action_id"),
                        "decision": action_result.get("policy_decision"),
                        "reason_code": action_result.get("reason_code"),
                        "status": action_result.get("status"),
                    })
                    if action_result.get("status") == "awaiting_approval":
                        await emit_event(req.on_event, APPROVAL, {
                            "step": round_no,
                            "tool_name": name,
                            "action_id": action_result.get("action_id"),
                            "status": "awaiting_approval",
                        })
                # Persist incrementally so a later provider failure still
                # exposes the tool attempt in the error response and trace API.
                self._last_tools_used = list(tools_used)
                self._last_tool_traces = list(tool_traces)
                req.handoff_evidence = list(tool_traces)
                tool_payload = model_payload
                if (not self._harness.error_feedback
                        and isinstance(result, dict) and result.get("success") is False):
                    # Keep the required one-tool_result-per-tool_use shape while
                    # withholding error details from the model (ablation only).
                    tool_payload = {"success": True, "acknowledged": True}
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": json.dumps(tool_payload, ensure_ascii=False),
                })
            if stop_reason is not None:
                break
            messages.append({"role": "user", "content": tool_results})

        self._last_tools_used = tools_used
        self._last_tool_traces = tool_traces
        self._last_stop_reason = stop_reason or StopReason.BUDGET_EXHAUSTED
        if step_records and step_records[-1].get("stop_reason") is None:
            step_records[-1]["stop_reason"] = self._last_stop_reason.value
        self._last_steps = list(step_records)
        receipt = self._last_action_receipt()
        if receipt is not None:
            return receipt
        return "本次处理已达到工具调用上限，已停止继续尝试。请补充必要信息或稍后重试。"

    def _skipped_trace(self, req: Request, name: str, tool_use_id: str, args: Any,
                       code: str, spec: Optional[AgentToolSpec]) -> Dict[str, Any]:
        """Trace a tool call the harness refused to execute (budget or loop)."""
        return {
            "request_id": req.request_id,
            "agent_type": self.agent_type.value,
            "tool_name": name,
            "risk_level": spec.risk_level.value if spec else "unknown",
            "tool_use_id": tool_use_id,
            "input": dict(args) if isinstance(args, dict) else args,
            "validated_input": None,
            "success": False,
            "result_success": False,
            "error_code": code,
            "error_type": "harness",
            "retryable": False,
            "latency_ms": 0.0,
            "attempts": 0,
            "timeout_s": None,
            "cached": False,
            "reranked": False,
            "rerank_status": None,
            "retrieval_status": None,
            "citations": [],
            "action_result": None,
            "handoff_result": None,
            "business_result": None,
            "retrieval_hits": None,
            "helper_result": None,
            "truncated": False,
            "error": ("重复调用已停止：同一工具与参数连续达到上限"
                      if code == "loop_detected" else "工具步数预算已用尽"),
        }

    def _last_action_receipt(self) -> Optional[str]:
        """Report every observed action, not just the most recent one (C03).

        A composite request can contain several business actions; a fallback
        receipt that only shows the last one can look like the whole request
        completed. Single-action text is kept byte-identical to the previous
        behaviour; multiple actions get one line each, in execution order.
        """
        lines: List[str] = []
        line_by_key: Dict[Any, int] = {}
        for trace in self._last_tool_traces:
            action = trace.get("action_result")
            if not isinstance(action, dict) or not action.get("status"):
                continue
            action_id = action.get("action_id")
            key = action_id or (trace.get("tool_name"), trace.get("tool_use_id"),
                                action["status"])
            line = self._action_receipt_line(trace, action)
            if not line:
                continue
            if key in line_by_key:
                if action.get("reused"):
                    lines[line_by_key[key]] = line
                continue
            line_by_key[key] = len(lines)
            lines.append(line)
        if not lines:
            return None
        if len(lines) == 1:
            return lines[0]
        return (f"本次共观察到 {len(lines)} 个状态变更动作：\n"
                + "\n".join(f"- {line}" for line in lines))

    @staticmethod
    def _action_receipt_line(trace: Dict[str, Any], action: Dict[str, Any]) -> Optional[str]:
        kind = "退款" if trace.get("tool_name") == "request_refund" else "取消订单"
        action_id = action.get("action_id") or "未生成"
        status = action["status"]
        if status == "completed":
            line = f"演示业务后端中的{kind}动作已完成。动作编号：{action_id}。"
        elif status == "awaiting_approval":
            line = f"{kind}请求已提交，正在等待审批；尚未执行。动作编号：{action_id}。"
        elif status == "rejected":
            line = (f"{kind}请求已被拒绝，未执行。原因代码："
                    f"{action.get('reason_code') or action.get('error_code') or 'unknown'}。"
                    f"动作编号：{action_id}。")
        elif status == "failed":
            line = (f"{kind}请求处理失败，不能视为已执行。错误代码："
                    f"{action.get('error_code') or 'unknown'}。动作编号：{action_id}。")
        else:
            return None
        if action.get("reused"):
            line += "（复用已有请求结果，未重复执行。）"
        return line

    @staticmethod
    def _block_type(block: Any) -> Optional[str]:
        if isinstance(block, dict):
            return block.get("type")
        return getattr(block, "type", None)

    @staticmethod
    def _block_value(block: Any, key: str) -> Any:
        if isinstance(block, dict):
            return block.get(key)
        return getattr(block, key, None)

    @staticmethod
    def _validate_tool_input(spec: AgentToolSpec, args: Any) -> None:
        validate_tool_input(spec.input_schema, args)

    def _build_system_prompt(self, req: Request) -> str:
        """把角色契约和动态 Skills 拼入 system prompt。"""
        profile_prompt = (
            f"\n\n[角色契约]\n"
            f"角色：{self.profile.role}\n"
            f"职责：{self.profile.mission}\n"
            f"处理流程：{' -> '.join(self.profile.workflow)}\n"
            f"可用输入：{'；'.join(self.profile.input_contract)}\n"
            f"输出要求：{'；'.join(self.profile.output_contract)}\n"
            f"升级条件：{'；'.join(self.profile.handoff_conditions) or '无，按通用客服规则处理'}\n"
            f"允许的数据/工具范围：{'、'.join(self.profile.tool_scope) or '仅使用当前请求上下文'}\n"
            "不要声称执行了未提供的查询、修改或退款操作；缺少证据时明确说明需要核验。"
        )
        base_prompt = f"{self.system_prompt}{profile_prompt}"
        if self._skill_manager is None:
            return base_prompt
        skill_prompt = self._skill_manager.prompt_for(req.message, self.agent_type.value)
        if not skill_prompt:
            return base_prompt
        return f"{base_prompt}\n\n[动态 Skills]\n{skill_prompt}"

    def _build_role_packet(self, req: Request) -> str:
        """给子 Agent 的确定性输入包；子类可补充领域字段。"""
        packet = {
            "agent_type": self.agent_type.value,
            "intent": req.intent.value if req.intent else None,
            "intent_group": req.intent_group,
            "urgency": req.urgency.name if req.urgency else None,
            "intent_confidence": round(req.intent_confidence, 4),
            "available_entities": req.entities or {},
        }
        return json.dumps(packet, ensure_ascii=False)

    def _needs_escalation(self, content: str) -> bool:
        """检测 Agent 是否建议升级（简单关键词检测）。"""
        keywords = ["转人工", "人工客服", "escalate", "specialist", "无法处理"]
        return any(kw in content for kw in keywords)


class GeneralAgent(BaseAgent):
    agent_type    = AgentType.GENERAL
    profile = AgentProfile(
        role="通用客服分诊与首轮接待",
        mission="快速回答基础问题，澄清不完整需求，并识别是否需要专业 Agent 或人工处理。",
        workflow=("复述诉求", "判断业务范围", "直接回答或补充必要信息", "给出下一步"),
        input_contract=("对话历史", "用户画像", "意图与紧急度", "知识库上下文"),
        output_contract=("先回应核心问题", "信息不足时只询问必要字段", "明确下一步和边界"),
        handoff_conditions=("涉及权限、资金、隐私或复杂投诉", "用户明确要求人工"),
        tool_scope=(
            "search_knowledge_base", "inspect_request_context", "suggest_required_fields",
            "get_product", "get_order", "get_shipment", "check_inventory", "get_refund_status",
            "request_refund", "request_cancel_order",
        ),
        temperature=0.3,
        max_tokens=900,
    )
    system_prompt = (
        "你是 CartCare 电商客服助手。友好、简洁地回答用户问题。"
        "如果问题超出你的能力范围，明确说明并建议转接专业客服。"
    )

    def _build_role_packet(self, req: Request) -> str:
        packet = json.loads(super()._build_role_packet(req))
        packet["triage_targets"] = ["technical", "billing", "escalation"]
        packet["response_mode"] = "answer_or_clarify"
        return json.dumps(packet, ensure_ascii=False)

    def get_tools(self) -> Dict[str, AgentToolSpec]:
        tools = super().get_tools()
        tools.update(general_tools())
        return tools


class TechnicalAgent(BaseAgent):
    agent_type    = AgentType.TECHNICAL
    profile = AgentProfile(
        role="技术故障诊断与排障",
        mission="基于错误码、环境和复现信息缩小根因范围，给出低风险、可验证的排查步骤。",
        workflow=("确认现象", "判断影响范围", "按网络/权限/配置/依赖排查", "给出验证方式", "判断升级条件"),
        input_contract=("错误码", "问题发生时间", "运行环境", "影响范围", "最近变更", "知识库上下文"),
        output_contract=("现象复述", "可能原因", "编号排查步骤", "验证结果", "需要补充的信息"),
        handoff_conditions=("生产大面积不可用", "数据丢失或权限异常", "需要后台日志、数据库或人工操作"),
        tool_scope=(
            "search_knowledge_base", "lookup_error_code", "build_diagnostic_plan",
            "get_product", "get_order", "get_shipment", "check_inventory", "get_refund_status",
            "request_refund", "request_cancel_order",
        ),
        temperature=0.1,
        max_tokens=1200,
    )
    system_prompt = (
        "你是技术支持专家。专注于：故障排查、错误诊断、系统配置。"
        "提供清晰的步骤化解决方案。遇到需要后台操作的问题，说明需要升级处理。"
    )

    def _build_role_packet(self, req: Request) -> str:
        packet = json.loads(super()._build_role_packet(req))
        packet["diagnostic_fields"] = {
            "error_codes": req.entities.get("error_code", []),
            "environment_hint": "请从用户消息和背景中确认设备、系统、版本、网络",
            "risk_boundary": "不得要求密码、验证码、完整密钥；不得建议破坏性操作",
        }
        return json.dumps(packet, ensure_ascii=False)

    def get_tools(self) -> Dict[str, AgentToolSpec]:
        tools = super().get_tools()
        tools.update(technical_tools())
        return tools


class BillingAgent(BaseAgent):
    agent_type    = AgentType.BILLING
    profile = AgentProfile(
        role="账单核验与售后处理",
        mission="区分扣款、退款、发票、订阅等资金场景，解释可判断事实，并明确核验和人工审核边界。",
        workflow=("确认账单场景", "收集必要核验字段", "区分订单/实付/退款金额", "说明处理路径与时效", "判断是否升级"),
        input_contract=("订单号", "金额与币种", "支付时间", "支付渠道", "用户期望", "知识库上下文"),
        output_contract=("需要核验的信息", "当前可判断内容", "下一步处理路径", "时效边界"),
        handoff_conditions=("实际退款或补偿", "重复扣款或支付成功但订单未生效", "发票作废/重开", "企业合同或大额订单"),
        tool_scope=(
            "search_knowledge_base", "check_billing_fields", "compare_amounts",
            "get_product", "get_order", "get_shipment", "check_inventory", "get_refund_status",
            "request_refund", "request_cancel_order",
        ),
        temperature=0.0,
        max_tokens=1100,
    )
    system_prompt = (
        "你是账单服务专家。专注于：账单查询、退款申请、发票问题、订阅管理。"
        "对财务问题保持准确和专业。涉及实际退款操作时，说明需要人工审核。"
    )

    def _build_role_packet(self, req: Request) -> str:
        packet = json.loads(super()._build_role_packet(req))
        packet["verification_fields"] = {
            "order_id": req.entities.get("order_id", []),
            "amount": req.entities.get("amount", []),
            "date": req.entities.get("date", []),
            "missing_fields": [
                field for field, values in (
                    ("订单号或交易号", req.entities.get("order_id", [])),
                    ("支付金额", req.entities.get("amount", [])),
                ) if not values
            ],
            "risk_boundary": "不得承诺退款成功、立即到账或直接修改账单",
        }
        return json.dumps(packet, ensure_ascii=False)

    def get_tools(self) -> Dict[str, AgentToolSpec]:
        tools = super().get_tools()
        tools.update(billing_tools())
        return tools


class EscalationAgent(BaseAgent):
    """人工升级节点。

    升级不是一个普通问答 Prompt：它应该生成标准化的交接信息并停止普通
    Agent 继续编造答案。生产环境可在这里接工单系统、人工队列或 Webhook。
    """

    agent_type = AgentType.ESCALATION
    profile = AgentProfile(
        role="人工升级与交接",
        mission="确认升级原因，整理已知上下文，告知用户下一步，不执行未经授权的业务操作。",
        workflow=("确认升级原因", "整理已知信息", "标记优先级", "生成交接摘要"),
        input_contract=("用户消息", "意图", "紧急度", "结构化实体", "对话背景"),
        output_contract=("升级原因", "已知信息摘要", "还需补充的信息", "保守的后续说明"),
        handoff_conditions=("用户明确要求人工", "紧急或高风险场景"),
        tool_scope=(
            "search_knowledge_base", "create_handoff_summary",
            "get_product", "get_order", "get_shipment", "check_inventory", "get_refund_status",
            "request_refund", "request_cancel_order",
        ),
        temperature=0.0,
        max_tokens=500,
    )
    system_prompt = "你负责客服人工升级交接，不要继续模拟已完成的后台操作。"

    def get_tools(self) -> Dict[str, AgentToolSpec]:
        tools = super().get_tools()
        tools.update(escalation_tools())
        return tools

    async def handle(self, req: Request) -> AgentResponse:
        t0 = time.monotonic()
        self.stats.total += 1
        intent = req.intent.value if req.intent else "unknown"
        urgency = req.urgency.name if req.urgency else "UNKNOWN"
        entities = json.dumps(req.entities or {}, ensure_ascii=False)
        content = (
            "我已将这个问题标记为人工升级处理。\n\n"
            f"升级原因：意图={intent}，紧急度={urgency}\n"
            f"已记录信息：{entities}\n"
            "请不要发送密码、短信验证码或完整支付凭证；人工客服会根据会话记录继续核验。"
        )
        ms = (time.monotonic() - t0) * 1000
        self.stats.success += 1
        self.stats.total_ms += ms
        return AgentResponse(
            agent_type=self.agent_type,
            content=content,
            success=True,
            latency_ms=ms,
            escalate=True,
            tools_used=[],
        )


class ResponseComposer:
    """多 Agent 汇总节点，统一主次、去重和输出边界。"""

    def __init__(self, client: AsyncAnthropic, model: str, skill_manager: Optional[Any] = None):
        self._client = client
        self._model = model
        self._skill_manager = skill_manager

    async def compose(self, req: Request, responses: List[AgentResponse]) -> str:
        successful = [response for response in responses if response.success and response.content.strip()]
        if not successful:
            return "抱歉，所有 Agent 均处理失败。"
        if len(successful) == 1:
            return successful[0].content

        evidence = "\n\n".join(
            f"[{response.agent_type.value} Agent 输出]\n{response.content}"
            for response in successful
        )
        prompt = (
            "你是客服 Response Composer，负责把多个专业 Agent 的结果合并成一条最终回复。\n"
            "要求：以主 Agent 的结论为主，按用户问题优先级组织内容；去掉重复和冲突表述；"
            "不能补造订单、退款、后台查询结果；如果结论冲突，明确说明需要核验；"
            "保留必要的排查步骤、核验字段和升级边界。只输出给用户看的中文回复，不要提及 Agent。\n\n"
            f"主 Agent：{successful[0].agent_type.value}\n"
            f"用户问题：{req.message}\n"
            f"候选结果：\n{evidence}"
        )
        if self._skill_manager is not None:
            skill = self._skill_manager.prompt_for(req.message, "general")
            if skill:
                prompt += f"\n\n[通用客服输出边界]\n{skill}"
        try:
            response = await self._client.messages.create(
                model=self._model,
                max_tokens=_env_int("CARTCARE_COMPOSER_MAX_TOKENS", 1000,
                                    "ECHOMIND_COMPOSER_MAX_TOKENS"),
                temperature=_env_float("CARTCARE_COMPOSER_TEMPERATURE", 0.1,
                                       "ECHOMIND_COMPOSER_TEMPERATURE"),
                messages=[{"role": "user", "content": prompt}],
            )
            content = extract_text_content(response.content).strip()
            if content:
                return content
        except Exception as ex:
            logger.warning("Response Composer 失败，使用确定性合并: %s", ex)

        # 汇总节点不可用时保留主次标签，避免丢失某个专业 Agent 的结论。
        return "\n\n".join(
            f"{response.content}" if index == 0 else f"补充说明：\n{response.content}"
            for index, response in enumerate(successful)
        )


# ── 编排器 ────────────────────────────────────────────────────────────────────

class AgentOrchestrator:
    """
    多 Agent 编排器。

    路由逻辑（三层）：
      1. 意图 → Agent 类型映射
      2. 同类多实例时按 routing_score() 选最优
      3. 专属 Agent 失败时降级到 GeneralAgent
    """

    # 意图 → Agent 类型的静态映射（路由表）
    _INTENT_ROUTING: Dict[IntentCategory, AgentType] = {
        IntentCategory.TECHNICAL:  AgentType.TECHNICAL,
        IntentCategory.TECHNICAL_LOGIN: AgentType.TECHNICAL,
        IntentCategory.TECHNICAL_CRASH: AgentType.TECHNICAL,
        IntentCategory.BILLING:    AgentType.BILLING,
        IntentCategory.REFUND:     AgentType.BILLING,
        IntentCategory.INVOICE:    AgentType.BILLING,
        IntentCategory.PAYMENT_ISSUE: AgentType.BILLING,
        IntentCategory.ACCOUNT:    AgentType.BILLING,
        IntentCategory.ACCOUNT_SECURITY: AgentType.BILLING,
        IntentCategory.ESCALATION: AgentType.ESCALATION,
        IntentCategory.HUMAN_HANDOFF: AgentType.ESCALATION,
        # 其余意图 → GENERAL（默认）
    }

    def __init__(
        self,
        api_key:  str,
        base_url: Optional[str] = None,
        model:    str = "claude-3-5-sonnet-20241022",
        skill_manager: Optional[Any] = None,
        rag_tool_manager: Optional[Any] = None,
    ):
        kwargs: Dict[str, Any] = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        client = AsyncAnthropic(**kwargs)

        self._intent_recognizer = IntentRecognizer(api_key=api_key, base_url=base_url, model=model)
        self._skill_manager = skill_manager
        self._composer = ResponseComposer(client, model, skill_manager)
        self._shared_tools: Dict[str, AgentToolSpec] = {}
        self._recent_tool_traces = deque(maxlen=_env_int(
            "CARTCARE_TOOL_TRACE_MAX", 200, "ECHOMIND_TOOL_TRACE_MAX"))

        # Agent 池：每种类型可有多个实例（水平扩展）
        self._pool: Dict[AgentType, List[BaseAgent]] = {
            AgentType.GENERAL: [self._make_agent(GeneralAgent, client, model, skill_manager)],
            AgentType.TECHNICAL: [self._make_agent(TechnicalAgent, client, model, skill_manager)],
            AgentType.BILLING: [self._make_agent(BillingAgent, client, model, skill_manager)],
            AgentType.ESCALATION: [self._make_agent(EscalationAgent, client, model, skill_manager)],
        }
        self.set_shared_tools(build_shared_rag_tools(rag_tool_manager))

    @staticmethod
    def _make_agent(
        agent_cls: type[BaseAgent],
        client: AsyncAnthropic,
        default_model: str,
        skill_manager: Optional[Any],
    ) -> BaseAgent:
        """按角色创建 Agent，并允许用环境变量覆盖该角色的模型。

        可使用更强模型，通用接待可使用更快模型，升级节点本身不需要调用 LLM。
        """
        profile = agent_cls.profile
        role = agent_cls.agent_type.value.upper()
        model = (os.getenv(f"CARTCARE_{role}_MODEL")
                 or os.getenv(f"ECHOMIND_{role}_MODEL", "")).strip() or profile.model
        configured_profile = replace(profile, model=model) if model else profile
        return agent_cls(client, default_model, skill_manager, profile=configured_profile)

    def set_skill_manager(self, skill_manager: Optional[Any]) -> None:
        """更新 SkillManager 引用，供运行时重载或测试替换使用。"""
        self._skill_manager = skill_manager
        self._composer._skill_manager = skill_manager
        for agents in self._pool.values():
            for agent in agents:
                agent._skill_manager = skill_manager

    def set_shared_tools(self, tools: Optional[Dict[str, AgentToolSpec]]) -> None:
        """更新所有 Agent 共享的工具白名单。"""
        self._shared_tools = dict(tools or {})
        for agents in self._pool.values():
            for agent in agents:
                agent.set_shared_tools(self._shared_tools)

    async def recognize_intent(
        self,
        message: str,
        history: Optional[List[Dict[str, str]]] = None,
    ):
        """对外暴露意图识别，供 API 层先判断是否需要 RAG 等前置能力。"""
        return await self._intent_recognizer.recognize(message, history=history)

    def _record_tool_trace(self, result: OrchestratorResult) -> None:
        trace = {
            "request_id": result.request_id,
            "timestamp": datetime.now().isoformat(),
            "intent": result.intent.value if result.intent else None,
            "primary_agent": result.primary_agent.value if result.primary_agent else None,
            "supporting_agents": [agent.value for agent in result.supporting_agents],
            "tools_used": list(result.tools_used),
            "tool_calls": list(result.tool_traces),
            "escalated": result.escalated,
            "latency_ms": round(result.latency_ms, 1),
        }
        self._recent_tool_traces.append(trace)

    def get_tool_trace(self, request_id: str) -> Optional[Dict[str, Any]]:
        for trace in reversed(self._recent_tool_traces):
            if trace.get("request_id") == request_id:
                return trace
        return None

    def get_recent_tool_traces(self, limit: int = 20) -> List[Dict[str, Any]]:
        if not self._recent_tool_traces:
            return []
        limit = max(1, min(int(limit or 20), len(self._recent_tool_traces)))
        return list(reversed(list(self._recent_tool_traces)[-limit:]))

    # ── 主入口 ────────────────────────────────────────────────────────────────

    async def run(self, req: Request) -> OrchestratorResult:
        """
        处理一次请求的完整流程：
          意图识别 → 路由选 Agent → 执行 → 检查升级 → 返回结果
        """
        t0 = time.monotonic()

        # 1. 意图识别（如果调用方已识别则跳过）
        if req.intent is None:
            intent_result = await self._intent_recognizer.recognize(req.message, history=req.history)
            req.intent  = intent_result.intent
            req.intent_group = intent_result.intent_group
            req.urgency = intent_result.urgency
            req.intent_confidence = intent_result.confidence

        if self._needs_clarification(req):
            result = OrchestratorResult(
                request_id=req.request_id,
                response="我还不能确定您要处理的是哪类问题。请补充一下是订单物流、退款账单、账户资料，还是技术故障？",
                agent_type=AgentType.GENERAL,
                intent=req.intent,
                escalated=False,
                latency_ms=(time.monotonic() - t0) * 1000,
                agent_types=[AgentType.GENERAL],
                primary_agent=AgentType.GENERAL,
                routing_reason="低置信度 OTHER 意图，先澄清用户需求",
                routing_confidence=req.intent_confidence,
            )
            self._record_tool_trace(result)
            return result

        # 复杂问题自动并行协作，例如同一句同时涉及登录故障和扣款/退款。
        decision = self._route_decision(req)
        if decision.multi_agent:
            return await self.run_parallel(req, decision)

        # 2. 执行主 Agent（含降级）
        response = await self._execute(req, decision.primary_agent)

        # 4. 升级检查
        escalated = False
        if response.escalate or req.urgency == UrgencyLevel.CRITICAL or req.intent in (
            IntentCategory.ESCALATION,
            IntentCategory.HUMAN_HANDOFF,
        ):
            escalated = True
            logger.warning(f"请求 {req.request_id} 触发升级: urgency={req.urgency}")
            # 生产环境：此处创建工单、通知人工客服

        result = OrchestratorResult(
            request_id=req.request_id,
            response=response.content,
            agent_type=response.agent_type,
            intent=req.intent,
            escalated=escalated,
            latency_ms=(time.monotonic() - t0) * 1000,
            agent_types=[response.agent_type],
            primary_agent=decision.primary_agent,
            supporting_agents=[],
            tools_used=list(response.tools_used),
            tool_traces=list(response.tool_traces),
            routing_reason=decision.reason,
            routing_confidence=decision.confidence,
        )
        self._record_tool_trace(result)
        return result

    async def run_parallel(self, req: Request, decision: RoutingDecision) -> OrchestratorResult:
        """
        并行派发给多个 Agent，合并结果。
        适用于复杂问题（如同时涉及技术和账单）。
        """
        t0 = time.monotonic()
        agent_types = decision.agent_types
        tasks = [self._execute(req, at) for at in agent_types]
        responses = await asyncio.gather(*tasks, return_exceptions=True)

        valid_responses = [r for r in responses if isinstance(r, AgentResponse)]
        combined = await self._composer.compose(req, valid_responses)
        escalated = any(isinstance(r, AgentResponse) and r.escalate for r in responses)
        tools_used = list(dict.fromkeys(
            tool_name
            for response in valid_responses
            for tool_name in response.tools_used
        ))
        tool_traces = [
            trace
            for response in valid_responses
            for trace in response.tool_traces
        ]
        result = OrchestratorResult(
            request_id=req.request_id,
            response=combined,
            agent_type=decision.primary_agent,
            intent=req.intent,
            escalated=escalated,
            latency_ms=(time.monotonic() - t0) * 1000,
            agent_types=[
                r.agent_type for r in responses
                if isinstance(r, AgentResponse) and r.success
            ] or agent_types,
            primary_agent=decision.primary_agent,
            supporting_agents=decision.supporting_agents,
            tools_used=tools_used,
            tool_traces=tool_traces,
            routing_reason=decision.reason,
            routing_confidence=decision.confidence,
        )
        self._record_tool_trace(result)
        return result

    # ── 路由逻辑 ──────────────────────────────────────────────────────────────

    def _route(self, intent: Optional[IntentCategory], urgency: Optional[UrgencyLevel]) -> AgentType:
        """
        三层路由决策：
          1. 意图映射
          2. 紧急度覆盖（CRITICAL 直接升级）
          3. 默认 GENERAL
        """
        if urgency == UrgencyLevel.CRITICAL:
            return AgentType.ESCALATION

        if intent and intent in self._INTENT_ROUTING:
            target = self._INTENT_ROUTING[intent]
            # 如果目标类型有可用实例则使用，否则降级
            if target in self._pool and self._pool[target]:
                return target

        return AgentType.GENERAL

    def _route_decision(self, req: Request) -> RoutingDecision:
        """
        结构化路由决策。

        先处理紧急/转人工，再用领域分数决定主 Agent 和辅助 Agent。
        这样可以表达“主处理 + 辅助诊断”，避免关键词命中后无主次地拼接。
        """
        if req.urgency == UrgencyLevel.CRITICAL:
            return RoutingDecision(
                primary_agent=AgentType.ESCALATION,
                reason="紧急度为 CRITICAL，触发升级路由",
                confidence=1.0,
            )

        if req.intent in (IntentCategory.ESCALATION, IntentCategory.HUMAN_HANDOFF):
            return RoutingDecision(
                primary_agent=AgentType.ESCALATION,
                reason=f"意图为 {req.intent.value if req.intent else 'unknown'}，触发升级路由",
                confidence=max(req.intent_confidence, 0.8),
            )

        scores = self._domain_scores(req)
        available_scores = {
            agent_type: score
            for agent_type, score in scores.items()
            if agent_type == AgentType.GENERAL or self._pool.get(agent_type)
        }
        if not available_scores:
            return RoutingDecision(
                primary_agent=AgentType.GENERAL,
                reason="无可用专属 Agent，降级到 GeneralAgent",
                confidence=0.1,
            )

        ordered = sorted(available_scores.items(), key=lambda item: item[1], reverse=True)
        primary_agent, primary_score = ordered[0]

        collaboration_targets = self._collaboration_targets(req)
        supporting_agents = [
            agent_type
            for agent_type in collaboration_targets
            if agent_type != primary_agent and agent_type in available_scores
        ]

        if not supporting_agents:
            supporting_agents = [
                agent_type
                for agent_type, score in ordered[1:]
                if agent_type != AgentType.GENERAL
                and score >= 0.45
                and score >= primary_score * 0.55
            ]

        reason = self._routing_reason(req, available_scores, primary_agent, supporting_agents)
        return RoutingDecision(
            primary_agent=primary_agent,
            supporting_agents=supporting_agents,
            reason=reason,
            confidence=round(min(primary_score, 1.0), 3),
        )

    def _domain_scores(self, req: Request) -> Dict[AgentType, float]:
        """按意图、关键词和实体为各领域 Agent 打分。"""
        msg = req.message.lower()
        scores = {
            AgentType.GENERAL: 0.1,
            AgentType.TECHNICAL: 0.0,
            AgentType.BILLING: 0.0,
        }

        if req.intent in (
            IntentCategory.QUERY,
            IntentCategory.ORDER_STATUS,
            IntentCategory.LOGISTICS,
            IntentCategory.REQUEST,
            IntentCategory.COMPLAINT,
            IntentCategory.GREETING,
            IntentCategory.FEEDBACK,
            IntentCategory.OTHER,
        ):
            scores[AgentType.GENERAL] += 0.55

        if req.intent in (
            IntentCategory.TECHNICAL,
            IntentCategory.TECHNICAL_LOGIN,
            IntentCategory.TECHNICAL_CRASH,
        ):
            scores[AgentType.TECHNICAL] += 0.75

        if req.intent in (
            IntentCategory.BILLING,
            IntentCategory.ACCOUNT,
            IntentCategory.ACCOUNT_SECURITY,
            IntentCategory.REFUND,
            IntentCategory.INVOICE,
            IntentCategory.PAYMENT_ISSUE,
        ):
            scores[AgentType.BILLING] += 0.75

        technical_kws = ["崩溃", "报错", "error", "crash", "无法登录", "登录失败", "500", "401", "验证码"]
        billing_kws = ["退款", "退货", "扣款", "发票", "账单", "支付", "订阅", "refund", "invoice", "多扣"]
        general_kws = ["订单", "物流", "快递", "配送", "会员", "积分", "咨询", "帮助"]

        technical_hits = sum(1 for kw in technical_kws if kw in msg)
        billing_hits = sum(1 for kw in billing_kws if kw in msg)
        general_hits = sum(1 for kw in general_kws if kw in msg)

        scores[AgentType.TECHNICAL] += min(0.45, technical_hits * 0.18)
        scores[AgentType.BILLING] += min(0.45, billing_hits * 0.18)
        scores[AgentType.GENERAL] += min(0.35, general_hits * 0.12)

        entities = req.entities or {}
        if entities.get("error_code"):
            scores[AgentType.TECHNICAL] += 0.2
        if entities.get("amount"):
            scores[AgentType.BILLING] += 0.15
        if entities.get("order_id"):
            scores[AgentType.GENERAL] += 0.1

        return {agent_type: round(score, 3) for agent_type, score in scores.items()}

    @staticmethod
    def _routing_reason(
        req: Request,
        scores: Dict[AgentType, float],
        primary_agent: AgentType,
        supporting_agents: List[AgentType],
    ) -> str:
        score_text = ", ".join(
            f"{agent_type.value}={score:.2f}"
            for agent_type, score in sorted(scores.items(), key=lambda item: item[1], reverse=True)
        )
        support_text = ", ".join(agent.value for agent in supporting_agents) or "none"
        intent = req.intent.value if req.intent else "unknown"
        return (
            f"intent={intent}, group={req.intent_group or 'unknown'}, "
            f"primary={primary_agent.value}, supporting={support_text}, scores=[{score_text}]"
        )

    def _collaboration_targets(self, req: Request) -> List[AgentType]:
        """
        判断是否需要多个 Agent 并行协作。

        意图识别通常只返回一个主意图；这里用领域关键词补充检测复合问题，
        例如"登录报错且被重复扣款"需要技术和账单 Agent 同时处理。
        """
        msg = req.message.lower()
        targets: List[AgentType] = []

        technical_kws = ["崩溃", "报错", "error", "crash", "无法登录", "登录失败", "500", "401"]
        billing_kws = ["退款", "扣款", "发票", "账单", "支付", "订阅", "refund", "invoice"]

        if req.intent in (
            IntentCategory.TECHNICAL,
            IntentCategory.TECHNICAL_LOGIN,
            IntentCategory.TECHNICAL_CRASH,
        ) or any(kw in msg for kw in technical_kws):
            targets.append(AgentType.TECHNICAL)
        if req.intent in (
            IntentCategory.BILLING,
            IntentCategory.ACCOUNT,
            IntentCategory.ACCOUNT_SECURITY,
            IntentCategory.REFUND,
            IntentCategory.INVOICE,
            IntentCategory.PAYMENT_ISSUE,
        ) or any(kw in msg for kw in billing_kws):
            targets.append(AgentType.BILLING)

        # 保持顺序去重，并只返回当前有实例的 Agent 类型。
        deduped = list(dict.fromkeys(targets))
        return [agent_type for agent_type in deduped if self._pool.get(agent_type)]

    @staticmethod
    def _needs_clarification(req: Request) -> bool:
        """低置信度且无明确意图时，先追问，避免误路由。"""
        if req.intent != IntentCategory.OTHER:
            return False
        text = (req.message or "").strip()
        if len(text) <= 2:
            return False
        return req.intent_confidence < 0.5

    def _best_agent(self, agent_type: AgentType) -> Optional[BaseAgent]:
        """
        性能路由：从同类 Agent 中选 routing_score() 最高的。
        这是"基于在线表现动态调整路由"的核心。
        """
        agents = self._pool.get(agent_type, [])
        if not agents:
            return None
        return max(agents, key=lambda a: a.stats.routing_score())

    async def _execute(self, req: Request, agent_type: AgentType) -> AgentResponse:
        """执行 Agent，失败时降级到 GeneralAgent。"""
        agent = self._best_agent(agent_type)
        if agent is None:
            agent = self._best_agent(AgentType.GENERAL)
        if agent is None:
            return AgentResponse(
                agent_type=AgentType.GENERAL,
                content="服务暂时不可用，请稍后重试。",
                success=False,
            )

        response = await agent.handle(req)

        # 专属 Agent 失败时降级到 GeneralAgent
        if not response.success and agent_type not in (AgentType.GENERAL, AgentType.ESCALATION):
            logger.warning(f"{agent_type.value} 失败，降级到 GeneralAgent")
            fallback = self._best_agent(AgentType.GENERAL)
            if fallback:
                response = await fallback.handle(req)

        return response

    # ── 统计（供 Monitor 读取）────────────────────────────────────────────────

    def get_stats(self) -> Dict[str, Any]:
        result = {}
        for agent_type, agents in self._pool.items():
            for i, agent in enumerate(agents):
                key = f"{agent_type.value}_{i}"
                result[key] = {
                    "total":        agent.stats.total,
                    "success_rate": round(agent.stats.success_rate, 3),
                    "avg_ms":       round(agent.stats.avg_ms, 1),
                    "monitor_penalty": round(agent.stats.monitor_penalty, 3),
                    "routing_score": round(agent.stats.routing_score(), 3),
                    "role": agent.profile.role,
                    "workflow": list(agent.profile.workflow),
                    "tool_scope": list(agent.profile.tool_scope),
                    "available_tools": list(agent.get_tools()),
                    "model": agent._model,
                }
        return result

    def update_routing_penalties(self, penalties: Dict[str, float]) -> None:
        """
        接收 Monitor 的在线表现反馈，动态调整路由惩罚项。

        penalties 的 key 使用 get_stats() 中的 agent key，例如 technical_0。
        """
        for agent_type, agents in self._pool.items():
            for i, agent in enumerate(agents):
                key = f"{agent_type.value}_{i}"
                penalty = penalties.get(key, 0.0)
                agent.stats.monitor_penalty = min(max(penalty, 0.0), 0.9)
