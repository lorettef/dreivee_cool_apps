"""Audit simultaneous feed frames without exporting order or driver IDs."""
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

folder = Path(os.environ["DRIVEE_DATA_DIR"]) / "processed/feed_snapshots"
fields = ["shift_id", "driver_id", "ts", "radius_m", "order_ids", "pickup_m"]
keys = ["shift_id", "ts"]
totals = Counter()
examples = Counter()


def inspect(batch):
    if not len(batch):
        return
    counts = batch.select(keys + ["driver_id"]).group_by(keys, use_threads=False).aggregate([("driver_id", "count")])
    repeated = counts.filter(pc.greater(counts["driver_id_count"], 1)).select(keys)
    if not len(repeated):
        return
    references = batch.select(keys).append_column("position", pa.array(range(len(batch)), type=pa.int32()))
    indexes = sorted(references.join(repeated, keys=keys, join_type="inner", use_threads=False)["position"].to_pylist())
    groups = defaultdict(list)
    for row in batch.take(indexes).to_pylist():
        groups[(row["shift_id"], row["ts"])].append(row)
    for (shift_id, _), frames in groups.items():
        totals["simultaneous_shift_timestamps"] += 1
        totals["extra_frames_at_same_time"] += len(frames) - 1
        radii = defaultdict(set)
        shapes = []
        for frame in frames:
            shape = tuple(zip(frame["order_ids"], frame["pickup_m"], strict=True))
            radii[frame["radius_m"]].add(shape)
            shapes.append(shape)
        totals["with_multiple_radii"] += len(radii) > 1
        totals["with_different_payloads"] += len(set(shapes)) > 1
        totals["with_same_radius_different_payloads"] += any(len(values) > 1 for values in radii.values())
        last = {key for key, _ in shapes[-1]}
        earlier = {key for shape in shapes[:-1] for key, _ in shape}
        omitted = len(earlier - last)
        totals["order_occurrences_absent_in_last_frame"] += omitted
        if omitted:
            totals["timestamps_dropping_an_earlier_order"] += 1
            examples[shift_id] += omitted


tail = None
for file in sorted(folder.glob("*.parquet")):
    parquet = pq.ParquetFile(file)
    for batch in parquet.iter_batches(columns=fields, batch_size=8192, use_threads=False):
        table = pa.Table.from_batches([batch])
        if tail is not None:
            table = pa.concat_tables([tail, table])
        last = table["ts"][-1]
        at_end = pc.equal(table["ts"], last)
        inspect(table.filter(pc.invert(at_end)))
        tail = table.filter(at_end)
if tail is not None:
    inspect(tail)
print(json.dumps({"totals": totals, "largest_shift_examples": examples.most_common(3)}, indent=2))
