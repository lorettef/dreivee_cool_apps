"""Run deterministic recommendation lifecycle checks with the real local API."""
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import django
django.setup()
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from voice.models import DemoRide
from voice import order_scoring as s

assert not os.getenv("DJANGO_PRODUCTION")
base = Path(sys.argv[1])
real_matrix = Path(sys.argv[2])
files = {p.stem: p.read_bytes() for p in (base / "fixture").glob("*.csv")}
files["zone_distances"] = real_matrix.read_bytes()
now = 10000
first = "190840000000"
checks = {}
diagnostics = []
mode = {}
def test_item(fare, pickup, trip, suggested=999):
    return {"fare": fare, "counter_limit": 1100, "suggested_fare": suggested, "pickup_m": pickup,
            "pickup_minutes": max(1, (pickup + 332)//333), "trip_minutes": trip}

rates = [(fare, s.offer_terms(test_item(fare, 0, 59), mode, None)) for fare in (599, 600, 601)]
assert rates == [(599, None), (600, (600.0, 600)), (601, (601.0, 601))]
assert s.offer_terms(test_item(1000, 3330, 130), mode, None) is None
assert s.offer_terms(test_item(120, 0, 1), mode, None) == (3600, 120)
assert [key for key, *_ in s.ranked_offers(["b","a"], {"b":test_item(300,0,9),"a":test_item(300,0,9)}, mode, None)] == ["b","a"]
assert s.offer_terms(test_item(500, 667, 8), {"max_pickup":2,"max_pickup_m":1000}, None) is None
assert s.offer_terms(test_item(500, 667, 8), {"max_pickup":3,"max_pickup_m":666}, None) is None
assert s.offer_terms(test_item(500, 667, 8), {"max_pickup":3,"max_pickup_m":667}, None)
checks["rounded_formula_threshold_stable_ties_and_independent_pickup_limits"] = True

class Ride:
    def __init__(self):
        self.client = Client(HTTP_HOST="localhost")
        response = self.client.post("/api/demo/replay/final/", {
            name: SimpleUploadedFile(name + ".csv", value) for name, value in files.items()})
        assert response.status_code == 201, response.content
        self.id = response.json()["session"]
        self.path = f"/api/demo/replay/{self.id}/"
        assert self.client.patch(self.path).status_code == 200
        self.state = {}

    def snapshot(self):
        self.state = self.client.get(self.path).json()["state"]
        return self.state

    def request(self, **fields):
        self.snapshot()
        started = time.perf_counter_ns()
        response = self.client.post("/api/demo/recommendation/", {
            "session": self.id, "revision": self.state["revision"], "request_id": str(uuid4()), **fields,
        }, content_type="application/json")
        payload = response.json() if response.status_code == 200 and response.content else {}
        advice = payload.get("order") or fields.get("candidate")
        if advice:
            order = self.state["orders"].get(advice, {})
            if ("deadline" in payload or fields.get("candidate_deadline")) and order:
                order = s.notification_order(order)
            terms = s.offer_terms(order, self.state["earnings"], None) if order else None
            diagnostics.append({"session": self.id, "offset": self.state["snapshot_at_ms"] / 1000 - now,
                "order": advice, "status": response.status_code,
                "source": "notice" if "deadline" in payload or fields.get("candidate_deadline") else "feed",
                "version": payload.get("order_version", fields.get("order_version")),
                "hourly": terms[0] if terms else None, "revision": self.state["revision"],
                "restrictions": {key: self.state["earnings"].get(key) for key in ("min_fare","max_pickup","max_pickup_m","city_only")},
                "mode": "claim" if fields.get("candidate") else "proposal",
                "elapsed_ms": (time.perf_counter_ns()-started)/1e6})
        return response.status_code, payload

    def claim(self, proposal):
        status, response = self.request(candidate=proposal["order"], bid=proposal["bid"],
            order_version=proposal["order_version"], candidate_deadline=proposal.get("deadline"),
            await_delivery=True)
        assert status == 200, (status, response)
        return response["claim"]

    def command(self, action, **fields):
        self.snapshot()
        response = self.client.post("/api/demo/command/", {"session": self.id, "revision": self.state["revision"],
            "request_id": str(uuid4()), "action": action, **fields}, content_type="application/json")
        assert response.status_code == 200, response.content
        return response.json()["state"]

with patch("time.time", return_value=now) as clock:
    ride = Ride()
    status, original = ride.request()
    assert status == 200 and original["order"] == first
    claim = ride.claim(original)
    assert ride.request()[0] == 204
    clock.return_value += 9
    checks["unheard_claim_recovers_after_tab_loss"] = ride.request()[1].get("order") == first
    clock.return_value = now
    ride = Ride()
    original = ride.request()[1]
    claim = ride.claim(original)
    ride.request(audio_started=claim)
    clock.return_value += 9
    checks["unchanged_advice_remains_suppressed"] = ride.request()[0] == 204
    clock.return_value = now + 18
    checks["same_appearance_material_pickup_change_requalifies"] = ride.request()[1].get("order") == first
    clock.return_value = now + 65
    checks["new_eligible_appearance"] = ride.request()[1].get("order") == "190840000002"
    clock.return_value = now + 600
    checks["after_cutoff"] = ride.request()[0] == 204
    clock.return_value = now
    ride = Ride()
    ride.command("shift_pause")
    checks["paused_no_advice"] = ride.request()[0] == 204
    ride.command("smart_enable")
    checks["resume_restores_advice"] = ride.request()[1].get("order") == first
    clock.return_value = now
    ride = Ride()
    proposal = ride.request()[1]
    claimed = ride.claim(proposal)
    assert ride.request(candidate=proposal["order"], bid=proposal["bid"],
                        order_version=proposal["order_version"], await_delivery=True)[0] == 204
    ride.request(audio_started=claimed)
    ride.request(release=claimed)
    checks["already_heard_claim_is_not_released_for_repeat"] = ride.request()[0] == 204
    state = ride.snapshot()
    manual = ride.client.post("/api/voice/answer/", {"transcript":"Что есть рядом", "demo":{
        "session":ride.id, "revision":state["revision"], "request_id":str(uuid4())}},
        content_type="application/json").json()
    checks["explicit_recommendation_can_repeat_heard_order"] = (manual.get("log_details") or {}).get("order_id") == first
    clock.return_value = now
    ride = Ride()
    proposal = ride.request()[1]
    clock.return_value = now + 18
    checks["obsolete_version_rejected_before_claim"] = ride.request(candidate=proposal["order"], bid=proposal["bid"],
                               order_version=proposal["order_version"], await_delivery=True)[0] == 204
    state = ride.snapshot()
    ride.command("accept", order=first, order_version=state["order_versions"][first], from_feed=True)
    blocked = [ride.request()[0]]
    for action in ("earnings_step","arrive","start","finish"):
        if action == "earnings_step":
            ride.command(action)
        else:
            ride.command(action, order=first)
        blocked.append(ride.request()[0])
    ride.command("rate", order=first, value=5)
    clock.return_value = now + 65
    checks["no_new_advice_while_pickup_waiting_trip_rating_or_pending"] = blocked == [204]*5
    checks["advice_after_rating_and_next_opportunity"] = ride.request()[1].get("order") == "190840000002"
    print(json.dumps({"checks": checks, "diagnostics": diagnostics, "boundary_formula": rates}, indent=2))
    if not all(checks.values()):
        raise SystemExit(1)
