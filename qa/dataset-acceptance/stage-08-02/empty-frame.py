"""Check an empty Parquet frame is retained across an archive window."""
import json
from bisect import bisect_left
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import django
django.setup()
from django.db import connection
from django.test import Client
from voice.history import replay_frames
from voice.models import DemoRide

ids = [61871, 19921, 63357, 32807, 379, 56230]
with connection.cursor() as cursor:
    cursor.execute("SELECT shift_id, shift_start, shift_end FROM drivee_data.shifts WHERE shift_id = ANY(%s)", (ids,))
    shifts = cursor.fetchall()
case = None
for shift, start, end in shifts:
    frames = list(replay_frames(shift, start, end))
    offsets = [frame[0] for frame in frames]
    for boundary in range(600, int((end - start).total_seconds()), 600):
        previous = bisect_left(offsets, boundary) - 1
        if previous >= 0 and not frames[previous][1] and boundary not in offsets:
            case = shift, boundary, frames[previous][0]
            break
    if case:
        break
assert case, "No retained empty frame across a window among the six selected shifts."
shift, boundary, frame_offset = case
client = Client(HTTP_HOST="localhost")
start = 100000
session = uuid4()
with patch("time.time", return_value=start) as clock:
    response = client.post("/api/demo/replay/", {
        "shift_id": shift, "full_archive": True, "defer_start": True, "session": str(session),
    }, content_type="application/json")
    assert response.status_code == 201, response.content
    endpoint = f"/api/demo/replay/{session}/"
    assert client.patch(endpoint).status_code == 200
    for offset in (boundary - .001, boundary):
        clock.return_value = start + offset
        snapshot = client.get(endpoint)
        assert snapshot.status_code == 200, snapshot.content
        frame = snapshot.json()["state"]["recorded_sources"]["frame"]
        assert frame == {"offset": frame_offset, "orders": []}, (shift, offset, frame)
DemoRide.objects.filter(pk=session).delete()
print(json.dumps({"shift": shift, "boundary": boundary, "empty_frame_offset": frame_offset, "retained": True}))
