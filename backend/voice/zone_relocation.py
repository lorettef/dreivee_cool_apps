"""Zone demand and relocation advice at the CSV replay clock."""
from collections import Counter, defaultdict
from datetime import timedelta
from math import ceil
from statistics import median

from django.db import transaction

from . import replay
from . import shift_planning


def forecast(state, period, requested=None):
    clock = shift_planning.clock(state)
    counts, _ = shift_planning.visible_pickups(state, clock)
    visible = {int(name[5:]): count for name, count in counts.items()
               if name.startswith("Зона ") and name[5:].isdecimal()}
    if not period and visible:
        zone = requested or min(visible, key=lambda z: (-visible[z], z))
        return zone, f"Зона {zone}. Видимых заявок сейчас — {visible.get(zone, 0)}."
    # For a future interval, compare the same quarter hour on prior dates.
    # Never inspect the replay's future, even when the whole archive is mounted.
    shift = state["replay"]
    if period and shift.get("shift_id") == replay.SYNTHETIC_ARCHIVE_ID:
        volumes = {21: 4, 22: 2}
        zone = requested or 21
        if zone in volumes:
            return zone, f"Зона {zone}. По демоданным через полчаса ожидается около {volumes[zone]} заявок за 15 минут."
    if not shift.get("final_session") and not shift.get("public_demo"):
        end = clock.replace(minute=clock.minute // 15 * 15, second=0, microsecond=0)
        if period:
            slot = (end + timedelta(minutes=period)).time()
            query = """SELECT zone, avg(orders) AS volume FROM drivee_data.zone_demand
                       WHERE slot_start >= %s AND slot_start < %s AND slot_start::time = %s
                       AND zone ~ '^[1-9][0-9]*$' GROUP BY zone HAVING count(*) >= 2"""
            args = [end.date() - timedelta(days=14), end.date(), slot]
        else:
            query = """SELECT zone, sum(orders) AS volume FROM drivee_data.zone_demand
                       WHERE slot_start >= %s AND slot_start < %s AND zone ~ '^[1-9][0-9]*$'
                       GROUP BY zone HAVING count(DISTINCT slot_start) = 4"""
            args = [end - timedelta(hours=1), end]
        try:
            with transaction.atomic():
                rows = replay.archive_rows(query, args)
        except replay.ArchiveUnavailable:
            rows = []
        volumes = {int(row["zone"]): row["volume"] for row in rows}
        zone = requested or (min(volumes, key=lambda z: (-volumes[z], z)) if volumes else None)
        if zone in volumes and (requested or volumes[zone] > 0):
            count = round(volumes[zone])
            if period:
                return zone, f"Зона {zone}. По истории через полчаса ожидается около {count} заявок за 15 минут."
            return zone, f"Зона {zone}. За последний полный час поступило заявок — {count}."
    return None, ("Для прогноза через полчаса мало истории." if period else "Пока мало данных о спросе в зонах.")


def apply_demand(state, cmd, context, sequence):
    action = cmd["action"]
    previous = state.get("demand", {})
    period = cmd.get("period", previous.get("period", 0))
    zone = cmd.get("value")
    if zone is not None and not 1 <= zone <= 9007199254740991:
        return "Укажите положительный номер зоны."
    if action == "demand_depart" and (state.get("replay_ended") or state.get("work_state")):
        return "Поиск по пути доступен во время активной смены."
    if action == "demand_cancel_route":
        if not context.get("destination_zone"):
            return "Сейчас поиск по пути выключен."
        text = "Поиск заказов по пути выключен."
    elif action == "demand_depart":
        if cmd.get("district"):
            return "В этой смене укажите номер зоны."
        label = previous.get("district", "").removeprefix("Зона ")
        last_zone = int(label) if label.isdecimal() else None
        if not previous:
            last_zone = state.get("zone_advice", {}).get("zone")
        zone = zone or context.get("map_zone") or last_zone
        if not zone:
            return "В какую зону поедем? Назовите номер зоны."
        if state["replay"].get("final_session"):
            timeline = replay.csv_timeline(state["replay"])
            if not timeline or str(zone) not in timeline[0].get("distances_m", {}):
                return "Этой зоны нет в матрице текущей смены."
        text = f"Ищу заказы по пути в зону {zone}."
    elif action == "demand_events":
        text = "В этой смене нет данных о мероприятиях по зонам."
    elif action == "demand_show" and not zone:
        return "В этой смене укажите номер зоны."
    else:
        zone, text = forecast(state, period, zone)
    state["demand"] = dict(action=action, sequence=sequence, period=period,
                           district=f"Зона {zone}" if zone else "", plan_text=text)
    return text


def archive_estimates(origin, clock):
    # Exclude the still-open quarter hour: its totals include later orders.
    end = clock.replace(minute=clock.minute // 15 * 15, second=0, microsecond=0)
    with transaction.atomic():
        rows = replay.archive_rows("""
            WITH slots AS (
                SELECT zone, slot_start, orders FROM drivee_data.zone_demand
                WHERE slot_start >= %s AND slot_start < %s
            )
            SELECT d.zone_b AS zone, d.distance_km, sum(s.orders) AS orders
            FROM drivee_data.zone_distances d JOIN slots s ON s.zone = d.zone_b::text
            WHERE d.zone_a = %s AND (SELECT count(DISTINCT slot_start) FROM slots) = 4
            GROUP BY d.zone_b, d.distance_km HAVING sum(s.orders) >= 3
        """, [end - timedelta(hours=1), end, origin])
    return {row["zone"]: (ceil(60 / row["orders"]), ceil(row["distance_km"] * 2)) for row in rows}


def fragment_estimates(dataset, origin, elapsed):
    # A standalone fragment has neither map geometry nor citywide demand.
    # Count each new request once, only after it appeared on screen.
    if not dataset or elapsed < 60:
        return {}
    _, orders, frames, _, notices = dataset
    seen = {key for stamp, entries in frames if stamp <= elapsed for key, _ in entries}
    seen.update(key for stamp, key, *_ in notices if stamp <= elapsed)
    counts = Counter()
    durations = defaultdict(list)
    for key in seen.intersection(orders):
        created, order = orders[key]
        pickup, dropoff = str(order["pickup_area"]), str(order["dropoff_area"])
        if created > elapsed or not pickup.isdecimal():
            continue
        if created >= 0:
            counts[int(pickup)] += 1
        if int(pickup) == origin and dropoff.isdecimal():
            durations[int(dropoff)].append(order["trip_minutes"])
    return {zone: (ceil(elapsed / 60 / count), 0 if zone == origin else ceil(median(durations[zone])))
            for zone, count in counts.items() if count >= 3 and (zone == origin or durations[zone])}


def after_dropoff(shift, area, now):
    insufficient = {"title": "Мало данных для совета о переезде",
                    "detail": "Для сравнения нужны зона высадки, частота заявок и время дороги.",
                    "speech": "Пока мало данных, чтобы советовать переезд."}
    if not str(area).isdecimal():
        return insufficient
    origin = int(area)
    elapsed = max(0, now - shift["started_at"])
    clock = replay.instant(shift["start"]) + timedelta(seconds=elapsed)
    estimates = {}
    if not shift.get("final_session") and not shift.get("public_demo"):
        try:
            estimates = archive_estimates(origin, clock)
        except replay.ArchiveUnavailable:
            pass
    if origin not in estimates or len(estimates) < 2:
        if shift.get("final_session"):
            dataset = replay.final_slice(shift["final_session"])
        else:
            dataset = replay.configured_slice(shift["shift_id"], public=shift.get("public_demo", False))
        estimates = fragment_estimates(dataset, origin, elapsed)
    if origin not in estimates or len(estimates) < 2:
        return insufficient
    local, _ = estimates[origin]
    target = min(estimates, key=lambda z: (sum(estimates[z]), z != origin, estimates[z][1], z))
    if target == origin:
        return {"title": f"Лучше остаться в зоне {origin}",
                "detail": f"Следующая заявка здесь ожидается примерно через {local} мин. С учётом дороги переезд займёт не меньше времени.",
                "speech": f"Останься в зоне {origin}. С учётом дороги здесь быстрее."}
    wait, travel = estimates[target]
    return {"title": f"Лучше переехать в зону {target}", "zone": target,
            "detail": f"В зоне {origin} до новой заявки около {local} мин. До зоны {target} ехать {travel} мин, там ожидание около {wait} мин.",
            "speech": f"Рекомендую зону {target}. С учётом дороги следующая заявка ожидается раньше."}
