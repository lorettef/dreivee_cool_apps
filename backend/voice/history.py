"""Read-only December 2025 history for one driver.

SQL uses the Django connection and fully qualified drivee_data names.
The feed reader stays on one background thread so SQLite's check_same_thread
rule holds and the ASGI loop is not blocked. Parquet is not opened at import.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import queue
import re
import sqlite3
import threading
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from time import monotonic

from django.db import DatabaseError, connection

PERIOD_START = datetime(2025, 12, 1)
PERIOD_END = datetime(2025, 12, 22)
DETAIL_LIMIT = 10
SNAPSHOT_ORDERS = 20
DRIVER_ID_MAX = 32767
# One running read plus three waiting. Further callers get a busy answer.
FEED_SLOTS = 4
SLOT_WAIT_SECONDS = 0.25
READ_TIMEOUT_SECONDS = 3
READER_RETRY_MAX_SECONDS = 8
_FEED_THREAD = "drivee-history-feed"
_jobs = queue.Queue(maxsize=FEED_SLOTS - 1)
_thread = None
_thread_lock = threading.Lock()
_pending = 0
_pending_lock = threading.Lock()
_close_lock = threading.Lock()
_reader = None
_reader_failed = None
_reader_retry_at = 0.0
_reader_retry_delay = 0
_closed = False
_queries = threading.local()
logger = logging.getLogger(__name__)


class HistoryUnavailable(Exception):
    """The historical schema could not be read. Callers turn this into an explicit gap."""


def reset_query_count():
    _queries.count = 0


def query_count():
    return getattr(_queries, "count", 0)


def _naive(value):
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise TypeError("timestamp must be a datetime")
    # The columns are timestamp without time zone. Keep the named clock time.
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


def _bounds(start, end):
    start = PERIOD_START if start is None else _naive(start)
    end = PERIOD_END if end is None else _naive(end)
    # Every read stays inside the loaded December window.
    return max(start, PERIOD_START), min(end, PERIOD_END)


def _driver_id(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    if isinstance(value, int) and 1 <= value <= DRIVER_ID_MAX:
        return value
    return None


def _limit(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DETAIL_LIMIT
    return min(DETAIL_LIMIT, max(1, value))


def _zone_text(value):
    text = str(value)
    if re.fullmatch(r"other|\d{1,3}", text):
        return text
    return None


def _zone_number(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if 0 <= value <= DRIVER_ID_MAX:
        return value
    return None


def _fetch(sql, params):
    _queries.count = getattr(_queries, "count", 0) + 1
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            columns = [item[0] for item in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
    except DatabaseError as exc:
        raise HistoryUnavailable from exc


def _unavailable(topic):
    return _pack(topic, {"available": False, "reason": "history_unavailable", "found": False}, query_count())


def _invalid(topic):
    return _pack(topic, {"found": False, "reason": "invalid_driver"}, query_count())


def _jsonable(value):
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, Decimal):
        return format(value, "f")
    return value


def _pack(topic, payload, queries_before):
    body = json.dumps(payload, ensure_ascii=False, default=_jsonable)
    return {
        "topic": topic,
        "period": "2025-12-01/2025-12-21",
        "historical": True,
        "current_orders": False,
        "access": "demo",
        "queries": query_count() - queries_before,
        "context_bytes": len(body.encode()),
        "data": json.loads(body),
    }


def driver_shifts(driver_id, start=None, end=None, limit=DETAIL_LIMIT):
    driver_id = _driver_id(driver_id)
    if driver_id is None:
        return _invalid("shifts")
    start, end = _bounds(start, end)
    if start >= end:
        return _pack("shifts", {"driver_id": driver_id, "found": False, "shifts": [], "empty_period": True}, query_count())
    before = query_count()
    try:
        rows = _fetch(
        """
        SELECT shift_id, shift_start, shift_end, rides, earnings
        FROM drivee_data.shifts
        WHERE driver_id = %s AND shift_start >= %s AND shift_start < %s
        ORDER BY shift_start DESC
        LIMIT %s
        """,
        [driver_id, start, end, _limit(limit)],
    )
    except HistoryUnavailable:
        return _unavailable("shifts")
    return _pack("shifts", {"driver_id": driver_id, "found": bool(rows), "shifts": rows}, before)


def driver_earnings(driver_id, start=None, end=None):
    driver_id = _driver_id(driver_id)
    if driver_id is None:
        return _invalid("earnings")
    start, end = _bounds(start, end)
    before = query_count()
    if start >= end:
        row = {"shifts": 0, "rides": 0, "earnings": 0, "shifts_without_rides": 0}
        return _pack("earnings", {"driver_id": driver_id, "found": False, "empty_period": True, **row}, before)
    try:
        row = _fetch(
        """
        SELECT count(*)::int AS shifts,
               coalesce(sum(rides), 0)::int AS rides,
               coalesce(sum(earnings), 0)::int AS earnings,
               count(*) FILTER (WHERE rides = 0)::int AS shifts_without_rides
        FROM drivee_data.shifts
        WHERE driver_id = %s AND shift_start >= %s AND shift_start < %s
        """,
        [driver_id, start, end],
    )
    except HistoryUnavailable:
        return _unavailable("earnings")
    row = row[0]
    row["found"] = row["shifts"] > 0
    row["driver_id"] = driver_id
    return _pack("earnings", row, before)


def bid_stats(driver_id, start=None, end=None):
    driver_id = _driver_id(driver_id)
    if driver_id is None:
        return _invalid("bids")
    start, end = _bounds(start, end)
    before = query_count()
    if start >= end:
        return _pack("bids", {"driver_id": driver_id, "found": False, "empty_period": True, "outcomes": []}, before)
    try:
        outcomes = _fetch(
        """
        SELECT outcome, count(*)::int AS bids, round(avg(bid_price))::int AS avg_price
        FROM drivee_data.bids
        WHERE driver_id = %s AND bid_ts >= %s AND bid_ts < %s
        GROUP BY outcome
        ORDER BY count(*) DESC
        LIMIT %s
        """,
        [driver_id, start, end, DETAIL_LIMIT],
    )
    except HistoryUnavailable:
        return _unavailable("bids")
    return _pack("bids", {"driver_id": driver_id, "found": bool(outcomes), "outcomes": outcomes}, before)


def notification_stats(driver_id, start=None, end=None):
    driver_id = _driver_id(driver_id)
    if driver_id is None:
        return _invalid("notifications")
    start, end = _bounds(start, end)
    before = query_count()
    if start >= end:
        return _pack("notifications", {"driver_id": driver_id, "found": False, "empty_period": True, "statuses": []}, before)
    try:
        statuses = _fetch(
        """
        SELECT status, count(*)::int AS notifications
        FROM drivee_data.smart_notifications
        WHERE driver_id = %s AND sent_ts >= %s AND sent_ts < %s
        GROUP BY status
        ORDER BY count(*) DESC
        LIMIT %s
        """,
        [driver_id, start, end, DETAIL_LIMIT],
    )
    except HistoryUnavailable:
        return _unavailable("notifications")
    return _pack("notifications", {"driver_id": driver_id, "found": bool(statuses), "statuses": statuses}, before)


def driver_orders(driver_id, start=None, end=None, limit=DETAIL_LIMIT):
    driver_id = _driver_id(driver_id)
    if driver_id is None:
        return _invalid("orders")
    start, end = _bounds(start, end)
    before = query_count()
    if start >= end:
        return _pack("orders", {"driver_id": driver_id, "found": False, "empty_period": True, "orders": []}, before)
    try:
        rows = _fetch(
        """
        SELECT o.order_id, o.created_ts, o.from_zone, o.to_zone, o.status, o.final_price
        FROM drivee_data.bids AS b
        JOIN drivee_data.orders AS o ON o.order_id = b.order_id
        WHERE b.driver_id = %s AND b.bid_ts >= %s AND b.bid_ts < %s
        ORDER BY b.bid_ts DESC
        LIMIT %s
        """,
        [driver_id, start, end, _limit(limit)],
    )
    except HistoryUnavailable:
        return _unavailable("orders")
    return _pack("orders", {"driver_id": driver_id, "found": bool(rows), "orders": rows}, before)


def zone_demand(zone, start=None, end=None):
    zone = _zone_text(zone)
    if zone is None:
        return _pack("zone_demand", {"found": False, "reason": "invalid_zone"}, query_count())
    start, end = _bounds(start, end)
    before = query_count()
    if start >= end:
        return _pack("zone_demand", {"zone": zone, "found": False, "empty_period": True}, before)
    try:
        row = _fetch(
        """
        SELECT count(*)::int AS slots,
               coalesce(sum(orders), 0)::int AS orders,
               coalesce(sum(rides), 0)::int AS rides
        FROM drivee_data.zone_demand
        WHERE zone = %s AND slot_start >= %s AND slot_start < %s
        """,
        [zone, start, end],
    )
    except HistoryUnavailable:
        return _unavailable("zone_demand")
    row = row[0]
    row["zone"] = zone
    row["found"] = row["slots"] > 0
    return _pack("zone_demand", row, before)


def zone_distance(zone_a, zone_b):
    zone_a = _zone_number(zone_a)
    zone_b = _zone_number(zone_b)
    if zone_a is None or zone_b is None:
        return _pack("zone_distance", {"found": False, "reason": "invalid_zone"}, query_count())
    before = query_count()
    try:
        rows = _fetch(
        """
        SELECT distance_km
        FROM drivee_data.zone_distances
        WHERE zone_a = %s AND zone_b = %s
        """,
        [zone_a, zone_b],
    )
    except HistoryUnavailable:
        return _unavailable("zone_distance")
    payload = {"zone_a": zone_a, "zone_b": zone_b, "found": bool(rows)}
    if rows:
        payload["distance_km"] = rows[0]["distance_km"]
    return _pack("zone_distance", payload, before)


def driver_summary(driver_id, start=None, end=None):
    earnings = driver_earnings(driver_id, start, end)
    bids = bid_stats(driver_id, start, end)
    notes = notification_stats(driver_id, start, end)
    before = earnings["queries"]
    payload = {
        "driver_id": driver_id,
        "found": earnings["data"]["found"],
        "earnings": earnings["data"],
        "bids": bids["data"],
        "notifications": notes["data"],
    }
    if earnings["data"].get("reason") == "invalid_driver":
        payload["reason"] = "invalid_driver"
    packed = _pack("summary", payload, query_count() - (earnings["queries"] + bids["queries"] + notes["queries"]))
    packed["queries"] = earnings["queries"] + bids["queries"] + notes["queries"]
    packed["context_bytes"] = len(json.dumps(payload, ensure_ascii=False, default=_jsonable).encode())
    del before
    return packed


def _reader_path():
    packaged = Path("/app/drivee_reader/feed_snapshots_reader.py")
    if packaged.is_file():
        return packaged
    return Path(__file__).resolve().parents[2] / "data" / "feed_snapshots_reader.py"


def _feed_roots():
    configured = os.environ.get("DRIVEE_DATA_DIR")
    if configured:
        candidates = [Path(configured)]
    else:
        candidates = [Path("/srv/drivee-data"), Path(__file__).resolve().parents[2] / "data"]
    for base in candidates:
        directory = base / "processed" / "feed_snapshots"
        if (directory / "manifest.json").is_file():
            index = base / "experiments" / "out" / "read_speed" / "rowgroups.sqlite"
            return directory, index
    return None


def _load_reader():
    path = _reader_path()
    if not path.is_file():
        raise FileNotFoundError(path)
    spec = importlib.util.spec_from_file_location("drivee_feed_snapshots_reader", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FeedSnapshots


def _open_reader():
    roots = _feed_roots()
    if roots is None:
        raise FileNotFoundError("historical feed is not mounted")
    data_dir, index_path = roots
    if not index_path.is_file():
        raise FileNotFoundError(index_path)
    return _load_reader()(data_dir, index_path, file_cache=1, release_unused=True)


def feed_pending():
    with _pending_lock:
        return _pending


def _change_pending(delta):
    global _pending
    with _pending_lock:
        _pending += delta


def _ensure_thread():
    global _thread
    with _thread_lock:
        if _closed:
            return False
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, name=_FEED_THREAD, daemon=True)
            _thread.start()
    return True


def _worker():
    while True:
        job = _jobs.get()
        try:
            if job is None:
                _close_reader()
                _change_pending(-1)
                return
            fn, box = job
            try:
                box["result"] = _run_reader(fn)
            except Exception as exc:
                box["error"] = exc
            finally:
                _change_pending(-1)
                box["done"].set()
        finally:
            _jobs.task_done()


def _with_reader(fn):
    if threading.current_thread().name.startswith(_FEED_THREAD):
        return _run_reader(fn)
    if _closed or not _ensure_thread():
        return {"available": False, "reason": "feed_closed"}
    box = {"done": threading.Event()}
    _change_pending(1)
    try:
        _jobs.put((fn, box), timeout=SLOT_WAIT_SECONDS)
    except queue.Full:
        _change_pending(-1)
        return {"available": False, "reason": "feed_busy"}
    if not box["done"].wait(READ_TIMEOUT_SECONDS):
        # The queued or running read still owns its slot and releases it when it finishes.
        return {"available": False, "reason": "feed_timeout"}
    if "error" in box:
        raise box["error"]
    return box["result"]


def _run_reader(fn):
    global _reader, _reader_failed, _reader_retry_delay
    if _closed:
        return {"available": False, "reason": "feed_closed"}
    if _reader is None:
        if monotonic() < _reader_retry_at:
            return {"available": False, "reason": _reader_failed}
        try:
            _reader = _open_reader()
        except Exception as exc:
            return _reader_failure(exc, "open")
    try:
        result = fn(_reader)
    except Exception as exc:
        arrow_error = getattr(getattr(_reader, "pa", None), "ArrowException", ())
        if isinstance(exc, (OSError, sqlite3.Error)) or isinstance(exc, arrow_error):
            try:
                _close_reader()
            except Exception:
                logger.warning("Historical reader cleanup failed")
            return _reader_failure(exc, "read")
        return {"available": False, "reason": exc.__class__.__name__}
    _reader_failed = None
    _reader_retry_delay = 0
    return result


def _reader_failure(exc, phase):
    global _reader_failed, _reader_retry_at, _reader_retry_delay
    _reader_failed = type(exc).__name__
    _reader_retry_delay = min(READER_RETRY_MAX_SECONDS, max(1, _reader_retry_delay * 2))
    _reader_retry_at = monotonic() + _reader_retry_delay
    logger.warning("Historical reader %s failed (%s), retry after %ss", phase, _reader_failed, _reader_retry_delay)
    return {"available": False, "reason": _reader_failed}


def _close_reader():
    global _reader
    reader = _reader
    _reader = None
    if reader is not None:
        reader.close()


def close_feed():
    """Close SQLite and Parquet on the feed thread, then let that thread exit.

    Uvicorn calls this from the public ASGI lifespan shutdown.
    """
    global _closed, _thread
    with _close_lock:
        if _closed:
            return
        _closed = True
        worker = _thread
    if worker is None:
        return
    if threading.current_thread() is worker:
        _close_reader()
        return
    _change_pending(1)
    try:
        _jobs.put(None, timeout=5)
    except queue.Full:
        _change_pending(-1)
        return
    worker.join(timeout=5)


def _batch_rows(reader, method, args, columns, cap):
    rows = []
    total = 0
    for batch in method(*args, columns=columns):
        total += batch.num_rows
        if len(rows) < cap:
            data = batch.to_pydict()
            take = min(cap - len(rows), batch.num_rows)
            for index in range(take):
                rows.append({key: data[key][index] for key in data})
        del batch
    return total, rows


def _pairs(order_ids, pickup_m, cap):
    orders = list(order_ids or [])
    pickups = list(pickup_m or [])
    count = min(len(orders), len(pickups))
    return {
        "orders_in_snapshot": count,
        "orders": [
            {"order_id": orders[index], "pickup_m": pickups[index]}
            for index in range(min(cap, count))
        ],
    }


def last_snapshot(driver_id, start=None, end=None):
    driver_id = _driver_id(driver_id)
    if driver_id is None:
        return _invalid("last_snapshot")
    start, end = _bounds(start, end)

    def read(reader):
        if start >= end:
            return {"available": True, "found": False, "empty_period": True, "driver_id": driver_id}
        chosen = reader.last_snapshot(int(driver_id), start, end)
        if chosen is None or chosen.num_rows == 0:
            return {"available": True, "found": False, "driver_id": driver_id}
        data = chosen.to_pydict()
        row = {key: data[key][0] for key in data}
        payload = {
            "available": True,
            "found": True,
            "driver_id": driver_id,
            "ts": row.get("ts"),
            "shift_id": row.get("shift_id"),
            "driver_zone": row.get("driver_zone"),
            "radius_m": row.get("radius_m"),
        }
        payload.update(_pairs(row.get("order_ids"), row.get("pickup_m"), SNAPSHOT_ORDERS))
        return payload

    result = _with_reader(read)
    return _pack("last_snapshot", result, query_count())


def feed_driver(driver_id, days=None, cap=DETAIL_LIMIT):
    driver_id = _driver_id(driver_id)
    if driver_id is None:
        return _invalid("feed_driver")
    if days is not None:
        days = list(days)[:21]

    def read(reader):
        total, rows = _batch_rows(
            reader, reader.driver, (int(driver_id), days), ("driver_id", "ts", "driver_zone"), cap
        )
        return {"available": True, "driver_id": driver_id, "rows": total, "sample": rows}

    return _pack("feed_driver", _with_reader(read), query_count())


def feed_shift(shift_id, cap=DETAIL_LIMIT):
    if isinstance(shift_id, bool) or not isinstance(shift_id, int) or not 1 <= shift_id <= 2_147_483_647:
        return _pack("feed_shift", {"found": False, "reason": "invalid_shift"}, query_count())

    def read(reader):
        total, rows = _batch_rows(
            reader, reader.shift, (int(shift_id),), ("shift_id", "driver_id", "ts"), cap
        )
        return {"available": True, "shift_id": shift_id, "rows": total, "sample": rows}

    return _pack("feed_shift", _with_reader(read), query_count())


def replay_frames(shift_id, start, end, carry_start=None):
    def read(reader):
        frames = []
        if carry_start is not None and carry_start < start:
            row = reader.last_shift_snapshot(shift_id, carry_start, start)
            if row is not None:
                pairs = tuple((str(key), distance) for key, distance in zip(row["order_ids"], row["pickup_m"], strict=True))
                frames.append(((row["ts"] - start).total_seconds(), pairs, row.get("driver_zone")))
        for batch in reader.shift_window(shift_id, start, end):
            for row in batch.to_pylist():
                pairs = tuple((str(key), distance) for key, distance in zip(row["order_ids"], row["pickup_m"], strict=True))
                frames.append(((row["ts"] - start).total_seconds(), pairs, row.get("driver_zone")))
        return {"available": True, "frames": sorted(frames, key=lambda frame: frame[0])}

    result = _with_reader(read)
    if not result["available"]:
        raise HistoryUnavailable(result["reason"])
    return result["frames"]


def feed_between(start, end, cap=DETAIL_LIMIT):
    start, end = _bounds(start, end)

    def read(reader):
        if start >= end:
            return {"available": True, "found": False, "empty_period": True, "rows": 0}
        total, rows = _batch_rows(
            reader, reader.between, (start, end), ("ts", "driver_id", "driver_zone"), cap
        )
        return {"available": True, "rows": total, "sample": rows}

    return _pack("feed_between", _with_reader(read), query_count())


def normalize_phrase(text):
    return " ".join(re.findall(r"[а-яёa-z0-9]+", text.lower().replace("ё", "е")))


def classify_history_question(text):
    phrase = normalize_phrase(text)
    distance = re.fullmatch(r"расстояние между зонами (\d+) и (\d+)", phrase)
    if distance:
        return "distance", {"zone_a": int(distance[1]), "zone_b": int(distance[2])}
    demand = re.fullmatch(r"исторический спрос(?: зоны (other|\d+))?", phrase)
    if demand:
        return "zone_demand", {"zone": demand[1] or "1"}
    patterns = (
        ("earnings", r"мой заработок|сколько я заработал|заработок за декабрь|исторический заработок"),
        ("shifts", r"мои смены|история смен"),
        ("bids", r"мои ставки|история ставок"),
        ("notifications", r"мои уведомления|история уведомлений"),
        ("summary", r"сводка по истории|историческая сводка|как я работал в декабре"),
        ("last_snapshot", r"последний снимок|историческая лента"),
    )
    for topic, pattern in patterns:
        if re.fullmatch(pattern, phrase):
            return topic, {}
    return None, {}


def reply_for_driver(text, driver_id, start=None, end=None):
    """Return a short historical answer, or None when this is not a history question."""
    if driver_id is None:
        return None
    topic, extra = classify_history_question(text)
    if topic is None:
        return None
    reset_query_count()
    if topic == "earnings":
        packed = driver_earnings(driver_id, start, end)
    elif topic == "shifts":
        packed = driver_shifts(driver_id, start, end)
    elif topic == "bids":
        packed = bid_stats(driver_id, start, end)
    elif topic == "notifications":
        packed = notification_stats(driver_id, start, end)
    elif topic == "summary":
        packed = driver_summary(driver_id, start, end)
    elif topic == "zone_demand":
        packed = zone_demand(extra["zone"], start, end)
    elif topic == "distance":
        packed = zone_distance(extra["zone_a"], extra["zone_b"])
    else:
        packed = last_snapshot(driver_id, start, end)
    return {
        "text": _speak(topic, packed["data"]),
        "context_bytes": packed["context_bytes"],
        "queries": packed["queries"],
        "topic": topic,
        "data": packed["data"],
    }


def _speak(topic, data):
    prefix = "По истории декабря 2025, это не текущие заказы. "
    if data.get("available") is False:
        reason = data.get("reason")
        if reason == "feed_busy":
            return prefix + "Историческая лента занята. Повтори запрос чуть позже."
        if reason == "feed_timeout":
            return prefix + "Чтение исторической ленты не успело завершиться. Повтори запрос."
        if reason == "history_unavailable":
            return prefix + "Историческая база сейчас недоступна."
        return prefix + "Историческая лента сейчас не подключена."
    if data.get("reason") == "invalid_driver":
        return prefix + "Идентификатор водителя не входит в допустимый диапазон."
    if data.get("reason") == "invalid_zone":
        return prefix + "Такой зоны в истории нет."
    if data.get("reason") == "invalid_shift":
        return prefix + "Такой смены в истории нет."
    if data.get("empty_period"):
        return prefix + "В выбранном периоде записей нет."
    if topic == "earnings":
        if not data["found"]:
            return prefix + "Смен этого водителя в истории нет."
        return prefix + f"Заработок {data['earnings']} ₽, поездок {data['rides']}, смен {data['shifts']}."
    if topic == "shifts":
        if not data["found"]:
            return prefix + "Смен этого водителя в истории нет."
        return prefix + f"В выборке {len(data['shifts'])} смен."
    if topic == "bids":
        if not data["found"]:
            return prefix + "Ставок этого водителя в истории нет."
        total = sum(item["bids"] for item in data["outcomes"])
        return prefix + f"Ставок {total}."
    if topic == "notifications":
        if not data["found"]:
            return prefix + "Уведомлений этому водителю в истории нет."
        total = sum(item["notifications"] for item in data["statuses"])
        return prefix + f"Уведомлений {total}."
    if topic == "summary":
        if not data["found"]:
            return prefix + "Смен этого водителя в истории нет."
        earnings = data["earnings"]
        return prefix + f"Заработок {earnings['earnings']} ₽ за {earnings['rides']} поездок."
    if topic == "zone_demand":
        if not data["found"]:
            return prefix + f"Спроса зоны {data['zone']} в этом периоде нет."
        return prefix + f"Зона {data['zone']}: заказов в слотах {data['orders']}, поездок {data['rides']}."
    if topic == "distance":
        if not data["found"]:
            return prefix + "Расстояния между этими зонами в истории нет."
        return prefix + f"Расстояние {data['distance_km']} км."
    if not data.get("found"):
        return prefix + "Снимка ленты этого водителя в периоде нет."
    return prefix + f"Последний снимок в зоне {data.get('driver_zone')}, заказов в кадре {data.get('orders_in_snapshot', 0)}."
