"""Bounded local benchmark of archive reader and normal replay API."""

import json
import os
import resource
import statistics
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import local
from unittest.mock import patch
from uuid import uuid4

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from django.db import connections
from voice import history, replay

CANDIDATES = (39606, 32059, 61871, 42662, 41077, 22, 32807)
COLUMNS = {"shift_id", "ts", "order_ids", "pickup_m", "driver_zone"}
BASE_URL = "http://127.0.0.1:8000"


def ms(start):
    return round((time.perf_counter() - start) * 1000, 3)


def distribution(values):
    values = sorted(values)
    if not values:
        return {"n": 0}
    return {"n": len(values), "p50_ms": statistics.median(values),
            "p95_ms": values[(95 * len(values) + 99) // 100 - 1], "max_ms": values[-1]}


def io_counters():
    fields = {"rchar", "syscr", "read_bytes"}
    return {key: int(value) for key, value in (line.split(":") for line in Path("/proc/self/io").read_text().splitlines())
            if key in fields}


def rss_kib():
    return next(int(line.split()[1]) for line in Path("/proc/self/status").read_text().splitlines()
                if line.startswith("VmRSS:"))


def api(method, endpoint, data=None):
    started = time.perf_counter()
    request = urllib.request.Request(BASE_URL + endpoint, method=method,
                                     headers={"Content-Type": "application/json"},
                                     data=json.dumps(data).encode() if data is not None else None)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, ms(started), json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, ms(started), {}


def reader_probe(reader, shift_id, start, end):
    started = time.perf_counter()
    days = reader._days_covering(start, end)
    candidates = reader._candidate_groups("shift_group", "shift_id", shift_id, days)
    sqlite_ms = ms(started)
    opens_before = reader.files.opens
    before = io_counters()
    started = time.perf_counter()
    row_count = 0
    for batch in reader.shift_window(shift_id, start, end):
        row_count += batch.num_rows
    latency = ms(started)
    after = io_counters()
    opens = reader.files.opens - opens_before
    physical_size = scan_rows = 0
    for day in days:
        groups = {group for day_name, group in candidates if day_name == day}
        if not groups:
            continue
        parquet = reader.files.get(reader.data_dir / f"{day}.parquet")
        for index in groups.intersection(reader._groups_overlapping(parquet, start, end)):
            rg = parquet.metadata.row_group(index)
            scan_rows += rg.num_rows
            physical_size += sum(col.total_compressed_size for col in (rg.column(i) for i in range(rg.num_columns))
                                 if col.path_in_schema.split(".")[0] in COLUMNS)
    return {"sqlite_ms": sqlite_ms, "parquet_ms": latency, "output_rows": row_count, "candidate_rows": scan_rows,
            "compressed_columns_bytes": physical_size, "file_opens": opens, **reader.stats,
            "io_delta": {key: after[key] - before[key] for key in before}, "rss_kib": rss_kib()}


def main():
    shifts = tuple(dict.fromkeys([*CANDIDATES, *(int(value) for value in os.environ.get("AUDIT_EXTRA_SHIFTS", "").split())]))
    if len(shifts) > 12:
        raise ValueError("Choose at most twelve shifts")
    timings = local()
    original_rows = replay.archive_rows
    original_frames = replay.replay_frames

    def sql(query, params):
        start = time.perf_counter()
        try:
            return original_rows(query, params)
        finally:
            table = next((name for name in ("smart_notifications", "orders", "shifts") if f"drivee_data.{name}" in query), "other")
            timings.sql.append([table, ms(start)])

    def frames(*args):
        start = time.perf_counter()
        try:
            return original_frames(*args)
        finally:
            timings.parquet.append(ms(start))

    def metadata(id_):
        timings.sql = []
        return replay.archive_shift(id_)

    def prepare(meta):
        timings.sql, timings.parquet = [], []
        start = time.perf_counter()
        cpu = time.process_time()
        try:
            value = replay.archive_slice(meta["shift_id"], meta["start"], meta["preview_end"])
        except replay.ArchiveUnavailable as exc:
            return {"error": type(exc).__name__, "ms": ms(start), "rss_kib": rss_kib()}
        return {"ms": ms(start), "cpu_ms_process": round((time.process_time() - cpu) * 1000, 3),
                "parquet_ms": timings.parquet, "sql": timings.sql, "frames": len(value[2]), "orders": len(value[1]),
                "notices": len(value[4]), "rss_kib": rss_kib(), "process_max_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}

    per_shift, sessions = [], []
    with patch.object(replay, "archive_rows", sql), patch.object(replay, "replay_frames", frames):
        selected = [metadata(id_) for id_ in shifts]
        for meta in selected:
            id_ = meta["shift_id"]
            lookup = [ms_sample for _ in range(5) for ms_sample in (metadata(id_) and timings.sql[0][1],)]
            begin = replay.instant(meta["start"])
            preview = replay.instant(meta["preview_end"])
            end = replay.instant(meta["end"])
            with history._open_reader() as reader:
                reader_first = reader_probe(reader, id_, begin, preview)
                reader_warm = reader_probe(reader, id_, begin, preview)
                reader_full = reader_probe(reader, id_, begin, end)
            replay.archive_slice.cache_clear()
            cold = prepare(meta)
            warm = [prepare(meta) for _ in range(5)]
            uid = str(uuid4())
            lookup_http, lookup_ms, _ = api("GET", f"/api/demo/replay/?shift_id={id_}")
            status, ready_ms, ready = api("POST", "/api/demo/replay/", {
                "session": uid, "shift_id": id_, "manual_feed": False, "defer_start": True,
            })
            first = None
            polls = []
            if status < 300:
                path = f"/api/demo/replay/{uid}/"
                code, start_ms, opened = api("PATCH", path)
                sample = opened.get("state", {})
                first = {"status": code, "ms": start_ms, "feed": len(sample.get("feed_ids", [])),
                         "notices": len(sample.get("notification_ids", [])), "ranked": len(sample.get("smart_order_ids", []))}
                if code < 300:
                    for _ in range(5):
                        polls.append(api("GET", path)[1])
                    sessions.append(path)
            per_shift.append(dict(shift_id=id_, duration_seconds=(end - begin).total_seconds(),
                                  lookup=distribution(lookup), reader_first=reader_first, reader_warm=reader_warm,
                                  reader_full_window=reader_full, archive_cache_miss=cold,
                                  archive_cache_hit=distribution([item["ms"] for item in warm]), lookup_http=lookup_http,
                                  lookup_http_ms=lookup_ms, prepare_http=status, prepare_http_ms=ready_ms,
                                  initial_snapshot=first, warm_poll=distribution(polls)))
        replay.archive_slice.cache_clear()
        alternating = []
        for meta in selected[:3] * 4:
            alternating.append(prepare(meta))
        cache = replay.archive_slice.cache_info()._asdict()
        replay.archive_slice.cache_clear()

        def thread_probe(meta):
            try:
                return prepare(meta)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=3) as executor:
            concurrent = list(executor.map(thread_probe, selected[:3]))
        api_alternation = [api("GET", path)[0:2] for path in sessions[:3] * 4]
    print(json.dumps({"per_shift": per_shift, "alternating_django": alternating, "alternating_cache": cache,
                      "concurrent_django": concurrent, "alternating_api": api_alternation,
                      "peak_process_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, indent=2))


main()
