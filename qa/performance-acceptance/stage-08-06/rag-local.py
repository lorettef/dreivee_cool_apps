"""Exercise local RAG planning/cache paths with a deterministic embedding test double."""
import json
import os
import resource
import time
from statistics import median
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import django

assert os.environ.get("DJANGO_PRODUCTION", "") in ("", "0")
assert os.environ.get("DRIVEE_AI_LIVE_EGRESS", "0") == "0"
django.setup()
from django.conf import settings
from django.utils import timezone
from redis import Redis
from voice.rag import cache as cache_module, service
from voice.rag.models import RagDocument, RagEmbedding

client = Redis.from_url(settings.REDIS_URL, socket_connect_timeout=.2, socket_timeout=.2)
namespace = f"drivee:qa:rag8:{uuid4()}:"
session = uuid4()
now = timezone.now()
qa_document = SimpleNamespace(id=1, source_id=1, source=SimpleNamespace(revision=1, last_success_at=now),
                              event_id=None, title="Контрольный концерт", venue="Зал", district="Центр",
                              source_url="https://example.invalid", starts_at=None, ends_at=None)


class Repository:
    def __init__(self):
        self.candidate_limits = []
        self.semantic_calls = 0

    def candidates(self, *, filters, limit):
        self.candidate_limits.append(limit)
        return [qa_document]

    def semantic(self, vector, **params):
        self.semantic_calls += 1
        assert params["candidate_limit"] == 200 and params["result_limit"] == 5
        return [SimpleNamespace(document=SimpleNamespace(id="1"), score=0.5)]


class LocalEmbeddings:
    calls = 0
    def embed_documents(self, documents):
        self.calls += 1
        return [SimpleNamespace(vector=[0.0] * 512)]


repo, embed = Repository(), LocalEmbeddings()
adapter = cache_module.RagCache(client)
cpu = time.process_time()
result = {"documents":RagDocument.objects.count(), "saved_embeddings":RagEmbedding.objects.count()}
with patch.dict(os.environ, {"DRIVEE_RAG_ENABLED":"1","DRIVEE_RAG_DEBUG":"1"}), \
        patch.object(cache_module, "PREFIX", namespace), \
        patch.object(service, "get_context", return_value=SimpleNamespace(selected_event_id=None)):
    try:
        assert service.retrieve("Бери", session_id=session, repository=repo, embedding_client=embed, cache=adapter) is None
        assert not repo.candidate_limits and not embed.calls
        miss, hit = [], []
        for index in range(24):
            for series in (miss, hit):
                start = time.perf_counter_ns()
                facts = service.retrieve(f"Какие концерты? Контроль {index}", session_id=session, repository=repo,
                                         embedding_client=embed, cache=adapter, now=now)
                series.append((time.perf_counter_ns()-start)/1e6)
                assert [fact.title for fact in facts] == [qa_document.title]
        assert embed.calls == repo.semantic_calls == 24
        assert set(repo.candidate_limits) == {200}
        result.update(miss_n=len(miss), hit_n=len(hit), miss_p50_ms=median(miss), hit_p50_ms=median(hit),
                      miss_p95_ms=sorted(miss)[22], hit_p95_ms=sorted(hit)[22],
                      semantic_calls=repo.semantic_calls, candidate_limit=200,
                      llm_calls=0, embedding_provider_calls=0,
                      action_bypasses_rag=True, peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                      cpu_s=time.process_time()-cpu)
    finally:
        keys = list(client.scan_iter(match=namespace + "*"))
        if keys:
            client.delete(*keys)
print(json.dumps(result, indent=2))
