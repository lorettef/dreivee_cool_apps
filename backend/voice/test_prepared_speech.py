import json
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase

from . import demand
from .demo_api import run_demo
from .demo_ride import ORDERS
from .prepared_speech import CATALOG, clip_url


@patch.dict("os.environ", {"FISH_AUDIO_MODEL": CATALOG["model"], "FISH_AUDIO_REFERENCE_ID": CATALOG["reference_id"]})
class PreparedSpeechTests(TestCase):
    @patch.dict("os.environ", {"OPENAI_API_KEY": "", "FISH_AUDIO_API_KEY": ""})
    def test_combined_bid_returns_prepared_audio_without_provider_keys(self):
        context = dict(session=uuid4(), request_id=uuid4(), revision=0)
        clarification = run_demo(context, transcript="Возьми заказ и ставь 620")
        self.assertIn("Какой заказ", clarification["answer"])
        self.assertEqual(clarification["audio_url"], clip_url(clarification["tts_text"]))

        context.update(request_id=uuid4(), revision=clarification["state"]["revision"])
        accepted = run_demo(context, transcript="У театра")
        self.assertEqual((accepted["state"]["order"], accepted["state"]["price"]), ("theatre", 620))
        self.assertEqual(accepted["audio_url"], clip_url(accepted["tts_text"]))
        self.assertEqual(run_demo(context, transcript="У театра"), accepted)

    async def test_voice_stream_and_json_retry_return_same_committed_clip(self):
        payload = {"transcript": "Включи режим заработка",
                   "demo": {"session": str(uuid4()), "request_id": str(uuid4()), "revision": 0}}
        url = "/api/voice/answer/"
        stream = await self.async_client.post(url, payload, content_type="application/json",
                                              headers={"accept": "application/json, text/event-stream"})
        self.assertEqual(stream.status_code, 200)
        self.assertEqual(stream["Content-Type"], "text/event-stream")
        body = b"".join([chunk async for chunk in stream.streaming_content]).decode()
        # A command must deliver the committed answer once, without an early speech event.
        frames = body.strip().split("\n\n")
        self.assertEqual(len(frames), 1)
        event, data = frames[0].splitlines()
        self.assertEqual(event, "event: answer")
        self.assertTrue(data.startswith("data: "))
        result = json.loads(data.removeprefix("data: "))
        self.assertTrue(result["state"]["earnings"]["configuring"])
        self.assertEqual(result["state"]["revision"], 1)
        self.assertEqual(result["audio_url"], clip_url(result["tts_text"]))
        retry = await self.async_client.post(url, payload, content_type="application/json")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json(), result)

    def test_rescheduled_event_speaks_new_time_and_clears_previous_clip(self):
        url = "/api/voice/answer/"
        demo = {"session": str(uuid4()), "request_id": str(uuid4()), "revision": 0}
        payload = {"transcript": "Покажи мероприятия", "demo": demo}
        first = self.client.post(url, payload, content_type="application/json").json()
        self.assertIn("audio_url", first)
        demo.update(request_id=str(uuid4()), revision=first["state"]["revision"])
        event = demand.EVENT_SCHEDULE["events"][first["state"]["demand"]["event_id"]]
        with patch.dict(event, endsAt=18 * 60 + 47):
            updated = self.client.post(url, payload, content_type="application/json").json()
        self.assertIn("18:47", updated["answer"])
        self.assertNotIn("audio_url", updated)
        self.assertNotIn("tts_text", updated)
        retry = self.client.post(url, payload, content_type="application/json").json()
        self.assertEqual(retry, updated)

    def test_committed_reply_rotates_but_retry_keeps_same_audio(self):
        ctx = dict(session=uuid4(), request_id=uuid4(), revision=0)
        stop = {"action": "earnings_stop"}
        first = run_demo(ctx, stop)
        self.assertEqual(first["audio_url"], clip_url(first["tts_text"]))
        self.assertEqual(run_demo(ctx, stop), first)
        second = run_demo({**ctx, "revision": 1, "request_id": uuid4()}, stop)
        self.assertEqual(first["answer"], second["answer"])
        self.assertNotEqual(first["audio_url"], second["audio_url"])
        self.assertEqual(second["audio_url"], clip_url(second["tts_text"]))

    def test_live_price_or_pickup_never_plays_fixture_audio(self):
        for change in [{"fare": 731}, {"pickup": "Другой адрес"}]:
            with self.subTest(change=change), patch.dict(ORDERS["market"], change):
                ctx = dict(session=uuid4(), request_id=uuid4(), revision=0)
                reply = run_demo(ctx, {"action": "accept", "order": "market"})
                self.assertIn(str(next(iter(change.values()))), reply["answer"])
                self.assertNotIn("audio_url", reply)
                self.assertNotIn("tts_text", reply)

    def test_quiet_step_and_different_voice_have_no_clip(self):
        ctx = dict(session=uuid4(), request_id=uuid4(), revision=0)
        quiet = run_demo(ctx, {"action": "earnings_step"})
        self.assertEqual(quiet["answer"], "")
        self.assertNotIn("audio_url", quiet)
        with patch.dict("os.environ", {"FISH_AUDIO_REFERENCE_ID": "another-voice"}):
            reply = run_demo({**ctx, "revision": 1, "request_id": uuid4()}, {"action": "earnings_stop"})
            self.assertNotIn("audio_url", reply)
