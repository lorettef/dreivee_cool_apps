"""Compare decision-time policies on bounded local QA archive windows."""
import json
import os
import csv
from collections import Counter
from datetime import timedelta
from math import inf, nextafter
from statistics import median
from unittest.mock import patch

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.db import connection, transaction
from voice import order_scoring as scoring, replay, work_area
from voice.demo_ride import initial_state


SHIFTS = (39606, 32059, 61871, 42662, 41077, 22, 32807, 19921, 63357, 70746, 56230, 379)
THRESHOLD = scoring.MIN_GROSS_RUBLES_PER_HOUR
SEED = 42026
SPEEDS_KMH = (10, 15, 20, 25, 30)
THRESHOLDS = (400, 500, 600, 700, 800, 900, 1000, 1200, 1500)


def exact_hourly(order, seconds, metres_per_minute):
    elapsed = seconds + 60 * order["pickup_m"] / metres_per_minute
    return order["fare"] * 3600 / elapsed


def sample_pool():
    return replay.archive_rows("""
        WITH dates AS (
            SELECT day, ntile(3) OVER (ORDER BY day) AS split
            FROM (SELECT DISTINCT shift_start::date AS day FROM drivee_data.shifts) d
        ), ranked AS (
            SELECT s.shift_id, s.driver_id, s.shift_start, s.shift_end, d.split,
                   row_number() OVER (
                       PARTITION BY split, extract(hour FROM shift_start)::int / 6,
                           (shift_end - shift_start >= interval '4 hours'),
                           (shift_start::date <> shift_end::date)
                       ORDER BY md5(s.shift_id::text || %s)
                   ) AS stratum_rank
            FROM drivee_data.shifts s JOIN dates d ON d.day = s.shift_start::date
            WHERE s.shift_id <> ALL(%s) AND s.shift_end >= s.shift_start + interval '10 minute'
              AND s.shift_end::date IN (SELECT day FROM dates WHERE split = d.split)
        )
        SELECT shift_id, driver_id, shift_start, shift_end, split
        FROM ranked WHERE stratum_rank <= 2
        ORDER BY split, stratum_rank, md5(shift_id::text || %s)
    """, [str(SEED), list(SHIFTS), str(SEED)])


def historical_threshold(driver_id, before):
    rows = replay.archive_rows("""
        SELECT o.passenger_price AS fare, o.trip_duration_s + b.pickup_s AS seconds
        FROM drivee_data.bids b JOIN drivee_data.orders o USING (order_id)
        WHERE b.driver_id = %s AND b.bid_ts < %s AND b.pickup_s >= 0
          AND o.created_ts <= b.bid_ts AND o.trip_duration_s > 0
        ORDER BY b.bid_ts DESC, b.order_id LIMIT 30
    """, [driver_id, before])
    return round(min(1000, max(THRESHOLD, median(r["fare"] * 3600 / r["seconds"] for r in rows)))) if len(rows) >= 5 else THRESHOLD


def historical_zone_waits(before):
    cutoff = before.replace(minute=before.minute // 15 * 15, second=0, microsecond=0)
    rows = replay.archive_rows("""
        SELECT zone, sum(orders) AS volume FROM drivee_data.zone_demand
        WHERE slot_start >= %s AND slot_start < %s
        GROUP BY zone HAVING count(DISTINCT slot_start) = 4 AND sum(orders) >= 3
    """, [cutoff - timedelta(hours=1), cutoff])
    return {row["zone"]: 3600 / row["volume"] for row in rows}


def compare_window(shift_id, *, selected=None, known=None, expert=None):
    metadata = replay.archive_shift(shift_id)
    start = replay.instant(metadata["start"])
    end = replay.instant(metadata["end"])
    shift_seconds = (end - start).total_seconds()
    start_hour = start.hour
    crosses_midnight = start.date() != end.date()
    if selected and crosses_midnight:
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        if midnight - start >= timedelta(minutes=5) and end - midnight >= timedelta(minutes=5):
            start = midnight - timedelta(minutes=5)
    stop = min(end, start + timedelta(minutes=10))
    duration = (stop - start).total_seconds()
    timeline = replay.archive_slice(shift_id, start.isoformat(), stop.isoformat())
    _, windows_orders, _, frame_times, notices = timeline
    ids_in_window = set(windows_orders)
    if known is not None and ids_in_window & known:
        return None, ids_in_window
    custom_floor = historical_threshold(selected["driver_id"], start) if selected else THRESHOLD
    waits = historical_zone_waits(start) if selected else {}
    trip_seconds = {
        str(row["order_id"]): row["trip_duration_s"]
        for row in replay.archive_rows(
            "SELECT order_id, trip_duration_s FROM drivee_data.orders WHERE order_id = ANY(%s)",
            [[int(key) for key in windows_orders]],
        )
    }
    notification_changes = (edge for sent, *_ in notices for edge in (sent, sent + replay.NOTIFICATION_LIFETIME))
    change_times = sorted({0, *frame_times, *notification_changes})
    state = initial_state()
    state["replay"] = {"shift_id": shift_id, "started_at": 10000, "snapshot_feed": True}
    names = ("fare", "pickup", "rounded", "exact", "margin_10pct", "historical_floor", "destination_wait")
    selections = {name: Counter() for name in names}
    chosen_ids = {name: set() for name in names}
    chosen_rates = {name: [] for name in names}
    chosen_pickups = {name: [] for name in names}
    chosen_totals = {name: [] for name in names}
    events = {name: set() for name in names}
    appearance = Counter()
    previous = set()
    comparisons = Counter()
    sensitivity = {"threshold": Counter(), "speed_changes": Counter(), "speed_selected": Counter()}
    adjustments = []
    blind_written = 0
    blind_seen = set()
    with patch.object(replay, "csv_timeline", return_value=timeline):
        for at in change_times:
            if not 0 <= at < duration:
                continue
            replay.refresh(state, nextafter(10000 + at, inf))
            orders, mode = state["orders"], state["earnings"]
            ids = scoring.available_order_ids(state)
            for key in set(ids) - previous:
                appearance[key] += 1
                comparisons["appearances"] += 1
            previous = set(ids)
            eligible = [key for key in ids if max(orders[key]["fare"], mode.get("min_fare") or 0) <= orders[key]["counter_limit"]
                        and scoring.matches_pickup(mode, orders[key])
                        and work_area.matches(mode, orders[key], work_area.DRIVER_START)]
            current = scoring.ranked_offers(ids, orders, mode, work_area.DRIVER_START)
            candidates = {key: exact_hourly(orders[key], trip_seconds[key], 333) for key in eligible}
            total_seconds = {key: trip_seconds[key] + 60 * orders[key]["pickup_m"] / 333 for key in eligible}
            ordered = sorted(candidates, key=candidates.get, reverse=True)
            actual = current[0][0] if current else None
            best = ordered[0] if ordered and candidates[ordered[0]] >= THRESHOLD else None
            margin = best
            if best and len(ordered) > 1 and candidates[best] < 1.10 * candidates[ordered[1]]:
                margin = None
            winners = {
                "fare": max(eligible, key=lambda key: orders[key]["fare"], default=None),
                "pickup": min(eligible, key=lambda key: orders[key]["pickup_m"], default=None),
                "rounded": actual,
                "exact": best,
                "margin_10pct": margin,
                "historical_floor": ordered[0] if ordered and candidates[ordered[0]] >= custom_floor else None,
            }
            profitable = [key for key in ordered if candidates[key] >= THRESHOLD]
            if profitable and all(str(orders[key]["dropoff_area"]) in waits for key in profitable):
                comparisons["destination_covered"] += 1
                winners["destination_wait"] = max(profitable, key=lambda key: orders[key]["fare"] * 3600 / (
                    trip_seconds[key] + orders[key]["pickup_m"] * 60 / 333 + waits[str(orders[key]["dropoff_area"])]))
            else:
                winners["destination_wait"] = best
            for threshold in THRESHOLDS:
                sensitivity["threshold"][threshold] += bool(ordered and candidates[ordered[0]] >= threshold)
            for speed in SPEEDS_KMH:
                rates = {key: exact_hourly(orders[key], trip_seconds[key], speed * 1000 / 60) for key in eligible}
                leader = max(rates, key=rates.get, default=None)
                selected_speed = leader if leader and rates[leader] >= THRESHOLD else None
                sensitivity["speed_changes"][speed] += selected_speed != best
                sensitivity["speed_selected"][speed] += selected_speed is not None
            comparisons["instants"] += 1
            comparisons["nonempty"] += bool(eligible)
            comparisons["multiple_candidates"] += len(eligible) > 1
            comparisons["rounded_vs_exact"] += actual != best
            comparisons["rounded_abstained_exact_selected"] += actual is None and best is not None
            comparisons["both_selected_different"] += actual is not None and best is not None and actual != best
            comparisons["cap_1200_rejected"] += sum(orders[key]["pickup_m"] > 1200 for key in eligible)
            comparisons["short_trip_under_180s"] += sum(trip_seconds[key] < 180 for key in eligible)
            comparisons["long_trip_over_900s"] += sum(trip_seconds[key] > 900 for key in eligible)
            for key, rate in candidates.items():
                order = orders[key]
                rounded = order["fare"] * 60 / (order["pickup_minutes"] + order["trip_minutes"])
                adjustments.append(rate - rounded)
            for name, winner in winners.items():
                selections[name]["selected"] += winner is not None
                selections[name]["under_exact_600"] += winner is not None and candidates[winner] < THRESHOLD
                selections[name]["different_from_exact"] += winner != best
                if winner is not None:
                    choice = orders[winner]
                    selections[name]["dominated_choices"] += any(
                        orders[other]["fare"] >= choice["fare"] and orders[other]["pickup_m"] <= choice["pickup_m"]
                        and total_seconds[other] <= total_seconds[winner]
                        and (orders[other]["fare"] > choice["fare"] or orders[other]["pickup_m"] < choice["pickup_m"]
                             or total_seconds[other] < total_seconds[winner])
                        for other in eligible if other != winner
                    )
                    token = (winner, appearance[winner])
                    selections[name]["repeated_appearance_choices"] += token in events[name]
                    events[name].add(token)
                    chosen_ids[name].add(winner)
                    chosen_rates[name].append(candidates[winner])
                    pickup = orders[winner]["pickup_m"] * 60 / 333
                    chosen_pickups[name].append(pickup)
                    chosen_totals[name].append(total_seconds[winner])
            if (expert is not None and eligible and blind_written < 2 and blind_seen.isdisjoint(eligible)
                    and (len(eligible) > 1 or at >= duration / 2)):
                blind_written += 1
                blind_seen.update(eligible)
                case = f"{expert[1]}-{blind_written}"
                for position, key in enumerate(eligible, 1):
                    order = orders[key]
                    expert[0].writerow((case, position, order["fare"], order["pickup_m"], trip_seconds[key],
                                        int(key in state["feed_ids"]), int(key in state["notification_ids"]),
                                        "", ""))
    for name in names:
        selections[name]["unique_orders"] = len(chosen_ids[name])
        selections[name]["distinct_appearances"] = len(events[name])
        selections[name]["appearances_per_minute"] = round(len(events[name]) * 60 / duration, 3)
        for field, values in (("hourly_p50", chosen_rates), ("pickup_s_p50", chosen_pickups), ("total_s_p50", chosen_totals)):
            selections[name][field] = round(median(values[name]), 2) if values[name] else None
    if selected:
        rows = replay.archive_rows("""
            SELECT DISTINCT order_id FROM drivee_data.bids
            WHERE shift_id = %s AND bid_ts >= %s AND bid_ts < %s AND done_ts IS NOT NULL
        """, [shift_id, start, stop])
        realized = {str(row["order_id"]) for row in rows}
        for name in names:
            selections[name]["retrospective_completed_overlap"] = len(realized & chosen_ids[name])
    return {"shift": shift_id, "start": start.isoformat(), "end": stop.isoformat(), "seconds": duration,
            "shift_seconds": shift_seconds, "shift_start_hour": start_hour, "shift_crosses_midnight": crosses_midnight,
            "observations": dict(comparisons), "policies": selections, "sensitivity": sensitivity,
            "historical_floor": custom_floor, "notification_count": len(notices),
            "candidate_observations": len(adjustments),
            "median_rounding_delta_rub_per_hour": round(median(adjustments), 2) if adjustments else None}, ids_in_window


if __name__ == "__main__":
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")
        cohorts = {"control": [compare_window(key)[0] for key in SHIFTS], "1": [], "2": [], "3": []}
        used_drivers = set()
        known = set()
        skipped = Counter()
        with open("/tmp/driveassist-stage04-blind.csv", "w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(("case", "candidate", "fare", "pickup_m", "trip_duration_s", "feed", "notice", "useful", "reason"))
            for item in sample_pool():
                split = str(item["split"])
                if len(cohorts[split]) == 8 or item["driver_id"] in used_drivers:
                    continue
                case = f"{split}-{len(cohorts[split])+1}"
                result, ids = compare_window(item["shift_id"], selected=item, known=known, expert=(writer, case))
                if result is None:
                    skipped[split] += 1
                    continue
                result["driver_cohort_index"] = len(used_drivers) + 1
                cohorts[split].append(result)
                known.update(ids)
                used_drivers.add(item["driver_id"])
        print(json.dumps({"reference": "exact_seconds_at_333m_per_minute", "seed": SEED,
                          "skipped_order_overlap": skipped, "cohorts": cohorts}, indent=2))
