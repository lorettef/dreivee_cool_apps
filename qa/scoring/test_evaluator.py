import csv
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from evaluator import (COLUMNS, COMMAND_FIELDS, WORDS, Event, bid_evidence, command_protocol, evaluate, group,
                       latency_stats, main, next_pairs, precision, read_log, speed, spoken_orders)
from legacy.evaluator import digest
from timeline import Timeline, read_package


START = datetime(2026, 12, 4, 8)
END = START + timedelta(seconds=600)


def at(seconds):
    return START + timedelta(seconds=seconds)


def event(key="1", time=1, action="recommend", text="Хороший заказ", line=1, real=None):
    return Event(line, at(time), at(time if real is None else real),
                 "driver" if action == "command" else "assistant", key, action, None, text)


def source(frames=None, notices=(), count=1):
    keys = [str(n) for n in range(1, count + 1)]
    return Timeline([(at(t), ids) for t, ids in (frames if frames is not None else [(0, keys)])],
                    [(at(t), key) for t, key in notices], dict.fromkeys(keys, START), START, END)


def labels(count, useful):
    return {str(key): key <= useful for key in range(1, count + 1)}


def csv_file(path, header, entries):
    with path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(header)
        writer.writerows(entries)
    return path


def protocol(path, results=None, retries=0, matched_fixture=False, offsets=range(0, 300, 30)):
    results = results or ["PASS"] * 10
    records = [[n, "Бери" if result != "UNSPOKEN" else "", "accept", "accept", "1", "", "", "{}",
                '{"stage":"pickup"}', retries if n == 1 else 0,
                "STT_UNRECOGNIZED" if n == 1 and retries else "", result, "", "fixture:evidence", "1", "", ""]
               for n, result in enumerate(results, 1)]
    if matched_fixture:
        for offset, row in zip(offsets, records, strict=True):
            row[1:4] = ["Какой заказ лучше?", "recommend", "recommend"]
            row[7:9] = ['{"stage":"offer","focus":null}', '{"stage":"offer","focus":"1"}']
            row[-2:] = [at(offset + 1.1).isoformat(sep=" ", timespec="milliseconds"),
                         at(offset + 2).isoformat(sep=" ", timespec="milliseconds")]
    return csv_file(path, COMMAND_FIELDS, records)


def mini_run(folder, offsets=range(0, 300, 30)):
    csv_file(folder / "feed_snapshots.csv", ["ts", "order_ids", "pickup_m"], [["2026-12-04 08:00:00", "1", "350"]])
    csv_file(folder / "smart_notifications.csv", ["sent_ts", "order_id", "pickup_m", "price"], [])
    csv_file(folder / "orders.csv", ["order_id", "created_ts", "from_zone", "to_zone",
                                   "passenger_price", "recommended_price", "trip_duration_s"],
             [["1", "2026-12-04 08:00:00", 1, 1, 500, "", 90]])
    csv_file(folder / "zone_distances.csv", ["zone_a", "zone_b", "distance_km"], [[1, 1, 0]])
    log = csv_file(folder / "log.csv", COLUMNS, (
        (at(turn + offset).isoformat(sep=" ", timespec="seconds"), speaker, key, action, bid, text,
         at(turn + offset).isoformat(sep=" ", timespec="milliseconds"))
        for turn in offsets
        for offset, speaker, key, action, bid, text in (
            (1.1, "driver", "", "command", "", "Какой заказ лучше?"),
            (2, "assistant", "1", "recommend", "500", "Короткий заказ за 500 рублей."),
        )
    ))
    return log, {"origin": "synthetic_fixture", "session_id": "control", "log_sha256": digest(log),
                 "label_source": "synthetic", "shift_start": str(START), "shift_end": str(at(max(offsets) + 15))}


class EvaluatorTests(unittest.TestCase):
    def test_EVAL_01_official_example(self):
        advised = [event(str(n)) for n in [1, 2, 3, 4, 5, 6, 11, 12]]
        result = precision(source(count=12), advised, labels(12, 10))
        self.assertAlmostEqual(result["precision"], .75)
        self.assertAlmostEqual(result["recall"], .6)
        self.assertAlmostEqual(result["score"], 80 / 3)

    def test_EVAL_02_all_100(self):
        result = precision(source(count=100), [event(str(n)) for n in range(1, 101)], labels(100, 10))
        self.assertAlmostEqual(result["score"], 80 / 11)

    def test_EVAL_03_perfect(self):
        self.assertEqual(precision(source(), [event()], labels(1, 1))["score"], 40)

    def test_EVAL_04_no_advice(self):
        self.assertEqual(precision(source(), [], labels(1, 1))["fn"], ["1"])

    def test_EVAL_05_no_useful(self):
        self.assertEqual(precision(source(), [event()], labels(1, 0))["f1"], 0)

    def test_EVAL_06_no_labels(self):
        self.assertIsNone(precision(source(), [event()], None)["score"])

    def test_EVAL_07_partial(self):
        result = precision(source(count=2), [event()], labels(1, 1))
        self.assertEqual(result["missing_labels"], ["2"])
        self.assertIsNone(result["precision"])

    def test_EVAL_08_deduplicate(self):
        self.assertEqual(precision(source(), [event(), event(time=2)], labels(1, 1))["tp"], ["1"])

    def test_EVAL_09_announce(self):
        self.assertEqual(precision(source(), [event(action="announce")], labels(1, 1))["tp"], [])

    def test_EVAL_10_availability_boundary(self):
        timeline = source([(0, ["1"]), (11, [])])
        self.assertTrue(timeline.available("1", at(10)))
        self.assertFalse(timeline.available("1", at(11)))
        self.assertFalse(timeline.available("1", at(12)))

    def test_EVAL_11_stale(self):
        result = precision(source([(0, ["1"]), (11, [])]), [event(time=11)], labels(1, 1))
        self.assertEqual((result["tp"], result["fn"]), ([], ["1"]))

    def test_EVAL_12_reappearance(self):
        timeline = source([(0, ["1"]), (6, []), (10, ["1"]), (16, [])])
        self.assertFalse(timeline.available("1", at(8)))
        self.assertTrue(timeline.available("1", at(10)))
        self.assertEqual(timeline.eligible("sum"), {"1"})
        self.assertEqual(timeline.eligible("max"), set())

    def test_EVAL_13_nine_seconds(self):
        self.assertEqual(source([(0, ["1"]), (9, [])]).eligible(), set())

    def test_EVAL_14_ten_seconds(self):
        for duration in (10, 11):
            self.assertEqual(source([(0, ["1"]), (duration, [])]).eligible(), {"1"})

    def test_EVAL_15_short_with_notice(self):
        self.assertEqual(source([(0, ["1"]), (9, [])], [(1, "1")]).eligible(), {"1"})

    def test_EVAL_16_overlap(self):
        timeline = source([(0, ["1"]), (20, [])], [(1, "1")])
        self.assertTrue(timeline.available("1", at(16)))
        self.assertFalse(timeline.available("1", at(20)))
        self.assertFalse(source([(0, [])], [(1, "1")]).available("1", at(16)))

    def test_EVAL_17_last_physical_row(self):
        timeline = source([(0, ["1"]), (0, ["2"])], count=2)
        self.assertFalse(timeline.available("1", at(0)))
        self.assertTrue(timeline.available("2", at(0)))

    def test_EVAL_18_speed_edges(self):
        self.assertEqual([speed(i) for i in [0, 1000, 1001, 1500, 1501, 2000, 2001, 3000, 3001]],
                         [20, 20, 16, 16, 12, 12, 6, 6, 0])

    def test_EVAL_19_two_medians(self):
        self.assertEqual(latency_stats([1, 4])["median_ms"], 2.5)
        self.assertEqual(latency_stats([7, 1, 4])["median_ms"], 4)

    def test_EVAL_20_unanswered_and_negative(self):
        self.assertEqual(next_pairs([event(action="command")])[0]["reason"], "NO_REPLY")
        self.assertEqual(next_pairs([event(action="command", real=2), event(real=1)])[0]["reason"], "NEGATIVE")

    def test_EVAL_21_group_multi(self):
        events, phrases = group([event("1"), event("2"), event("2")], lambda *_: None)
        self.assertEqual((len(events), len(phrases)), (2, 1))

    def test_EVAL_22_first_stale_penalty(self):
        timeline = source([(0, ["1"]), (12, [])])
        self.assertEqual(spoken_orders([event(time=12)], [], timeline, labels(1, 1))["speed_penalty"], 2)
        self.assertIsNone(spoken_orders([event(time=12)], [], timeline, None)["speed_penalty"])

    def test_EVAL_23_no_repeat_fine(self):
        timeline = source([(0, ["1"]), (12, [])])
        self.assertEqual(spoken_orders([event(), event(time=12)], [], timeline, labels(1, 1))["speed_penalty"], 0)
        self.assertEqual(spoken_orders([event(time=12), event(time=13)], [], timeline, labels(1, 1))["speed_penalty"], 2)

    def test_EVAL_24_twelve_words(self):
        phrase = event(text=" Заказ" * 12)
        self.assertEqual(spoken_orders([phrase], [phrase], source(), labels(1, 1))["word_penalty"], 0)

    def test_EVAL_25_twenty_words(self):
        phrase = event(text=" Заказ" * 20)
        self.assertEqual(spoken_orders([phrase], [phrase], source(), labels(1, 1))["word_penalty"], 5)

    def test_EVAL_26_length_and_official_quiet(self):
        phrase = event(text=" Заказ" * 21)
        self.assertEqual(spoken_orders([phrase], [phrase], source(), labels(1, 1))["word_penalty"], 10)
        events = [event(str(n), time=n, text=" Заказ" * 9) for n in range(1, 21)]
        self.assertEqual(spoken_orders(events, events, source(count=20), labels(20, 12))["score"], 12)
        self.assertEqual(WORDS.findall("250,50 ₽, 2 км, северо-восток."), ["250,50", "2", "км", "северо-восток"])

    def test_EVAL_27_no_announced_orders(self):
        self.assertEqual(spoken_orders([], [], source(), None)["score"], 0)

    def test_EVAL_28_ten_commands(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "protocol.csv"
            score = command_protocol(protocol(path, ["PASS"] * 9 + ["UNSPOKEN"], retries=3), [])
            self.assertEqual(score["score"], 18)
            self.assertEqual(score["first_attempt_success_rate"], 8 / 9)
            with self.assertRaises(ValueError):
                command_protocol(protocol(path, retries=4), [])

    def test_EVAL_29_bad_format(self):
        with tempfile.TemporaryDirectory() as temp:
            path = csv_file(Path(temp) / "log.csv", ["text", "speaker"], [])
            with self.assertRaises(ValueError):
                read_log(path, lambda *_: None)

    def test_EVAL_30_mixed_run(self):
        with tempfile.TemporaryDirectory() as temp:
            path = csv_file(Path(temp) / "log.csv", COLUMNS,
                            [["2026-12-04 08:00:00", "assistant", "", "info", "", "А", "2026-12-04 08:00:00.000"],
                             ["2026-12-04 08:00:01", "assistant", "", "info", "", "Б", "2026-12-04 08:11:00.000"]])
            manifest = {"shift_start": str(START), "shift_end": str(END)}
            self.assertEqual(evaluate(path, manifest=manifest)["validation"], "ERROR")

    def test_EVAL_31_word_bid(self):
        for text, amount in [("Предложи пятьсот рублей", 500), ("Тысяча двести рублей", 1200),
                             ("Две тысячи", 2000), ("Предложи 550 ₽", 550)]:
            self.assertTrue(bid_evidence(text, amount))
        self.assertFalse(bid_evidence("Подача 500 метров", 500))
        self.assertTrue(bid_evidence("Предложи пятьсот… нет, шестьсот", 600))
        self.assertFalse(bid_evidence("Предложи пятьсот… нет, шестьсот", 500))
        self.assertFalse(bid_evidence("Не ставь пятьсот рублей", 500))

    def test_EVAL_32_exclusive_end(self):
        self.assertTrue(source().available("1", at(599.999)))
        self.assertFalse(source().available("1", at(600)))
        self.assertEqual(source([(594, ["1"])], [(600, "1")]).eligible(), set())

    def test_EVAL_33_floor(self):
        phrase = event(text=" Заказ" * 21)
        self.assertEqual(spoken_orders([phrase], [phrase], source(), labels(1, 0))["score"], 0)

    def test_EVAL_34_perfect_synthetic_100(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            log, manifest = mini_run(root)
            tag = csv_file(root / "labels.csv", ("order_id", "useful"), [("1", "1")])
            report = evaluate(log, package=root, manifest=manifest, labels_path=tag,
                              commands_path=protocol(root / "cmd.csv", matched_fixture=True))
            self.assertEqual(report["total"], 100, json.dumps(report, ensure_ascii=False))
            self.assertEqual(report["understanding"]["causal_latency"]["n"], 10)

    def test_twenty_minute_run_scores_through_the_last_second(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            offsets = (*range(0, 1080, 120), 1197.999)
            log, manifest = mini_run(root, offsets)
            manifest.update(shift_start=str(START), shift_end=str(at(1200)), real_start=str(START))
            passport = root / "manifest.json"
            passport.write_text(json.dumps(manifest), encoding="utf-8")
            tag = csv_file(root / "labels.csv", ("order_id", "useful"), [("1", "1")])
            commands = protocol(root / "cmd.csv", matched_fixture=True, offsets=offsets)
            output = root / "evaluation"
            self.assertEqual(main(["--log", str(log), "--package", str(root), "--manifest", str(passport),
                                   "--labels", str(tag), "--commands", str(commands), "--output", str(output)]), 0)
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["total"], 100)
            self.assertEqual(report["understanding"]["causal_latency"]["n"], 10)
            self.assertEqual(report["speed"]["median_ms"], 900)
            self.assertTrue(report["recommendation_rows"][-1]["available"])
            self.assertEqual(evaluate(log, manifest=manifest)["validation"], "PASS")
            self.assertEqual(evaluate(log)["validation"], "PASS")

    def test_fifteen_minute_window_inferred_from_package_and_end_is_exclusive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            log, manifest = mini_run(root, offsets=(897,))
            manifest.pop("shift_end")
            self.assertEqual(read_package(root, manifest)[-1], at(15))
            with (root / "feed_snapshots.csv").open("a", encoding="utf-8", newline="") as feed:
                csv.writer(feed).writerow([str(at(900)), "1", "350"])
            manifest["real_start"] = str(START)
            self.assertEqual(read_package(root, manifest)[-1], at(915))
            self.assertEqual(evaluate(log, package=root, manifest=manifest)["validation"], "PASS")
            with (root / "feed_snapshots.csv").open("a", encoding="utf-8", newline="") as feed:
                csv.writer(feed).writerow([str(at(900)), "", ""])
            self.assertEqual(read_package(root, manifest)[-1], at(900))
            log, manifest = mini_run(root, offsets=(898,))
            manifest.update(shift_start=str(START), shift_end=str(at(900)), real_start=str(START))
            report = evaluate(log, package=root, manifest=manifest)
            self.assertEqual(report["validation"], "ERROR")
            errors = {issue["code"] for issue in report["issues"] if issue["severity"] == "ERROR"}
            self.assertEqual(errors, {"OUTSIDE_SHIFT", "OUTSIDE_REAL_RUN"})
            self.assertEqual(evaluate(log, manifest=manifest)["validation"], "ERROR")
            manifest["shift_end"] = str(at(0))
            with self.assertRaisesRegex(ValueError, "shift end must follow shift start"):
                evaluate(log, package=root, manifest=manifest)

    def test_EVAL_35_incomplete_total(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            log, manifest = mini_run(root)
            report = evaluate(log, package=root, manifest=manifest)
            self.assertEqual(report["speed"]["score"], 20)
            self.assertIsNone(report["total"])
