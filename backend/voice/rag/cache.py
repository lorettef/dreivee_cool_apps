"""Optional bounded Redis cache. Failures never break retrieval."""
from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from typing import Any

PREFIX = "drivee:rag:v1:"
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"


@dataclass(frozen=True)
class CacheLimits:
    max_keys: int = 1000
    max_value_bytes: int = 8192
    budget_bytes: int = 4 * 1024 * 1024
    ttl_seconds: int = 120
    lock_seconds: int = 10


class RagCache:
    def __init__(self, client=None, limits: CacheLimits = CacheLimits()):
        self.client, self.limits = client, limits

    def _key(self, kind: str, key: str) -> str:
        return f"{PREFIX}{kind}:{key}"

    def get_json(self, kind: str, key: str) -> Any | None:
        if self.client is None:
            return None
        try:
            value = self.client.get(self._key("cache", f"{kind}:{key}"))
            return None if value is None else json.loads(value)
        except Exception:
            return None

    def set_json(self, kind: str, key: str, value: Any, *, ttl_seconds: int | None = None) -> bool:
        if self.client is None:
            return False
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        if len(encoded) > self.limits.max_value_bytes:
            return False
        token = self.acquire("cache-budget")
        if token is None:
            return False
        try:
            # Isolated prefix only. A conservative count/budget check avoids touching unrelated keys.
            keys = [item.decode() if isinstance(item, bytes) else item
                    for item in self.client.scan_iter(match=f"{PREFIX}cache:*")]
            cache_key = self._key("cache", f"{kind}:{key}")
            if cache_key not in keys and len(keys) >= self.limits.max_keys:
                return False
            with self.client.pipeline(transaction=False) as pipeline:
                for item in keys:
                    pipeline.memory_usage(item)
                current = sum(int(size or 0) for size in pipeline.execute())
            if current + len(encoded) > self.limits.budget_bytes:
                return False
            return bool(self.client.set(cache_key, encoded, ex=ttl_seconds or self.limits.ttl_seconds))
        except Exception:
            return False
        finally:
            self.release("cache-budget", token)

    def acquire(self, key: str) -> str | None:
        if self.client is None:
            return None
        token = secrets.token_urlsafe(16)
        try:
            return token if self.client.set(self._key("lock", key), token, nx=True, ex=self.limits.lock_seconds) else None
        except Exception:
            return None

    def release(self, key: str, token: str) -> None:
        if self.client is None:
            return
        try:
            self.client.eval(_RELEASE, 1, self._key("lock", key), token)
        except Exception:
            pass

    def invalidate(self, kind: str, key: str) -> None:
        """Delete exactly one owned cache entry; never scans or deletes foreign keys."""
        if self.client is None:
            return
        try:
            self.client.delete(self._key("cache", f"{kind}:{key}"))
        except Exception:
            pass
