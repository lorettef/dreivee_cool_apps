"""Feature-flagged, read-only RAG facade for informational driver questions."""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone
from redis import Redis

from .cache import RagCache
from .context import get_context, update_context
from .core import Document
from .embeddings import EMBEDDING_MODEL, EmbeddingClient
from .repository import RetrievalRepository
from .models import RagDocument

RAG_FEATURE_ENV = "DRIVEE_RAG_ENABLED"
RAG_DIMENSIONS_ENV = "DRIVEE_RAG_EMBEDDING_DIMENSIONS"
EVENT_TERMS = ("меропр", "событ", "театр", "концерт", "афиш", "кино", "матч", "спектакл", "фестив")
YAKUTSK = ZoneInfo("Asia/Yakutsk")


@dataclass(frozen=True)
class RagFact:
    event_id: int | None
    title: str
    venue: str
    district: str
    source_url: str
    starts_at: datetime | None
    ends_at: datetime | None
    freshness_seconds: int | None
    score: float

    def as_dict(self):
        return {"event_id": self.event_id, "title": self.title, "venue": self.venue, "district": self.district,
                "source_url": self.source_url, "starts_at": self.starts_at.isoformat() if self.starts_at else None,
                "ends_at": self.ends_at.isoformat() if self.ends_at else None,
                "freshness_seconds": self.freshness_seconds, "score": round(self.score, 6)}


def enabled() -> bool:
    return os.getenv(RAG_FEATURE_ENV, "0") == "1"


def dimensions() -> int:
    value = int(os.getenv(RAG_DIMENSIONS_ENV, "512"))
    if value not in (256, 512, 1536):
        raise ValueError("DRIVEE_RAG_EMBEDDING_DIMENSIONS must be 256, 512, or 1536")
    return value


def is_rag_question(text: str) -> bool:
    phrase = " ".join(text.lower().replace("ё", "е").split())
    return "?" in text and any(term in phrase for term in EVENT_TERMS)


def _cache():
    try:
        return RagCache(Redis.from_url(settings.REDIS_URL, socket_connect_timeout=0.2, socket_timeout=0.2))
    except Exception:
        return RagCache()


def _decode_cached(items):
    return [RagFact(item.get("event_id"), item["title"], item["venue"], item["district"], item["source_url"],
                    datetime.fromisoformat(item["starts_at"]) if item["starts_at"] else None,
                    datetime.fromisoformat(item["ends_at"]) if item["ends_at"] else None,
                    item["freshness_seconds"], item["score"]) for item in items]


def _filters_for(text, now):
    """Only explicit calendar facts become SQL filters; no guessed date/time."""
    match = re.search(r"\b(\d{1,2})\s+декабр[яь]\b(?:\s+(\d{4})\b)?", text.lower())
    local_now = now.astimezone(YAKUTSK)
    if match:
        date = datetime(int(match.group(2) or local_now.year), 12, int(match.group(1)), tzinfo=YAKUTSK)
    elif re.search(r"\bсегодня\b", text.lower()):
        date = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        return {"fresh_only": False}
    return {"fresh_only": False, "starts_after": date, "starts_before": date + timedelta(days=1)}


def retrieve(text: str, *, session_id: UUID, repository=None, embedding_client=None,
             cache=None, now=None, event_clock=None) -> list[RagFact] | None:
    """Return confirmed facts only; never executes a state-changing action.

    The demo scope is derived from the trusted session UUID, not a client
    supplied driver ID. Production authentication must bind driver identity
    before enabling this feature.
    """
    if not enabled() or not is_rag_question(text):
        return None
    repository = repository or RetrievalRepository()
    cache = cache or _cache()
    now = now or timezone.now()
    try:
        context = get_context(f"session:{session_id}", session_id)
        filters = _filters_for(text, event_clock or now)
        candidates = repository.candidates(filters=filters, limit=200)
        if not candidates:
            return []
        query_hash = hashlib.sha256(" ".join(text.lower().split()).encode()).hexdigest()
        source_revision = hashlib.sha256(
            ";".join(f"{item.source_id}:{item.source.revision}" for item in candidates).encode()
        ).hexdigest()[:16]
        # Event facts are public and candidate selection currently does not use
        # driver preferences; context revision must not defeat repeated-query cache hits.
        filter_hash = hashlib.sha256(repr(sorted(filters.items())).encode()).hexdigest()[:16]
        key = f"{query_hash}:filters:{filter_hash}:source-revision:{source_revision}:model:{EMBEDDING_MODEL}:dimensions:{dimensions()}:public"
        cached = cache.get_json("retrieval", key)
        if cached is not None:
            return _decode_cached(cached)
        embedding_client = embedding_client or EmbeddingClient(dimensions=dimensions())
        query_vector = embedding_client.embed_documents([Document("query", text, "")])[0].vector
        results = repository.semantic(query_vector, filters=filters, dimensions=dimensions(),
                                     candidate_limit=200, result_limit=5)
        by_id = {str(item.id): item for item in candidates}
        facts = []
        for result in results:
            item = by_id.get(result.document.id)
            if item is None:
                continue
            source_time = item.source.last_success_at
            facts.append(RagFact(item.event_id, item.title, item.venue, item.district, item.source_url, item.starts_at, item.ends_at,
                                 int((now - source_time).total_seconds()) if source_time else None, result.score))
        if facts and facts[0].event_id and context.selected_event_id != facts[0].event_id:
            event = RagDocument.objects.only("event").get(event_id=facts[0].event_id).event
            update_context(f"session:{session_id}", session_id, expected_revision=context.revision,
                           active_topic="events", selected_event=event)
        cache.set_json("retrieval", key, [fact.as_dict() for fact in facts])
        return facts
    except Exception:
        if os.getenv("DRIVEE_RAG_DEBUG") == "1":
            raise
        return None


def answer(facts: list[RagFact] | None) -> dict | None:
    if facts is None:
        return None
    if not facts:
        return {"text": "В подготовленной афише нет подтверждённых актуальных событий.", "tts_text": None, "facts": []}
    return {"text": "; ".join(f"{fact.title} — {fact.venue}" for fact in facts[:3]),
            "tts_text": None, "facts": [fact.as_dict() for fact in facts[:3]]}
