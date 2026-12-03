"""Measure the Parquet/SQLite reader alone over six local shifts."""

import json
import os
import resource
from pathlib import Path
from time import perf_counter, process_time

from drivee_reader.feed_snapshots_reader import FeedSnapshots


assert not os.getenv("DJANGO_PRODUCTION"), "Use local QA only"
base = Path(os.environ["DRIVEE_DATA_DIR"])
start_cpu = process_time()
start = perf_counter()
counts = {}
with FeedSnapshots(base / "processed/feed_snapshots", base / "experiments/out/read_speed/rowgroups.sqlite") as reader:
    for shift in (61871, 19921, 63357, 32807, 379, 56230):
        counts[shift] = sum(batch.num_rows for batch in reader.shift(shift))
        assert counts[shift] > 0
print(json.dumps({"shift_rows": counts, "seconds": round(perf_counter() - start, 3),
                  "cpu_s": round(process_time() - start_cpu, 3),
                  "process_max_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, indent=2))
