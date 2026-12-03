"""Reproduce the stage 6 evaluation of checked-in synthetic runs."""
import json
import tempfile
from pathlib import Path

from evaluator import evaluate, markdown, precision
from legacy.evaluator import digest, evaluate as legacy_evaluate
from test_evaluator import at, csv_file, event, labels, mini_run, protocol, source

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def reconstructed_package(directory, multi=False):
    """Same fixture values as voice-final.e2e.cjs; the original upload manifest was not retained."""
    directory.mkdir()
    files = {
        "zone_distances.csv": (ROOT / "data/zone_distances.csv").read_bytes(),
        "feed_snapshots.csv": ("ts,order_ids,pickup_m,driver_zone\n" +
                               ("2025-12-01 10:00:00,101;102,300;300,20\n" if multi else
                                "2025-12-01 10:00:00,101,300,20\n2025-12-01 10:00:08,102,300,20\n")).encode(),
        "smart_notifications.csv": b"sent_ts,order_id,pickup_m,price\n",
        "orders.csv": ("order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"
                       "101,2025-12-01 09:59:59,20,29,500,500,180\n"
                       f"102,2025-12-01 {'09:59:59' if multi else '10:00:08'},20,30,550,550,180\n").encode(),
    }
    for name, content in files.items():
        (directory / name).write_bytes(content)


def save(name, report):
    output = HERE / "results" / name
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "report.md").write_text(markdown(report), encoding="utf-8")


def compare_legacy(directory):
    directory.mkdir()
    chosen = [1, 2, 3, 4, 5, 6, 11, 12]
    log = csv_file(directory / "legacy-comparison.csv",
                   ("ts", "speaker", "order_id", "action", "bid", "text", "real_ts"),
                   [[at(i).strftime("%Y-%m-%d %H:%M:%S"), "assistant", key, "recommend", "",
                     "Заказ рядом", at(i).isoformat(timespec="milliseconds") + "Z"] for i, key in enumerate(chosen, 1)])
    label_file = csv_file(directory / "labels.csv", ("session_id", "order_id", "useful"),
                          [("comparison", key, int(useful)) for key, useful in labels(12, 10).items()])
    lifecycle = csv_file(directory / "lifecycle.csv",
                         ("session_id", "row", "order_id", "ts", "available", "evidence"),
                         [("comparison", index, key, at(index).strftime("%Y-%m-%d %H:%M:%S"), 1, "synthetic")
                          for index, key in enumerate(chosen, 1) if key <= 10])
    manifest = {"session_id": "comparison", "origin": "synthetic_fixture", "labels_complete": True,
                "log_sha256": digest(log)}
    old = legacy_evaluate(log, manifest, {"labels": label_file, "lifecycle": lifecycle})["criteria"]["utility"]
    new = precision(source(count=12), [event(str(key), time=index) for index, key in enumerate(chosen, 1)],
                    labels(12, 10))
    assert old["score"] == 27 and abs(new["score"] - 80 / 3) < 1e-10
    return {"old_accuracy": old["score"], "new_accuracy": new["score"], "new": new}


def main():
    cases = {
        "stage-05-native": ("qa/voice-acceptance/mock-native-log.csv", None),
        "stage-05-01-native": ("qa/voice-acceptance/stage-05-01/mock-native-log.csv", None),
        "minute-ten": ("qa/semifinal-compliance/mock-final-at-minute-ten.csv", "normal"),
        "word-bid": ("qa/semifinal-compliance/stage-05-03/word-bid-mock.csv", "normal"),
        "multi-order": ("qa/semifinal-compliance/stage-05-03/multi-order-mock.csv", "multi"),
        "interrupted": ("qa/semifinal-compliance/stage-05-03/mock-final-interrupted-log.csv", "normal"),
    }
    summary = {}
    with tempfile.TemporaryDirectory() as temp:
        scratch = Path(temp)
        for kind in ("normal", "multi"):
            reconstructed_package(scratch / kind, kind == "multi")
        for run, (file, kind) in cases.items():
            path = ROOT / file
            package = scratch / kind if kind else None
            manifest = {"origin": "internal", "log_sha256": digest(path)}
            if package:
                manifest["package_sha256"] = {item.name: digest(item) for item in package.glob("*.csv")}
            report = evaluate(path, package=package, manifest=manifest, legacy=not package)
            report["qa_evidence"] = {"log": file, "package": "reconstructed from checked-in fixture" if package else None,
                                     "session_manifest_retained": False}
            save(run, report)
            summary[run] = {"validation": report["validation"], "issues": sorted({i["code"] for i in report["issues"]}),
                            "mode": report["mode"], "rows": report["unique_rows"], "phrases": report["phrases"],
                            "latency": report["speed"]["median_ms"], "total": report["total"],
                            "resources": report["resources"]}
        fixture = scratch / "ideal"
        fixture.mkdir()
        log, manifest = mini_run(fixture)
        tag = csv_file(fixture / "labels.csv", ("order_id", "useful"), [("1", "1")])
        report = evaluate(log, package=fixture, manifest=manifest, labels_path=tag,
                          commands_path=protocol(fixture / "commands.csv", matched_fixture=True))
        assert report["total"] == 100
        save("synthetic-control", report)
        summary["comparison"] = compare_legacy(scratch / "comparison")
    (HERE / "results" / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
