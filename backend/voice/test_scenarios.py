from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase

from .demo_api import DemoContext, recommendation_version, run_demo
from .demo_ride import initial_state
from .models import DemoRide
from .test_replay import write_replay_files
from .test_harness import tool_call


class ScenarioTests(TestCase):
    def setUp(self):
        self.ride = DemoRide.objects.create(pk=uuid4(), state=initial_state())

    def turn(self, transcript):
        self.ride.refresh_from_db()
        return run_demo(dict(session=self.ride.pk, revision=self.ride.revision, request_id=uuid4()),
                        transcript=transcript)

    @patch("voice.demo_api.interpret")
    def test_pickup_question_uses_current_order_without_model(self, interpret):
        phrase = "А сколько до подачи?"
        self.assertEqual(self.turn(phrase)["answer"], "По какому заказу уточнить время подачи?")
        self.ride.state.update(stage="pickup", order="market", focus="theatre", stage_started_at_ms=1_000_000)
        self.ride.save(update_fields=["state"])
        with patch("voice.demo_api.time.time", return_value=1090):
            answer = self.turn(phrase)
        self.assertEqual(answer["answer"], "До пассажира примерно 3 минуты.")
        self.assertEqual(answer["log_details"], {"action": "info", "order_id": "market"})
        self.assertEqual(answer["state"]["stage"], "pickup")
        with patch("voice.demo_api.time.time", return_value=1239.25):
            self.assertEqual(self.turn(phrase)["answer"], "До пассажира меньше минуты.")
        with patch("voice.demo_api.time.time", return_value=1240):
            expired = self.turn(phrase)
        self.assertEqual(expired["answer"], "Расчётное время подачи истекло.")
        self.assertEqual(expired["state"]["stage"], "pickup")
        self.ride.state["stage"] = "waiting"
        self.ride.save(update_fields=["state"])
        self.assertEqual(self.turn(phrase)["answer"], "Вы уже на месте. Ждём пассажира.")
        interpret.assert_not_called()

    def test_completed_rating_and_gratitude_keep_the_correct_context(self):
        self.ride.state.update(stage="trip", order="market", price=420)
        self.ride.save(update_fields=["state"])
        self.assertIn("выполнили", self.turn("Мы на месте")["answer"])
        self.assertEqual(self.turn("Нет")["state"]["stage"], "trip")
        self.turn("Мы на месте")
        self.assertEqual(self.turn("Да")["state"]["stage"], "completed")
        rated = self.turn("5 звёзд")
        self.assertEqual(rated["state"]["stage"], "offer")
        self.assertEqual(rated.get("log_details", {}).get("order_id"), "market")
        self.ride.refresh_from_db()
        self.assertEqual(self.ride.state["completed_fares"], {"market": 420})
        self.assertEqual(self.ride.state["ratings"], {"market": 5})

    @patch.dict("os.environ", {"OPENAI_API_KEY": "test", "OPENAI_MODEL": "test"})
    @patch("voice.demo_intent.get_openai_client")
    def test_thanks_cannot_close_a_dialogue(self, model):
        model.return_value.responses.create.return_value = tool_call("conversation_end")
        thanked = self.turn("Спасибо.")
        self.assertNotIn("end_conversation", thanked)
        self.assertEqual(thanked["state"]["stage"], "offer")
        model.assert_not_called()

    def test_implicit_accept_uses_audible_order_instead_of_new_focus(self):
        self.ride.state["focus"] = "theatre"
        self.ride.save(update_fields=["state"])
        context = dict(session=self.ride.pk, revision=self.ride.revision, request_id=uuid4(),
                       spoken_order="market", spoken_order_version="0" * 24)
        serializer = DemoContext(data=context)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        stale = run_demo(context, transcript="Бери его")
        self.assertIn("Условия заказа изменились", stale["answer"])
        self.assertEqual(stale["state"]["stage"], "offer")
        version = recommendation_version(self.ride.state, "market")
        accepted = run_demo({**context, "request_id": uuid4(), "spoken_order_version": version},
                            transcript="Бери его")
        self.assertEqual(accepted["state"]["order"], "market")
    def test_background_advice_waits_for_order_disambiguation(self):
        with TemporaryDirectory() as folder, patch.dict("os.environ", {"DRIVEE_REPLAY_DIR": folder}):
            write_replay_files(folder)
            shift = self.client.post("/api/demo/replay/", {"manual_feed": False},
                                     content_type="application/json").json()
            context = {"session": shift["session"], "revision": shift["state"]["revision"]}
            endpoint = "/api/demo/recommendation/"

            def ask():
                return self.client.post(endpoint, {**context, "request_id": str(uuid4())},
                                        content_type="application/json").status_code

            self.assertEqual(ask(), 200)
            ride = DemoRide.objects.get(pk=shift["session"])
            ride.state["pending"] = {"action": "bid", "value": 540}
            ride.save(update_fields=["state"])
            self.assertEqual(ask(), 204)
            ride.state["pending"] = None
            ride.save(update_fields=["state"])
            self.assertEqual(ask(), 200)
