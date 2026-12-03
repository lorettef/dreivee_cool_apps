"""Measure bounded CSV reading, source reconstruction and scoring on a synthetic fixture."""
import json
import tempfile
from pathlib import Path

from evaluator import COLUMNS, evaluate
from legacy.evaluator import digest
from test_evaluator import at, csv_file


def main():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        csv_file(root / "feed_snapshots.csv", ("ts", "order_ids", "pickup_m"),
                 ((at(index * 10), ";".join(str(key) for key in range(index * 100 + 1, index * 100 + 101)),
                   ";".join(["250"] * 100)) for index in range(50)))
        csv_file(root / "smart_notifications.csv", ("sent_ts", "order_id", "pickup_m", "price"), ())
        csv_file(root / "orders.csv", ("order_id", "created_ts", "from_zone", "to_zone",
                                      "passenger_price", "recommended_price", "trip_duration_s"),
                 ((key, at(0), 1, 1, 500, "", 90) for key in range(1, 5001)))
        csv_file(root / "zone_distances.csv", ("zone_a", "zone_b", "distance_km"), [(1, 1, 0)])
        log = csv_file(root / "log.csv", COLUMNS,
                       ((at(index // 20 * 10), "assistant", index // 20 * 100 + index % 20 + 1, "recommend",
                         "500", "Заказ рядом, 500 рублей", at(index // 20 * 10 + (index % 20) / 100).isoformat(
                             sep=" ", timespec="milliseconds")) for index in range(1000)))
        marks = csv_file(root / "labels.csv", ("order_id", "useful"), ((key, key % 2) for key in range(1, 5001)))
        manifest = {"origin": "synthetic_fixture", "session_id": "benchmark", "label_source": "synthetic",
                    "log_sha256": digest(log)}
        report = evaluate(log, package=root, manifest=manifest, labels_path=marks)
        assert report["validation"] == "PASS" and report["accuracy"]["valid_recommendations"] == 1000
        print(json.dumps({"orders": 5000, "frames": 50, "events": 1000, "resources": report["resources"]}, indent=2))


if __name__ == "__main__":
    main()
