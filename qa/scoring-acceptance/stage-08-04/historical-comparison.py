"""Compare five scoring policies on the pre-existing Stage 4 partitions."""
import json
import math
import os
import resource
import sys
import time
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import median
from unittest.mock import patch

import django
django.setup()
from django.db import connection, transaction
from voice import order_scoring as s, replay, work_area
from voice.demo_ride import initial_state

assert not os.getenv("DJANGO_PRODUCTION")
with open(sys.argv[1], encoding="utf-8-sig") as source:
    previous = json.load(source)["cohorts"]

origin = work_area.DRIVER_START
constraints = {"min_fare": 450, "max_pickup": 5, "max_pickup_m": 1300, "city_only": True}
cpu = time.process_time()
cohorts = {}
for group, cases in previous.items():
    picked = defaultdict(list)
    result = {"events": 0, "strata": Counter(), "windows": len(cases)}
    same = Counter()
    seen_orders = defaultdict(set)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")
        for case in cases:
            shift = case["shift"]
            start, end = replay.instant(case["start"]), replay.instant(case["end"])
            timeline = replay.archive_slice(shift, start.isoformat(), end.isoformat())
            trip = {str(row["order_id"]): row["trip_duration_s"] for row in replay.archive_rows(
                "SELECT order_id, trip_duration_s FROM drivee_data.orders WHERE order_id = ANY(%s)",
                [[int(key) for key in timeline[1]]])}
            edges = sorted({0, *timeline[3], *(edge for at, *_ in timeline[4]
                            for edge in (at, at + replay.NOTIFICATION_LIFETIME))})
            state = initial_state()
            state["replay"] = {"shift_id": shift, "started_at": 10000, "snapshot_feed": True}
            with patch.object(replay, "csv_timeline", return_value=timeline):
                for at in edges:
                    if not 0 <= at < (end - start).total_seconds():
                        continue
                    replay.refresh(state, math.nextafter(10000 + at, math.inf))
                    ids = s.available_order_ids(state)
                    orders, mode = state["orders"], state["earnings"]
                    personal = {**mode, **constraints}
                    exact_start = time.perf_counter_ns()
                    rates = {key: orders[key]["fare"] * 3600 /
                             (trip[key] + 60 * orders[key]["pickup_m"] / 333) for key in ids}
                    started = time.perf_counter_ns()
                    exact_ms = (started - exact_start)/1e6
                    a = s.ranked_offers(ids, orders, mode, origin)
                    a_ms = (time.perf_counter_ns() - started)/1e6
                    started = time.perf_counter_ns()
                    e = s.ranked_offers(ids, orders, personal, origin)
                    e_ms = (time.perf_counter_ns() - started)/1e6
                    started = time.perf_counter_ns()
                    b = max(ids, key=lambda key: orders[key]["fare"], default=None)
                    b_ms = (time.perf_counter_ns() - started)/1e6
                    started = time.perf_counter_ns()
                    c = min(ids, key=lambda key: orders[key]["pickup_m"], default=None)
                    c_ms = (time.perf_counter_ns() - started)/1e6
                    started = time.perf_counter_ns()
                    d = max(ids, key=rates.get, default=None)
                    d_ms = (time.perf_counter_ns() - started)/1e6 + exact_ms
                    timing = {"A":a_ms,"B":b_ms,"C":c_ms,"D":d_ms,"E":e_ms}
                    selectors = {"A":a[0][0] if a else None, "B":b, "C":c,
                                 "D":d if d and rates[d] >= 600 else None, "E":e[0][0] if e else None}
                    result["events"] += 1
                    hour = (start + timedelta(seconds=at)).hour
                    result["strata"][("night", "morning", "day", "evening")[hour//6]] += 1
                    result["strata"]["dense" if len(ids) >= 5 else "sparse"] += 1
                    result["strata"]["with_notice" if state["notification_ids"] else "no_notice"] += 1
                    result["strata"]["short_pickup_present" if any(orders[k]["pickup_m"] < 1000 for k in ids) else "no_short_pickup"] += 1
                    result["strata"]["short_trip_present" if any(trip[k] < 180 for k in ids) else "no_short_trip"] += 1
                    result["strata"]["long_pickup_present" if any(orders[k]["pickup_m"] > 2500 for k in ids) else "no_long_pickup"] += 1
                    result["strata"]["long_trip_present" if any(trip[k] > 900 for k in ids) else "no_long_trip"] += 1
                    for policy, key in selectors.items():
                        same[policy] += key == selectors["A"]
                        if not key:
                            continue
                        order = orders[key]
                        picked[policy].append((rates[key], order["fare"], order["pickup_m"], trip[key],
                                               s.offer_terms(order, personal, origin) is not None,
                                               timing[policy]))
                        seen_orders[policy].add(key)
    result["policies"] = {}
    for key in ("A", "B", "C", "D", "E"):
        values = picked[key]
        result["policies"][key] = {
            "selected": len(values), "unique_orders": len(seen_orders[key]), "agrees_with_A": same[key],
            "p50_actual_formula_unrounded": median(row[0] for row in values) if values else None,
            "p50_fare": median(row[1] for row in values) if values else None,
            "p50_pickup_m": median(row[2] for row in values) if values else None,
            "p50_trip_s": median(row[3] for row in values) if values else None,
            "passes_personal_limits": sum(row[4] for row in values),
            "rank_p50_ms": median(row[5] for row in values) if values else None,
        }
    cohorts[group] = result
print(json.dumps({"cohorts": cohorts, "E_known_synthetic_constraints": constraints,
                  "cpu_s": time.process_time() - cpu, "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                  "independent_labels": False}, indent=2))
