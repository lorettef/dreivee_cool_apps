"""Exercise the actual local replay endpoints with two owned sessions."""
import json
import os
import resource
import sys
import time
from pathlib import Path
from itertools import count
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from statistics import median
from unittest.mock import patch
from uuid import uuid4

import django
django.setup()
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from voice.models import DemoRide, FinalReplay

assert not os.getenv("DJANGO_PRODUCTION")
root = Path(sys.argv[1])
fixture = {name: (root / "fixture" / (name + ".csv")).read_bytes()
           for name in ("feed_snapshots", "orders", "smart_notifications")}
# The final empty frame closes the feed at 600s; the last notice expires at 605s.
fixture["feed_snapshots"] = fixture["feed_snapshots"].rstrip() + b"\n2026-12-06 00:05:00,,,\n"
fixture["zone_distances"] = (Path(sys.argv[2]) / "zone_distances.csv").read_bytes()
FIRST, NEXT, LAST = (f"90803000000000000000000{i}" for i in range(1, 4))
samples = {}
client_numbers = count(1)
checks = {}

class Ride:
    def __init__(self):
        self.client = Client(HTTP_HOST="localhost", REMOTE_ADDR=f"198.18.83.{next(client_numbers)}")
        response = self.client.post("/api/demo/replay/final/", {
            name: SimpleUploadedFile(name + ".csv", value) for name, value in fixture.items()
        })
        assert response.status_code == 201, response.content
        payload = response.json()
        self.id = payload["session"]
        self.path = f"/api/demo/replay/{self.id}/"
        self.state = payload["state"]
        assert self.state["replay"]["started_at"] is None and not self.state["visible"]
        for _ in range(2):
            assert self.client.patch(self.path).status_code == 200
        self.snapshot()
        assert self.state["replay"]["started_at"] == 10000 and self.state["revision"] == 1

    def snapshot(self):
        response = self.client.get(self.path)
        assert response.status_code == 200, response.content
        self.state = response.json()["state"]
        return self.state

    def step(self, action, metric=None, identifier=None, **fields):
        data = {"action": action, "revision": self.state["revision"], "session": self.id,
                "request_id": identifier or str(uuid4()), **fields}
        return self.post(data, metric)

    def post(self, data, metric=None):
        started = time.perf_counter_ns()
        with CaptureQueriesContext(connection) as queries:
            response = self.client.post("/api/demo/command/", data, content_type="application/json")
        if metric:
            samples.setdefault(metric, []).append(((time.perf_counter_ns() - started) / 1e6, len(queries)))
        assert response.status_code == 200, response.content
        payload = response.json()
        self.state = payload["state"]
        return payload

    def trip(self):
        self.step("bid", order=FIRST, value=470, from_feed=True, order_version=self.state["order_versions"][FIRST])
        assert self.state["earnings"]["offer"] == {"order": FIRST, "price": 470}
        self.step("earnings_step")
        self.step("arrive", order=FIRST)
        self.step("start", order=FIRST)
        assert self.state["stage"] == "trip" and self.state["price"] == 470

    def voice(self, transcript, **fields):
        response = self.client.post("/api/voice/answer/", {
            "transcript": transcript, "demo": {"session": self.id, "revision": self.state["revision"],
            "request_id": str(uuid4()), **fields},
        }, content_type="application/json")
        assert response.status_code == 200, response.content
        payload = response.json()
        self.state = payload["state"]
        return payload

    def next(self, clock, voice=False):
        clock.return_value = 10013
        self.snapshot()
        deadline = self.state["orders"][NEXT]["notification_expires_at_ms"]
        wrong = self.step("accept", order=NEXT, notification_expires_at_ms=deadline - 1)
        assert self.state["earnings"]["offer"] is None and "истекло" in wrong["answer"]
        if voice:
            old = self.voice("Бери", shown_notice=NEXT, shown_notice_deadline=deadline - 1,
                             displayed_order_versions=self.state["order_versions"])
            assert "истекло" in old["answer"] and self.state["earnings"]["offer"] is None
            self.voice("Бери", shown_notice=NEXT, shown_notice_deadline=deadline,
                       displayed_order_versions=self.state["order_versions"])
        else:
            self.step("accept", "next_offer", order=NEXT, notification_expires_at_ms=deadline,
                      order_version=self.state["order_versions"][NEXT])
        assert self.state["earnings"]["offer"] == {"order": NEXT, "price": 530}
        self.step("earnings_step", "next_confirm")
        assert self.state["earnings"]["offer"] == {"order": NEXT, "price": 530, "confirmed": True}
        assert (self.state["stage"], self.state["order"]) == ("trip", FIRST)

def core(clock, variant):
    clock.return_value = 10000
    active = Ride()
    passive = Ride()
    rev = active.state["revision"]
    unknown = passive.client.get(active.path)
    assert unknown.status_code == 404
    assert passive.client.post("/api/demo/command/", {"session": active.id, "revision": rev,
        "request_id": str(uuid4()), "action": "accept", "order": FIRST}).status_code == 404
    original = active.state["order_versions"][FIRST]
    clock.return_value = 10003
    active.snapshot()
    stale = active.step("accept", "stale", order=FIRST, from_feed=True, order_version=original)
    assert "изменились" in stale["answer"] and active.state["revision"] == rev
    active.voice("В область не беру")
    assert active.state["earnings"]["city_only"]
    active.trip()
    active.next(clock, voice=variant == "cancel_current")
    assert active.snapshot()["recorded_sources"] == passive.snapshot()["recorded_sources"]
    assert active.state["orders"][NEXT]["pickup_m"] == 510
    if variant == "cancel":
        active.step("cancel_trip", order=NEXT)
        checks["cancel_next_while_on_trip"] = (active.state["earnings"]["offer"] is None
            and active.state["stage"] == "trip" and active.state["order"] == FIRST
            and not active.state["completed_fares"])
        return
    if variant == "cancel_current":
        active.step("cancel_trip", order=FIRST)
        assert not active.state["completed_fares"]
        assert active.state["earnings"]["offer"]["confirmed"]
        active.step("earnings_step")
        assert (active.state["stage"], active.state["order"], active.state["price"]) == ("pickup", NEXT, 530)
        checks["cancel_current_keeps_distinct_confirmed_order"] = True
        return
    clock.return_value = 10605 if variant == "cutoff" else 10026
    active.snapshot()
    assert active.state["recorded_sources"] == passive.snapshot()["recorded_sources"]
    if variant != "cutoff":
        assert active.state["earnings"]["offer"]["confirmed"]
    data = {"action": "finish", "revision": active.state["revision"], "session": active.id,
            "request_id": str(uuid4()), "order": FIRST}
    active.post(data, "finish")
    rev = active.state["revision"]
    active.post(data, "identical")
    assert active.state["revision"] == rev
    assert active.state["completed_fares"] == {FIRST: 470}
    active.step("earnings_step")
    assert (active.state["stage"], active.state["order"]) == ("completed", FIRST)
    active.step("rate", order=FIRST, value=5)
    active.step("earnings_step", "promote")
    if variant == "cutoff":
        checks["no_pickup_after_cutoff"] = active.state["stage"] == "offer"
        return
    assert (active.state["stage"], active.state["order"], active.state["price"]) == ("pickup", NEXT, 530)
    assert active.state["completed_fares"] == {FIRST: 470}
    prior_offer = active.state["earnings"]["offer"]
    active.step("earnings_step")
    assert prior_offer is None and active.state["stage"] == "pickup"
    active.step("cancel_trip", order=NEXT)
    assert active.state["completed_fares"] == {FIRST: 470} and active.state["stage"] == "offer"
    assert active.state["earnings"]["city_only"]
    active.step("shift_pause")
    for offset in (34, 300, 590, 599, 600, 604, 605, 606):
        clock.return_value = 10000 + offset
        a, b = active.snapshot(), passive.snapshot()
        assert a["recorded_sources"] == b["recorded_sources"], offset
        assert a["replay"]["started_at"] == b["replay"]["started_at"] == 10000
        assert a["replay_ended"] == (offset >= 605)
        assert a["snapshot_at_ms"] == (10000 + offset) * 1000
        if offset == 599:
            late_version = b["order_versions"][LAST]
            active.step("decline", order=LAST, from_feed=True, order_version=a["order_versions"][LAST])
            assert active.state["recorded_sources"] == passive.snapshot()["recorded_sources"]
        if offset == 605:
            revision = b["revision"]
            passive.step("accept", order=LAST, from_feed=True, order_version=late_version)
            assert passive.state["earnings"]["offer"] is None and passive.state["revision"] == revision
    assert FinalReplay.objects.get(pk=active.id).timeline == FinalReplay.objects.get(pk=passive.id).timeline
    assert DemoRide.objects.get(pk=active.id).state["completed_fares"] == {FIRST: 470}
    checks["differential_sources_and_next_lifecycle"] = True

def simulated_passenger_refusal(clock):
    clock.return_value = 10000
    active = Ride()
    active.trip()
    clock.return_value = 10013
    active.snapshot()
    deadline = active.state["orders"][NEXT]["notification_expires_at_ms"]
    active.step("accept", order=NEXT, notification_expires_at_ms=deadline,
                order_version=active.state["order_versions"][NEXT])
    assert not active.state["earnings"]["offer"].get("confirmed")
    # Present a persisted pending offer above the simulated passenger cap.
    ride = DemoRide.objects.get(pk=active.id)
    ride.state["earnings"]["offer"]["price"] = ride.state["orders"][NEXT]["counter_limit"] + 1
    ride.save(update_fields=["state"])
    response = active.step("earnings_step")
    assert "Пассажир отказался" in response["answer"]
    assert active.state["earnings"]["offer"] is None
    assert (active.state["stage"], active.state["order"], active.state["price"]) == ("trip", FIRST, 470)
    assert not active.state["completed_fares"]
    checks["passenger_refusal_does_not_change_active_trip_or_income"] = True

def concurrent_offers(clock):
    clock.return_value = 10000
    active = Ride()
    active.voice("Начинай работать")
    active.voice("От 400")
    assert active.state["earnings"]["enabled"]
    revision = active.state["revision"]
    session = active.id
    request = {"session": session, "revision": revision}
    actions = [{**request, "action": "earnings_step", "request_id": str(uuid4())},
               {**request, "action": "bid", "request_id": str(uuid4()), "value": 470, "order": FIRST,
                "from_feed": True, "order_version": active.state["order_versions"][FIRST]}]
    barrier = Barrier(2)

    def send(data):
        client = Client(HTTP_HOST="localhost", REMOTE_ADDR=f"198.18.83.{next(client_numbers)}")
        client.cookies = active.client.cookies.copy()
        barrier.wait(timeout=5)
        response = client.post("/api/demo/command/", data, content_type="application/json")
        assert response.status_code == 200, response.content
        connection.close()
        return response.json()["state"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(send, actions))
    assert {state["revision"] for state in results} == {revision + 1}
    selected = active.snapshot()["earnings"]["offer"]
    assert selected["order"] == FIRST and selected["price"] in (450, 470)
    assert all(state["earnings"]["offer"] == selected for state in results)
    assert not active.state["completed_fares"]
    checks["automatic_and_manual_share_one_committed_offer"] = True

started = time.process_time()
with patch("time.time", return_value=10000) as clock:
    for _ in range(15):
        core(clock, "standard")
    core(clock, "cancel")
    core(clock, "cancel_current")
    core(clock, "cutoff")
    concurrent_offers(clock)
    simulated_passenger_refusal(clock)
metrics = {}
for key, points in samples.items():
    times = sorted(point[0] for point in points)
    metrics[key] = {"p50_ms": median(times), "p95_ms": times[(95 * len(times) + 99) // 100 - 1],
                    "sql": sorted(set(point[1] for point in points)), "count": len(times)}
print(json.dumps({"checks": checks, "measurements": metrics, "cpu_s": time.process_time() - started,
                  "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, indent=2))
if not all(checks.values()):
    raise SystemExit(1)
