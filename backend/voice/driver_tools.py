"""Named model tools grouped by driver task. Each maps to an existing demo action."""
from dataclasses import dataclass

from .demo_ride import ORDERS
from .demand import DISTRICTS
from .llm_service import AssistantUnavailable


@dataclass(frozen=True)
class DriverTool:
    action: str
    description: str
    fields: tuple[str, ...] = ()


TOOL_GROUPS = {
    "availability": (
        DriverTool("smart_enable", "Установить статус «Свободен» по просьбе водителя. Сохраняет настройки автооткликов."),
        DriverTool("smart_disable", "Установить статус «Занят» по просьбе водителя. Сохраняет настройки автооткликов."),
        DriverTool("read_status", "Прочитать текущий статус «Занят» или «Свободен» без переключения."),
    ),
    "conversation": (
        DriverTool("break_advice",
                   "Предложить водителю безопасно остановиться и сделать перерыв. "
                   "Открывает напоминание в ленте между заказами. Статус смены не меняется.",
                   ("evidence",)),
        DriverTool("conversation_end",
                   "Завершить разговор с помощником по явной просьбе, включая вежливые и косвенные формулировки. "
                   "Применяй только к диалогу с помощником, например «На этом закончим, дальше сам»."),
    ),
    "orders": (
        DriverTool("recommend", "Сравнить доступные заказы и запомнить рекомендованный."),
        DriverTool("accept", "Принять выбранный заказ по команде водителя.", ("order",)),
        DriverTool("decline", "Отклонить выбранный заказ.", ("order",)),
        DriverTool("bid", "Предложить указанную водителем сумму в рублях.", ("order", "value")),
    ),
    "trip": (
        DriverTool("arrive", "Отметить прибытие к пассажиру.", ("order",)),
        DriverTool("start", "Начать поездку с пассажиром.", ("order",)),
        DriverTool("finish", "Запросить подтверждение завершения активной поездки.", ("order",)),
        DriverTool("request_cancel", "Спросить причину отмены текущей поездки по просьбе водителя.", ("order",)),
        DriverTool("rate", "Поставить пассажиру оценку от 1 до 5.", ("order", "value")),
        DriverTool("skip_rating", "Пропустить оценку пассажира.", ("order",)),
        DriverTool("meeting", "Узнать место встречи с пассажиром.", ("order",)),
        DriverTool("destination", "Узнать пункт назначения поездки.", ("order",)),
    ),
    "messages": (
        DriverTool("draft_passenger", "Подготовить черновик сообщения пассажиру.", ("order", "text")),
        DriverTool("draft_support", "Подготовить черновик сообщения поддержке.", ("order", "text")),
        DriverTool("confirm", "Отправить текущий черновик после явного подтверждения.", ("order",)),
        DriverTool("cancel", "Отменить черновик сообщения или ожидающее уточнение заказа."),
    ),
    "earnings": (
        DriverTool("earnings_configure", "Настроить автоотклики. work_area — подача и высадка внутри района, home_direction — поездки по пути в район, city_only — высадка только в городе. Неназванные условия передать как null.", ("min_fare", "max_pickup", "max_pickup_m", "work_area", "home_direction", "city_only")),
        DriverTool("earnings_stop", "Выключить автоотклик по просьбе водителя."),
        DriverTool("earnings_clarify", "Приостановить автоотклики и уточнить непонятное или неподдерживаемое условие водителя."),
        DriverTool("earnings_status", "Сообщить, доступен ли автоотклик, включён ли он и как его включить."),
    ),
    # Анализ заработка: будущая группа для чтения статистики смены.
    "demand": (
        DriverTool("demand_events", "Найти заканчивающееся в ближайший час мероприятие с ожидаемым ростом заказов и открыть его карточку на карте."),
        DriverTool("demand_plan", "Найти район и час с наибольшим типичным заработком и показать их на карте. Если день или час не указан, передай null.", ("weekday", "hour")),
        DriverTool("demand_forecast", "Посоветовать район и показать спрос сейчас (0) или через полчаса (30).", ("period",)),
        DriverTool("demand_show", "Показать названный водителем район на карте спроса.", ("district",)),
        DriverTool("demand_depart", "Построить маршрут. Для «туда» передать null: сервер выберет выход открытого мероприятия или выбранный район.", ("district",)),
        DriverTool("demand_cancel_route", "Прекратить выезд в район и вернуться к ленте. Сохраняет отправленный отклик."),
    ),
}

TOOLS_BY_NAME = {f"{group}_{tool.action.removeprefix(group + '_')}": tool
                 for group, tools in TOOL_GROUPS.items() for tool in tools}
# Voice-only controls are dispatched by the voice interpreter.
ACTIONS = tuple(tool.action for group, tools in TOOL_GROUPS.items()
                if group not in ("earnings", "conversation", "availability") for tool in tools)

PARAMETERS = {
    "evidence": {"type": "string", "description": "Дословная цитата из текущей реплики о собственной усталости, сонливости или желании отдохнуть сейчас."},
    "weekday": {"type": ["integer", "null"], "minimum": 0, "maximum": 6, "description": "День недели, от понедельника (0) до воскресенья (6)."},
    "hour": {"type": ["integer", "null"], "minimum": 0, "maximum": 23, "description": "Начало часового интервала по местному времени."},
    "period": {"type": "integer", "enum": [0, 30]},
    "district": {"type": ["string", "null"], "enum": [*DISTRICTS, None]},
    "work_area": {"type": ["string", "null"], "enum": [*DISTRICTS, None]},
    "city_only": {"type": ["boolean", "null"]},
    "home_direction": {"type": ["string", "null"], "enum": [*DISTRICTS, None]},
    "order": {"type": ["string", "null"], "enum": [*ORDERS, None],
              "description": "ID указанного заказа. Если заказ не назван, передай null."},
    "value": {"type": "integer"},
    "min_fare": {"type": ["integer", "null"], "description": "Минимальная цена заказа в рублях (1–100000)."},
    "max_pickup": {"type": ["integer", "null"], "description": "Максимальное время подачи в минутах (1–120)."},
    "max_pickup_m": {"type": ["integer", "null"], "description": "Максимальное расстояние подачи в метрах (1–50000)."},
    "text": {"type": ["string", "null"], "description": "Текст сообщения, если водитель его продиктовал."},
}
COMMAND_SCHEMAS = [
    {"type": "function", "name": name, "description": tool.description, "strict": True,
     "parameters": {"type": "object", "additionalProperties": False, "required": list(tool.fields),
                    "properties": {field: PARAMETERS[field] for field in tool.fields}}}
    for name, tool in TOOLS_BY_NAME.items()
]


def schemas_for_orders(schemas, orders):
    return [
        {**schema, "parameters": {**schema["parameters"], "properties": {
            **schema["parameters"]["properties"], "order": {**PARAMETERS["order"], "enum": [*orders, None]},
        }}}
        if "order" in schema["parameters"]["properties"] else schema
        for schema in schemas
    ]


def command_from_tool(tool, arguments, orders=ORDERS):
    if not isinstance(arguments, dict) or arguments.keys() != set(tool.fields):
        raise AssistantUnavailable("Invalid driver tool arguments")
    if "period" in arguments and (type(arguments["period"]) is not int or arguments["period"] not in (0, 30)):
        raise AssistantUnavailable("Invalid demand period")
    for field, maximum in (("weekday", 6), ("hour", 23)):
        value = arguments.get(field)
        if value is not None and (type(value) is not int or not 0 <= value <= maximum):
            raise AssistantUnavailable("Invalid earnings planning time")
    district = arguments.get("district")
    if district is not None and (not isinstance(district, str) or district not in DISTRICTS):
        raise AssistantUnavailable("Unknown district")
    order = arguments.get("order")
    if order is not None and (not isinstance(order, str) or order not in orders):
        raise AssistantUnavailable("Invalid order ID")
    if "value" in arguments and type(arguments["value"]) is not int:
        raise AssistantUnavailable("Invalid numeric argument")
    if arguments.get("text") is not None and not isinstance(arguments["text"], str):
        raise AssistantUnavailable("Invalid message text")
    if tool.action == "earnings_configure":
        limits = {key: val for key, val in arguments.items() if val is not None}
        if "city_only" in limits and type(limits["city_only"]) is not bool:
            return {"action": "earnings_clarify"}
        if set(limits) == {"city_only"}:
            limits["preference_only"] = True
        if limits.get("work_area") and limits.get("home_direction"):
            return {"action": "earnings_clarify"}
        for key in ("work_area", "home_direction"):
            if key in limits and (not isinstance(limits[key], str) or limits[key] not in DISTRICTS):
                return {"action": "earnings_clarify"}
        for key, limit in (("min_fare", 100000), ("max_pickup", 120), ("max_pickup_m", 50000)):
            if key not in limits:
                continue
            val = limits[key]
            if type(val) is not int or not 1 <= val <= limit:
                return {"action": "earnings_clarify"}
        return {"action": tool.action, **limits}
    return {"action": tool.action, **arguments}
