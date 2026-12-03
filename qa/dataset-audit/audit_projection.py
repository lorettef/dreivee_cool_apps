"""Read-only projection probes. Pipe to python - inside the isolated QA backend."""
import json
import os
import sys
from bisect import bisect_right
from math import ceil

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.db import connection, transaction
from voice import harness, history, order_scoring, replay, work_area
from voice.demo_ride import initial_state


def state_at(metadata, elapsed):
    state = initial_state()
    state["replay"] = {
        "shift_id": metadata["shift_id"], "archive": True, "snapshot_feed": True,
        "start": metadata["start"], "end": metadata["preview_end"],
        "started_at": 10000.0, "earnings": metadata["earnings"],
    }
    state["completed_fares"] = {}
    replay.refresh(state, 10000.0 + elapsed)
    return state


def unavailable_then_restored():
    actual = os.environ.get("DRIVEE_DATA_DIR")
    os.environ["DRIVEE_DATA_DIR"] = "/__driveassist_audit_missing__"

    def probe(_reader):
        return {"available": True}

    first = history._with_reader(probe)
    if actual is None:
        os.environ.pop("DRIVEE_DATA_DIR")
    else:
        os.environ["DRIVEE_DATA_DIR"] = actual
    print(json.dumps({"absent_mount": first, "restored_mount_in_same_process": history._with_reader(probe)}))


def carry_in(cursor):
    cursor.execute("""
        WITH near_start AS (
            SELECT n.shift_id, n.sent_ts, n.driver_id, s.driver_id AS shift_driver_id, s.shift_start, o.created_ts
            FROM drivee_data.smart_notifications n
            JOIN drivee_data.shifts s USING (shift_id)
            JOIN drivee_data.orders o USING (order_id)
            WHERE n.sent_ts >= s.shift_start - interval '15 seconds'
              AND n.sent_ts < s.shift_start
        )
        SELECT count(*), count(DISTINCT shift_id),
               count(*) FILTER (WHERE sent_ts > shift_start - interval '15 seconds'),
               count(DISTINCT shift_id) FILTER (WHERE sent_ts > shift_start - interval '15 seconds'),
               count(*) FILTER (WHERE driver_id <> shift_driver_id),
               count(*) FILTER (WHERE created_ts > shift_start)
        FROM near_start
    """)
    notices, shifts, active_notices, active_shifts, wrong_driver, future_order = cursor.fetchone()
    cursor.execute("""
        SELECT n.shift_id, count(DISTINCT n.order_id)
        FROM drivee_data.smart_notifications n
        JOIN drivee_data.shifts s USING (shift_id)
        JOIN drivee_data.orders o USING (order_id)
        WHERE n.sent_ts > s.shift_start - interval '15 seconds'
          AND n.sent_ts < s.shift_start AND o.created_ts <= s.shift_start
          AND n.driver_id = s.driver_id
        GROUP BY n.shift_id ORDER BY count(DISTINCT n.order_id) DESC, n.shift_id LIMIT 1
    """)
    sample = cursor.fetchone()
    result = {
        "near_start_notices": notices, "near_start_shifts": shifts,
        "active_at_start_notices": active_notices, "active_at_start_shifts": active_shifts,
        "wrong_driver": wrong_driver, "future_order": future_order,
    }
    if sample is not None:
        shift_id, expected = sample
        state = state_at(replay.archive_shift(shift_id), 0)
        context = harness.shift_context(state)
        result.update(
            should_carry_notices=expected,
            active_notice_ids_in_backend=len(state["notification_ids"]),
            archive_total_present_before_first_trip="archived_shift_income_rub" in context and not state["completed_fares"],
            archive_total_differs_from_fragment=context.get("archived_shift_income_rub") != context.get("fragment_income_rub"),
        )
    return result


def projected_orders(cursor):
    metadata = replay.archive_shift(1)
    if metadata is None:
        return {"available": False}
    timeline, _, frames, times, _ = replay.archive_slice(1, metadata["start"], metadata["preview_end"])
    states = [(elapsed, state_at(metadata, elapsed)) for elapsed in (0, 30, 120, 300, 599)]
    elapsed, state = max(states, key=lambda pair: len(pair[1]["feed_ids"]))
    frame_index = bisect_right(times, elapsed) - 1
    distances = dict(frames[frame_index][1]) if frame_index >= 0 else {}
    keys = [int(key) for key in state["feed_ids"]]
    cursor.execute("""
        SELECT order_id, passenger_price, recommended_price, trip_duration_s, from_zone, to_zone
        FROM drivee_data.orders WHERE order_id = ANY(%s)
    """, [keys])
    differences = dict(distance=0, fare=0, suggested_fare=0, trip_minutes=0, zones=0)
    observed = 0
    for order_id, fare, suggested, duration, from_zone, to_zone in cursor.fetchall():
        key = str(order_id)
        item = state["orders"][key]
        differences["distance"] += item["pickup_m"] != distances[key]
        differences["fare"] += item["fare"] != fare
        differences["suggested_fare"] += item["suggested_fare"] != max(fare, suggested or fare)
        differences["trip_minutes"] += item["trip_minutes"] != max(1, ceil(duration / 60))
        differences["zones"] += (item["pickup_area"], item["dropoff_area"]) != (from_zone, to_zone)
        observed += 1
    eligible = order_scoring.available_order_ids(state)
    default = order_scoring.ranked_offers(eligible, state["orders"], {}, work_area.DRIVER_START)
    named_area = order_scoring.ranked_offers(eligible, state["orders"], {"work_area": "Сайсары"}, work_area.DRIVER_START)
    named_direction = order_scoring.ranked_offers(
        eligible, state["orders"], {"home_direction": "Сайсары"}, work_area.DRIVER_START,
    )
    return {
        "sample_offset_seconds": elapsed, "feed_orders_compared": observed, "differences": differences,
        "zone_on_source_frame": frame_index >= 0 and bool(timeline["frame_zones"][frame_index]),
        "zone_in_replay_state": "driver_zone" in state or "driver_zone" in state["replay"],
        "orders_with_on_way_zones": sum("on_way_zones" in state["orders"][key] for key in state["visible"]),
        "ranked_without_preferences": len(default), "ranked_in_named_area": len(named_area),
        "ranked_with_named_direction": len(named_direction),
    }


if __name__ == "__main__":
    if "--missing-mount" in sys.argv:
        unavailable_then_restored()
    else:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            print(json.dumps({"carry_in": carry_in(cursor), "projection": projected_orders(cursor)}))
