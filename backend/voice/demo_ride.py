"""Trip transitions shared by the demo and replay."""
import time
from . import earnings, order_scoring, work_area
from .word_forms import plural

ORDERS = {
    "market": dict(passenger="Анна", pickup="ТЦ «Туймаада»", destination="Площадь Ленина",
                   pickup_area="Центр", dropoff_area="Центр", pickup_point=(129.728788, 62.029408), dropoff_point=(129.731495, 62.027614),
                   fare=500, counter_limit=550, pickup_m=1200, pickup_minutes=4, trip_minutes=9, meeting="У главного входа в ТЦ «Туймаада»"),
    "theatre": dict(passenger="Иван", pickup="Театр оперы и балета", destination="Автовокзал",
                   pickup_area="Октябрьский", dropoff_area="Октябрьский", pickup_point=(129.719122, 62.023015), dropoff_point=(129.716624, 62.029094),
                    fare=620, counter_limit=650, pickup_m=2400, pickup_minutes=6, trip_minutes=14, meeting="У главного входа в театр"),
}
ACTIVE = ("pickup", "waiting", "trip")
ORDER_IDS = tuple(ORDERS)
PICKUP_HINT = "Сейчас едем к пассажиру. Когда подъедешь, скажи «Я на месте»."
PAUSED_HINT = "Смена на паузе. Выбери «Свободен»."


def order_book(state):
    return state.get("orders", ORDERS)


def initial_state():
    return dict(stage="offer", visible=list(ORDERS), order=None, price=0, ratings={},
                messages=[], support=[], draft=None, focus=None, pending=None, earnings=earnings.initial_mode())


def message(text):
    return {"text": text, "time": time.time_ns() // 1_000_000}


def recommendation_options(state, cmd, origin, on_route, enroute_order, destination_zone=None):
    if not order_scoring.can_recommend_now(state):
        return {}, next_step_reply(state)
    mode = state.get("earnings") or {}
    direction = cmd.get("direction") or mode.get("home_direction")
    if cmd.get("unknown_direction"):
        return {}, "Не нашла этот район на карте демо. Назови район Якутска."
    if work_area.has_incompatible_area(state, mode, direction):
        return {}, work_area.REPLAY_AREA_WARNING
    if cmd.get("needs_direction") and not direction and not destination_zone and not (on_route and not cmd.get("home_requested")):
        if state.get("replay", {}).get("shift_id"):
            return {}, "В какую зону искать заказы по пути?"
        return {}, "Назови район, например «Найди заказ по пути в Сайсары»."
    orders = order_book(state)
    candidates = [] if on_route and not enroute_order else order_scoring.available_order_ids(
        state, enroute_order if on_route else None)
    if "matching_orders" in cmd:
        matching = set(cmd["matching_orders"])
        candidates = [key for key in candidates if key in matching]
    missing_coordinates = False
    if direction:
        base_mode = {**mode, "home_direction": None}
        candidates = [key for key, _, _ in order_scoring.ranked_offers(candidates, orders, base_mode, origin)]
        missing_coordinates = any(
            not orders[key].get("pickup_point") or not orders[key].get("dropoff_point") for key in candidates
        )
        mode = {**mode, "work_area": None, "home_direction": direction}
    choices = {}
    for key, hourly, bid in order_scoring.ranked_offers(candidates, orders, mode, origin, destination_zone):
        item = orders[key]
        minutes = item["pickup_minutes"] + item["trip_minutes"]
        choices[key] = dict(pickup=item["pickup"], destination=item["destination"], fare=item["fare"],
                            pickup_area=item["pickup_area"], dropoff_area=item["dropoff_area"],
                            bid=bid, pickup_minutes=item["pickup_minutes"], minutes=minutes,
                            rubles_per_hour=round(hourly, 2))
    if not choices and missing_coordinates:
        return {}, "Не могу проверить, какие заказы по пути: в данных не хватает координат подачи или высадки."
    return choices, "Подходящих заказов пока нет."


def existing_bid_reply(state, cmd, enroute_order=None):
    if cmd["action"] != "bid":
        return None
    offer = (state.get("earnings") or {}).get("offer")
    if offer:
        target = cmd.get("order") or enroute_order or state.get("focus") or offer["order"]
        if target == offer["order"] and cmd.get("value") == offer["price"]:
            return "Отклик уже отправлен. Ждём ответа пассажира."
        return f'Ставка на {offer["price"]} рублей уже отправлена. Ждём ответа пассажира.'
    if state["stage"] in ACTIVE and state["order"] and cmd.get("order") in (None, state["order"]):
        return f'Заказ уже подтверждён за {state["price"]} рублей.'
    return None


def apply_command(state, cmd, *, on_district_route=False, enroute_order=None, next_notice=False, origin=work_area.DRIVER_START, smart_enabled=True,
                  destination_zone=None):
    action = cmd["action"]
    stage = state["stage"]
    visible = state["visible"]
    current = state["order"]
    orders = order_book(state)
    order = orders.get(current, {})
    value = cmd.get("value")
    mode = state.setdefault("earnings", earnings.initial_mode())
    if "replay" in state and "completed_fares" not in state:
        # Earlier sessions did not retain fares after rating. A completed trip still has its price.
        state["completed_fares"] = {current: state["price"]} if stage == "completed" and current else {}
        state["income_history_incomplete"] = bool(set(state.get("replay_hidden", ())) - {current} or state["ratings"])
    if action == "shift_income":
        total = sum(state.get("completed_fares", {}).values())
        if state.get("income_history_incomplete"):
            return f"По учтённым поездкам — {total} ₽. За начало смены история неполная."
        if state.get("replay", {}).get("shift_id"):
            return f"За завершённые поездки в демофрагменте — {total} ₽."
        return f"За завершённые поездки в этой смене — {total} ₽."
    if action == "missing_order_position":
        return "Второй заявки сейчас нет." if value == 1 else "В ленте сейчас нет заявок."
    if action == "select_order" and stage == "offer":
        target = cmd["order"]
        if target not in visible:
            return "Этот заказ уже недоступен."
        state.update(focus=target, pending=None)
        item = orders[target]
        return f'Выбрала заказ. Подача — {item["pickup"]}, цена {item["fare"]} рублей.'
    if action == "clarify_bid":
        return "Какую итоговую сумму предложить?"
    if action == "clarify_finish":
        return "Если приехали, скажи «Заверши поездку»."
    if action == "earnings_status":
        if work_area.has_incompatible_area(state, mode):
            return work_area.REPLAY_AREA_WARNING
        if mode["enabled"]:
            if state.get("work_state") == "paused" or not smart_enabled or not state.get("driver_free", True):
                return "Отклики приостановлены. Ваши условия сохранены."
            return "Буду откликаться сама. " + (work_area.describe(mode) or "Я отслеживаю подходящие заказы.")
        if mode.get("suggested_fare") and mode["configuring"]:
            return f'Жду ваш минимум. Подойдёт {mode["suggested_fare"]} рублей?'
        if mode["configuring"]:
            return "Жду ваших условий. Назовите минимальную цену или время подачи."
        return "Могу откликаться за вас. Скажите «Откликайся сама»."
    if state.get("work_state") and action in ("earnings_configure", "accept", "bid"):
        return next_step_reply(state)
    if state.get("replay_ended") and stage == "offer" and action in ("earnings_configure", "accept", "bid", "recommend"):
        return next_step_reply(state)
    if action == "earnings_step":
        if not mode["offer"] and (not smart_enabled or not state.get("driver_free", True)):
            return ""
        return earnings.advance(state, orders, cmd.get("order"), origin, destination_zone,
                                cmd.get("shown_notice"), cmd.get("shown_notice_deadline"))
    if action in ("earnings_configure", "earnings_clarify", "earnings_stop"):
        reply = earnings.configure(mode, cmd, (orders[key] for key in visible if key != current), origin)
        if action == "earnings_configure" and work_area.has_incompatible_area(
                state, {**mode, **mode.get("pending_preferences", {})}):
            return f"{reply} {work_area.REPLAY_AREA_WARNING}" if reply else work_area.REPLAY_AREA_WARNING
        return reply
    previous_bid = existing_bid_reply(state, cmd, enroute_order)
    if previous_bid:
        return previous_bid
    if mode["offer"] and action in ("accept", "decline"):
        return "Отклик уже отправлен. Ждём ответа пассажира."
    if action == "restore" and stage == "offer" and not visible and "replay" not in state:
        state.update(initial_state(), earnings=mode)
        return "Демозаказы снова доступны."
    if action == "recommend" and stage == "offer":
        if not order_scoring.can_recommend_now(state):
            return next_step_reply(state)
        if cmd.get("selection_unavailable"):
            state.update(focus=None, pending=None)
            return "Не удалось подобрать заказ по этому условию. Повтори или упрости запрос."
        choices, empty_reply = recommendation_options(state, cmd, origin, on_district_route, enroute_order, destination_zone)
        if not choices:
            state.update(focus=None, pending=None)
            return empty_reply
        target = next(iter(choices))
        state.update(focus=target, pending=None)
        item = choices[target]
        bid, minutes = item["bid"], item["minutes"]
        amount = f'{bid} {plural(bid, ("рубль", "рубля", "рублей"))}'
        if bid > item["fare"]:
            amount = f"Ставка {amount}"
        duration = f'{minutes} {plural(minutes, ("минута", "минуты", "минут"))} с подачей'
        return f'{amount}. {duration}. {item["pickup"]}.'
    next_trip = (stage == "trip" and next_notice and smart_enabled and cmd.get("order") != current
                 and cmd.get("order") in state.get("notification_ids", ()))
    if next_trip and action in ("accept", "bid") and mode["offer"]:
        return "На следующий заказ уже отправлен отклик."
    if action in ("accept", "decline", "bid") and (stage == "offer" or next_trip):
        if next_notice and cmd.get("order") in orders:
            key = cmd["order"]
            orders = {**orders, key: order_scoring.notification_order(orders[key])}
        if on_district_route:
            if not enroute_order or enroute_order not in visible:
                return "Сейчас нет заявки по пути."
            if cmd.get("order") and cmd["order"] != enroute_order:
                return "По пути показана другая заявка."
        target = cmd.get("order") or (enroute_order if on_district_route else state["focus"])
        notices = state.get("notification_ids", ())
        if not target and smart_enabled and len(notices) == 1 and state.get("replay", {}).get("shift_id"):
            target = notices[0]
        if not visible:
            return "Пока нет доступных заказов."
        expected_fare = cmd.get("expected_fare")
        if action == "accept" and expected_fare is not None:
            if target and (on_district_route or cmd.get("order")):
                candidates = [key for key in visible if key == target and orders[key]["fare"] == expected_fare]
            else:
                candidates = [key for key in visible if orders[key]["fare"] == expected_fare]
            if not candidates:
                return "Нет доступного заказа за эту цену."
            if target not in candidates:
                target = candidates[0] if len(candidates) == 1 else None
        elif not target and len(visible) == 1:
            target = visible[0]
        if not target:
            state["pending"] = cmd
            shift = state.get("replay", {})
            if shift.get("shift_id") == 0:
                return "Какой заказ? Назови имя пассажира."
            if "manual_feed_at" in shift or shift.get("snapshot_feed") or shift.get("final_session"):
                return "Какой заказ? Скажи «первый» или «второй»."
            return "Назови номер заказа." if shift.get("shift_id") else "Какой заказ: у Туймаады или у театра?"
        if target not in visible:
            return "Этот заказ уже недоступен."
        state["pending"] = None
        if action == "decline":
            visible.remove(target)
            state["focus"] = None
            return "Заявка пропущена. Едем дальше в район." if on_district_route else "Заказ отклонён."
        if action == "bid" and (type(value) is not int or not 1 <= value <= 100000):
            return "Назови ставку от 1 до 100000 рублей."
        item = orders[target]
        if action == "bid" and value < item["fare"]:
            return f'Ставка ниже цены пассажира. Минимум {item["fare"]} ₽.'
        if action == "bid" and "replay" in state and value > item["counter_limit"]:
            return f'Ставка выше лимита. Максимум {item["counter_limit"]} рублей.'
        price = value if action == "bid" else item["fare"]
        if on_district_route or "replay" in state:
            mode["offer"] = {"order": target, "price": price}
            if next_notice and "notification_terms" in item:
                state["orders"][target] = item
            return earnings.OFFER_SENT
        state.update(stage="pickup", order=target, focus=target, price=price, messages=[], draft=None)
        return f'Заказ принят за {price} рублей. Подача: {item["pickup"]}.'
    offer = mode["offer"]
    if (action == "cancel_trip" and stage in ("trip", "completed") and offer
            and cmd.get("order") == offer["order"] and offer["order"] != current):
        target = offer["order"]
        mode["offer"] = None
        if target in visible:
            visible.remove(target)
        if "replay" in state and target not in state.setdefault("replay_hidden", []):
            state["replay_hidden"].append(target)
        return "Следующий заказ отменён."

    if cmd.get("order") and cmd["order"] != current:
        return "Команда относится к другому заказу."
    if action in ("request_finish", "request_cancel") and stage in ACTIVE:
        if action == "request_finish" and stage != "trip":
            return "Поездка ещё не началась."
        state["trip_prompt"] = "finish" if action == "request_finish" else "cancel"
        state.update(draft=None, pending=None)
        return "Вы выполнили заказ?" if action == "request_finish" else "Почему отменяете заказ?"
    if action == "dismiss_trip_prompt" and state.pop("trip_prompt", None):
        return "Продолжаем поездку."
    if action == "cancel_trip" and stage in ACTIVE:
        if cmd.get("text"):
            state.setdefault("cancellation_reasons", {})[current] = cmd["text"]
        if current in visible:
            visible.remove(current)
        if "replay" in state and current not in state.setdefault("replay_hidden", []):
            state["replay_hidden"].append(current)
        state.update(stage="offer", order=None, focus=None, pending=None, messages=[], draft=None, price=0)
        return "Поездка отменена."
    if action == "arrive" and stage == "pickup":
        state["stage"] = "waiting"
        return "Прибытие отмечено. Ожидаем пассажира."
    if action == "start" and stage == "waiting":
        state["stage"] = "trip"
        return f'Поездка началась. Едем: {order["destination"]}.'
    if action == "finish" and stage == "trip":
        state.setdefault("completed_fares", {})[current] = state["price"]
        state.setdefault("completed_trips", {})[current] = {
            "pickup": order["pickup"],
            "destination": order["destination"],
            "completed_at": time.time_ns() // 1_000_000,
        }
        state.update(stage="completed", draft=None)
        if current in visible:
            visible.remove(current)
        return "Поездка завершена. Сколько звёзд поставить пассажиру?"
    if action in ("rate", "skip_rating") and stage == "completed":
        if action == "rate":
            if type(value) is not int or not 1 <= value <= 5:
                return "Сколько звёзд поставишь? Можно от одной до пяти."
            state["ratings"][current] = value
        state.update(stage="offer", order=None, focus=None, messages=[], draft=None, price=0)
        return f"Оценка сохранена: {value} из пяти." if action == "rate" else "Оценка пропущена."
    if stage in ACTIVE:
        if action in ("meeting", "destination"):
            return order[action] + "."
        if action in ("draft_support", "draft_passenger", "send_passenger"):
            if action.startswith("draft_"):
                state.pop("trip_prompt", None)
            recipient = "support" if action == "draft_support" else "passenger"
            body = (cmd.get("text") or "").strip()
            if len(body) > 500:
                return "Сократи сообщение до 500 символов."
            if action == "send_passenger":
                if not body:
                    return "Что хочешь передать пассажиру?"
                state["messages"].append(message(body))
                return "Сообщение отправлено в демо."
            state["draft"] = {"recipient": recipient, "text": body}
            if not body:
                return "Что передать поддержке?" if recipient == "support" else "Что передать пассажиру?"
            name = "Поддержка" if recipient == "support" else order["passenger"]
            return f"Получатель: {name}. «{body}». Отправить?"
        if action == "confirm" and state["draft"] and state["draft"]["text"]:
            draft = state["draft"]
            key = "support" if draft["recipient"] == "support" else "messages"
            state[key].append(message(draft["text"]))
            state["draft"] = None
            return f'Сообщение отправлено в демо: «{draft["text"]}»'
    if action == "cancel":
        state.update(draft=None, pending=None)
        return "Отменено."
    return next_step_reply(state)


def next_step_reply(state):
    if state.get("work_state") == "ended" or (state.get("replay_ended") and state["stage"] == "offer"):
        return "Смена завершена. Начни заново."
    if state.get("work_state") == "paused":
        return PAUSED_HINT
    stage = state["stage"]
    if stage == "offer" and state.get("earnings", {}).get("offer"):
        return "Отклик уже отправлен. Ждём подтверждения пассажира."
    if stage == "pickup":
        return PICKUP_HINT
    if stage == "waiting":
        return "Прибытие уже отмечено. Когда пассажир сядет, скажи «Начни поездку»."
    if stage == "trip":
        if state.get("trip_prompt") == "finish":
            return "Скажи «Да», если поездка завершена, или «Нет», чтобы продолжить."
        return "Поездка уже началась. Когда довезёшь пассажира, скажи «Заверши поездку»."
    if stage == "completed":
        return "Поездка завершена. Назови число звёзд или скажи «Пропусти оценку»."
    return "Сейчас нет активной поездки. Скажи «Какой заказ лучше?», чтобы выбрать заказ."
