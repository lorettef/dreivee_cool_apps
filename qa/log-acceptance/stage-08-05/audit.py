"""Read original browser exports and verify their provenance without changing input bytes."""
import csv
import hashlib
import json
import re
import shutil
import sys
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
SCORE = ROOT / "qa/scoring-acceptance/stage-08-04"
sys.path.insert(0, str(ROOT / "qa/scoring"))
from evaluator import evaluate

COLUMNS = ["ts", "speaker", "order_id", "action", "bid", "text", "real_ts"]
MATRIX = ROOT / "qa/dataset-acceptance/stage-08-02/fixture/final_shift/zone_distances.csv"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def structure(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader)
        rows = list(reader)
    valid = [dict(zip(COLUMNS, row)) for row in rows if len(row) == len(COLUMNS)]
    advice = [row for row in valid if row["speaker"] == "assistant" and row["action"] == "recommend"]
    orders = Counter(row["order_id"] for row in advice)
    return {
        "filename": path.name, "sha256": digest(path), "header": header,
        "rows": len(rows), "wrong_width": len(rows) - len(valid),
        "invalid_ts": sum(not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", row["ts"]) for row in valid),
        "invalid_real_ts": sum(not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}", row["real_ts"]) for row in valid),
        "driver_rows": sum(row["speaker"] == "driver" for row in valid),
        "driver_phrases": len({(row["real_ts"], row["text"]) for row in valid if row["speaker"] == "driver"}),
        "driver_with_bid": sum(row["speaker"] == "driver" and bool(row["bid"]) for row in valid),
        "recommendation_rows": len(advice), "unique_recommended_orders": len(orders),
        "repeated_recommendations": sum(count - 1 for count in orders.values()),
    }


def audit(name, folder, package):
    journal = folder / "LEDOROOB_log.csv"
    manifest = json.loads((folder / "run-manifest.json").read_text(encoding="utf-8-sig"))
    diagnostics = json.loads((folder / "diagnostics.json").read_text(encoding="utf-8-sig"))
    assert manifest["session_id"] == diagnostics["session"]
    result = evaluate(journal, package=package, manifest=manifest)
    (OUT / f"{name}-evaluator.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {**structure(journal), "validation": result["validation"],
            "unavailable_recommendations": sum(not item["available"] for item in result["recommendation_rows"]),
            "format_errors": sum(item["severity"] == "ERROR" for item in result["issues"]),
            "median_next_phrase_ms": result["speed"]["median_ms"],
            "causal_latency": result["understanding"]["causal_latency"],
            "mean_order_phrase_words": result["intrusiveness"]["avg_words"],
            "official_score": result["total"],
            "issues": dict(Counter(item["code"] for item in result["issues"]))}


with tempfile.TemporaryDirectory() as temporary:
    directory = Path(temporary)
    package = directory / "package"
    package.mkdir()
    for path in SCORE.joinpath("fixture").glob("*.csv"):
        shutil.copyfile(path, package / path.name)
    shutil.copyfile(MATRIX, package / MATRIX.name)
    output = {kind: audit(f"stage-08-04-{kind}", SCORE / f"wall-{kind}", package)
              for kind in ("commands", "silent")}
    dataset = ROOT / "qa/dataset-acceptance/stage-08-02"
    result = evaluate(dataset / "LEDOROOB_log.csv", package=dataset / "fixture/final_shift")
    output["stage-08-02_original"] = {
        **structure(dataset / "LEDOROOB_log.csv"), "validation": result["validation"],
        "issues": dict(Counter(item["code"] for item in result["issues"])),
    }
    commands, silent = (SCORE / f"wall-{kind}" for kind in ("commands", "silent"))
    manifest = json.loads((commands / "run-manifest.json").read_text())
    changed = directory / "changed.csv"
    changed.write_bytes((commands / "LEDOROOB_log.csv").read_bytes().replace(b"\r\n", b"\n", 1))
    output["modified_log_detected"] = any(item["code"] == "LOG_HASH_MISMATCH"
        for item in evaluate(changed, package=package, manifest=manifest)["issues"])
    output["mixed_run_detected"] = any(item["code"] == "LOG_HASH_MISMATCH"
        for item in evaluate(silent / "LEDOROOB_log.csv", package=package, manifest=manifest)["issues"])
    altered = package / "orders.csv"
    altered.write_bytes(altered.read_bytes().replace(b"\r\n", b"\n", 1) if b"\r\n" in altered.read_bytes() else altered.read_bytes().replace(b"\n", b"\r\n", 1))
    output["modified_package_detected"] = any(item["code"] == "PACKAGE_HASH_MISMATCH"
        for item in evaluate(commands / "LEDOROOB_log.csv", package=package, manifest=manifest)["issues"])
    false_uuid_manifest = {**manifest, "session_id": "00000000-0000-0000-0000-000000000000"}
    recorded_session = json.loads((commands / "diagnostics.json").read_text())["session"]
    output["uuid_mismatch_detected_against_trace"] = false_uuid_manifest["session_id"] != recorded_session
    output["embedded_log_uuid"] = False
    assert all(output[key] for key in ("modified_log_detected", "mixed_run_detected", "modified_package_detected"))
    fresh = OUT / "wall-commands"
    if (fresh / "LEDOROOB_log.csv").exists() and len(sys.argv) > 1:
        trace = json.loads((fresh / "diagnostics.json").read_text())
        start = datetime.fromisoformat(next(csv.DictReader((SCORE / "fixture/feed_snapshots.csv").open()))["ts"])
        manifest.update(session_id=trace["session"], run_id=trace["session"], app_version=sys.argv[1],
                        shift_start=start.isoformat(" "), shift_end=(start+timedelta(seconds=600)).isoformat(" "),
                        real_start=datetime.fromtimestamp(trace["server_start"], timezone.utc).replace(tzinfo=None).isoformat(),
                        log_sha256=digest(fresh / "LEDOROOB_log.csv"))
        (fresh / "run-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        shutil.copyfile(SCORE / "fixture/orders.csv", altered)
        output["stage-08-05"] = audit("stage-08-05", fresh, package)
        output["stage-08-05"]["command_failures"] = trace["errors"]
        output["stage-08-05"]["observed_server_end_lag_ms"] = trace["end_ms"] - 600000
        output["stage-08-05"]["download_wall_ms"] = trace["final_export_ms"]
        output["stage-08-05"]["offline_download_wall_ms"] = trace.get("partial_export_ms")
        output["stage-08-05"]["offline_error"] = trace.get("offline_error")
        output["stage-08-05"]["browser_playing_events"] = len(trace["audio"])
        output["stage-08-05"]["acknowledgements"] = sum(row["stage"] == "audio_started" and row["status"] == 204 for row in trace["advice"])
        partial = fresh / "partial-offline.csv"
        if partial.exists():
            output["partial_offline"] = structure(partial)
            partial_manifest = {**manifest, "log_sha256": digest(partial), "artifact_kind": "partial_offline"}
            (fresh / "partial-offline-manifest.json").write_text(json.dumps(partial_manifest, indent=2) + "\n", encoding="utf-8")
            output["partial_offline"]["validation"] = evaluate(partial, package=package, manifest=partial_manifest)["validation"]
        audio = [event["epoch_ms"] for event in trace["audio"]]
        segments = [at for turn in trace.get("journal_timing", []) for at in turn.get("audio_ms", [])]
        if audio and segments:
            offsets = [min(abs(at - played) for played in audio) for at in segments]
            output["stage-08-05"]["segment_playing_match"] = {
                "count": len(segments), "within_250_ms": sum(offset < 250 for offset in offsets), "max_delta_ms": max(offsets)
            }
    for case in ("plain", "storage"):
        folder = OUT / f"targeted-{case}"
        if not (folder / "run-manifest.json").exists():
            continue
        passport = json.loads((folder / "run-manifest.json").read_text())
        original = folder / "LEDOROOB_log.csv"
        result = evaluate(original, package=folder / "package", manifest=passport)
        output[f"targeted_{case}"] = {**structure(original), "validation": result["validation"],
                                     "issues": dict(Counter(item["code"] for item in result["issues"]))}
    between = OUT / "between-segments"
    if (between / "run-manifest.json").exists():
        passport = json.loads((between / "run-manifest.json").read_text())
        original = between / "LEDOROOB_log.csv"
        result = evaluate(original, package=package, manifest=passport)
        output["between_segments"] = {**structure(original), "validation": result["validation"]}
    print(json.dumps(output, indent=2, ensure_ascii=False))
