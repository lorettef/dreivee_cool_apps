"""Drivee semifinal evaluator, rules dated 03.12.2026. Run offline."""
import argparse
import csv
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import InvalidOperation
from math import ceil
from pathlib import Path
from statistics import median

from legacy.evaluator import digest, peak_rss, read_csv as read_quoted_csv
from timeline import Timeline, integer, order_id, read_package, rows, stamp, window_duration

VERSION = "2026-12-03"
COLUMNS = ("ts", "speaker", "order_id", "action", "bid", "text", "real_ts")
REAL = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}")
ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
WORDS = re.compile(r"\d+(?:[.,]\d+)+|[^\W_]+(?:[-‐‑][^\W_]+)*", re.UNICODE)
ADVICE = {"announce", "recommend"}
COMMAND_FIELDS = ("number", "phrase", "expected_action", "actual_action", "order_id", "expected_bid",
                  "actual_bid", "state_before", "state_after", "retries", "retry_reason", "result",
                  "points", "evidence", "verified", "driver_real_ts", "assistant_real_ts")
MAX_LOG = 10 * 1024 * 1024
NUMERAL_GROUPS = (
    "один два три четыре пять шесть семь восемь девять",
    "десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать",
    "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто",
    "сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот",
)


@dataclass(frozen=True)
class Event:
    line: int
    ts: datetime
    real: datetime
    speaker: str
    order: str
    action: str
    bid: int | None
    text: str


def number_words(value):
    if not 0 < value < 10000:
        return None
    ones, teens, tens, hundreds = [group.split() for group in NUMERAL_GROUPS]
    parts = []
    thousands, value = divmod(value, 1000)
    if thousands == 1:
        parts.append("одна тысяча")
    elif thousands == 2:
        parts.append("две тысячи")
    elif thousands:
        parts.extend((ones[thousands - 1], "тысячи" if thousands < 5 else "тысяч"))
    hundred, value = divmod(value, 100)
    if hundred:
        parts.append(hundreds[hundred - 1])
    if 10 <= value < 20:
        parts.append(teens[value - 10])
    else:
        ten, one = divmod(value, 10)
        if ten:
            parts.append(tens[ten - 2])
        if one:
            parts.append(ones[one - 1])
    return " ".join(parts)


def bid_evidence(text, bid):
    words = number_words(bid)
    digits = r"\s?".join(str(bid))
    alternatives = [digits]
    if words:
        alternatives.append(re.escape(words))
        if words.startswith("одна тысяча"):
            alternatives.append(re.escape(words.removeprefix("одна ")))
    amount = "(?:" + "|".join(alternatives) + ")"
    candidate = rf"(?<!\w){amount}(?!\w)"
    normalized = " ".join(text.lower().replace("ё", "е").split())
    if re.search(rf"\bне (?:ставь|предлагай)\s+{candidate}", normalized) or (
            "заработ" in normalized and not re.search(r"\b(?:ставк\w*|предлож\w*|тариф)\b", normalized)):
        return False
    revision = re.split(r"\b(?:нет|ой|то есть|лучше)\s*[,—–-]?\s+|(?<=,)\s*а\s+", normalized)
    if len(revision) > 1:
        normalized = revision[-1]
    # A bare number can be a response to clarification; context is unverified.
    return bool(re.fullmatch(rf"{candidate}[.!?]?", normalized)
                or re.search(rf"{candidate}\s*(?:₽|руб(?:ль|ля|лей)?\b)", normalized)
                or re.search(rf"\b(?:ставь|поставь|предложи|давай|ставка|тариф|а)\s+{candidate}"
                             r"(?!\s*(?:метр|минут|километр|км\b))", normalized))


def read_log(path, issue, allow_legacy=False, diagnostic_only=False):
    if Path(path).stat().st_size > MAX_LOG:
        raise ValueError("log exceeds 10 MiB")
    events = []
    for record, row in read_quoted_csv(Path(path), list(COLUMNS)):
        line = record + 1
        try:
            historical = stamp(row["ts"])
            if len(row["ts"]) != 19:
                raise ValueError("ts must use whole seconds")
            real = row["real_ts"]
            if REAL.fullmatch(real):
                real_time = datetime.fromisoformat(real)
            elif allow_legacy and ISO.fullmatch(real):
                real_time = datetime.fromisoformat(real).astimezone(timezone.utc).replace(tzinfo=None)
                issue("WARN", "LEGACY_REAL_TS", line)
            else:
                raise ValueError("invalid real_ts; expected YYYY-MM-DD HH:MM:SS.mmm")
            speaker, action = row["speaker"], row["action"]
            if (speaker, action) not in {("driver", "command"), ("assistant", "info"),
                                         ("assistant", "recommend"), ("assistant", "announce")}:
                raise ValueError("invalid speaker/action pair")
            key = row["order_id"]
            if key and not (diagnostic_only and key in {"market", "theatre"}):
                order_id(key)
            if key in {"market", "theatre"}:
                issue("WARN", "DEMO_ALIAS", line)
            if not key and action in ADVICE:
                raise ValueError("order_id required for advice")
            if not row["text"].strip():
                raise ValueError("empty utterance")
            bid = integer(row["bid"], 1) if row["bid"] else None
        except ValueError as exc:
            issue("ERROR", "LOG_ROW", line, str(exc))
            continue
        if bid and not bid_evidence(row["text"], bid):
            issue("WARN", "BID_UNVERIFIED", line)
        events.append(Event(line, historical, real_time, speaker, key, action, bid, row["text"]))
    return events


def group(events, issue):
    unique = []
    groups = {}
    seen_orders = set()
    previous = None
    for event in events:
        if previous is not None and (event.real < previous.real or event.ts < previous.ts):
            issue("ERROR", "TIME_ORDER", event.line)
        previous = event
        identity = event.real, event.speaker, event.text
        if identity not in groups:
            groups[identity] = event
        elif groups[identity].ts != event.ts or groups[identity].action != event.action:
            issue("ERROR", "PHRASE_CONFLICT", event.line)
        if (identity, event.order) in seen_orders:
            issue("WARN", "DUPLICATE_ROW", event.line)
            continue
        seen_orders.add((identity, event.order))
        unique.append(event)
    return unique, list(groups.values())


def clock_diagnostics(events, manifest, timeline, issue):
    duration = None
    if timeline is not None:
        duration = window_duration(timeline.start, timeline.end)
    elif manifest.get("shift_start") and manifest.get("shift_end"):
        duration = window_duration(stamp(manifest["shift_start"]), stamp(manifest["shift_end"]))
    if events and duration is not None:
        first, last = events[0], events[-1]
        if last.real - first.real >= duration:
            issue("ERROR", "MULTIPLE_RUNS_OR_OVERRUN", last.line)
    if timeline is not None:
        for event in events:
            if not timeline.start <= event.ts < timeline.end:
                issue("ERROR", "OUTSIDE_SHIFT", event.line)
            if event.order and event.order not in timeline.created:
                issue("ERROR", "UNKNOWN_ORDER", event.line, event.order)
        if events:
            offsets = [(event.real - event.ts).total_seconds() for event in events]
            if max(offsets) - min(offsets) > 2:
                issue("ERROR", "CLOCK_JUMP_OR_MIXED_RUN", detail="real_ts and ts disagree with 1:1 clock")
    if manifest.get("real_start"):
        start = datetime.fromisoformat(manifest["real_start"])
        if start.tzinfo is not None:
            raise ValueError("real_start must use the same naive UTC convention as real_ts")
        end = start + duration if duration is not None else None
        for event in events:
            if event.real < start or (end is not None and event.real >= end):
                issue("ERROR", "OUTSIDE_REAL_RUN", event.line)


def precision(timeline, events, labels, policy="sum"):
    eligible = timeline.eligible(policy)
    advised = {event.order for event in events if event.action == "recommend"
               and event.order in eligible and timeline.available(event.order, event.ts)}
    if labels is None or eligible - labels.keys():
        return {"status": "NOT_EVALUABLE", "eligible": len(eligible), "valid_recommendations": len(advised),
                "precision": None, "recall": None, "f1": None, "score": None, "tp": None, "fp": None, "fn": None,
                "missing_labels": None if labels is None else sorted(eligible - labels.keys())}
    useful = {key for key in eligible if labels[key]}
    tp, fp, fn = advised & useful, advised - useful, useful - advised
    p = len(tp) / len(advised) if advised else 0
    r = len(tp) / len(useful) if useful else 0
    f1 = 2 * len(tp) / (2 * len(tp) + len(fp) + len(fn)) if tp or fp or fn else 0
    return {"status": "EVALUATED", "eligible": len(eligible), "valid_recommendations": len(advised),
            "precision": p, "recall": r, "f1": f1, "score": 40 * f1,
            "tp": sorted(tp), "fp": sorted(fp), "fn": sorted(fn)}


def latency_stats(values):
    if not values:
        return dict(n=0, median_ms=None, p50_ms=None, p95_ms=None, p99_ms=None, max_ms=None)
    ordered = sorted(values)
    return {"n": len(values), "median_ms": median(values), "p50_ms": median(values),
            "p95_ms": ordered[ceil(.95 * len(values)) - 1], "p99_ms": ordered[ceil(.99 * len(values)) - 1],
            "max_ms": ordered[-1]}


def speed(ms):
    return next((score for limit, score in ((1000, 20), (1500, 16), (2000, 12), (3000, 6)) if ms <= limit), 0)


def next_pairs(phrases):
    assistant = None
    pairs = []
    for item in reversed(phrases):
        if item.speaker == "assistant":
            assistant = item
        else:
            ms = round((assistant.real - item.real).total_seconds() * 1000) if assistant else None
            pairs.append({"driver_line": item.line, "assistant_line": assistant.line if assistant else None,
                          "ms": ms, "reason": "NO_REPLY" if ms is None else "NEGATIVE" if ms < 0 else None,
                          "next_is_advice": bool(assistant and assistant.action in ADVICE)})
    return list(reversed(pairs))


def spoken_orders(events, phrases, timeline, labels):
    first = {}
    for event in events:
        if event.action in ADVICE:
            first.setdefault(event.order, event)
    late = [] if timeline is None else sorted(key for key, event in first.items() if timeline.expired(key, event.ts))
    unobserved = None if timeline is None else sorted(key for key, event in first.items()
                                                        if not timeline.available(key, event.ts) and key not in late)
    countable = labels is not None and not (first.keys() - labels.keys())
    words = [len(WORDS.findall(event.text)) for event in phrases if event.action in ADVICE]
    average = sum(words) / len(words) if words else None
    word_penalty = 10 if average is not None and average > 20 else 5 if average is not None and average > 12 else 0
    quiet = (max(0, 20 * sum(labels[key] for key in first) / len(first) - word_penalty)
             if first and countable else 0 if not first else None)
    penalty = (2 * sum(labels[key] for key in late) if len(late) and labels is not None
               and not (set(late) - labels.keys()) else 0 if timeline is not None and not late else None)
    return {"count": len(first), "phrases": len(words), "avg_words": average, "word_penalty": word_penalty,
            "score": quiet, "first_expired": late if timeline is not None else None, "first_unavailable_other": unobserved,
            "speed_penalty": penalty}


def command_protocol(path, phrases):
    if not path:
        return {"score": None, "first_attempt_success_rate": None, "causal_latency": latency_stats([])}
    commands = [row for _, row in rows(path, COMMAND_FIELDS)]
    if sorted(integer(row["number"], 1) for row in commands) != list(range(1, 11)):
        raise ValueError("command protocol requires exactly commands 1–10")
    attempts = sum(integer(row["retries"]) for row in commands)
    if attempts > 3 or any(integer(row["retries"]) and row["retry_reason"] != "STT_UNRECOGNIZED" for row in commands):
        raise ValueError("only three STT_UNRECOGNIZED repeats are allowed")
    correct = first_correct = spoken = 0
    missing, causal, excluded = [], [], []
    by_endpoint = {(event.speaker, event.real): event for event in phrases}
    for row in commands:
        number, result = int(row["number"]), row["result"]
        if result == "UNSPOKEN":
            if row["phrase"] or integer(row["retries"]) or row["points"] not in ("", "0"):
                raise ValueError("unspoken command must be zero and must not have a phrase or retry")
            excluded.append({"command": number, "reason": "UNSPOKEN"})
            continue
        spoken += 1
        if (result not in {"PASS", "FAIL"} or row["verified"] != "1" or not all(
                row[field].strip() for field in ("phrase", "expected_action", "actual_action", "state_before",
                                                  "state_after", "evidence"))):
            missing.append(number)
            continue
        if not all(isinstance(json.loads(row[field]), dict) for field in ("state_before", "state_after")):
            raise ValueError(f"command {number}: states must be JSON objects")
        for field in ("expected_bid", "actual_bid"):
            if row[field]:
                integer(row[field], 1)
        if row["order_id"]:
            order_id(row["order_id"])
        if result == "PASS":
            if row["expected_action"] != row["actual_action"] or row["expected_bid"] != row["actual_bid"]:
                raise ValueError(f"verified command {number} contradicts expected action or stake")
            correct += 1
            first_correct += not integer(row["retries"])
        if row["points"] not in ("", "2" if result == "PASS" else "0"):
            raise ValueError(f"command {number}: declared points contradict outcome")
        stamps = row["driver_real_ts"], row["assistant_real_ts"]
        if all(map(REAL.fullmatch, stamps)):
            driver, assistant = map(datetime.fromisoformat, stamps)
            if (("driver", driver) in by_endpoint and ("assistant", assistant) in by_endpoint
                    and by_endpoint["driver", driver].text == row["phrase"] and assistant >= driver):
                causal.append(round((assistant - driver).total_seconds() * 1000))
                continue
        excluded.append({"command": number, "reason": "NO_VERIFIED_MATCH"})
    return {"score": None if missing else 2 * correct, "missing": missing, "repeats": attempts,
            "first_attempt_success_rate": None if missing or not spoken else first_correct / spoken,
            "first_attempt_denominator": spoken, "causal_latency": latency_stats(causal), "causal_excluded": excluded}


def evaluate(log, *, package=None, manifest=None, labels_path=None, commands_path=None, legacy=False):
    started, cpu = time.perf_counter(), time.process_time()
    for path in (log, labels_path, commands_path):
        if path and Path(path).stat().st_size > MAX_LOG:
            raise ValueError(f"{path}: input exceeds 10 MiB")
    manifest = manifest or {}
    origin = manifest.get("origin", "unverified")
    if origin not in {"unverified", "internal", "official", "synthetic_fixture", "archive_qa"}:
        raise ValueError("unknown run origin")
    issues = []

    def issue(severity, code, line=None, detail=None):
        issues.append(dict(severity=severity, code=code, line=line, detail=detail))

    sha = digest(log)
    if manifest.get("log_sha256") and manifest["log_sha256"] != sha:
        issue("ERROR", "LOG_HASH_MISMATCH")
    if not manifest.get("session_id") or not manifest.get("log_sha256"):
        issue("WARN", "RUN_PROVENANCE_UNCONFIRMED")
    if origin == "official" and (legacy or not manifest.get("session_id") or not manifest.get("log_sha256")):
        issue("ERROR", "OFFICIAL_PROVENANCE_REQUIRED")
    source = read_package(package, manifest) if package else None
    package_files = ("feed_snapshots.csv", "smart_notifications.csv", "orders.csv", "zone_distances.csv")
    source_hashes = manifest.get("package_sha256", {})
    if not isinstance(source_hashes, dict):
        raise ValueError("package_sha256 must be an object")
    if package and source_hashes:
        for name in package_files:
            if source_hashes.get(name) != digest(Path(package) / name):
                issue("ERROR", "PACKAGE_HASH_MISMATCH", detail=name)
    if package and origin == "official" and not source_hashes:
        issue("ERROR", "OFFICIAL_PACKAGE_PROVENANCE_REQUIRED")
    events = read_log(log, issue, allow_legacy=legacy, diagnostic_only=package is None and legacy)
    if not events:
        issue("WARN", "NO_EVENTS")
    labels = None
    if labels_path:
        labels = {}
        seen_labels = set()
        for _, row in rows(labels_path, ("order_id", "useful")):
            key = order_id(row["order_id"])
            if row["useful"] not in ("", "0", "1") or key in seen_labels:
                raise ValueError("duplicate or nonbinary label")
            seen_labels.add(key)
            if row.get("session_id") and row["session_id"] != manifest.get("session_id"):
                issue("ERROR", "LABEL_RUN_MISMATCH", detail=key)
            if source and key not in source[2]:
                issue("WARN", "LABEL_OUTSIDE_PACKAGE", detail=key)
            if row["useful"]:
                labels[key] = row["useful"] == "1"
        if manifest.get("label_source") != "official" and not (
                origin == "synthetic_fixture" and manifest.get("label_source") == "synthetic"):
            labels = None
            issue("WARN", "LABELS_NOT_OFFICIAL")
    read_end = time.perf_counter()
    timeline = Timeline(*source) if source else None
    timeline_end = time.perf_counter()
    events, phrases = group(events, issue)
    clock_diagnostics(events, manifest, timeline, issue)
    recommendations = []
    eligible = timeline.eligible() if timeline else set()
    for event in events:
        if timeline and event.action == "recommend":
            available = timeline.available(event.order, event.ts)
            if not available:
                issue("WARN", "RECOMMEND_UNAVAILABLE", event.line, event.order)
            recommendations.append({"line": event.line, "order_id": event.order, "available": available,
                                    "eligible": event.order in eligible})
    accuracy = precision(timeline, events, labels) if timeline else {
        "status": "NOT_EVALUABLE", "precision": None, "recall": None, "f1": None, "score": None}
    alternative = precision(timeline, events, labels, "max") if timeline else None
    quiet = spoken_orders(events, phrases, timeline, labels)
    pairs = next_pairs(phrases)
    measured = latency_stats([pair["ms"] for pair in pairs if pair["reason"] is None])
    base = speed(measured["median_ms"]) if measured["n"] else None
    penalty = quiet["speed_penalty"]
    speed_score = max(0, base - penalty) if base is not None and penalty is not None else None
    understanding = command_protocol(commands_path, phrases)
    components = [accuracy["score"], understanding["score"], speed_score, quiet["score"]]
    validity = "ERROR" if any(item["severity"] == "ERROR" for item in issues) else "PASS"
    semantics = {item["code"] for item in issues} - {"LEGACY_REAL_TS", "DEMO_ALIAS", "LABELS_NOT_OFFICIAL"}
    assistant_counts = {}
    for pair in pairs:
        if pair["assistant_line"] is not None:
            line = pair["assistant_line"]
            assistant_counts[line] = assistant_counts.get(line, 0) + 1
    total = sum(components) if (validity == "PASS" and timeline and all(x is not None for x in components)
                               and manifest.get("session_id") and manifest.get("log_sha256")
                               and origin in {"official", "synthetic_fixture"}) else None
    return {
        "version": VERSION, "origin": origin, "session_id": manifest.get("session_id"),
        "mode": "evaluate" if timeline else "journal_only", "log_sha256": sha,
        "validation": validity, "issues": issues, "unique_rows": len(events), "phrases": len(phrases),
        "journal_assessment": {"structure": "ERROR" if any(item["code"] == "LOG_ROW" for item in issues) else "PASS",
                               "semantics": validity if validity == "ERROR" else "REVIEW" if semantics else "PASS",
                               "spoken_verification": "NOT_EVALUABLE"},
        "recommendation_rows": recommendations,
        "accuracy": accuracy, "accuracy_longest_occurrence": alternative, "understanding": understanding,
        "speed": {"score": speed_score, "base": base, "pairs": pairs, "shared_next_assistant_lines":
                  [line for line, count in assistant_counts.items() if count > 1], **measured},
        "intrusiveness": quiet, "total": total,
        "resources": {"read_s": read_end - started, "timeline_s": timeline_end - read_end,
                      "metrics_s": time.perf_counter() - timeline_end, "wall_s": time.perf_counter() - started,
                      "cpu_s": time.process_time() - cpu, "peak_rss_bytes": peak_rss()},
        "evidence_limits": ["CSV cannot establish actual spoken words or reconstruct interrupted audio",
                            "Unmarked prosody, barge-in and waiting cues require independent evidence"],
    }


def markdown(report):
    def shown(value):
        return "NOT_EVALUABLE" if value is None else str(round(value, 3)) if isinstance(value, float) else str(value)
    lines = [f"# Drivee {VERSION}", "",
             f"Run {report.get('session_id') or 'unconfirmed'}. Origin {report.get('origin')}. Mode {report.get('mode')}.",
             "", f"Validation **{report['validation']}**. Total **{shown(report.get('total'))}**.", "",
             "| Criterion | Score |", "|---|---:|"]
    for section in ("accuracy", "understanding", "speed", "intrusiveness"):
        lines.append(f"| {section} | {shown(report.get(section, {}).get('score'))} |")
    accuracy = report.get("accuracy", {})
    lines += ["", f"Precision {shown(accuracy.get('precision'))}, recall {shown(accuracy.get('recall'))}, F1 {shown(accuracy.get('f1'))}.",
              f"Median response {shown(report.get('speed', {}).get('median_ms'))} ms."]
    if accuracy.get("tp") is not None:
        lines += ["", "| Classification | Count | Order IDs |", "|---|---:|---|"]
        for key in ("tp", "fp", "fn"):
            values = accuracy[key]
            lines.append(f"| {key.upper()} | {len(values)} | {', '.join(values) or '—'} |")
    lines += ["", "## Diagnostics", "", "| Level | Code | CSV record including header | Detail |", "|---|---|---:|---|"]
    for issue in report["issues"]:
        values = [str(issue.get(key) or "").replace("|", "\\|").replace("\n", " ") for key in ("severity", "code", "line", "detail")]
        lines.append("| " + " | ".join(values) + " |")
    lines += ["", "## Evidence limits", "", *(f"- {line}" for line in report.get("evidence_limits", []))]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", required=True, type=Path)
    for name in ("package", "manifest", "labels", "commands", "output"):
        parser.add_argument(f"--{name}", type=Path)
    parser.add_argument("--legacy-log", action="store_true", help="allow historical ISO timestamps for diagnostic use")
    args = parser.parse_args(argv)
    if args.output:
        inputs = {path.resolve() for path in (args.log, args.manifest, args.labels, args.commands) if path}
        if any((args.output / file).resolve() in inputs for file in ("report.json", "report.md")):
            parser.error("--output must not overwrite an input file")
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig")) if args.manifest else {}
        if not isinstance(manifest, dict):
            raise ValueError("manifest must be a JSON object")
        report = evaluate(args.log, package=args.package, manifest=manifest, labels_path=args.labels,
                          commands_path=args.commands, legacy=args.legacy_log)
    except (OSError, ValueError, TypeError, csv.Error, InvalidOperation) as exc:
        report = {"version": VERSION, "validation": "ERROR", "total": None,
                  "issues": [{"severity": "ERROR", "code": "INPUT", "detail": str(exc)}]}
    serialized = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "report.json").write_text(serialized, encoding="utf-8")
        (args.output / "report.md").write_text(markdown(report), encoding="utf-8")
    else:
        print(serialized, end="")
    return 2 if report["validation"] == "ERROR" else 0


if __name__ == "__main__":
    sys.exit(main())
