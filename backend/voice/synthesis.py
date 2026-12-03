import atexit
import hashlib
import json
import os
import re
from functools import lru_cache

import httpx
from redis import Redis, RedisError
from asgiref.sync import sync_to_async

from .ai_budget import BudgetDenied, hooks


# One thread-safe connection pool per ASGI worker.
client = httpx.Client(event_hooks=hooks("tts"), timeout=httpx.Timeout(20, connect=5),
                      limits=httpx.Limits(max_keepalive_connections=10, keepalive_expiry=150))
atexit.register(client.close)

DEFAULT_URL = "https://api.fish.audio/v1/tts"
CACHE_TTL = 86400
MAX_CACHED_BYTES = 512 * 1024
VOICE_CUE = re.compile(
    r"\[\s*(?:спокойн|дружелюб|нейтральн|информатив|естествен|тепло|радост|уверенн|серьез|серьёз|"
    r"ободря|медленн|быстр|мягк|выразительн|громк|тихо|четко|чётко|с (?:заботой|одобрением|вопросительной)|"
    r"пауза|паузы|pause|whisper|laugh|sigh)[^\[\]\n]*\]",
    re.IGNORECASE,
)


def spoken_text(text):
    return " ".join(VOICE_CUE.sub(" ", text).split())


def synthesis_config():
    return (
        os.environ.get("FISH_AUDIO_API_URL", DEFAULT_URL),
        os.environ.get("FISH_AUDIO_MODEL", "s2.1-pro-free"),
        os.environ.get("FISH_AUDIO_REFERENCE_ID", "31774829874b4205ba61ea38d6e7f965"),
    )


def audio_cache_key(text, config):
    signature = json.dumps([*config, "mp3", "low", 100, 30, spoken_text(text)], ensure_ascii=False)
    return "drivee:voice:mp3:v1:" + hashlib.sha256(signature.encode()).hexdigest()


@lru_cache(maxsize=1)
def audio_cache():
    url = os.getenv("REDIS_URL")
    return Redis.from_url(url, socket_connect_timeout=0.25, socket_timeout=0.25) if url else None


def read_cached_audio(key):
    cache = audio_cache()
    if cache is not None:
        try:
            return cache.get(key)
        except RedisError:
            pass


def cache_audio(key, data):
    cache = audio_cache()
    if cache is not None and 0 < len(data) <= MAX_CACHED_BYTES:
        try:
            return bool(cache.set(key, data, ex=CACHE_TTL))
        except RedisError:
            pass
    return False


class CachedSpeech:
    def __init__(self, data):
        self.first = data
        self.chunks = iter(())

    async def __aiter__(self):
        yield self.first

    def close(self):
        pass


def warm_synthesis():
    if not os.getenv("FISH_AUDIO_API_KEY", "").strip():
        return
    try:
        client.head(os.getenv("FISH_AUDIO_API_URL", DEFAULT_URL), timeout=4)
    except (httpx.HTTPError, httpx.InvalidURL):
        pass


class SpeechSynthesisError(Exception):
    pass


class SpeechSynthesisUnavailable(SpeechSynthesisError):
    pass


class SpeechStream:
    """Relay MP3 bytes through ASGI without buffering the entire response."""

    def __init__(self, response, cache_key=None):
        self.response = response
        self.cache_key = cache_key
        self.chunks = response.iter_bytes(chunk_size=2048)
        self.first = next(self.chunks, None)
        if not self.first:
            raise SpeechSynthesisError("Fish Audio returned empty audio.")

    async def __aiter__(self):
        read_next = sync_to_async(next, thread_sensitive=False)
        data = bytearray(self.first) if self.cache_key and len(self.first) <= MAX_CACHED_BYTES else None
        try:
            yield self.first
            while (chunk := await read_next(self.chunks, None)) is not None:
                if data is not None:
                    if len(data) + len(chunk) <= MAX_CACHED_BYTES:
                        data.extend(chunk)
                    else:
                        data = None
                yield chunk
            if data is not None:
                await sync_to_async(cache_audio, thread_sensitive=False)(self.cache_key, bytes(data))
        finally:
            self.close()

    def close(self):
        self.response.close()


def synthesize(text):
    text = spoken_text(text)
    if not text:
        raise SpeechSynthesisError("No spoken text.")
    config = synthesis_config()
    cache_key = audio_cache_key(text, config)
    if cached := read_cached_audio(cache_key):
        return CachedSpeech(cached)
    key = os.environ.get("FISH_AUDIO_API_KEY", "").strip()
    if not key:
        raise SpeechSynthesisUnavailable("Fish Audio is not configured.")
    url, model, reference_id = config
    try:
        request = client.build_request(
            "POST", url,
            headers={"Authorization": f"Bearer {key}", "model": model},
            json={"text": text, "reference_id": reference_id, "format": "mp3",
                  "latency": "low", "chunk_length": 100, "min_chunk_length": 30},
        )
        response = client.send(request, stream=True)
    except BudgetDenied as exc:
        raise SpeechSynthesisUnavailable("Speech synthesis is unavailable.") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise SpeechSynthesisError("Could not reach Fish Audio.") from exc
    content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
    try:
        if response.status_code != 200 or not (content_type.startswith("audio/") or content_type == "application/octet-stream"):
            raise SpeechSynthesisError("Fish Audio did not return audio.")
        return SpeechStream(response, cache_key)
    except (httpx.HTTPError, SpeechSynthesisError) as exc:
        response.close()
        raise SpeechSynthesisError("Fish Audio stream could not start.") from exc
