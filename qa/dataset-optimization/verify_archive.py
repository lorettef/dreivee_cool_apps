"""Verify carry-in notices, bounded windows and reader recovery against local QA data."""
import json
import os
import time
import urllib.request
from collections import defaultdict
from datetime import timedelta
from http.cookiejar import CookieJar
from unittest.mock import patch
from uuid import uuid4

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from django.db import connection, transaction
from voice import history, replay
from voice.demo_ride import initial_state


def verify_carry_in():
    expected = defaultdict(set)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")
        cursor.execute("""
            SELECT s.shift_id, s.shift_start, n.sent_ts, n.order_id
            FROM drivee_data.smart_notifications n
            JOIN drivee_data.shifts s USING (shift_id)
            JOIN drivee_data.orders o USING (order_id)
            WHERE n.sent_ts < s.shift_start AND n.sent_ts + %s > s.shift_start
              AND o.created_ts <= s.shift_start AND n.driver_id = s.driver_id
        """, [timedelta(seconds=replay.NOTIFICATION_LIFETIME)])
        starts = {}
        for key, start, sent, order in cursor:
            starts[key] = start
            expected[key].add(((sent - start).total_seconds(), str(order)))

        missing = extra = found = 0
        # This verifies the actual archive SQL/normalization without decoding 1,142 feed windows.
        with patch.object(replay, "replay_frames", return_value=[]):
            for shift, candidates in expected.items():
                start = starts[shift]
                timeline = replay.archive_slice.__wrapped__(
                    shift, start.isoformat(), (start + timedelta(minutes=10)).isoformat())
                actual = {(offset, order) for offset, order, *_ in timeline[4] if offset < 0 and order in timeline[1]}
                found += len(actual & candidates)
                missing += len(candidates - actual)
                extra += len(actual - candidates)
    assert missing == extra == 0
    return {"shifts": len(expected), "expected": sum(map(len, expected.values())), "selected": found,
            "missing": missing, "unexpected": extra}


def check_api():
    base = "http://127.0.0.1:8000"
    session = str(uuid4())

    browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def request(method, path, body=None):
        req = urllib.request.Request(base + path, method=method, headers={"Content-Type": "application/json"},
                                     data=json.dumps(body).encode() if body is not None else None)
        with browser.open(req, timeout=10) as response:
            return response.status, json.load(response)["state"]

    ready, _ = request("POST", "/api/demo/replay/",
                       {"shift_id": 379, "session": session, "manual_feed": False, "defer_start": True})
    started, state = request("PATCH", f"/api/demo/replay/{session}/")
    notices = state["notification_ids"]
    assert ready == 201 and started == 200 and notices
    return {"shift": 379, "ready": ready, "started": started, "active_notices": len(notices),
            "remaining_ms": sorted(round(state["orders"][key]["notification_expires_at_ms"] -
                                         state["replay"]["started_at"] * 1000) for key in notices)}


def recovery():
    data_dir = os.environ["DRIVEE_DATA_DIR"]
    os.environ["DRIVEE_DATA_DIR"] = "/__driveassist_test_missing__"

    def read(_):
        return {"available": True}

    first = history._with_reader(read)
    os.environ["DRIVEE_DATA_DIR"] = data_dir
    throttled = history._with_reader(read)
    time.sleep(1.05)
    restored = history._with_reader(read)
    assert not first["available"] and not throttled["available"] and restored["available"]
    return {"first": first, "during_backoff": throttled, "after_backoff": restored}


def boundaries():
    outcomes = []
    for shift_id in (61871, 19921, 63357):
        info = replay.archive_shift(shift_id)
        begin = replay.instant(info["start"])
        boundary = begin + timedelta(minutes=10)
        next_end = boundary + timedelta(minutes=10)
        previous = replay.archive_slice(shift_id, begin.isoformat(), boundary.isoformat())
        following = replay.archive_slice(shift_id, boundary.isoformat(), next_end.isoformat())
        carry = [(previous[2][-1][0] - 600, previous[2][-1][1])] if previous[2] else []
        frames = carry + following[2]
        orders = {**{key: (offset - 600, item) for key, (offset, item) in previous[1].items()}, **following[1]}
        prototype = ({**following[0], "frame_zones": (
            previous[0]["frame_zones"][-1:] if carry else []) + following[0]["frame_zones"]},
                     orders, frames, [offset for offset, _ in frames], following[4])
        state = initial_state()
        state["replay"] = {"shift_id": shift_id, "started_at": 10000, "snapshot_feed": True}
        with patch.object(replay, "csv_timeline", return_value=prototype):
            replay.refresh(state, 10000)
        expected = [key for key, _ in next((items for offset, items in reversed(frames) if offset <= 0), ())
                    if key in orders and orders[key][0] <= 0]
        assert state["feed_ids"] == expected
        outcomes.append({"shift": shift_id, "previous_frames": len(previous[2]), "following_frames": len(following[2]),
                         "prior_frame_retained_by_prototype": bool(carry), "actual_feed_at_boundary": len(expected),
                         "next_frame_offset_s": following[3][0] if following[3] else None,
                         "carry_notices": sum(offset < 0 for offset, *_ in following[4])})
    return outcomes


result = {"carry_in": verify_carry_in(), "real_api": check_api(), "reader_recovery": recovery(), "window_prototype": boundaries()}
print(json.dumps(result, indent=2))
