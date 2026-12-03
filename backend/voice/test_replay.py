from pathlib import Path
from datetime import datetime
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase
from django.core.files.uploadedfile import SimpleUploadedFile


def write_replay_files(folder):
    root = Path(folder)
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
                clock.return_value = 10045
                step("finish", order="101")
                step("rate", order="101", value=5)
                step("earnings_step")
                self.assertEqual((state["stage"], state["order"]), ("pickup", "102"))
                self.assertEqual(state["ratings"], {"101": 5})
                step("cancel_trip", order="102")
                self.assertEqual(state["stage"], "offer")
                self.assertNotIn("102", state["completed_fares"])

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
                self.assertEqual(advice["answer"], "Предлагаю 600 рублей. Из зоны 21 в зону 28. Отправить?")
                self.assertEqual(advice["price_phrase"], "Предлагаю 600 рублей.")
                self.assertRegex(advice["price_audio_url"], r"^/voice/[0-9a-f]{24}\.mp3$")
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
                context["smart_enabled"] = driver("Начнём смену")["smart_enabled"]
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
            for source in ("feed", "notice", "expired", "voice", "first", "advice", "automatic"):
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
                        self.assertEqual(feed, {"order": "101", "bid": 450, "price_phrase": "Пассажир предлагает 450 рублей.",
                                                "answer": "Пассажир предлагает 450 рублей. Из зоны 20 в зону 29. Берём?"})
                        claim = self.client.post(url, {**params, "candidate": "101", "bid": 580, "candidate_deadline": deadline},
                                                 content_type="application/json").json()["claim"]
                        response = self.client.post("/api/voice/answer/", {"demo": {**context, "advice_claim": claim},
                                                    "transcript": "Да"}, content_type="application/json").json()
                    elif source in ("voice", "first"):
                        response = self.client.post("/api/voice/answer/", {
                            "demo": {**context, "feed_order_ids": ["101"], "shown_notice": "101", "shown_notice_deadline": deadline},
                            "transcript": "Бери" if source == "voice" else "Возьми первый"}, content_type="application/json").json()
                    elif source == "automatic":
                        configured = self.client.post("/api/voice/answer/", {"demo": context,
                            "transcript": "Откликайся сама от 560 рублей"}, content_type="application/json").json()
                        response = self.client.post("/api/demo/command/", {**context, "request_id": str(uuid4()),
                            "revision": configured["state"]["revision"], "action": "earnings_step", "destination_zone": 29},
                            content_type="application/json").json()
                    else:
                        if source == "expired":
                            clock.return_value = deadline / 1000
                        channel = {"from_feed": True} if source == "feed" else {"notification_expires_at_ms": deadline}
                        response = self.client.post("/api/demo/command/", {**context, **channel, "action": "accept",
                            "expected_fare": 450 if source == "feed" else 580, "order": "101"},
                            content_type="application/json").json()
                    offer = response["state"]["earnings"]["offer"]
                    if source == "expired":
                        self.assertIn("101", response["state"]["feed_ids"])
                        self.assertIsNone(offer)
                        self.assertEqual(response["answer"], "Время отклика на уведомление истекло.")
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
        DemoDriverPreferences.objects.create(pk=profile, conditions={"city_only": True})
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
                opened = self.client.post("/api/demo/replay/", {"shift_id": 1})
                self.assertEqual(opened.status_code, 201)
                shift = opened.json()["state"]["replay"]
                self.assertEqual((shift["shift_id"], shift["end"]), (1, meta["preview_end"]))
                self.assertEqual(self.client.get(f'/api/demo/replay/{opened.json()["session"]}/').status_code, 200)

    def test_shift_lookup_reports_missing_unavailable_and_invalid_separately(self):
        from voice.replay import ArchiveUnavailable

        url = "/api/demo/replay/"
        self.assertEqual(self.client.get(url, {"shift_id": "abc"}).status_code, 400)
        with patch("voice.replay.archive_shift", return_value=None):
            self.assertEqual(self.client.get(url, {"shift_id": 999999}).status_code, 404)
        with patch("voice.replay.archive_shift", side_effect=ArchiveUnavailable):
            self.assertEqual(self.client.get(url, {"shift_id": 999999}).status_code, 503)
            self.assertEqual(self.client.get(url, {"shift_id": 70736}).status_code, 200)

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
            for key in opening:
                self.assertNotIn("feed_expires_at_ms", state["orders"][key])
            clock.time.return_value = ticks.time.return_value = 10016
            state = self.client.get(snapshot).json()["state"]
            self.assertEqual(state["visible"], opening)
            self.assertEqual(state["notification_ids"], [])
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
            state = self.client.put(feed).json()["state"]
            self.assertEqual(state["feed_ids"], ["201", "market", *opening[2:-1]])
            self.assertEqual(state["orders"]["201"]["pickup"], "Старый город, «Кружало»")
            self.assertEqual(state["orders"]["201"]["destination"], "Площадь Победы")
            self.assertIn("201", state["smart_order_ids"])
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
        for phrase in ("Отмени заказ. Пассажир не вышел", "Отмени заказ потому что дорога перекрыта"):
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
        self.assertIn("номер", self.turn("Предложи 500", smart_enabled=False))
        self.turn("Вторую заявку", feed_order_ids=["101", "102"])
        self.assertEqual(self.state["earnings"]["offer"], {"order": "102", "price": 500})

    def test_bare_position_selects_visible_order_and_bare_accept_uses_focus(self):
        self.assertIn("450 рублей", self.turn("Второй", feed_order_ids=["102", "101"]))
        self.assertIsNone(self.state["earnings"]["offer"])
        self.turn("Бери", shown_notice="102", shown_notice_deadline=10015000)
        self.assertEqual(self.state["earnings"]["offer"], {"order": "101", "price": 450})

    def test_retry_of_spoken_400_keeps_original_bid_after_confirmation(self):
        self.turn("Первый", feed_order_ids=["101", "102"])
        context = {"session": self.session, "revision": self.state["revision"], "request_id": str(uuid4())}
        payload = {"demo": context, "transcript": "Ставь четыреста"}
        endpoint = "/api/voice/answer/"
        bid = self.client.post(endpoint, payload, content_type="application/json").json()
        self.assertEqual(bid["state"]["earnings"]["offer"], {"order": "101", "price": 400})
        self.state = bid["state"]
        self.turn()
        repeated = self.client.post(endpoint, payload, content_type="application/json").json()
        self.assertEqual(repeated["answer"], bid["answer"])
        self.assertEqual(repeated["log_details"], bid["log_details"])
        self.assertEqual((repeated["state"]["stage"], repeated["state"]["order"], repeated["state"]["price"]),
                         ("pickup", "101", 400))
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
        self.assertIn("координат", self.turn("Найди выгодный заказ по пути в Сайсары"))
        self.assertEqual(self.turn("Найди выгодный заказ"), "525 рублей. 6 минут с подачей. Зона 21.")
        self.turn("Пропусти первый")
        self.turn("Пропусти первый")
        self.assertEqual(self.turn("Найди выгодный заказ по пути в Сайсары"), "Подходящих заказов пока нет.")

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
            self.assertEqual(self.turn("Сколько я заработал?", driver_id=141), "За всю смену №70736 заработок составил 0 ₽.")
            self.assertEqual(self.turn("Покажи мой заработок за выбранную смену"), "За всю смену №70736 заработок составил 0 ₽.")
            lookup.assert_called_once_with(70736)
            driver_history.assert_not_called()
