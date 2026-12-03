"""Geographic preferences for the two demo orders in Yakutsk."""
import json
import math
import re

from .demand import DATA_DIR


DISTRICTS = json.loads((DATA_DIR / "yakutsk-districts.json").read_text(encoding="utf-8"))
DRIVER_START = (129.742408, 62.033173)
MAX_DETOUR_KM = 1.2
LOCAL_NAMES = {
    "Центр": "Центре", "Сайсары": "Сайсарах", "Аэропорт": "Аэропорту",
    "Строительный": "Строительном", "Октябрьский": "Октябрьском",
    "Промышленный": "Промышленном", "Губинский": "Губинском", "Автодорожный": "Автодорожном",
}
NAMES = {form.lower(): name for name, local in LOCAL_NAMES.items() for form in (name, local)}
WITHIN = re.compile(r"(?:работаю|работаем|бери заказы) только в (\w+)\b")
TOWARD = re.compile(r"еду (?:домой )?в (\w+) бери (?:заказы )?по пути\b")


REPLAY_AREA_WARNING = ("В этой смене доступны номера зон. Снимите ограничение по району, "
                       "чтобы искать заказы по номеру зоны.")


def has_incompatible_area(state, mode, direction=None):
    return bool(state.get("replay", {}).get("shift_id") and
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


def matches(mode, item, origin):
    if mode.get("city_only"):
        zone = item.get("dropoff_area")
        if not (type(zone) is int or (isinstance(zone, str) and (zone.isdecimal() or zone in DISTRICTS))):
            return False
    if mode.get("work_area"):
        return item["pickup_area"] == item["dropoff_area"] == mode["work_area"]
    if not mode.get("home_direction"):
        return True
    home = DISTRICTS[mode["home_direction"]]["anchor"]
    pickup, dropoff = item["pickup_point"], item["dropoff_point"]
    if not pickup or not dropoff:
        return False
    direct = distance_km(origin, home)
    remaining = distance_km(dropoff, home)
    via_order = distance_km(origin, pickup) + distance_km(pickup, dropoff) + remaining
    return remaining < min(direct, distance_km(pickup, home)) and via_order - direct <= MAX_DETOUR_KM
