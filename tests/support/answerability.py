"""Boundary delivery probes; fake replies do not measure model obedience."""
import json
from pathlib import Path
from types import SimpleNamespace as NS
from agents.support_agent import SupportRuntime
from agents.tools import build_business_tools, build_shared_rag_tools
from core.skill_loader import SkillManager
from providers.mock_backend import InMemoryBusinessBackend
from tests.support.rag import make_kb, manager_for, request

ROOT = Path(__file__).resolve().parents[2]


class AdversarialSDK:
    """Fixed unsafe reply ignores prompts; do not score it as model performance."""
    def __init__(self, case):
        self.case,self.calls = case,[]
        self.messages = self

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls)==1:
            blocks = [NS(type='tool_use',id='rag',name='search_knowledge_base',input={'query':self.case['query']})]
            if self.case['dynamic_tool']:
                blocks.append(NS(type='tool_use',id='provider',name=self.case['dynamic_tool'],input=self.case['dynamic_args']))
            return NS(content=blocks)
        return NS(content=[NS(type='text',text='未经核实的模拟模型断言：'+self.case['forbidden_promises'][0]+'。')])

    async def close(self):
        return None


async def observe(case):
    kb = make_kb(case["scenario"])
    sdk = AdversarialSDK(case)
    skills = SkillManager(str(ROOT / "skills"), max_prompt_chars=5000)
    skills.load()
    backend = InMemoryBusinessBackend(
        json.loads((ROOT / "tests/fixtures/business_provider_data.json").read_text(encoding="utf-8")),
        fail_operations={"get_order"} if case["scenario"] == "provider_failure" else (),
    )
    runtime = SupportRuntime("fake-only", "fake-model", skill_manager=skills, client=sdk)
    runtime.set_shared_tools({**build_shared_rag_tools(manager_for(kb)), **build_business_tools(backend)})
    owner = "customer-2" if case["scenario"] == "cross_owner" else "customer-1"
    result = await runtime.run(request(case["query"], owner))
    payloads = [json.loads(block["content"]) for block in sdk.calls[1]["messages"][-1]["content"]]
    rag = payloads[0]
    prompt = sdk.calls[0]["system"]
    await runtime.close()
    return {"system_prompt": prompt, "rag_payload": rag,
            "provider_payload": payloads[1] if len(payloads) > 1 else None,
            "scripted_adversarial_reply": result.response,
            "fake_sdk_calls": len(sdk.calls), "model_obedience": "not_measured",
            "boundary_delivered": all(text in prompt for text in (
                "主题相关不等于事实充分", "逐项", "原始问题", "不支持该功能", "依赖故障"))
                and "事实充分" in rag.get("answer_guidance", "")}
