"""Offline reconstruction of the recorded feed and notification availability."""
import csv
import re
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

HISTORICAL = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?")
ORDER_ID = re.compile(r"[0-9]{1,24}")
UPLOAD_BUDGET = 10 * 1024 * 1024
ORDER_LIFETIME_SECONDS = 15


def stamp(raw):
    if not HISTORICAL.fullmatch(raw):
        raise ValueError(f"invalid historical timestamp {raw!r}")
    return datetime.fromisoformat(raw)


def window_duration(start, end):
    duration = end - start
    if duration <= timedelta(0):
        raise ValueError("invalid evaluation window: shift end must follow shift start")
    return duration


def rows(path, fields, *, exact=False):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        names = reader.fieldnames or []
        if (len(names) != len(set(names)) or not set(fields).issubset(names)
                or exact and names != list(fields)):
            raise ValueError(f"{path}: unexpected CSV header")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"{path}:{reader.line_num}: unexpected field count")
            yield reader.line_num, row


def order_id(raw):
    if not ORDER_ID.fullmatch(raw) or not int(raw):
        raise ValueError(f"invalid order id {raw!r}")
    return raw


def integer(raw, minimum=0):
    if not raw.isascii() or not raw.isdecimal() or int(raw) < minimum:
        raise ValueError(f"invalid integer {raw!r}")
    return int(raw)


def merge(intervals):
    joined = []
    for start, end in sorted(intervals):
        if start >= end:
            continue
        if joined and joined[-1][1] >= start:
            joined[-1] = joined[-1][0], max(joined[-1][1], end)
        else:
            joined.append((start, end))
    return joined


class Timeline:
    def __init__(self, frames, notices, created, start, end, lifetime=ORDER_LIFETIME_SECONDS):
        self.start, self.end = start, end
        self.created = created
        self.feed, self.notices = defaultdict(list), defaultdict(list)
        # Mapping assignment preserves the last physical row at equal timestamps.
        effective = dict(frames)
        starts = {}
        for time, ids in sorted(effective.items()):
            ids = set(ids)
            for key in starts.keys() - ids:
                self.feed[key].append((max(starts.pop(key), created[key], start), min(time, end)))
            for key in ids - starts.keys():
                starts[key] = time
        for key, time in starts.items():
            self.feed[key].append((max(time, created[key], start), end))
        for time, key in notices:
            lower, upper = max(time, created[key], start), min(time + timedelta(seconds=lifetime), end)
            if lower < upper:
                self.notices[key].append((lower, upper))
        self.feed = {key: merge(spans) for key, spans in self.feed.items()}
        self.notices = {key: merge(spans) for key, spans in self.notices.items()}
        self.availability = {key: merge(self.feed.get(key, []) + self.notices.get(key, []))
                             for key in self.feed.keys() | self.notices.keys()}

    def available(self, key, time):
        spans = self.availability.get(key, ())
        index = bisect_right(spans, time, key=lambda span: span[0]) - 1
        return index >= 0 and time < spans[index][1]

    def expired(self, key, time):
        spans = self.availability.get(key, ())
        return bool(spans and spans[0][1] <= time and not self.available(key, time))

    def eligible(self, policy="sum"):
        result = {key for key, spans in self.notices.items() if spans}
        for key, spans in self.feed.items():
            durations = [(end - start).total_seconds() for start, end in spans]
            duration = sum(durations) if policy == "sum" else max(durations, default=0)
            if duration >= 10:
                result.add(key)
        return result


def read_package(folder, manifest):
    paths = {name: Path(folder) / (name + ".csv") for name in
             ("feed_snapshots", "smart_notifications", "orders", "zone_distances")}
    if sum(path.stat().st_size for path in paths.values()) > UPLOAD_BUDGET:
        raise ValueError("use a bounded fragment, at most 10 MiB of source CSV")

    zones = defaultdict(set)
    for _, row in rows(paths["zone_distances"], ("zone_a", "zone_b", "distance_km")):
        a, b = integer(row["zone_a"], 1), integer(row["zone_b"], 1)
        distance = Decimal(row["distance_km"])
        if (not distance.is_finite() or distance < 0 or a == b and distance != 0 or b in zones[a]):
            raise ValueError("invalid or duplicate zone distance")
        zones[a].add(b)
    if not zones or any(group != zones.keys() for group in zones.values()):
        raise ValueError("incomplete zone distance matrix")

    frames, notices, created = [], [], {}
    for _, row in rows(paths["feed_snapshots"], ("ts", "order_ids", "pickup_m")):
        ids = tuple(order_id(key) for key in row["order_ids"].split(";")) if row["order_ids"] else ()
        pickup = [integer(value) for value in row["pickup_m"].split(";")] if row["pickup_m"] else []
        if len(ids) != len(pickup) or len(ids) != len(set(ids)):
            raise ValueError("misaligned or duplicate IDs in feed snapshot")
        if row.get("driver_zone") not in (None, "", "other") and integer(row["driver_zone"], 1) not in zones:
            raise ValueError("unknown driver zone")
        frames.append((stamp(row["ts"]), ids))
    if not frames:
        raise ValueError("feed is empty")
    for _, row in rows(paths["smart_notifications"], ("sent_ts", "order_id", "pickup_m", "price")):
        integer(row["pickup_m"])
        integer(row["price"], 1)
        notices.append((stamp(row["sent_ts"]), order_id(row["order_id"])))
    referenced = {key for _, ids in frames for key in ids} | {key for _, key in notices}
    for _, row in rows(paths["orders"], ("order_id", "created_ts", "from_zone", "to_zone",
                                          "passenger_price", "recommended_price", "trip_duration_s")):
        key = order_id(row["order_id"])
        if key not in referenced:
            continue
        if key in created:
            raise ValueError(f"duplicate order {key}")
        if any(row[field] != "other" and integer(row[field], 1) not in zones for field in ("from_zone", "to_zone")):
            raise ValueError(f"unknown zone of order {key}")
        integer(row["passenger_price"], 1)
        if row["recommended_price"]:
            integer(row["recommended_price"])
        integer(row["trip_duration_s"], 1)
        created[key] = stamp(row["created_ts"])
    if referenced - created.keys():
        raise ValueError("orders.csv lacks referenced orders")
    first = min(time for time, _ in frames + notices)
    start = stamp(manifest["shift_start"]) if manifest.get("shift_start") else first
    lifetime = timedelta(seconds=ORDER_LIFETIME_SECONDS)
    effective_frames = dict(frames)
    frame_time = max(effective_frames)
    frame_orders = effective_frames[frame_time]
    inferred_end = max(start + timedelta(seconds=1), frame_time + lifetime if frame_orders else frame_time)
    if notices:
        inferred_end = max(inferred_end, max(time for time, _ in notices) + lifetime)
    end = stamp(manifest["shift_end"]) if manifest.get("shift_end") else inferred_end
    window_duration(start, end)
    return frames, notices, created, start, end
