"""Django QA benchmark, with no historical archive or provider calls."""
import json
import resource
import time
from math import ceil
from statistics import median
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from redis import Redis

from voice import order_scoring as scoring, replay, work_area
from voice.demo_ride import initial_state
from voice.models import DemoRide


ORIGIN = work_area.DRIVER_START


def describe(values):
    ordered = sorted(values)
    return {"p50_ms": round(median(values), 5), "p95_ms": round(ordered[ceil(.95 * len(values)) - 1], 5)}


def elapsed(function):
    before = time.perf_counter_ns()
    value = function()
    return value, (time.perf_counter_ns() - before) / 1e6


def prepare(size):
    return {str(i + 1): {"fare": 150 + i % 600, "counter_limit": 800 + i % 200,
                         "pickup_m": i % 3500, "pickup_minutes": max(1, ceil((i % 3500) / 333)),
                         "trip_minutes": ceil((121 + i % 1700) / 60),
                         "seconds": 121 + i % 1700, "suggested_fare": 150 + i % 600}
            for i in range(size)}


def rank_exact(keys, orders, mode):
    ranked = []
    for key in keys:
        order = orders[key]
        price = max(order["fare"], mode.get("min_fare") or 0)
        if (price > order["counter_limit"] or not scoring.matches_pickup(mode, order)
                or not work_area.matches(mode, order, ORIGIN)):
            continue
        rate = order["fare"] * 3600 / (order["seconds"] + order["pickup_m"] * 60 / 333)
        if rate >= scoring.MIN_GROSS_RUBLES_PER_HOUR:
            ranked.append((key, rate, price))
    return sorted(ranked, key=lambda value: -value[1])


class Stage04Benchmark(TestCase):
    def test_scoring_and_http(self):
        sizes = {}
        start_cpu = time.process_time()
        with (
            patch.object(Redis, "execute_command", autospec=True, side_effect=AssertionError("unexpected Redis call")) as redis,
            patch.object(replay, "replay_frames", side_effect=AssertionError("unexpected archive read")) as parquet,
        ):
            for size in (1, 10, 20, 50, 100, 500, 1000):
                samples = {}
                def timed(name, function):
                    result, duration = elapsed(function)
                    samples.setdefault(name, []).append(duration)
                    return result

                state = initial_state()
                state["orders"] = prepare(size)
                state["visible"] = list(state["orders"])
                mode = state["earnings"]
                for _ in range(100):
                    orders = timed("prepare_synthetic_features", lambda: prepare(size))
                    keys = timed("availability", lambda: scoring.available_order_ids(state))
                    terms = timed("economics_and_constraints", lambda: [(key, scoring.offer_terms(orders[key], mode, ORIGIN))
                                                                         for key in keys])
                    valid = timed("drop_ineligible", lambda: [(key, *term) for key, term in terms if term])
                    ranked = timed("sort", lambda: sorted(valid, key=lambda value: -value[1]))
                    projected = timed("format_selection", lambda: {"order": ranked[0][0], "bid": ranked[0][2]} if ranked else {})
                    actual = timed("production_ranking", lambda: scoring.ranked_offers(keys, orders, mode, ORIGIN))
                    self.assertEqual(bool(projected), bool(actual))
                    timed("exact_seconds_math_and_sort", lambda: rank_exact(keys, orders, mode))
                ride = DemoRide.objects.create(pk=uuid4(), state=state)
                sql = []
                times = []
                for _ in range(12):
                    with CaptureQueriesContext(connection) as queries:
                        response, duration = elapsed(lambda: self.client.post("/api/demo/recommendation/", {
                            "session": str(ride.pk), "request_id": str(uuid4()), "revision": 0,
                        }))
                    self.assertEqual(response.status_code, 200)
                    sql.append(len(queries))
                    times.append(duration)
                sizes[size] = {**{name: describe(values) for name, values in samples.items()},
                               "http_handler": describe(times), "sql_queries": sorted(set(sql))}
        print(json.dumps({"sizes": sizes, "cpu_seconds": round(time.process_time() - start_cpu, 3),
                          "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                          "redis_calls": redis.call_count, "parquet_calls": parquet.call_count}))
