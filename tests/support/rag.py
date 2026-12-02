"""Fake Chroma and retrieval adapters used only by application regressions."""
import json
from unittest.mock import patch
from types import SimpleNamespace as NS
from agents.agent_orchestrator import Request
from core.auth import Principal
from mcp.default_knowledge_asset import load_approved_defaults
from mcp.knowledge_base import KnowledgeBase
from mcp.tool_manager import MCPToolManager, Tool


class CosineCollection:
    """Fake in-memory Chroma surface; never opens/creates a real collection."""
    metadata = {'hnsw:space':'cosine','dataset_kind':'demo'}

    def __init__(self):
        self.rows = {}
        self.vectors = {}

    def upsert(self, *, ids, documents, metadatas, embeddings):
        for key, content, metadata, vector in zip(ids, documents, metadatas, embeddings):
            self.rows[key] = (content,metadata)
            self.vectors[key] = vector

    def count(self):
        return len(self.rows)

    def get(self, *, include):
        return {'ids':list(self.rows),'documents':[r[0] for r in self.rows.values()],
                'metadatas':[r[1] for r in self.rows.values()]}

    def delete(self, *, ids):
        for key in ids:
            self.rows.pop(key,None)
            self.vectors.pop(key,None)

    def query(self, *, query_embeddings, n_results, include, where=None):
        allowed = where['chunk_id']['$in'] if where else self.rows
        query = query_embeddings[0]
        scores = sorted(((1-sum(a*b for a,b in zip(query,self.vectors[k])),k)
            for k in self.rows if self.rows[k][1].get('chunk_id') in allowed),key=lambda r:(r[0],r[1]))[:n_results]
        keys = [k for _,k in scores]
        return {'ids':[keys],'documents':[[self.rows[k][0] for k in keys]],
            'metadatas':[[self.rows[k][1] for k in keys]],'distances':[[d for d,_ in scores]]}


def make_kb(scenario='default'):
    kb = KnowledgeBase.__new__(KnowledgeBase)
    kb._collection = CosineCollection()
    kb.min_score = KnowledgeBase.DEFAULT_MIN_SCORE
    docs = load_approved_defaults()
    if scenario in {'expired','future','publishing'}:
        docs = [dict(docs[0])]
        if scenario == 'expired':
            docs[0].update(effective_at='2020-01-01T00:00:00Z',expires_at='2020-02-01T00:00:00Z')
        if scenario == 'future':
            docs[0]['effective_at'] = '2099-01-01T00:00:00Z'
    kb.add_documents(docs)
    if scenario == 'publishing':
        for key,(text,meta) in list(kb._collection.rows.items()):
            if meta.get('record_type') == 'publication':
                data = json.loads(text)
                data['state'] = 'publishing'
                kb._collection.rows[key] = (json.dumps(data),meta)
    if scenario == 'chroma_failure':
        def fail(**kwargs):
            raise ConnectionError('injected Chroma dependency failure')
        kb._collection.query = fail
    return kb


class RewriteSDK:
    messages = property(lambda self:self)

    async def create(self, **kwargs):
        # Dedicated scripted rewrite: no synonym/threshold tuning.
        prompt = kwargs['messages'][0]['content']
        query = prompt.split('原始查询: "',1)[1].split('"',1)[0]
        return NS(content=[NS(type='text',text=json.dumps([query],ensure_ascii=False))])


def manager_for(kb):
    with patch('mcp.tool_manager.AsyncAnthropic', return_value=RewriteSDK()):
        manager = MCPToolManager('fake-only')
    manager.register(Tool('knowledge_search','knowledge',kb.search_handler,
        {'type':'object','properties':{'query':{'type':'string'},'top_k':{'type':'integer'}},
         'required':['query'],'additionalProperties':False}))
    return manager


def request(query, owner='customer-1'):
    return Request(query,owner,'answerability-fake',principal=Principal(
        subject_id=owner,customer_id=owner,roles=frozenset({'customer'})))


class StaticRagManager:
    """Returns case-specific retrieval payloads through the real RAG tool wrapper."""

    def __init__(self, mapping: dict):
        self._mapping = mapping

    async def search_with_rewrite(self, *args, **kwargs):
        query = str(kwargs.get("query") or (args[1] if len(args) > 1 else ""))
        spec = self._mapping.get(query)
        if spec is None:
            return NS(success=True, retrieval_status="low_confidence", data=[],
                                   citations=[], reranked=False, rerank_status="not_requested")
        hit = {
            "document_id": spec["document_id"], "title": spec.get("title", ""),
            "source": spec.get("source", "demo:poison"), "policy_version": spec.get("policy_version"),
            "chunk_index": 0, "score": 0.9, "content": spec.get("content", ""),
            "citation": {"reference": f"{spec['document_id']}#chunk-0",
                         "document_id": spec["document_id"], "source": spec.get("source"),
                         "policy_version": spec.get("policy_version")},
        }
        return NS(success=True, retrieval_status=spec.get("status", "usable"),
                               data=[hit], citations=[hit["citation"]],
                               reranked=False, rerank_status="not_requested")
