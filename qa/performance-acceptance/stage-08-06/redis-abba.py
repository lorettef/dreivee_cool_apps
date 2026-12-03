"""ABBA comparison on existing isolated Redis. No providers or embeddings."""
import inspect
import json
import math
import os
import resource
import textwrap
import time
from contextlib import contextmanager
from pathlib import Path
from statistics import median
from unittest.mock import patch
from uuid import uuid4

import django

assert os.environ.get("DJANGO_PRODUCTION", "") in ("", "0")
assert os.environ.get("DRIVEE_AI_LIVE_EGRESS", "0") == "0"
django.setup()
from django.conf import settings
from redis import Redis
from redis.connection import Connection
from voice.rag import cache

replacement = """with self.client.pipeline(transaction=False) as pipeline:
    for item in keys:
        pipeline.memory_usage(item)
    current = sum(int(size or 0) for size in pipeline.execute())"""
original_line = "current = sum(int(self.client.memory_usage(item) or 0) for item in keys)"
source = textwrap.dedent(inspect.getsource(cache.RagCache.set_json))
candidate_block = replacement.replace("\n", "\n        ")
live = cache.RagCache.set_json
if original_line in source:
    baseline = live
    candidate_source = source.replace(original_line, candidate_block)
    comparison_source = candidate_source
    installed = "baseline"
else:
    assert source.count(candidate_block) == 1
    candidate = live
    candidate_source = source
    comparison_source = source.replace(candidate_block, original_line)
    installed = "candidate"
globals_for_comparison = vars(cache).copy()
exec(compile(comparison_source, "<redis-abba-comparison>", "exec"), globals_for_comparison)
if installed == "baseline":
    candidate = globals_for_comparison["set_json"]
else:
    baseline = globals_for_comparison["set_json"]
clock = time.perf_counter()
cpu = time.process_time()
client = Redis.from_url(settings.REDIS_URL, socket_connect_timeout=.2, socket_timeout=.2)
namespace = f"drivee:qa:perf8:{uuid4()}:"
globals_for_comparison["PREFIX"] = namespace
packets = 0


@contextmanager
def count_packets():
    original = Connection.send_packed_command
    def counted(self, *args, **kwargs):
        global packets
        packets += 1
        return original(self, *args, **kwargs)
    with patch.object(Connection, "send_packed_command", counted):
        yield


def report(rows):
    ordered = sorted(row["ms"] for row in rows)
    return {"n": len(rows), "p50_ms": median(ordered), "p95_ms": ordered[math.ceil(.95*len(rows))-1],
            "p99_ms": ordered[math.ceil(.99*len(rows))-1], "max_ms": ordered[-1],
            "median_round_trips": median(row["transport_sends"] for row in rows),
            "median_cpu_ms": median(row["cpu_ms"] for row in rows),
            "max_observed_rss_kib": max(row["rss_kib"] for row in rows)}


with patch.object(cache, "PREFIX", namespace):
    adapter = cache.RagCache(client)
    report_by_size = {}
    memory_before = client.info("memory")["used_memory"]
    actual_count = sum(1 for _ in client.scan_iter(match="drivee:rag:v1:cache:*"))
    redis_before = client.info("stats")
    assert adapter.get_json("profile", "probe") is None
    with count_packets():
        for size in (1, 50, 200):
            keys = [namespace + f"cache:profile:key-{index}" for index in range(size)]
            target = namespace + "cache:profile:probe"
            try:
                with client.pipeline(transaction=False) as batch:
                    for key in keys:
                        batch.set(key, "x" * 256, ex=45)
                    batch.execute()
                phase = {"baseline": [], "candidate": []}
                for trial in range(10):
                    for name, method in (("baseline",baseline),("candidate",candidate),("candidate",candidate),("baseline",baseline)):
                        begin, sent, cpu_before = time.perf_counter_ns(), packets, time.process_time_ns()
                        payload = {"rows": [1,2,3], "trial": trial, "mode": name}
                        assert method(adapter, "profile", "probe", payload, ttl_seconds=40)
                        elapsed = (time.perf_counter_ns()-begin)/1e6
                        cpu_ms = (time.process_time_ns()-cpu_before)/1e6
                        rss = next(int(line.split()[1]) for line in Path("/proc/self/status").read_text().splitlines()
                                   if line.startswith("VmRSS:"))
                        phase[name].append({"ms":elapsed, "transport_sends":packets-sent,
                                            "cpu_ms":cpu_ms,"rss_kib":rss})
                        assert adapter.get_json("profile","probe") == payload
                ttl = client.ttl(target)
                assert 0 < ttl <= 40
                report_by_size[size] = {"conditions":{name:report(rows) for name,rows in phase.items()},
                                        "raw":phase,"ttl":ttl,"resident_bytes":sum(client.memory_usage(key) or 0 for key in keys)}
            finally:
                client.delete(*keys, target)
    redis_after=client.info("stats")
    redis_unavailable=Redis.from_url("redis://127.0.0.1:1", socket_connect_timeout=.1, socket_timeout=.1)
    fallback=cache.RagCache(redis_unavailable)
    assert fallback.get_json("profile","probe") is None and not fallback.set_json("profile","probe",{"a":1})
    print(json.dumps({"actual_cache_keys":actual_count,"conditions":report_by_size,
                      "installed_method":installed,"candidate_source":candidate_source,"budget_bytes":adapter.limits.budget_bytes,
                      "memory_before":memory_before,"memory_after":client.info("memory")["used_memory"],
                      "redis_stats_delta":{key:redis_after[key]-redis_before[key] for key in
                          ("total_commands_processed","keyspace_hits","keyspace_misses","expired_keys")},
                      "unavailable_fallback":True,"wall_s":time.perf_counter()-clock,"cpu_s":time.process_time()-cpu,
                      "rss_peak_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, indent=2))
