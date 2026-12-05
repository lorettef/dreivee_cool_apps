import json
import hashlib
import os
import re
from functools import lru_cache

import httpx
from django.conf import settings
from redis import Redis, RedisError

from .demand import DATA_DIR
from . import work_area
from .demo_ride import ORDERS


def words(text):
    return " ".join(re.findall(r"[^\W_]+", text.casefold().replace("ё", "е")))


STREET_TYPES = {
    alias: forms.split()[0]
    for forms in ("улица улицу улице улицы ул ульцу", "проспект проспекта просп пр",
                  "переулок переулка пер", "бульвар бул бульв", "проезд", "шоссе", "тракт", "микрорайон мкр",
                  "набережная набережную набережной наб")
    for alias in forms.split()
}
UNITS = "ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split()
TENS = "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split()
HOUSE_WORDS = {word: str(i) for i, word in enumerate(UNITS)}
for i, ten in enumerate(TENS, 2):
    HOUSE_WORDS[ten] = str(i * 10)
    HOUSE_WORDS.update({f"{ten} {UNITS[j]}": str(i * 10 + j) for j in range(1, 10)})


def street_forms(street):
    parts = words(street).split()
    # «Набережная улица» has a street type as its proper name as well.
    for i in (0, -1) if parts and STREET_TYPES.get(parts[0]) == "улица" else (-1, 0):
        if len(parts) > 1 and parts[i] in STREET_TYPES:
            stem = " ".join(parts[:-1] if i == -1 else parts[1:])
            return STREET_TYPES[parts[i]] + " " + stem, stem
    return " ".join(parts), ""


def house_key(value):
    value = value.casefold().strip()
    value = re.sub(r"^(?:дом\s+|д\.\s*|д\s+)", "", value)
    if value in HOUSE_WORDS:
        return HOUSE_WORDS[value]
    value = re.sub(r"\b(?:корпус|корп)\b\.?", "к", value)
    value = re.sub(r"\b(?:строение|стр)\b\.?", "с", value)
    value = re.sub(r"\bдробь\b", "/", value)
    value = re.sub(r"\bлитера?\b", "", value)
    return re.sub(r"\s+", "", value)


@lru_cache(maxsize=1)
def address_index():
    path = DATA_DIR / "yakutsk-addresses.json"
    addresses = json.loads(path.read_text(encoding="utf-8"))
    exact, typed, short = {}, {}, {}
    for street, houses in addresses.items():
        full, stem = street_forms(street)
        for number, point in houses.items():
            item = {"name": f"{street}, {number}", "point": point, "osmAddress": True}
            house = house_key(number)
            for index, name in ((exact, words(street)), (typed, full), (short, stem)):
                if name:
                    index.setdefault((name, house), []).append(item)
    return exact, typed, short


def address_candidates(query):
    exact, typed, short = address_index()
    for split in re.finditer(r"[,\s]+", query):
        tail = query[split.end():].strip()
        street = query[:split.start()]
        house = house_key(tail)
        full, stem = street_forms(street)
        for index, name in ((exact, words(street)), (typed, full), (short, "" if stem else full)):
            matches = index.get((name, house))
            if matches:
                return matches
    return []


def find_address(text):
    matches = address_candidates(text)
    return matches[0] if len(matches) == 1 else None


@lru_cache(maxsize=1)
def place_index():
    streets = json.loads((DATA_DIR / "yakutsk-addresses.json").read_text(encoding="utf-8"))
    places = json.loads((DATA_DIR / "yakutsk-address-places.json").read_text(encoding="utf-8"))
    index = {}
    for name, addresses in places.items():
        key = words(name)
        for street, number in addresses:
            label = f"{street}, {number}"
            index.setdefault(key, {})[label] = {"name": label, "point": streets[street][number], "osmAddress": True}
    return index


def remote_candidates(query, endpoint):
    # Use the city field as well as the search box: the latter also contains settlements outside Yakutsk.
    bounds = (129.45, 61.87, 130.00, 62.24)
    key = "drivee:yakutsk:geocode:" + hashlib.sha256(f"{endpoint}|{query.casefold()}".encode()).hexdigest()
    try:
        with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=0.25, socket_timeout=0.25) as cache:
            cached = cache.get(key)
            if cached:
                return json.loads(cached)
            if not cache.set("drivee:geocode:rate", "1", nx=True, ex=1):
                return []
            response = httpx.get(endpoint, params={
                "q": f"{query}, Якутск", "countrycodes": "ru", "format": "jsonv2", "addressdetails": 1,
                "accept-language": "ru", "viewbox": ",".join(map(str, bounds)), "bounded": 1, "limit": 5,
            }, headers={"User-Agent": "DriveAssistant/1.0 (https://drive-assist.ru/)"}, timeout=3)
            response.raise_for_status()
            results = {}
            house = re.search(r"\b(\d+[а-я]?(?:[/\-]\d+[а-я]?)?)$", query.lower())
            for item in response.json():
                address = item.get("address", {})
                if address.get("city") != "Якутск" or address.get("country_code") != "ru":
                    continue
                if house and str(address.get("house_number", "")).lower() != house[1]:
                    continue
                lon, lat = float(item["lon"]), float(item["lat"])
                if not (bounds[0] <= lon <= bounds[2] and bounds[1] <= lat <= bounds[3]):
                    continue
                label = ", ".join(filter(None, [address.get("road"), address.get("house_number")]))
                label = label or item.get("name")
                if label and item.get("addresstype") not in {"city", "municipality", "state", "country"}:
                    results[label] = {"name": label, "point": [lon, lat], "osmAddress": True}
            candidates = list(results.values())
            cache.setex(key, 86400 if candidates else 300, json.dumps(candidates))
            return candidates
    except (RedisError, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return []


@lru_cache(maxsize=1)
def demo_destinations():
    index = {words(place["name"]): {"name": place["name"], "point": place["point"]}
             for place in work_area.DEMO_GEOGRAPHY["places"].values()}
    for order in ORDERS.values():
        for label, point in (("pickup", "pickup_point"), ("destination", "dropoff_point")):
            index[words(order[label])] = {"name": order[label], "point": list(order[point])}
    return index


def local_candidates(query):
    addresses = address_candidates(query)
    if addresses:
        return addresses
    key = words(query)
    # This museum address is in the demo geography but missing from the OSM house directory.
    if re.fullmatch(r"(?:(?:проспект|просп|пр) )?ленина[ ,]+(?:(?:дом|д\.?)\s*)?5\s*(?:/|дробь)\s*2",
                    query.casefold()):
        return [{"name": "Проспект Ленина, 5/2", "point": work_area.DEMO_GEOGRAPHY["places"]["yaroslavsky"]["point"]}]
    candidates = list(place_index().get(key, {}).values())
    demo = demo_destinations().get(key)
    if not demo:
        for place in work_area.NAMED_PLACES.values():
            if re.fullmatch(place["voicePattern"], key):
                demo = {"name": place["name"], "point": place["point"]}
                break
    if not demo and key.startswith("площади "):
        demo = demo_destinations().get(re.sub("^площади ", "площадь ", key))
    district = re.sub(r"^(?:район|округ) | (?:район|округ)$", "", key)
    district = {"центральный": "центр", "центрального района": "центр", "центрального округа": "центр",
                **{form: name.lower() for name, form in work_area.GENITIVES.items()}}.get(district, district)
    area = work_area.NAMES.get(district)
    if area:
        demo = {"name": area, "point": work_area.DISTRICTS[area]["anchor"]}
    if demo:
        # A demo stop may be the same building as a POI in the address directory.
        candidates = [c for c in candidates if c["point"] != demo["point"]]
        candidates.append(demo)
    return candidates


def resolve_city_route(text):
    query = text.strip()
    if not query or len(query) > 200:
        return None, "Назови адрес в Якутске."
    candidates = local_candidates(query)
    if not candidates:
        query = re.sub(r"^(?:до|к|в|на)\s+", "", query, flags=re.I)
        query = re.sub(r"^(?:г\.?\s+)?якутск[,\s]+|[,\s]+(?:г\.?\s+)?якутск$", "", query, flags=re.I).strip()
        candidates = local_candidates(query)
    if not candidates:
        # Common accusative of a feminine landmark: «в Сокровищницу Якутии».
        nominative = re.sub(r"^([а-я]+)у(?= |$)", r"\1а", words(query))
        candidates = list(place_index().get(nominative, {}).values())
    endpoint = os.getenv("DRIVEE_NOMINATIM_SEARCH_URL")
    if not candidates and endpoint:
        candidates = remote_candidates(query, endpoint)
    if len(candidates) == 1:
        return candidates[0], ""
    if candidates:
        return None, "В Якутске несколько таких мест. Уточни улицу и номер дома."
    return None, "Не нашла это место в Якутске. Уточни название или адрес."
