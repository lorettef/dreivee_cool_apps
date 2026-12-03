"""Audit original mock journals without changing rows or estimating official relevance."""
import csv
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

root, matrix, kind, app_version = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
run = root / ("wall-" + kind)
package = root / "fixture"
journal = run / "LEDOROOB_log.csv"
trace = json.loads((run / "diagnostics.json").read_text())

def load(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))

def signature(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

frames = load(package / "feed_snapshots.csv")
orders = {row["order_id"]: row for row in load(package / "orders.csv")}
notices = load(package / "smart_notifications.csv")
start = datetime.fromisoformat(frames[0]["ts"])
rows = load(journal)
assert list(rows[0]) == ["ts", "speaker", "order_id", "action", "bid", "text", "real_ts"]
assistant = [row for row in rows if row["speaker"] == "assistant" and row["action"] == "recommend"]
marks = (0, 65, 130, 195, 260, 325, 430, 500, 565)
covered, late = set(), []
repeated, stale, audibles = Counter(), [], []
seen = set()
for row in assistant:
    point = datetime.fromisoformat(row["ts"])
    offset = (point-start).total_seconds()
    order = row["order_id"]
    possible_frames = [item for item in frames if datetime.fromisoformat(item["ts"]) <= point]
    frame = possible_frames[-1] if possible_frames else None
    ids = frame["order_ids"].split(";") if frame else []
    active = [item for item in notices if item["order_id"] == order and
              0 <= (point-datetime.fromisoformat(item["sent_ts"])).total_seconds() < 15]
    has_feed = order in ids
    if not 0 <= offset < 600 or order not in orders or (not has_feed and not active):
        stale.append({"order":order, "offset_s":offset})
        continue
    real = datetime.fromisoformat(row["real_ts"].replace("Z","+00:00"))
    if real.tzinfo is None:
        real = real.replace(tzinfo=timezone.utc)
    epoch_ms = real.timestamp()*1000
    proposal = next((entry for entry in sorted(trace["advice"], key=lambda item:item["at_ms"], reverse=True)
                     if entry["stage"]=="proposal" and entry.get("order")==order and entry["epoch_ms"] <= epoch_ms), {})
    source = proposal.get("source","feed" if has_feed else "notice")
    if source == "notice" and active:
        offer = active[-1]
        fare, pickup = int(offer["price"]), int(offer["pickup_m"])
        episode = offer["sent_ts"]
    elif has_feed:
        fare, pickup = int(orders[order]["passenger_price"]), int(frame["pickup_m"].split(";")[ids.index(order)])
        episode = next((item["ts"] for item in reversed(possible_frames)
                        if order not in item["order_ids"].split(";")), frames[0]["ts"])
        source = "feed"
    else:
        stale.append({"order":order,"offset_s":offset,"source":source})
        continue
    opportunity = max(mark for mark in marks if mark <= offset)
    if opportunity not in covered and offset - opportunity >= 10:
        late.append({"window_s":opportunity, "first_advice_s":offset})
    covered.add(opportunity)
    pickup_minutes = max(1, (pickup + 332)//333)
    trip_minutes = (int(orders[order]["trip_duration_s"]) + 59)//60
    token = (order, episode, source, fare, pickup_minutes)
    if token in seen:
        repeated[order] += 1
    seen.add(token)
    audibles.append({"order":order,"offset_s":offset,"source":source,"version":proposal.get("version"),
                     "potential_hourly":60*fare/(pickup_minutes+trip_minutes)})
origins = {
    "origin": "synthetic_fixture", "run_type": "synthetic", "run_id": trace["session"],
    "session_id": trace["session"], "app_version": app_version,
    "shift_start": start.isoformat(" "), "shift_end": (start+timedelta(seconds=600)).isoformat(" "),
    "real_start": datetime.fromtimestamp(trace["server_start"], timezone.utc).replace(tzinfo=None).isoformat(),
    "providers": {"stt":"fixture transcript", "tts":"fixture MP3", "llm":"disabled"},
    "log_sha256": signature(journal), "label_source": None,
    "package_sha256": {file.name:signature(file) for file in list(package.glob("*.csv"))+[matrix]},
}
(run / "run-manifest.json").write_text(json.dumps(origins, indent=2)+"\n", encoding="utf-8")
summary = {
    "attribution": "recommend rows in this run with no explicit request for a recommendation",
    "recommendations":len(assistant), "unique_orders":len({row["order_id"] for row in assistant}),
    "first_six_covered":len(set(marks[:6]) & covered),
    "first_six_missed":sorted(set(marks[:6]) - covered),
    "all_windows_without_audible_advice":sorted(set(marks) - covered),
    "late_first_at_least_10s":late, "stale":stale, "unchanged_repeats":dict(repeated),
    "available_first_audio_ack":sum(entry["stage"]=="audio_started" and entry["status"]==204 for entry in trace["advice"]),
    "command_events":trace["commands"], "command_failures":trace["errors"],
    "final_preferences":trace["final_preferences"], "observed_end_ms":trace["end_ms"],
    "p_r_f1":"NOT_EVALUABLE", "audible_advice":audibles,
}
(run / "summary.json").write_text(json.dumps(summary, indent=2)+"\n", encoding="utf-8")
print(json.dumps(summary, indent=2))
