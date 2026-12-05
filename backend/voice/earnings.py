"""Driver-authorized automatic replies."""
import re
from . import order_scoring, work_area

PREFERENCE_FIELDS = ("min_fare", "max_pickup", "max_pickup_m", "work_area", "home_direction", "city_only")
OFFER_SENT = "Отклик отправлен. Ждём ответа пассажира."


def initial_mode(preferences=None):
    return {**dict(enabled=False, configuring=False, min_fare=None, max_pickup=None, max_pickup_m=None,
                   work_area=None, home_direction=None, city_only=False, offer=None),
            **{key: value for key, value in (preferences or {}).items() if key in PREFERENCE_FIELDS}}


MODE = r"(?:режим (?:заработка|заработок)|авто ?отклик(?:и)?)"
PREFIX = r"(?:(?:можешь|давай|пожалуйста) )?"
STOP = re.compile(rf"{PREFIX}(?:выключи|выключить|отключи|отключить|останови|остановить|заверши|стоп) (?:мне )?{MODE}(?: пожалуйста)?")
START = re.compile(rf"{PREFIX}(?:(?:включи|включить|запусти|запустить|активируй) (?:(?:пожалуйста|мне) )?{MODE}|откликайся сама|начинай работать|начни работать)\b(?: пожалуйста\b)?")
STATUS = re.compile(rf"(?:(?:есть ли|есть|у тебя есть|есть ли у тебя|как включить) {MODE}|{MODE} (?:включен|работает))")
CLEAR_MIN_FARE = re.compile(
    rf"{PREFIX}(?:убери|убрать|сними|снять|сбрось|сбросить|отмени|отменить) "
    r"(?:ограничени[ея] по цене|минимальную цену|минимум по цене)(?: пожалуйста)?"
)
WORDS = {
    "одной": 1, "одну": 1, "двух": 2, "две": 2, "трех": 3, "три": 3,
    "четырех": 4, "четыре": 4, "пяти": 5, "пять": 5, "шести": 6, "шесть": 6,
    "семи": 7, "семь": 7, "восьми": 8, "восемь": 8, "девяти": 9, "девять": 9,
    "десяти": 10, "десять": 10, "двадцать": 20, "тридцать": 30, "сорок": 40,
    "пятьдесят": 50, "пятидесяти": 50, "шестьдесят": 60, "семьдесят": 70,
    "восемьдесят": 80, "девяносто": 90, "сто": 100, "двести": 200, "триста": 300,
    "четыреста": 400, "пятьсот": 500, "пятисот": 500, "шестьсот": 600,
    "шестисот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900, "тысячи": 1000,
}
FARE = re.compile(r"(?:(?:заказы?|ставка|цена|цена поездки) )?(?:от|не ниже|не дешевле|минимум) (\d+)(?: руб\w*)?")
PICKUP = re.compile(r"(?:(?:с )?подач\w* )(?:до|не более|не дольше|максимум) (\d+)(?: мин\w*)?")
DISTANCE = re.compile(r"(?:подач\w* )?(?:не дальше|не более|до) (\d+) (км|километр\w*|м|метр\w*)(?= |$)")
CITY_ONLY = re.compile(r"(?:в область не беру|не бери(?: заказы)? в область|только по городу|в область (?:теперь )?можно|бери(?: заказы)? и в область)\b")


def city_only_value(match):
    return not (match[0].endswith("можно") or match[0].startswith("бери"))


def earnings_intent(phrase, state):
    if STATUS.fullmatch(phrase):
        return {"action": "earnings_status"}
    if STOP.fullmatch(phrase):
        return {"action": "earnings_stop"}
    if CLEAR_MIN_FARE.fullmatch(phrase):
        return {"action": "earnings_configure", "min_fare": None, "preference_only": True}
    mode = state.get("earnings") or initial_mode()
    suggestion = mode.get("suggested_fare")
    if suggestion and mode["configuring"]:
        if phrase in ("да", "давай", "подходит", "да подходит", "согласен", "согласна", "хорошо", "оставь так"):
            return {"action": "earnings_configure", "min_fare": suggestion}
        if phrase in ("нет", "отмена", "отмени"):
            return {"action": "earnings_stop"}
        phrase = phrase.removeprefix("нет ").removeprefix("давай ")
        if phrase.split() and (phrase.split()[0].isdigit() or phrase.split()[0] in WORDS):
            phrase = "от " + phrase
    start = START.match(phrase)
    city = CITY_ONLY.fullmatch(phrase)
    if city:
        return {"action": "earnings_configure", "city_only": city_only_value(city), "preference_only": True}
    location = (phrase.startswith(("работаю только", "работаем только", "бери заказы только"))
                or bool(work_area.TOWARD.match(phrase) or CITY_ONLY.match(phrase)))
    distance = bool(DISTANCE.match(phrase))
    if not start and not (mode["enabled"] or mode["configuring"] or location or distance):
        return None
    conditions = phrase[start.end():].strip().removeprefix("и ") if start else phrase
    if conditions == "сними ограничение по району":
        return {"action": "earnings_configure", "work_area": None, "home_direction": None}
    if not start and not location and not re.match(r"(?:заказ|ставка|цена|от |минимум |не ниже|не дешевле|не дальше|(?:с )?подач)", conditions):
        return None
    # Consume the entire instruction so an unsupported extra restriction cannot be lost.
    words = conditions.split()
    numbers = []
    i = 0
    while i < len(words):
        if words[i] in WORDS:
            value = last = WORDS[words[i]]
            i += 1
            while i < len(words) and words[i] in WORDS:
                following = WORDS[words[i]]
                if not (last >= 100 and following < 100 or last >= 20 and following < 10):
                    break
                last = following
                value += last
                i += 1
            numbers.append(str(value))
        else:
            numbers.append(words[i])
            i += 1
    rest = " ".join(numbers)
    cmd = {"action": "earnings_configure"}
    while rest:
        city = CITY_ONLY.match(rest)
        if city:
            if "city_only" in cmd:
                return {"action": "earnings_clarify"}
            cmd["city_only"] = city_only_value(city)
            rest = rest[city.end():].strip().removeprefix("и ")
            continue
        distance_match = DISTANCE.match(rest)
        if distance_match:
            amount, unit = distance_match.groups()
            meters = int(amount) * (1000 if unit == "км" or unit.startswith("кило") else 1) if len(amount) <= 5 else 0
            if not 0 < meters <= 50_000 or "max_pickup_m" in cmd:
                return {"action": "earnings_clarify"}
            cmd["max_pickup_m"] = meters
            rest = rest[distance_match.end():].strip().removeprefix("и ")
            continue
        area = work_area.WITHIN.match(rest)
        direction = work_area.TOWARD.match(rest)
        geo = area or direction
        if geo:
            district = work_area.NAMES.get(geo[1])
            if not district or "work_area" in cmd or "home_direction" in cmd:
                return {"action": "earnings_clarify"}
            cmd["work_area" if area else "home_direction"] = district
            rest = rest[geo.end():].strip().removeprefix("и ")
            continue
        for field, pattern, limit in (("min_fare", FARE, 100000), ("max_pickup", PICKUP, 120)):
            match = pattern.match(rest)
            if match and len(match[1]) <= 6 and 0 < int(match[1]) <= limit and field not in cmd:
                cmd[field] = int(match[1])
                rest = rest[match.end():].strip()
                rest = rest.removeprefix("и ")
                break
        else:
            return {"action": "earnings_clarify"}
    return cmd


def configure(mode, cmd, available, origin):
    if cmd["action"] == "earnings_stop":
        mode.pop("pending_preferences", None)
        mode.update(enabled=False, configuring=False, suggested_fare=None)
        if mode["offer"] and not mode["offer"].get("confirmed"):
            return "Автоотклики выключены. Уже отправленный отклик ждёт ответа пассажира."
        return "Теперь откликаюсь только по вашей команде."
    if cmd["action"] == "earnings_clarify":
        mode.pop("pending_preferences", None)
        mode.update(enabled=False, configuring=True, suggested_fare=None)
        return "Жду ваших условий. Назовите минимальную цену или время подачи."
    if cmd.get("preference_only"):
        if "min_fare" in cmd:
            mode["min_fare"] = None
            mode.get("pending_preferences", {}).pop("min_fare", None)
            mode["suggested_fare"] = None
            return "Минимум по цене снят."
        mode["city_only"] = cmd["city_only"]
        mode.get("pending_preferences", {}).pop("city_only", None)
        return "Только поездки с высадкой в городе." if mode["city_only"] else "Снова учитываю поездки за пределы города."
    limits = {**mode.get("pending_preferences", {}),
              **{key: cmd[key] for key in PREFERENCE_FIELDS if key in cmd}}
    if "work_area" in cmd or "home_direction" in cmd:
        limits.update(work_area=cmd.get("work_area"), home_direction=cmd.get("home_direction"))
    proposed = {**mode, **limits}
    location = work_area.describe(proposed)
    prefix = location + " " if location else ""
    if not mode["enabled"] and "min_fare" not in limits:
        eligible = [min(item.get("suggested_fare", item["counter_limit"]), item["counter_limit"]) for item in available
                    if work_area.matches(proposed, item, origin)
                    and order_scoring.matches_pickup(proposed, item)]
        saved = mode["min_fare"]
        suggested = saved or min(eligible, default=550)
        mode.update(configuring=True, suggested_fare=suggested, pending_preferences=limits)
        if saved:
            return prefix + f"Оставим прежний минимум {saved} рублей? Можно назвать другую сумму."
        return prefix + f"От какой суммы брать заказы? Советую от {suggested} рублей. Подходит?"
    mode.pop("pending_preferences", None)
    mode.update(limits, enabled=True, configuring=False, suggested_fare=None)
    summary = []
    if mode["min_fare"]:
        summary.append(f'от {mode["min_fare"]} рублей')
    if mode["max_pickup"]:
        summary.append(f'подача до {mode["max_pickup"]} мин')
    if mode.get("max_pickup_m"):
        distance = mode["max_pickup_m"]
        summary.append(f"подача до {distance // 1000} км" if distance % 1000 == 0 else f"подача до {distance} м")
    return ("Буду откликаться сама. " + ", ".join(summary).capitalize() + ". " + location).strip()


def advance(state, orders, order_id=None, origin=work_area.DRIVER_START, destination_zone=None,
            shown_notice=None, shown_deadline=None):
    mode = state["earnings"]
    visible = state["visible"]
    offer = mode["offer"]
    on_trip = state["stage"] == "trip"
    if state["stage"] not in ("offer", "trip") or (on_trip and offer and offer.get("confirmed")):
        return ""
    if offer:
        # A submitted reply gets a separate simulated passenger confirmation.
        target, price = offer["order"], offer["price"]
        if not on_trip:
            mode["offer"] = None
        if target not in orders or (target not in visible and "replay" not in state):
            mode["offer"] = None
            return "Заказ уже недоступен."
        if "replay" in state and not offer.get("confirmed"):
            item = orders[target]
            # Simulated willingness to pay. The case data includes no passenger response.
            limit = item["counter_limit"]
            if price > limit:
                mode["offer"] = None
                if target in visible:
                    visible.remove(target)
                state["focus"] = None
                return f"Пассажир отказался от ставки {price} ₽."
        if on_trip:
            offer["confirmed"] = True
            return "Следующий заказ подтверждён."
        state.update(stage="pickup", order=target, focus=target, pending=None, draft=None, price=price, messages=[])
        return f'Пассажир подтвердил. Подача — {orders[target]["pickup"]}.'
    if state.get("work_state") or state.get("replay_ended") or not mode["enabled"] or not visible:
        return ""
    candidates = order_scoring.available_order_ids(state, order_id)
    notices = {key: order_scoring.notification_order(orders[key]) for key in candidates
               if key in state.get("notification_ids", ()) and key != state.get("order")
               and state.get("dismissed_notices", {}).get(key) != orders[key]["notification_expires_at_ms"]}
    smart = order_scoring.ranked_offers(notices, notices, mode, origin, destination_zone)
    preferred = next((candidate for candidate in smart if candidate[0] == shown_notice
                      and notices[shown_notice]["notification_expires_at_ms"] == shown_deadline), None)
    feed = [] if on_trip else order_scoring.ranked_offers(candidates, orders, mode, origin, destination_zone)
    if preferred or (smart and (not feed or smart[0][1] > feed[0][1])):
        target, _, price = preferred or smart[0]
        orders[target] = notices[target]
    elif feed:
        target, _, price = feed[0]
    else:
        return ""
    mode["offer"] = {"order": target, "price": price}
    return OFFER_SENT
