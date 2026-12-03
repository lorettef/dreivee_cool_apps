// Line ranges refer to the published revision pinned by the architecture page.
type Tool = readonly [name: string, label: string, handler: string];
type ToolGroup = { name: string; schema: string; tools: readonly Tool[] };

export const toolGroups: readonly ToolGroup[] = [
  { name: "Заказы", schema: "L22-L27", tools: [
    ["orders_recommend", "Подобрать заказ", "backend/voice/demo_ride.py#L105-L124"],
    ["orders_accept", "Принять заказ", "backend/voice/demo_ride.py#L161-L167"],
    ["orders_decline", "Отклонить заказ", "backend/voice/demo_ride.py#L155-L158"],
    ["orders_bid", "Предложить цену", "backend/voice/demo_ride.py#L159-L167"],
  ] },
  { name: "Поездка", schema: "L28-L36", tools: [
    ["trip_arrive", "Отметить прибытие", "backend/voice/demo_ride.py#L170-L172"],
    ["trip_start", "Начать поездку", "backend/voice/demo_ride.py#L173-L175"],
    ["trip_finish", "Завершить поездку", "backend/voice/demo_ride.py#L176-L180"],
    ["trip_rate", "Оценить пассажира", "backend/voice/demo_ride.py#L181-L187"],
    ["trip_skip_rating", "Пропустить оценку", "backend/voice/demo_ride.py#L181-L187"],
    ["trip_meeting", "Узнать место встречи", "backend/voice/demo_ride.py#L188-L190"],
    ["trip_destination", "Узнать пункт назначения", "backend/voice/demo_ride.py#L188-L190"],
  ] },
  { name: "Сообщения", schema: "L37-L42", tools: [
    ["messages_draft_passenger", "Подготовить сообщение пассажиру", "backend/voice/demo_ride.py#L191-L205"],
    ["messages_draft_support", "Подготовить сообщение поддержке", "backend/voice/demo_ride.py#L191-L205"],
    ["messages_confirm", "Подтвердить отправку", "backend/voice/demo_ride.py#L206-L211"],
    ["messages_cancel", "Отменить черновик или уточнение", "backend/voice/demo_ride.py#L212-L214"],
  ] },
  { name: "Заработок", schema: "L43-L48", tools: [
    ["earnings_configure", "Настроить самостоятельные отклики", "backend/voice/earnings.py#L105-L126"],
    ["earnings_stop", "Остановить самостоятельные отклики", "backend/voice/earnings.py#L98-L100"],
    ["earnings_clarify", "Уточнить условия", "backend/voice/earnings.py#L102-L104"],
    ["earnings_status", "Проверить статус режима", "backend/voice/demo_ride.py#L85-L92"],
  ] },
  { name: "Спрос", schema: "L50-L57", tools: [
    ["demand_events", "Найти мероприятие", "backend/voice/demand.py#L82-L99"],
    ["demand_plan", "Подобрать район и время", "backend/voice/demand.py#L62-L79"],
    ["demand_forecast", "Получить прогноз спроса", "backend/voice/demand.py#L120-L121"],
    ["demand_show", "Показать район на карте", "backend/voice/demand.py#L134-L138"],
    ["demand_depart", "Поехать в район", "backend/voice/demand.py#L122-L136"],
    ["demand_cancel_route", "Отменить маршрут", "backend/voice/demand.py#L105-L109"],
  ] },
  { name: "Диалог", schema: "L17-L21", tools: [
    ["conversation_end", "Завершить разговор", "frontend/app/voice-recorder.tsx#L237-L246"],
  ] },
];
