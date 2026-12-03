from datetime import datetime
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase

from .demo_api import run_demo
from .demo_intent import local_intent
from .demo_ride import initial_state
from .shift_summary import archived_idle


class ShiftSummaryTests(TestCase):
    def test_break_reminder_threshold_snooze_and_resume_survive_reopening(self):
        session = uuid4()
        feed = f"/api/demo/feed/{session}/"
        with patch("voice.demo_api.time.time", return_value=10000) as clock:
            def snapshot():
                return self.client.put(feed).json()["state"]

            def command(action):
                return self.client.post("/api/demo/command/", {
                    "session": session, "revision": snapshot()["revision"], "request_id": str(uuid4()), "action": action,
                }, content_type="application/json").json()["state"]

            self.assertFalse(snapshot()["break_due"])
            clock.return_value += 7199
            self.assertFalse(snapshot()["break_due"])
            clock.return_value += 1
            self.assertTrue(snapshot()["break_due"])
            self.assertFalse(command("break_later")["break_due"])
            clock.return_value += 1799
            self.assertFalse(snapshot()["break_due"])
            clock.return_value += 1
            self.assertTrue(snapshot()["break_due"])
            self.assertEqual(command("shift_pause")["work_state"], "paused")
            clock.return_value += 8000
            self.assertFalse(snapshot()["break_due"])
            self.assertFalse(command("smart_enable")["break_due"])
            clock.return_value += 7200
            self.assertTrue(snapshot()["break_due"])

    def test_fatigue_report_during_pickup_preserves_the_order(self):
        session = uuid4()
        state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]
        for action in ("accept", "earnings_step"):
            state = run_demo(dict(session=session, revision=state["revision"], request_id=uuid4()),
                             {"action": action, "order": "market"})["state"]
        result = run_demo(dict(session=session, revision=state["revision"], request_id=uuid4()), transcript="Я устал")
        self.assertEqual(result["answer"], "Лучше остановиться в безопасном месте и сделать перерыв.")
        self.assertEqual(result["state"]["stage"], "pickup")
        self.assertFalse(result["state"]["break_due"])
        self.assertNotIn("work_state", result["state"])

    def test_sleepiness_in_chat_replies_without_an_immediate_reminder(self):
        self.assertIsNone(local_intent("чото спать", initial_state()))
        for phrase in ("чо то хочу спать", "Меня клонит в сон"):
            with self.subTest(phrase=phrase):
                session = uuid4()
                state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]
                result = run_demo(dict(session=session, revision=state["revision"], request_id=uuid4()),
                                  transcript=phrase)
                self.assertEqual(result["answer"], "Лучше остановиться в безопасном месте и сделать перерыв.")
                self.assertFalse(result["state"]["break_due"])
                self.assertFalse(result["state"].get("work_state"))

    def test_transcription_variant_still_requests_the_summary(self):
        for phrase in ("Отведи итоги смены.", "Подведя итоги смены"):
            with self.subTest(phrase=phrase):
                self.assertEqual(local_intent(phrase, {"stage": "offer"}), {"action": "shift_summary"})

    def test_demo_summary_counts_completed_trips_and_only_time_without_an_active_order(self):
        session = uuid4()
        revision = 0

        def turn(*, action=None, phrase=None, **fields):
            nonlocal revision
            context = dict(session=session, request_id=uuid4(), revision=revision)
            reply = run_demo(context, dict(action=action, **fields) if action else None, phrase)
            revision = reply["state"]["revision"]
            return reply

        with patch("voice.demo_api.time.time", return_value=10000) as clock:
            self.client.put(f"/api/demo/feed/{session}/")
            clock.return_value = 10060
            turn(action="accept", order="market")
            turn(action="earnings_step")
            clock.return_value = 10120
            turn(action="arrive", order="market")
            turn(action="start", order="market")
            clock.return_value = 10240
            turn(action="finish", order="market")
            clock.return_value = 10300
            result = turn(phrase="Подведи итоги смены")
            self.assertIn("500 рублей, 1 поездка", result["answer"])
            self.assertIn("Без активного заказа в демо — 2 минуты", result["answer"])
            self.assertIn("Сравнивай заказы", result["answer"])
            self.assertFalse(result["state"]["earnings"]["enabled"])
            self.assertEqual(result["state"]["stage"], "completed")

    def test_archive_summary_uses_whole_shift_totals_without_starting_earnings_mode(self):
        metadata = {"shift_id": 70736, "driver_id": 1126, "start": "2025-12-01 07:00:00",
                    "end": "2025-12-01 08:00:00", "rides": 2, "earnings": 1000}
        with (patch("voice.replay.archive_shift", return_value=metadata),
              patch("voice.shift_summary.archived_idle", return_value=1800)):
            opened = self.client.post("/api/demo/replay/").json()
            response = self.client.post("/api/voice/answer/", {
                "transcript": "Подведи итоги архивной смены",
                "demo": {"session": opened["session"], "request_id": str(uuid4()),
                         "revision": opened["state"]["revision"]},
            }, content_type="application/json", REMOTE_ADDR="198.18.88.10").json()
        self.assertIn("1000 рублей, 2 поездки", response["answer"])
        self.assertIn("примерно 30 минут, включая возможные перерывы", response["answer"])
        self.assertIn("проверь спрос в соседнем районе", response["answer"])
        self.assertFalse(response["state"]["earnings"]["configuring"])

    def test_archive_estimate_merges_overlaps_and_requires_complete_history(self):
        def stamp(minute):
            return datetime(2025, 12, 1, 7, minute)

        metadata = {"shift_id": 70736, "driver_id": 1126, "start": "2025-12-01 07:00:00",
                    "end": "2025-12-01 08:00:00", "rides": 2}
        rows = [
            {"order_id": 1, "accept_ts": stamp(5), "done_ts": stamp(20), "cancel_ts": None},
            {"order_id": 2, "accept_ts": stamp(15), "done_ts": stamp(25), "cancel_ts": None},
            {"order_id": 3, "accept_ts": stamp(28), "done_ts": None, "cancel_ts": stamp(32)},
        ]
        with patch("voice.replay.archive_rows", return_value=rows):
            self.assertEqual(archived_idle(metadata), 36 * 60)
            self.assertIsNone(archived_idle({**metadata, "rides": 3}))

    def test_busy_pause_resume_and_finish_are_separate_from_auto_offer_consent(self):
        session = uuid4()
        revision = 0

        def turn(*, action=None, phrase=None):
            nonlocal revision
            context = dict(session=session, request_id=uuid4(), revision=revision)
            result = run_demo(context, {"action": action} if action else None, phrase)
            revision = result["state"]["revision"]
            return result

        with patch("voice.demo_api.time.time", return_value=10000) as clock:
            self.client.put(f"/api/demo/feed/{session}/")
            self.assertTrue(turn(action="smart_enable")["smart_enabled"])
            self.assertFalse(turn(phrase="Включи автоотклик")["state"]["earnings"]["enabled"])
            self.assertTrue(turn(phrase="От 500")["state"]["earnings"]["enabled"])
            clock.return_value = 10060
            busy = turn(action="smart_disable")
            self.assertFalse(busy["smart_enabled"])
            self.assertTrue(busy["state"]["earnings"]["enabled"])
            paused = turn(phrase="Пауза в смене")
            self.assertEqual(paused["state"]["work_state"], "paused")
            self.assertTrue(paused["state"]["earnings"]["enabled"])
            clock.return_value = 10360
            self.assertIsNone(turn(action="earnings_step")["state"]["earnings"]["offer"])
            resumed = turn(action="smart_enable")
            self.assertTrue(resumed["smart_enabled"])
            self.assertNotIn("work_state", resumed["state"])
            self.assertEqual(resumed["state"]["earnings"]["min_fare"], 500)
            clock.return_value = 10420
            ended = turn(phrase="Заканчиваем смену")
            self.assertEqual(ended["state"]["work_state"], "ended")
            self.assertFalse(ended["state"]["earnings"]["enabled"])
            self.assertIn("Без активного заказа в демо — 2 минуты", ended["answer"])
            self.assertFalse(turn(action="smart_enable")["smart_enabled"])

    def test_shift_cannot_end_with_a_pending_offer_or_during_a_trip(self):
        session = uuid4()
        revision = 0

        def turn(command=None, phrase=None):
            nonlocal revision
            context = dict(session=session, request_id=uuid4(), revision=revision)
            result = run_demo(context, command, phrase)
            revision = result["state"]["revision"]
            return result

        self.client.put(f"/api/demo/feed/{session}/")
        turn({"action": "accept", "order": "market"})
        self.assertEqual(turn(phrase="Закончить смену")["answer"], "Сначала заверши активный заказ.")
        turn({"action": "earnings_step"})
        blocked = turn(phrase="Закончить смену")
        self.assertEqual(blocked["answer"], "Сначала заверши активный заказ.")
        self.assertEqual(blocked["state"]["stage"], "pickup")
