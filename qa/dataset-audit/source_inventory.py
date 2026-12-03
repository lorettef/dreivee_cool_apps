"""Verify raw feed bytes against the manifest and count structured CSV rows."""
import csv
import hashlib
import json
import time
from pathlib import Path

root = Path(__file__).resolve().parents[2] / "data"
started = time.perf_counter()
manifest = json.loads((root / "processed/feed_snapshots/manifest.json").read_text())
files = {}
for name in ("bids", "orders", "shifts", "smart_notifications", "zone_demand", "zone_distances"):
    file = root / (name + ".csv")
    with file.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        header = next(rows)
        files[file.name] = {"bytes": file.stat().st_size, "rows": sum(1 for _ in rows), "columns": header}
feed = root / "feed_snapshots.csv"
hash_ = hashlib.blake2s()
lines = 0
last = b"\n"
with feed.open("rb") as stream:
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        hash_.update(block)
        lines += block.count(b"\n")
        last = block[-1:]
files[feed.name] = {"bytes": feed.stat().st_size, "data_lines": lines - int(last == b"\n"),
                    "hash_matches_manifest": hash_.hexdigest() == manifest["source"]["blake2s"],
                    "size_matches_manifest": feed.stat().st_size == manifest["source"]["bytes"]}
dump = root / "backups/drivee_data.dump"
if dump.exists():
    files["drivee_data.dump"] = {"bytes": dump.stat().st_size}
print(json.dumps({"files": files, "seconds": round(time.perf_counter() - started, 3)}, indent=2))
