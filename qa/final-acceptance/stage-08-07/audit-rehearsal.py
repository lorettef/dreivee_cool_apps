"""Verify rehearsal artifacts, match ten actions, and run the unchanged scorer."""
import csv
import hashlib
import json
import math
import re
import sys
from bisect import bisect_right
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

HOME = Path(__file__).resolve().parent
ROOT = HOME.parents[2]
RUN = HOME / "run"
PACKAGE = HOME / "fixture"
sys.path.insert(0, str(ROOT / "qa/scoring"))
from evaluator import COMMAND_FIELDS, evaluate, markdown

expectation = json.loads((HOME / "expected.json").read_text(encoding="utf-8-sig"))
trace = json.loads((RUN / "diagnostics.json").read_text())
journal = RUN / "LEDOROOB_log.csv"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def verify_freeze(capture, directory):
    for item in json.loads((HOME / capture).read_text(encoding="utf-8-sig")):
        name = item["Path"].replace("\\", "/").rsplit("/", 1)[-1]
        assert digest(directory / name) == item["Hash"].lower(), name


def wall_stamp(milliseconds):
    return datetime.fromtimestamp(math.floor(milliseconds) / 1000, timezone.utc).isoformat(" ", timespec="milliseconds")[:-6]


verify_freeze("fixture-freeze.json", PACKAGE)
verify_freeze("expectations-freeze.json", HOME)
manifest = {
    "origin": "synthetic_fixture", "run_type": "synthetic", "run_id": trace["session"],
    "session_id": trace["session"], "app_version": sys.argv[1],
    "shift_start": expectation["start"], "shift_end": expectation["end"],
    "real_start": datetime.fromtimestamp(trace["server_start"], timezone.utc).isoformat(" ")[:-6],
    "log_sha256": digest(journal), "label_source": "synthetic",
    "package_sha256": {file.name: digest(file) for file in sorted(PACKAGE.glob("*.csv"))},
    "providers": {"stt": "fixture transcript", "tts": "fixture MP3", "llm": "disabled"},
}
write_json(RUN / "run-manifest.json", manifest)
rows = read(journal)
assert list(rows[0]) == ["ts", "speaker", "order_id", "action", "bid", "text", "real_ts"]
turns = {turn["id"]: turn for turn in trace.get("journal_timing", [])}
entries = {entry["number"]: entry for entry in trace["commands"]}
commands = []
scorer_rows = []


def action_observed(spec, actual, driver, responses):
    before, after = actual.get("before") or {}, actual.get("after") or {}
    text = " ".join(row["text"] for row in responses).lower()
    seen_order = spec.get("order_id")
    action = spec["action"]
    ids = {row["order_id"] for row in driver + responses if row["order_id"]}
    if action == "decline":
        return seen_order in before.get("visible", []) and seen_order not in after.get("visible", []) and seen_order in ids
    if action == "pickup_info":
        return "подач" in text and seen_order in ids
    if action == "earnings":
        completed = before.get("completed_fares") or {}
        amount = sum(completed.values())
        return bool(re.search(r"за завершённые поездки в демофрагменте\s*[—–-]\s*" +
                              re.escape(str(amount)) + r"\s*₽", text))
    if action == "list_two":
        return len({row["order_id"] for row in responses if row["order_id"]}) == 2
    if action == "city_only":
        return after.get("city_only") is True
    if action == "bid":
        offer = after.get("offer") or {}
        agreed = (offer.get("order"), offer.get("price")) == (seen_order, spec["bid"])
        if not agreed:
            agreed = after.get("order") == seen_order and after.get("price") == spec["bid"]
        return agreed and any(row["bid"] == str(spec["bid"]) and row["order_id"] == seen_order for row in driver)
    if action == "arrive":
        return before.get("order") == seen_order and after.get("stage") == "waiting" and after.get("order") == seen_order
    if action == "start":
        return before.get("stage") == "waiting" and after.get("stage") == "trip" and after.get("order") == seen_order
    if action == "finish":
        return before.get("stage") == "trip" and after.get("stage") == "completed" and (after.get("completed_fares") or {}).get(seen_order) == 550
    if action == "skip_rating":
        return before.get("stage") == "completed" and after.get("stage") == "offer" and (after.get("completed_fares") or {}).get(seen_order) == 550
    raise AssertionError(action)


for spec in expectation["commands"]:
    actual = entries.get(spec["number"], {})
    turn = turns.get(actual.get("request_id"), {})
    stamps = [wall_stamp(value) for value in turn.get("audio_ms", [])]
    driver_stamp = wall_stamp(turn["driver_ms"]) if turn.get("driver_ms") else None
    driver = [row for row in rows if row["speaker"] == "driver" and row["text"] == spec["text"]
              and (driver_stamp is None or row["real_ts"] == driver_stamp)]
    if driver and driver_stamp is None:
        driver_stamp = driver[0]["real_ts"]
        if len({row["real_ts"] for row in driver}) != 1:
            driver = []
    matched_responses = [row for row in rows if row["speaker"] == "assistant" and row["real_ts"] in stamps]
    spoke = bool(actual.get("attempts"))
    passed = bool(driver and actual.get("http") == 200 and action_observed(spec, actual, driver, matched_responses))
    result = "PASS" if passed else "FAIL" if spoke else "BLOCKED"
    response_text = " ".join(row["text"] for row in matched_responses).lower()
    observed_action = spec["action"] if passed else "not_verified"
    if not passed and "пропустила рекомендацию" in response_text:
        observed_action = "skip_advice"
    elif not passed and actual.get("before") and actual.get("after"):
        before_stage, after_stage = (actual[key].get("stage") for key in ("before", "after"))
        observed_action = f"stage:{before_stage}->{after_stage}" if before_stage != after_stage else "no_expected_change"
    actual_bid = next((row["bid"] for row in driver if row["bid"]), "")
    observed_order_ids = sorted({row["order_id"] for row in driver + matched_responses if row["order_id"]})
    observed_order_id = None
    if spec.get("order_id"):
        if spec["action"] in ("bid", "arrive", "start", "finish", "skip_rating"):
            observed_order_id = (actual.get("after") or {}).get("order") or (actual.get("before") or {}).get("order")
        observed_order_id = observed_order_id or (observed_order_ids[0] if len(observed_order_ids) == 1 else None)
    commands.append({**spec, "observation":actual, "driver_real_ts":driver_stamp,
                     "assistant_real_ts":stamps[0] if stamps else None, "actual_bid":actual_bid or None,
                     "observed_order_ids":observed_order_ids, "actual_order_id":observed_order_id, "actual_action":observed_action,
                     "responses":matched_responses, "status":result})
    scorer_rows.append(dict(number=spec["number"], phrase=spec["text"] if spoke else "",
                            expected_action=spec["action"], actual_action=observed_action,
                            order_id=spec["order_id"] or "", expected_bid=spec["bid"] or "", actual_bid=actual_bid,
                            state_before=json.dumps(actual.get("before") or {}), state_after=json.dumps(actual.get("after") or {}),
                            retries=0, retry_reason="", result=result if spoke else "UNSPOKEN",
                            points=2 if passed else 0, evidence=f"run/commands-audit.json command {spec['number']}",
                            verified=1, driver_real_ts=driver_stamp or "", assistant_real_ts=stamps[0] if stamps else ""))
with (RUN / "commands.csv").open("w", encoding="utf-8", newline="") as stream:
    writer = csv.DictWriter(stream, fieldnames=COMMAND_FIELDS)
    writer.writeheader()
    writer.writerows(scorer_rows)
write_json(RUN / "commands-audit.json", commands)

result = evaluate(journal, package=PACKAGE, manifest=manifest, labels_path=HOME / "synthetic-labels.csv",
                  commands_path=RUN / "commands.csv")
write_json(RUN / "evaluator.json", result)
(RUN / "evaluator.md").write_text(markdown(result) + "\n", encoding="utf-8")
recs = [row for row in rows if row["action"] == "recommend"]
start = datetime.fromisoformat(expectation["start"])
frames = read(PACKAGE / "feed_snapshots.csv")
frame_times = [(datetime.fromisoformat(row["ts"]) - start).total_seconds() for row in frames]
notices = read(PACKAGE / "smart_notifications.csv")
orders = {row["order_id"]: row for row in read(PACKAGE / "orders.csv")}
events = [(row, (datetime.fromisoformat(row["ts"]) - start).total_seconds()) for row in recs]
seen = set()
repeats = []
for row, offset in events:
    order = row["order_id"]
    frame_index = bisect_right(frame_times, offset) - 1
    entry = frames[frame_index]["order_ids"].split(";")
    active = [item for item in notices if item["order_id"] == order and
              0 <= (datetime.fromisoformat(row["ts"]) - datetime.fromisoformat(item["sent_ts"])).total_seconds() < 15]
    if active and int(active[-1]["price"]) == int(row["bid"] or 0):
        notice = active[-1]
        key = (order, "notice", notice["sent_ts"], notice["price"], math.ceil(int(notice["pickup_m"]) / 333))
    elif order in entry:
        origin = frame_index
        while origin and order in frames[origin-1]["order_ids"].split(";"):
            origin -= 1
        pickup = int(frames[frame_index]["pickup_m"].split(";")[entry.index(order)])
        key = (order, "feed", origin, orders[order]["passenger_price"], math.ceil(pickup / 333))
    else:
        continue
    if key in seen:
        repeats.append({"order_id":order, "at_s":offset})
    seen.add(key)
missing = [window for window,spec in zip(expectation["windows"],expectation["commands"])
           if not any(row["order_id"] == window["id"] and window["at_s"] <= at < spec["at_s"] for row,at in events)]

requests = [item for item in trace["requests"] if 0 <= item["at_ms"] < 600000]
scopes = {
    "all": requests,
    "demo_throttle": [item for item in requests if item["path"] in ("/api/demo/replay/", "/api/demo/replay/final/", "/api/demo/command/")],
    "snapshot": [item for item in requests if item["path"] == "/api/demo/replay/{session}/" and item["method"] == "GET"],
    "voice": [item for item in requests if item["path"].startswith("/api/voice/")],
    "proposal": [item for item in requests if item["path"] == "/api/demo/recommendation/" and not item.get("kind")],
    "freshness": [item for item in requests if item.get("kind") in ("validate", "claim")],
    "audio_started": [item for item in requests if item.get("kind") == "audio_started"],
    "command": [item for item in requests if item["path"] == "/api/demo/command/"],
}
def counts(items):
    times = sorted(item["at_ms"] for item in items)
    return {"count":len(times), "rolling_60s_peak":max(
        (i + 1 - bisect_right(times,t-60000) for i,t in enumerate(times)), default=0)}
http = {name:counts(items) for name,items in scopes.items()}
http["429"] = [item for item in requests if item["status"] == 429]
write_json(RUN / "http.json", http)
submitted = [item["submitted_at_ms"] for item in trace["commands"] if "submitted_at_ms" in item]
write_json(RUN / "summary.json", {
    "rows":len(rows), "commands_pass":sum(cmd["status"] == "PASS" for cmd in commands),
    "command_status":dict(Counter(cmd["status"] for cmd in commands)),
    "recommendations":len(recs), "unique_orders":len({row["order_id"] for row in recs}),
    "missing_windows":missing,"unchanged_repeats":repeats,
    "stale_recommendations":sum(not row["available"] for row in result["recommendation_rows"]),
    "http_429":len(http["429"]), "ended_at_ms":trace["end_ms"],
    "minimum_command_interval_ms":min((b-a for a,b in zip(submitted,submitted[1:])),default=None),
    "evaluator_validation":result["validation"], "synthetic_total":result["total"],
    "first_attempt_success_rate":result["understanding"]["first_attempt_success_rate"],
    "median_causal_mock_ms":result["understanding"]["causal_latency"]["median_ms"],
    "median_next_phrase_ms":result["speed"]["median_ms"],
    "mean_advice_words":result["intrusiveness"]["avg_words"], "format_errors":sum(i["severity"]=="ERROR" for i in result["issues"]),
    "unexpected_driver_bid_rows":sum(row["speaker"]=="driver" and bool(row["bid"])
                                     and row["text"] != expectation["commands"][5]["text"] for row in rows),
})
print(json.dumps(json.loads((RUN / "summary.json").read_text()), ensure_ascii=False, indent=2))
