"""Use the isolated Django configuration and real Parquet/SQLite/PostgreSQL archive."""
import json
import os
import resource
import time
from datetime import timedelta
from math import ceil
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()
from django.test import Client
from voice import replay
from voice.history import HistoryUnavailable, replay_frames
from voice.models import DemoRide


client = Client(HTTP_HOST="localhost")
start_cpu = time.process_time()
runs = []
reads = []


def timed_read(*args):
    started = time.perf_counter()
    try:
        return replay_frames(*args)
    finally:
        reads.append(round((time.perf_counter() - started) * 1000, 3))


read_time_probe = patch("voice.replay.replay_frames", side_effect=timed_read)
read_time_probe.start()
for shift_id in (61871, 19921, 63357, 32807, 379, 56230):
    with patch("voice.demo_api.time.time", return_value=100000) as clock:
        uid = str(uuid4())
        response = client.post("/api/demo/replay/", {
            "shift_id": shift_id, "full_archive": True, "defer_start": True, "session": uid,
        }, content_type="application/json")
        assert response.status_code == 201, response.content
        prepared = response.json()["state"]
        assert prepared["replay"]["started_at"] is None
        start = replay.instant(prepared["replay"]["start"])
        end = replay.instant(prepared["replay"]["end"])
        duration = (end - start).total_seconds()
        url = f"/api/demo/replay/{uid}/"
        assert client.patch(url).status_code == 200
        points = {0, 599.999, 600, 600.001, 1199.999, 1200, max(0, duration - 0.001), duration}
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        if start < midnight < end:
            crossover = (midnight - start).total_seconds()
            points.update((crossover - .001, crossover, crossover + .001))
        observations = []
        for offset in sorted(t for t in points if t <= duration):
            clock.return_value = 100000 + offset
            started = time.perf_counter()
            returned = client.get(url)
            ms = (time.perf_counter() - started) * 1000
            assert returned.status_code == 200, returned.content
            state = returned.json()["state"]
            assert state["replay"]["started_at"] == 100000
            assert state["replay_ended"] == (offset == duration)
            frame = state["recorded_sources"]["frame"]
            if offset < duration:
                # Independent half-open Parquet query through the requested tick.
                instant = start + timedelta(seconds=offset, microseconds=1)
                sample_start = max(start, instant - timedelta(seconds=120))
                rows = replay_frames(shift_id, sample_start, instant)
                if rows:
                    stamp, orders, _ = rows[-1]
                    assert frame is not None, (shift_id, offset)
                    actual = [(order["order_id"], order["pickup_m"]) for order in frame["orders"]]
                    assert actual == list(orders), (shift_id, offset, actual, orders)
                    assert abs(frame["offset"] - (sample_start - start).total_seconds() - stamp) < 0.001
                else:
                    assert frame is None or frame["offset"] < (sample_start - start).total_seconds()
            else:
                assert frame is None
            observations.append(dict(offset=offset, http_ms=round(ms, 3),
                                     frame_offset=frame["offset"] if frame is not None else None,
                                     notices=len(state["recorded_sources"]["notifications"])))
        # A caller returning to the same UUID must see its running clock.
        reopened = client.post("/api/demo/replay/", {
            "shift_id": shift_id, "full_archive": True, "defer_start": True, "session": uid,
        }, content_type="application/json")
        assert reopened.json()["state"]["replay"]["started_at"] == 100000
        runs.append(dict(shift_id=shift_id, duration=duration, observations=observations))
        DemoRide.objects.filter(pk=uid).delete()

times = sorted(row["http_ms"] for run in runs for row in run["observations"])
cache = replay.archive_slice.cache_info()._asdict()
read_time_probe.stop()
replay.archive_slice.cache_clear()
uid = str(uuid4())
with patch("voice.demo_api.time.time", return_value=100000) as clock:
    response = client.post("/api/demo/replay/", {
        "shift_id": 379, "full_archive": True, "session": uid,
    }, content_type="application/json")
    assert response.status_code == 201
    clock.return_value += 600
    with patch("voice.replay.replay_frames", side_effect=HistoryUnavailable("injected read outage")):
        unavailable = client.get(f"/api/demo/replay/{uid}/")
    recovered = client.get(f"/api/demo/replay/{uid}/")
    assert unavailable.status_code == 503 and recovered.status_code == 200
    assert recovered.json()["state"]["replay"]["started_at"] == 100000
    DemoRide.objects.filter(pk=uid).delete()
reads.sort()
print(json.dumps(dict(runs=runs, cpu_s=round(time.process_time()-start_cpu, 3),
                      rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                      http_p50_ms=times[ceil(len(times)*.5)-1], http_p95_ms=times[ceil(len(times)*.95)-1],
                      parquet_p50_ms=reads[ceil(len(reads)*.5)-1], parquet_p95_ms=reads[ceil(len(reads)*.95)-1],
                      cache=cache, recovery=[unavailable.status_code, recovered.status_code]), indent=2))
