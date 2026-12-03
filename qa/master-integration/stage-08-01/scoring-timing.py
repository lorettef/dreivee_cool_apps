"""Bounded local scoring benchmark with SQL and Redis accounting."""
import json
import os
import resource
import time
from math import ceil
from statistics import median
from unittest.mock import patch
from uuid import uuid4

import django

django.setup()

from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from redis import Redis

from voice import order_scoring, work_area
from voice.models import DemoRide

assert not os.getenv("DJANGO_PRODUCTION")
begin = time.process_time()
client = Client(HTTP_HOST="localhost")
session = uuid4()
assert client.put(f"/api/demo/feed/{session}/").status_code == 200
ride = DemoRide.objects.get(pk=session)
state = ride.state
mode = state["earnings"]

sizes = {}
for size in (1, 10, 20, 50, 100, 500, 1000):
    orders = {
        str(index): {
            "fare": 350 + index % 120, "counter_limit": 600,
            "pickup_m": 500, "pickup_minutes": 2, "trip_minutes": 10,
        }
        for index in range(size)
    }
    durations = []
    for _ in range(100):
        start = time.perf_counter_ns()
        ranked = order_scoring.ranked_offers(list(orders), orders, mode, work_area.DRIVER_START)
        durations.append((time.perf_counter_ns() - start) / 1e6)
        assert ranked
    sizes[size] = {"p50_ms": median(durations), "p95_ms": sorted(durations)[ceil(.95 * len(durations)) - 1]}

with (
    patch.object(Redis, "execute_command", side_effect=AssertionError("unexpected Redis call")) as redis,
    CaptureQueriesContext(connection) as queries,
):
    response = client.post("/api/demo/recommendation/", {
        "session": str(session), "revision": ride.revision, "request_id": str(uuid4()),
    })
    assert response.status_code == 200, response.content
print(json.dumps({"score": sizes, "recommendation_sql": len(queries), "recommendation_redis": redis.call_count,
                  "cpu_s": round(time.process_time() - begin, 3),
                  "rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, indent=2))
