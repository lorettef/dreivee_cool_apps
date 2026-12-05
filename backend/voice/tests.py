import json
import os
from unittest.mock import Mock, patch
from types import SimpleNamespace
from contextlib import nullcontext
from uuid import uuid4

from django.core.cache.backends.locmem import LocMemCache
from django.test import SimpleTestCase, TestCase

from .demo_api import run_demo
from .demo_intent import first_phrase, stream_reply
from .llm_service import parse_reply
from .models import DemoRide
from .views import VoiceTranscriptionThrottle, assistant_answer


@patch.dict(os.environ, {"DRIVEE_QA_MANUAL_VOICE": "0"})
class VoiceRateLimitTests(SimpleTestCase):
    def test_voice_routes_only_throttle_when_enabled(self):
        routes = (
            ("transcribe", {}, "multipart/form-data", 10),
            ("driver", {}, "multipart/form-data", 10),
            ("synthesize", {}, "application/json", 10),
            ("answer", {}, "application/json", 10),
            ("answer", {"demo": {}}, "application/json", 60),
        )
        for enabled in (False, True):
            with self.settings(VOICE_RATE_LIMITS_ENABLED=enabled):
                for route, body, content_type, limit in routes:
                    case = (enabled, route, limit)
                    with self.subTest(case=case), patch.object(
                        VoiceTranscriptionThrottle, "cache", LocMemCache(str(case), {})
                    ):
                        url = f"/api/voice/{route}/"
                        kwargs = {"content_type": content_type} if content_type == "application/json" else {}
                        for _ in range(limit):
                            self.assertEqual(self.client.post(url, body, **kwargs).status_code, 400)
                        response = self.client.post(url, body, **kwargs)
                        self.assertEqual(response.status_code, 429 if enabled else 400)


@patch.dict(os.environ, {"OPENAI_API_KEY": "test-key", "OPENAI_MODEL": "gpt-6-luna", "LLM_PROVIDER": "openai"})
@patch("voice.llm_service.get_openai_client")
class AssistantReplyTests(SimpleTestCase):
    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key", "LLM_PROVIDER": "auto"})
    def test_deepseek_reply_accepts_prose_before_json(self, openai):
        create = openai.return_value.responses.create
        create.return_value.output_text = (
            'Короткая подача экономит время.\n\n'
            '{"text": "Меньше времени на подачу.", "tts_text": "Быстрее подъедешь."}'
        )

        self.assertEqual(assistant_answer("Почему короткая подача выгоднее?"), {
            "answer": "Меньше времени на подачу.",
            "tts_text": "Быстрее подъедешь.",
            "status": "ok",
        })

    def test_returns_separate_text_and_speech(self, openai):
        create = openai.return_value.responses.create
        create.return_value.output_text = json.dumps({
            "text": "Подача — 800 м.",
            "tts_text": "[спокойно] Подача — восемьсот метров.",
        })

        self.assertEqual(assistant_answer("Далеко подавать?"), {
            "answer": "Подача — 800 м.",
            "tts_text": "Подача — восемьсот метров.",
            "status": "ok",
        })
        output_format = create.call_args.kwargs["text"]["format"]
        self.assertEqual(create.call_args.kwargs["model"], "gpt-6-luna")
        self.assertEqual(create.call_args.kwargs["reasoning"], {"effort": "none"})
        self.assertTrue(output_format["strict"])
        self.assertEqual(output_format["schema"]["required"], ["text", "tts_text"])

    def test_invalid_reply_uses_existing_fallback(self, openai):
        create = openai.return_value.responses.create
        for output in (
            "Обычная строка",
            '{"text": "Есть ответ"}',
            '{"text": "Есть ответ", "tts_text": " "}',
            '{"text": "Есть ответ", "tts_text": null}',
            '{"text": "Есть ответ", "tts_text": "Озвучка", "extra": "Лишнее поле"}',
        ):
            with self.subTest(output=output):
                create.return_value.output_text = output
                self.assertEqual(assistant_answer("Есть заказы?"), {
                    "answer": "Сейчас не могу ответить. Попробуй ещё раз.",
                    "status": "partial",
                })


class ProgressiveReplyTests(SimpleTestCase):
    def test_long_model_reply_is_preserved_in_chat_and_speech(self):
        text = "На короткой подаче ты тратишь меньше времени и топлива и быстрее берёшь новый заказ."
        reply = {"tts_text": text, "text": text}
        output = json.dumps(reply, ensure_ascii=False)
        self.assertEqual(parse_reply(output), reply)
        self.assertEqual(first_phrase(output), text)

    def test_partial_json_is_spoken_once_before_final_response(self):
        client = Mock()
        drained = []
        def events():
            for delta in ('{"tts_text":"Он сказал: \\', '"Привет\\"!', ' В пути.', '","text":"Привет"}'):
                yield SimpleNamespace(type="response.output_text.delta", delta=delta)
            yield SimpleNamespace(type="response.completed", response="complete")
            drained.append(True)
        client.responses.create.return_value = nullcontext(events())
        stream = stream_reply(client, {})
        self.assertEqual(next(stream), ("speech", {"text": 'Он сказал: "Привет"!'}))
        with self.assertRaises(StopIteration) as done:
            next(stream)
        self.assertEqual(done.exception.value, "complete")
        self.assertEqual(drained, [True])

    def test_partial_command_arguments_are_never_spoken(self):
        client = Mock()
        events = [SimpleNamespace(type="response.function_call_arguments.delta", delta='{"action":"accept"}'),
                  SimpleNamespace(type="response.completed", response="command")]
        client.responses.create.return_value = nullcontext(events)
        self.assertEqual(list(stream_reply(client, {})), [])


class DemoRideTests(TestCase):
    @patch("voice.demo_intent.get_openai_client")
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test", "OPENAI_MODEL": "test"})
    def test_demo_keeps_speech_separate_on_retry(self, openai):
        create = openai.return_value.responses.create
        create.return_value.status = "completed"
        create.return_value.output = []
        create.return_value.output_text = json.dumps({"text": "Цена 500 ₽.", "tts_text": "Цена пятьсот рублей."})
        context = dict(session=uuid4(), revision=0, request_id=uuid4())
        first = run_demo(context, transcript="Сколько стоит поездка?")
        self.assertEqual(first["answer"], "Цена 500 ₽.")
        self.assertEqual(first["tts_text"], "Цена пятьсот рублей.")
        self.assertEqual(run_demo(context, transcript="Сколько стоит поездка?"), first)
        create.assert_called_once()

    def setUp(self):
        self.session = uuid4()
        self.revision = 0

    def turn(self, text):
        context = dict(session=self.session, revision=self.revision, request_id=uuid4())
        result = run_demo(context, transcript=text)
        self.revision = result["state"]["revision"]
        return result["state"]

    @patch.dict(os.environ, {"OPENAI_API_KEY": ""})
    def test_recommendation_arrival_rating_and_explicit_second_order(self):
        self.turn("Какой заказ лучше?")
        self.assertEqual(self.turn("Бери его")["order"], "market")
        self.turn("Скажи пассажиру, что я на месте")
        self.assertEqual(self.turn("Отправь")["messages"][0]["text"],
                         "Здравствуйте! Я на месте. У главного входа в ТЦ «Туймаада».")
        self.turn("Я на месте")
        self.assertEqual(self.turn("Я на месте")["stage"], "waiting")
        self.assertEqual(self.turn("Начни поездку")["stage"], "trip")
        self.assertEqual(self.turn("Закончи поездку")["trip_prompt"], "finish")
        self.assertEqual(self.turn("Нет")["stage"], "trip")
        self.assertEqual(self.turn("Заверши поездку")["stage"], "completed")
        self.assertEqual(self.turn("Четыре звезды")["ratings"], {"market": 4})
        self.assertEqual(self.turn("Предложи Ивану 650")["price"], 650)
        self.turn("Я на месте")
        self.turn("Начинай поездку")
        self.turn("Заверши поездку")
        self.assertEqual(self.turn("Пропусти оценку")["ratings"], {"market": 4})

    def test_cancel_prompt_shared_with_buttons_and_stale_reason_ignored(self):
        self.turn("Прими заказ у театра")
        def context():
            return dict(session=self.session, revision=self.revision, request_id=uuid4())

        opened = run_demo(context(), cmd={"action": "request_cancel", "order": "theatre"})["state"]
        self.assertEqual(opened["trip_prompt"], "cancel")
        self.revision = opened["revision"]
        self.assertEqual(self.turn("Да")["stage"], "pickup")
        stale = context()
        self.assertNotIn("trip_prompt", self.turn("Отмена"))
        retry = run_demo(stale, transcript="Неверный адрес")["state"]
        self.assertEqual(retry["stage"], "pickup")
        self.assertNotIn("theatre", DemoRide.objects.get(pk=self.session).state.get("cancellation_reasons", {}))
        self.turn("Отмени поездку")
        self.assertEqual(self.turn("Причина отмены: дорога закрыта")["stage"], "offer")
        self.assertEqual(DemoRide.objects.get(pk=self.session).state["cancellation_reasons"],
                         {"theatre": "дорога закрыта"})

    def test_named_cancellation_reason_closes_only_active_order(self):
        self.turn("Какой заказ лучше?")
        self.turn("Бери его")
        self.turn("Я на месте")
        self.assertEqual(self.turn("Отмени заказ")["trip_prompt"], "cancel")
        state = self.turn("Машина сломалась.")
        self.assertEqual(state["stage"], "offer")
        self.assertEqual(DemoRide.objects.get(pk=self.session).state["cancellation_reasons"], {"market": "Сломалась машина"})
        self.assertNotIn("trip_prompt", state)
        self.assertNotIn("market", state.get("completed_fares", {}))

    def test_clarify_target_and_reject_stale_turn(self):
        self.assertEqual(self.turn("Прими заказ")["stage"], "offer")
        self.assertEqual(self.turn("У театра")["order"], "theatre")
        old = dict(session=self.session, revision=self.revision, request_id=uuid4())
        self.turn("Я на месте")
        stale = run_demo(old, transcript="Начни поездку")
        self.assertEqual(stale["state"]["stage"], "waiting")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "test", "OPENAI_MODEL": "test"})
    @patch("voice.demo_intent.get_openai_client")
    def test_tool_call_and_idempotent_confirmation(self, openai):
        response = openai.return_value.responses.create.return_value
        response.status = "completed"
        response.output = [SimpleNamespace(type="function_call", name="orders_accept",
                           arguments='{"order":"market"}')]
        self.turn("Возьми мне, пожалуйста, тот, где Анна")
        self.turn("Напиши пассажиру: Буду у входа")
        context = dict(session=self.session, revision=self.revision, request_id=uuid4())
        result = run_demo(context, transcript="Отправь")
        replay = run_demo(context, transcript="Отправь")
        self.assertEqual(result, replay)
        self.assertEqual(len(replay["state"]["messages"]), 1)
