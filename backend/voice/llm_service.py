import atexit
import json
import os
from functools import lru_cache
from pathlib import Path
from threading import Lock

import httpx
from asgiref.sync import sync_to_async
from openai import APIError, OpenAI
from .synthesis import spoken_text

from .ai_budget import hooks

REPLY_FIELDS = ("text", "tts_text")
REPLY_FORMAT = {
    "type": "json_schema",
    "name": "drivee_reply",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {field: {"type": "string"} for field in REPLY_FIELDS},
        "required": list(REPLY_FIELDS),
        "additionalProperties": False,
    },
}


class AssistantUnavailable(Exception):
    pass


_client = None
_client_lock = Lock()
DEEPSEEK_MODEL = "deepseek-v4-pro"
DEEPSEEK_MODELS = {DEEPSEEK_MODEL, "deepseek-flash", "deepseek-v4-flash"}


def deepseek_api_key():
    if os.getenv("LLM_PROVIDER") == "openai":
        return ""
    return os.getenv("DEEPSEEK_API_KEY", "").strip()


def configured_model():
    if deepseek_api_key():
        return os.getenv("DEEPSEEK_MODEL", "").strip() or DEEPSEEK_MODEL
    if os.getenv("OPENAI_API_KEY", "").strip():
        return os.getenv("OPENAI_MODEL", "").strip()
    return ""


def get_openai_client():
    global _client
    with _client_lock:
        if _client is None:
            transport = httpx.Client(event_hooks=hooks("llm"), timeout=httpx.Timeout(10, connect=5),
                                     limits=httpx.Limits(max_keepalive_connections=10, keepalive_expiry=150))
            deepseek_key = deepseek_api_key()
            provider = {"api_key": deepseek_key, "base_url": "https://api.deepseek.com"} if deepseek_key else {}
            _client = OpenAI(http_client=transport, timeout=10, max_retries=0, **provider)
            atexit.register(_client.close)
        return _client


def reasoning_options(model):
    if model in DEEPSEEK_MODELS or model == "gpt-6-luna" or model.startswith("gpt-6-luna-"):
        return {"reasoning": {"effort": "none"}}
    return {}


def warm_openai():
    model = configured_model()
    if model and model not in DEEPSEEK_MODELS:
        try:
            get_openai_client().models.retrieve(model, timeout=4)
        except (APIError, OSError):
            pass


@lru_cache(maxsize=1)
def system_instructions():
    return Path(__file__).with_name("prompts").joinpath("system.md").read_text(encoding="utf-8")


def answer_request(transcript, instructions):
    model = configured_model()
    if not model:
        raise AssistantUnavailable("Configure a DeepSeek API key or an OpenAI API key and model.")

    return {
        "model": model,
        "instructions": system_instructions() if instructions is None else instructions,
        "input": transcript,
        "text": {"format": REPLY_FORMAT},
        "max_output_tokens": 300,
        "store": False,
        **reasoning_options(model),
    }


def generate_answer(transcript, *, instructions=None):
    try:
        request = answer_request(transcript, instructions)
        response = get_openai_client().responses.create(**request)
    except (APIError, OSError) as exc:
        raise AssistantUnavailable("Could not generate an assistant answer.") from exc

    return parse_reply(response.output_text, model=request["model"])


async def generate_answer_async(transcript, *, instructions=None):
    return await sync_to_async(generate_answer, thread_sensitive=False)(transcript, instructions=instructions)


def parse_reply(output_text, *, model=None):
    if model in DEEPSEEK_MODELS:
        # DeepSeek can prepend a natural-language answer before the JSON object.
        output_text = output_text.strip().removesuffix("```").rstrip()
        json_start = output_text.find("{")
        if json_start >= 0:
            output_text = output_text[json_start:]
    try:
        reply = json.loads(output_text)
    except json.JSONDecodeError as exc:
        raise AssistantUnavailable("OpenAI returned an invalid reply.") from exc
    if not isinstance(reply, dict) or reply.keys() != set(REPLY_FIELDS):
        raise AssistantUnavailable("OpenAI returned unexpected reply fields.")
    if any(not isinstance(value, str) or not value.strip() for value in reply.values()):
        raise AssistantUnavailable("OpenAI returned an empty or invalid reply field.")
    text = spoken_text(reply["text"])
    speech = spoken_text(reply["tts_text"])
    if not text:
        raise AssistantUnavailable("OpenAI returned an empty reply.")
    return {"text": text, "tts_text": speech or text}
