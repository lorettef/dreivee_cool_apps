"""Process-local cache of read-only archive windows."""
from collections import OrderedDict, namedtuple
from concurrent.futures import Future
from functools import wraps
from sys import getsizeof
from threading import Lock


CacheInfo = namedtuple("CacheInfo", "hits misses maxsize currsize bytes joined")


def retained_size(value):
    seen = set()

    def visit(item):
        if id(item) in seen:
            return 0
        seen.add(id(item))
        weight = getsizeof(item)
        if isinstance(item, dict):
            return weight + sum(visit(key) + visit(value) for key, value in item.items())
        if isinstance(item, (list, tuple)):
            return weight + sum(map(visit, item))
        return weight

    return visit(value)


def archive_window_cache(max_windows, max_bytes):
    def decorate(load):
        lock = Lock()
        windows = OrderedDict()
        pending = {}
        hits = misses = total = joined = 0

        @wraps(load)
        def cached(shift_id, start_text, end_text, *window_context):
            nonlocal hits, misses, total, joined
            key = (shift_id, start_text, end_text, *window_context)
            with lock:
                if key in windows:
                    hits += 1
                    windows.move_to_end(key)
                    return windows[key][0]
                future = pending.get(key)
                owner = future is None
                if owner:
                    misses += 1
                    future = pending[key] = Future()
                else:
                    joined += 1
            if not owner:
                return future.result()
            try:
                value = load(*key)
                weight = retained_size((key, value))
                if weight <= max_bytes:
                    with lock:
                        while windows and (len(windows) >= max_windows or total + weight > max_bytes):
                            total -= windows.popitem(last=False)[1][1]
                        windows[key] = value, weight
                        total += weight
                future.set_result(value)
                return value
            except BaseException as exc:
                future.set_exception(exc)
                raise
            finally:
                with lock:
                    pending.pop(key)

        def cache_clear():
            nonlocal hits, misses, total, joined
            with lock:
                windows.clear()
                hits = misses = total = joined = 0

        def cache_info():
            with lock:
                return CacheInfo(hits, misses, max_windows, len(windows), total, joined)

        cached.cache_clear = cache_clear
        cached.cache_info = cache_info
        return cached

    return decorate
