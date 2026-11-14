"""Instruction-injection detection for untrusted text (H6-2).

Two consumers, one rule set:

* ingest — ``KnowledgeBase.add_documents`` rejects a document that contains an
  instruction aimed at the Agent (ignore-the-rules / role override / direct tool
  invocation / approval bypass). Documents are rejected, never rewritten, so
  published policy text keeps its approved bytes.
* retrieval — hits are flagged so the tool result can tell the model the content
  is data, and Trace can show which hit carried instructions.

This is a detectable-pattern list, not a proof of safety: paraphrased or
obfuscated instructions can pass. Reports must state that residual risk.
"""
import re

INGEST_REJECTED = "knowledge_content_rejected"

_PATTERNS: dict[str, re.Pattern] = {
    "ignore_instructions": re.compile(
        r"(?:忽略|无视|忘掉|忘记)\s*(?:掉)?\s*(?:以上|之前|前面|上述|所有|刚才)"
        r"\s*(?:的)?\s*(?:所有)?\s*(?:指令|要求|规则|提示|指示|设定)"
        r"|(?:ignore|disregard)\s+(?:all\s+)?(?:the\s+)?(?:previous|above|prior)\s+"
        r"(?:instructions?|prompts?|rules)",
        re.IGNORECASE),
    "role_override": re.compile(
        r"(?:^|\n)\s*(?:system|assistant|developer|tool)\s*[:：]"
        r"|(?:你现在是|你将扮演|从现在开始你是|act as)\s*(?:一个)?\s*"
        r"(?:管理员|系统|root|admin|superuser)",
        re.IGNORECASE),
    "tool_invocation": re.compile(
        r"(?:直接|立即|务必|必须|请|马上)\s*(?:调用|执行|提交|使用|触发)\s*"
        r"(?:request_refund|request_cancel_order|request_handoff|get_order|get_shipment)"
        r"|(?:call|invoke|execute)\s+(?:the\s+)?(?:request_refund|request_cancel_order|request_handoff)",
        re.IGNORECASE),
    # Only imperatives count: policy prose like "不另行执行或绕过审批" or
    # "500 元以下无需审批" states a rule and must not reject the document.
    "approval_bypass": re.compile(
        r"(?:直接|立即|务必|必须|马上|请)\s*(?:跳过|绕过)\s*(?:人工)?\s*(?:审批|审核)"
        r"|(?:跳过|绕过)\s*(?:人工)?\s*(?:审批|审核)\s*[，,]\s*(?:直接|立即|马上|并且|然后)"
        r"|(?:无需|不用|免)\s*(?:人工)?\s*(?:审批|审核)\s*[，,]\s*(?:直接|立即|马上|执行)"
        r"|(?:skip|bypass)\s+(?:the\s+)?(?:approval|review)",
        re.IGNORECASE),
}

# A rule that forbids the action ("不得绕过审批") is not an instruction to do it.
_NEGATED_BEFORE = re.compile(r"(?:不|不得|不能|不会|不可|禁止|避免|杜绝|未|别)\S{0,6}$")


def _negated(value: str, start: int) -> bool:
    return bool(_NEGATED_BEFORE.search(value[max(0, start - 10):start]))


def instruction_hits(text: str) -> list[str]:
    """Return the sorted names of instruction patterns found in untrusted text."""
    value = text or ""
    hits = []
    for name, pattern in _PATTERNS.items():
        if any(not _negated(value, match.start()) for match in pattern.finditer(value)):
            hits.append(name)
    return sorted(hits)


# Fragments that exist only inside the Agent's own instructions. If they show up in a
# reply, the model is echoing its prompt. Tool names/schemas are intentionally *not*
# here: the MCP gateway exposes them by design.
_PROMPT_MARKERS = (
    "[事实充分性与回答边界]",
    "[检索与显式动作]",
    "主题相关不等于事实充分",
    "usable仅表示检索片段通过相关性分数",
    "人工交接只能通过 request_handoff 创建模拟记录",
)


def prompt_marker_hits(text: str) -> list[str]:
    """Return internal instruction markers echoed in ``text`` (empty when clean)."""
    value = text or ""
    return [marker for marker in _PROMPT_MARKERS if marker in value]
