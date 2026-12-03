from datetime import datetime
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from . import demand, order_scoring, replay, zone_relocation


class ZoneRelocationTests(SimpleTestCase):
    shift = {"start": "2025-12-01 08:30:03", "started_at": 1000, "shift_id": 65266}

    def test_travel_must_make_the_total_strictly_faster(self):
        with patch.object(zone_relocation, "archive_estimates", return_value={8: (15, 0), 12: (5, 4)}) as load:
            advice = zone_relocation.after_dropoff(self.shift, "8", 1020)
        self.assertEqual(advice["zone"], 12)
        load.assert_called_once_with(8, datetime(2025, 12, 1, 8, 30, 23))
        with patch.object(zone_relocation, "archive_estimates", return_value={8: (9, 0), 12: (5, 4)}):
            self.assertIn("остаться", zone_relocation.after_dropoff(self.shift, "8", 1020)["title"])

    def test_fragment_uses_only_visible_unique_orders_and_observed_direction(self):
        orders = {str(i): (5, {"pickup_area": z, "dropoff_area": 12, "trip_minutes": 2})
                  for i, z in enumerate([8] * 3 + [12] * 6 + [8] * 10)}
        early = [(str(i), 300) for i in range(9)]
        later = [(str(i), 300) for i in range(9, 19)]
        data = ({}, orders, [(10, early), (20, early), (700, later)], [], [(30, "1", 300, 200)])
        self.assertEqual(zone_relocation.fragment_estimates(data, 8, 600), {8: (4, 0), 12: (2, 2)})
        self.assertNotIn(8, zone_relocation.fragment_estimates(data, 12, 600))
        self.assertEqual(zone_relocation.fragment_estimates(data, 8, 9), {})
        self.assertNotIn("zone", zone_relocation.after_dropoff(self.shift, "other", 1020))

    def test_zone_route_includes_intermediate_stops_and_rejects_detours(self):
        # 1 -> 4 is 4 km. Via 2 -> 3 is also 4 km, via 5 -> 4 is 7 km.
        matrix = {1: {1: 0, 2: 1000, 3: 3000, 4: 4000, 5: 5000},
                  2: {3: 2000, 4: 3000}, 3: {3: 0, 4: 1000},
                  4: {4: 0}, 5: {4: 2000}}
        orders = {"near": {"pickup_area": "2", "dropoff_area": "3"},
                  "far": {"pickup_area": "5", "dropoff_area": "4"}}
        with patch.object(replay, "zone_distances", return_value=matrix):
            replay.mark_orders_on_way(orders, {"replay": {}}, "1")
        self.assertTrue(order_scoring.matches_destination_zone(orders["near"], 4))
        self.assertFalse(order_scoring.matches_destination_zone(orders["far"], 4))
        self.assertTrue(order_scoring.matches_destination_zone({"dropoff_area": "4"}, 4))

    def test_uploaded_shift_uses_current_visible_demand_and_no_archive_forecast(self):
        self.enterContext(patch.object(replay, "csv_timeline",
                                     return_value=({"distances_m": {"7": {}, "12": {}}},)))
        shift = {**self.shift, "end": "2025-12-01 08:40:03", "final_session": "fragment"}
        state = {"stage": "offer", "replay": shift, "visible": ["1", "2", "3"], "feed_ids": ["1", "2"],
                 "notification_ids": ["1"], "orders": {"1": {"pickup_area": 7}, "2": {"pickup_area": 7},
                                                      "3": {"pickup_area": 9}}}
        answer = demand.apply(state, {"action": "demand_forecast"}, {})
        self.assertIn("Зона 7", answer)
        self.assertIn("— 2", answer)
        self.assertIn("в зону 7", demand.apply(state, {"action": "demand_depart"}, {}))
        self.assertIn("в зону 12", demand.apply(state, {"action": "demand_depart"}, {"map_zone": 12}))
        self.assertIn("выключен", demand.apply(state, {"action": "demand_cancel_route"}, {"destination_zone": 12}))
        self.assertIn("мало истории", demand.apply(state, {"action": "demand_forecast", "period": 30}, {}))
        self.assertIn("В какую зону", demand.apply(state, {"action": "demand_depart"}, {}))
        state.pop("demand")
        state["zone_advice"] = {"zone": 12}
        self.assertIn("в зону 12", demand.apply(state, {"action": "demand_depart"}, {}))


class ForecastTests(TestCase):
    def test_half_hour_forecast_reads_only_matching_intervals_on_prior_dates(self):
        state = {"stage": "offer", "replay": {**ZoneRelocationTests.shift, "end": "2025-12-01 08:40:03"}}
        clock = datetime(2025, 12, 1, 8, 30, 23)
        with patch("voice.shift_planning.clock", return_value=clock), patch.object(
            replay, "archive_rows", return_value=[{"zone": "12", "volume": 6}, {"zone": "3", "volume": 1}]
        ) as query:
            text = demand.apply(state, {"action": "demand_forecast", "period": 30}, {})
        _, cutoff, slot = query.call_args.args[1]
        self.assertEqual((cutoff, slot.hour, slot.minute), (clock.date(), 9, 0))
        self.assertIn("Зона 12", text)
        self.assertIn("около 6", text)
