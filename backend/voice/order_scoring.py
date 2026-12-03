"""Shared, deliberately conservative policy for automated offers."""
from . import work_area


MIN_GROSS_RUBLES_PER_HOUR = 600


def notification_order(item):
    return {**item, **item.get("notification_terms", {})}


def counter_limit(fare, suggested_fare):
    ceiling = fare * 115 // 100
    if suggested_fare > fare:
        ceiling = min(suggested_fare, ceiling)
    return max(fare, ceiling // 10 * 10)


def matches_pickup(mode, order):
    minutes = mode.get("max_pickup")
    meters = mode.get("max_pickup_m")
    distance = order.get("pickup_m")
    return ((not minutes or order["pickup_minutes"] <= minutes)
            and (not meters or distance is not None and distance <= meters))


def offer_terms(order, mode, origin):
    price = max(order["fare"], mode.get("min_fare") or 0)
    if price > order["counter_limit"] or not matches_pickup(mode, order) or not work_area.matches(mode, order, origin):
        return None
    minutes = max(1, order["pickup_minutes"] + order["trip_minutes"])
    # A higher counteroffer shouldn't make a poor order look profitable.
    hourly = order["fare"] * 60 / minutes
    return (hourly, price) if hourly >= MIN_GROSS_RUBLES_PER_HOUR else None


def can_recommend_now(state):
    return (state["stage"] == "offer" and not state.get("work_state")
            and not state.get("replay_ended") and not state.get("earnings", {}).get("offer"))


def available_order_ids(state, route_order=None):
    visible = state["visible"]
    feed = set(state.get("feed_ids", visible))
    dismissed = state.get("dismissed_notices", {})
    return [key for key in visible if (not route_order or key == route_order)
            and (key in feed or key not in dismissed
                 or state["orders"][key].get("notification_expires_at_ms") != dismissed[key])]


def matches_destination_zone(order, destination_zone):
    if destination_zone is None:
        return True
    if "on_way_zones" in order:
        return destination_zone in order["on_way_zones"]
    return str(order.get("dropoff_area")) == str(destination_zone)


def ranked_offers(order_ids, orders, mode, origin, destination_zone=None):
    candidates = []
    for key in order_ids:
        if key in orders and matches_destination_zone(orders[key], destination_zone):
            terms = offer_terms(orders[key], mode, origin)
            if terms:
                hourly, price = terms
                candidates.append((key, hourly, price))
    return sorted(candidates, key=lambda candidate: -candidate[1])
