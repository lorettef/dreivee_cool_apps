"""Compare complete and prefix competition inputs with the same decision clock."""
import csv
import io
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import django
django.setup()
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from voice.models import FinalReplay

assert not os.getenv("DJANGO_PRODUCTION")
root = Path(sys.argv[1])
raw = {file.stem: file.read_text(encoding="utf-8") for file in root.glob("*.csv")}
at = "2026-12-05 23:55:05"
prefix = raw.copy()
for name in ("feed_snapshots", "smart_notifications"):
    lines = raw[name].splitlines()
    prefix[name] = "\n".join([lines[0], *(line for line in lines[1:] if line.split(",", 1)[0] <= at)]) + "\n"
lines = raw["orders"].splitlines()
prefix["orders"] = "\n".join(lines[:3]) + "\n"
with_history = raw.copy()
rows = list(csv.reader(io.StringIO(raw["orders"])))
output = io.StringIO()
writer = csv.writer(output)
writer.writerow(rows[0] + ["final_price", "status", "cancel_ts"])
for row in rows[1:]:
    writer.writerow(row + ["999999", "cancelled", "2026-12-05 23:59:59"])
with_history["orders"] = output.getvalue()

def run(files):
    client = Client(HTTP_HOST="localhost")
    with patch("time.time", return_value=10000) as clock:
        response = client.post("/api/demo/replay/final/", {
            name: SimpleUploadedFile(name + ".csv", value.encode()) for name, value in files.items()})
        assert response.status_code == 201, response.content
        session = response.json()["session"]
        url = f"/api/demo/replay/{session}/"
        assert client.patch(url).status_code == 200
        clock.return_value += 5
        snapshot = client.get(url).json()["state"]
        advice = client.post("/api/demo/recommendation/", {
            "session": session, "revision": snapshot["revision"], "request_id": str(uuid4())
        }).json()
        return snapshot, advice, FinalReplay.objects.get(pk=session).timeline

full, advice, timeline = run(raw)
short, short_advice, _ = run(prefix)
history, history_advice, extra = run(with_history)
first = "908020000000000000000000"
second = "908020000000000000000001"
assert set(full["visible"]) == {first, second}, full["visible"]
for candidate in (short, history):
    for field in ("orders", "visible", "feed_ids", "notification_ids", "order_versions", "recorded_sources", "earnings"):
        assert full[field] == candidate[field], field
assert timeline == extra
assert len(timeline[4]) == 57 and sum(map(len, timeline[4].values())) == 3249
assert timeline[4]["1"]["2"] == 480 and timeline[4]["2"]["1"] == 430, timeline[4]["1"]["2"]
first_order = full["orders"][first]
assert (first_order["fare"], first_order["pickup_m"], first_order["trip_minutes"]) == (230, 250, 2), first_order
assert timeline[1][first][0] == -2 and timeline[2][0][2] == 1
assert (first_order["pickup_area"], first_order["dropoff_area"]) == (1, 5)
assert first_order["notification_terms"]["fare"] == 480
assert first_order["notification_terms"]["pickup_m"] == 620
assert full["orders"][second]["fare"] == 247
assert full["orders"][second]["suggested_fare"] == 277
assert full["recorded_sources"]["notifications"][0] == {
    "offset": 4.0, "order_id": first, "pickup_m": 620, "price": 480}
assert advice.get("order"), advice
for candidate in (short_advice, history_advice):
    for field in ("order", "bid", "answer", "order_version"):
        assert advice.get(field) == candidate.get(field), field
print(json.dumps({"prefix_invariant": True, "historical_outcomes_ignored": True, "visible": full["visible"],
                  "recommended_order": advice["order"], "matrix_zones": len(timeline[4]),
                  "directed_meters": [timeline[4]["1"]["2"], timeline[4]["2"]["1"]], "features": first_order}, indent=2))
