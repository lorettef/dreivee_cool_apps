"""Geographic preferences for the two demo orders in Yakutsk."""
import json
import math
import re

from .demand import DATA_DIR


DISTRICTS = json.loads((DATA_DIR / "yakutsk-districts.json").read_text(encoding="utf-8"))
DRIVER_START = (129.742408, 62.033173)
MAX_DETOUR_KM = 1.2
LANDMARK_RADIUS_KM = 0.15
DEMO_GEOGRAPHY = json.loads((DATA_DIR / "yakutsk-demo-routes.json").read_text(encoding="utf-8"))
DEMO_CITY_POINTS = {tuple(p["point"]) for p in DEMO_GEOGRAPHY["places"].values()}
NAMED_PLACES = {key: place for key, place in DEMO_GEOGRAPHY["places"].items() if "voicePattern" in place}
LOCAL_NAMES = {
    "Центр": "Центре", "Сайсары": "Сайсарах", "Аэропорт": "Аэропорту",
    "Строительный": "Строительном", "Октябрьский": "Октябрьском",
    "Промышленный": "Промышленном", "Губинский": "Губинском", "Автодорожный": "Автодорожном",
}
NAMES = {form.lower(): name for name, local in LOCAL_NAMES.items() for form in (name, local)}
GENITIVES = {"Центр": "центра", "Сайсары": "сайсар", "Аэропорт": "аэропорта",
             **{name: name[:-2].lower() + "ого" for name in DISTRICTS if name.endswith(("ый", "ий"))}}
FILTER_PLACES = {**NAMED_PLACES, **{name: {"name": name, "point": data["anchor"], "ring": data["ring"]}
                                    for name, data in DISTRICTS.items()}}
WITHIN = re.compile(r"(?:работаю|работаем|бери заказы) только в (\w+)\b")
TOWARD = re.compile(r"еду (?:домой )?в (\w+) бери (?:заказы )?по пути\b")


REPLAY_AREA_WARNING = "В этой смене используются номера зон. Скажите «Заказы по пути в зону 27»."


def uses_zones(state):
    return bool(state.get("replay", {}).get("shift_id"))


def clear_named_area(mode):
    for key in ("work_area", "home_direction"):
        if key in mode:
            mode[key] = None
        mode.get("pending_preferences", {}).pop(key, None)


def has_incompatible_area(state, mode, direction=None):
    return bool(uses_zones(state) and
                (mode.get("work_area") or mode.get("home_direction") or direction))


def describe(mode):
    parts = []
    if mode.get("work_area"):
        parts.append(f'Подача и высадка только в {LOCAL_NAMES[mode["work_area"]]}.')
    elif mode.get("home_direction"):
        parts.append(f'Беру заказы по пути в {mode["home_direction"]}.')
    if mode.get("city_only"):
        parts.append("Высадка только в городе.")
    return " ".join(parts)


def distance_km(a, b):
    # Local equirectangular approximation at the latitude of Yakutsk.
    return math.hypot((a[0] - b[0]) * 52.2, (a[1] - b[1]) * 111.2)


def place_filter_intent(phrase):
    match = re.fullmatch(
        r"(?:(?:(?:найди|найти|ищи|поищи|покажи|подбери|сделай|включи)(?: мне)? )?заказы? )?"
        r"(?:(по пути|с посадкой|с подачей|с высадкой) )?"
        r"(из|от|у|около|возле|рядом с|в|во|к|до|на) (.+?)(?: пожалуйста)?", phrase)
    if not match:
        return None
    qualifier, preposition, label = match.groups()
    for key, place in FILTER_PLACES.items():
        forms = {key.lower(), LOCAL_NAMES.get(key, "").lower(), GENITIVES.get(key, "")}
        if not (label in forms or ("voicePattern" in place and re.fullmatch(place["voicePattern"], label))):
            continue
        if qualifier == "по пути":
            mode = "along"
        elif qualifier == "с высадкой":
            mode = "dropoff"
        elif (qualifier in {"с посадкой", "с подачей"} or preposition in {"из", "от", "у", "около", "возле", "рядом с"}
              or (preposition in {"в", "во", "на"}
                  and (label == LOCAL_NAMES.get(key, "").lower() or
                       re.search(r"микрорайоне|школе|квартале|(?:\d ?м|втором|третьем)(?: мкр)?$", label)))):
            mode = "pickup"
        else:
            mode = "dropoff"
        return {"action": "route_set", "place": key, "mode": mode}
    return None


def contains_point(ring, point):
    x, y = point
    inside = False
    for (ax, ay), (bx, by) in zip(ring, ring[1:]):
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def district_for_point(point):
    return next((name for name, district in DISTRICTS.items() if contains_point(district["ring"], point)), None)


def matches_route(item, route):
    mode = route.get("mode", "along")
    if mode == "along":
        return item.get("dropoff_area") == route["name"] or along_route(item, route["origin"], route["point"])
    stop = item.get(f"{mode}_point")
    if not stop:
        return False
    place = FILTER_PLACES[route["place"]]
    if "ring" in place:
        return contains_point(place["ring"], stop)
    return distance_km(place["point"], stop) <= LANDMARK_RADIUS_KM


def matches(mode, item, origin):
    if mode.get("city_only"):
        zone = item.get("dropoff_area")
        if not (type(zone) is int or (isinstance(zone, str) and (zone.isdecimal() or zone in DISTRICTS))
                or (zone is None and tuple(item.get("dropoff_point") or ()) in DEMO_CITY_POINTS)):
            return False
    if mode.get("work_area"):
        return item["pickup_area"] == item["dropoff_area"] == mode["work_area"]
    if not mode.get("home_direction"):
        return True
    home = DISTRICTS[mode["home_direction"]]["anchor"]
    return along_route(item, origin, home)


def along_route(item, origin, home):
    pickup, dropoff = item.get("pickup_point"), item.get("dropoff_point")
    if not pickup or not dropoff:
        return False
    direct = distance_km(origin, home)
    remaining = distance_km(dropoff, home)
    via_order = distance_km(origin, pickup) + distance_km(pickup, dropoff) + remaining
    return remaining < min(direct, distance_km(pickup, home)) and via_order - direct <= MAX_DETOUR_KM
