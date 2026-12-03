"""Import a single competition fragment without loading the historical archive."""
import csv
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from io import TextIOWrapper

from rest_framework.exceptions import ValidationError

from .replay import ArchiveUnavailable, NOTIFICATION_LIFETIME, instant, replay_order, zone_distances


MAX_UPLOAD_BYTES = 10 * 1024 * 1024
LOCAL_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?")


def number(value, minimum=0):
    parsed = int(value)
    if not minimum <= parsed <= 2147483647:
        raise ValueError("число вне допустимого диапазона")
    return parsed


def timestamp(value):
    if not LOCAL_TIMESTAMP.fullmatch(value):
        raise ValueError("ожидается местное время без часового пояса")
    return instant(value)


def zone(value):
    return value if value == "other" else number(value)


def order_id(value):
    if not re.fullmatch(r"[0-9]{1,24}", value) or not int(value):
        raise ValueError("некорректный идентификатор заказа")
    return value


def read_rows(upload, columns, parse):
    stream = TextIOWrapper(upload.file, encoding="utf-8-sig", newline="")
    reader = csv.DictReader(stream, strict=True)
    try:
        if not set(columns).issubset(reader.fieldnames or ()):
            raise ValueError("не хватает обязательных столбцов: " + ", ".join(columns))
        if len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("повторяются заголовки столбцов")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError("число полей строки не совпадает с заголовком")
            yield parse(row)
    except (ValueError, TypeError, AttributeError, csv.Error) as exc:
        raise ValidationError(f"{upload.name}, строка {max(1, reader.line_num)}: {exc}") from exc
    finally:
        stream.detach()


def parse_frame(row):
    ids = row["order_ids"].split(";") if row["order_ids"] else []
    distances = row["pickup_m"].split(";") if row["pickup_m"] else []
    if len(set(ids)) != len(ids):
        raise ValueError("заказ повторяется в снимке ленты")
    entries = [(order_id(key), number(distance)) for key, distance in zip(ids, distances, strict=True)]
    return timestamp(row["ts"]), entries, zone(row["driver_zone"]) if row.get("driver_zone") else None


def parse_notice(row):
    return (timestamp(row["sent_ts"]), order_id(row["order_id"]),
            number(row["pickup_m"]), number(row["price"], 1))


def read_distances(upload):
    def parse(row):
        source, target = (str(number(row[field], 1)) for field in ("zone_a", "zone_b"))
        try:
            km = Decimal(row["distance_km"])
        except InvalidOperation as exc:
            raise ValueError("некорректное расстояние в километрах") from exc
        if not km.is_finite() or not 0 <= km <= Decimal("2147483.647") or (source == target and km != 0):
            raise ValueError("некорректное расстояние в километрах")
        return source, target, round(km * 1000)

    distances = {}
    for source, target, meters in read_rows(upload, ("zone_a", "zone_b", "distance_km"), parse):
        row = distances.setdefault(source, {})
        if target in row:
            raise ValidationError(f"В zone_distances.csv повторяется пара {source}, {target}.")
        row[target] = meters
    zones = set(distances)
    if not zones or any(row.keys() != zones for row in distances.values()):
        raise ValidationError("В zone_distances.csv отсутствуют пары зон.")
    return distances


def import_fragment(files):
    names = ("feed_snapshots", "smart_notifications", "orders")
    for name in names:
        if name not in files or len(files.getlist(name)) != 1:
            raise ValidationError(f"Выберите один файл {name}.csv.")
    matrix = files.getlist("zone_distances")
    if len(matrix) > 1:
        raise ValidationError("Выберите один файл zone_distances.csv.")
    if sum(files[name].size for name in names) + sum(upload.size for upload in matrix) > MAX_UPLOAD_BYTES:
        raise ValidationError("Загрузите фрагмент одной смены. Общий лимит файлов — 10 МБ.")

    if matrix:
        distances = read_distances(matrix[0])
    else:
        try:
            distances = {str(source): {str(target): meters for target, meters in row.items()}
                         for source, row in zone_distances().items()}
        except ArchiveUnavailable:
            distances = {}
        if not distances:
            raise ValidationError("Встроенная матрица недоступна. Добавьте zone_distances.csv.")
    frames = sorted(read_rows(files["feed_snapshots"], ("ts", "order_ids", "pickup_m"), parse_frame),
                    key=lambda frame: frame[0])
    notices = sorted(read_rows(files["smart_notifications"], ("sent_ts", "order_id", "pickup_m", "price"), parse_notice))
    if not frames:
        raise ValidationError("В feed_snapshots.csv нужен хотя бы один снимок ленты.")
    start = min(frames[0][0], notices[0][0]) if notices else frames[0][0]
    # An empty trailing frame closes the feed. A populated final frame and
    # outgoing notifications retain their normal availability window.
    frame_time, frame_orders, _ = frames[-1]
    lifetime = timedelta(seconds=NOTIFICATION_LIFETIME)
    end = max(start + timedelta(seconds=1), frame_time + lifetime if frame_orders else frame_time)
    if notices:
        end = max(end, notices[-1][0] + lifetime)
    ids = {key for _, entries, _ in frames for key, _ in entries}
    ids.update(key for _, key, _, _ in notices)

    def seconds(value):
        return (value - start).total_seconds()

    def parse_order(row):
        key = order_id(row["order_id"])
        if key not in ids:
            return None
        cooked = {**row, "order_id": key, "from_zone": zone(row["from_zone"]),
                  "to_zone": zone(row["to_zone"]), "passenger_price": number(row["passenger_price"], 1),
                  "recommended_price": number(row["recommended_price"]) if row["recommended_price"] else None,
                  "trip_duration_s": number(row["trip_duration_s"], 1)}
        return key, (seconds(timestamp(row["created_ts"])), replay_order(cooked))

    orders = {}
    columns = ("order_id", "created_ts", "from_zone", "to_zone", "passenger_price", "recommended_price", "trip_duration_s")
    for entry in read_rows(files["orders"], columns, parse_order):
        if entry is not None:
            key, order = entry
            if key in orders:
                raise ValidationError(f"В orders.csv повторяется заказ №{key}.")
            orders[key] = order
    missing = ids - orders.keys()
    if missing:
        raise ValidationError(f"В orders.csv отсутствуют заказы из ленты или уведомлений: {', '.join(sorted(missing)[:5])}.")

    used_zones = {str(value) for _, _, value in frames if value not in (None, "other")}
    for _, order in orders.values():
        used_zones.update(str(order[field]) for field in ("pickup_area", "dropoff_area") if order[field] != "other")
    missing_zones = used_zones - distances.keys()
    if missing_zones:
        missing_list = ", ".join(sorted(missing_zones, key=int))
        raise ValidationError(f"В матрице нет зон: {missing_list}. Добавьте подходящий zone_distances.csv.")
    if any(not used_zones.issubset(distances[source]) for source in used_zones):
        raise ValidationError("В матрице нет расстояний между всеми зонами смены. Добавьте подходящий zone_distances.csv.")
    metadata = {"shift_id": -1, "start": start.isoformat(" "), "end": end.isoformat(" "),
                "competition": True}
    return (metadata, orders, [(seconds(stamp), entries, value) for stamp, entries, value in frames],
            [(seconds(stamp), key, distance, price) for stamp, key, distance, price in notices], distances)
