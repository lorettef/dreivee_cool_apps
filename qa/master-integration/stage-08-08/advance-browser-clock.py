"""Move one owned synthetic browser session to the cutoff on the isolated QA server."""
import json
import os
import sys
import time
from uuid import UUID
from datetime import datetime

import django
django.setup()
from voice.models import DemoRide, FinalReplay

assert not os.getenv("DJANGO_PRODUCTION")
session = UUID(sys.argv[1])
ride = DemoRide.objects.get(pk=session)
timeline = FinalReplay.objects.get(pk=session).timeline
assert ride.owner is not None
assert "908030000000000000000001" in timeline[1]
state = ride.state
assert state["replay"]["competition"] and state["stage"] == "pickup"
assert state["order"] == "908030000000000000000002"
assert state["completed_fares"] == {"908030000000000000000001": 470}
print(json.dumps({"stage": state["stage"], "order": state["order"], "revision": ride.revision,
                  "completed_fares": state["completed_fares"], "started_at": state["replay"]["started_at"]}))
start, end = (datetime.fromisoformat(state["replay"][key]) for key in ("start", "end"))
state["replay"]["started_at"] = time.time() - (end - start).total_seconds()
ride.save(update_fields=["state"])
