"""Verify the archive manifest and reader with footer reads and bounded windows."""
import json
import os
import resource
import subprocess
from collections import Counter
from pathlib import Path
from time import process_time

import django
import pyarrow.parquet as pq

django.setup()
from drivee_reader.feed_snapshots_reader import FeedSnapshots
from django.db import connection

assert not os.getenv("DJANGO_PRODUCTION")
base = Path(os.environ["DRIVEE_DATA_DIR"])
root = base / "processed/feed_snapshots"
index = base / "experiments/out/read_speed/rowgroups.sqlite"
manifest = json.loads((root / "manifest.json").read_text())
assert manifest["status"] == "complete"
begin = process_time()
assert {file.name for file in root.glob("*.parquet")} == {entry["file"] for entry in manifest["days"]}
rows = 0
codes = set()
groups = 0
for day in manifest["days"]:
    file = root / day["file"]
    assert file.stat().st_size == day["bytes"], file
    with pq.ParquetFile(file) as parquet:
        info = parquet.metadata
        assert info.num_rows == day["rows"], file
        assert parquet.schema_arrow.names == [field["name"] for field in manifest["schema"]], file
        rows += info.num_rows
        groups += info.num_row_groups
        for group in range(info.num_row_groups):
            codes.update(info.row_group(group).column(column).compression for column in range(info.num_columns))
assert rows == manifest["totals"]["rows"] and groups > 0 and codes == {"ZSTD"}
assert len(manifest["days"]) == manifest["totals"]["days"] == 21
ro = "ro" in subprocess.check_output(["findmnt", "-n", "-o", "OPTIONS", "-T", str(root)], text=True).split(",")
index_ro = "ro" in subprocess.check_output(["findmnt", "-n", "-o", "OPTIONS", "-T", str(index)], text=True).split(",")
assert ro and index_ro
shift_ids = (61871, 19921, 63357, 32807, 379, 56230)
with connection.cursor() as cursor:
    cursor.execute("SELECT shift_id FROM drivee_data.shifts WHERE shift_id = ANY(%s)", (list(shift_ids),))
    assert {row[0] for row in cursor} == set(shift_ids)

def fds():
    return Counter(os.readlink(path) for path in Path("/proc/self/fd").iterdir() if path.exists())

def archive_handles():
    return sum(count for name, count in fds().items() if ".parquet" in name or "rowgroups.sqlite" in name)

before = archive_handles()
observations = {}
max_open = 0
for _ in range(3):
    with FeedSnapshots(root, index) as reader:
        for shift in shift_ids:
            count = 0
            parquet_reads = 0
            for batch in reader.shift(shift, columns=("shift_id",)):
                assert all(value == shift for value in batch.column(0).to_pylist())
                count += batch.num_rows
                max_open = max(max_open, reader.open_files)
            parquet_reads = reader.stats["groups_read"]
            assert count > 0
            observations[shift] = {"rows": count, "row_groups_read": parquet_reads}
    assert archive_handles() == before
print(json.dumps({"files": 21, "rows": rows, "groups": groups, "compression": sorted(codes),
                  "read_only": [ro,index_ro], "shifts": observations, "fd_before": before,
                  "fd_after": archive_handles(), "max_open_parquet": max_open,
                  "cpu_s": process_time() - begin, "rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, indent=2))
