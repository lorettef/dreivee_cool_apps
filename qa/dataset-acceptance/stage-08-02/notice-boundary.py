"""Verify an archived notice survives the first window transition and then expires."""
import json
from unittest.mock import patch
from uuid import uuid4

import django
django.setup()
from django.db import connection
from django.test import Client
from voice.models import DemoRide
from voice.replay import NOTIFICATION_LIFETIME

with connection.cursor() as cursor:
    cursor.execute("""
        SELECT DISTINCT ON (n.sent_ts = s.shift_start + interval '585 seconds')
            s.shift_id, n.order_id, extract(epoch FROM n.sent_ts - s.shift_start)
        FROM drivee_data.smart_notifications n
        JOIN drivee_data.shifts s USING (shift_id)
        JOIN drivee_data.orders o USING (order_id)
        WHERE s.shift_id BETWEEN 1 AND 5000
          AND n.driver_id = s.driver_id
          AND n.sent_ts >= s.shift_start + interval '585 seconds'
          AND n.sent_ts < s.shift_start + interval '600 seconds'
          AND o.created_ts <= n.sent_ts
        ORDER BY (n.sent_ts = s.shift_start + interval '585 seconds'), s.shift_id, n.sent_ts
    """)
    rows = cursor.fetchall()
assert len(rows) == 2, rows
results = []
for shift, order, sent in rows:
    session = uuid4()
    client = Client(HTTP_HOST="localhost")
    start = 100000
    with patch("time.time", return_value=start) as clock:
        response = client.post("/api/demo/replay/", {
            "shift_id": shift, "full_archive": True, "defer_start": True, "session": str(session),
        }, content_type="application/json")
        assert response.status_code == 201, response.content
        url = f"/api/demo/replay/{session}/"
        assert client.patch(url).status_code == 200
        expiry = float(sent) + NOTIFICATION_LIFETIME
        steps = sorted({599.999, 600, expiry - .001, expiry})
        for offset in steps:
            clock.return_value = start + offset
            response = client.get(url)
            assert response.status_code == 200, response.content
            recorded = response.json()["state"]["recorded_sources"]["notifications"]
            active = any(notice["order_id"] == str(order) and notice["offset"] == sent for notice in recorded)
            assert active == (offset < expiry), (shift, order, offset, active)
    DemoRide.objects.filter(pk=session).delete()
    results.append({"shift": shift, "notice_offset": float(sent), "expires_at_offset": expiry, "checks": steps})
print(json.dumps(results))
