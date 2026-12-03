from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.utils.datastructures import MultiValueDict
from rest_framework.exceptions import ValidationError

from . import demo_api, final_replay, order_scoring, replay, work_area
from .demo_ride import apply_command, initial_state


ORIGIN = work_area.DRIVER_START


def csv_order(key=1, fare=200, seconds=600, **extra):
    return replay.replay_order({
        "order_id": key, "passenger_price": fare, "recommended_price": None,
        "trip_duration_s": seconds, "from_zone": 1, "to_zone": 2, **extra,
    })


class OrderScoringTests(SimpleTestCase):
    def test_counter_limit_rounds_down_without_going_below_passenger_price(self):
        for fare, suggested, expected in ((610, 610, 700), (610, 675, 670), (615, 619, 615)):
            with self.subTest(fare=fare, suggested=suggested):
                self.assertEqual(order_scoring.counter_limit(fare, suggested), expected)

    def test_explicit_bid_cannot_be_below_passenger_price(self):
        state = initial_state()
        command = {"action": "bid", "order": "market"}
        reply = apply_command(state, {**command, "value": 499})
        self.assertIn("Минимум 500 ₽", reply)
        self.assertEqual(state["stage"], "offer")
        self.assertIsNone(state["earnings"]["offer"])
        apply_command(state, {**command, "value": 500})
        self.assertEqual(state["stage"], "pickup")
        self.assertEqual(state["price"], 500)

    def test_income_monotonicity_uses_passenger_fare(self):
        state = initial_state()
        for pickup in range(1, 7):
            rates = [
                order_scoring.offer_terms({**csv_order(fare=fare), "pickup_minutes": pickup}, state["earnings"], ORIGIN)[0]
                for fare in range(200, 400, 20)
            ]
            self.assertEqual(rates, sorted(rates))
        order = {**csv_order(fare=200), "pickup_minutes": 1}
        self.assertEqual(order_scoring.offer_terms(order, {"min_fare": 225}, ORIGIN), (12000 / 11, 225))
        self.assertLess(order_scoring.offer_terms({**order, "pickup_minutes": 4}, {}, ORIGIN)[0], 12000 / 11)

    def test_stable_ties_and_full_duration(self):
        orders = {"long": {**csv_order(fare=700, seconds=3600), "pickup_minutes": 1},
                  "short": {**csv_order(fare=150, seconds=60), "pickup_minutes": 1},
                  "tie": {**csv_order(fare=150, seconds=60), "pickup_minutes": 1},
                  "below": {**csv_order(fare=400, seconds=3600), "pickup_minutes": 1}}
        ranked = order_scoring.ranked_offers(orders, orders, {}, ORIGIN)
        self.assertEqual([key for key, *_ in ranked], ["short", "tie", "long"])
        self.assertEqual(order_scoring.ranked_offers(["below"], orders, {}, ORIGIN), [])

    def test_prefix_invariance_and_zero_pickup(self):
        self.assertEqual(csv_order(), csv_order(final_price=5000, status="completed", done_ts="2025-12-01 10:30"))
        metadata = {"start": "2025-12-01 10:00:00", "end": "2025-12-01 10:01:00"}
        base = (metadata, {"1": (-1, csv_order())}, [(0, [("1", 0)])], [0], [])
        extended = (metadata, {**base[1], "2": (10, csv_order(2, 2000, 60))},
                    [*base[2], (10, [("2", 0)])], [0, 10], [(10, "2", 0, 2000)])
        choices = []
        for timeline in (base, extended):
            state = initial_state()
            state["replay"] = {"shift_id": 42, "started_at": 10000, "snapshot_feed": True}
            with patch.object(replay, "csv_timeline", return_value=timeline):
                replay.refresh(state, 10005)
            ids = order_scoring.available_order_ids(state)
            self.assertEqual(ids, ["1"])
            self.assertEqual(state["orders"]["1"]["pickup_minutes"], 1)
            choices.append(order_scoring.ranked_offers(ids, state["orders"], {}, ORIGIN))
        self.assertEqual(choices[0], choices[1])

    def test_on_demand_recommendation_requires_ability_to_respond(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                state = initial_state()
                state["focus"] = "market"
                if pending:
                    state["earnings"]["offer"] = {"order": "market", "price": 500}
                else:
                    state["work_state"] = "paused"
                reply = apply_command(state, {"action": "recommend"})
                self.assertIn("Ждём подтверждения" if pending else "пауз", reply)
                log = demo_api.demo_log_details(SimpleNamespace(state=state), {"action": "recommend"}, {})
                self.assertNotEqual(log.get("action"), "recommend")

    def test_final_csv_rejects_nonpositive_duration(self):
        for duration in (0, -1):
            with self.subTest(duration=duration):
                texts = {
                    "zone_distances": "zone_a,zone_b,distance_km\n1,1,0\n1,2,1\n2,1,1\n2,2,0\n",
                    "feed_snapshots": "ts,order_ids,pickup_m\n2025-12-01 10:00:00,1,0\n",
                    "smart_notifications": "sent_ts,order_id,pickup_m,price\n",
                    "orders": "order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"
                              f"1,2025-12-01 09:59:59,1,2,200,,{duration}\n",
                }
                files = MultiValueDict({name: [SimpleUploadedFile(name + ".csv", text.encode())] for name, text in texts.items()})
                with self.assertRaisesMessage(ValidationError, "orders.csv"):
                    final_replay.import_fragment(files)
