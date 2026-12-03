"""Profile authenticated QA endpoints and isolate database lock waiting."""
import json
import math
import os
import resource
import sys
import time
from collections import Counter, defaultdict
from contextlib import ExitStack
from functools import wraps
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from threading import Event, local
from unittest.mock import patch
from uuid import uuid4

import django

assert os.environ.get("DJANGO_PRODUCTION", "") in ("", "0")
assert os.environ.get("DRIVEE_AI_LIVE_EGRESS", "0") == "0"
django.setup()
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections, transaction
from django.test import Client
from voice.models import DemoRide
from voice import demo_api, order_scoring, replay, session_access
from rest_framework.renderers import JSONRenderer

root = Path(sys.argv[1])
files = {name: (root / name).read_bytes() for name in (
    "orders.csv", "feed_snapshots.csv", "smart_notifications.csv", "zone_distances.csv",
)}
cpu = time.process_time()
client = Client(HTTP_HOST="localhost", REMOTE_ADDR="198.18.86.22")
sessions = []
samples = defaultdict(list)
measurement = local()
instrumentation = ExitStack()


def profile(module, member, phase):
    function = getattr(module, member)
    @wraps(function)
    def measured(*args, **kwargs):
        phases = getattr(measurement, "phases", None)
        if phases is None:
            return function(*args, **kwargs)
        started = time.perf_counter_ns()
        try:
            return function(*args, **kwargs)
        finally:
            phases[phase] += (time.perf_counter_ns() - started) / 1e6
    instrumentation.enter_context(patch.object(module, member, measured))


for scope, method, label in (
    (session_access, "browser_owner", "owner_cookie"),
    (replay, "refresh", "refresh_inclusive"),
    (replay, "csv_timeline", "dataset_inclusive"),
    (order_scoring, "available_order_ids", "available_filter"),
    (order_scoring, "offer_terms", "score_terms"),
    (demo_api, "result", "response_state_inclusive"),
    (JSONRenderer, "render", "json_render"),
):
    profile(scope, method, label)


atomic_enter = transaction.Atomic.__enter__
atomic_exit = transaction.Atomic.__exit__


def timed_enter(self):
    result = atomic_enter(self)
    if getattr(measurement, "phases", None) is not None:
        self.qa_perf_started_ns = time.perf_counter_ns()
    return result


def timed_exit(self, *args):
    try:
        return atomic_exit(self, *args)
    finally:
        if hasattr(self, "qa_perf_started_ns"):
            measurement.phases["transaction_inclusive"] += (time.perf_counter_ns() - self.qa_perf_started_ns) / 1e6


instrumentation.enter_context(patch.object(transaction.Atomic, "__enter__", timed_enter))
instrumentation.enter_context(patch.object(transaction.Atomic, "__exit__", timed_exit))


def capture(name, invoke):
    queries = []
    def track(execute, sql, params, many, ctx):
        before = time.perf_counter_ns()
        try:
            return execute(sql, params, many, ctx)
        finally:
            verb = sql.lstrip().split()[0]
            key = "SELECT_FOR_UPDATE" if "FOR UPDATE" in sql else verb
            queries.append((key, (time.perf_counter_ns() - before) / 1e6))
    started = time.perf_counter_ns()
    phases = measurement.phases = defaultdict(float)
    try:
        with connection.execute_wrapper(track):
            result = invoke()
    finally:
        measurement.phases = None
    samples[name].append({"ms": (time.perf_counter_ns() - started) / 1e6, "status": result.status_code,
                          "phases_ms": dict(phases), "sql": dict(Counter(key for key, _ in queries)),
                          "sql_execution_ms": sum(ms for _, ms in queries), "bytes": len(result.content)})
    assert result.status_code in (200, 201, 204), (name, result.status_code, result.content[:400])
    return result.json() if result.content else {}


def new_session():
    reply = capture("prepare", lambda: client.post("/api/demo/replay/final/", {
        Path(name).stem: SimpleUploadedFile(name, value) for name, value in files.items()
    }))
    sid = reply["session"]
    sessions.append(sid)
    url = f"/api/demo/replay/{sid}/"
    initial = capture("start", lambda: client.patch(url))
    return sid, url, initial["state"]["revision"]


def describe(rows):
    values = sorted(row["ms"] for row in rows)
    return {"n": len(values), "p50_ms": median(values),
            "p95_ms": values[math.ceil(.95 * len(values)) - 1],
            "p99_ms": values[math.ceil(.99 * len(values)) - 1],
            "max_ms": values[-1],
            "status": dict(Counter(row["status"] for row in rows)),
            "query_profiles": list({json.dumps(row["sql"], sort_keys=True) for row in rows}),
            "phase_p50_ms": {name: median(row["phases_ms"].get(name, 0) for row in rows)
                             for name in sorted(set().union(*(row["phases_ms"] for row in rows)))},
            "median_sql_ms": median(row["sql_execution_ms"] for row in rows),
            "median_body_bytes": median(row["bytes"] for row in rows)}


try:
    sid, url, rev = new_session()
    foreign = Client(HTTP_HOST="localhost", REMOTE_ADDR="198.18.86.23")
    assert foreign.get(url).status_code == 404

    def post(name, endpoint="recommendation", **fields):
        body = {"session": sid, "revision": rev, "request_id": str(uuid4()), **fields}
        return capture(name, lambda: client.post(f"/api/demo/{endpoint}/", body, content_type="application/json"))

    for _ in range(32):
        capture("snapshot", lambda: client.get(url))
        proposal = post("proposal")
        facts = {"candidate": proposal["order"], "order_version": proposal["order_version"], "bid": proposal["bid"]}
        post("validate", validate_only=True, **facts)
        claim = post("claim", await_delivery=True, **facts)["claim"]
        post("release", release=claim)

    claim = post("claim", await_delivery=True, **facts)["claim"]
    post("audio_started", audio_started=claim)
    post("release_after_audio", release=claim)
    assert not post("after_audio")
    earnings_uid, _, earnings_revision = new_session()
    for _ in range(12):
        capture("earnings_voice_fast_path", lambda: client.post("/api/voice/answer/", {
            "transcript": "Сколько заработал?",
            "demo": {"session": earnings_uid, "revision": earnings_revision, "request_id": str(uuid4())},
        }, content_type="application/json"))
    ride = DemoRide.objects.get(pk=sid)
    plan = DemoRide.objects.filter(pk=sid, owner=ride.owner, state__has_key="replay").explain(analyze=True, buffers=True)

    def holder(ready, release):
        try:
            with transaction.atomic():
                DemoRide.objects.select_for_update().get(pk=sid)
                ready.set()
                if not release.wait(5):
                    raise TimeoutError("test lock release")
        finally:
            connections.close_all()

    def waiting_proposal():
        other = Client(HTTP_HOST="localhost", REMOTE_ADDR="198.18.86.25")
        other.cookies = client.cookies.copy()
        try:
            return capture("proposal_while_locked", lambda: other.post("/api/demo/recommendation/", {
                "session": sid, "revision": rev, "request_id": str(uuid4()),
            }, content_type="application/json"))
        finally:
            connections.close_all()

    lock_samples = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for _ in range(8):
            ready, release = Event(), Event()
            held = pool.submit(holder, ready, release)
            assert ready.wait(2)
            waiting = pool.submit(waiting_proposal)
            try:
                capture("snapshot_while_locked", lambda: client.get(url))
                until = time.monotonic() + 0.1
                while time.monotonic() < until:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            SELECT wait_event, count(*)
                            FROM pg_stat_activity
                            WHERE datname=current_database() AND wait_event_type='Lock'
                              AND query LIKE 'SELECT%voice_demoride%FOR UPDATE%'
                            GROUP BY wait_event
                        """)
                        events = cursor.fetchall()
                    if events:
                        lock_samples.extend(events)
                        time.sleep(.025)
                        break
                    time.sleep(.005)
                assert not waiting.done(), "proposal should be blocked by the row owner"
            finally:
                release.set()
            held.result(timeout=3)
            waiting.result(timeout=3)
    assert lock_samples, "expected PostgreSQL lock wait observation"
    print(json.dumps({"paths": {name: describe(rows) for name, rows in samples.items()},
                      "raw": samples, "row_lock_observations": lock_samples,
                      "ownership_plan": plan, "foreign_owner": 404,
                      "cpu_s": time.process_time() - cpu,
                      "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, indent=2))
finally:
    instrumentation.close()
    DemoRide.objects.filter(pk__in=sessions).delete()
    replay.final_slice.cache_clear()
