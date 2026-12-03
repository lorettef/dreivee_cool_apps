"""Profile six bounded historical shifts and the archive process independently."""
import json
import math
import os
import resource
import time
from datetime import timedelta
from pathlib import Path
from statistics import median
from unittest.mock import patch

import django

assert os.environ.get("DJANGO_PRODUCTION", "") in ("", "0")
django.setup()
from django.db import connection
from drivee_reader.feed_snapshots_reader import FeedSnapshots
from voice import replay

shifts = (61871, 19921, 63357, 32807, 379, 56230)
base = Path(os.environ["DRIVEE_DATA_DIR"])
cpu_start = time.process_time()
wall_start = time.perf_counter()


def distribution(values):
    ordered = sorted(values)
    return {"n": len(ordered), "p50_ms": median(ordered),
            "p95_ms": ordered[math.ceil(.95 * len(ordered))-1],
            "p99_ms": ordered[math.ceil(.99 * len(ordered))-1], "max_ms": ordered[-1]}


def resources():
    status = Path("/proc/self/status").read_text().splitlines()
    rss = next(int(line.split()[1]) for line in status if line.startswith("VmRSS:"))
    return {"rss_kib": rss, "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "fds": len(list(Path("/proc/self/fd").iterdir()))}


with connection.cursor() as cursor:
    cursor.execute("SELECT shift_id,shift_start,shift_end FROM drivee_data.shifts WHERE shift_id = ANY(%s)", (list(shifts),))
    records = {row[0]: row[1:] for row in cursor.fetchall()}
assert set(records) == set(shifts)

reader_rows = []
search = []
decode = []
original = FeedSnapshots._candidate_groups


def time_index(reader, *args):
    now = time.perf_counter_ns()
    result = original(reader, *args)
    search.append((time.perf_counter_ns() - now) / 1e6)
    return result


class MeasuredFile:
    def __init__(self, file):
        self.file = file

    def __getattr__(self, name):
        return getattr(self.file, name)

    def iter_batches(self, *args, **kwargs):
        generator = iter(self.file.iter_batches(*args, **kwargs))
        while True:
            tick = time.perf_counter_ns()
            try:
                batch = next(generator)
            except StopIteration:
                return
            decode.append((time.perf_counter_ns() - tick) / 1e6)
            yield batch


before = resources()
with patch.object(FeedSnapshots, "_candidate_groups", time_index):
    with FeedSnapshots(base / "processed/feed_snapshots", base / "experiments/out/read_speed/rowgroups.sqlite") as reader:
        get_file = reader.files.get
        reader.files.get = lambda path: MeasuredFile(get_file(path))
        names = [f"{records[shifts[0]][0].date().isoformat()}.parquet"]
        index_plan = list(reader._index.execute(
            "EXPLAIN QUERY PLAN SELECT files.name, shift_group.group_id FROM shift_group "
            "JOIN files USING(file_id) WHERE shift_id=? AND files.name IN (?) ORDER BY file_id,group_id",
            (shifts[0], *names),
        ))
        for i in range(3):
            for sid in shifts:
                start, end = records[sid]
                finish = min(start + timedelta(minutes=10), end)
                tick = time.perf_counter_ns()
                rows = sum(batch.num_rows for batch in reader.shift_window(sid, start, finish))
                reader_rows.append({"shift": sid, "round": i, "rows": rows,
                                    "window_reader_ms": (time.perf_counter_ns()-tick)/1e6,
                                    "stats": reader.stats, "files_open": reader.open_files})
after_reader = resources()

cold, warm = [], []
for sid in shifts:
    start, end = records[sid]
    begin = start.isoformat(" ")
    finish = min(start + timedelta(minutes=10), end).isoformat(" ")
    for index in range(11):
        now = time.perf_counter_ns()
        value = replay.archive_slice(sid, begin, finish, begin)
        assert value is not None
        (warm if index else cold).append((time.perf_counter_ns()-now)/1e6)
cache = replay.archive_slice.cache_info()
assert cache.currsize <= 4 and cache.bytes <= 4 * (2**20)

boundaries = []
for sid in shifts:
    start, end = records[sid]
    shift = {"shift_id": sid, "start": start.isoformat(" "), "end": end.isoformat(" "), "archive": True, "full_archive": True}
    for offset in (599.999, 600, 600.001):
        now = time.perf_counter_ns()
        assert replay.csv_timeline(shift, offset) is not None
        boundaries.append({"shift": sid, "offset": offset, "ms": (time.perf_counter_ns()-now)/1e6})

print(json.dumps({"reader": reader_rows, "lookup_ms": distribution(search) if search else None,
                  "parquet_batch_decode_plus_io_ms": distribution(decode) if decode else None,
                  "sqlite_plan": index_plan, "boundary_windows": boundaries,
                  "window_cold": distribution(cold), "window_warm": distribution(warm),
                  "cache": cache._asdict(), "before": before, "after_reader": after_reader,
                  "after_cache": resources(), "cpu_s": time.process_time() - cpu_start,
                  "wall_s": time.perf_counter() - wall_start}, indent=2))
