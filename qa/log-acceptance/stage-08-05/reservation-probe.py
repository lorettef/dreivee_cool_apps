"""Exercise the existing QA recommendation endpoint without a browser or external providers."""
import json
import os
import sys
from unittest.mock import patch
from uuid import uuid4

import django

assert os.environ.get("DJANGO_PRODUCTION", "") in ("", "0")
django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from voice.models import DemoRide

files = json.loads(sys.argv[1])
client = Client(HTTP_HOST="localhost", REMOTE_ADDR="198.51.100.85")
other = Client(HTTP_HOST="localhost", REMOTE_ADDR="198.51.100.86")

with patch("time.time", return_value=20000) as clock:
    imported = client.post("/api/demo/replay/final/", {
        name: SimpleUploadedFile(name + ".csv", value.encode()) for name, value in files.items()
    })
    assert imported.status_code == 201, imported.status_code
    session = imported.json()["session"]
    url = f"/api/demo/replay/{session}/"
    assert client.patch(url).status_code == 200
    foreign_status = other.get(url).status_code
    assert foreign_status == 404

    def request(expected, **payload):
        state = client.get(url).json()["state"]
        response = client.post("/api/demo/recommendation/", {
            "session": session, "revision": state["revision"], "request_id": str(uuid4()), **payload,
        }, content_type="application/json")
        assert response.status_code == expected, (response.status_code, response.content)
        return response.json() if response.content else None

    def claim(proposal):
        return request(200, candidate=proposal["order"], bid=proposal["bid"],
                       order_version=proposal["order_version"], await_delivery=True)["claim"]

    proposal = request(200)
    old_claim = claim(proposal)
    request(204)
    clock.return_value += 8.5
    new_claim = claim(request(200))
    assert new_claim != old_claim
    request(204, audio_started=old_claim)
    request(204, release=old_claim)
    request(204)
    clock.return_value += 8.5
    latest = claim(request(200))
    request(204, audio_started=latest)
    request(204, release=latest)
    request(204)
    clock.return_value = 20018.1
    assert request(200)["order"] == proposal["order"]
    print(json.dumps({"session": session, "foreign_owner": foreign_status,
                      "old_ack_keeps_new_unheard_claim_expirable": True,
                      "heard_ack_survives_old_release": True,
                      "material_change_requalifies": True}, indent=2))
    DemoRide.objects.filter(pk=session).delete()
