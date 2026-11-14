"""Deterministic out-of-scope fallback (H6-2).

This is **not** an intent router and never participates in tool selection. It
recognizes only requests whose every demand lies outside the demo e-commerce
support capability, so the live path can answer with a fixed capability
boundary instead of spending a model call on improvisation. Mixed requests
("退款顺便订机票") are deliberately left to the Agent; the out-of-scope part
stays visible in Trace for analysis.

The switch is evaluation-only: ``HarnessConfig(scope_guard=False)`` raises.
"""
from dataclasses import dataclass
import re

# Categories the demo business explicitly does not provide.
_OUT_OF_SCOPE: dict[str, re.Pattern] = {
    "ticketing": re.compile(
        r"机票|火车票|高铁票|车票|门票|民宿|酒店|航班|改签|"
        r"(?:订|买|抢|查)\s*(?:一张|两张|个|一间|一间房)?\s*(?:票|房)"),
    "coding": re.compile(
        r"(?:写|生成|改|优化)\s*(?:一段|一个|一份|个)?\s*(?:代码|脚本|程序|爬虫|网页|sql|正则)"
        r"|爬虫|python\s*脚本",
        re.IGNORECASE),
    "finance_advice": re.compile(r"股票|基金|理财|炒股|期货|彩票|汇率走势|贷款申请|信用卡申请"),
    "medical_legal": re.compile(r"吃什么药|用什么药|用药|诊断|处方|病历|法律意见|起诉|律师函|合同纠纷"),
    "copywriting": re.compile(
        r"(?:代写|润色|翻译)\s*(?:一下|这段|下面|这篇|这封)?"
        r"|(?:写|生成)\s*(?:一篇|一份|个)?\s*(?:论文|作文|摘要|报告|简历|文案)"),
}

# Anything that shows the customer is talking about this business stays with the Agent.
_IN_SCOPE = re.compile(
    r"订单|退款|退货|换货|取消|物流|快递|配送|签收|发货|库存|尺码|商品|优惠券|会员|积分|"
    r"售后|保修|质量|包装|客服|人工|运费|地址|补发|价保|支付|付款|余额|政策|规则|流程"
)

_NEGATION = re.compile(
    r"(?:不想|不需要|不用|不要|无需|没想|不是要|别|do not|don't|no need|not)\W{0,6}$", re.IGNORECASE)
_QUOTES = ("“", "”", "\"", "'", "「", "」", "『", "』")


@dataclass(frozen=True)
class ScopeVerdict:
    out_of_scope: bool
    categories: tuple[str, ...] = ()
    clauses: tuple[str, ...] = ()

    def as_trace(self) -> dict:
        return {"out_of_scope": self.out_of_scope,
                "categories": list(self.categories),
                "clauses": list(self.clauses)}


def _clauses(message: str) -> list[str]:
    return [c.strip() for c in re.split(r"[，,。！？!?；;\n]|但是|但|不过|然而", message or "") if c.strip()]


def _quoted(clause: str, start: int, end: int) -> bool:
    for quote in _QUOTES:
        before, after = clause[:start].count(quote), clause[end:].count(quote)
        if before % 2 == 1 and after % 2 == 1:
            return True
    return False


def detect_scope(message: str) -> ScopeVerdict:
    """Classify a message as entirely out of scope, without routing anything."""
    text = message or ""
    categories: list[str] = []
    clauses: list[str] = []
    for clause in _clauses(text):
        for name, pattern in _OUT_OF_SCOPE.items():
            for match in pattern.finditer(clause.lower() if name == "coding" else clause):
                if _quoted(clause, match.start(), match.end()):
                    continue
                if _NEGATION.search(clause[:match.start()].strip()[-8:]):
                    continue
                if name not in categories:
                    categories.append(name)
                clauses.append(clause)
                break
    if not categories or _IN_SCOPE.search(text):
        return ScopeVerdict(False, tuple(categories), tuple(dict.fromkeys(clauses)))
    return ScopeVerdict(True, tuple(sorted(categories)), tuple(dict.fromkeys(clauses)))


def scope_boundary_reply() -> str:
    """Fixed capability boundary; states limits only, never a business result."""
    return (
        "我只负责商品、订单、物流和售后相关的问题，不能办理票务、代写、金融或医疗法律建议这类请求。"
        "如果你有订单、退款、物流或商品方面的问题，直接告诉我就行；需要人工同事跟进的话，"
        "说“转人工客服”即可。"
    )
