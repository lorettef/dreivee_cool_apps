import atexit
import json
import os
import re
from functools import lru_cache
from threading import Lock
from time import perf_counter

import httpx
import av
from asgiref.sync import sync_to_async

from .ai_budget import BudgetDenied, hooks
from .overlap import RATE, decoded_mono


STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MODEL = "whisper-large-v3-turbo"
MODEL_URL = f"https://api.groq.com/openai/v1/models/{MODEL}"
VOSK_MODEL = "vosk-model-small-ru-0.22"


def is_transcription_artifact(text):
    words = " ".join(re.findall(r"\w+", text.casefold()))
    return words == "продолжение следует" or bool(re.fullmatch(
        r"субтитры (?:создавал|создал|подготовил|сделал)(?:а|и)? dimatorzok", words
    ))

# Shared by the synchronous Django views in each worker.
client = httpx.Client(
    event_hooks=hooks("stt"),
    timeout=httpx.Timeout(30, connect=5),
    limits=httpx.Limits(max_keepalive_connections=10, keepalive_expiry=150),
)
atexit.register(client.close)
warmup_lock = Lock()
vosk_model_lock = Lock()
last_activity = float("-inf")


class TranscriptionError(Exception):
    pass


class TranscriptionUnavailable(TranscriptionError):
    pass


def uses_vosk():
    return os.getenv("STT_PROVIDER", "groq") == "vosk"


@lru_cache(maxsize=1)
def load_vosk():
    try:
        from vosk import KaldiRecognizer, Model, SetLogLevel

        SetLogLevel(-1)
        model = Model(os.getenv("VOSK_MODEL_PATH", f"/opt/voice-models/{VOSK_MODEL}"))
    except Exception as exc:
        raise TranscriptionUnavailable("Could not load the Vosk model.") from exc
    return model, KaldiRecognizer


def transcribe_vosk(audio):
    started = perf_counter()
    with vosk_model_lock:
        model, recognizer_type = load_vosk()
    recognizer = recognizer_type(model, RATE)
    parts = []
    try:
        for samples in decoded_mono(audio, "s16"):
            if recognizer.AcceptWaveform(samples.astype("<i2", copy=False).tobytes()):
                parts.append(json.loads(recognizer.Result())["text"])
        parts.append(json.loads(recognizer.FinalResult())["text"])
    except (av.FFmpegError, ValueError, IndexError) as exc:
        raise TranscriptionError("Vosk could not transcribe the audio.") from exc
    text = " ".join(part for part in parts if part).strip()
    if not text:
        raise TranscriptionError("Vosk returned an empty transcript.")
    return {"model": VOSK_MODEL, "transcript": "" if is_transcription_artifact(text) else text,
            "stt_latency_ms": round((perf_counter() - started) * 1000, 1)}


def warm_transcription():
    global last_activity
    if uses_vosk():
        if vosk_model_lock.acquire(blocking=False):
            try:
                load_vosk()
            except TranscriptionUnavailable:
                pass
            finally:
                vosk_model_lock.release()
        return
    key = os.getenv("GROQ_API_KEY", "").strip()
    if not key or not warmup_lock.acquire(blocking=False):
        return
    try:
        if perf_counter() - last_activity < 60:
            return
        last_activity = perf_counter()
        client.get(os.getenv("GROQ_STT_MODEL_URL", MODEL_URL), headers={"Authorization": f"Bearer {key}"}, timeout=4)
    except (httpx.HTTPError, httpx.InvalidURL):
        pass
    finally:
        warmup_lock.release()


def transcription_request():
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise TranscriptionUnavailable("Set GROQ_API_KEY in the Django process environment.")
    return {
        "headers": {"Authorization": f"Bearer {api_key}"},
        "data": {"model": MODEL, "language": "ru", "response_format": "json"},
    }


def transcribe(audio, filename):
    global last_activity
    if uses_vosk():
        return transcribe_vosk(audio)
    request = transcription_request()
    started = perf_counter()
    try:
        response = client.post(
            os.getenv("GROQ_STT_URL", STT_URL),
            files={"file": (filename, audio)},
            follow_redirects=False,
            **request,
        )
    except BudgetDenied as exc:
        raise TranscriptionUnavailable("Speech recognition is unavailable.") from exc
    except (httpx.HTTPError, httpx.InvalidURL):
        raise TranscriptionError("Could not reach Groq.") from None

    last_activity = perf_counter()
    return transcription_result(response, started)


async def transcribe_async(audio, filename):
    return await sync_to_async(transcribe, thread_sensitive=False)(audio, filename)


def transcription_result(response, started):
    latency_ms = round((perf_counter() - started) * 1000, 1)
    if response.status_code != 200:
        raise TranscriptionError(f"Groq transcription failed (HTTP {response.status_code}).")
    try:
        text = response.json()["text"]
    except (ValueError, KeyError, TypeError):
        raise TranscriptionError("Groq returned an invalid response.") from None
    if not isinstance(text, str) or not text.strip():
        raise TranscriptionError("Groq returned an empty transcript.")
    return {"model": MODEL, "transcript": "" if is_transcription_artifact(text) else text.strip(), "stt_latency_ms": latency_ms}
