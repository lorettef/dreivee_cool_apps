"""Run with Django's isolated test database via the test runner."""
import json
import os
import resource
import time
from functools import wraps
from statistics import median, quantiles
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from voice import demo_api


class FinalOrderMeasurement(TestCase):
    def test_measure(self):
        samples = {}
        retry_sql = []
        retry_locks = []
        sample_count = int(os.environ.get("ORDER_MEASURE_SAMPLES", "32"))
        probe_stale = os.environ.get("ORDER_MEASURE_STALE", "1") == "1"
        trace = os.environ.get("ORDER_MEASURE_TRACE") == "1"
        traced = {}
        tracing_retry = False

        def watch(owner, name):
            original = getattr(owner, name)
            samples = traced[name] = []

            @wraps(original)
            def timed(*args, **kwargs):
                if not tracing_retry:
                    return original(*args, **kwargs)
                started = time.perf_counter_ns()
                try:
                    return original(*args, **kwargs)
                finally:
                    samples.append((time.perf_counter_ns() - started) / 1e6)

            self.enterContext(patch.object(owner, name, timed))

        if trace:
            watch(demo_api.replay, "refresh")
            watch(demo_api, "result")
            watch(demo_api.DemoCommandRequest, "to_internal_value")

        def measure(name, call):
            nonlocal tracing_retry
            durations = []
            def timed_query(execute, sql, params, many, context):
                started = time.perf_counter_ns()
                try:
                    return execute(sql, params, many, context)
                finally:
                    durations.append(("FOR UPDATE" in sql.upper(), (time.perf_counter_ns() - started) / 1e6))

            start = time.perf_counter_ns()
            tracing_retry = trace and name == "retry"
            try:
                with CaptureQueriesContext(connection) as queries, connection.execute_wrapper(timed_query):
                    response = call()
            finally:
                tracing_retry = False
            samples.setdefault(name, []).append(((time.perf_counter_ns() - start) / 1e6, len(queries)))
            if name == "retry":
                retry_sql.append(sum(elapsed for _, elapsed in durations))
                retry_locks.extend(elapsed for locked, elapsed in durations if locked)
            return response

        stale = duplicate = lost = 0
        cpu = time.process_time()
        for i in range(sample_count):
            key = str(1973100000 + i)
            files = {
                "orders": "order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"
                          f"{key},2025-12-01 11:59:59,20,29,450,500,300\n",
                "feed_snapshots": "ts,order_ids,pickup_m\n"
                                  f"2025-12-01 12:00:00,{key},500\n2025-12-01 12:00:05,{key},200\n",
                "smart_notifications": "sent_ts,order_id,pickup_m,price\n",
            }
            with patch("voice.demo_api.time.time", return_value=20000 + 100 * i) as clock:
                opened = self.client.post("/api/demo/replay/final/", {
                    name: SimpleUploadedFile(name + ".csv", csv.encode()) for name, csv in files.items()
                }).json()
                session = opened["session"]
                context = {"session": session, "revision": 0, "request_id": str(uuid4())}
                endpoint = "/api/demo/recommendation/"
                advice = measure("recommend", lambda: self.client.post(endpoint, context)).json()
                validation = {**context, "candidate": key, "order_version": advice["order_version"], "validate_only": True}
                clock.return_value += 5
                checked = measure("validate_stale", lambda: self.client.post(endpoint, validation))
                self.assertEqual(checked.status_code, 204)
                action = {**context, "action": "accept", "order": key, "expected_fare": 450,
                          "order_version": advice["order_version"]}
                if probe_stale:
                    expired = measure("accept_stale", lambda: self.client.post("/api/demo/command/", action)).json()
                    stale += expired["state"]["earnings"]["offer"] is None
                fresh = measure("snapshot", lambda: self.client.get(f"/api/demo/replay/{session}/")).json()["state"]
                valid = {**action, "revision": fresh["revision"], "request_id": str(uuid4()),
                         "order_version": fresh.get("order_versions", {}).get(key, advice["order_version"])}
                applied = measure("accept_current", lambda: self.client.post("/api/demo/command/", valid)).json()
                repeated = measure("retry", lambda: self.client.post("/api/demo/command/", valid)).json()
                duplicate += repeated["state"]["revision"] != applied["state"]["revision"]
                lost += (applied["state"]["earnings"]["offer"] or {}).get("order") != key
        print(json.dumps({
            "samples_per_operation": sample_count, "cpu_seconds": round(time.process_time() - cpu, 3),
            "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "retry_sql_p95_ms": round(quantiles(retry_sql, n=20)[18], 3),
            "retry_select_for_update_p95_ms": round(quantiles(retry_locks, n=20)[18], 3),
            "retry_trace": {name: {"calls": len(values), "total_ms": round(sum(values), 3)}
                            for name, values in traced.items()},
            "stale_actions_rejected": stale, "retries_with_extra_revision": duplicate,
            "expected_orders_missing_from_offer": lost,
            "operations": {name: {"p50_ms": round(median(ms), 3), "p95_ms": round(quantiles(ms, n=20)[18], 3),
                                  "queries_min": min(queries), "queries_max": max(queries)}
                           for name, rows in samples.items() for ms, queries in [zip(*rows)]},
        }, ensure_ascii=False))
