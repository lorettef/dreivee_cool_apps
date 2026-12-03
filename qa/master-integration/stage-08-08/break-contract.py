"""Verify the updated spoken break controls on owned QA sessions."""
import json
import os
from uuid import uuid4

import django

assert os.getenv("DJANGO_PRODUCTION", "0") != "1"
assert os.getenv("DRIVEE_AI_LIVE_EGRESS", "0") == "0"
django.setup()
from django.test import Client
from voice.models import DemoRide

checks = []
for command, expected in (("Напомни через 30 минут", "Напомню через полчаса"),
                          ("Поставь смену на паузу", "Смена на паузе")):
    client = Client(HTTP_HOST="localhost", REMOTE_ADDR="198.18.88.44")
    key = uuid4()
    path = f"/api/demo/feed/{key}/"
    revision = client.put(path).json()["state"]["revision"]

    def turn(phrase, revision):
        reply = client.post("/api/voice/answer/", {
            "demo": {"session": str(key), "revision": revision, "request_id": str(uuid4())},
            "transcript": phrase,
        }, content_type="application/json")
        assert reply.status_code == 200, reply.content
        return reply.json()

    fatigue = turn("Я устала", revision)
    assert "сделать перерыв" in fatigue["answer"]
    reopened = client.put(path).json()["state"]
    assert reopened["revision"] == fatigue["state"]["revision"]
    response = turn(command, reopened["revision"])
    assert expected in response["answer"], response
    state = DemoRide.objects.get(pk=key).state
    assert (state.get("work_state") == "paused") if command.startswith("Поставь") else bool(state.get("break_due_at"))
    checks.append({"phrase": command, "answer": response["answer"], "revision": response["state"]["revision"]})
print(json.dumps(checks, ensure_ascii=False, indent=2))
