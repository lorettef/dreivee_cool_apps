"""Exercise connection refusal in an isolated client process, leaving QA services running."""
import json
import os
import time
from unittest.mock import patch
from uuid import uuid4

import django

assert os.environ.get("DJANGO_PRODUCTION", "") in ("", "0")
assert os.environ.get("DRIVEE_AI_LIVE_EGRESS", "0") == "0"
django.setup()
from django.db import connection
from django.test import Client
from redis import Redis
from voice.rag.cache import RagCache
from voice import replay
from voice.history import HistoryUnavailable
from voice.models import DemoRide

client = Client(raise_request_exception=False, HTTP_HOST="localhost", REMOTE_ADDR="198.18.87.31")
endpoint = "/api/demo/replay/"
body = {"shift_id": 379, "full_archive": True, "defer_start": True, "session": str(uuid4())}
connection.close()
began = time.monotonic()
with patch.dict(connection.settings_dict, {"HOST": "127.0.0.1", "PORT": "1"}):
    failed = client.post(endpoint, body, content_type="application/json")
    assert failed.status_code >= 500, failed.status_code
connection.close()
assert not DemoRide.objects.filter(pk=body["session"]).exists()
reader_body = {**body, "session": str(uuid4())}
with patch.object(replay, "replay_frames", side_effect=HistoryUnavailable):
    reader_failed = client.post(endpoint, reader_body, content_type="application/json")
    assert reader_failed.status_code == 503, (reader_failed.status_code, reader_failed.content)
assert not DemoRide.objects.filter(pk=reader_body["session"]).exists()
restore = client.post(endpoint, body, content_type="application/json")
assert restore.status_code in (200, 201), (restore.status_code, restore.content)
assert restore.json()["state"]["replay"]["started_at"] is None
replay_url = f"/api/demo/replay/{restore.json()['session']}/"
assert client.patch(replay_url).status_code == 200
offline = RagCache(Redis.from_url("redis://127.0.0.1:1", socket_connect_timeout=.1, socket_timeout=.1))
assert offline.get_json("acceptance", "isolated") is None
assert not offline.set_json("acceptance", "isolated", {"test":True})
assert offline.acquire("acceptance") is None
print(json.dumps({"postgres_refused":failed.status_code, "postgres_recovered":restore.status_code,
                  "archive_reader_refused":reader_failed.status_code, "no_session_created_on_failure":True,
                  "redis_unreachable_read_miss":True, "redis_unreachable_write_skipped":True,
                  "started_after_recovery":True, "wall_s":time.monotonic()-began}, indent=2))
