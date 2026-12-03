"""Local timing of owner lookup and budget admission with an HTTPX mock."""

import json
import os
import resource
from math import ceil
from statistics import median
from time import perf_counter_ns, process_time
from unittest.mock import patch
from uuid import uuid4

import django
import httpx

django.setup()

from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from voice.ai_budget import hooks
from voice.models import AIRequestBudget


def measure(callback, count):
    latency = []
    query_counts = []
    for _ in range(count):
        started = perf_counter_ns()
        with CaptureQueriesContext(connection) as queries:
            callback()
        latency.append((perf_counter_ns() - started) / 1e6)
        query_counts.append(len(queries))
    return {
        "p50_ms": round(median(latency), 3),
        "p95_ms": round(sorted(latency)[ceil(count * 0.95) - 1], 3),
        "sql_per_request": sorted(set(query_counts)),
    }


assert not os.getenv("DJANGO_PRODUCTION"), "Use local QA only"
started = process_time()
client = Client(HTTP_HOST="localhost")
session = uuid4()
assert client.put(f"/api/demo/feed/{session}/").status_code == 200
run = AIRequestBudget.objects.create(pk=uuid4(), maximum=32)


def snapshot():
    assert client.get(f"/api/demo/replay/{session}/").status_code == 200


def request():
    assert transport.post("https://api.groq.com/openai/v1/audio/transcriptions").status_code == 200


with (
    patch.dict("os.environ", {"DRIVEE_AI_BUDGET_RUN": str(run.pk), "DRIVEE_AI_LIVE_EGRESS": "1"}),
    httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200)), event_hooks=hooks("stt")) as transport,
):
    results = {"owned_snapshot": measure(snapshot, 32), "stt_budget_mock": measure(request, 32)}
run.refresh_from_db()
assert run.used == 32
print(json.dumps({**results, "attempts": run.attempts, "external_requests": 0,
                  "cpu_s": round(process_time() - started, 3),
                  "process_max_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, indent=2))
