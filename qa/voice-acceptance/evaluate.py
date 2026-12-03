"""Reproducible provider-mocked command evaluation using QA Django routing and persisted state."""
import json
import os
import resource
import time
from math import ceil
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from voice import demo_api
from voice.demo_ride import initial_state
from voice.llm_service import AssistantUnavailable
from voice.models import DemoRide
from voice.synthesis import SpeechSynthesisError
from voice.transcription import TranscriptionError


TURNS = (
    ("recommend", "Какой заказ лучше?", "recommend", {"stage": "offer", "focus": "market"}, {}),
    ("take", "Бери его", "accept", {"stage": "pickup", "order": "market", "price": 500}, {}),
    ("arrive", "Я на месте", "arrive", {"stage": "waiting", "order": "market"}, {}),
    ("start", "Начни поездку", "start", {"stage": "trip"}, {}),
    ("finish_prompt", "Заверши поездку", "request_finish", {"stage": "trip", "trip_prompt": "finish"}, {}),
    ("finish_decline", "Нет", "dismiss_trip_prompt", {"stage": "trip"}, {}),
    ("finish_again", "Заверши поездку", "request_finish", {"stage": "trip", "trip_prompt": "finish"}, {}),
    ("finish_confirm", "Да", "finish", {"stage": "completed"}, {}),
    ("rate", "Четыре звезды", "rate", {"stage": "offer", "ratings": {"market": 4}}, {}),
    ("counteroffer", "Предложи Ивану 650", "bid", {"stage": "pickup", "order": "theatre", "price": 650}, {}),
)


def latency(values):
    ordered = sorted(values)
    return {f"p{p}": round(ordered[ceil(len(ordered) * p / 100) - 1], 3) for p in (50, 95, 99)}


@patch.dict(os.environ, {"OPENAI_API_KEY": "mock", "OPENAI_MODEL": "mock"})
class VoiceAcceptance(TestCase):
    @patch("httpx.Client.send", side_effect=AssertionError("unexpected external HTTP call"))
    @patch("httpx.AsyncClient.send", side_effect=AssertionError("unexpected external async HTTP call"))
    def test_speech_pipeline_and_persisted_state(self, async_send, send):
        cpu = time.process_time()
        observations = []
        seen = []
        addresses = {}
        phase = {}
        commit = demo_api.commit_demo
        interpret = demo_api.interpret
        apply = demo_api.apply_command

        def capture(ride, context, cmd, *args, **kwargs):
            seen.append((cmd or {}).get("action"))
            return commit(ride, context, cmd, *args, **kwargs)

        def capture_intent(*args, **kwargs):
            start = time.perf_counter_ns()
            try:
                return (yield from interpret(*args, **kwargs))
            finally:
                phase["intent_ms"] = round((time.perf_counter_ns() - start) / 1e6, 3)

        def capture_action(*args, **kwargs):
            start = time.perf_counter_ns()
            try:
                return apply(*args, **kwargs)
            finally:
                phase["action_ms"] = round((time.perf_counter_ns() - start) / 1e6, 3)

        def scenario(ride, case, phrase, intent, expected, context=None, *, mocked_model=False):
            seen.clear()
            phase.clear()
            remote = addresses.setdefault(ride.pk, f"192.0.2.{len(addresses) + 1}")
            started = time.perf_counter_ns()
            with (
                patch("voice.views.upload_needs_caution", return_value=bool((context or {}).get("speech_overlap"))),
                patch("voice.views.transcribe_async", return_value={"transcript": phrase, "model": "mock", "stt_latency_ms": 0}),
            ):
                upload = self.client.post("/api/voice/transcribe/", {
                    "audio": SimpleUploadedFile("voice.wav", b"RIFF-mock", content_type="audio/wav"),
                }, REMOTE_ADDR=remote)
            self.assertEqual(upload.status_code, 200, upload.content)
            stt_done = time.perf_counter_ns()
            transcript = upload.json()
            reply = self.client.post("/api/voice/answer/", {"transcript": transcript["transcript"], "demo": {
                "session": str(ride.pk), "revision": ride.revision, "request_id": str(uuid4()), **(context or {}),
            }}, content_type="application/json", REMOTE_ADDR=remote)
            answer_done = time.perf_counter_ns()
            self.assertEqual(reply.status_code, 200, reply.content)
            result = reply.json()
            ride.refresh_from_db()
            actual = {field: ride.state.get(field) for field in expected}
            match = actual == expected
            observed = seen[-1] if seen else None
            observations.append({
                "case": case, "transcript": phrase, "intent": observed,
                "intent_matches": observed == intent, "state_matches": match,
                "expected": expected, "persisted": actual, "mocked_model": mocked_model,
                "stt_handler_ms": round((stt_done - started) / 1e6, 3),
                "answer_handler_ms": round((answer_done - stt_done) / 1e6, 3),
                **phase,
            })
            return result

        with (
            patch.object(demo_api, "commit_demo", side_effect=capture),
            patch.object(demo_api, "interpret", side_effect=capture_intent),
            patch.object(demo_api, "apply_command", side_effect=capture_action),
            patch("voice.demo_intent.get_openai_client") as llm,
        ):
            ride = DemoRide.objects.create(pk=uuid4(), state=initial_state())
            for case, phrase, intent, expected, context in TURNS:
                scenario(ride, case, phrase, intent, expected, context)
            llm.assert_not_called()
            ambiguous = DemoRide.objects.create(pk=uuid4(), state=initial_state())
            scenario(ambiguous, "clarify", "Прими заказ", "accept", {"stage": "offer", "order": None})
            scenario(ambiguous, "clarification_resolved", "У театра", "accept", {"stage": "pickup", "order": "theatre"})
            overlap = DemoRide.objects.create(pk=uuid4(), state={**initial_state(), "focus": "market"})
            scenario(overlap, "overlap", "Ставь 500", None, {"stage": "offer", "price": 0}, {"speech_overlap": True})
            paused = DemoRide.objects.create(pk=uuid4(), state={**initial_state(), "focus": "market", "work_state": "paused"})
            result = scenario(paused, "paused", "Какой заказ лучше?", "recommend", {"price": 0, "work_state": "paused"})
            self.assertNotEqual(result.get("log_details", {}).get("action"), "recommend")
            llm.assert_not_called()
            call = SimpleNamespace(type="function_call", name="orders_bid", call_id="mock-1",
                                   arguments='{"order":"market","value":450}')
            llm.return_value.responses.create.return_value = SimpleNamespace(status="completed", output=[call], output_text="")
            complex_ride = DemoRide.objects.create(pk=uuid4(), state=initial_state())
            scenario(complex_ride, "complex_mock", "Обсуди с пассажиром компромиссную сумму за поездку", "bid",
                     {"stage": "pickup", "order": "market", "price": 450}, mocked_model=True)
            llm.return_value.responses.create.assert_called_once()
            budget = llm.return_value.responses.create.call_args.kwargs
            self.assertLessEqual(budget["max_output_tokens"], 650)
            with patch("voice.demo_intent.get_openai_client", side_effect=AssistantUnavailable("mock unavailable")):
                failed = DemoRide.objects.create(pk=uuid4(), state=initial_state())
                reply = scenario(failed, "llm_unavailable", "Что скажешь о необычной ситуации?", None,
                                 {"stage": "offer", "order": None}, mocked_model=True)
                self.assertEqual(reply["status"], "partial")

        with (
            patch("voice.views.transcribe_async", side_effect=TranscriptionError("mock outage")),
            patch("voice.views.upload_needs_caution", return_value=False),
        ):
            stt_error = self.client.post("/api/voice/transcribe/", {
                "audio": SimpleUploadedFile("voice.wav", b"RIFF-mock", content_type="audio/wav"),
            })
        with patch("voice.views.synthesize", side_effect=SpeechSynthesisError("mock outage")):
            tts_error = self.client.post("/api/voice/synthesize/", {"text": "Тест"}, content_type="application/json")
        self.assertEqual((stt_error.status_code, tts_error.status_code), (502, 502))
        total = len(observations)
        print(json.dumps({
            "observations": observations, "intent_matches": sum(row["intent_matches"] for row in observations),
            "state_matches": sum(row["state_matches"] for row in observations), "turns": total,
            "stt_handler": latency([row["stt_handler_ms"] for row in observations]),
            "answer_handler": latency([row["answer_handler_ms"] for row in observations]),
            "intent_handler": latency([row["intent_ms"] for row in observations if "intent_ms" in row]),
            "action_handler": latency([row["action_ms"] for row in observations if "action_ms" in row]),
            "stt_error": 502, "tts_error": 502, "external_requests": async_send.call_count + send.call_count,
            "mock_model_output_token_limit": budget["max_output_tokens"],
            "cpu_seconds": round(time.process_time() - cpu, 3),
            "rss_high_water_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        }, ensure_ascii=False))
        self.assertTrue(all(row["state_matches"] for row in observations))
        self.assertTrue(all(row["intent_matches"] for row in observations))
