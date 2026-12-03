from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, close_old_connections, connections, transaction
from django.test import TransactionTestCase, skipUnlessDBFeature
from openai import APIConnectionError, OpenAI

from . import llm_service, synthesis, transcription
from .ai_budget import BudgetDenied, hooks
from .models import AIRequestBudget
from .rag.core import Document
from .rag import embeddings


@patch.dict("os.environ", {"DRIVEE_AI_LIVE_EGRESS": "1", "DRIVEE_AI_BUDGET_REQUIRED": "1"})
class AIRequestBudgetTests(TransactionTestCase):
    @patch.dict("os.environ", {"DJANGO_PRODUCTION": "1", "DRIVEE_AI_UNMETERED": "1",
                               "DRIVEE_AI_BUDGET_RUN": "", "DRIVEE_AI_BUDGET_REQUIRED": "0"})
    def test_explicit_unmetered_production_keeps_egress_and_destination_checks(self):
        sent = []

        def respond(request):
            sent.append(request.url.host)
            return httpx.Response(200)

        with httpx.Client(transport=httpx.MockTransport(respond), event_hooks=hooks("stt")) as client:
            self.assertEqual(client.post(transcription.STT_URL).status_code, 200)
            with self.assertRaises(BudgetDenied):
                client.get(transcription.MODEL_URL)
            with self.assertRaises(BudgetDenied):
                client.post("https://example.com/")
            for variable, value in (("DRIVEE_AI_LIVE_EGRESS", "0"), ("DJANGO_PRODUCTION", "0"),
                                    ("DRIVEE_AI_BUDGET_REQUIRED", "1")):
                with patch.dict("os.environ", {variable: value}), self.assertRaises(BudgetDenied):
                    client.post(transcription.STT_URL)
        self.assertEqual(sent, ["api.groq.com"])

    def opened(self, maximum, **limits):
        run = AIRequestBudget.objects.create(pk=uuid4(), maximum=maximum, limits=limits)
        env = patch.dict("os.environ", {"DRIVEE_AI_BUDGET_RUN": str(run.pk)})
        env.start()
        self.addCleanup(env.stop)
        return run

    @patch.dict("os.environ", {"GROQ_API_KEY": "mock", "STT_PROVIDER": "groq", "DEEPSEEK_API_KEY": "",
                               "OPENAI_API_KEY": "mock", "OPENAI_MODEL": "mock",
                               "OPENAI_BASE_URL": "https://api.openai.com/v1", "FISH_AUDIO_API_KEY": "mock",
                               "FISH_AUDIO_API_URL": "https://api.fish.audio/v1/tts",
                               "GROQ_STT_URL": transcription.STT_URL, "GROQ_STT_MODEL_URL": transcription.MODEL_URL})
    def test_provider_clients_admit_stt_llm_tts_embeddings_and_warmup(self):
        run = self.opened(7)
        sent = []

        def respond(request):
            sent.append((request.method, request.url.host, request.url.path))
            if request.method != "POST":
                return httpx.Response(200, json={"id": "mock"})
            if request.url.host == "api.groq.com":
                return httpx.Response(200, json={"text": "mock transcript"})
            if request.url.host == "api.fish.audio":
                return httpx.Response(200, content=b"mp3", headers={"Content-Type": "audio/mpeg"})
            if request.url.path.endswith("/embeddings"):
                return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0] * 256}]})
            return httpx.Response(200, json={"output": [
                {"type": "message", "content": [{"type": "output_text", "text": '{"text":"mock","tts_text":"mock"}'}]},
            ]})

        make_client = httpx.Client
        mock = httpx.MockTransport(respond)
        mock_httpx = SimpleNamespace(
            Client=lambda **kwargs: make_client(transport=mock, **kwargs),
            Timeout=httpx.Timeout,
            Limits=httpx.Limits,
        )
        with make_client(transport=mock, event_hooks=transcription.client.event_hooks) as stt, \
             make_client(transport=mock, event_hooks=synthesis.client.event_hooks) as tts, \
             patch.object(transcription, "client", stt), patch.object(synthesis, "client", tts), \
             patch.object(transcription, "last_activity", float("-inf")), patch.object(llm_service, "_client", None), \
             patch.object(llm_service, "httpx", mock_httpx), patch.object(embeddings, "httpx", mock_httpx), \
             patch.object(synthesis, "read_cached_audio", return_value=None):
            transcription.warm_transcription()
            synthesis.warm_synthesis()
            llm_service.warm_openai()
            self.assertEqual(transcription.transcribe(b"audio", "test.webm")["transcript"], "mock transcript")
            self.assertEqual(llm_service.generate_answer("mock", instructions="mock")["text"], "mock")
            records = embeddings.EmbeddingClient(dimensions=256).embed_documents([Document("1", "mock", "example")])
            self.assertEqual(records[0].vector, (1.0,) * 256)
            stream = synthesis.synthesize("mock")
            self.assertEqual(stream.first, b"mp3")
            stream.close()
            llm_service._client.close()
        run.refresh_from_db()
        self.assertEqual(len(sent), 7)
        self.assertEqual(run.used, 7)
        self.assertEqual(run.attempts, {"warmup": 3, "stt": 1, "llm": 1, "tts": 1, "embeddings": 1})

    def test_attempts_remain_charged_after_provider_error_stream_interrupt_and_retry(self):
        run = self.opened(3)
        sent = []

        def respond(request):
            sent.append(request.headers["X-Request-ID"])
            if len(sent) == 1:
                raise httpx.ReadTimeout("mock", request=request)
            return httpx.Response(500 if len(sent) == 2 else 200, content=b"mock")

        url = "https://api.fish.audio/v1/tts"
        headers = {"X-Request-ID": "repeated-id"}
        with httpx.Client(transport=httpx.MockTransport(respond), event_hooks=hooks("tts")) as client:
            with self.assertRaises(httpx.ReadTimeout):
                client.post(url, headers=headers)
            self.assertEqual(client.post(url, headers=headers).status_code, 500)
            with client.stream("POST", url, headers=headers):
                pass
            with self.assertRaises(BudgetDenied):
                client.post(url, headers=headers)
        run.refresh_from_db()
        self.assertEqual(sent, ["repeated-id"] * 3)
        self.assertEqual((run.used, run.attempts), (3, {"tts": 3}))

    def test_redirect_is_charged_to_original_component_and_blocked_before_dispatch(self):
        run = self.opened(3, stt=1)
        sent = []

        def redirect(request):
            sent.append(request.url.path)
            return httpx.Response(303, headers={"Location": "/redirected"})

        with httpx.Client(transport=httpx.MockTransport(redirect), event_hooks=hooks("stt"), follow_redirects=True) as client:
            with self.assertRaises(BudgetDenied):
                client.post("https://api.groq.com/first")
        run.refresh_from_db()
        self.assertEqual(sent, ["/first"])
        self.assertEqual(run.attempts, {"stt": 1})

    def test_zero_budget_blocks_egress_but_cached_speech_remains_available(self):
        run = self.opened(0)
        with httpx.Client(transport=httpx.MockTransport(lambda request: self.fail("unexpected dispatch")),
                          event_hooks=hooks("tts")) as client:
            with self.assertRaises(BudgetDenied):
                client.post("https://api.fish.audio/v1/tts")
        with patch.object(synthesis, "read_cached_audio", return_value=b"cached audio"):
            self.assertEqual(synthesis.synthesize("mock").first, b"cached audio")
        run.refresh_from_db()
        self.assertEqual((run.used, run.attempts), (0, {}))

    def test_sdk_retry_stops_at_transport_budget(self):
        run = self.opened(1)
        sent = []

        def respond(request):
            sent.append(request.method)
            return httpx.Response(500, headers={"Retry-After": "0.001"}, json={"error": {"message": "mock"}})

        with httpx.Client(transport=httpx.MockTransport(respond), event_hooks=hooks("llm")) as transport, \
             OpenAI(api_key="mock", base_url="https://api.openai.com/v1", http_client=transport, max_retries=1) as client:
            with self.assertRaises(APIConnectionError) as error:
                client.responses.create(model="mock", input="mock")
            self.assertIsInstance(error.exception.__cause__, BudgetDenied)
        run.refresh_from_db()
        self.assertEqual(sent, ["POST"])
        self.assertEqual(run.attempts, {"llm": 1})

    @patch.dict("os.environ", {"LLM_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "mock", "DEEPSEEK_MODEL": "deepseek-flash"})
    def test_deepseek_client_consumes_llm_quota_before_dispatch(self):
        run = self.opened(1)
        sent = []

        def respond(request):
            sent.append(request.url.host)
            return httpx.Response(200, json={"output": [
                {"type": "message", "content": [{"type": "output_text", "text": '{"text":"mock","tts_text":"mock"}'}]},
            ]})

        make_client = httpx.Client
        mock_httpx = SimpleNamespace(
            Client=lambda **kwargs: make_client(transport=httpx.MockTransport(respond), **kwargs),
            Timeout=httpx.Timeout,
            Limits=httpx.Limits,
        )
        with patch.object(llm_service, "_client", None), patch.object(llm_service, "httpx", mock_httpx):
            try:
                self.assertEqual(llm_service.generate_answer("mock")["text"], "mock")
                with self.assertRaises(llm_service.AssistantUnavailable) as error:
                    llm_service.generate_answer("mock")
                self.assertIsInstance(error.exception.__cause__.__cause__, BudgetDenied)
            finally:
                if llm_service._client is not None:
                    llm_service._client.close()
        run.refresh_from_db()
        self.assertEqual(sent, ["api.deepseek.com"])
        self.assertEqual((run.used, run.attempts), (1, {"llm": 1}))

    @patch.dict("os.environ", {"STT_PROVIDER": "vosk", "DRIVEE_AI_LIVE_EGRESS": "0"})
    def test_local_vosk_has_no_transport_charge(self):
        run = self.opened(1)
        result = {"transcript": "local transcript"}
        with patch.object(transcription, "transcribe_vosk", return_value=result) as vosk, \
             patch.object(transcription.client, "send", side_effect=AssertionError("unexpected dispatch")):
            self.assertEqual(transcription.transcribe(b"audio", "voice.webm"), result)
        vosk.assert_called_once_with(b"audio")
        run.refresh_from_db()
        self.assertEqual((run.used, run.attempts), (0, {}))

    @patch.dict("os.environ", {"DRIVEE_AI_BUDGET_RUN": "", "DRIVEE_AI_BUDGET_REQUIRED": "0"})
    def test_explicit_unlimited_mode_preserves_provider_checks(self):
        sent = []
        def respond(request):
            sent.append(request.url.host)
            return httpx.Response(200)
        with patch("voice.ai_budget.reserve", side_effect=AssertionError("unexpected budget lookup")), httpx.Client(
            transport=httpx.MockTransport(respond), event_hooks=hooks("stt"),
        ) as client:
            for _ in range(61):
                self.assertEqual(client.post("https://api.groq.com/").status_code, 200)
            with self.assertRaises(BudgetDenied):
                client.post("https://other.invalid/")
            with patch.dict("os.environ", {"DRIVEE_AI_LIVE_EGRESS": "0"}), self.assertRaises(BudgetDenied):
                client.post("https://api.groq.com/")
        self.assertEqual(len(sent), 61)

    def test_denials_leave_budget_intact(self):
        run = self.opened(5)
        with httpx.Client(transport=httpx.MockTransport(lambda request: self.fail("unexpected dispatch")),
                          event_hooks=hooks("stt")) as client:
            for variable, value in (("DRIVEE_AI_LIVE_EGRESS", "0"), ("DRIVEE_AI_BUDGET_RUN", ""),
                                    ("DRIVEE_AI_BUDGET_RUN", "bad"), ("DRIVEE_AI_BUDGET_RUN", str(uuid4()))):
                with self.subTest(variable=variable, value=value), patch.dict("os.environ", {variable: value}):
                    with self.assertRaises(BudgetDenied):
                        client.post("https://api.groq.com/")
            for url in ("http://api.groq.com/", "https://api.groq.com:80/", "https://api.openai.com/",
                        "https://api.groq.com@alternate.test/", "https://name:password@api.groq.com/"):
                with self.subTest(url=url), self.assertRaises(BudgetDenied):
                    client.post(url)
            with patch.object(AIRequestBudget.objects, "select_for_update", side_effect=OperationalError):
                with self.assertRaises(BudgetDenied):
                    client.post("https://api.groq.com/")
            with transaction.atomic(), self.assertRaises(BudgetDenied):
                client.post("https://api.groq.com/")
            call_command("ai_budget", "close", str(run.pk))
            with self.assertRaises(BudgetDenied):
                client.post("https://api.groq.com/")
        run.refresh_from_db()
        self.assertEqual(run.used, 0)
        with self.assertRaises(CommandError):
            call_command("ai_budget", "open", str(run.pk), total=15)

    @skipUnlessDBFeature("has_select_for_update")
    def test_workers_and_sessions_share_a_limit_but_independent_runs_do_not(self):
        run = self.opened(2)
        other = AIRequestBudget.objects.create(pk=uuid4(), maximum=1)
        barrier = Barrier(5)

        def send(session):
            close_old_connections()
            try:
                with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200)),
                                  event_hooks=hooks("stt")) as client:
                    barrier.wait(timeout=10)
                    try:
                        return client.post("https://api.groq.com/", headers={"X-Test-Session": session}).status_code
                    except BudgetDenied:
                        return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=5) as executor:
            statuses = list(executor.map(send, ["A", "B", "A", "B", "B"]))
        self.assertEqual(statuses.count(200), 2)
        self.assertEqual(statuses.count(None), 3)
        run.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((run.used, other.used), (2, 0))
        with patch.dict("os.environ", {"DRIVEE_AI_BUDGET_RUN": str(other.pk)}), httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200)), event_hooks=hooks("stt"),
        ) as client:
            self.assertEqual(client.post("https://api.groq.com/").status_code, 200)
        other.refresh_from_db()
        self.assertEqual(other.used, 1)
