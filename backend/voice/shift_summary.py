"""Report archived shifts and account for waiting in simulated shifts."""
from . import replay
from .word_forms import plural

BREAK_INTERVAL = 2 * 60 * 60
BREAK_SNOOZE = 30 * 60


def break_due(state, now):
    if state.get("break_advice_acknowledged"):
        return False
    if state["stage"] != "offer" or state.get("work_state") or state.get("replay_ended") or state.get("earnings", {}).get("offer"):
        return False
    start = state.get("replay", {}).get("started_at", state.get("shift_timing", {}).get("since", now))
    return start is not None and now >= state.get("break_due_at", start + BREAK_INTERVAL)


def demo_clock(state, now):
    shift = state.get("replay")
    if not shift:
        return now
    duration = (replay.instant(shift["end"]) - replay.instant(shift["start"])).total_seconds()
    return max(shift["started_at"], min(now, shift["started_at"] + duration))


def is_waiting(state):
    return state["stage"] in ("offer", "completed") and not state.get("work_state")


def track(state, now):
    stamp = demo_clock(state, now)
    timing = state.get("shift_timing")
    if timing is None:
        partial = bool(state.get("order") or state.get("completed_fares") or state.get("ratings"))
        start = stamp if partial else state.get("replay", {}).get("started_at", stamp)
        timing = state["shift_timing"] = {
            "since": start, "seconds": 0, "waiting_since": start if is_waiting(state) else None, "partial": partial,
        }
    waiting_since = timing["waiting_since"]
    if is_waiting(state):
        if waiting_since is None:
            timing["waiting_since"] = stamp
    elif waiting_since is not None:
        timing["seconds"] += max(0, stamp - waiting_since)
        timing["waiting_since"] = None


def archived_idle(metadata):
    start, end = (replay.instant(metadata[key]) for key in ("start", "end"))
    rows = replay.archive_rows("""
        SELECT b.order_id, b.accept_ts, b.done_ts, o.cancel_ts
        FROM drivee_data.bids b JOIN drivee_data.orders o USING (order_id)
        WHERE b.driver_id = %s AND b.shift_id = %s AND b.accept_ts IS NOT NULL
          AND b.bid_ts >= %s AND b.bid_ts < %s
    """, [metadata["driver_id"], metadata["shift_id"], start, end])
    completed = {row["order_id"] for row in rows if row["done_ts"] is not None}
    if len(completed) != metadata["rides"]:
        return None
    intervals = []
    for row in rows:
        stop = row["done_ts"] or row["cancel_ts"]
        if not stop or stop < row["accept_ts"]:
            return None
        lower, upper = max(start, row["accept_ts"]), min(end, stop)
        if lower < upper:
            intervals.append((lower, upper))
    idle = 0
    cursor = start
    for lower, upper in sorted(intervals):
        idle += max(0, (lower - cursor).total_seconds())
        cursor = max(cursor, upper)
    return idle + (end - cursor).total_seconds()


def duration_text(seconds):
    hours, minutes = divmod(int(seconds) // 60, 60)
    parts = []
    if hours:
        parts.append(f'{hours} {plural(hours, ("час", "часа", "часов"))}')
    if minutes or not hours:
        parts.append(f'{minutes} {plural(minutes, ("минута", "минуты", "минут"))}')
    return " ".join(parts)


def answer(state, now, metadata=None, idle=None):
    if metadata:
        earnings, rides = metadata["earnings"], metadata["rides"]
        scope = f'За архивную смену №{metadata["shift_id"]}'
        elapsed = (replay.instant(metadata["end"]) - replay.instant(metadata["start"])).total_seconds()
        idle_text = "Данных о простое недостаточно." if idle is None else (
            f"Без активного заказа — примерно {duration_text(idle)}, включая возможные перерывы."
        )
    else:
        fares = state.get("completed_fares", {})
        earnings, rides = sum(fares.values()), len(fares)
        incomplete = state.get("income_history_incomplete") or ("completed_fares" not in state and state.get("ratings"))
        scope = "По учтённым поездкам демосмены" if incomplete else (
            "За текущий фрагмент" if state.get("replay", {}).get("shift_id") else "За демосмену"
        )
        timing = state["shift_timing"]
        stamp = demo_clock(state, state.get("shift_ended_at", now))
        elapsed = max(0, stamp - timing["since"])
        since = timing["waiting_since"]
        idle = timing["seconds"] + (max(0, stamp - since) if since is not None else 0)
        period = "с начала учёта" if timing["partial"] else "в демо"
        idle_text = f"Без активного заказа {period} — {duration_text(idle)}."
    if idle is not None and idle >= 300 and idle >= elapsed * .35:
        tip = "При долгом ожидании проверь спрос в соседнем районе."
    elif rides == 0:
        tip = "Перед следующим выездом посмотри, где выше спрос."
    else:
        tip = "Сравнивай заказы по доходу в час с учётом подачи."
    return (f'{scope} — {earnings} {plural(earnings, ("рубль", "рубля", "рублей"))}, '
            f'{rides} {plural(rides, ("поездка", "поездки", "поездок"))}. {idle_text} {tip}')
