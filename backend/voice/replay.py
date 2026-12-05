"""Read a locally mounted case slice and project the feed at the replay clock."""
import csv
import json
import os
import time
from bisect import bisect_right
from datetime import datetime, timedelta
from functools import lru_cache
from math import ceil
from pathlib import Path

from django.db import connection, DatabaseError, transaction
from rest_framework.exceptions import APIException

from .history import HistoryUnavailable, replay_frames
from .archive_cache import archive_window_cache
from .demand import DATA_DIR
from .demo_ride import ORDERS
from . import order_scoring, work_area


NOTIFICATION_LIFETIME = 15
SYNTHETIC_ARCHIVE_ID = 990000001
DEMO_NOTIFICATION_LIFETIME = 20
DEMO_FEED_INTERVAL = 30
DEMO_ARRIVAL_NAMES = ("Алина", "Михаил", "Екатерина", "Роман", "Вера", "Илья", "Дарья", "Максим")


def instant(value):
    return datetime.fromisoformat(value)


class ArchiveUnavailable(APIException):
    status_code = 503
    default_detail = "Архив смен временно недоступен."


def archive_rows(query, parameters):
    try:
        with connection.cursor() as cursor:
            cursor.execute(query, parameters)
            columns = [column[0] for column in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
    except DatabaseError as exc:
        raise ArchiveUnavailable() from exc


def archive_shift(shift_id):
    rows = archive_rows("""
        SELECT shift_id, driver_id, shift_start, shift_end, rides, earnings
        FROM drivee_data.shifts WHERE shift_id = %s
    """, [shift_id])
    if not rows:
        return None
    row = rows[0]
    start = row.pop("shift_start")
    finish = row.pop("shift_end")
    return {**row, "start": start.isoformat(" "), "end": finish.isoformat(" "),
            "preview_end": min(finish, start + timedelta(minutes=10)).isoformat(" ")}


def replay_order(row):
    key = str(row["order_id"])
    fare = int(row["passenger_price"])
    suggested = int(row["recommended_price"] or fare)
    return {
        "id": key, "passenger": f"Заказ №{key}", "pickup": f'Зона {row["from_zone"]}',
        "destination": f'Зона {row["to_zone"]}', "meeting": f'Подача в зоне {row["from_zone"]}',
        "pickup_area": row["from_zone"], "dropoff_area": row["to_zone"],
        "pickup_point": None, "dropoff_point": None,
        "fare": fare, "suggested_fare": suggested,
        "counter_limit": order_scoring.counter_limit(fare, suggested), "trip_minutes": max(1, ceil(int(row["trip_duration_s"]) / 60)),
    }


@archive_window_cache(max_windows=4, max_bytes=4 * 1024 * 1024)
def archive_slice(shift_id, start_text, end_text, carry_start=None):
    start, end = instant(start_text), instant(end_text)
    try:
        snapshots = (replay_frames(shift_id, start, end, instant(carry_start)) if carry_start is not None
                     else replay_frames(shift_id, start, end))
    except HistoryUnavailable as exc:
        raise ArchiveUnavailable("Не удалось прочитать снимки ленты. Попробуйте ещё раз.") from exc
    rows = archive_rows("""
        SELECT sent_ts, order_id, pickup_m, price FROM drivee_data.smart_notifications
        WHERE shift_id = %s AND sent_ts > %s AND sent_ts < %s ORDER BY sent_ts, order_id
    """, [shift_id, start - timedelta(seconds=NOTIFICATION_LIFETIME), end])
    notices = [((row["sent_ts"] - start).total_seconds(), str(row["order_id"]), row["pickup_m"], row["price"]) for row in rows]
    frames = [(stamp, pairs) for stamp, pairs, _ in snapshots]
    ids = {int(key) for _, pairs in frames for key, _ in pairs}
    ids.update(row["order_id"] for row in rows)
    orders = {}
    if ids:
        for row in archive_rows("""
            SELECT order_id, created_ts, from_zone, to_zone, passenger_price, recommended_price, trip_duration_s
            FROM drivee_data.orders WHERE order_id = ANY(%s)
        """, [sorted(ids)]):
            orders[str(row["order_id"])] = ((row["created_ts"] - start).total_seconds(), replay_order(row))
    meta = {"shift_id": shift_id, "start": start_text, "end": end_text,
            "frame_zones": [zone for _, _, zone in snapshots]}
    return meta, orders, frames, [stamp for stamp, _ in frames], notices


@lru_cache(maxsize=2)
def load(folder):
    root = Path(folder)
    metadata = json.loads((root / "sample.json").read_text(encoding="utf-8"))
    start = instant(metadata["start"])

    def seconds(value):
        return (instant(value) - start).total_seconds()

    def rows(name):
        with (root / name).open(encoding="utf-8-sig", newline="") as file:
            yield from csv.DictReader(file)

    orders = {}
    for row in rows("orders.csv"):
        key = row["order_id"]
        orders[key] = (seconds(row["created_ts"]), replay_order(row))
    frames = []
    for row in rows("feed_snapshots.csv"):
        ids = row["order_ids"].split(";") if row["order_ids"] else []
        distances = row["pickup_m"].split(";") if row["pickup_m"] else []
        frames.append((seconds(row["ts"]), tuple((key, int(distance)) for key, distance in zip(ids, distances, strict=True)), row.get("driver_zone")))
    frames.sort(key=lambda frame: frame[0])
    metadata["frame_zones"] = [zone for _, _, zone in frames]
    frames = [(stamp, entries) for stamp, entries, _ in frames]
    notifications = sorted((seconds(row["sent_ts"]), row["order_id"], int(row["pickup_m"]), int(row["price"]))
                           for row in rows("smart_notifications.csv"))
    return metadata, orders, frames, [frame[0] for frame in frames], notifications


@lru_cache(maxsize=32)
def _metadata(manifest, mtime):
    meta = json.loads(manifest.read_text(encoding="utf-8"))
    return {key: meta[key] for key in ("shift_id", "start", "end", "earnings") if key in meta}


def shift_catalog(*, public=False):
    """Mounted slices can extend or replace the small, bundled case samples."""
    sources = {}
    roots = [Path(__file__).with_name("shift_samples")]
    directory = os.getenv("DRIVEE_REPLAY_DIR", "").strip()
    if directory and not public:
        roots.append(Path(directory))
    for root in roots:
        for manifest in [*sorted(root.glob("*/sample.json")), root / "sample.json"]:
            if not manifest.is_file():
                continue
            meta = _metadata(manifest, manifest.stat().st_mtime_ns)
            sources[int(meta["shift_id"])] = (manifest.parent, meta)
    return sources


def configured_slice(shift_id, *, public=False):
    entry = shift_catalog(public=public or shift_id == SYNTHETIC_ARCHIVE_ID).get(shift_id)
    return load(entry[0]) if entry else None


@lru_cache(maxsize=2)
def final_slice(session):
    from .models import FinalReplay

    metadata, orders, frames, notices, *extra = FinalReplay.objects.values_list("timeline", flat=True).get(pk=session)
    # Equal timestamps represent one effective frame, with the last physical row winning.
    effective = {row[0]: row for row in frames}
    frames = [(row[0], row[1]) for row in effective.values()]
    if extra:
        metadata["frame_zones"] = [row[2] for row in effective.values()]
        metadata["distances_m"] = extra[0]
    starts = {}
    previous = set()
    for index, (_, entries) in enumerate(frames):
        current = {key for key, _ in entries}
        for key in current - previous:
            starts.setdefault(key, []).append(index)
        previous = current
    metadata["feed_occurrence_starts"] = starts
    return metadata, orders, frames, [stamp for stamp, _ in frames], notices


DEMO_GEOGRAPHY = work_area.DEMO_GEOGRAPHY
DEMO_DISTRICTS = {key: work_area.district_for_point(stop["point"]) for key, stop in DEMO_GEOGRAPHY["places"].items()}
DEMO_FEED_ORDERS = {}


def demo_places(route):
    start, end = route
    pickup, dropoff = (DEMO_GEOGRAPHY["places"][key] for key in (start, end))
    pickup_m = max(100, round(work_area.distance_km(work_area.DRIVER_START, pickup["point"]) * 20) * 50)
    return dict(pickup=pickup["name"], destination=dropoff["name"], meeting=pickup["meeting"],
                pickup_area=DEMO_DISTRICTS[start], dropoff_area=DEMO_DISTRICTS[end], pickup_m=pickup_m,
                pickup_point=pickup["point"], dropoff_point=dropoff["point"])


for index, (passenger, pickup_minutes, trip_minutes, fare, counter_limit) in enumerate((
    ("Марина", 5, 10, 410, 460),
    ("Алексей", 6, 16, 580, 640),
    ("Саша", 3, 11, 390, 440),
    ("Виктор", 4, 15, 540, 590),
    ("Елена", 8, 12, 420, 470),
    ("Дмитрий", 9, 25, 640, 710),
    ("Ольга", 9, 12, 450, 500),
    ("Павел", 10, 17, 510, 570),
    ("Наталья", 8, 11, 430, 480),
    ("Сергей", 11, 19, 520, 580),
    ("Ирина", 7, 12, 410, 460),
    ("Максим", 10, 18, 500, 560),
    ("Татьяна", 10, 13, 460, 510),
    ("Артём", 12, 20, 530, 590),
    ("Юлия", 8, 12, 440, 490),
    ("Роман", 9, 17, 480, 540),
    ("Дарья", 8, 11, 415, 465),
    ("Никита", 11, 23, 655, 720),
)):
    DEMO_FEED_ORDERS[str(104 + index)] = dict(
        **demo_places(DEMO_GEOGRAPHY["routes"][index]), passenger=passenger, pickup_minutes=pickup_minutes,
        trip_minutes=trip_minutes, fare=fare, counter_limit=counter_limit,
    )


def demo_timeline(replay, elapsed):
    tick = int(elapsed // DEMO_FEED_INTERVAL)
    cycle = tick * DEMO_FEED_INTERVAL
    orders = {key: (0, {**item, "id": key, "suggested_fare": item["counter_limit"]})
              for key, item in (ORDERS | DEMO_FEED_ORDERS).items()}
    feed = [("market", 1200), ("theatre", 2400), *((key, item["pickup_m"]) for key, item in DEMO_FEED_ORDERS.items())]
    # Simulate updated pickup distances while retaining each order's identity and price.
    if tick:
        feed = [(key, max(100, distance + ((tick + position) % 5 - 2) * 120))
                for position, (key, distance) in enumerate(feed)]
    arrivals = []
    for sequence in range(tick, max(0, tick - 4), -1):
        key = str(200 + sequence)
        route_index = (sequence - 1) % len(DEMO_FEED_ORDERS)
        template = DEMO_FEED_ORDERS[str(104 + route_index)]
        stops = demo_places(reversed(DEMO_GEOGRAPHY["routes"][route_index]))
        fare = template["fare"] + 30
        order = {**template, **stops, "id": key, "passenger": DEMO_ARRIVAL_NAMES[(sequence - 1) % len(DEMO_ARRIVAL_NAMES)],
                 "pickup_minutes": max(2, ceil(stops["pickup_m"] / 333)),
                 "fare": fare, "suggested_fare": template["counter_limit"] + 30,
                 "counter_limit": template["counter_limit"] + 30}
        orders[key] = (sequence * DEMO_FEED_INTERVAL, order)
        arrivals.append((key, order["pickup_m"]))
    feed = (arrivals + feed)[:20]
    candidates = {key: {**orders[key][1], "pickup_m": distance} for key, distance in feed}
    ranked = order_scoring.ranked_offers(candidates, candidates, {}, work_area.DRIVER_START)
    eligible = {key for key, _, _ in ranked}
    newest = arrivals[0][0] if arrivals else None
    key = newest if newest in eligible else ranked[tick % len(ranked)][0]
    notices = [(cycle, key, candidates[key]["pickup_m"], candidates[key]["fare"])]
    return replay, orders, [(cycle, feed)], [cycle], notices


def demo_clock(now):
    start = datetime.fromtimestamp(now)
    return {"shift_id": 0, "start": start.isoformat(" ", timespec="seconds"),
            "end": (start + timedelta(days=1)).isoformat(" ", timespec="seconds"), "started_at": now}


def event_clock(state, now):
    """Resolve relative event dates against the displayed CSV shift clock."""
    shift = state.get("replay")
    if not shift or not shift["shift_id"]:
        return now
    started_at = shift["started_at"]
    stamp = state.get("shift_ended_at", now.timestamp())
    elapsed = timedelta(seconds=0 if started_at is None else max(0, stamp - started_at))
    clock = min(instant(shift["start"]) + elapsed, instant(shift["end"]))
    return clock if clock.tzinfo else clock.replace(tzinfo=now.tzinfo)


def advance_manual_feed(state, now):
    shift = state.get("replay", {})
    if "manual_feed_at" in shift and shift["started_at"] is not None:
        shift["manual_feed_at"] = max(0, now - shift["started_at"])
    refresh(state, now)


@lru_cache(maxsize=1)
def zone_distances():
    with transaction.atomic():
        rows = archive_rows("SELECT zone_a, zone_b, distance_km FROM drivee_data.zone_distances", [])
    distances = {}
    for row in rows:
        distances.setdefault(row["zone_a"], {})[row["zone_b"]] = round(row["distance_km"] * 1000)
    return distances


def mark_orders_on_way(details, state, frame_zone, imported_distances=None):
    trips = state.get("completed_trips")
    if state["replay"].get("public_demo") or (state["replay"].get("final_session") and imported_distances is None):
        return
    origin = str(frame_zone)
    if trips:
        last = max(trips.values(), key=lambda trip: trip["completed_at"])
        origin = last["destination"].removeprefix("Зона ")
    if not origin.isdecimal():
        return
    try:
        distances = zone_distances() if imported_distances is None else imported_distances
    except ArchiveUnavailable:
        return
    zone_key = int if imported_distances is None else str
    direct = distances.get(zone_key(origin), {})
    for order in details.values():
        pickup, dropoff = str(order.get("pickup_area")), str(order.get("dropoff_area"))
        if not pickup.isdecimal() or not dropoff.isdecimal():
            continue
        a, b = zone_key(pickup), zone_key(dropoff)
        via, rest = distances.get(a, {}), distances.get(b, {})
        if a not in direct or b not in via or not rest:
            continue
        # Same progress and 1.2 km detour rule as on the demo map.
        order["on_way_zones"] = sorted(int(z) for z in direct.keys() & via.keys() & rest.keys()
                                 if rest[z] < min(direct[z], via[z])
                                 and direct[a] + via[b] + rest[z] <= direct[z] + 1200)


def csv_timeline(shift, elapsed=0):
    if shift.get("final_session"):
        return final_slice(shift["final_session"])
    if shift.get("archive"):
        if shift.get("full_archive"):
            start, end = instant(shift["start"]), instant(shift["end"])
            duration = (end - start).total_seconds()
            offset = int(min(elapsed, max(0, duration - 0.001))) // 600 * 600
            beginning = start + timedelta(seconds=offset)
            finish = min(end, beginning + timedelta(seconds=600))
            return archive_slice(shift["shift_id"], beginning.isoformat(" "), finish.isoformat(" "), shift["start"])
        return archive_slice(shift["shift_id"], shift["start"], shift["end"])
    return configured_slice(shift["shift_id"], public=shift.get("public_demo", False))


def refresh(state, now=None):
    replay = state.get("replay")
    if not replay:
        return
    demo = replay["shift_id"] == 0
    if not demo:
        work_area.clear_named_area(state.get("earnings", {}))
    now = time.time() if now is None else now
    state["snapshot_at_ms"] = now * 1000
    if replay["started_at"] is None:
        state.update(orders={}, visible=[], notification_ids=[], feed_ids=[], replay_ended=False)
        return
    elapsed = max(0, now - replay["started_at"])
    dataset = demo_timeline(replay, elapsed) if demo else csv_timeline(replay, elapsed) if replay.get("full_archive") else csv_timeline(replay)
    if dataset is None:
        state.update(visible=[], notification_ids=[], feed_ids=[])
        return
    metadata, orders, frames, frame_times, notices = dataset
    origin = replay["started_at"]
    offset = 0
    if replay.get("full_archive"):
        offset = (instant(metadata["start"]) - instant(replay["start"])).total_seconds()
        origin += offset
        elapsed -= offset
    duration = (instant(metadata["end"]) - instant(metadata["start"])).total_seconds()
    window_ended = not demo and elapsed >= duration
    ended = state.get("work_state") == "ended" or window_ended
    if window_ended and replay.get("competition"):
        # End the queue, while keeping the current trip available for completion.
        state["earnings"]["offer"] = None
    manual_feed_at = replay.get("manual_feed_at")
    index = bisect_right(frame_times, elapsed if manual_feed_at is None else min(manual_feed_at, elapsed)) - 1
    if replay.get("competition") or replay.get("full_archive"):
        state["recorded_sources"] = {
            "frame": {"offset": frames[index][0] + offset, "orders": [
                {"order_id": key, "pickup_m": distance, "price": orders[key][1]["fare"]}
                for key, distance in frames[index][1] if orders[key][0] <= elapsed
            ]} if index >= 0 and not window_ended else None,
            "notifications": [
                {"offset": sent + offset, "order_id": key, "pickup_m": distance, "price": fare}
                for sent, key, distance, fare in notices
                if not window_ended and sent <= elapsed < sent + NOTIFICATION_LIFETIME and orders[key][0] <= elapsed
            ],
        }
    if manual_feed_at == 0 and (index < 0 or not frames[index][1]):
        # A new shift can start before its first populated feed snapshot.
        for first, (timestamp, entries) in enumerate(frames):
            if timestamp > elapsed:
                break
            if entries:
                index = first
                break
    hidden = set(state.get("replay_hidden", ()))
    visible = []
    notification_ids = []
    feed_ids = []
    details = {}

    def add(key, distance, smart_price=None, expires_at=None):
        if key in hidden or key not in orders or orders[key][0] > elapsed or (expires_at and key in details):
            return
        record = orders[key][1]
        order = {**record, "pickup_m": distance, "pickup_minutes": record.get("pickup_minutes", max(1, ceil(distance / 333)))}
        if smart_price is not None:
            order["fare"] = smart_price
            if not demo:
                order["counter_limit"] = order_scoring.counter_limit(smart_price, order["suggested_fare"])
            order["notification_expires_at_ms"] = expires_at
            notification_ids.append(key)
        order["suggested_fare"] = max(order["fare"], order["suggested_fare"])
        if key in details and "notification_expires_at_ms" in details[key]:
            notice = details[key]
            order["notification_expires_at_ms"] = notice["notification_expires_at_ms"]
            order["notification_terms"] = {field: notice[field] for field in
                                           ("fare", "pickup_m", "pickup_minutes", "suggested_fare", "counter_limit")}
        elif key not in details:
            visible.append(key)
        details[key] = order

    if not ended:
        dismissed = state.get("dismissed_notices", {}) if replay.get("final_session") else {}
        suppressed = set()
        lifetime = DEMO_NOTIFICATION_LIFETIME if demo else NOTIFICATION_LIFETIME
        for sent, key, distance, price in reversed(notices):
            deadline = round((origin + sent + lifetime) * 1000)
            if sent <= elapsed and now * 1000 < deadline and key not in suppressed:
                if dismissed.get(key) == deadline:
                    # The latest matching notice shadows any earlier overlapping copies.
                    suppressed.add(key)
                    continue
                add(key, distance, price, deadline)
    if index >= 0 and not ended:
        if demo or manual_feed_at is not None or ((replay.get("final_session") or replay.get("snapshot_feed")) and not ended):
            for key, distance in frames[index][1]:
                if key in hidden or key not in orders or orders[key][0] > elapsed:
                    continue
                feed_ids.append(key)
                add(key, distance)
                if "feed_occurrence_starts" in metadata:
                    starts = metadata["feed_occurrence_starts"][key]
                    details[key]["feed_occurrence"] = starts[bisect_right(starts, index) - 1]
        elif not ended:
            starts = {}
            present = {key for key, _ in frames[index][1]}
            for i in range(index, -1, -1):
                timestamp, entries = frames[i]
                present.intersection_update(key for key, _ in entries)
                if not present:
                    break
                for key in present:
                    starts[key] = max(0, timestamp)
                if timestamp <= elapsed - NOTIFICATION_LIFETIME:
                    break
            for key, distance in frames[index][1]:
                if key in hidden or key not in orders:
                    continue
                appeared = max(starts[key], orders[key][0])
                if elapsed >= appeared + NOTIFICATION_LIFETIME:
                    continue
                feed_ids.append(key)
                add(key, distance)
                if key in details:
                    start_ms = round((origin + appeared) * 1000)
                    details[key].update(feed_started_at_ms=start_ms,
                                        feed_expires_at_ms=start_ms + NOTIFICATION_LIFETIME * 1000)
    # An opened fare sheet reserves this occurrence, even after the CSV feed moves.
    if ended or demo or manual_feed_at is not None:
        # Stationary feeds do not reserve timed card occurrences.
        state.pop("fare_reservations", None)
    for key, saved in state.get("fare_reservations", {}).items():
        item = saved["item"]
        deadline = item.get("notification_expires_at_ms") or item["feed_expires_at_ms"]
        if replay.get("snapshot_feed") or replay.get("final_session"):
            current = details.get(key)
            if current and "fare_paused_at_ms" in item and deadline == current.get(
                    "notification_expires_at_ms", current.get("feed_expires_at_ms")):
                current["fare_paused_at_ms"] = item["fare_paused_at_ms"]
            continue
        if key in hidden or ("fare_paused_at_ms" not in item and now * 1000 >= deadline):
            continue
        if key not in visible:
            visible.insert(0, key)
        details[key] = item.copy()
        if "notification_expires_at_ms" in item and key not in notification_ids:
            notification_ids.append(key)
        if "notification_expires_at_ms" not in item and key in notification_ids:
            notification_ids.remove(key)
    declined = state.get("declined_occurrences", {})
    if declined and replay.get("final_session"):
        skipped = {key for key in visible if order_occurrences(details[key]).intersection(declined.get(key, ()))}
        visible = [key for key in visible if key not in skipped]
        feed_ids = [key for key in feed_ids if key not in skipped]
        notification_ids = [key for key in notification_ids if key not in skipped]
        for key in skipped:
            details.pop(key)
    # Keep the accepted route and submitted offer readable after the feed moves.
    previous = state.get("orders", {})
    submitted = (state.get("earnings", {}).get("offer") or {}).get("order")
    for key in (state.get("order"), submitted):
        if key in previous:
            details[key] = previous[key].copy()
            if replay.get("final_session"):
                for source in (visible, feed_ids, notification_ids):
                    if key in source:
                        source.remove(key)
    for key in details.keys() & orders.keys():
        details[key]["created_offset"] = orders[key][0] + offset
    if not demo:
        location_index = bisect_right(frame_times, elapsed) - 1
        zones = metadata.get("frame_zones")
        mark_orders_on_way(details, state, zones[location_index] if zones and location_index >= 0 else None,
                           metadata.get("distances_m"))
    hold = state.get("voice_recommendation_hold")
    if hold:
        key = hold["order"]
        if ended or key in hidden or state["stage"] != "offer" or state["earnings"].get("offer"):
            state.pop("voice_recommendation_hold", None)
        elif now < hold["until"]:
            details[key] = hold["item"]
            if key not in visible:
                visible.append(key)
            if key not in feed_ids:
                feed_ids.append(key)
            if key in notification_ids:
                notification_ids.remove(key)
    route = state.get("route_destination")
    if route:
        zone = route.get("zone")
        retained_orders = {state.get("order"), (state["earnings"].get("offer") or {}).get("order")}
        eligible = {
            key for key in visible
            if key in retained_orders or (
                order_scoring.matches_destination_zone(details[key], zone) if zone is not None else
                work_area.matches_route(details[key], route)
            )
        }
        visible = [key for key in visible if key in eligible]
        notification_ids = [key for key in notification_ids if key in eligible]
        feed_ids = [key for key in feed_ids if key in eligible]
    state.update(orders=details, visible=visible, notification_ids=notification_ids, feed_ids=feed_ids,
                 replay_ended=window_ended if replay.get("competition") else ended)
    if state["stage"] == "offer" and state.get("focus") not in visible:
        state["focus"] = None


def order_occurrences(item):
    occurrences = set()
    if "feed_occurrence" in item:
        occurrences.add(f'feed:{item["feed_occurrence"]}')
    deadline = item.get("notification_expires_at_ms")
    if deadline:
        occurrences.add(f"notice:{deadline}")
    return occurrences or {"order"}
