"""Read-only, row-group-sized integrity audit. Run under the local Django image."""

import hashlib
import json
import os
import resource
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path

import django
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from django.db import connection, transaction


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "blake2s").hexdigest()


def database_references():
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SELECT shift_id, driver_id, shift_start, shift_end FROM drivee_data.shifts")
            shifts = {key: (driver, start, end) for key, driver, start, end in cursor}
            cursor.execute("SELECT min(order_id), max(order_id) FROM drivee_data.orders")
            minimum, maximum = cursor.fetchone()
        if minimum <= 0 or maximum > 20_000_000:
            raise RuntimeError("Order ID range exceeds the bounded bitmap")
        known = bytearray((maximum + 8) // 8)
        with connection.connection.cursor(name="dataset_audit_orders") as cursor:
            cursor.execute("SELECT order_id FROM drivee_data.orders")
            for (key,) in cursor:
                known[key // 8] |= 1 << (key % 8)
    return shifts, pa.Array.from_buffers(pa.bool_(), maximum + 1, [None, pa.py_buffer(known)])


def main():
    start, cpu = time.perf_counter(), time.process_time()
    root = Path(os.environ["DRIVEE_DATA_DIR"])
    folder = root / "processed/feed_snapshots"
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    index = root / "experiments/out/read_speed/rowgroups.sqlite"
    shifts, order_bits = database_references()
    totals, counts, entries, empty_by_shift = Counter(), Counter(), Counter(), Counter()
    drivers, days, checked_columns = set(), [], set()
    end_tail = None
    with sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        quick_check = db.execute("PRAGMA quick_check").fetchone()[0]
        index_manifest = db.execute("SELECT value FROM meta WHERE key='manifest_blake2s'").fetchone()[0]
        indexed_files = {name: (key, size, hash_) for key, name, size, hash_ in db.execute("SELECT * FROM files")}
        for day in manifest["days"]:
            file = folder / day["file"]
            key, indexed_size, indexed_hash = indexed_files[file.name]
            groups = {group: (low, high) for group, low, high in db.execute(
                "SELECT group_id, ts_min, ts_max FROM row_groups WHERE file_id=?", (key,))}
            ids = {}
            for table, field in (("driver_group", "driver_id"), ("shift_group", "shift_id")):
                per_group = defaultdict(set)
                for value, group in db.execute(f"SELECT {field}, group_id FROM {table} WHERE file_id=?", (key,)):
                    per_group[group].add(value)
                ids[field] = per_group
            actual_hash = digest(file)
            parquet = pq.ParquetFile(file)
            actual_size = file.stat().st_size
            checked_columns.update(parquet.schema_arrow.names)
            day_rows = parquet.metadata.num_rows
            day_groups = parquet.metadata.num_row_groups
            day_stats = Counter()
            sample_min, sample_max = None, None
            if set(groups) != set(range(day_groups)):
                totals["group_number_mismatches"] += 1
            for number in range(day_groups):
                group = parquet.read_row_group(number, use_threads=False).combine_chunks()
                stamp = group["ts"].chunk(0)
                low_high = pc.min_max(stamp)
                low, high = low_high[0].as_py(), low_high[1].as_py()
                sample_min = low if sample_min is None else min(low, sample_min)
                sample_max = high if sample_max is None else max(high, sample_max)
                low_ms, high_ms = (pa.scalar(item, type=pa.timestamp("ms")).value for item in (low, high))
                totals["index_timestamp_mismatches"] += groups.get(number) != (low_ms, high_ms)
                stats = parquet.metadata.row_group(number).column(parquet.schema_arrow.get_field_index("ts")).statistics
                totals["footer_timestamp_mismatches"] += not stats or stats.min != low or stats.max != high
                for field in ("driver_id", "shift_id"):
                    actual = set(pc.unique(group[field]).to_pylist())
                    totals["index_membership_mismatches"] += actual != ids[field].get(number)
                    if field == "driver_id":
                        drivers.update(actual)
                order_ids = group["order_ids"]
                distances = group["pickup_m"]
                lengths = pc.list_value_length(order_ids)
                distance_lengths = pc.list_value_length(distances)
                is_empty = pc.equal(lengths, 0)
                flattened = pc.list_flatten(order_ids)
                present = pc.take(order_bits, pc.if_else(pc.less(flattened, len(order_bits)), flattened, 0))
                day_stats["order_elements"] += len(flattened)
                day_stats["pickup_elements"] += pc.sum(distance_lengths).as_py()
                day_stats["empty_orders"] += pc.sum(is_empty).as_py()
                day_stats["other_rows"] += pc.sum(pc.equal(group["driver_zone"], "other")).as_py()
                totals["mismatched_list_lengths"] += pc.sum(pc.not_equal(lengths, distance_lengths)).as_py()
                totals["unknown_order_references"] += len(flattened) - (pc.sum(present).as_py() or 0)
                totals["negative_pickups"] += pc.sum(pc.less(pc.list_flatten(distances), 0)).as_py() or 0
                totals["null_values"] += sum(column.null_count for column in group.columns) + flattened.null_count
                ticks = pc.cast(stamp, pa.int64())
                totals["time_inversions"] += pc.sum(pc.less(ticks.slice(1), ticks.slice(0, len(ticks) - 1))).as_py() or 0
                keys = group.select(["ts", "driver_id", "radius_m"])
                unique_keys = keys.group_by(["ts", "driver_id", "radius_m"], use_threads=False).aggregate([])
                totals["duplicate_snapshot_keys"] += len(keys) - len(unique_keys)
                head_keys = unique_keys.filter(pc.equal(unique_keys["ts"], low)).to_pylist()
                tail_keys = unique_keys.filter(pc.equal(unique_keys["ts"], high)).to_pylist()
                head = {(row["driver_id"], row["radius_m"]) for row in head_keys}
                tail = {(row["driver_id"], row["radius_m"]) for row in tail_keys}
                if end_tail and end_tail[0] == low:
                    totals["duplicate_snapshot_keys"] += len(head & end_tail[1])
                    if low == high:
                        tail |= end_tail[1]
                elif end_tail and end_tail[0] > low:
                    totals["time_inversions"] += 1
                end_tail = (high, tail)
                by_shift = pa.table({"shift_id": group["shift_id"], "driver_id": group["driver_id"],
                                     "ts": stamp, "length": lengths, "empty": pc.cast(is_empty, pa.int8())})
                for row in by_shift.group_by(["shift_id", "driver_id"], use_threads=False).aggregate(
                        [("ts", "count"), ("ts", "min"), ("ts", "max"), ("length", "sum"), ("empty", "sum")]).to_pylist():
                    shift_id = row["shift_id"]
                    counts[shift_id] += row["ts_count"]
                    entries[shift_id] += row["length_sum"]
                    empty_by_shift[shift_id] += row["empty_sum"]
                    ref = shifts.get(shift_id)
                    if not ref:
                        totals["rows_without_shift"] += row["ts_count"]
                    elif row["driver_id"] != ref[0]:
                        totals["rows_with_wrong_driver"] += row["ts_count"]
                    if ref and (row["ts_min"] < ref[1] or row["ts_max"] > ref[2]):
                        outside = pc.and_(pc.equal(group["shift_id"], shift_id),
                                          pc.or_(pc.less(stamp, ref[1]), pc.greater(stamp, ref[2])))
                        totals["rows_outside_shift"] += pc.sum(outside).as_py() or 0
            match = (actual_hash == indexed_hash == day["blake2s"] and actual_size == indexed_size == day["bytes"]
                     and day_rows == day["rows"] and str(sample_min) == day["ts_min"] and str(sample_max) == day["ts_max"]
                     and all(day_stats[field] == day[field] for field in day_stats))
            days.append(dict(file=file.name, bytes=actual_size, rows=day_rows, groups=day_groups,
                             ts_min=str(sample_min), ts_max=str(sample_max), manifest_match=match))
            totals.update(day_stats)
            totals.update(rows=day_rows, groups=day_groups, parquet_bytes=actual_size)
    print(json.dumps({"days": days, "columns": sorted(checked_columns), "index_bytes": index.stat().st_size,
                      "index_quick_check": quick_check, "index_manifest_match": digest(manifest_path) == index_manifest,
                      "manifest_files_match": set(indexed_files) == {file.name for file in folder.glob("*.parquet")},
                      "totals": totals, "distinct_drivers": len(drivers), "distinct_shifts": len(counts),
                      "pg_shifts_without_feed": len(shifts.keys() - counts.keys()),
                      "heaviest_by_rows": counts.most_common(3), "heaviest_by_orders": entries.most_common(3),
                      "heaviest_by_empty": empty_by_shift.most_common(3),
                      "seconds": round(time.perf_counter() - start, 3), "cpu_seconds": round(time.process_time() - cpu, 3),
                      "max_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, indent=2))


main()
