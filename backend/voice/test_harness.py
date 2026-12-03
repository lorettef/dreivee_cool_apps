import json
import os
from types import SimpleNamespace
from contextlib import nullcontext
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase

from .demo_api import demo_events, run_demo
from .demo_intent import can_confirm_early, first_phrase
from .demo_ride import initial_state
from .harness import ObservationTool
from .models import DemoRide


def tool_call(name, arguments="{}", call_id="call_1"):
    call = SimpleNamespace(type="function_call", name=name, call_id=call_id, arguments=arguments)
    return SimpleNamespace(status="completed", output=[call], output_text="")


@patch.dict(os.environ, {"OPENAI_API_KEY": "test", "OPENAI_MODEL": "test"})
@patch("voice.demo_intent.get_openai_client")
class HarnessTests(TestCase):
    def setUp(self):
        self.context = dict(session=uuid4(), revision=0, request_id=uuid4())

    def turn(self):
        return run_demo(self.context, transcript="Что сейчас доступно?")

    def test_generic_model_refusal_becomes_pickup_hint(self, openai):
        DemoRide.objects.create(pk=self.context["session"], state={**initial_state(), "stage": "pickup", "order": "market"})
        output = json.dumps({"text": "На этом этапе команда недоступна.",
                             "tts_text": "[дружелюбно] На этом этапе команда недоступна."}, ensure_ascii=False)
        openai.return_value.responses.create.return_value = SimpleNamespace(status="completed", output=[], output_text=output)
        self.assertIsNone(first_phrase(json.dumps({"tts_text": "[дружелюбно] На этом этапе команда недоступна."},
                                                  ensure_ascii=False)))
        result = self.turn()
        self.assertIn("скажи «Я на месте»", result["answer"])
        self.assertEqual(result["state"]["stage"], "pickup")
        self.assertTrue(result["audio_url"].endswith(".mp3"))

    def test_unregistered_tool_cannot_execute(self, openai):
        create = openai.return_value.responses.create
        create.return_value = tool_call("get_orders")
        result = self.turn()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["state"]["revision"], 0)
        advertised = {tool["name"] for tool in create.call_args.kwargs["tools"]}
        self.assertEqual(advertised, {
            "orders_recommend", "orders_accept", "orders_decline", "orders_bid",
            "conversation_end", "conversation_break_advice",
            "availability_smart_enable", "availability_smart_disable", "availability_read_status",
            "trip_arrive", "trip_start", "trip_finish", "trip_rate", "trip_skip_rating",
            "trip_meeting", "trip_destination", "trip_request_cancel", "messages_draft_passenger", "messages_draft_support",
            "messages_confirm", "messages_cancel",
            "earnings_configure", "earnings_stop", "earnings_clarify", "earnings_status",
            "demand_forecast", "demand_plan", "demand_events", "demand_show", "demand_depart", "demand_cancel_route",
        })
        create.assert_called_once()

    def test_driver_status_dialogue_preserves_auto_reply_and_reads_saved_state(self, openai):
        def turn(text):
            result = run_demo(self.context, transcript=text)
            self.context.update(request_id=uuid4(), revision=result["state"]["revision"])
            return result

        start = turn("Откликайся сама от 600 рублей")
        mode = start["state"]["earnings"]
        self.assertTrue(mode["enabled"])
        self.context["smart_enabled"] = False
        self.assertIn("Занят", turn("Какой у меня сейчас статус?")["answer"])
        self.assertIn("Какой статус поставить", turn("Драйви, переключи мне статус")["answer"])
        self.assertIn("Какой статус поставить", turn("Да")["answer"])
        self.assertTrue(turn("На свободен")["smart_enabled"])
        for text in ("Я сейчас занят?", "Не меняй статус на занят", "Как изменить статус на занят?"):
            with self.subTest(text=text):
                result = turn(text)
                self.assertNotIn("smart_enabled", result)
                self.assertTrue(result["state"]["smart_enabled"])
        self.assertIn("Свободен", turn("Какой мой статус?")["answer"])
        self.assertFalse(turn("А можешь перевести меня в статус «Занят», пожалуйста?")["smart_enabled"])
        self.assertTrue(turn("Я уже свободна")["smart_enabled"])
        result = turn("Нет, то, что сейчас указано, что я свободен, поменяю, что я занят.")
        self.assertFalse(result["smart_enabled"])
        self.assertEqual(result["state"]["earnings"], mode)
        openai.assert_not_called()

    def test_conversational_status_request_uses_server_action(self, openai):
        openai.return_value.responses.create.return_value = tool_call("availability_smart_disable")
        result = run_demo(self.context, transcript="Отметь в приложении, что пока я занят.")
        self.assertFalse(result["smart_enabled"])
        self.assertFalse(result["state"]["smart_enabled"])
        self.assertIn("Занят", result["answer"])

    def test_shift_journal_repeated_status_compound_request_and_subtitles(self, openai):
        def turn(text):
            result = run_demo(self.context, transcript=text)
            self.context.update(request_id=uuid4(), revision=result["state"]["revision"])
            return result

        for text in ("Можешь поменять статус на свободен? Поменять статус на свободен.",
                     "В ней статус на свободен."):
            turn("Я занят")
            result = turn(text)
            self.assertTrue(result["smart_enabled"])
            self.assertFalse(result["state"]["earnings"]["configuring"])
            self.assertFalse(result["state"]["earnings"]["enabled"])
        turn("Откликайся сама от 500 рублей")
        turn("Я занят")
        result = turn("Нет, мне не нужно, чтобы ты откликалась. Мне нужно, чтобы ты поменяла статус на свободен.")
        self.assertTrue(result["state"]["smart_enabled"])
        self.assertFalse(result["state"]["earnings"]["enabled"])
        self.assertEqual(result["state"]["earnings"]["min_fare"], 500)
        self.assertIn("Автоотклики выключены", result["answer"])
        ignored = turn("Субтитры создавал DimaTorzok")
        self.assertEqual(ignored["answer"], "")
        self.assertEqual(ignored["state"]["revision"], result["state"]["revision"])
        self.assertEqual(ignored["state"]["earnings"], result["state"]["earnings"])
        openai.assert_not_called()

    def test_model_cannot_enable_auto_replies_for_unrecognized_driver_status(self, openai):
        openai.return_value.responses.create.return_value = tool_call("earnings_configure",
            '{"min_fare":500,"max_pickup":null,"max_pickup_m":null,"work_area":null,"home_direction":null,"city_only":null}')
        result = run_demo(self.context, transcript="Там в приложении статус как-то переключается?")
        self.assertIn("Какой статус поставить", result["answer"])
        self.assertFalse(result["state"]["earnings"]["enabled"])
        self.assertFalse(result["state"]["earnings"]["configuring"])

    def test_conversational_fatigue_replies_without_pausing_or_repeating(self, openai):
        create = openai.return_value.responses.create
        create.return_value = tool_call("conversation_break_advice", '{"evidence":"Глаза сами закрываются"}')
        result = run_demo(self.context, transcript="Глаза сами закрываются, тяжело сосредоточиться.")
        self.assertIn("conversation_break_advice", {tool["name"] for tool in create.call_args.kwargs["tools"]})
        self.assertFalse(result["state"]["break_due"])
        self.assertFalse(result["state"].get("work_state"))

    def test_incomplete_phrase_asks_for_clarification(self, openai):
        result = run_demo(self.context, transcript="У меня…")
        self.assertEqual(result["answer"], "Что случилось?")
        self.assertFalse(result["state"]["break_due"])
        openai.assert_not_called()

    def test_wellbeing_replies_do_not_schedule_breaks_or_recommend_orders(self, openai):
        for phrase, expected in (
            ("Я позавчера устал.", "Как ты себя чувствуешь сейчас?"),
            ("Мне что-то плохо", "Если едешь, безопасно остановись. Что именно ты чувствуешь?"),
            ("Мне что-то полоха.", "Если едешь, безопасно остановись. Что именно ты чувствуешь?"),
            ("У меня сердце болит.", "Если едешь, безопасно остановись. Вызови скорую и опиши симптомы."),
        ):
            with self.subTest(phrase=phrase):
                result = run_demo({**self.context, "session": uuid4()}, transcript=phrase)
                self.assertEqual(result["answer"], expected)
                self.assertFalse(result["state"]["break_due"])
        openai.assert_not_called()

    def test_wellbeing_followup_holds_order_advice_until_driver_ends_it(self, openai):
        self.assertEqual(self.client.put(f"/api/demo/feed/{self.context['session']}/").status_code, 200)
        started = run_demo(self.context, transcript="Мне что-то плохо")
        self.assertIn("Что именно ты чувствуешь?", started["answer"])
        self.context.update(revision=started["state"]["revision"], request_id=uuid4())
        response = self.client.post("/api/demo/recommendation/", self.context, content_type="application/json")
        self.assertEqual(response.status_code, 204)

        emergency = run_demo(self.context, transcript="У меня сердце болит")
        self.assertIn("Вызови скорую", emergency["answer"])
        self.context.update(revision=emergency["state"]["revision"], request_id=uuid4())
        finished = run_demo(self.context, transcript="Мне уже лучше")
        self.assertEqual(finished["answer"], "Поняла.")
        self.assertFalse(finished["state"].get("work_state"))
        self.context.update(revision=finished["state"]["revision"], request_id=uuid4())
        response = self.client.post("/api/demo/recommendation/", self.context, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        openai.assert_not_called()

    def test_pain_reports_start_wellbeing_followup(self, openai):
        for phrase in ("У меня зубы болят", "Болит живот", "У меня руки болят", "Боль в спине"):
            with self.subTest(phrase=phrase):
                context = {**self.context, "session": uuid4()}
                self.assertEqual(self.client.put(f"/api/demo/feed/{context['session']}/").status_code, 200)
                result = run_demo(context, transcript=phrase)
                self.assertEqual(result["answer"], "Если едешь, безопасно остановись. Когда началась боль?")
                self.assertFalse(result["state"]["break_due"])
                response = self.client.post("/api/demo/recommendation/", {
                    **context, "revision": result["state"]["revision"], "request_id": uuid4(),
                }, content_type="application/json")
                self.assertEqual(response.status_code, 204)
        openai.assert_not_called()

    def test_running_out_of_fuel_does_not_schedule_a_break(self, openai):
        create = openai.return_value.responses.create
        history = [{"role": "user", "content": "Глаза сами закрываются."}]
        for evidence in ("Глаза сами закрываются", "бензин закончился"):
            with self.subTest(evidence=evidence):
                create.return_value = tool_call("conversation_break_advice", json.dumps({"evidence": evidence}))
                result = run_demo({**self.context, "session": uuid4()},
                                  transcript="У меня бензин закончился.", history=history)
                self.assertEqual(result["answer"], "Чем помочь?")
                self.assertFalse(result["state"]["break_due"])

    def test_conversational_request_enables_auto_replies(self, openai):
        create = openai.return_value.responses.create
        create.return_value = tool_call("earnings_configure", '{"min_fare":600,"max_pickup":null,"max_pickup_m":null,"work_area":null,"home_direction":null,"city_only":null}')
        result = run_demo(self.context, transcript="Давай ты сама будешь откликаться от шестисот рублей.")
        self.assertTrue(result["state"]["earnings"]["enabled"])
        self.assertEqual(result["state"]["earnings"]["min_fare"], 600)
        self.assertIsNone(result["state"]["earnings"]["max_pickup"])
        create.assert_called_once()

    def test_general_advice_sends_no_tools_or_shift_history(self, openai):
        create = openai.return_value.responses.create
        create.return_value = SimpleNamespace(status="completed", output=[],
                                             output_text='{"text":"Учитывай время подачи.","tts_text":"Учитывай время подачи."}')
        question = "Почему дальняя подача невыгодна?"
        result = run_demo(self.context, transcript=question, history=[{"role": "user", "content": "Старая сумма 500 рублей."}])
        self.assertEqual(result["answer"], "Учитывай время подачи.")
        self.assertEqual(create.call_args.kwargs["tools"], [])
        self.assertEqual(create.call_args.kwargs["input"], [{"role": "user", "content": question}])

    def test_wait_signal_only_precedes_calls_to_openai(self, openai):
        create = openai.return_value.responses.create
        completed = SimpleNamespace(status="completed", output=[], output_text='{"text":"Ответ.","tts_text":"Ответ."}')
        create.return_value = nullcontext(iter([SimpleNamespace(type="response.completed", response=completed)]))
        self.assertEqual([name for name, _ in demo_events(self.context, transcript="Почему дальняя подача невыгодна?")],
                         ["working", "answer"])
        self.context.update(request_id=uuid4(), revision=1)
        self.assertEqual([name for name, _ in demo_events(self.context, transcript="Куда поехать сейчас?")], ["answer"])
        create.assert_called_once()

    def test_explicit_bid_uses_order_tools_and_checks_the_amount(self, openai):
        create = openai.return_value.responses.create
        result = run_demo(self.context, transcript="Найди выгодный заказ")
        self.context.update(request_id=uuid4(), revision=result["state"]["revision"])
        create.return_value = tool_call("orders_bid", '{"order":"market","value":551}')
        bad = run_demo(self.context, transcript="Предложи ему 550")
        self.assertEqual(bad["status"], "partial")
        self.assertEqual(bad["state"]["stage"], "offer")
        self.assertEqual({tool["name"] for tool in create.call_args.kwargs["tools"]},
                         {"orders_bid", "orders_accept", "orders_decline", "orders_recommend"})
        content = json.loads(create.call_args.kwargs["input"][-1]["content"])
        self.assertEqual(content["shift"]["focus"], "market")
        self.assertNotIn("orders", content)
        create.return_value = tool_call("orders_bid", '{"order":"market","value":550}')
        good = run_demo(self.context, transcript="Предложи ему 550")
        self.assertEqual((good["state"]["order"], good["state"]["price"]), ("market", 550))

    def test_unclear_requests_keep_full_tool_list_and_dynamic_context_at_end(self, openai):
        create = openai.return_value.responses.create
        create.return_value = SimpleNamespace(status="completed", output=[],
            output_text='{"text":"Уточни, пожалуйста.","tts_text":"Уточни, пожалуйста."}')
        for phrase in ("Не, дорого, скинь полтинник", "Что по заказам вокруг?"):
            result = run_demo(self.context, transcript=phrase)
            args = create.call_args.kwargs
            self.assertEqual(len(args["tools"]), 31)
            self.assertNotIn('"visible"', args["instructions"])
            payload = json.loads(args["input"][-1]["content"])
            self.assertEqual(payload["request"], phrase)
            self.assertIn("market", payload["orders"])
            self.context.update(revision=result["state"]["revision"], request_id=uuid4())

    def test_relative_amount_cannot_be_submitted_as_an_absolute_bid(self, openai):
        result = run_demo(self.context, transcript="Найди выгодный заказ")
        self.context.update(request_id=uuid4(), revision=result["state"]["revision"])
        openai.return_value.responses.create.return_value = tool_call("orders_bid", '{"order":"market","value":450}')
        result = run_demo(self.context, transcript="Не, дорого, скинь полтинник")
        self.assertEqual(result["answer"], "Какую итоговую сумму предложить?")
        self.assertEqual((result["state"]["stage"], result["state"]["price"]), ("offer", 0))

    def test_model_can_close_conversation_without_finishing_the_trip(self, openai):
        accepted = run_demo(self.context, transcript="Предложи Анне 500")
        self.context.update(request_id=uuid4(), revision=accepted["state"]["revision"])
        create = openai.return_value.responses.create
        create.return_value = tool_call("conversation_end")
        phrase = "Давай на этом закончим, я дальше сам."
        closed = run_demo(self.context, transcript=phrase)
        self.assertTrue(closed["end_conversation"])
        self.assertEqual(closed["answer"], "Буду молчать.")
        self.assertEqual((closed["state"]["stage"], closed["state"]["price"]), ("pickup", 500))
        self.assertEqual(run_demo(self.context, transcript=phrase), closed)
        create.assert_called_once()
        self.context.update(request_id=uuid4(), revision=closed["state"]["revision"])
        next_reply = run_demo(self.context, transcript="Я на месте")
        self.assertNotIn("end_conversation", next_reply)

    def test_standard_recommendation_selects_focus_for_bid_without_openai(self, openai):
        for phrase, pickup, order, bid in (("Найди выгодный заказ", "Туймаада", "market", 500),
                                           ("Найди выгодный заказ по пути в Сайсары", "Театр", "theatre", 620)):
            result = run_demo(self.context, transcript=phrase)
            self.assertIn(pickup, result["answer"])
            self.assertEqual(result["log_details"], {"action": "recommend", "order_id": order, "bid": bid})
            self.context.update(revision=result["state"]["revision"], request_id=uuid4())
        result = run_demo(self.context, transcript="Ставь 620")
        self.assertEqual(result["log_details"], {"action": "info", "order_id": "theatre", "bid": 620})
        state = result["state"]
        self.assertEqual((state["order"], state["price"]), ("theatre", 620))
        openai.assert_not_called()

    def test_complex_recommendation_sends_filtered_orders_and_conditions_once(self, openai):
        create = openai.return_value.responses.create
        create.return_value = SimpleNamespace(status="completed", output_text='{"orders":["theatre"]}')
        phrase = "Найди выгодный заказ по пути в Сайсары, чтобы подача была до семи минут"
        result = run_demo(self.context, transcript=phrase)
        self.assertIn("Театр", result["answer"])
        self.assertEqual(result["state"]["stage"], "offer")
        create.assert_called_once()
        data = json.loads(create.call_args.kwargs["input"])
        self.assertEqual(data["request"], phrase)
        self.assertEqual(data["preferences"]["requested_direction"], "Сайсары")
        self.assertEqual(list(data["candidates"]), ["theatre"])

    def test_complex_recommendation_does_not_replace_missing_or_invalid_match(self, openai):
        create = openai.return_value.responses.create
        for selected, answer in (([], "Подходящих заказов пока нет"), (["market"], "Не удалось подобрать")):
            create.return_value = SimpleNamespace(status="completed", output_text=json.dumps({"orders": selected}))
            result = run_demo(self.context, transcript="Найди заказ по пути в Сайсары, только до 5 минут подачи")
            self.assertIn(answer, result["answer"])
            self.context.update(revision=result["state"]["revision"], request_id=uuid4())
        self.assertEqual(create.call_count, 2)

    def test_recommendation_uses_current_position_and_asks_for_unknown_home(self, openai):
        for phrase, expected in (("Найди выгодный заказ по пути домой", "Назови район"),
                                 ("Найди заказ по пути в Москву", "Не нашла"),
                                 ("Найди заказ по пути в Сайсары", "Подходящих заказов пока нет")):
            self.context.update(driver_position=[129.677, 62.023], request_id=uuid4())
            result = run_demo(self.context, transcript=phrase)
            self.assertIn(expected, result["answer"])
            self.context["revision"] = result["state"]["revision"]
        openai.assert_not_called()

    def test_model_cannot_start_with_invalid_limit(self, openai):
        create = openai.return_value.responses.create
        create.return_value = tool_call("earnings_configure", '{"min_fare":-500,"max_pickup":null,"max_pickup_m":null,"work_area":null,"home_direction":null,"city_only":null}')
        result = self.turn()
        self.assertFalse(result["state"]["earnings"]["enabled"])
        self.assertTrue(result["state"]["earnings"]["configuring"])

    def test_bid_cannot_override_action_or_add_arguments(self, openai):
        create = openai.return_value.responses.create
        create.return_value = tool_call("orders_bid", '{"order":"market","value":500,"action":"accept"}')
        result = self.turn()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["state"]["revision"], 0)

    @patch("voice.harness.OBSERVATION_TOOLS", (ObservationTool("get_orders", "Заказы", ("visible",)),))
    def test_observation_returns_to_model(self, openai):
        create = openai.return_value.responses.create
        create.side_effect = [tool_call("get_orders"), SimpleNamespace(
            status="completed", output=[], output_text='{"text":"Два заказа.","tts_text":"Два заказа."}')]
        result = self.turn()
        self.assertEqual(result["answer"], "Два заказа.")
        second = create.call_args.kwargs
        observation = second["input"][-1]
        self.assertEqual(observation["call_id"], "call_1")
        self.assertEqual(json.loads(observation["output"]), {"visible": ["market", "theatre"]})
        self.assertEqual([tool["name"] for tool in second["tools"]], ["get_orders"])

    @patch("voice.harness.OBSERVATION_TOOLS", (ObservationTool("get_orders", "Заказы", ("visible",)),))
    def test_observation_cannot_turn_into_a_bid(self, openai):
        create = openai.return_value.responses.create
        create.side_effect = [tool_call("get_orders"), tool_call("orders_bid",
            '{"order":"market","value":500}')]
        result = self.turn()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["state"]["price"], 0)
        self.assertEqual(result["state"]["revision"], 0)

    @patch("voice.harness.OBSERVATION_TOOLS", (ObservationTool("get_orders", "Заказы", ("visible",)),))
    def test_observation_budget_ends_the_loop(self, openai):
        create = openai.return_value.responses.create
        create.return_value = tool_call("get_orders")
        self.assertEqual(self.turn()["status"], "partial")
        self.assertEqual(create.call_count, 3)
        self.assertEqual(create.call_args.kwargs["tools"], [])
    def test_common_trip_phrases_use_local_state_and_prepared_replies(self, openai):
        for transcript, expected in (
            ("Можешь принять заказ за 500 рублей?", "pickup"),
            ("Ну, на месте.", "waiting"),
            ("Я приехал. Можем начать поездку?", "trip"),
            ("На месте.", "trip"),
            ("Мы завершили поездку.", "trip"),
            ("Да.", "completed"),
            ("Поставь 5 звёзд.", "offer"),
        ):
            result = run_demo(self.context, transcript=transcript)
            self.assertEqual(result["state"]["stage"], expected, transcript)
            if result["state"].get("trip_prompt"):
                self.assertEqual(result["answer"], "Вы выполнили заказ?")
            else:
                self.assertTrue(result.get("audio_url"), transcript)
            self.context.update(revision=result["state"]["revision"], request_id=uuid4())
        self.assertEqual(result["state"]["ratings"], {"market": 5})
        self.assertTrue(run_demo(self.context, transcript="Можешь помолчать?")["end_conversation"])
        openai.assert_not_called()

    def test_recommendation_and_combined_bid_do_not_call_model(self, openai):
        events = list(demo_events(self.context, transcript="Найди выгодный заказ"))
        self.assertEqual([name for name, _ in events], ["answer"])
        recommendation = events[0][1]
        self.assertEqual(recommendation["status"], "ok")
        self.assertIn("Туймаада", recommendation["answer"])

        self.context.update(revision=recommendation["state"]["revision"], request_id=uuid4())
        command = "Возьми заказ и ставь 500"
        bid = run_demo(self.context, transcript=command)
        self.assertEqual(bid["status"], "ok")
        self.assertEqual((bid["state"]["order"], bid["state"]["price"]), ("market", 500))
        self.assertEqual(run_demo(self.context, transcript=command), bid)
        openai.assert_not_called()

    def test_combined_bid_clarifies_order_without_calling_model(self, openai):
        first = run_demo(self.context, transcript="Возми заказ и поставь шестьсот двадцать рублей")
        self.assertIn("Какой заказ", first["answer"])
        self.assertEqual(first["state"]["stage"], "offer")
        self.context.update(revision=first["state"]["revision"], request_id=uuid4())
        bid = run_demo(self.context, transcript="У театра")
        self.assertEqual((bid["state"]["order"], bid["state"]["price"]), ("theatre", 620))
        openai.assert_not_called()

    def test_local_bid_correction_requires_a_complete_absolute_amount(self, openai):
        result = run_demo(self.context, transcript="Найди выгодный заказ")
        self.context.update(revision=result["state"]["revision"], request_id=uuid4())
        for transcript in ("Предложи…", "Предложи 500, нет…", "Предложи 500, нет, давай на 50 больше"):
            result = run_demo(self.context, transcript=transcript)
            self.assertEqual(result["answer"], "Какую итоговую сумму предложить?")
            self.assertEqual(result["state"]["stage"], "offer")
            self.context.update(revision=result["state"]["revision"], request_id=uuid4())
        result = run_demo(self.context, transcript="Предложи 500… нет, 550")
        self.assertEqual((result["state"]["order"], result["state"]["price"]), ("market", 550))
        openai.assert_not_called()

    def test_accept_at_a_price_does_not_submit_a_different_price(self, openai):
        result = run_demo(self.context, transcript="Прими заказ за 550 рублей")
        self.assertEqual(result["answer"], "Нет доступного заказа за эту цену.")
        self.assertEqual((result["state"]["stage"], result["state"]["price"]), ("offer", 0))
        openai.assert_not_called()

    def test_whisper_noun_requires_a_correction_to_execute_a_bid(self, openai):
        result = run_demo(self.context, transcript="Найди выгодный заказ")
        self.context.update(revision=result["state"]["revision"], request_id=uuid4())
        for transcript in ("Предложение 500", "Предложение 500, нет, на 50 больше"):
            result = run_demo(self.context, transcript=transcript)
            self.assertEqual(result["answer"], "Какую итоговую сумму предложить?")
            self.assertEqual(result["state"]["stage"], "offer")
            self.context.update(revision=result["state"]["revision"], request_id=uuid4())
        result = run_demo(self.context, transcript="Предложение 500 Нет, 550")
        self.assertEqual((result["state"]["order"], result["state"]["price"]), ("market", 550))
        self.assertTrue(result.get("audio_url"))
        openai.assert_not_called()

    def test_short_end_is_limited_to_complete_supported_phrases(self, openai):
        for phrase in ("Какой заказ лучше?", "Где больше заказов?", "Покажи Сайсары", "Я на месте"):
            self.assertTrue(can_confirm_early(phrase), phrase)
        for phrase in ("Предложи", "Предложи 500", "Прими заказ за 500", "Я на месте, но пассажира нет",
                       "Заверши поездку", "Поехали туда", "Найди заказ и возьми его"):
            self.assertFalse(can_confirm_early(phrase), phrase)
