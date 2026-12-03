from contextlib import contextmanager
from types import SimpleNamespace
from unittest import TestCase

from .cache import CacheLimits, RagCache
from .core import Document, content_hash, hybrid_search, normalize_text
from .embeddings import EmbeddingClient
from .sources import FetchResponse, HttpSourceAdapter, fetch_adapters


class FakeRedis:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, **kwargs):
        if kwargs.get("nx") and key in self.data:
            return False
        self.data[key] = value
        return True

    def scan_iter(self, match):
        prefix = match.removesuffix("*")
        return [key for key in self.data if key.startswith(prefix)]

    def memory_usage(self, key):
        value = self.data[key]
        return len(value) if isinstance(value, bytes) else len(str(value).encode())

    @contextmanager
    def pipeline(self, *, transaction):
        assert not transaction
        keys = []
        yield SimpleNamespace(memory_usage=keys.append,
                              execute=lambda: [self.memory_usage(key) for key in keys])

    def eval(self, script, count, key, token):
        if self.data.get(key) == token:
            del self.data[key]
            return 1
        return 0


class RagCoreTests(TestCase):
    def documents(self):
        return [
            Document("concert", "Концерт", "После концерта возможен спрос у выхода", {"district": "Центр"}, (1, 0)),
            Document("airport", "Аэропорт", "Самолёт прибывает вечером", {"district": "Аэропорт"}, (0, 1)),
            Document("cancelled", "Отменено", "Событие отменено", {"district": "Центр"}, (-1, 0)),
        ]

    def test_normalization_and_hash_are_stable(self):
        self.assertEqual(normalize_text(" Ёлка —  ТЕСТ! "), "елка тест")
        self.assertEqual(content_hash("Ёлка"), content_hash("елка"))

    def test_filters_bound_candidates_before_semantic_scan(self):
        results = hybrid_search("выход после шоу", self.documents(), filters={"district": "Центр"},
                                query_embedding=(1, 0), candidate_limit=1, result_limit=3)
        self.assertEqual([item.document.id for item in results], ["concert"])

    def test_hybrid_deduplicates_and_is_deterministic(self):
        results = hybrid_search("концерт выход", self.documents(), query_embedding=(1, 0), result_limit=3)
        self.assertEqual(results[0].document.id, "concert")
        self.assertEqual(len({item.document.id for item in results}), len(results))

    def test_incremental_embedding_only_sends_changed_documents(self):
        first, second = self.documents()[:2]
        calls = []
        class Client:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            class embeddings:
                @staticmethod
                def create(**kwargs):
                    calls.append(kwargs["input"])
                    return SimpleNamespace(data=[SimpleNamespace(index=index, embedding=[0.0] * 512)
                                                 for index in range(len(kwargs["input"]))])
        client = EmbeddingClient(api_key="test", client_factory=lambda **kwargs: Client())
        records = client.embed_changed([first, second], {first.id: first.hash})
        self.assertEqual([record.document_id for record in records], [second.id])
        self.assertEqual(calls, [[second.text]])


class RagCacheTests(TestCase):
    def test_pipelined_usage_retains_the_existing_byte_budget(self):
        redis = FakeRedis()
        cache = RagCache(redis, CacheLimits(max_keys=3, max_value_bytes=32, budget_bytes=64))
        self.assertTrue(cache.set_json("retrieval", "one", "a" * 24))
        self.assertTrue(cache.set_json("retrieval", "two", "b" * 24))
        self.assertFalse(cache.set_json("retrieval", "three", "c" * 12))
        self.assertTrue(cache.set_json("retrieval", "three", "c" * 10))
        self.assertEqual(cache.get_json("retrieval", "three"), "c" * 10)

    def test_cache_budget_namespace_and_token_release(self):
        redis = FakeRedis()
        cache = RagCache(redis, CacheLimits(max_keys=1, max_value_bytes=32, budget_bytes=64))
        self.assertTrue(cache.set_json("retrieval", "one", {"ids": ["a"]}))
        self.assertEqual(cache.get_json("retrieval", "one"), {"ids": ["a"]})
        self.assertFalse(cache.set_json("retrieval", "two", {"ids": ["b"]}))
        token = cache.acquire("same-query")
        self.assertIsNotNone(token)
        self.assertIsNone(cache.acquire("same-query"))
        cache.release("same-query", "wrong")
        self.assertIsNone(cache.acquire("same-query"))
        cache.release("same-query", token)
        self.assertIsNotNone(cache.acquire("same-query"))


class SourceAdapterTests(TestCase):
    def test_source_adapter_contract_preserves_fetch_metadata(self):
        class Adapter(HttpSourceAdapter):
            name, url = "test", "https://example.test/events"
        adapter = Adapter()
        response = FetchResponse(adapter.url, 200, b"[]", '"v1"', None, "hash")
        self.assertEqual((adapter.name, response.etag, response.content_hash), ("test", '"v1"', "hash"))
        with self.assertRaises(NotImplementedError):
            adapter.normalize(response)

    def test_adapter_fetches_are_bounded_and_fail_independently(self):
        import asyncio
        active = [0]
        peak = [0]
        class Adapter:
            async def fetch(self):
                active[0] += 1; peak[0] = max(peak[0], active[0])
                await asyncio.sleep(0)
                active[0] -= 1
                return "ok"
        class Broken(Adapter):
            async def fetch(self):
                raise RuntimeError("source down")
        result = asyncio.run(fetch_adapters([Adapter(), Adapter(), Broken()], concurrency=2))
        self.assertEqual(peak[0], 2)
        self.assertEqual(result[0:2], ["ok", "ok"])
        self.assertIsInstance(result[2], RuntimeError)
