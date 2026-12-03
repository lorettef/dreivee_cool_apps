import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from unittest.mock import Mock, patch
from uuid import uuid4

from django.test import SimpleTestCase

from . import harness, history, replay, work_area
from .archive_cache import archive_window_cache
from .demo_ride import initial_state, recommendation_options


class ArchiveOptimizationTests(SimpleTestCase):
    def test_notice_window_carries_only_live_notices_across_midnight(self):
        begin = datetime(2025, 12, 2, 0, 0)
        end = begin + timedelta(minutes=10)
        sent = [
            dict(shift_id=shift_id, sent_ts=begin + timedelta(seconds=offset), order_id=key, pickup_m=100, price=500)
            for shift_id, offset, key in [(17, -16, 1), (17, -15, 2), (17, -14, 3), (17, 0, 4), (19, -14, 5), (17, -14, 6)]
        ]

        def rows(query, params):
            if "smart_notifications" in query:
                self.assertIn("sent_ts > %s", query)
                self.assertEqual(params, [17, begin - timedelta(seconds=15), end])
                return [item for item in sent if item["shift_id"] == params[0] and params[1] < item["sent_ts"] < params[2]]
            self.assertEqual(params, [[3, 4, 6]])
            return [dict(order_id=key, created_ts=begin - timedelta(minutes=2), from_zone="1", to_zone="2",
                         passenger_price=500, recommended_price=600, trip_duration_s=180) for key in (3, 4)]

        with patch.object(replay, "replay_frames", return_value=[]), patch.object(replay, "archive_rows", side_effect=rows):
            timeline = replay.archive_slice.__wrapped__(17, begin.isoformat(), end.isoformat())
        self.assertIn((-14, "3", 100, 500), timeline[4])
        state = initial_state()
        state["replay"] = dict(shift_id=17, started_at=10000, start=begin.isoformat(), end=end.isoformat(), archive=True)
        with patch.object(replay, "csv_timeline", return_value=timeline):
            replay.refresh(state, 10000)
            self.assertCountEqual(state["notification_ids"], ["3", "4"])
            self.assertEqual(state["orders"]["3"]["notification_expires_at_ms"], 10001000)
            replay.refresh(state, 10001)
            self.assertEqual(state["notification_ids"], ["4"])

    def test_reader_retries_with_backoff_and_closes_failed_reader(self):
        reader, restored = Mock(pa=None), Mock(pa=None)
        with (patch.multiple(history, _reader=None, _reader_failed=None, _reader_retry_at=0,
                             _reader_retry_delay=0, _closed=False),
              patch.object(history, "monotonic", return_value=100) as clock,
              patch.object(history, "_open_reader", side_effect=[FileNotFoundError(), sqlite3.DatabaseError(),
                                                               reader, restored]) as opening):
            self.assertEqual(history._run_reader(bool)["reason"], "FileNotFoundError")
            for _ in range(10):
                self.assertEqual(history._run_reader(bool)["reason"], "FileNotFoundError")
            self.assertEqual(opening.call_count, 1)
            clock.return_value = 101
            self.assertEqual(history._run_reader(bool)["reason"], "DatabaseError")
            clock.return_value = 102
            self.assertEqual(history._run_reader(bool)["reason"], "DatabaseError")
            clock.return_value = 103
            self.assertTrue(history._run_reader(bool))
            lost = Mock(side_effect=PermissionError())
            self.assertEqual(history._run_reader(lost)["reason"], "PermissionError")
            reader.close.assert_called_once()
            clock.return_value = 104
            self.assertTrue(history._run_reader(bool))
            self.assertEqual(opening.call_count, 4)

    def test_simultaneous_requests_join_one_load(self):
        release = Event()
        started = Event()
        value = {"frames": []}

        @archive_window_cache(4, 4096)
        def load(*_):
            started.set()
            if not release.wait(5):
                raise TimeoutError
            return value

        with ThreadPoolExecutor(max_workers=3) as executor:
            requests = [executor.submit(load, 1, "start", "end")]
            try:
                self.assertTrue(started.wait(5))
                requests.extend(executor.submit(load, 1, "start", "end") for _ in range(2))
                limit = time.monotonic() + 5
                while load.cache_info().joined < 2 and time.monotonic() < limit:
                    time.sleep(0.005)
                self.assertEqual(load.cache_info().joined, 2)
            finally:
                release.set()
            self.assertTrue(all(request.result() is value for request in requests))
        self.assertEqual(load.cache_info().misses, 1)

    def test_queue_reuses_one_reopened_reader_after_missing_mount(self):
        reader = Mock(pa=None)
        with (patch.multiple(history, _reader=None, _reader_failed=None, _reader_retry_at=0,
                             _reader_retry_delay=0, _closed=False),
              patch.object(history, "monotonic", return_value=100) as clock,
              patch.object(history, "_open_reader", side_effect=[FileNotFoundError(), reader]) as opening):
            self.assertFalse(history._with_reader(bool)["available"])
            clock.return_value = 101
            with ThreadPoolExecutor(max_workers=3) as executor:
                self.assertEqual(list(executor.map(lambda _: history._with_reader(bool), range(3))),
                                 [True, True, True])
            self.assertEqual(opening.call_count, 2)

    def test_cache_bounds_and_failure_do_not_poison_other_windows(self):
        @archive_window_cache(2, 850)
        def load(shift_id, start, end):
            if shift_id == -1:
                raise FileNotFoundError
            return (shift_id, start, end, "x" * (2000 if shift_id == 9 else 100))

        for key in ((1, "a", "b"), (1, "a", "c"), (2, "a", "b"), (9, "a", "b")):
            self.assertEqual(load(*key)[:3], key)
            self.assertLessEqual(load.cache_info().bytes, 850)
        self.assertLessEqual(load.cache_info().currsize, 2)
        for _ in range(2):
            with self.assertRaises(FileNotFoundError):
                load(-1, "a", "b")
        self.assertEqual(load.cache_info().misses, 6)

    def test_tied_frames_keep_last_physical_fares_and_sessions_are_isolated(self):
        stamp = "2025-12-01 09:00:00"
        timeline = ({"start": stamp, "end": "2025-12-01 09:10:00"},
                    {"1": (0, dict(id="1", fare=500, suggested_fare=600, counter_limit=620, trip_minutes=3))},
                    [(0, [("1", 500)]), (0, [("1", 100)])], [0, 0], [])
        first, second = initial_state(), initial_state()
        for state in (first, second):
            state["replay"] = dict(shift_id=1, started_at=10000, snapshot_feed=True)
        with patch.object(replay, "csv_timeline", return_value=timeline):
            replay.refresh(first, 10000)
            first["orders"]["1"]["pickup_m"] = 999
            replay.refresh(second, 10000)
        self.assertEqual(second["orders"]["1"]["pickup_m"], 100)

    def test_replay_geo_and_income_never_infer_district_or_future_income(self):
        for shift in (1, -1):
            state = initial_state()
            state["replay"] = {"shift_id": shift, "earnings": 9000}
            state["earnings"]["work_area"] = "Сайсары"
            for _ in range(2):
                self.assertEqual(recommendation_options(state, {}, work_area.DRIVER_START, False, None),
                                 ({}, work_area.REPLAY_AREA_WARNING))
                self.assertEqual(state["earnings"]["work_area"], "Сайсары")
            state["completed_fares"] = {}
            self.assertEqual(harness.shift_context(state)["fragment_income_rub"], 0)
            self.assertNotIn("archived_shift_income_rub", harness.shift_context(state))
            state["completed_fares"][str(uuid4())] = 550
            self.assertEqual(harness.shift_context(state)["fragment_income_rub"], 550)
