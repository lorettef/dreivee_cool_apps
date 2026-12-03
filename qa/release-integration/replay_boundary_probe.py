"""Verify an active trip across the contest clock boundary on local QA."""

import json
import os
from unittest.mock import patch
from uuid import uuid4

import django

django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from voice.test_replay import DISTANCES


assert not os.getenv("DJANGO_PRODUCTION"), "Use local QA only"
client = Client(HTTP_HOST="localhost", REMOTE_ADDR="192.0.2.31")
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
    response = checked(client.post("/api/demo/replay/final/", {
        key: SimpleUploadedFile(key + ".csv", value) for key, value in csv.items()
    }), 201)
    session = response["session"]
    snapshot = f"/api/demo/replay/{session}/"
    return session, snapshot, checked(client.patch(snapshot), 200)["state"]


def context(session, state):
    return {"session": session, "revision": state["revision"], "request_id": str(uuid4())}


def command(session, state, action, **data):
    return checked(client.post("/api/demo/command/", {
        **context(session, state), "action": action, **data,
    }, content_type="application/json"), 200)["state"]


with patch("voice.demo_api.time.time", return_value=10000) as clock:
    session, snapshot, state = launch()
    idle, idle_url, _ = launch()
    state = command(session, state, "accept", order="101", from_feed=True, order_version=state["order_versions"]["101"])
    assert state["earnings"]["offer"] == {"order": "101", "price": 500}
    clock.return_value = 10005
    state = command(session, state, "earnings_step")
    assert state["stage"] == "pickup"
    state = command(session, state, "arrive", order="101")
    state = command(session, state, "start", order="101")
    assert state["stage"] == "trip"
    clock.return_value = 10601
    ended = checked(client.get(snapshot), 200)["state"]
    assert ended["replay_ended"] and ended["stage"] == "trip"
    idle_ended = checked(client.get(idle_url), 200)["state"]
    assert idle_ended["replay_ended"]
    advice = client.post("/api/demo/recommendation/", context(idle, idle_ended), content_type="application/json")
    assert advice.status_code == 204
    closed = checked(client.post("/api/voice/answer/", {
        "transcript": "Можешь помолчать?", "demo": context(session, ended),
    }, content_type="application/json"), 200)
    assert closed["end_conversation"] is True
    assert closed["state"]["stage"] == "trip"
    assert closed["state"]["replay_ended"]
print(json.dumps({"active_trip_preserved": True, "idle_advice_after_end": 204,
                  "conversation_finished_separately": True, "clock": "mock server time"}, indent=2))
