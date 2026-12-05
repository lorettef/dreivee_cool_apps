from pathlib import Path
from datetime import datetime
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase
from django.core.files.uploadedfile import SimpleUploadedFile


DISTANCES = ("zone_a,zone_b,distance_km\n" + "".join(
    f"{a},{b},{abs(a - b)}\n" for a in range(1, 58) for b in range(1, 58)
)).encode()


class FinalReplayClient:
    def __init__(self, client):
        self.client = client

    def __getattr__(self, name):
        return getattr(self.client, name)

    def post(self, url, data=None, **options):
        if url.split("?")[0] == "/api/demo/replay/final/" and data:
            data = {"defer_start": "false", **data}
        return self.client.post(url, data, **options)


def write_replay_files(folder):
    root = Path(folder)
    (root / "zone_distances.csv").write_bytes(DISTANCES)
    sources = {
        "sample.json": '{"shift_id":70736,"start":"2025-12-01 07:00:00","end":"2025-12-01 07:10:00"}',
        "orders.csv": (
            "order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"
            "101,2025-12-01 06:59:00,20,29,450,450,300\n"
            "102,2025-12-01 06:59:30,21,28,550,600,300\n"
            "103,2025-12-01 07:01:00,22,26,500,500,300\n"
        ),
        "feed_snapshots.csv": (
            "ts,order_ids,pickup_m\n"
            "2025-12-01 07:00:00,101,500\n"
            "2025-12-01 07:00:05,101,450\n"
            "2025-12-01 07:00:22,,\n"
            "2025-12-01 07:00:23,101,500\n"
            "2025-12-01 07:01:00,103,600\n"
            "2025-12-01 07:10:00,,\n"
        ),
        "smart_notifications.csv": (
            "sent_ts,order_id,pickup_m,price\n"
            "2025-12-01 07:00:00,102,100,525\n"
            "2025-12-01 07:00:16,101,500,450\n"
            "2025-12-01 07:00:16,102,100,525\n"
        ),
    }
    for filename, contents in sources.items():
        (root / filename).write_text(contents, encoding="utf-8")


class ReplayTests(TestCase):
    def setUp(self):
        self.client = FinalReplayClient(self.client)

    def test_competition_import_accepts_events_after_fifteen_minutes(self):
        for last_time, expected_end in (
            ("07:09:59", "07:10:14"), ("07:10:00", "07:10:15"),
            ("07:10:01", "07:10:16"), ("07:15:00", "07:15:15"),
            ("07:20:00", "07:20:15"),
        ):
            for last_source in ("feed_snapshots", "smart_notifications"):
                with self.subTest(last_time=last_time, last_source=last_source):
                    files = {
                        "zone_distances": "zone_a,zone_b,distance_km\n1,1,0\n",
                        "feed_snapshots": "ts,order_ids,pickup_m\n2025-12-01 07:00:00,101,300\n",
                        "smart_notifications": "sent_ts,order_id,pickup_m,price\n",
                        "orders": ("order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"
                                   "101,2025-12-01 06:59:59,1,1,500,,180\n"),
                    }
                    fields = "101,300" if last_source == "feed_snapshots" else "101,300,500"
                    files[last_source] += f"2025-12-01 {last_time},{fields}\n"
                    response = self.client.post("/api/demo/replay/final/", {
                        name: SimpleUploadedFile(name + ".csv", value.encode()) for name, value in files.items()
                    })
                    self.assertEqual(response.status_code, 201, response.content)
                    end = datetime.fromisoformat(response.json()["state"]["replay"]["end"])
                    self.assertEqual(end.strftime("%H:%M:%S"), expected_end)

    def test_imported_geography_is_session_local(self):
        def distance_rows(detour):
            return ("zone_a,zone_b,distance_km\n" + "".join(
                f"{a},{b},{detour if (a, b) == (1, 2) else abs(a - b)}\n"
                for a in range(1, 5) for b in range(1, 5)
            )).encode()

        with patch("voice.demo_api.time.time", return_value=10000), patch(
                "voice.replay.zone_distances", side_effect=AssertionError("archive matrix used")):
            for detour, expected in ((1, [3, 4]), (10, []), (1, [3, 4])):
                with self.subTest(detour=detour):
                    files = {
                        "zone_distances": distance_rows(detour),
                        "feed_snapshots": b"ts,order_ids,pickup_m,driver_zone\n2025-12-01 07:00:00,101,300,1\n",
                        "smart_notifications": b"sent_ts,order_id,pickup_m,price\n",
                        "orders": (b"order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"
                                   b"101,2025-12-01 06:59:59,2,3,500,,180\n"),
                    }
                    response = self.client.post("/api/demo/replay/final/", {
                        name: SimpleUploadedFile(name + ".csv", value) for name, value in files.items()
                    })
                    self.assertEqual(response.status_code, 201, response.content)
                    opened = response.json()
                    state = opened["state"]
                    self.assertEqual(state["orders"]["101"]["on_way_zones"], expected)
                    for zone, answer in ((4, "Ищу заказы по пути в зону 4."),
                                         (99, "Этой зоны нет в матрице текущей смены."),
                                         ("other", "В этой смене укажите номер зоны.")):
                        result = self.client.post("/api/voice/answer/", {
                            "demo": {"session": opened["session"], "revision": state["revision"],
                                     "request_id": str(uuid4())},
                            "transcript": f"Найди заказы по пути в зону {zone}",
                        }, content_type="application/json").json()
                        self.assertEqual(result["answer"], answer)
                        state = result["state"]
                        self.assertEqual(state["demand"]["district"], "Зона 4")

    def test_competition_sources_do_not_depend_on_commands_or_assistant_pause(self):
        with TemporaryDirectory() as folder, patch("voice.demo_api.time.time", return_value=10000) as clock:
            write_replay_files(folder)

            def open_shift():
                return self.client.post("/api/demo/replay/final/", {
                    file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                    for file in Path(folder).glob("*.csv")
                }).json()

            control, driven = open_shift(), open_shift()
            state = driven["state"]
            command = {"session": driven["session"], "revision": state["revision"], "request_id": str(uuid4())}
            response = self.client.post("/api/demo/command/", {**command, "action": "decline", "order": "101"},
                                        content_type="application/json").json()
            self.assertNotIn("101", response["state"]["visible"])
            self.assertEqual(response["state"]["recorded_sources"], control["state"]["recorded_sources"])
            filtered = self.client.post("/api/voice/answer/", {
                "transcript": "В область не беру", "demo": {
                    **command, "request_id": str(uuid4()), "revision": response["state"]["revision"],
                },
            }, content_type="application/json").json()
            self.assertTrue(filtered["state"]["earnings"]["city_only"])
            paused = self.client.post("/api/demo/command/", {
                **command, "request_id": str(uuid4()), "revision": filtered["state"]["revision"], "action": "shift_pause",
            }, content_type="application/json").json()
            self.assertEqual(paused["state"]["work_state"], "paused")
            clock.return_value = 10000.5
            snapshots = [self.client.get(f"/api/demo/replay/{run['session']}/").json()["state"] for run in (control, driven)]
            self.assertEqual(snapshots[0]["recorded_sources"], snapshots[1]["recorded_sources"])
            self.assertEqual(snapshots[1]["replay"]["started_at"], 10000)
            self.assertEqual(snapshots[1]["work_state"], "paused")
            clock.return_value = 10001
            resumed = self.client.post("/api/demo/command/", {
                **command, "request_id": str(uuid4()), "revision": paused["state"]["revision"], "action": "smart_enable",
            }, content_type="application/json").json()
            bid = self.client.post("/api/demo/command/", {
                **command, "request_id": str(uuid4()), "revision": resumed["state"]["revision"],
                "action": "bid", "order": "102", "value": 525,
            }, content_type="application/json").json()
            self.assertEqual(bid["state"]["earnings"]["offer"], {"order": "102", "price": 525})
            for offset in (1, 5, 16, 22, 23, 60, 599.999, 600):
                clock.return_value = 10000 + offset
                states = [self.client.get(f"/api/demo/replay/{run['session']}/").json()["state"] for run in (control, driven)]
                self.assertEqual(states[0]["recorded_sources"], states[1]["recorded_sources"])
                self.assertEqual(states[1]["replay_ended"], offset == 600)
            self.assertTrue(states[1]["earnings"]["city_only"])

    def test_import_duration_follows_telemetry_and_preserves_last_notification(self):
        with TemporaryDirectory() as folder, patch("voice.demo_api.time.time", return_value=10000) as clock:
            write_replay_files(folder)
            root = Path(folder)
            for finish, end, seconds in (("07:01:45", "07:01:45", 105), ("07:12:30", "07:12:45", 765)):
                with self.subTest(finish=finish):
                    clock.return_value = 10000
                    feed = root / "feed_snapshots.csv"
                    feed.write_text("ts,order_ids,pickup_m\n2025-12-01 07:00:00,101,500\n"
                                    f"2025-12-01 {finish},,\n", encoding="utf-8")
                    notices = root / "smart_notifications.csv"
                    notice = "2025-12-01 07:12:30,102,100,525\n" if seconds > 600 else ""
                    notices.write_text("sent_ts,order_id,pickup_m,price\n" + notice, encoding="utf-8")
                    response = self.client.post("/api/demo/replay/final/", {
                        file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                        for file in root.glob("*.csv")
                    })
                    self.assertEqual(response.status_code, 201, response.content)
                    state = response.json()
                    self.assertEqual(state["state"]["replay"]["end"], f"2025-12-01 {end}")
                    url = f"/api/demo/replay/{state['session']}/"
                    clock.return_value = 10000 + seconds - 0.001
                    snapshot = self.client.get(url).json()["state"]
                    self.assertFalse(snapshot["replay_ended"])
                    if notice:
                        self.assertIn("102", snapshot["notification_ids"])
                    clock.return_value = 10000 + seconds
                    self.assertTrue(self.client.get(url).json()["state"]["replay_ended"])

    def test_competition_can_restart_multiple_times_after_two_minutes(self):
        with TemporaryDirectory() as folder, patch("voice.demo_api.time.time", return_value=10000) as clock:
            write_replay_files(folder)
            run = self.client.post("/api/demo/replay/final/", {
                file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                for file in Path(folder).glob("*.csv")
            }).json()
            clock.return_value = 10120
            for _ in range(2):
                response = self.client.post("/api/demo/replay/final/", {
                    "source_session": run["session"], "session": str(uuid4()),
                })
                self.assertEqual(response.status_code, 201, response.content)
                run = response.json()
                self.assertIsNone(run["state"]["replay"]["started_at"])

    def test_competition_preferences_survive_new_frames_and_explicit_cancellation(self):
        with TemporaryDirectory() as folder, patch("voice.demo_api.time.time", return_value=10000) as clock:
            write_replay_files(folder)
            feed = Path(folder) / "feed_snapshots.csv"
            with feed.open("a", encoding="utf-8") as file:
                file.write("2025-12-01 07:07:00,103,450\n2025-12-01 07:08:00,103,300\n")
            run = self.client.post("/api/demo/replay/final/", {
                file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                for file in Path(folder).glob("*.csv")
            }).json()
            url = f"/api/demo/replay/{run['session']}/"

            def speak(phrase):
                current = self.client.get(url).json()["state"]
                response = self.client.post("/api/voice/answer/", {
                    "transcript": phrase, "demo": {
                        "session": run["session"], "revision": current["revision"], "request_id": str(uuid4()),
                    },
                }, content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content)
                return response.json()["state"]

            clock.return_value = 10420
            speak("Начни работать, не дальше двух километров, от 500 рублей")
            speak("Включи автоотклики, подача до 5 минут")
            self.assertTrue(speak("В область не беру")["earnings"]["city_only"])
            clock.return_value = 10480
            current = self.client.get(url).json()["state"]
            limits = ("min_fare", "max_pickup_m", "max_pickup")
            self.assertEqual(tuple(current["earnings"][key] for key in limits), (500, 2000, 5))
            self.assertEqual(current["recorded_sources"]["frame"]["orders"][0]["pickup_m"], 300)
            self.assertTrue(current["earnings"]["city_only"])
            clock.return_value = 10550
            updated = speak("В область теперь можно")
            self.assertFalse(updated["earnings"]["city_only"])
            self.assertEqual(tuple(updated["earnings"][key] for key in limits), (500, 2000, 5))

    def test_competition_voice_does_not_substitute_a_new_order(self):
        with TemporaryDirectory() as folder, patch("voice.demo_api.time.time", return_value=10000) as clock:
            write_replay_files(folder)
            run = self.client.post("/api/demo/replay/final/", {
                file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                for file in Path(folder).glob("*.csv")
            }).json()
            url = f"/api/demo/replay/{run['session']}/"
            version = run["state"]["order_versions"]["101"]

            def speak(phrase, **context):
                state = self.client.get(url).json()["state"]
                return self.client.post("/api/voice/answer/", {
                    "transcript": phrase, "demo": {
                        "session": run["session"], "revision": state["revision"], "request_id": str(uuid4()), **context,
                    },
                }, content_type="application/json").json()

            shown = {"shown_notice": "102", "shown_notice_deadline": 10015000}
            without_speech = speak("Бери")
            self.assertIn("попроси рекомендацию", without_speech["answer"])
            heard = {"spoken_order": "101", "spoken_order_version": version}
            self.assertEqual(speak("А далеко ехать?", **heard)["log_details"]["order_id"], "101")
            self.assertEqual(speak("А сколько до подачи?", **shown, **heard)["log_details"]["order_id"], "102")
            clock.return_value += 5
            stale = speak("Бери", **heard)
            self.assertIn("Условия заказа изменились", stale["answer"])
            self.assertIsNone(stale["state"]["earnings"]["offer"])

    def test_final_offer_rejects_stale_terms_and_preserves_a_submitted_order(self):
        with TemporaryDirectory() as folder, patch("voice.demo_api.time.time", return_value=10000) as clock:
            write_replay_files(folder)
            session = self.client.post("/api/demo/replay/final/", {
                file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                for file in Path(folder).glob("*.csv")
            }).json()
            snapshot_url = f"/api/demo/replay/{session['session']}/"
            action = {"session": session["session"], "revision": 0, "action": "bid", "order": "101",
                      "request_id": str(uuid4()), "value": 450}
            old_version = session["state"]["order_versions"]["101"]
            clock.return_value += 5
            stale = self.client.post("/api/demo/command/", {**action, "order_version": old_version}).json()
            self.assertIn("Условия заказа изменились", stale["answer"])
            self.assertIsNone(stale["state"]["earnings"]["offer"])
            current = self.client.get(snapshot_url).json()["state"]
            sent = {**action, "order_version": current["order_versions"]["101"]}
            accepted = self.client.post("/api/demo/command/", sent).json()
            self.assertEqual(accepted["state"]["earnings"]["offer"], {"order": "101", "price": 450})
            clock.return_value = 10023
            moved = self.client.get(snapshot_url).json()["state"]
            self.assertNotIn("101", moved["visible"])
            self.assertEqual(moved["orders"]["101"]["pickup_m"], 450)
            retried = self.client.post("/api/demo/command/", sent).json()
            self.assertEqual(retried["state"]["revision"], accepted["state"]["revision"])
            self.assertEqual(retried["answer"], accepted["answer"])
            concurrent = self.client.post("/api/demo/command/", {**sent, "request_id": str(uuid4())}).json()
            self.assertIn("уже отправлен", concurrent["answer"])
            self.assertEqual(concurrent["state"]["revision"], accepted["state"]["revision"])
            self.assertEqual(concurrent["log_details"]["bid"], 450)

    def test_final_decline_and_recommendation_are_scoped_to_the_effective_feed_occurrence(self):
        with TemporaryDirectory() as folder, patch("voice.demo_api.time.time", return_value=10000) as clock:
            write_replay_files(folder)
            uploads = {file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                       for file in Path(folder).glob("*.csv")}
            uploads["smart_notifications"] = SimpleUploadedFile(
                "smart_notifications.csv", b"sent_ts,order_id,pickup_m,price\n")
            session = self.client.post("/api/demo/replay/final/", uploads).json()
            context = {"session": session["session"], "revision": 0, "request_id": str(uuid4())}
            endpoint = "/api/demo/recommendation/"
            first = self.client.post(endpoint, context).json()
            self.assertEqual(self.client.post(endpoint, {
                **context, "candidate": first["order"], "bid": first["bid"], "order_version": first["order_version"],
            }).status_code, 200)
            clock.return_value += 5
            self.assertEqual(self.client.post(endpoint, context).status_code, 204)
            declined = self.client.post("/api/demo/command/", {
                **context, "request_id": str(uuid4()), "order": "101", "action": "decline",
            }).json()
            self.assertNotIn("101", declined["state"]["visible"])
            clock.return_value = 10023
            repeated = self.client.post(endpoint, {**context, "revision": declined["state"]["revision"]}).json()
            self.assertEqual(repeated["order"], "101")
            self.assertNotEqual(repeated["order_version"], first["order_version"])

    def test_csv_modes_use_zones_without_inheriting_named_areas(self):
        from .models import DemoDriverPreferences
        from .session_access import browser_owner, preference_key
        opened = self.client.put(f"/api/demo/feed/{uuid4()}/")
        owner = browser_owner(opened.wsgi_request)

        client_profile = uuid4()
        profile = DemoDriverPreferences.objects.create(id=preference_key(owner, client_profile),
            conditions={"work_area": "Сайсары", "home_direction": "Центр", "min_fare": 600})
        suffix = f"?preference_profile={client_profile}"
        home = self.client.put(f"/api/demo/feed/{uuid4()}/{suffix}").json()
        self.assertEqual(home["state"]["earnings"]["work_area"], "Сайсары")
        archived = self.client.post(f"/api/demo/replay/{suffix}", {"shift_id": 70736}).json()
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            uploads = {file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                       for file in Path(folder).glob("*.csv")}
            final = self.client.post(f"/api/demo/replay/final/{suffix}", uploads).json()
        for opened in (archived, final):
            with self.subTest(shift=opened["state"]["replay"]["shift_id"]):
                mode = opened["state"]["earnings"]
                self.assertIsNone(mode["work_area"])
                self.assertIsNone(mode["home_direction"])
                self.assertEqual(mode["min_fare"], 600)
                result = self.client.post("/api/demo/command/", {
                    "session": opened["session"], "revision": opened["state"]["revision"],
                    "request_id": str(uuid4()), "action": "recommend",
                }).json()
                self.assertNotIn("номера зон", result["answer"])
                named = self.client.post("/api/voice/answer/", {
                    "transcript": "Работаю только в Сайсарах",
                    "demo": {"session": opened["session"], "revision": result["state"]["revision"],
                             "request_id": str(uuid4())},
                }, content_type="application/json").json()
                self.assertIn("номера зон", named["answer"])
                self.assertIsNone(named["state"]["earnings"]["work_area"])
        profile.refresh_from_db()
        self.assertEqual(profile.conditions["work_area"], "Сайсары")

    def test_notice_clock_and_reservation_share_the_official_deadline(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            uploads = {file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                       for file in Path(folder).glob("*.csv")}
            with patch("voice.demo_api.time.time", return_value=10000) as clock:
                session = self.client.post("/api/demo/replay/final/", uploads).json()
                url = f"/api/demo/replay/{session['session']}/"
                state = session["state"]
                deadline = state["orders"]["102"]["notification_expires_at_ms"]
                self.assertEqual(state["snapshot_at_ms"], 10000000)
                self.assertEqual(deadline, 10015000)
                context = {"session": session["session"], "revision": state["revision"], "request_id": str(uuid4())}
                validation = {**context, "candidate": "102", "validate_only": True,
                              "order_version": state["order_versions"]["102"]}

                clock.return_value = 10014.999
                paused = self.client.post(url, {
                    "order": "102", "deadline": deadline, "paused": True, "revision": state["revision"],
                }).json()["state"]
                self.assertIn("102", paused["notification_ids"])
                self.assertEqual(self.client.post("/api/demo/recommendation/", validation).status_code, 200)

                clock.return_value = 10015
                expired = self.client.get(url).json()["state"]
                self.assertNotIn("102", expired["visible"])
                self.assertEqual(self.client.post("/api/demo/recommendation/", validation).status_code, 204)
                rejected = self.client.post("/api/demo/command/", {
                    **context, "revision": expired["revision"], "order": "102", "action": "accept",
                    "notification_expires_at_ms": deadline,
                }).json()
                self.assertEqual(rejected["answer"], "Время отклика на уведомление истекло.")
                self.assertIsNone(rejected["state"]["earnings"]["offer"])

                clock.return_value = 10016
                repeated = self.client.get(url).json()["state"]
                self.assertIn("102", repeated["notification_ids"])
                self.assertNotIn("fare_paused_at_ms", repeated["orders"]["102"])
                self.assertEqual(self.client.post("/api/demo/recommendation/", validation).status_code, 204)
                skipped = self.client.post("/api/demo/command/", {
                    **context, "request_id": str(uuid4()), "revision": repeated["revision"], "order": "101",
                    "action": "notice_skip", "notification_expires_at_ms": repeated["orders"]["101"]["notification_expires_at_ms"],
                }).json()["state"]
                self.assertIn("101", skipped["feed_ids"])
                self.assertIn("101", skipped["visible"])
                self.assertNotIn("101", skipped["notification_ids"])

    def test_feed_update_invalidates_spoken_terms_even_when_the_order_remains(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            uploads = {file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                       for file in Path(folder).glob("*.csv")}
            uploads["smart_notifications"] = SimpleUploadedFile(
                "smart_notifications.csv", b"sent_ts,order_id,pickup_m,price\n")
            with patch("voice.demo_api.time.time", return_value=10000) as clock:
                session = self.client.post("/api/demo/replay/final/", uploads).json()
                context = {"session": session["session"], "revision": 0, "request_id": str(uuid4())}
                url = "/api/demo/recommendation/"
                first = self.client.post(url, context).json()
                self.assertEqual(first["order"], "101")
                validation = {**context, "candidate": "101", "validate_only": True, "order_version": first["order_version"]}
                self.assertEqual(self.client.post(url, validation).status_code, 200)
                clock.return_value = 10005
                self.assertEqual(self.client.post(url, validation).status_code, 204)
                updated = self.client.post(url, context).json()
                self.assertEqual(updated["order"], "101")
                self.assertEqual(self.client.post(url, {**validation, "order_version": updated["order_version"]}).status_code, 200)

    def test_prepared_final_waits_for_explicit_idempotent_start(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            session = str(uuid4())
            url = f"/api/demo/replay/{session}/"
            uploads = {file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                       for file in Path(folder).glob("*.csv")}
            with patch("voice.demo_api.time.time", return_value=10000) as clock:
                prepared = self.client.post("/api/demo/replay/final/", {
                    **uploads, "session": session, "defer_start": "true",
                })
                self.assertEqual(prepared.status_code, 201, prepared.content)
                self.assertIsNone(prepared.json()["state"]["replay"]["started_at"])
                clock.return_value = 11000
                self.assertEqual(self.client.get(url).json()["state"]["feed_ids"], [])
                started = self.client.patch(url)
                self.assertEqual(started.status_code, 200, started.content)
                self.assertEqual(started.json()["state"]["feed_ids"], ["101"])
                self.assertEqual(started.json()["state"]["smart_order_ids"], ["102"])
                clock.return_value = 11005
                self.assertEqual(self.client.patch(url).json()["state"]["replay"]["started_at"], 11000)
                self.assertEqual(self.client.get(url).json()["state"]["orders"]["101"]["pickup_m"], 450)
                clock.return_value = 11599.999
                self.assertFalse(self.client.get(url).json()["state"]["replay_ended"])
                clock.return_value = 11600
                finished = self.client.get(url).json()["state"]
                self.assertTrue(finished["replay_ended"])
                self.assertEqual(finished["visible"], [])

    def test_final_clone_and_upload_retry_do_not_inherit_the_previous_shift(self):
        from .models import DemoRide, FinalReplay

        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            uploads = {file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                       for file in Path(folder).glob("*.csv")}
            url = "/api/demo/replay/final/"
            original = self.client.post(url, uploads).json()
            source = DemoRide.objects.get(pk=original["session"])
            source.state["completed_fares"] = {"101": 450}
            source.state["work_state"] = "ended"
            source.save(update_fields=["state"])
            payload = {"source_session": original["session"], "session": str(uuid4()), "defer_start": "true"}
            cloned = self.client.post(url, payload)
            self.assertEqual(cloned.status_code, 201, cloned.content)
            self.assertIsNone(cloned.json()["state"]["replay"]["started_at"])
            self.assertEqual(cloned.json()["state"]["completed_fares"], {})
            self.assertNotIn("work_state", cloned.json()["state"])
            repeated = self.client.post(url, payload).json()
            self.assertEqual(repeated["session"], cloned.json()["session"])
            self.assertEqual({key: value for key, value in repeated["state"].items() if key != "snapshot_at_ms"},
                             {key: value for key, value in cloned.json()["state"].items() if key != "snapshot_at_ms"})
            self.assertEqual(FinalReplay.objects.count(), 2)
            self.assertEqual(DemoRide.objects.get(pk=source.pk).state["completed_fares"], {"101": 450})
            second = self.client.post(url, {**payload, "session": str(uuid4())})
            self.assertEqual(second.status_code, 201)
            self.assertIsNone(second.json()["state"]["replay"]["started_at"])
            self.assertEqual(second.json()["state"]["completed_fares"], {})
            self.assertEqual(FinalReplay.objects.count(), 3)

    def test_snapshot_clock_crosses_midnight_with_empty_notices_and_unsorted_feed(self):
        files = {
            "zone_distances": DISTANCES,
            "feed_snapshots": b"ts,order_ids,pickup_m\n2025-12-02 00:00:02,984123,551\n2025-12-01 23:59:58,,\n",
            "smart_notifications": b"sent_ts,order_id,pickup_m,price\n",
            "orders": (b"order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"
                       b"984123,2025-12-02 00:00:00,20,29,500,,300\n"),
        }
        with patch("voice.demo_api.time.time", return_value=10000) as clock:
            uploaded = self.client.post("/api/demo/replay/final/", {
                name: SimpleUploadedFile(f"{name}.csv", data) for name, data in files.items()
            })
            self.assertEqual(uploaded.status_code, 201, uploaded.content)
            self.assertEqual(uploaded.json()["state"]["visible"], [])
            clock.return_value += 4
            state = self.client.get(f"/api/demo/replay/{uploaded.json()['session']}/").json()["state"]
            self.assertEqual(state["visible"], ["984123"])
            self.assertEqual(state["notification_ids"], [])

    def test_invalid_final_packages_create_no_session(self):
        from .models import DemoRide, FinalReplay

        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            files = {file.stem: file.read_bytes() for file in Path(folder).glob("*.csv")}
            variants = (
                {name: data for name, data in files.items() if name != "orders"},
                {**files, "zone_distances": b"invalid\n"},
                {**files, "zone_distances": b"zone_a,zone_b,distance_km\n1,1,0\n1,1,0\n"},
                {**files, "zone_distances": b"zone_a,zone_b,distance_km\n1,1,NaN\n"},
                {**files, "zone_distances": b"zone_a,zone_b,distance_km\n1,1,0\n2,2,0\n"},
                {**files, "zone_distances": b"zone_a,zone_b,distance_km\n1,1,0\n"},
                {**files, "feed_snapshots": b"ts,order_ids,pickup_m\n"},
                {**files, "feed_snapshots": b"ts,order_ids,pickup_m\n2025-12-01,101,500\n"},
                {**files, "feed_snapshots": b"ts,order_ids,pickup_m\n2025-12-01 07:00:00,987,500\n"},
                {**files, "orders": files["orders"] + files["orders"].splitlines(keepends=True)[1]},
            )
            for package in variants:
                with self.subTest(package=package.keys()):
                    response = self.client.post("/api/demo/replay/final/", {
                        name: SimpleUploadedFile(f"{name}.csv", data) for name, data in package.items()
                    })
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertFalse(DemoRide.objects.exists())
                    self.assertFalse(FinalReplay.objects.exists())

    def test_final_upload_uses_archive_distances_when_matrix_is_omitted(self):
        from .models import FinalReplay

        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            files = {file.stem: file.read_bytes() for file in Path(folder).glob("*.csv")
                     if file.stem != "zone_distances"}
            zones = (20, 21, 22, 26, 28, 29)
            matrix = {a: {b: abs(a - b) * 1000 for b in zones} for a in zones}

            def upload():
                return self.client.post("/api/demo/replay/final/", {
                    name: SimpleUploadedFile(f"{name}.csv", data) for name, data in files.items()
                })

            with patch("voice.final_replay.zone_distances", return_value={1: {1: 0}}):
                rejected = upload()
                self.assertEqual(rejected.status_code, 400)
                self.assertIn("20", str(rejected.json()))
            with patch("voice.final_replay.zone_distances", return_value=matrix):
                accepted = upload()
                self.assertEqual(accepted.status_code, 201, accepted.content)
                self.assertEqual(FinalReplay.objects.get().timeline[4]["20"]["29"], 9000)

    def test_pause_keeps_replaying_and_close_hides_manual_feed(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time.time", return_value=10000) as clock):
                prepared = self.client.post("/api/demo/replay/", {
                    "manual_feed": True, "defer_start": True,
                }).json()
                session = prepared["session"]
                url = f"/api/demo/replay/{session}/"
                state = self.client.patch(url).json()["state"]

                def command(action):
                    return self.client.post("/api/demo/command/", {
                        "session": session, "revision": state["revision"],
                        "request_id": str(uuid4()), "action": action,
                    }, content_type="application/json").json()["state"]

                state = command("shift_pause")
                self.assertEqual(state["work_state"], "paused")
                self.assertFalse(state["smart_enabled"])
                clock.return_value = 10016
                state = self.client.get(url).json()["state"]
                self.assertIn("102", state["notification_ids"])
                self.assertEqual(state["replay"]["started_at"], 10000)
                self.assertEqual(self.client.post("/api/demo/recommendation/", {
                    "session": session, "revision": state["revision"], "request_id": str(uuid4()),
                }).status_code, 204)
                state = command("smart_enable")
                self.assertNotIn("work_state", state)
                self.assertTrue(self.client.get(url).json()["state"]["smart_enabled"])
                response = self.client.post("/api/voice/answer/", {
                    "transcript": "Заверши смену",
                    "demo": {"session": session, "revision": state["revision"], "request_id": str(uuid4())},
                }, content_type="application/json")
                self.assertEqual(response.json()["state"]["shift_ended_at_ms"], 10016000)
                state = self.client.get(url).json()["state"]
                self.assertTrue(state["replay_ended"])
                self.assertEqual(state["visible"], [])

    def test_natural_end_keeps_active_trip_and_records_its_completion(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            uploads = {file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                       for file in Path(folder).glob("*.csv")}
            with patch("voice.demo_api.time.time", return_value=10000) as clock:
                session = self.client.post("/api/demo/replay/final/", uploads).json()
                state = session["state"]

                def step(action, **fields):
                    response = self.client.post("/api/demo/command/", {
                        "session": session["session"], "revision": state["revision"],
                        "request_id": str(uuid4()), "action": action, **fields,
                    }, content_type="application/json")
                    self.assertEqual(response.status_code, 200, response.content)
                    return response.json()["state"]

                state = step("accept", order="101")
                state = step("earnings_step")
                clock.return_value = 10003
                state = step("arrive", order="101")
                state = step("start", order="101")
                self.assertEqual(state["stage"], "trip")

                clock.return_value = 10600
                url = f"/api/demo/replay/{session['session']}/"
                state = self.client.get(url).json()["state"]
                self.assertTrue(state["replay_ended"])
                self.assertEqual(state["visible"], [])
                self.assertEqual(state["order"], "101")
                self.assertIn("101", state["orders"])
                state = step("request_finish", order="101")
                state = step("finish", order="101")
                self.assertEqual(state["stage"], "completed")
                self.assertEqual(self.client.get(url).json()["state"]["completed_fares"], {"101": 450})

    def test_smart_offer_during_trip_waits_for_current_passenger_rating(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time.time", return_value=10000) as clock):
                session = self.client.post("/api/demo/replay/", {"manual_feed": False}, content_type="application/json").json()
                state = session["state"]

                def step(action, **fields):
                    nonlocal state
                    data = dict(session=session["session"], revision=state["revision"], request_id=str(uuid4()),
                                action=action, **fields)
                    response = self.client.post("/api/demo/command/", data, content_type="application/json")
                    self.assertEqual(response.status_code, 200)
                    state = response.json()["state"]

                step("accept", order="101")
                step("earnings_step")
                self.assertEqual(state["stage_started_at_ms"], 10000000)
                clock.return_value = 10003
                step("arrive", order="101")
                self.assertEqual(state["stage_started_at_ms"], 10003000)
                step("start", order="101")
                deadline = state["orders"]["102"]["notification_expires_at_ms"]
                step("bid", order="102", value=550, notification_expires_at_ms=deadline - 1)
                self.assertIsNone(state["earnings"]["offer"])
                response = self.client.post("/api/voice/answer/", {"transcript": "Бери",
                    "demo": dict(session=session["session"], revision=state["revision"], request_id=str(uuid4()),
                                 shown_notice="102", shown_notice_deadline=deadline)}, content_type="application/json")
                state = response.json()["state"]
                self.assertEqual(state["earnings"]["offer"], {"order": "102", "price": 525})
                self.assertEqual((state["stage"], state["order"]), ("trip", "101"))
                step("earnings_step")
                self.assertTrue(state["earnings"]["offer"]["confirmed"])
                self.assertEqual((state["stage"], state["order"]), ("trip", "101"))
                clock.return_value = 10045
                step("finish", order="101")
                step("earnings_step")
                self.assertEqual((state["stage"], state["order"]), ("completed", "101"))
                step("rate", order="101", value=5)
                step("earnings_step")
                self.assertEqual((state["stage"], state["order"]), ("pickup", "102"))
                self.assertEqual(state["ratings"], {"101": 5})
                step("cancel_trip", order="102")
                self.assertEqual(state["stage"], "offer")
                self.assertNotIn("102", state["completed_fares"])

    def test_auto_reply_queues_an_eligible_notice_during_trip(self):
        with TemporaryDirectory() as folder, patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}), \
                patch("voice.demo_api.time.time", return_value=10000):
            write_replay_files(folder)
            opened = self.client.post("/api/demo/replay/", {"manual_feed": False}, content_type="application/json").json()
            state = opened["state"]

            def step(action, **fields):
                nonlocal state
                response = self.client.post("/api/demo/command/", dict(session=opened["session"],
                    revision=state["revision"], request_id=str(uuid4()), action=action, **fields),
                    content_type="application/json")
                self.assertEqual(response.status_code, 200)
                state = response.json()["state"]

            step("accept", order="101")
            step("earnings_step")
            step("arrive", order="101")
            step("start", order="101")
            notice = dict(shown_notice="102", shown_notice_deadline=state["orders"]["102"]["notification_expires_at_ms"])
            step("earnings_step", **notice)
            self.assertIsNone(state["earnings"]["offer"])
            def configure(minimum):
                nonlocal state
                response = self.client.post("/api/voice/answer/", {
                    "demo": dict(session=opened["session"], revision=state["revision"], request_id=str(uuid4())),
                    "transcript": f"Откликайся сама от {minimum} рублей"}, content_type="application/json")
                state = response.json()["state"]
                self.assertTrue(state["earnings"]["enabled"])
                self.assertEqual(state["earnings"]["min_fare"], minimum)

            configure(900)
            step("earnings_step", **notice)
            self.assertIsNone(state["earnings"]["offer"])
            configure(500)
            step("earnings_step", smart_enabled=False, **notice)
            self.assertIsNone(state["earnings"]["offer"])
            step("earnings_step", **notice)
            self.assertEqual(state["earnings"]["offer"], {"order": "102", "price": 525})
            step("earnings_step")
            self.assertTrue(state["earnings"]["offer"]["confirmed"])
            self.assertEqual((state["stage"], state["order"]), ("trip", "101"))
            step("finish", order="101")
            step("skip_rating", order="101")
            step("earnings_step")
            self.assertEqual((state["stage"], state["order"]), ("pickup", "102"))

    def test_spoken_advice_needs_confirmation_for_the_claimed_order(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time.time", return_value=10000)):
                shift = self.client.post("/api/demo/replay/", {"manual_feed": False}, content_type="application/json").json()
                context = {"session": shift["session"], "revision": shift["state"]["revision"]}
                def advise(**data):
                    return self.client.post("/api/demo/recommendation/",
                        {**context, "request_id": str(uuid4()), **data}, content_type="application/json").json()
                def confirm(claim):
                    return self.client.post("/api/voice/answer/", {
                        "demo": {**context, "request_id": str(uuid4()), "advice_claim": claim}, "transcript": "Да.",
                    }, content_type="application/json").json()

                advice = advise()
                self.assertNotIn(advice["order"], advice["answer"])
                self.assertEqual(advice["answer"], "Пассажир предлагает 525 рублей. Из зоны 21 в зону 28. Предложить 600 рублей?")
                self.assertEqual(advice["price_phrase"], "Пассажир предлагает 525 рублей.")
                claim = advise(candidate=advice["order"], bid=advice["bid"])["claim"]
                stale = confirm(str(uuid4()))
                self.assertEqual(stale["answer"], "Этот заказ уже недоступен.")
                self.assertIsNone(stale["state"]["earnings"]["offer"])
                self.assertEqual(confirm(claim)["state"]["earnings"]["offer"], {"order": advice["order"], "price": 600})

    def test_proactive_smart_then_feed_recommends_once_and_waits_for_a_command(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time.time", return_value=10000) as clock):
                shift = self.client.post("/api/demo/replay/", {"manual_feed": False}, content_type="application/json").json()
                context = {"session": shift["session"], "revision": shift["state"]["revision"], "smart_enabled": False}

                def ask(extra=None, expected=200):
                    response = self.client.post("/api/demo/recommendation/",
                        {**context, "request_id": str(uuid4()), **(extra or {})}, content_type="application/json")
                    self.assertEqual(response.status_code, expected, response.content)
                    return response.json() if expected == 200 else None

                def driver(phrase):
                    response = self.client.post("/api/voice/answer/",
                        {"demo": {**context, "request_id": str(uuid4())}, "transcript": phrase}, content_type="application/json").json()
                    context["revision"] = response["state"]["revision"]
                    return response

                self.assertEqual(ask()["order"], "101")
                context["smart_enabled"] = driver("Поменяй статус на свободен")["smart_enabled"]
                notice = ask()
                self.assertEqual((notice["order"], notice["bid"]), ("102", 600))
                ask({"candidate": "102", "bid": 600})
                ask(expected=204)
                skipped = driver("Пропусти")
                self.assertEqual(skipped["answer"], "Пропустила рекомендацию.")
                self.assertIsNone(skipped["state"]["earnings"]["offer"])
                self.assertIn("101", skipped["state"]["feed_ids"])
                feed = ask()
                self.assertEqual(feed["order"], "101")
                self.assertEqual(feed["answer"], "Пассажир предлагает 450 рублей. Из зоны 20 в зону 29. Берём?")
                ask({"candidate": "101", "bid": feed["bid"]})
                accepted = driver("Ставь")
                self.assertEqual(accepted["state"]["earnings"]["offer"], {"order": "101", "price": feed["bid"]})
                clock.return_value = 10016.5
                ask(expected=204)

    def test_proactive_revalidates_before_speech_and_before_bid(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time.time", return_value=10000) as clock):
                shift = self.client.post("/api/demo/replay/", {"manual_feed": False}, content_type="application/json").json()
                context = {"session": shift["session"], "revision": shift["state"]["revision"]}

                def check(order, bid):
                    return self.client.post("/api/demo/recommendation/",
                        {**context, "request_id": str(uuid4()), "candidate": order, "bid": bid}, content_type="application/json")

                self.assertEqual(check("102", 600).status_code, 200)
                clock.return_value = 10015.5
                self.assertEqual(check("102", 600).status_code, 204)
                rejected = self.client.post("/api/voice/answer/",
                    {"demo": {**context, "request_id": str(uuid4())}, "transcript": "Ставь 550"},
                    content_type="application/json").json()
                self.assertEqual(rejected["answer"], "Этот заказ уже недоступен.")
                self.assertIsNone(rejected["state"]["earnings"]["offer"])

    def test_busy_status_suspends_new_automatic_bids_until_free(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time.time", return_value=10000)):
                shift = self.client.post("/api/demo/replay/", {"manual_feed": False}, content_type="application/json").json()
                context = {"session": shift["session"], "revision": shift["state"]["revision"], "smart_enabled": False}

                def command(**kwargs):
                    response = self.client.post("/api/demo/command/",
                        {**context, "request_id": str(uuid4()), **kwargs}, content_type="application/json").json()
                    context["revision"] = response["state"]["revision"]
                    return response

                def advice(zone):
                    return self.client.post("/api/demo/recommendation/",
                        {**context, "request_id": str(uuid4()), "destination_zone": zone},
                        content_type="application/json")

                self.assertEqual(advice(26).status_code, 204)
                self.assertEqual(advice(29).json()["order"], "101")
                self.assertIsNone(command(action="earnings_step")["state"]["earnings"]["offer"])
                # Order 101 accepts up to 517, and the smart offer for 102 pays 525.
                for phrase in ("Начинай работать", "От 520"):
                    configured = self.client.post("/api/voice/answer/",
                        {"demo": {**context, "request_id": str(uuid4())}, "transcript": phrase},
                        content_type="application/json").json()
                    context["revision"] = configured["state"]["revision"]
                self.assertTrue(configured["state"]["earnings"]["enabled"])
                self.assertIsNone(command(action="earnings_step", destination_zone=28)["state"]["earnings"]["offer"])
                context["smart_enabled"] = command(action="smart_enable")["smart_enabled"]
                self.assertIsNone(command(action="earnings_step", destination_zone=29)["state"]["earnings"]["offer"])
                offer = command(action="earnings_step", destination_zone=28)
                self.assertEqual(offer["state"]["earnings"]["offer"], {"order": "102", "price": 525})
                context["smart_enabled"] = command(action="smart_disable")["smart_enabled"]
                confirmation = command(action="earnings_step", order="101", destination_zone=29)
                self.assertEqual((confirmation["state"]["stage"], confirmation["state"]["order"]), ("pickup", "102"))
                self.assertIsNone(confirmation["state"]["earnings"]["offer"])

    def test_normal_demo_resumes_a_pinned_session_in_snapshot_mode(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time.time", return_value=10000) as clock):
                start = "/api/demo/replay/"
                pinned = self.client.post(start, {"manual_feed": True}, content_type="application/json").json()
                clock.return_value = 10015.5
                automatic = self.client.post(start, {"session": pinned["session"], "manual_feed": False},
                                             content_type="application/json").json()
                state = automatic["state"]
                self.assertNotIn("manual_feed_at", state["replay"])
                self.assertEqual(state["orders"]["101"]["pickup_m"], 450)
                self.assertNotIn("feed_expires_at_ms", state["orders"]["101"])
                clock.return_value = 10022.5
                next_state = self.client.get(f"{start}{pinned['session']}/").json()["state"]
                self.assertEqual(next_state["feed_ids"], [])
                self.assertIn("102", next_state["notification_ids"])

    def test_uploaded_final_advances_feed_and_smart_notices_on_the_clock(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            uploads = {file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                       for file in Path(folder).glob("*.csv")}
            with patch("voice.demo_api.time.time", return_value=10000) as clock:
                response = self.client.post("/api/demo/replay/final/", uploads)
                self.assertEqual(response.status_code, 201, response.content)
                state = response.json()["state"]
                self.assertNotIn("manual_feed_at", state["replay"])
                self.assertEqual(state["feed_ids"], ["101"])
                self.assertEqual(state["smart_order_ids"], ["102"])
                url = f"/api/demo/replay/{response.json()['session']}/"
                clock.return_value = 10015.5
                state = self.client.get(url).json()["state"]
                self.assertEqual(state["orders"]["101"]["pickup_m"], 450)
                self.assertEqual(state["notification_ids"], [])
                clock.return_value = 10022.5
                state = self.client.get(url).json()["state"]
                self.assertEqual(state["feed_ids"], [])
                self.assertIn("102", state["notification_ids"])
                clock.return_value = 10060
                self.assertEqual(self.client.get(url).json()["state"]["feed_ids"], ["103"])

    def test_overlapping_feed_and_notice_keep_the_terms_of_the_selected_card(self):
        with TemporaryDirectory() as folder, patch("voice.demo_api.time.time", return_value=10000) as clock:
            write_replay_files(folder)
            for source in ("feed", "notice", "expired", "voice", "прими", "принять", "stale_voice", "first",
                           "advice", "automatic", "automatic_shown"):
                with self.subTest(source=source):
                    clock.return_value = 10000
                    files = {file.stem: SimpleUploadedFile(file.name, file.read_bytes().replace(
                        b"07:00:16,101,500,450", b"07:00:16,101,150,580")) for file in Path(folder).glob("*.csv")}
                    opened = self.client.post("/api/demo/replay/final/", files).json()
                    session = opened["session"]
                    context = {"session": session, "revision": 0, "request_id": str(uuid4())}
                    clock.return_value = 10016
                    state = self.client.get(f"/api/demo/replay/{session}/").json()["state"]
                    row = state["orders"]["101"]
                    self.assertEqual((row["fare"], row["pickup_m"]), (450, 450))
                    self.assertEqual((row["notification_terms"]["fare"], row["notification_terms"]["pickup_m"]), (580, 150))
                    deadline = row["notification_expires_at_ms"]
                    if source == "advice":
                        params = {**context, "destination_zone": 29}
                        url = "/api/demo/recommendation/"
                        advice = self.client.post(url, params, content_type="application/json").json()
                        self.assertEqual((advice["order"], advice["bid"], advice["deadline"]), ("101", 580, deadline))
                        self.assertEqual(advice["answer"], "Пассажир предлагает 580 рублей. Из зоны 20 в зону 29. Берём?")
                        feed = self.client.post(url, {**params, "smart_enabled": False}, content_type="application/json").json()
                        self.assertEqual(feed.pop("order_version"), advice["order_version"])
                        self.assertEqual(feed, {"order": "101", "bid": 450, "price_phrase": "Пассажир предлагает 450 рублей.",
                                                "answer": "Пассажир предлагает 450 рублей. Из зоны 20 в зону 29. Берём?"})
                        claim = self.client.post(url, {**params, "candidate": "101", "bid": 580, "candidate_deadline": deadline},
                                                 content_type="application/json").json()["claim"]
                        response = self.client.post("/api/voice/answer/", {"demo": {**context, "advice_claim": claim},
                                                    "transcript": "Да"}, content_type="application/json").json()
                    elif source in ("voice", "first", "прими", "принять", "stale_voice"):
                        heard = {}
                        if source == "voice":
                            heard = {"spoken_order": "101", "spoken_order_version": state["order_versions"]["101"]}
                        elif source in ("прими", "stale_voice"):
                            heard = {"spoken_order": "102", "spoken_order_version": state["order_versions"]["102"]}
                        if source == "stale_voice":
                            clock.return_value = deadline / 1000
                        response = self.client.post("/api/voice/answer/", {
                            "demo": {**context, **heard, "feed_order_ids": ["101"],
                                     "shown_notice": "101", "shown_notice_deadline": deadline},
                            "transcript": {"voice": "Бери", "first": "Возьми первый", "stale_voice": "Прими"}.get(source, source.capitalize() + "?")
                        }, content_type="application/json").json()
                    elif source in ("automatic", "automatic_shown"):
                        minimum = 500 if source == "automatic_shown" else 560
                        scope = dict(shown_notice="102", shown_notice_deadline=state["orders"]["102"]["notification_expires_at_ms"]
                                     ) if source == "automatic_shown" else {"destination_zone": 29}
                        configured = self.client.post("/api/voice/answer/", {"demo": context,
                            "transcript": f"Откликайся сама от {minimum} рублей"}, content_type="application/json").json()
                        response = self.client.post("/api/demo/command/", {**context, "request_id": str(uuid4()),
                            "revision": configured["state"]["revision"], "action": "earnings_step", **scope},
                            content_type="application/json").json()
                    else:
                        if source == "expired":
                            clock.return_value = deadline / 1000
                        channel = {"from_feed": True} if source == "feed" else {"notification_expires_at_ms": deadline}
                        response = self.client.post("/api/demo/command/", {**context, **channel, "action": "accept",
                            "expected_fare": 450 if source == "feed" else 580, "order": "101"},
                            content_type="application/json").json()
                    offer = response["state"]["earnings"]["offer"]
                    if source in ("expired", "stale_voice"):
                        self.assertIn("101", response["state"]["feed_ids"])
                        self.assertIsNone(offer)
                        self.assertEqual(response["answer"], "Время отклика на уведомление истекло.")
                    elif source == "automatic_shown":
                        self.assertEqual(offer, {"order": "102", "price": 525})
                    else:
                        expected = 450 if source in ("feed", "first") else 580
                        self.assertEqual(offer, {"order": "101", "price": expected})
                        self.assertEqual(response["log_details"]["bid"], expected)

    def test_planning_on_uploaded_shift_excludes_future_orders_and_future_history(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            uploads = {file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                       for file in Path(folder).glob("*.csv")}
            with patch("time.time", return_value=10000) as clock:
                opened = self.client.post("/api/demo/replay/final/", uploads).json()
                def plan(revision):
                    return self.client.post("/api/voice/answer/", {
                        "demo": {"session": opened["session"], "request_id": str(uuid4()), "revision": revision},
                        "transcript": "Когда и где сегодня выйти на линию в 7?",
                    }, content_type="application/json").json()
                first = plan(opened["state"]["revision"])
                self.assertIn("мало истории", first["answer"])
                self.assertNotIn("Зона 22", first["answer"])
                self.assertEqual(first["state"]["demand"]["plan_text"], first["answer"])
                self.assertEqual(first["log_details"], {"action": "info"})
                clock.return_value += 60
                second = plan(first["state"]["revision"])
                self.assertIn("Зона 22", second["answer"])
                self.assertNotIn("рублей", second["answer"])

    def test_final_upload_restores_city_only_and_filters_outside_notice(self):
        profile = uuid4()
        from .models import DemoDriverPreferences
        from .session_access import browser_owner, preference_key
        owner = browser_owner(self.client.put(f"/api/demo/feed/{uuid4()}/").wsgi_request)
        DemoDriverPreferences.objects.create(pk=preference_key(owner, profile), conditions={"city_only": True})
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            uploads = {file.stem: SimpleUploadedFile(file.name, file.read_bytes().replace(b",21,28,", b",21,other,"))
                       for file in Path(folder).glob("*.csv")}
            response = self.client.post(f"/api/demo/replay/final/?preference_profile={profile}", uploads)
        self.assertEqual(response.status_code, 201, response.content)
        state = response.json()["state"]
        self.assertTrue(state["earnings"]["city_only"])
        self.assertEqual(state["notification_ids"], ["102"])
        self.assertEqual(state["smart_order_ids"], [])

    def test_final_rejects_misaligned_snapshot(self):
        response = self.client.post("/api/demo/replay/final/", {
            "zone_distances": SimpleUploadedFile("zone_distances.csv", DISTANCES),
            "feed_snapshots": SimpleUploadedFile("feed_snapshots.csv",
                b"ts,order_ids,pickup_m\n2025-12-01 07:00:00,101;102,500\n"),
            "smart_notifications": SimpleUploadedFile("smart_notifications.csv", b"sent_ts,order_id,pickup_m,price\n"),
            "orders": SimpleUploadedFile("orders.csv", b"order_id\n"),
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("feed_snapshots.csv", str(response.json()))

    def test_manual_shift_waits_for_first_populated_snapshot(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            path = Path(folder) / "feed_snapshots.csv"
            path.write_text(path.read_text(encoding="utf-8").replace("07:00:00,101", "07:00:02,101"), encoding="utf-8")
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time") as api_clock, patch("voice.replay.time") as replay_clock):
                api_clock.time.return_value = replay_clock.time.return_value = 10000
                response = self.client.post("/api/demo/replay/", {"manual_feed": True}, content_type="application/json").json()
                url = f"/api/demo/replay/{response['session']}/"
                self.assertEqual(response["state"]["feed_ids"], [])
                api_clock.time.return_value = replay_clock.time.return_value = 10002
                self.assertEqual(self.client.get(url).json()["state"]["feed_ids"], ["101"])
                api_clock.time.return_value = replay_clock.time.return_value = 10022.5
                self.assertEqual(self.client.get(url).json()["state"]["feed_ids"], ["101"])
                self.assertEqual(self.client.put(url).json()["state"]["feed_ids"], [])

    def test_manual_shift_feed_advances_only_on_refresh_while_smart_notices_follow_clock(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time") as api_clock, patch("voice.replay.time") as replay_clock):
                api_clock.time.return_value = replay_clock.time.return_value = 10000
                response = self.client.post("/api/demo/replay/", {"manual_feed": True}, content_type="application/json").json()
                url = f"/api/demo/replay/{response['session']}/"
                self.assertEqual(response["state"]["feed_ids"], ["101"])
                self.assertIn("102", response["state"]["notification_ids"])
                self.assertNotIn("feed_expires_at_ms", response["state"]["orders"]["101"])
                api_clock.time.return_value = replay_clock.time.return_value = 10015.5
                held = self.client.get(url).json()["state"]
                self.assertEqual(held["feed_ids"], ["101"])
                self.assertEqual(held["orders"]["101"]["pickup_m"], 500)
                self.assertEqual(held["notification_ids"], [])
                api_clock.time.return_value = replay_clock.time.return_value = 10022.5
                self.assertEqual(self.client.get(url).json()["state"]["feed_ids"], ["101"])
                refreshed = self.client.put(url).json()["state"]
                self.assertEqual(refreshed["feed_ids"], [])
                self.assertIn("102", refreshed["notification_ids"])
                api_clock.time.return_value = replay_clock.time.return_value = 10023.5
                self.assertEqual(self.client.get(url).json()["state"]["feed_ids"], [])
                self.assertEqual(self.client.put(url).json()["state"]["feed_ids"], ["101"])

    def test_voice_switches_notifications_and_refreshes_the_manual_feed(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time") as api_clock, patch("voice.replay.time") as replay_clock):
                api_clock.time.return_value = replay_clock.time.return_value = 10000
                opened = self.client.post("/api/demo/replay/", {"manual_feed": True}, content_type="application/json").json()
                demo = {"session": opened["session"], "revision": 0, "request_id": str(uuid4())}
                enabled = self.client.post("/api/voice/answer/", {"demo": demo, "transcript": "Свободен"},
                                           content_type="application/json").json()
                self.assertTrue(enabled["smart_enabled"])
                self.assertEqual(enabled["state"]["smart_order_ids"], ["102"])
                repeated = self.client.post("/api/voice/answer/", {"demo": demo, "transcript": "Свободен"},
                                            content_type="application/json").json()
                self.assertTrue(repeated["smart_enabled"])
                api_clock.time.return_value = replay_clock.time.return_value = 10022.5
                demo.update(revision=enabled["state"]["revision"], request_id=str(uuid4()))
                refreshed = self.client.post("/api/voice/answer/", {"demo": demo, "transcript": "Обнови ленту"},
                                             content_type="application/json").json()
                self.assertEqual(refreshed["state"]["feed_ids"], [])
                demo.update(revision=refreshed["state"]["revision"], request_id=str(uuid4()))
                busy = self.client.post("/api/voice/answer/", {"demo": demo, "transcript": "Я занят"},
                                        content_type="application/json").json()
                self.assertFalse(busy["smart_enabled"])

                url = f"/api/demo/replay/{opened['session']}/"
                for transcript, expected in (
                    ("Можешь поменять статус на свободен?", True),
                    ("Нет, статус поменения на занят.", False),
                    ("Можешь поменять статус на свободе.", True),
                    ("Поменяй мне статус на «Занят».", False),
                ):
                    with self.subTest(transcript=transcript):
                        before = self.client.get(url).json()["state"]
                        demo.update(revision=before["revision"], request_id=str(uuid4()))
                        response = self.client.post("/api/voice/answer/", {"demo": demo, "transcript": transcript},
                                                    content_type="application/json").json()
                        self.assertEqual(response["smart_enabled"], expected)
                        self.assertEqual(self.client.get(url).json()["state"]["smart_enabled"], expected)

    def test_basic_voice_commands_across_demo_archive_and_uploaded_csv(self):
        with TemporaryDirectory() as folder, patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}), \
                patch("voice.demo_api.time.time", return_value=10000):
            write_replay_files(folder)
            for mode in ("demo", "archive", "upload"):
                with self.subTest(mode=mode):
                    session = str(uuid4())
                    if mode == "demo":
                        opened = self.client.put(f"/api/demo/feed/{session}/").json()
                    elif mode == "archive":
                        opened = self.client.post("/api/demo/replay/",
                            {"session": session, "shift_id": 70736}, content_type="application/json").json()
                    else:
                        opened = self.client.post("/api/demo/replay/final/", {
                            file.stem: SimpleUploadedFile(file.name, file.read_bytes())
                            for file in Path(folder).glob("*.csv")
                        }).json()
                        session = opened["session"]
                    state = opened["state"]

                    def speak(text):
                        nonlocal state
                        response = self.client.post("/api/voice/answer/", {
                            "transcript": text, "demo": {"session": session, "revision": state["revision"],
                                "request_id": str(uuid4())}}, content_type="application/json")
                        self.assertEqual(response.status_code, 200)
                        result = response.json()
                        state = result["state"]
                        return result

                    self.assertTrue(speak("Запусти смену")["smart_enabled"])
                    self.assertFalse(speak("Можешь поменять статус на занят?")["smart_enabled"])
                    self.assertIn("Занят", speak("Какой у меня статус?")["answer"])
                    self.assertTrue(speak("Поставь статус свободен")["smart_enabled"])
                    speak("Откликайся сама от 500 рублей")
                    self.assertTrue(state["earnings"]["enabled"])
                    self.assertEqual(state["earnings"]["min_fare"], 500)
                    speak("Не откликайся")
                    self.assertFalse(state["earnings"]["enabled"])

    def test_daily_events_question_in_main_demo_and_csv_shift(self):
        from voice.demo_api import run_demo
        from voice.rag.service import RagFact, YAKUTSK

        for shift in (0, 70736):
            session = str(uuid4())
            if shift:
                state = self.client.post("/api/demo/replay/", {"session": session, "shift_id": shift},
                                         content_type="application/json").json()["state"]
            else:
                state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]
            context = {"session": session, "request_id": uuid4(), "revision": state["revision"]}
            for facts in (None, [], [RagFact(None, "Спектакль", "Театр", "", "", None, None, None, 1)]):
                with self.subTest(shift=shift, facts=facts), patch("voice.demo_api.rag_service.retrieve", return_value=facts) as search, patch("voice.demo_api.datetime") as clock:
                    clock.now.return_value = datetime(2026, 12, 1, 12, tzinfo=YAKUTSK)
                    reply = run_demo(context, transcript="Какие события сегодня")
                    if facts:
                        self.assertEqual(reply["answer"], "Спектакль — Театр")
                    elif shift:
                        self.assertIn("Пример из демо", reply["answer"])
                    else:
                        self.assertIn("ЯСИА на 01.12.2026", reply["answer"])
                        self.assertIn("440Гц", reply["answer"])
                    if shift:
                        self.assertEqual(search.call_args.kwargs["event_clock"].date().isoformat(), state["replay"]["start"][:10])
                    self.assertEqual(reply["state"]["revision"], state["revision"])

    def test_catalog_starts_and_restores_the_selected_real_shift(self):
        catalog = self.client.get("/api/demo/replay/").json()
        self.assertTrue({70736, 65266, 34176}.issubset(row["shift_id"] for row in catalog))
        for row in catalog:
            payload = {"shift_id": row["shift_id"], "session": str(uuid4())}
            start = self.client.post("/api/demo/replay/", payload, content_type="application/json")
            self.assertEqual(start.status_code, 201)
            state = start.json()["state"]
            self.assertEqual(state["replay"]["shift_id"], row["shift_id"])
            self.assertTrue(state["visible"])
            self.assertTrue(all(key.isdecimal() for key in state["visible"]))
            again = self.client.post("/api/demo/replay/", payload, content_type="application/json")
            self.assertEqual(again.json()["state"]["replay"], state["replay"])
        with patch("voice.replay.archive_shift", return_value=None):
            self.assertEqual(self.client.post("/api/demo/replay/", {"shift_id": 9999999}).status_code, 404)

    def test_lookup_and_open_shift_outside_curated_catalog(self):
        meta = dict(shift_id=1, driver_id=592, start="2025-12-05 18:06:26", end="2025-12-05 23:51:46",
                    preview_end="2025-12-05 18:16:26", rides=8, earnings=3230)
        with patch("voice.replay.archive_shift", return_value=meta) as lookup:
            response = self.client.get("/api/demo/replay/", {"shift_id": "1"})
            self.assertEqual(response.json(), {**meta, "preview_start": meta["start"]})
            lookup.assert_called_once_with(1)
            with patch("voice.replay.archive_slice", return_value=({**meta, "end": meta["preview_end"]}, {}, [], [], [])):
                opened = self.client.post("/api/demo/replay/", {"shift_id": 1, "defer_start": True})
                self.assertEqual(opened.status_code, 201)
                shift = opened.json()["state"]["replay"]
                self.assertEqual((shift["shift_id"], shift["end"]), (1, meta["preview_end"]))
                self.assertIsNone(shift["started_at"])
                url = f'/api/demo/replay/{opened.json()["session"]}/'
                self.assertEqual(self.client.patch(url).status_code, 200)
                reloaded = self.client.get(url)
                self.assertEqual(reloaded.status_code, 200)
                self.assertEqual(reloaded.json()["state"]["visible"], [])

    def test_shift_lookup_reports_missing_unavailable_and_invalid_separately(self):
        from voice.replay import ArchiveUnavailable

        url = "/api/demo/replay/"
        self.assertEqual(self.client.get(url, {"shift_id": "abc"}).status_code, 400)
        with patch("voice.replay.archive_shift", return_value=None):
            self.assertEqual(self.client.get(url, {"shift_id": 999999}).status_code, 404)
        with patch("voice.replay.archive_shift", side_effect=ArchiveUnavailable):
            self.assertEqual(self.client.get(url, {"shift_id": 999999}).status_code, 503)
            self.assertEqual(self.client.get(url, {"shift_id": 70736}).status_code, 200)

    def test_demo_route_filter_persists_and_limits_voice_recommendations(self):
        session = str(uuid4())
        with patch("voice.demo_api.time.time", return_value=10000):
            state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]
            original = state["feed_ids"]

            state = self.client.post("/api/voice/answer/", {
                "transcript": "Сделай заказы по пути Петра Алексеева, 72.",
                "demo": dict(session=session, revision=state["revision"], request_id=str(uuid4())),
            }, content_type="application/json").json()["state"]
            self.assertEqual(state["feed_ids"], [])
            state = self.client.get(f"/api/demo/replay/{session}/").json()["state"]
            self.assertEqual(state["route_destination"]["name"], "улица Петра Алексеева, 72")
            result = self.client.post("/api/voice/answer/", {
                "transcript": "Какой заказ лучше взять?",
                "demo": dict(session=session, revision=state["revision"], request_id=str(uuid4())),
            }, content_type="application/json").json()
            self.assertEqual(result["answer"], "Подходящих заказов пока нет.")
            state = result["state"]
            state = self.client.post("/api/voice/answer/", {
                "transcript": "Убери фильтры, пожалуйста.",
                "demo": dict(session=session, revision=state["revision"], request_id=str(uuid4())),
            }, content_type="application/json").json()["state"]
            self.assertIsNone(state["route_destination"])
            self.assertEqual(state["feed_ids"], original)

    def test_city_lookup_from_home_demo_accepts_only_unambiguous_local_places(self):
        session = str(uuid4())
        with patch.dict("os.environ", {"DRIVEE_NOMINATIM_SEARCH_URL": ""}):
            state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]
            for address, expected in [
                ("Сокровищница Якутии", "улица Кирова, 12"),
                ("в Сокровищницу Якутии", "улица Кирова, 12"),
                ("Вилюйский переулок, дом один", "Вилюйский переулок, 1"),
                ("Вилюйский тракт, д. к1", "Вилюйский тракт, к1"),
                ("Вилюйский, 1", None),
                ("ул. 2-я Набережная, д. 1", "2-я Набережная улица, 1"),
                ("улица Притузова дом 10 корпус 1", "улица Притузова, 10 корпус 1"),
                ("улица Притузова дом 23 литера В", "улица Притузова, 23В"),
                ("Сайсары", None),
                ("район Сайсары", "Сайсары"),
                ("Москва, улица Кирова, 12", None),
                ("Л'Этуаль", None),
            ]:
                with self.subTest(address=address):
                    result = self.client.post("/api/demo/command/", dict(
                        session=session, revision=state["revision"], request_id=str(uuid4()),
                        action="route_lookup", text=address), content_type="application/json").json()
                    if expected:
                        self.assertEqual(result["state"]["route_destination"]["name"], expected)
                    else:
                        self.assertIn("Якутске", result["answer"])
                        self.assertEqual(result["state"]["route_destination"], state["route_destination"])
                    state = result["state"]

    def test_named_places_filter_pickup_dropoff_and_direction_in_home_demo(self):
        session = str(uuid4())
        with patch("voice.demo_api.time.time", return_value=10000):
            state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]
            for phrase, place, mode, include, exclude in [
                ("Найди заказы в 202-м микрорайоне", "micro202", "pickup", "114", "116"),
                ("Найди заказы в двести второй микрорайон", "micro202", "dropoff", "116", "114"),
                ("Покажи заказы в двести третьем микрорайоне", "micro203", "pickup", "116", "114"),
                ("Найди заказы в 203-й", "micro203", "dropoff", "114", "116"),
                ("Заказы у школы двадцать один", "school21", "pickup", "118", "119"),
                ("Заказы в школу 21", "school21", "dropoff", "119", "118"),
                ("Заказы из квартала труда", "truda", "pickup", "119", "118"),
                ("Заказы с высадкой у квартала труда", "truda", "dropoff", "118", "119"),
                ("Найди заказы по пути в Школу 21", "school21", "along", "107", "118"),
                ("Найди заказы по пути в Квартал труда", "truda", "along", "112", "119"),
                ("Ищи заказы по пути в 203-й микрорайон", "micro203", "along", "106", "116"),
                ("Покажи заказы в центре", "Центр", "pickup", "113", "104"),
                ("Найди заказы в центр", "Центр", "dropoff", "104", "113"),
                ("Найди заказы из Октябрьского", "Октябрьский", "pickup", "115", "105"),
            ]:
                with self.subTest(phrase=phrase):
                    state = self.client.post("/api/voice/answer/", {
                        "transcript": phrase, "demo": dict(session=session, revision=state["revision"],
                                                          request_id=str(uuid4())),
                    }, content_type="application/json").json()["state"]
                    self.assertEqual((state["route_destination"]["place"], state["route_destination"]["mode"]), (place, mode))
                    self.assertIn(include, state["feed_ids"])
                    self.assertNotIn(exclude, state["feed_ids"])

    def test_demo_voice_recommendation_holds_feed_price_across_refresh(self):
        session = str(uuid4())
        with patch("voice.demo_api.time.time", return_value=10000) as clock:
            state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]

            def speak(transcript, **context):
                nonlocal state
                response = self.client.post("/api/voice/answer/", {"transcript": transcript,
                    "demo": dict(session=session, revision=state["revision"], request_id=str(uuid4()), **context)},
                    content_type="application/json").json()
                state = response["state"]
                return response

            clock.return_value = 10029
            recommendation = speak("Какой заказ лучше взять?")
            key = recommendation["log_details"]["order_id"]
            fare = state["orders"][key]["fare"]
            clock.return_value = 10031
            accepted = speak("Прими")
            self.assertEqual(accepted["state"]["earnings"]["offer"], {"order": key, "price": fare})

    def test_voice_accepts_the_open_feed_card_over_a_recommendation(self):
        with patch("voice.demo_api.time.time", return_value=10000):
            for phrase in ("Бери", "Возьми"):
                session = str(uuid4())
                state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]
                def speak(text, **context):
                    return self.client.post("/api/voice/answer/", {
                        "transcript": text, "demo": dict(session=session, revision=state["revision"],
                                                         request_id=str(uuid4()), **context),
                    }, content_type="application/json").json()
                recommendation = speak("Какой заказ лучше взять?")
                state = recommendation["state"]
                selected = next(k for k in reversed(state["feed_ids"]) if k != recommendation["log_details"]["order_id"])
                response = speak(phrase, opened_feed_order=selected, opened_feed_fare=state["orders"][selected]["fare"])
                self.assertEqual(response["state"]["earnings"]["offer"]["order"], selected)

    def test_voice_counteroffer_uses_open_card_and_its_limit(self):
        with patch("voice.demo_api.time.time", return_value=10000):
            for order, amount, allowed in (("117", 600, False), ("117", 590, True), ("105", 600, True)):
                with self.subTest(order=order, amount=amount):
                    session = str(uuid4())
                    state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]
                    reply = self.client.post("/api/voice/answer/", {
                        "transcript": f"Предложи {amount} рублей",
                        "demo": {"session": session, "revision": state["revision"], "request_id": str(uuid4()),
                                 "opened_feed_order": order, "opened_feed_fare": state["orders"][order]["fare"]},
                    }, content_type="application/json").json()
                    offer = reply["state"]["earnings"]["offer"]
                    if allowed:
                        self.assertEqual(offer, {"order": order, "price": amount})
                    else:
                        self.assertIsNone(offer)
                        self.assertIn("Максимум 590", reply["answer"])

    def test_visible_card_controls_pickup_and_acceptance(self):
        with patch("voice.demo_api.time.time", return_value=10000) as clock:
            session = str(uuid4())
            state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]
            def speak(text, **context):
                nonlocal state
                reply = self.client.post("/api/voice/answer/", {
                    "transcript": text, "demo": dict(session=session, revision=state["revision"],
                                                      request_id=str(uuid4()), **context),
                }, content_type="application/json").json()
                state = reply["state"]
                return reply
            clock.return_value = 10029
            spoken = speak("Какой заказ лучше взять?")["log_details"]
            previous = dict(spoken_order=spoken["order_id"])
            opened = next(k for k in state["feed_ids"] if k not in (spoken["order_id"], "market"))
            card = dict(opened_feed_order=opened, opened_feed_fare=state["orders"][opened]["fare"], **previous)
            pickup = speak("Сколько до пассажира?", **card)
            self.assertEqual(pickup["log_details"]["order_id"], opened)
            self.assertIn(str(state["orders"][opened]["pickup_minutes"]), pickup["answer"])
            clock.return_value = 10031
            state = self.client.get(f"/api/demo/replay/{session}/").json()["state"]
            smart_id, = state["notification_ids"]
            self.assertNotIn(smart_id, (opened, spoken["order_id"]))
            smart = state["orders"][smart_id]
            context = dict(**card, shown_notice=smart_id, shown_notice_deadline=smart["notification_expires_at_ms"],
                           shown_notice_fare=smart["fare"])
            self.assertEqual(speak("Прими", **context)["state"]["earnings"]["offer"], {"order": smart_id, "price": smart["fare"]})

    def test_changed_card_fare_waits_for_fresh_consent(self):
        with patch("voice.demo_api.time.time", return_value=10000):
            for kind in ("feed", "notice"):
                session = str(uuid4())
                state = self.client.put(f"/api/demo/feed/{session}/").json()["state"]
                key = "market" if kind == "notice" else "105"
                item = state["orders"][key]
                fare = item["fare"]
                for shown_fare in (fare - 10, fare):
                    view = (dict(shown_notice=key, shown_notice_deadline=item["notification_expires_at_ms"], shown_notice_fare=shown_fare)
                            if kind == "notice" else dict(opened_feed_order=key, opened_feed_fare=shown_fare))
                    reply = self.client.post("/api/voice/answer/", {"transcript": "Прими", "demo": dict(
                        session=session, revision=state["revision"], request_id=str(uuid4()), **view,
                    )}, content_type="application/json").json()
                    state = reply["state"]
                    if shown_fare != fare:
                        self.assertIsNone(state["earnings"]["offer"])
                        self.assertIn(f"предлагает {fare}", reply["answer"])
                    else:
                        self.assertEqual(state["earnings"]["offer"], {"order": key, "price": fare})

    def test_main_demo_keeps_feed_after_notice_expiry_and_supports_counteroffers(self):
        session = str(uuid4())
        feed = f"/api/demo/feed/{session}/"
        snapshot = f"/api/demo/replay/{session}/"
        with patch("voice.demo_api.time") as clock, patch("voice.replay.time") as ticks:
            clock.time.return_value = ticks.time.return_value = 10000
            state = self.client.put(feed).json()["state"]
            opening = ["market", "theatre", *map(str, range(104, 122))]
            self.assertEqual(state["visible"], opening)
            pickups = [state["orders"][key]["pickup"] for key in opening]
            self.assertEqual(len(set(pickups)), len(opening))
            self.assertIn("Крестьянский рынок", pickups)
            self.assertIn("Аэропорт Якутск, терминал", pickups)
            self.assertEqual([(state["orders"][key]["passenger"], state["orders"][key]["fare"]) for key in opening[:6]],
                             [("Анна", 500), ("Иван", 620), ("Марина", 410), ("Алексей", 580), ("Саша", 390), ("Виктор", 540)])
            self.assertEqual(state["notification_ids"], ["market"])
            self.assertEqual(state["orders"]["market"]["notification_expires_at_ms"], 10020000)
            for key in opening:
                self.assertNotIn("feed_expires_at_ms", state["orders"][key])
            clock.time.return_value = ticks.time.return_value = 10016
            state = self.client.get(snapshot).json()["state"]
            self.assertEqual(state["visible"], opening)
            self.assertEqual(state["notification_ids"], ["market"])
            def command(action, **extra):
                nonlocal state
                reply = self.client.post("/api/demo/command/", {"session": session, "revision": state["revision"],
                    "request_id": str(uuid4()), "action": action, **extra}, content_type="application/json").json()
                state = reply["state"]
                return reply["answer"]
            self.assertIn("Максимум 650", command("bid", order="theatre", value=1000))
            self.assertIsNone(state["earnings"]["offer"])
            command("decline", order="theatre")
            clock.time.return_value = ticks.time.return_value = 10026
            state = self.client.get(snapshot).json()["state"]
            self.assertNotIn("201", state["feed_ids"])
            self.assertEqual(state["notification_ids"], [])
            clock.time.return_value = ticks.time.return_value = 10030
            state = self.client.put(feed).json()["state"]
            self.assertEqual(state["feed_ids"], ["201", "market", *opening[2:-1]])
            self.assertEqual(state["orders"]["201"]["pickup"], "Старый город, «Кружало»")
            self.assertEqual(state["orders"]["201"]["destination"], "Площадь Победы")
            self.assertIn("201", state["smart_order_ids"])
            self.assertEqual(state["orders"]["201"]["notification_expires_at_ms"], 10050000)
            self.assertEqual(state["orders"]["market"]["pickup_m"], 1080)
            self.assertNotIn("market", state["notification_ids"])
            command("bid", order="market", value=550)
            self.assertIn("подтвердил", command("earnings_step"))
            self.assertEqual((state["stage"], state["order"], state["price"]), ("pickup", "market", 550))
            command("arrive", order="market")
            command("start", order="market")
            command("finish", order="market")
            command("skip_rating", order="market")
            state = self.client.get(snapshot).json()["state"]
            self.assertEqual(state["completed_fares"]["market"], 550)
            self.assertEqual(state["completed_trips"]["market"]["pickup"], "ТЦ «Туймаада»")
            self.assertEqual(state["completed_trips"]["market"]["destination"], "Площадь Ленина")
            self.assertGreater(state["completed_trips"]["market"]["completed_at"], 0)

    def test_voice_and_feed_share_the_current_snapshot_and_notice_expiry(self):
        with TemporaryDirectory() as folder:
            write_replay_files(folder)
            with (patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}),
                  patch("voice.demo_api.time") as api_clock,
                  patch("voice.replay.time") as replay_clock,
                  patch("voice.demo_intent.get_openai_client") as model):
                api_clock.time.return_value = replay_clock.time.return_value = 10000
                reserved = self.client.post("/api/demo/replay/").json()
                timer_url = f"/api/demo/replay/{reserved['session']}/"
                timer = {"order": "102", "deadline": 10015000, "paused": True, "revision": 0}
                api_clock.time.return_value = replay_clock.time.return_value = 10002
                paused = self.client.post(timer_url, timer, content_type="application/json").json()["state"]
                self.assertEqual(paused["orders"]["102"]["fare_paused_at_ms"], 10002000)
                api_clock.time.return_value = replay_clock.time.return_value = 10015.5
                held = self.client.get(timer_url).json()["state"]
                self.assertEqual(held["visible"], ["102"])
                self.assertEqual(held["feed_ids"], [])
                resumed = self.client.post(timer_url, {**timer, "paused": False, "revision": paused["revision"]},
                                           content_type="application/json").json()["state"]
                self.assertEqual(resumed["orders"]["102"]["notification_expires_at_ms"], 10028500)
                api_clock.time.return_value = replay_clock.time.return_value = 10000
                opened = self.client.post("/api/demo/replay/")
                self.assertEqual(opened.status_code, 201)
                initial = opened.json()
                self.assertEqual(initial["state"]["visible"], ["102", "101"])
                self.assertEqual(initial["state"]["notification_ids"], ["102"])
                self.assertEqual(initial["state"]["feed_ids"], ["101"])
                self.assertNotIn("notification_expires_at_ms", initial["state"]["orders"]["101"])
                self.assertEqual(initial["state"]["orders"]["102"]["fare"], 525)
                self.assertEqual(initial["state"]["orders"]["102"]["notification_expires_at_ms"], 10015000)
                session = initial["session"]
                context = {"session": session, "revision": 0, "request_id": str(uuid4())}

                replay_clock.time.return_value = 10014.999
                active = self.client.get(f"/api/demo/replay/{session}/").json()["state"]
                self.assertEqual(active["orders"]["102"]["notification_expires_at_ms"], 10015000)
                replay_clock.time.return_value = 10015
                snapshot = self.client.get(f"/api/demo/replay/{session}/").json()["state"]
                self.assertEqual(snapshot["visible"], [])
                self.assertEqual(snapshot["notification_ids"], [])
                self.assertEqual(snapshot["revision"], 0)

                unavailable = self.client.post("/api/demo/command/", {
                    **context, "action": "accept", "order": "102", "expected_fare": 525,
                }, content_type="application/json").json()
                self.assertEqual(unavailable["state"]["stage"], "offer")
                self.assertEqual(unavailable["answer"], "Пока нет доступных заказов.")

                # The same order and price are still in the feed after its notice expires.
                replay_clock.time.return_value = 10016
                simultaneous = self.client.get(f"/api/demo/replay/{session}/").json()["state"]
                self.assertCountEqual(simultaneous["notification_ids"], ["101", "102"])
                self.assertEqual(simultaneous["smart_order_ids"], ["102", "101"])
                for key in simultaneous["notification_ids"]:
                    self.assertEqual(simultaneous["orders"][key]["notification_expires_at_ms"], 10031000)
                replay_clock.time.return_value = 10031
                late_click = self.client.post("/api/demo/command/", {
                    **context, "request_id": str(uuid4()), "revision": unavailable["state"]["revision"],
                    "action": "accept", "order": "101", "notification_expires_at_ms": 10031000,
                }, content_type="application/json").json()
                self.assertEqual(late_click["state"]["visible"], ["101"])
                self.assertEqual(late_click["state"]["orders"]["101"]["feed_started_at_ms"], 10023000)
                self.assertEqual(late_click["state"]["orders"]["101"]["feed_expires_at_ms"], 10038000)
                self.assertEqual(late_click["state"]["stage"], "offer")
                self.assertEqual(late_click["answer"], "Время отклика на уведомление истекло.")

                replay_clock.time.return_value = 10061
                context.update(revision=unavailable["state"]["revision"], request_id=str(uuid4()))
                recommendation = self.client.post("/api/voice/answer/", {
                    "demo": context, "transcript": "Найди выгодный заказ",
                }, content_type="application/json").json()
                self.assertEqual(recommendation["state"]["visible"], ["103"])
                self.assertEqual(recommendation["log_details"]["order_id"], "103")
                self.assertIn("500 рублей", recommendation["answer"])
                context.update(revision=recommendation["state"]["revision"], request_id=str(uuid4()))
                setup = self.client.post("/api/voice/answer/", {
                    "demo": context, "transcript": "Включи режим заработка",
                }, content_type="application/json").json()
                self.assertEqual(setup["state"]["earnings"]["suggested_fare"], 500)
                model.assert_not_called()


class ReplayVoiceCommandsTests(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        write_replay_files(folder)
        self.enterContext(patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}))
        self.enterContext(patch("voice.demo_api.time")).time.return_value = 10000
        self.enterContext(patch("voice.replay.time")).time.return_value = 10000
        opened = self.client.post("/api/demo/replay/").json()
        self.session, self.state = opened["session"], opened["state"]

    def turn(self, phrase=None, **context):
        demo = {"session": self.session, "revision": self.state["revision"], "request_id": str(uuid4()), **context}
        if phrase is None:
            response = self.client.post("/api/demo/command/", {**demo, "action": "earnings_step"}, content_type="application/json")
        else:
            response = self.client.post("/api/voice/answer/", {"demo": demo, "transcript": phrase}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.state = result["state"]
        return result["answer"]

    def test_voice_searches_for_orders_on_the_way_to_numbered_zone(self):
        self.assertEqual(self.turn("Найди заказы по пути в зону 22."), "Ищу заказы по пути в зону 22.")
        self.assertEqual(self.state["demand"]["action"], "demand_depart")
        self.assertEqual(self.state["demand"]["district"], "Зона 22")

    def test_voice_cancels_once_when_the_command_includes_a_reason(self):
        self.client.defaults["REMOTE_ADDR"] = "192.0.2.43"
        for phrase in ("Отмени заказ адрес неверный", "Отмени заказ дорога перекрыта"):
            with self.subTest(phrase=phrase):
                self.turn("Возьми первый", feed_order_ids=self.state["visible"])
                self.turn()
                self.assertEqual(self.turn(phrase, speech_overlap=True), "Слышу несколько голосов. Повторите команду, пожалуйста.")
                self.assertEqual(self.state["stage"], "pickup")
                self.assertEqual(self.turn(phrase), "Поездка отменена.")
                self.assertEqual(self.state["stage"], "offer")

    def test_voice_arrival_at_destination_goes_straight_to_rating(self):
        self.client.defaults["REMOTE_ADDR"] = "192.0.2.44"
        self.turn("Возьми первый", feed_order_ids=self.state["visible"])
        self.turn()
        self.turn("Я на месте")
        self.turn("Поехали")
        self.assertIn("Повторите команду", self.turn("Мы приехали", speech_overlap=True))
        self.assertEqual(self.state["stage"], "trip")
        self.assertEqual(self.turn("Мы приехали."), "Поездка завершена. Сколько звёзд поставить пассажиру?")
        self.assertEqual(self.state["stage"], "completed")

    def test_corrected_or_negated_trip_command_does_not_change_active_trip(self):
        self.client.defaults["REMOTE_ADDR"] = "192.0.2.45"
        self.turn("Возьми первый", feed_order_ids=self.state["visible"])
        self.turn()
        self.turn("Я на месте")
        self.turn("Поехали")
        for phrase in ("Не завершай поездку", "Заверши… нет, пока не надо",
                       "Не отменяй заказ", "Отмени заказ, нет, пассажир вышел"):
            with self.subTest(phrase=phrase):
                self.assertEqual(self.turn(phrase), "Поездку не меняю.")
                self.assertEqual(self.state["stage"], "trip")
                self.assertFalse(self.state.get("completed_fares"))
        self.assertEqual(self.turn("Сколько осталось до завершения поездки?"),
                         "Оставшееся время поездки сейчас недоступно.")
        self.assertEqual(self.state["stage"], "trip")
        self.turn("Закончи поездку")
        self.assertEqual(self.state["trip_prompt"], "finish")
        self.assertIn("Повторите команду", self.turn("Да", speech_overlap=True))
        self.assertEqual(self.state["stage"], "trip")
        self.assertFalse(self.state.get("completed_fares"))
        self.turn("Заверши поездку")
        fares = self.state["completed_fares"]
        self.assertTrue(fares)
        self.turn("Заверши поездку")
        self.assertEqual(self.state["completed_fares"], fares)

    def test_positions_follow_displayed_ids_and_never_substitute_another_order(self):
        self.assertEqual(self.state["visible"], ["102", "101"])
        self.turn("Пропусти второй заказ")
        self.assertEqual(self.state["visible"], ["102"])
        self.assertIn("недоступен", self.turn("Возьми первый", feed_order_ids=["101", "102"]))
        self.assertIn("нет", self.turn("Прими второй", feed_order_ids=["102"]))
        self.assertIsNone(self.state["earnings"]["offer"])
        self.turn("Возьми первый", feed_order_ids=["102"])
        self.assertEqual(self.state["earnings"]["offer"]["order"], "102")

    def test_shared_microphone_requires_new_turn_before_offer_or_acceptance(self):
        self.client.defaults["REMOTE_ADDR"] = "192.0.2.31"
        notice = {"shown_notice": "102", "shown_notice_deadline": 10015000}
        revision = self.state["revision"]
        for phrase in ("Ставь 550", "Погода сегодня хорошая. Бери.", "Прими заказ"):
            with self.subTest(phrase=phrase):
                self.assertIn("Повторите команду", self.turn(phrase, speech_overlap=True, **notice))
                self.assertIsNone(self.state["earnings"]["offer"])
                self.assertEqual(self.state["revision"], revision)
        self.turn("Ставь 550", **notice)
        self.assertEqual(self.state["earnings"]["offer"], {"order": "102", "price": 550})

    def test_shared_microphone_guards_resolved_action_and_cancel_reason(self):
        self.client.defaults["REMOTE_ADDR"] = "192.0.2.32"
        # A number alone completes a pending bid without an explicit order verb.
        self.turn("Предложи 500", smart_enabled=False)
        self.assertIn("Повторите команду", self.turn("Вторую заявку", speech_overlap=True, feed_order_ids=["101", "102"]))
        self.assertIsNone(self.state["earnings"]["offer"])
        self.turn("Возьми первый", feed_order_ids=["101"])
        self.turn()
        self.assertIn("Повторите команду", self.turn("Отмени поездку", speech_overlap=True))
        self.assertNotIn("trip_prompt", self.state)
        self.assertEqual(self.turn("Отмени поездку"), "Почему отменяете заказ?")
        self.assertEqual(self.turn("Не отменяй"), "Продолжаем поездку.")
        self.assertEqual(self.state["stage"], "pickup")
        self.turn("Отмени поездку")
        self.assertIn("Повторите команду", self.turn("Сломалась машина", speech_overlap=True))
        self.assertEqual(self.state["trip_prompt"], "cancel")
        self.turn("Сломалась машина")
        self.assertEqual(self.state["stage"], "offer")

    def test_quick_trip_commands_explain_what_the_driver_is_waiting_for(self):
        self.turn("Возьми первый", feed_order_ids=["101"])
        self.assertIn("Ждём подтверждения", self.turn("Я на месте"))
        self.assertEqual(self.state["stage"], "offer")
        self.turn()
        self.assertIn("Когда подъедешь", self.turn("Начни поездку"))
        self.assertEqual(self.state["stage"], "pickup")
        self.turn("Я на месте")
        self.assertIn("Прибытие уже отмечено", self.turn("Я на месте"))
        self.turn("Начни поездку")
        self.assertEqual(self.state["stage"], "trip")

    def test_district_notice_takes_precedence_over_old_feed_focus_while_busy(self):
        self.turn("Первый", feed_order_ids=["101"])
        district = dict(district_drive=True, enroute_order="102", shown_notice="102",
                        shown_notice_deadline=10015000, smart_enabled=False)
        self.assertIn("отправлен", self.turn("Бери", **district))
        self.assertEqual(self.state["earnings"]["offer"]["order"], "102")

    def test_position_in_bid_clarification(self):
        self.assertIn("номер", self.turn("Предложи 550", smart_enabled=False))
        self.turn("Вторую заявку", feed_order_ids=["101", "102"])
        self.assertEqual(self.state["earnings"]["offer"], {"order": "102", "price": 550})

    def test_bare_position_selects_visible_order_and_bare_accept_uses_focus(self):
        self.assertIn("450 рублей", self.turn("Второй", feed_order_ids=["102", "101"]))
        self.assertIsNone(self.state["earnings"]["offer"])
        self.turn("Бери")
        self.assertEqual(self.state["earnings"]["offer"], {"order": "101", "price": 450})

    def test_retry_of_spoken_450_keeps_original_bid_after_confirmation(self):
        self.turn("Первый", feed_order_ids=["101", "102"])
        context = {"session": self.session, "revision": self.state["revision"], "request_id": str(uuid4())}
        payload = {"demo": context, "transcript": "Ставь четыреста пятьдесят"}
        endpoint = "/api/voice/answer/"
        bid = self.client.post(endpoint, payload, content_type="application/json").json()
        self.assertEqual(bid["state"]["earnings"]["offer"], {"order": "101", "price": 450})
        self.state = bid["state"]
        self.turn()
        repeated = self.client.post(endpoint, payload, content_type="application/json").json()
        self.assertEqual(repeated["answer"], bid["answer"])
        self.assertEqual(repeated["log_details"], bid["log_details"])
        self.assertEqual((repeated["state"]["stage"], repeated["state"]["order"], repeated["state"]["price"]),
                         ("pickup", "101", 450))
        self.assertIsNone(repeated["state"]["earnings"]["offer"])

    def test_voice_uses_the_open_smart_order_and_rejects_a_bid_above_its_limit(self):
        notice = {"shown_notice": "102", "shown_notice_deadline": 10015000, "smart_enabled": True}
        self.assertIn("Максимум 600", self.turn("Ставь 900", **notice))
        self.assertIsNone(self.state["earnings"]["offer"])
        self.assertEqual(self.turn("Ставь 550", **notice), "Отклик отправлен. Ждём ответа пассажира.")
        self.assertEqual(self.state["earnings"]["offer"], {"order": "102", "price": 550})

    def test_voice_skip_closes_the_notice_without_declining_the_order(self):
        notice = {"shown_notice": "102", "shown_notice_deadline": 10015000, "smart_enabled": True}
        self.assertEqual(self.turn("Пропусти", **notice), "Пропустила уведомление.")
        self.assertIn("102", self.state["visible"])
        self.assertEqual(self.state["smart_order_ids"], [])

    def test_expired_popup_never_redirects_a_voice_bid_to_another_order(self):
        notice = {"shown_notice": "102", "shown_notice_deadline": 10012000, "smart_enabled": True}
        self.assertIn("истекло", self.turn("Ставь 550", **notice))
        self.assertIsNone(self.state["earnings"]["offer"])

    def test_expired_recommended_notice_never_redirects_a_bare_bid(self):
        self.client.defaults["REMOTE_ADDR"] = "192.0.2.46"
        notice = {"shown_notice": "102", "shown_notice_deadline": 10015000}
        answer = self.turn("Какой заказ лучше?", **notice)
        self.assertNotIn("102", answer)
        self.assertIn("Зона 21", answer)
        with patch("voice.replay.time.time", return_value=10015.5):
            self.assertIn("истекло", self.turn("Ставь 450"))
        self.assertIsNone(self.state["earnings"]["offer"])

    def test_only_enroute_card_counts_on_district_route(self):
        route = {"district_drive": True, "enroute_order": "101"}
        self.assertIn("нет", self.turn("Возьми вторую заявку", **route))
        self.turn("Возьми первый", **route)
        self.assertEqual(self.state["earnings"]["offer"]["order"], "101")

    def test_route_without_coordinates_vs_empty_feed(self):
        self.assertIn("номера зон", self.turn("Найди выгодный заказ по пути в Сайсары"))
        self.assertEqual(self.turn("Найди выгодный заказ"), "525 рублей. 6 минут с подачей. Зона 21.")
        self.turn("Пропусти первый")
        self.turn("Пропусти первый")
        self.assertEqual(self.turn("Найди выгодный заказ"), "Подходящих заказов пока нет.")

    def test_income_sums_agreed_fares_only_after_finishing(self):
        self.assertIn(" 0 ₽", self.turn("Сколько я заработал?"))
        self.turn("Ставь 550", smart_enabled=False)
        self.turn("Первый")
        self.turn()
        self.turn("Я на месте")
        self.turn("Поехали")
        self.assertIn(" 0 ₽", self.turn("Какой мой заработок за смену?"))
        self.turn("Закончи поездку")
        self.assertIn(" 0 ₽", self.turn("Сколько я заработал?"))
        self.assertEqual(self.turn("Заверши поездку"), "Поездка завершена. Сколько звёзд поставить пассажиру?")
        self.assertIn(" 550 ₽", self.turn("Сколько я заработала?"))
        self.turn("Пять звёзд")
        self.turn("Возьми первый")
        self.turn()
        self.turn("Я на месте")
        self.turn("Поехали")
        self.turn("Заверши поездку")
        self.turn("Пропусти оценку")
        self.assertIn(" 1000 ₽", self.turn("Сколько я заработал за смену?"))

    def test_existing_shift_uses_its_archive_total_including_zero(self):
        with patch("voice.replay.archive_shift", return_value={"earnings": 0}) as lookup, patch("voice.demo_api.reply_for_driver") as driver_history:
            self.assertEqual(self.turn("Сколько я заработал?"), "За завершённые поездки в демофрагменте — 0 ₽.")
            lookup.assert_not_called()
            self.assertEqual(self.turn("Покажи мой заработок за архивную смену"), "За архивную смену №70736 заработок составил 0 ₽.")
            lookup.assert_called_once_with(70736)
            driver_history.assert_not_called()
