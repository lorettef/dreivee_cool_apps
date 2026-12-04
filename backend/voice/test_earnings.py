from uuid import uuid4

from django.test import TestCase

from .demo_api import run_demo
from .demo_ride import initial_state
from .models import DemoRide


class EarningsDemoTests(TestCase):
    def setUp(self):
        self.session = uuid4()
        self.revision = 0

    def turn(self, text=None, action=None, revision=None, **fields):
        context = dict(session=self.session, request_id=uuid4(),
                       revision=self.revision if revision is None else revision)
        result = run_demo(context, dict(action=action, **fields) if action else None, text)
        self.revision = result["state"]["revision"]
        return result

    def test_confirmed_preferences_follow_browser_profile_to_new_shift(self):
        profile = uuid4()

        def open_shift(session, browser_profile=profile):
            return self.client.put(f"/api/demo/feed/{session}/?preference_profile={browser_profile}").json()["state"]

        self.revision = open_shift(self.session)["revision"]
        self.turn("Включи автоотклик, не дальше 3 км и в область не беру")
        draft = open_shift(uuid4())["earnings"]
        self.assertIsNone(draft["max_pickup_m"])
        self.assertFalse(draft["city_only"])
        self.turn("Да")
        restored = open_shift(uuid4())["earnings"]
        self.assertFalse(restored["enabled"])
        self.assertTrue(restored["city_only"])
        self.assertEqual(restored["max_pickup_m"], 3000)
        self.assertIsNotNone(restored["min_fare"])
        self.assertFalse(open_shift(uuid4(), uuid4())["earnings"]["city_only"])
        self.turn("В область можно")
        self.assertFalse(open_shift(uuid4())["earnings"]["city_only"])

    def test_city_only_checks_dropoff_for_recommendations_and_automatic_replies(self):
        from .demo_ride import ORDERS

        state = initial_state()
        state["orders"] = {
            "market": {**ORDERS["market"], "pickup_area": "other", "dropoff_area": 37},
            "theatre": {**ORDERS["theatre"], "pickup_area": 37, "dropoff_area": "other"},
        }
        DemoRide.objects.create(pk=self.session, state=state)
        mode = self.turn("В область не беру")["state"]["earnings"]
        self.assertTrue(mode["city_only"])
        self.assertFalse(mode["enabled"])
        self.assertEqual(self.turn("Какой заказ лучше?")["log_details"]["order_id"], "market")
        self.turn("Включи автоотклик, от 300 рублей")
        self.assertIsNone(self.turn(action="earnings_step", order="theatre")["state"]["earnings"]["offer"])
        self.assertEqual(self.turn(action="earnings_step")["state"]["earnings"]["offer"]["order"], "market")

    def test_voice_can_clear_saved_price_floor_without_changing_other_preferences(self):
        profile = uuid4()

        def open_shift(session):
            return self.client.put(f"/api/demo/feed/{session}/?preference_profile={profile}").json()["state"]

        self.revision = open_shift(self.session)["revision"]
        self.turn("Включи автоотклик, от 700 рублей и не дальше 3 км")
        cleared = self.turn("Убери ограничение по цене")
        self.assertEqual(cleared["answer"], "Минимум по цене снят.")
        mode = cleared["state"]["earnings"]
        self.assertTrue(mode["enabled"])
        self.assertIsNone(mode["min_fare"])
        self.assertEqual(mode["max_pickup_m"], 3000)
        self.assertEqual(self.turn(action="earnings_step")["state"]["earnings"]["offer"]["price"], 500)

        restored = open_shift(uuid4())["earnings"]
        self.assertIsNone(restored["min_fare"])
        self.assertEqual(restored["max_pickup_m"], 3000)
        self.turn("Отключи автоотклики")
        stopped = self.turn("Можешь снять ограничение по цене?")["state"]["earnings"]
        self.assertFalse(stopped["enabled"])
        self.assertFalse(stopped["configuring"])

    def test_driver_can_remove_previous_minimum_while_it_is_being_confirmed(self):
        state = initial_state()
        state["earnings"].update(min_fare=600, max_pickup_m=3000)
        DemoRide.objects.create(pk=self.session, state=state)
        confirmation = self.turn("Откликайся сама")
        self.assertIn("прежний минимум 600 рублей", confirmation["answer"])

        reply = self.turn("Убери ограничения по цене.")
        mode = reply["state"]["earnings"]
        self.assertEqual(reply["answer"], "Минимум по цене снят.")
        self.assertIsNone(mode["min_fare"])
        self.assertIsNone(mode["suggested_fare"])
        self.assertFalse(mode["enabled"])
        self.assertEqual(mode["max_pickup_m"], 3000)

    def test_counter_and_passenger_confirmation_are_separate(self):
        mode = self.turn("Включи режим заработка")["state"]["earnings"]
        self.assertTrue(mode["configuring"])
        self.assertFalse(mode["enabled"])
        mode = self.turn("Подача до пяти минут и ставка от пятисот пятидесяти рублей")["state"]["earnings"]
        self.assertEqual((mode["max_pickup"], mode["min_fare"]), (5, 550))
        context = dict(session=self.session, request_id=uuid4(), revision=self.revision)
        result = run_demo(context, {"action": "earnings_step"})
        self.assertEqual(result, run_demo(context, {"action": "earnings_step"}))
        self.assertEqual(result["state"]["stage"], "offer")
        self.assertEqual(result["state"]["earnings"]["offer"], {"order": "market", "price": 550})
        self.revision = result["state"]["revision"]
        self.turn("Отключи автоотклики", revision=0)
        confirmed = self.turn(action="earnings_step")["state"]
        self.assertEqual((confirmed["stage"], confirmed["price"]), ("pickup", 550))
        self.assertFalse(confirmed["earnings"]["enabled"])

    def test_plain_voice_start_waits_for_minimum_before_processing_offers(self):
        result = self.turn("Включить режим заработка.")
        self.assertIn("550", result["answer"])
        self.assertFalse(result["state"]["earnings"]["enabled"])
        self.assertIsNone(self.turn(action="earnings_step")["state"]["earnings"]["offer"])
        self.assertTrue(self.turn("Да")["state"]["earnings"]["enabled"])
        self.assertEqual(self.turn(action="earnings_step")["state"]["earnings"]["offer"],
                         {"order": "market", "price": 550})

    def test_shift_start_and_automatic_reply_are_separate_permissions(self):
        started = self.turn("Давай начнём смену")
        self.assertEqual(started["answer"], "Вы на линии. Слежу за заказами.")
        self.assertIn("audio_url", started)
        self.assertTrue(started["smart_enabled"])
        self.assertFalse(started["state"]["earnings"]["enabled"])
        self.assertFalse(started["state"]["earnings"]["configuring"])
        self.assertIsNone(self.turn(action="earnings_step")["state"]["earnings"]["offer"])
        configured = self.turn("Драйви, откликайся сама от 600 рублей")
        self.assertEqual(configured["answer"], "Буду откликаться сама. От 600 рублей.")
        self.assertIn("audio_url", configured)
        mode = configured["state"]["earnings"]
        self.assertTrue(mode["enabled"])
        self.assertEqual(mode["min_fare"], 600)
        self.turn("Я занят")
        self.assertIsNone(self.turn(action="earnings_step")["state"]["earnings"]["offer"])
        self.assertEqual(self.turn(action="earnings_status")["answer"], "Отклики приостановлены. Ваши условия сохранены.")
        self.assertFalse(self.turn("Не откликайся сама")["state"]["earnings"]["enabled"])

    def test_shift_start_with_saved_minimum_waits_for_explicit_earnings_confirmation(self):
        state = initial_state()
        state["earnings"]["min_fare"] = 500
        DemoRide.objects.create(pk=self.session, state=state)

        started = self.turn("Начнём смену")
        self.assertTrue(started["smart_enabled"])
        mode = started["state"]["earnings"]
        self.assertEqual(mode["min_fare"], 500)
        self.assertFalse(mode["enabled"])
        self.assertFalse(mode["configuring"])
        self.assertIsNone(self.turn(action="earnings_step")["state"]["earnings"]["offer"])

        setup = self.turn("Откликайся сама")
        self.assertIn("прежний минимум 500 рублей", setup["answer"])
        self.assertTrue(setup["state"]["earnings"]["configuring"])
        self.assertIsNone(self.turn(action="earnings_step")["state"]["earnings"]["offer"])
        self.assertTrue(self.turn("Да")["state"]["earnings"]["enabled"])
        self.assertIsNotNone(self.turn(action="earnings_step")["state"]["earnings"]["offer"])

    def test_spoken_questions_distinguish_capability_from_request(self):
        info = self.turn("У тебя есть режим заработка?")
        self.assertEqual(info["answer"], "Могу откликаться за вас. Скажите «Откликайся сама».")
        self.assertFalse(info["state"]["earnings"]["enabled"])
        self.assertTrue(self.turn("Можешь включить мне режим заработка?")["state"]["earnings"]["configuring"])
        self.turn("Подходит")
        self.assertTrue(self.turn("Режим заработка включён?")["state"]["earnings"]["enabled"])
        self.assertFalse(self.turn("Можешь выключить автоотклики?", revision=0)["state"]["earnings"]["enabled"])

    def test_restart_uses_saved_limits_without_adding_defaults(self):
        self.turn("Включи режим заработка, ставка от 610")
        self.turn("Выключи режим заработка")
        mode = self.turn("Включи, пожалуйста, режим заработка")["state"]["earnings"]
        self.assertFalse(mode["enabled"])
        self.assertEqual(mode["suggested_fare"], 610)
        mode = self.turn("Оставь так")["state"]["earnings"]
        self.assertTrue(mode["enabled"])
        self.assertEqual(mode["min_fare"], 610)
        self.assertIsNone(mode["max_pickup"])

    def test_within_district_applies_before_price_and_counter(self):
        configured = self.turn("Работаю только в Центре")
        self.assertIn("Подача и высадка", configured["answer"])
        self.assertFalse(configured["state"]["earnings"]["enabled"])
        self.turn("Да")
        skip = self.turn(action="earnings_step", order="theatre")
        self.assertEqual(skip["answer"], "")
        self.assertEqual(skip["state"]["visible"], ["market", "theatre"])
        self.assertEqual(self.turn(action="earnings_step")["state"]["earnings"]["offer"],
                         {"order": "market", "price": 550})

    def test_toward_home_replaces_area_and_preserves_price(self):
        self.turn("Включи режим заработка, работаю только в Центре и ставка от 630")
        mode = self.turn("Еду домой в Сайсары, бери по пути")["state"]["earnings"]
        self.assertEqual(mode["home_direction"], "Сайсары")
        self.assertIsNone(mode["work_area"])
        recommendation = self.turn("Найди выгодный заказ по пути домой")
        self.assertEqual(recommendation["log_details"]["order_id"], "theatre")
        self.assertEqual(recommendation["log_details"]["bid"], 630)
        self.assertEqual(self.turn(action="earnings_step")["state"]["earnings"]["offer"],
                         {"order": recommendation["log_details"]["order_id"], "price": 630})

    def test_home_uses_current_position_and_can_be_cleared(self):
        self.turn("Еду домой в Сайсары, бери по пути")
        self.turn("От 500")
        context = dict(session=self.session, request_id=uuid4(), revision=self.revision, driver_position=[129.677, 62.023])
        skipped = run_demo(context, {"action": "earnings_step", "order": "theatre"})
        self.revision = skipped["state"]["revision"]
        self.assertEqual(skipped["answer"], "")
        self.assertIsNone(skipped["state"]["earnings"]["offer"])
        self.assertIsNone(self.turn("Сними ограничение по району")["state"]["earnings"]["home_direction"])
        self.assertEqual(self.turn(action="earnings_step")["state"]["earnings"]["offer"],
                         {"order": "market", "price": 500})

    def test_skips_low_fare_silently_without_removing_the_card(self):
        self.turn("Запусти режим заработка, заказы от 600 рублей")
        result = self.turn(action="earnings_step")
        self.assertEqual(result["state"]["visible"], ["market", "theatre"])
        self.assertEqual(result["state"]["earnings"]["offer"], {"order": "theatre", "price": 620})

    def test_starts_by_voice_and_ranks_by_hourly_income_instead_of_list_position(self):
        state = initial_state()
        state["visible"].reverse()
        DemoRide.objects.create(pk=self.session, state=state)
        self.assertTrue(self.turn("Начинай работать")["state"]["earnings"]["configuring"])
        limits = self.turn("Не дальше 3 км")["state"]["earnings"]
        self.assertEqual(limits["max_pickup_m"], 3000)
        self.assertFalse(limits["enabled"])
        self.turn("Да")
        recommendation = self.turn("Какой заказ лучше?")
        self.assertEqual(recommendation["log_details"]["order_id"], "market")
        result = self.turn(action="earnings_step")["state"]
        self.assertEqual(result["earnings"]["offer"]["order"], recommendation["log_details"]["order_id"])

    def test_distance_limit_skips_a_restricted_order_without_sending_or_removing_it(self):
        self.turn("Начни работать, не дальше двух километров, от 500 рублей")
        blocked = self.turn(action="earnings_step", order="theatre")["state"]
        self.assertEqual(blocked["visible"], ["market", "theatre"])
        self.assertIsNone(blocked["earnings"]["offer"])
        self.assertEqual(self.turn(action="earnings_step")["state"]["earnings"]["offer"]["order"], "market")

    def test_suggestion_uses_visible_offers_and_accepts_spoken_alternative(self):
        self.turn(action="decline", order="market")
        mode = self.turn("Включи режим заработка")["state"]["earnings"]
        self.assertEqual(mode["suggested_fare"], 650)
        mode = self.turn("Нет, шестьсот рублей")["state"]["earnings"]
        self.assertTrue(mode["enabled"])
        self.assertEqual(mode["min_fare"], 600)

    def test_cancel_during_setup_leaves_orders_untouched(self):
        self.turn("Включи режим заработка")
        mode = self.turn("Отмена")["state"]["earnings"]
        self.assertFalse(mode["enabled"])
        self.assertFalse(mode["configuring"])
        self.assertIsNone(mode["suggested_fare"])
        self.assertEqual(self.turn(action="earnings_step")["state"]["visible"], ["market", "theatre"])

    def test_unknown_condition_and_close_block_future_replies(self):
        self.turn("Включи автоотклики, подача до 3 минут")
        self.turn("Да")
        skipped = self.turn(action="earnings_step")
        self.assertEqual(skipped["answer"], "")
        mode = self.turn("Ставка от 500 рублей и только в центр")["state"]["earnings"]
        self.assertFalse(mode["enabled"])
        self.assertTrue(mode["configuring"])
        self.turn("Ставка от 500")
        self.turn(action="earnings_stop", revision=0)
        state = self.turn(action="earnings_step")["state"]
        self.assertEqual(state["visible"], ["market", "theatre"])
        self.assertIsNone(state["earnings"]["offer"])

    def test_existing_ride_and_reload(self):
        state = initial_state()
        del state["earnings"]
        DemoRide.objects.create(pk=self.session, state=state)
        self.assertFalse(self.turn(action="resume")["state"]["earnings"]["enabled"])
        self.turn("Включи режим заработка, от 500")
        self.assertFalse(self.turn(action="resume")["state"]["earnings"]["enabled"])
        self.assertEqual(self.turn(action="earnings_step")["state"]["visible"], ["market", "theatre"])

    def test_enroute_notification_only_processes_the_displayed_order(self):
        self.turn("Включи автоотклики, подача до пяти минут")
        self.turn("Да")
        result = self.turn(action="earnings_step", order="theatre")
        self.assertEqual(result["state"]["visible"], ["market", "theatre"])
        self.assertIsNone(result["state"]["earnings"]["offer"])
        self.turn(action="earnings_stop")
        self.assertEqual(self.turn(action="earnings_step", revision=1)["answer"], "")
        self.assertIsNone(self.turn(action="earnings_step")["state"]["earnings"]["offer"])
