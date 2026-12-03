"""Use after a QA backend restart. Does not stop services or change configuration."""
import json
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby
from uuid import uuid4

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from voice import history, replay
from voice.demo_ride import initial_state


def request(method, path, data=None):
    start = time.perf_counter()
    request = urllib.request.Request("http://127.0.0.1:8000" + path, method=method,
                                     headers={"Content-Type": "application/json"},
                                     data=json.dumps(data).encode() if data is not None else None)
    with urllib.request.urlopen(request, timeout=10) as response:
        body = json.load(response)
        return round((time.perf_counter() - start) * 1000, 3), body


def open_shift(shift_id):
    uid = str(uuid4())
    elapsed, _ = request("POST", "/api/demo/replay/",
                         {"shift_id": shift_id, "session": uid, "manual_feed": False, "defer_start": True})
    path = f"/api/demo/replay/{uid}/"
    first, _ = request("PATCH", path)
    return elapsed, first, path


cold, initial, first_path = open_shift(19921)
single = [request("GET", first_path)[0] for _ in range(6)]
paths = [first_path, open_shift(61871)[2], open_shift(42662)[2]]
with ThreadPoolExecutor(max_workers=3) as executor:
    parallel = list(executor.map(lambda value: request("GET", value)[0], paths))

meta = replay.archive_shift(61871)
state = initial_state()
state["replay"] = {"shift_id": meta["shift_id"], "start": meta["start"], "end": meta["preview_end"],
                   "started_at": 10000, "archive": True, "snapshot_feed": True}
locations = []
for tick in (0, 30, 180, 300, 599, 600, 900):
    start = time.perf_counter()
    replay.refresh(state, 10000 + tick)
    locations.append({"offset": tick, "refresh_ms": round((time.perf_counter() - start) * 1000, 3),
                      "feed": len(state["feed_ids"]), "notices": len(state["notification_ids"]),
                      "finished": state["replay_ended"]})
with history._open_reader() as reader:
    preview_date = replay.archive_shift(19921)["start"][:10]
    plan = reader._index.execute("""EXPLAIN QUERY PLAN
        SELECT files.name, shift_group.group_id FROM shift_group JOIN files USING (file_id)
        WHERE shift_id=? AND files.name IN (?) ORDER BY file_id, group_id""",
        (19921, f"{preview_date}.parquet")).fetchall()
tie_probes = []
for shift_id in (35098, 51861, 47033, 63357, 70746):
    tied = replay.archive_shift(shift_id)
    if not tied:
        continue
    _, _, frames, _, _ = replay.archive_slice(shift_id, tied["start"], tied["preview_end"])
    for offset, frame_group in groupby(frames, key=lambda frame: frame[0]):
        choices = [dict(items) for _, items in frame_group]
        if len(choices) < 2:
            continue
        earlier = set().union(*(set(row) for row in choices[:-1]))
        absent = earlier - choices[-1].keys()
        if not absent:
            continue
        replay_state = initial_state()
        replay_state["replay"] = {"shift_id": shift_id, "start": tied["start"], "end": tied["preview_end"],
                                  "started_at": 0, "archive": True, "snapshot_feed": True}
        replay.refresh(replay_state, offset)
        tie_probes.append({"shift_id": shift_id, "offset": offset, "frames": len(choices),
                           "absent_from_last": len(absent), "absent_from_feed": len(absent - set(replay_state["feed_ids"])),
                           "last_frame_orders": len(choices[-1]), "actual_feed_orders": len(replay_state["feed_ids"])})
        break
print(json.dumps({"cold_prepare_ms": cold, "first_snapshot_ms": initial, "warm_poll_ms": single,
                  "parallel_poll_ms": parallel, "controlled_preview": locations, "sqlite_plan": plan,
                  "preview_tie_examples": tie_probes}, indent=2))
