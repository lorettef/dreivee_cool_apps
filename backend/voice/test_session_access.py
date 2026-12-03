from time import time
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase

from .models import AIRequestBudget, DemoRide
from .session_access import COOKIE, MAX_AGE
from .test_replay import DISTANCES


class ReplayOwnershipTests(TestCase):
    def setUp(self):
        self.owner = Client(REMOTE_ADDR="192.0.2.10")
        self.other = Client(REMOTE_ADDR="192.0.2.11")
        self.session = str(uuid4())
        self.replay = f"/api/demo/replay/{self.session}/"
        self.feed = f"/api/demo/feed/{self.session}/"
        self.assertEqual(self.owner.put(self.feed).status_code, 200)
        self.assertEqual(self.other.put(f"/api/demo/feed/{uuid4()}/").status_code, 200)

    def test_owner_can_resume_and_share_browser_cookie(self):
        tab = Client()
        tab.cookies.update(self.owner.cookies)
        first = self.owner.get(self.replay)
        second = tab.get(self.replay)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["state"]["revision"], second.json()["state"]["revision"])
        self.assertTrue(self.owner.cookies[COOKIE]["httponly"])

    def test_unrelated_browser_cannot_read_or_change_existing_session(self):
        before = DemoRide.objects.values("state", "revision").get(pk=self.session)
        self.assertEqual(self.other.get(self.replay).status_code, 404)
        self.assertEqual(self.other.patch(self.replay).status_code, 404)
        self.assertEqual(self.other.put(self.feed + f"?preference_profile={uuid4()}").status_code, 404)
        context = {"session": self.session, "revision": 0, "request_id": str(uuid4())}
        with patch("voice.demo_api.run_demo") as command, patch("voice.views.demo_events") as speech:
            for action in ("bid", "accept", "finish"):
                response = self.other.post("/api/demo/command/", {
                    **context, "action": action, "order": "market", "value": 500,
                }, content_type="application/json")
                self.assertEqual(response.status_code, 404)
            answer = self.other.post("/api/voice/answer/", {
                "transcript": "Предложи 500", "demo": context,
            }, content_type="application/json", headers={"accept": "application/json, text/event-stream"})
            self.assertEqual(answer.status_code, 404)
            command.assert_not_called()
            speech.assert_not_called()
        self.assertEqual(DemoRide.objects.values("state", "revision").get(pk=self.session), before)

    def test_expired_or_invalid_cookie_cannot_read_state(self):
        expired = Client()
        expired.cookies.update(self.owner.cookies)
        with patch("django.core.signing.time.time", return_value=time() + MAX_AGE + 1):
            self.assertEqual(expired.get(self.replay).status_code, 404)
        self.owner.cookies[COOKIE] = "invalid"
        self.assertEqual(self.owner.get(self.replay).status_code, 404)

    def test_foreign_origin_is_rejected_before_change(self):
        rejected = self.owner.put(self.feed, headers={"origin": "https://unrelated.example"})
        self.assertEqual(rejected.status_code, 403)

    def test_ownerless_existing_row_remains_private(self):
        DemoRide.objects.filter(pk=self.session).update(owner=None)
        self.assertEqual(self.owner.get(self.replay).status_code, 404)
        self.assertEqual(self.owner.put(self.feed).status_code, 404)
        self.assertIsNone(DemoRide.objects.get(pk=self.session).owner)

    def test_final_package_restart_remains_owner_scoped(self):
        endpoint = "/api/demo/replay/final/"
        upload = self.upload_final()
        self.assertEqual(upload.status_code, 201)
        session = upload.json()["session"]
        self.assertEqual(self.owner.patch(f"/api/demo/replay/{session}/").status_code, 200)
        self.assertEqual(self.other.post(endpoint, {"source_session": session}).status_code, 404)
        self.assertEqual(self.other.post(endpoint, {"session": session}).status_code, 404)
        restart = self.owner.post(endpoint, {"source_session": session})
        self.assertEqual(restart.status_code, 201)
        self.assertNotEqual(restart.json()["session"], session)

    def upload_final(self):
        uploads = {
            "zone_distances": DISTANCES,
            "feed_snapshots": b"ts,order_ids,pickup_m\n2025-12-01 07:00:00,101,300\n",
            "smart_notifications": b"sent_ts,order_id,pickup_m,price\n",
            "orders": (b"order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"
                       b"101,2025-12-01 06:59:59,2,3,500,500,180\n"),
        }
        return self.owner.post("/api/demo/replay/final/", {
            name: SimpleUploadedFile(name + ".csv", value) for name, value in uploads.items()
        })

    def test_operator_arm_is_owned_and_consumed_once_before_stt(self):
        run = uuid4()
        AIRequestBudget.objects.create(pk=run, maximum=3)
        recording = str(uuid4())
        with (
            patch.dict("os.environ", {"DRIVEE_QA_MANUAL_VOICE": "1", "DRIVEE_AI_BUDGET_RUN": str(run)}),
            patch("voice.views.upload_needs_caution", return_value=False),
            patch("voice.views.transcribe_async", return_value={
                "model": "mock", "transcript": "Предложи 500", "stt_latency_ms": 0,
            }) as stt,
        ):
            self.assertEqual(self.upload_final().status_code, 201)
            for path in ("driver/", "assistant/", "assistant/stream/"):
                self.assertEqual(self.owner.post("/api/voice/" + path).status_code, 403)

            def submit(client):
                return client.post("/api/voice/transcribe/", {
                    "audio": SimpleUploadedFile("voice.webm", b"fixture", content_type="audio/webm"),
                }, headers={"X-Voice-Recording": recording, "X-Voice-Source": "manual"})

            self.assertEqual(submit(self.owner).status_code, 409)
            call_command("ai_budget", "arm", str(run))
            self.assertEqual(submit(self.other).status_code, 503)
            self.assertEqual(submit(self.owner).status_code, 200)
            self.assertEqual(submit(self.owner).status_code, 409)
            stt.assert_awaited_once()
