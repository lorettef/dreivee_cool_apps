"""Verify the merged trip contract on synthetic, owned sessions in local QA."""

import json
import os
from unittest.mock import patch
from uuid import uuid4

import django

django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from voice.demo_intent import can_confirm_early
from voice.models import DemoRide
from voice.test_replay import DISTANCES


assert not os.getenv("DJANGO_PRODUCTION"), "Use local QA only"
owner = Client(HTTP_HOST="localhost", REMOTE_ADDR="192.0.2.61")
other = Client(HTTP_HOST="localhost", REMOTE_ADDR="192.0.2.62")
assert other.put(f"/api/demo/feed/{uuid4()}/").status_code == 200
csv = {
    "zone_distances": DISTANCES,
    "feed_snapshots": b"ts,order_ids,pickup_m\n2025-12-01 10:00:00,101,300\n",
    "smart_notifications": b"sent_ts,order_id,pickup_m,price\n",
    "orders": (b"order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"
               b"101,2025-12-01 09:59:59,2,3,500,500,180\n"),
}


def checked(response, status):
    assert response.status_code == status, response.content
    return response.json()


def launch():
    prepared = checked(owner.post("/api/demo/replay/final/", {
        key: SimpleUploadedFile(key + ".csv", value) for key, value in csv.items()
    }), 201)
    session = prepared["session"]
    snapshot = f"/api/demo/replay/{session}/"
    return session, checked(owner.patch(snapshot), 200)["state"]


def context(session, state):
    return {"session": session, "revision": state["revision"], "request_id": str(uuid4())}


def command(session, state, action, **data):
    return checked(owner.post("/api/demo/command/", {
        **context(session, state), "action": action, **data,
    }, content_type="application/json"), 200)["state"]


def voice(client, ctx, transcript, status=200):
    response = client.post("/api/voice/answer/", {"demo": ctx, "transcript": transcript},
                           content_type="application/json")
    return checked(response, status)


with patch("voice.demo_api.time.time", return_value=10000) as clock:
    session, state = launch()
    assert voice(owner, context(session, state), "Отмени заказ")["state"]["stage"] == "offer"
    state = checked(owner.get(f"/api/demo/replay/{session}/"), 200)["state"]
    state = command(session, state, "accept", order="101", from_feed=True, order_version=state["order_versions"]["101"])
    clock.return_value += 5
    state = command(session, state, "earnings_step")
    assert state["stage"] == "pickup"
    state = voice(owner, context(session, state), "Заверши поездку")["state"]
    assert state["stage"] == "pickup"
    stale = context(session, state)
    state = command(session, state, "arrive", order="101")
    state = command(session, state, "start", order="101")
    busy = voice(owner, context(session, state), "Найди заказы по пути в зону 3")
    assert busy["answer"] == "Карту спроса можно открыть, когда вы свободны."
    state = busy["state"]
    assert state["stage"] == "trip"
    cancel = "Отмени заказ. Дорога перекрыта"
    voice(other, context(session, state), cancel, 404)
    voice(other, context(session, state), "Заверши поездку", 404)
    assert voice(owner, stale, cancel)["state"]["stage"] == "trip"
    assert voice(owner, stale, "Заверши поездку")["state"]["stage"] == "trip"
    ctx = context(session, state)
    assert voice(owner, {**ctx, "speech_overlap": True}, cancel)["state"]["stage"] == "trip"
    cleared = voice(owner, ctx, cancel)["state"]
    assert cleared["stage"] == "offer"
    ride = DemoRide.objects.get(pk=session)
    assert ride.state["cancellation_reasons"]["101"] == "Дорога перекрыта"
    replayed = voice(owner, ctx, cancel)["state"]
    assert replayed["revision"] == cleared["revision"]
    assert all(not can_confirm_early(text) for text in
               ("Заверши поездку", "Мы приехали", "Закончи поездку", cancel))
print(json.dumps({"early_action_denied": True, "finish_before_trip_preserved": True,
                  "foreign_trip_action_denied": True, "stale_trip_action_preserved": True,
                  "overlap_preserved": True, "exact_reason_saved": True, "busy_route_preserved": True,
                  "repeated_cancel_same_revision": True}))
