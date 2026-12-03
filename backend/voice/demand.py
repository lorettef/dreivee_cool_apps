"""District demand and hourly recommendations from the map's demo history."""
import json
import re
from datetime import date
from pathlib import Path
from . import shift_planning


DATA_DIR = Path(__file__).resolve().parents[2] / "frontend/app/shift/data"
HISTORY = json.loads((DATA_DIR / "earnings-history.json").read_text(encoding="utf-8"))
EVENT_SCHEDULE = json.loads((DATA_DIR / "events.json").read_text(encoding="utf-8"))
EVENT_IDS = tuple(EVENT_SCHEDULE["events"])
DISTRICTS = HISTORY["districts"]
FIRST_HOUR = HISTORY["firstHour"]
DAY_NAMES = ("понедельник", "вторник", "среду", "четверг", "пятницу", "субботу", "воскресенье")
DAY_PATTERN = "|".join(DAY_NAMES)
PLAN_QUESTION = r"(?:(?:когда и где|где и когда|когда|где) (?:мне )?(?:выгоднее|лучше)(?: работать| выйти на (?:линию|смену))?|покажи (?:тенденции заработка|когда и где выгоднее))"
PLAN_FILTERS = rf"(?: (?:в|во|на) (?P<day>{DAY_PATTERN}))?(?: в (?P<hour>[01]?\d|2[0-3])(?: 00| часов?)?)?"
WAIT = ("10–15 минут", "5–9 минут", "2–4 минуты")
DISTRICT_NAMES = tuple(DISTRICTS)
PERIOD = r"(?:сейчас|через (?:30|тридцать) мин(?:ут|уты)?|через полчаса)"


def local_intent(phrase, state):
    if re.fullmatch(
        r"(?:какие (?:мероприятия|события) (?:скоро (?:закончатся|завершатся)|(?:заканчиваются|закончатся) скоро)|"
        r"покажи (?:ближайшие )?(?:мероприятия|события)(?: на карте)?)"
        r"(?: и где (?:будет|ждать) больше заказов)?", phrase
    ):
        return {"action": "demand_events"}
    prompt = re.sub(r"\bсегодня\b", "", phrase)
    prompt = " ".join(prompt.split())
    question = rf"(?:{PLAN_QUESTION}|когда и где (?:мне )?выйти на линию|где (?:мне )?выйти на линию)"
    plan = re.fullmatch(question + PLAN_FILTERS, prompt)
    previous = state.get("demand") or {}
    if not plan and previous.get("action") == "demand_plan" and phrase.startswith("а в"):
        plan = re.fullmatch("а" + PLAN_FILTERS, phrase)
    if plan:
        weekday = DAY_NAMES.index(plan["day"]) if plan["day"] else None
        if phrase.startswith("а в") and weekday is None:
            weekday = previous.get("weekday")
        return {"action": "demand_plan", "weekday": weekday, "today": "сегодня" in phrase,
                "hour": int(plan["hour"]) if plan["hour"] is not None else None}
    if re.fullmatch(r"(?:отмени|отменить|сбрось) (?:этот )?маршрут(?: в (?:район|зону))?", phrase):
        return {"action": "demand_cancel_route"}
    followup = re.fullmatch(rf"(?:а )?({PERIOD})", phrase)
    if followup and state.get("demand"):
        phrase = "куда поехать " + followup[1]
    forecast = re.fullmatch(
        rf"(?:куда (?:лучше |выгоднее )?(?:поехать|ехать)|где (?:сейчас )?(?:выше спрос|больше заказов)|покажи спрос)(?: ({PERIOD}))?",
        phrase)
    if forecast and (state["stage"] == "offer" or forecast[1] or phrase != "куда ехать"):
        return {"action": "demand_forecast", "period": 30 if (forecast[1] or "").startswith("через") else 0}
    if phrase in ("поехали туда", "поедем туда", "едем туда", "построй маршрут туда"):
        return {"action": "demand_depart"}
    if state.get("replay", {}).get("shift_id"):
        route = re.fullmatch(r"(?:найди|найти|ищи|покажи|включи поиск) заказы по пути в зону ([1-9][0-9]{0,8}|other)", phrase)
        if route:
            if route[1] == "other":
                return {"action": "demand_depart", "district": route[1]}
            return {"action": "demand_depart", "value": int(route[1])}
        zone = re.fullmatch(r"(покажи|едем в|поехали в|поедем в) зону ([1-9][0-9]{0,8})(?: на карте)?", phrase)
        if zone:
            return {"action": "demand_show" if zone[1] == "покажи" else "demand_depart", "value": int(zone[2])}
    show = re.fullmatch(r"покажи(?: мне)?(?: на карте)? (?:район )?(.+?)(?: район)?(?: на карте)?", phrase)
    if show:
        for name in DISTRICTS:
            stem = name.lower()[:-2] if name.endswith(("ый", "ий")) else name.lower()
            if name == "Сайсары":
                stem = "сайсар"
            if re.fullmatch(re.escape(stem) + r"(?:е|а|ах|ы|ый|ий|ом|ем|ого)?", show[1]):
                return {"action": "demand_show", "district": name}
    return None


def plan_earnings(state, cmd, sequence):
    day, hour = cmd.get("weekday"), cmd.get("hour")
    now = shift_planning.clock(state)
    today = cmd.get("today", False)
    if today:
        day = now.weekday()
    shift = state.get("replay") or {}
    csv_shift = bool(shift.get("shift_id"))
    counts, new_orders = shift_planning.visible_pickups(state, now)
    slots = (
        (weekday, name, FIRST_HOUR + index, (rate * HISTORY["weekdayPercent"][weekday] + 500) // 1000 * 10,
         zone["typicalOrders"][index])
        for weekday in range(len(DAY_NAMES))
        for name, zone in DISTRICTS.items()
        for index, rate in enumerate(zone["rates"])
    )
    if shift.get("public_demo"):
        from .replay import SYNTHETIC_ARCHIVE_ID
        slots = ((now.weekday(), "Зона 21", now.hour, 850, 4),) if shift["shift_id"] == SYNTHETIC_ARCHIVE_ID else ()
    elif csv_shift:
        slots = shift_planning.archive_slots(date.fromisoformat(shift["start"][:10]))
    best = shift_planning.choose(slots, day, hour, now, counts, today)
    if best is None:
        if not shift:
            return "На этот час нет истории заработка в демоданных."
        answer = ("Для этого времени мало истории завершённых смен." if csv_shift
                  else "На этот час нет истории заработка в демоданных.")
        name = ""
        if counts and day in (None, now.weekday()) and hour in (None, now.hour):
            name, count = counts.most_common(1)[0]
            answer += f" {name}. Видимых заказов сейчас — {count}."
        state["demand"] = dict(action="demand_plan", sequence=sequence, period=0,
                               district=name if csv_shift else "", plan_text=answer)
        if day is not None:
            state["demand"]["weekday"] = day
        if hour is not None:
            state["demand"]["hour"] = hour
        return answer
    weekday, name, start, rate, typical_orders = best
    state["demand"] = dict(action="demand_plan", sequence=sequence, period=0,
                           district=name, weekday=weekday, hour=start)
    preposition = "Во" if weekday == 1 else "В"
    if csv_shift:
        answer = f"{preposition} {DAY_NAMES[weekday]} в {start}:00 — {name.lower()}. По таким сменам около {rate} рублей в час."
    else:
        answer = f"{preposition} {DAY_NAMES[weekday]} с {start} до {start + 1} в районе «{name}» обычно около {rate} рублей в час."
    if (weekday, start) == (now.weekday(), now.hour) and counts[name]:
        if typical_orders is not None and new_orders[name] > typical_orders:
            answer += f" Новых заказов уже {new_orders[name]}, обычно за час — {typical_orders:g}."
        else:
            answer += f" Видимых заказов сейчас — {counts[name]}."
    if shift:
        state["demand"]["plan_text"] = answer
    return answer


def show_upcoming_event(state, sequence):
    start = EVENT_SCHEDULE["shiftStart"]
    window = EVENT_SCHEDULE["windowMinutes"]
    candidates = []
    for event_id, event in EVENT_SCHEDULE["events"].items():
        period = (event["endsAt"] - start) // window
        if period in (0, 1) and event["extraPickups"] > 0:
            orders = event["baselineOrders"][period] + event["extraPickups"]
            candidates.append((orders, -event["endsAt"], event_id, period))
    if not candidates:
        return "В ближайший час нет мероприятий, после которых ожидаем больше заказов."
    _, _, event_id, period = max(candidates)
    event = EVENT_SCHEDULE["events"][event_id]
    state["demand"] = dict(action="demand_events", sequence=sequence, district=event["district"],
                           period=period * window, event_id=event_id)
    hour, minute = divmod(event["endsAt"], 60)
    return (f'В {hour}:{minute:02} в районе «{event["district"]}» закончится {event["title"].lower()}. '
            f'Больше заказов ожидаем {event["exit"]}.')


def apply(state, cmd, context):
    previous = state.get("demand") or {}
    action = cmd["action"]
    csv_shift = bool(state.get("replay", {}).get("shift_id"))
    if action == "demand_cancel_route" and not csv_shift:
        if state["stage"] != "offer" or not context.get("district_drive") or previous.get("action") != "demand_depart":
            return "Сейчас нет маршрута в район."
        state["demand"] = {**previous, "sequence": previous["sequence"] + 1, "action": action}
        return "Маршрут в район отменён."
    if state["stage"] != "offer" or (state.get("earnings") or {}).get("offer"):
        return "Карту спроса можно открыть, когда вы свободны."
    if context.get("district_drive"):
        return "Вы уже едете в район. Сначала завершите или отмените маршрут."
    if action == "demand_plan":
        return plan_earnings(state, cmd, previous.get("sequence", 0) + 1)
    if csv_shift:
        from .zone_relocation import apply_demand
        return apply_demand(state, cmd, context, previous.get("sequence", 0) + 1)
    if action == "demand_events":
        return show_upcoming_event(state, previous.get("sequence", 0) + 1)
    period = cmd.get("period", context.get("map_period", previous.get("period", 0)))
    district = cmd.get("district")
    if action == "demand_forecast":
        district = max(DISTRICTS, key=lambda name: (DISTRICTS[name]["demand"][period // 30], DISTRICTS[name]["rates"][18 - FIRST_HOUR]))
    elif action == "demand_depart":
        if not district:
            last_event = previous.get("event_id") if previous.get("action") == "demand_events" else None
            event_id = context.get("map_event_id", last_event)
            event = EVENT_SCHEDULE["events"].get(event_id)
            district = context.get("map_district") or (event["district"] if event else previous.get("district"))
            if event and event["district"] == district:
                state["demand"] = dict(action=action, sequence=previous.get("sequence", 0) + 1,
                                       district=district, period=period, event_id=event_id)
                return f'Маршрут построен. Точка назначения — {event["exitName"].lower()}.'
    if district not in DISTRICTS:
        return "Какой район показать?" if action == "demand_show" else "В какой район поедем? Назовите район Якутска."
    state["demand"] = dict(sequence=previous.get("sequence", 0) + 1, action=action, period=period, district=district)
    if action == "demand_depart":
        return f"Едем в район «{district}»."
    if action == "demand_show":
        return f"Показываю район «{district}»."
    wait = WAIT[DISTRICTS[district]["demand"][period // 30]]
    when = "Через полчаса" if period else "Сейчас"
    return f"{when} советую район «{district}». До заказа примерно {wait}."
