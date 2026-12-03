"""Local API status and throttling checks with no provider transport."""

import json
import os
from unittest.mock import patch
from uuid import uuid4

import django

django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client


assert not os.getenv("DJANGO_PRODUCTION"), "Use local QA only"
client = Client(HTTP_HOST="localhost", REMOTE_ADDR="192.0.2.21")
url = "/api/voice/transcribe/"


def upload(name, payload):
    return client.post(url, {"audio": SimpleUploadedFile(name, payload)}).status_code


with (
    patch("voice.views.upload_needs_caution", return_value=False),
    patch("voice.views.transcribe_async", return_value={
        "model": "mock", "transcript": "Какая подача?", "stt_latency_ms": 0,
    }) as transcribe,
):
    statuses = {
        "valid_audio": upload("smoke.webm", b"fixture"),
        "too_large": upload("smoke.webm", b"x" * (10 * 1024 * 1024 + 1)),
        "unsupported_suffix": upload("smoke.txt", b"fixture"),
        "malformed_json": client.post("/api/voice/answer/", "{", content_type="application/json").status_code,
        "invalid_uuid": client.post("/api/demo/command/", {
            "session": "bad-id", "request_id": str(uuid4()), "revision": 0, "action": "accept",
        }, content_type="application/json").status_code,
    }
    throttled = [upload("smoke.webm", b"fixture") for _ in range(8)]
    assert statuses == {
        "valid_audio": 200, "too_large": 413, "unsupported_suffix": 415, "malformed_json": 400, "invalid_uuid": 400,
    }, statuses
    assert throttled == [200] * 7 + [429], throttled
    assert transcribe.await_count == 8
print(json.dumps({"statuses": statuses, "rate_limit": throttled, "mock_stt": transcribe.await_count,
                  "external_requests": 0}, indent=2))
