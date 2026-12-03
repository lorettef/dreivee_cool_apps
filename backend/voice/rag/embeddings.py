"""OpenAI embedding client with content-hash based incremental batches."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

import httpx
from openai import APIError, OpenAI

from ..ai_budget import hooks
from .core import Document

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 512
MAX_BATCH_SIZE = 128


class EmbeddingUnavailable(Exception):
    pass


@dataclass(frozen=True)
class EmbeddingRecord:
    document_id: str
    content_hash: str
    dimensions: int
    vector: tuple[float, ...]


class EmbeddingClient:
    """No persistence: caller decides where hash/vector records are stored."""

    def __init__(self, *, api_key: str | None = None, dimensions: int = EMBEDDING_DIMENSIONS,
                 client_factory: Callable[..., OpenAI] = OpenAI):
        if dimensions not in (256, 512, 1536):
            raise ValueError("text-embedding-3-small dimensions must be 256, 512, or 1536")
        self.api_key = (api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")).strip()
        self.dimensions = dimensions
        self.client_factory = client_factory
        self.usage_tokens = 0

    def embed_changed(self, documents: Iterable[Document], known_hashes: dict[str, str]) -> list[EmbeddingRecord]:
        changed = [document for document in documents if known_hashes.get(document.id) != document.hash]
        return self.embed_documents(changed)

    def embed_documents(self, documents: Sequence[Document]) -> list[EmbeddingRecord]:
        if not documents:
            return []
        if not self.api_key:
            raise EmbeddingUnavailable("Configure OPENAI_API_KEY.")
        records = []
        try:
            with httpx.Client(event_hooks=hooks("embeddings"), timeout=20.0) as transport, self.client_factory(
                api_key=self.api_key, timeout=20.0, max_retries=0, http_client=transport,
            ) as client:
                for start in range(0, len(documents), MAX_BATCH_SIZE):
                    batch = documents[start:start + MAX_BATCH_SIZE]
                    response = client.embeddings.create(model=EMBEDDING_MODEL, dimensions=self.dimensions,
                                                        input=[document.text for document in batch])
                    self.usage_tokens += int(getattr(getattr(response, "usage", None), "prompt_tokens", 0) or 0)
                    vectors = sorted(response.data, key=lambda item: item.index)
                    if len(vectors) != len(batch):
                        raise EmbeddingUnavailable("OpenAI returned an incomplete embedding batch.")
                    for document, item in zip(batch, vectors):
                        vector = tuple(float(value) for value in item.embedding)
                        if len(vector) != self.dimensions:
                            raise EmbeddingUnavailable("OpenAI returned unexpected embedding dimensions.")
                        records.append(EmbeddingRecord(document.id, document.hash, self.dimensions, vector))
        except (APIError, OSError) as exc:
            raise EmbeddingUnavailable("Could not generate embeddings.") from exc
        return records
