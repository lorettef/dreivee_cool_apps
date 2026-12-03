"""Sequential fixed workload. Run inside the isolated QA backend container."""
import json
import os
import statistics
import time
import urllib.request
from urllib.request import build_opener, HTTPCookieProcessor
opener = build_opener(HTTPCookieProcessor())
from pathlib import Path
from uuid import uuid4

import django
django.setup()
from django.conf import settings
from django.db import connection
from redis import Redis
redis = Redis.from_url(settings.REDIS_URL, socket_connect_timeout=.2, socket_timeout=.2)


def request(method, path, body=None):
    start = time.perf_counter()
    req = urllib.request.Request("http://127.0.0.1:8000" + path, method=method,
                                  headers={"Content-Type": "application/json"},
                                  data=json.dumps(body).encode() if body is not None else None)
    with opener.open(req, timeout=10) as response:
        return (time.perf_counter() - start) * 1000, json.load(response)["state"]


def resources():
    fields = {line.split(":")[0]: line.split()[1] for line in Path("/proc/1/status").read_text().splitlines()
              if line.startswith(("VmRSS:", "VmHWM:"))}
    stat = Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()
    with connection.cursor() as cursor:
        cursor.execute("SELECT state, count(*) FROM pg_stat_activity WHERE datname=current_database() GROUP BY state")
        pg_connections = {state or "other": count for state, count in cursor.fetchall()}
    redis_stats = redis.info("stats")
    return {"rss_kib": int(fields["VmRSS"]), "peak_kib": int(fields["VmHWM"]),
            "postgres_connections": pg_connections, "redis_used_memory": redis.info("memory")["used_memory"],
            "redis_commands": redis_stats["total_commands_processed"],
            "redis_hits": redis_stats["keyspace_hits"], "redis_misses": redis_stats["keyspace_misses"],
            "fds": len(list(Path("/proc/1/fd").iterdir())),
            "cpu_seconds": (int(stat[11]) + int(stat[12])) / os.sysconf("SC_CLK_TCK")}


def distribution(values):
    ordered = sorted(values)
    return {"n": len(ordered), "p50_ms": round(statistics.median(ordered), 3),
            "p95_ms": round(ordered[(95 * len(ordered) + 99) // 100 - 1], 3),
            "p99_ms": round(ordered[(99 * len(ordered) + 99) // 100 - 1], 3),
            "max_ms": round(ordered[-1], 3)}


shifts = (61871, 19921, 63357, 32807, 379, 56230)
paths = []
for shift in shifts:
    session = str(uuid4())
    request("POST", "/api/demo/replay/",
            {"session": session, "manual_feed": False, "defer_start": True, "full_archive": True, "shift_id": shift})
    path = f"/api/demo/replay/{session}/"
    _, state = request("PATCH", path)
    paths.append((shift, path, state["replay"]["started_at"]))

samples, times = [resources()], []
started_wall = time.monotonic()
for index in range(300):
    shift, path, started = paths[index % len(paths)]
    elapsed, state = request("GET", path)
    assert state["replay"]["shift_id"] == shift and state["replay"]["started_at"] == started
    times.append(elapsed)
    time.sleep(.15)
    if (index + 1) % 50 == 0:
        samples.append(resources())
print(json.dumps({"wall_s": time.monotonic() - started_wall, "latency": distribution(times), "samples_every_50": samples}, indent=2))
