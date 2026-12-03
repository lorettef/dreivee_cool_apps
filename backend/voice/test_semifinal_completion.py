from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase

from .demo_intent import local_intent, spoken_bid_amount
from .demo_ride import initial_state
from .replay import csv_timeline
from .test_replay import write_replay_files


class SemifinalCompletionTests(SimpleTestCase):
    def test_spoken_amount_requires_bid_context(self):
        examples = {
            "Пятьсот рублей": 500, "Пятьсот пятьдесят": 550,
            "Тысяча двести рублей": 1200, "Две тысячи": 2000,
            "Пятьсот… нет, шестьсот": 600, "Не пятьсот, а семьсот": 700,
            "Предложи 500 рублей": 500,
            "Не ставь пятьсот": None, "Пятьсот шестьсот": None,
            "Подача 500 метров, дорога 7 минут, заработок 700 рублей": None,
            "Пятьсот или шестьсот": None, "Предложи пятьсот… нет": None,
        }
        state = {**initial_state(), "spoken_order": "101"}
        for text, amount in examples.items():
            with self.subTest(text=text):
                self.assertEqual(spoken_bid_amount(text, awaiting_bid=True), amount)
                command = local_intent(text, state)
                self.assertEqual(command["value"] if command and command["action"] == "bid" else None, amount)
        self.assertIsNone(spoken_bid_amount("Пятьсот рублей"))
        self.assertIsNone(spoken_bid_amount("Пятьсот… нет, шестьсот"))

    def test_archive_uses_exact_windows_and_never_opens_past_end(self):
        state = dict(shift_id=42, archive=True, full_archive=True,
                     start="2025-12-01 23:55:00", end="2025-12-02 00:25:00")
        with patch("voice.replay.archive_slice") as load:
            for elapsed, start, end in [
                (599.5, "2025-12-01 23:55:00", "2025-12-02 00:05:00"),
                (600, "2025-12-02 00:05:00", "2025-12-02 00:15:00"),
                (1800, "2025-12-02 00:15:00", "2025-12-02 00:25:00"),
            ]:
                csv_timeline(state, elapsed)
                load.assert_called_with(42, start, end, state["start"])


class FinalStreamTests(TestCase):
    def test_completed_order_reappears_in_recording_but_cannot_be_accepted_twice(self):
        with TemporaryDirectory() as folder, patch("voice.demo_api.time.time", return_value=10000) as clock:
            write_replay_files(folder)

            def open_shift():
                return self.client.post("/api/demo/replay/final/", {
                    "defer_start": "false", **{file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                                            for file in Path(folder).glob("*.csv")},
                }).json()["session"]

            control, driven = open_shift(), open_shift()

            def read(session):
                return self.client.get(f"/api/demo/replay/{session}/").json()["state"]

            def command(action):
                response = self.client.post("/api/demo/command/", {
                    "session": driven, "revision": read(driven)["revision"], "request_id": str(uuid4()),
                    "action": action, "order": "101",
                }, content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content)
                return response.json()["state"]

            self.assertEqual(command("accept")["earnings"]["offer"]["order"], "101")
            clock.return_value += 3
            self.assertEqual(command("earnings_step")["stage"], "pickup")
            self.assertEqual(command("arrive")["stage"], "waiting")
            self.assertEqual(command("start")["stage"], "trip")
            self.assertEqual(command("finish")["stage"], "completed")
            self.assertEqual(command("skip_rating")["stage"], "offer")
            clock.return_value = 10023
            source = read(control)["recorded_sources"]
            self.assertEqual(read(driven)["recorded_sources"], source)
            self.assertIn("101", [order["order_id"] for order in source["frame"]["orders"]])
            self.assertNotIn("101", read(driven)["visible"])
            self.assertIsNone(command("accept")["earnings"]["offer"])
            clock.return_value = 10031
            self.assertEqual(read(control)["recorded_sources"]["notifications"], [])
            self.assertEqual(read(driven)["recorded_sources"], read(control)["recorded_sources"])
