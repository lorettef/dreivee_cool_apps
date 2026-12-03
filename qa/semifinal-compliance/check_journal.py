"""Verify the synthetic journal format and scenario. This does not score the competition."""
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path


path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("mock-final-log.csv")
with path.open(encoding="utf-8-sig", newline="") as stream:
    reader = csv.DictReader(stream)
    assert reader.fieldnames == ["ts", "speaker", "order_id", "action", "bid", "text", "real_ts"]
    rows = list(reader)

real = []
for row in rows:
    assert row["text"] and (not row["order_id"] or row["order_id"].isdigit())
    assert row["action"] in ({"command"} if row["speaker"] == "driver" else {"announce", "recommend", "info"})
    assert row["speaker"] in {"driver", "assistant"}
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", row["ts"])
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}", row["real_ts"])
    assert not row["bid"] or re.search(rf"(?<!\d){re.escape(row['bid'])}(?!\d)", row["text"])
    real.append(datetime.fromisoformat(row["real_ts"]))

assert real == sorted(real)
recommendations = [row for row in rows if row["action"] == "recommend"]
assert [row["order_id"] for row in recommendations] == ["101", "102"]
assert "2025-12-01 10:00:00" <= recommendations[0]["ts"] < "2025-12-01 10:00:08"
assert "2025-12-01 10:00:08" <= recommendations[1]["ts"] < "2025-12-01 10:10:00"
assert [(row["text"], row["order_id"], row["bid"]) for row in rows if row["speaker"] == "driver"] == [
    ("А далеко ехать?", "101", ""), ("Бери", "102", ""),
]
latencies = [
    round((real[index + 1] - real[index]).total_seconds() * 1000)
    for index, row in enumerate(rows[:-1]) if row["speaker"] == "driver" and rows[index + 1]["speaker"] == "assistant"
]
print(json.dumps({"validation": "PASS", "synthetic": True, "rows": len(rows),
                  "recommendations": 2, "reply_latencies_ms": latencies}, ensure_ascii=False))
