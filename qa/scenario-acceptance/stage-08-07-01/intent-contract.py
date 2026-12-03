"""Audit deterministic scenario phrases without invoking provider routing."""
import json
from voice.demo_intent import local_intent
from voice.demo_ride import initial_state

base = initial_state()
trip = {**base, "stage": "trip", "order": "market"}
prompt = {**trip, "trip_prompt": "finish"}
next_trip = {**trip, "earnings": {**base["earnings"], "offer": {"order": "theatre", "price": 540}}}
completed = {**trip, "stage": "completed"}
proposal = {**base, "proactive_offer": {"order": "market"}}
cases = [
    ("Я на месте", {**trip, "stage": "pickup"}, "arrive"),
    ("Мы на месте", trip, "finish"),
    ("Мы приехали", trip, "finish_direct"),
    ("Заверши поездку", trip, "finish_direct"),
    ("Да", prompt, "confirm_finish"),
    ("Нет", prompt, "dismiss_trip_prompt"),
    ("Пять звёзд", completed, "rate"),
    ("Пропусти оценку", completed, "skip_rating"),
    ("Пропусти", proposal, "proactive_skip"),
    ("Отклони этот заказ", base, "decline"),
    ("Пропусти следующий заказ", next_trip, None),
]
observed = []
for phrase, state, expected in cases:
    command = local_intent(phrase, state)
    actual = command and command["action"]
    observed.append({"phrase": phrase, "stage": state["stage"], "order": state["order"],
                     "pending_offer": state["earnings"]["offer"], "intent": command,
                     "contract_check": actual == expected})
print(json.dumps(observed, ensure_ascii=False, indent=2))
assert all(row["contract_check"] for row in observed)
