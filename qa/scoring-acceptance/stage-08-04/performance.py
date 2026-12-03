"""Measure score/recommendation phases without model calls."""
import json
import math
import os
import resource
import sys
import time
from pathlib import Path
from statistics import median
from unittest.mock import patch
from uuid import uuid4

import django
django.setup()
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from redis import Redis
from voice import order_scoring as s, work_area

assert not os.getenv("DJANGO_PRODUCTION")
matrix = Path(sys.argv[1]).read_bytes()
cpu = time.process_time()

def timed(call):
    start = time.perf_counter_ns()
    result = call()
    return result, (time.perf_counter_ns()-start)/1e6

def describe(samples):
    ordered = sorted(samples)
    return {"n": len(ordered), "p50_ms": median(ordered),
            "p95_ms": ordered[math.ceil(.95*len(ordered))-1],
            "p99_ms": ordered[math.ceil(.99*len(ordered))-1], "max_ms": ordered[-1]}

def prepare(size):
    return {str(1000+i): {"fare": 200+i%410, "pickup_minutes": 1+i%9, "pickup_m": 1+i*3,
            "trip_minutes": 5+i%91, "counter_limit": 600, "pickup_area": 1, "dropoff_area": 2}
            for i in range(size)}

out = {}
for size in (20, 50, 100, 1000):
    state = {}
    mode = {"max_pickup":8,"max_pickup_m":2500}
    samples = {name: [] for name in ("features","filter","rank","snapshot","proactive","freshness")}
    sql = {name: [] for name in ("snapshot","proactive","freshness")}
    for _ in range(100):
        orders, elapsed = timed(lambda: prepare(size))
        samples["features"].append(elapsed)
        passed, elapsed = timed(lambda: [key for key, order in orders.items()
                                    if s.matches_pickup(mode, order) and work_area.matches(mode, order, work_area.DRIVER_START)])
        samples["filter"].append(elapsed)
        _, elapsed = timed(lambda: s.ranked_offers(passed, orders, mode, work_area.DRIVER_START))
        samples["rank"].append(elapsed)
    ids = list(orders)
    files = {
        "feed_snapshots": ("ts,order_ids,pickup_m,driver_zone\n2026-12-06 09:00:00," + ";".join(ids) + "," +
                           ";".join(str(orders[key]["pickup_m"]) for key in ids)+",1\n").encode(),
        "orders": ("order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"+
                   "".join(f"{key},2026-12-06 08:59:59,1,2,{orders[key]['fare']},,{orders[key]['trip_minutes']*60}\n"
                           for key in ids)).encode(),
        "smart_notifications": b"sent_ts,order_id,pickup_m,price\n",
        "zone_distances": matrix,
    }
    client = Client(HTTP_HOST="localhost", REMOTE_ADDR=f"198.18.84.{len(out)+1}")
    def measure(name, call):
        with CaptureQueriesContext(connection) as queries:
            value, ms = timed(call)
        samples[name].append(ms)
        sql[name].append(len(queries))
        return value
    with patch("time.time", return_value=10000), patch.object(Redis, "execute_command", autospec=True,
                   side_effect=AssertionError("Redis called in deterministic recommendation path")) as redis:
        opened = client.post("/api/demo/replay/final/", {
            name: SimpleUploadedFile(name+".csv", blob) for name, blob in files.items()})
        assert opened.status_code == 201, opened.content
        session = opened.json()["session"]
        url = f"/api/demo/replay/{session}/"
        assert client.patch(url).status_code == 200
        for _ in range(32):
            snapshot = measure("snapshot", lambda: client.get(url))
            assert snapshot.status_code == 200, snapshot.content
            revision = snapshot.json()["state"]["revision"]
            def advice(**fields):
                return client.post("/api/demo/recommendation/", {
                    "session": session, "revision": revision, "request_id": str(uuid4()), **fields},
                    content_type="application/json")
            proposed = measure("proactive", advice)
            assert proposed.status_code == 200, proposed.content
            payload = proposed.json()
            verified = measure("freshness", lambda: advice(validate_only=True, candidate=payload["order"],
                                                             order_version=payload["order_version"]))
            assert verified.status_code == 200
    out[size] = {**{name:describe(values) for name, values in samples.items()},
                 "sql": {name: sorted(set(counts)) for name, counts in sql.items()}, "redis_calls": redis.call_count}
print(json.dumps({"sizes":out,"cpu_s":time.process_time()-cpu,
                  "peak_rss_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, indent=2))
