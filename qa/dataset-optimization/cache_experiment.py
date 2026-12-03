"""Compare process-local archive cache choices on the isolated QA dataset."""
import json
import os
import sys
import time
from collections import OrderedDict, Counter
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Barrier, Lock

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from django.db import connections
from voice import replay


def size(value):
    seen = set()

    def visit(item):
        if id(item) in seen:
            return 0
        seen.add(id(item))
        total = sys.getsizeof(item)
        if isinstance(item, dict):
            return total + sum(visit(k) + visit(v) for k, v in item.items())
        if isinstance(item, (list, tuple)):
            return total + sum(map(visit, item))
        return total

    return visit(value)


load = getattr(replay.archive_slice, "__wrapped__", replay.archive_slice)
keys = []
for shift_id in (39606, 32059, 61871, 19921, 63357, 70746):
    shift = replay.archive_shift(shift_id)
    keys.append((shift_id, shift["start"], shift["preview_end"]))


def experiment(capacity, budget, singleflight, concurrent):
    lock, cache, inflight, counts = Lock(), OrderedDict(), {}, Counter()
    bytes_held = peak = 0

    def get(key):
        nonlocal bytes_held, peak
        with lock:
            if key in cache:
                counts["hits"] += 1
                cache.move_to_end(key)
                return cache[key][0]
            future = inflight.get(key) if singleflight else None
            owner = future is None
            if owner:
                counts["loads"] += 1
                future = Future()
                if singleflight:
                    inflight[key] = future
            else:
                counts["joined"] += 1
        if not owner:
            return future.result()
        try:
            value = load(*key)
            weight = size(value)
            with lock:
                if capacity is None or capacity > 0:
                    if key not in cache:
                        cache[key] = value, weight
                        bytes_held += weight
                    while ((capacity is not None and len(cache) > capacity) or
                           (budget is not None and bytes_held > budget)):
                        bytes_held -= cache.popitem(last=False)[1][1]
                peak = max(peak, bytes_held)
            future.set_result(value)
            return value
        except Exception as exc:
            future.set_exception(exc)
            raise
        finally:
            with lock:
                if singleflight:
                    inflight.pop(key)

    started = time.perf_counter()
    if concurrent:
        barrier = Barrier(3)

        def worker():
            try:
                barrier.wait(timeout=5)
                get(keys[4])
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=3) as executor:
            list(executor.map(lambda _: worker(), range(3)))
    else:
        for key in keys[:3] * 4:
            get(key)
    return {"ms": round((time.perf_counter() - started) * 1000, 3), "peak_cache_bytes": peak, **counts}


measurements = {"window_bytes": {key[0]: size(load(*key)) for key in keys}}
for label, capacity, budget, singleflight in (
    ("lru2", 2, None, False), ("lru3", 3, None, False), ("lru4", 4, None, False),
    ("byte_budget", None, 4 * 1024 * 1024, False),
    ("singleflight", 0, None, True), ("lru2_singleflight", 2, None, True),
    ("bounded_singleflight", 4, 4 * 1024 * 1024, True),
):
    measurements[label] = {"alternating": experiment(capacity, budget, singleflight, False),
                           "same_window_concurrent": experiment(capacity, budget, singleflight, True)}
print(json.dumps(measurements, indent=2))
