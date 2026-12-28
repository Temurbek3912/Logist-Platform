"""
Сервис топлива и АЗС — Фаза 3.

Сознательно НЕ пытается встроить топливо как ещё одно измерение в
общую VRP-оптимизацию OR-Tools. Совместная оптимизация маршрута и
дозаправок (в литературе — Fuel/Electric VRP) — отдельный, заметно
более сложный класс задач, и закладывать его в общий решатель здесь
означало бы повторить ту же ошибку, от которой я отговаривал в
TMS_Architecture_and_Plan.md для 3D-упаковки: пытаться решить два
NP-трудных совместно вместо "решили основное — проверили и дополнили
частное". Вместо этого — тот же подход, что и с РТО в Фазе 2:

1. Маршрут строится как обычно (Фаза 1+2), без учёта топлива вообще.
2. `plan_fuel_stops_for_route()` проходит уже готовый маршрут отдельным
   простым проходом и вставляет заправки постфактум там, где бак иначе
   опустеет ниже безопасного запаса.
3. Кнопка "Срочная АЗС" (app/routers/fuel.py) использует ТУ ЖЕ функцию
   вставки (`insert_refuel_stop_after`) — разница только в источнике
   координат поиска: для проактивной проверки это предыдущая точка
   маршрута, для кнопки — текущая позиция водителя.

Для реальных фур (бак 300-600+ л, расход ~25-35 л/100км, то есть
900-2000+ км автономности) это на практике почти всегда 0-1 вставка на
маршрут, а не сложная многоступенчатая задача — отсюда и оправданность
этого упрощения.

`find_first_low_fuel_stop()` — единственная чистая (без БД/OSRM) часть
этого модуля, и она реально протестирована (см. tests/test_fuel.py,
тесты запускались в этой песочнице). Всё остальное здесь обращается к
Postgres и OSRM и не прогонялось — см. общее предупреждение в README.md.
"""
from datetime import timedelta


def find_first_low_fuel_stop(
    stops: list,
    distances_by_from_stop_id: dict,
    start_fuel_liters: float,
    tank_liters: float,
    consumption_l_100km: float,
    safety_margin_l: float,
):
    """
    Чистая функция без БД — идёт по точкам маршрута по порядку и
    находит первую, ПОСЛЕ которой топлива не хватит на следующий
    перегон (с учётом запаса safety_margin_l).

    `stops` — список dict с полями как минимум "id" и "stop_type" (в
    порядке следования по маршруту). `distances_by_from_stop_id` —
    {stop_id: расстояние_км до следующей точки}. Точки с
    stop_type == "refuel" по пути сбрасывают уровень топлива до
    полного бака (считаем, что заправка всегда "под завязку").

    Возвращает саму точку (элемент stops) или None, если топлива
    хватает до конца маршрута.
    """
    fuel = start_fuel_liters
    for stop in stops[:-1]:
        if stop["stop_type"] == "refuel":
            fuel = tank_liters
        distance_km = distances_by_from_stop_id.get(stop["id"])
        if distance_km is None:
            continue
        fuel_needed = distance_km * consumption_l_100km / 100
        if fuel - fuel_needed < safety_margin_l:
            return stop
        fuel -= fuel_needed
    return None


def find_nearby_fuel_stations(conn, lat: float, lon: float, limit: int = 5) -> list:
    from ..db import text

    rows = conn.execute(
        text("""
            SELECT id, name, brand,
                   ST_Y(location::geometry) AS lat, ST_X(location::geometry) AS lon,
                   ST_Distance(
                       location,
                       ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography
                   ) AS straight_distance_m
            FROM fuel_stations
            WHERE is_active = TRUE
            ORDER BY location <-> ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography
            LIMIT :limit
        """),
        {"lat": lat, "lon": lon, "limit": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


def find_best_refuel_candidate(conn, prev_lat, prev_lon, next_lat, next_lon, max_candidates: int = 5):
    """
    Среди ближайших к (prev_lat, prev_lon) АЗС ищет ту, что даёт
    минимальный суммарный крюк (prev -> АЗС -> next) по времени.
    Кандидаты, для которых OSRM не смог построить маршрут (например,
    АЗС физически недостижима по дорожной сети), пропускаются.
    Возвращает dict с деталями лучшего варианта или None.
    """
    from ..osrm_client import get_single_route

    candidates = find_nearby_fuel_stations(conn, prev_lat, prev_lon, limit=max_candidates)
    if not candidates:
        return None

    best = None
    for station in candidates:
        try:
            to_station = get_single_route(prev_lat, prev_lon, station["lat"], station["lon"])
            from_station = get_single_route(station["lat"], station["lon"], next_lat, next_lon)
        except Exception:
            continue
        total_time = to_station["duration_min"] + from_station["duration_min"]
        if best is None or total_time < best["total_time_min"]:
            best = {
                "station": station,
                "to_station_distance_m": to_station["distance_m"],
                "to_station_time_min": to_station["duration_min"],
                "from_station_distance_m": from_station["distance_m"],
                "from_station_time_min": from_station["duration_min"],
                "total_time_min": total_time,
            }
    return best


def insert_refuel_stop_after(
    conn, route_id: str, after_sequence_no: int, search_lat: float, search_lon: float,
    is_emergency: bool = False,
) -> dict:
    """
    Вставляет заправку в уже сохранённый маршрут сразу после точки с
    sequence_no == after_sequence_no. Ищет АЗС рядом с
    (search_lat, search_lon) — для проактивной вставки это координаты
    той самой предыдущей точки маршрута, для кнопки "Срочная АЗС" —
    текущая (живая) позиция водителя, которая может отличаться от
    последней запланированной точки, если он уже отклонился по факту.

    Возвращает {"station_name", "detour_min", "new_stop_id"}.
    Бросает RuntimeError, если соседние точки не найдены или ни одна
    АЗС не найдена/не достижима.
    """
    from ..db import text

    prev_stop = conn.execute(
        text("""
            SELECT id, planned_arrival,
                   ST_Y(location::geometry) AS lat, ST_X(location::geometry) AS lon
            FROM route_stops WHERE route_id = :route_id AND sequence_no = :seq
        """),
        {"route_id": route_id, "seq": after_sequence_no},
    ).mappings().first()
    next_stop = conn.execute(
        text("""
            SELECT id, planned_arrival,
                   ST_Y(location::geometry) AS lat, ST_X(location::geometry) AS lon
            FROM route_stops WHERE route_id = :route_id AND sequence_no = :seq
        """),
        {"route_id": route_id, "seq": after_sequence_no + 1},
    ).mappings().first()
    if prev_stop is None or next_stop is None:
        raise RuntimeError("Не найдены соседние точки маршрута для вставки заправки")

    candidate = find_best_refuel_candidate(conn, search_lat, search_lon, next_stop["lat"], next_stop["lon"])
    if candidate is None:
        raise RuntimeError("Не найдено ни одной доступной АЗС поблизости")
    station = candidate["station"]

    old_segment = conn.execute(
        text("""
            SELECT distance_km, base_duration_min FROM route_segments
            WHERE route_id = :route_id AND from_stop_id = :prev_id AND to_stop_id = :next_id
        """),
        {"route_id": route_id, "prev_id": prev_stop["id"], "next_id": next_stop["id"]},
    ).mappings().first()
    old_distance_km = float(old_segment["distance_km"]) if old_segment else 0.0
    old_duration_min = int(old_segment["base_duration_min"]) if old_segment else 0

    # Освобождаем sequence_no под новую точку. Одним `SET sequence_no =
    # sequence_no + 1` это сделать нельзя: UNIQUE (route_id, sequence_no)
    # в db/schema.sql не отложенный, Postgres проверяет его построчно, и
    # первая же сдвинутая строка (N → N+1) столкнулась бы с ещё не
    # сдвинутой соседней (уже занявшей N+1) — «duplicate key». Поэтому
    # два прохода: сначала уводим сдвигаемые строки в отрицательные номера
    # (они уникальны между собой и не пересекаются с положительными),
    # потом возвращаем знак — итог тот же `+ 1`, но без промежуточных
    # коллизий. Схема не меняется (миграция существующей БД не нужна).
    conn.execute(
        text("""
            UPDATE route_stops SET sequence_no = -(sequence_no + 1)
            WHERE route_id = :route_id AND sequence_no > :seq
        """),
        {"route_id": route_id, "seq": after_sequence_no},
    )
    conn.execute(
        text("""
            UPDATE route_stops SET sequence_no = -sequence_no
            WHERE route_id = :route_id AND sequence_no < 0
        """),
        {"route_id": route_id},
    )

    new_arrival = prev_stop["planned_arrival"] + timedelta(minutes=candidate["to_station_time_min"])
    new_stop_row = conn.execute(
        text("""
            INSERT INTO route_stops
                (route_id, order_id, stop_type, sequence_no, location,
                 planned_arrival, planned_departure)
            VALUES (:route_id, NULL, 'refuel', :seq,
                    ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
                    :arrival, :arrival)
            RETURNING id
        """),
        {
            "route_id": route_id,
            "seq": after_sequence_no + 1,
            "lon": station["lon"],
            "lat": station["lat"],
            "arrival": new_arrival,
        },
    ).mappings().one()
    new_stop_id = str(new_stop_row["id"])

    conn.execute(
        text("""
            INSERT INTO refuel_stops (route_id, route_stop_id, fuel_station_id, is_emergency)
            VALUES (:route_id, :route_stop_id, :fuel_station_id, :is_emergency)
        """),
        {
            "route_id": route_id,
            "route_stop_id": new_stop_id,
            "fuel_station_id": str(station["id"]),
            "is_emergency": is_emergency,
        },
    )

    conn.execute(
        text("""
            DELETE FROM route_segments
            WHERE route_id = :route_id AND from_stop_id = :prev_id AND to_stop_id = :next_id
        """),
        {"route_id": route_id, "prev_id": prev_stop["id"], "next_id": next_stop["id"]},
    )
    conn.execute(
        text("""
            INSERT INTO route_segments (route_id, from_stop_id, to_stop_id, distance_km, base_duration_min)
            VALUES (:route_id, :from_id, :to_id, :distance_km, :duration_min)
        """),
        {
            "route_id": route_id,
            "from_id": prev_stop["id"],
            "to_id": new_stop_id,
            "distance_km": round(candidate["to_station_distance_m"] / 1000, 2),
            "duration_min": round(candidate["to_station_time_min"]),
        },
    )
    conn.execute(
        text("""
            INSERT INTO route_segments (route_id, from_stop_id, to_stop_id, distance_km, base_duration_min)
            VALUES (:route_id, :from_id, :to_id, :distance_km, :duration_min)
        """),
        {
            "route_id": route_id,
            "from_id": new_stop_id,
            "to_id": next_stop["id"],
            "distance_km": round(candidate["from_station_distance_m"] / 1000, 2),
            "duration_min": round(candidate["from_station_time_min"]),
        },
    )

    new_arrival_at_next = new_arrival + timedelta(minutes=candidate["from_station_time_min"])
    delta = new_arrival_at_next - next_stop["planned_arrival"]

    # Сдвигаем время у следующей точки (теперь на sequence_no+2 после сдвига) и всех дальше по маршруту.
    # ВНИМАНИЕ: это равномерный сдвиг всей "хвостовой" части расписания — если у более
    # поздних точек были жёсткие временные окна, они здесь не перепроверяются заново
    # (это отличается от полного пере-решения VRP и является известным упрощением
    # этой фазы — см. README.md).
    conn.execute(
        text("""
            UPDATE route_stops
            SET planned_arrival = planned_arrival + :delta,
                planned_departure = planned_departure + :delta
            WHERE route_id = :route_id AND sequence_no >= :seq
        """),
        {"route_id": route_id, "seq": after_sequence_no + 2, "delta": delta},
    )

    added_distance_km = round(
        candidate["to_station_distance_m"] / 1000 + candidate["from_station_distance_m"] / 1000 - old_distance_km,
        2,
    )
    added_duration_min = round(candidate["to_station_time_min"] + candidate["from_station_time_min"] - old_duration_min)

    conn.execute(
        text("""
            UPDATE routes
            SET total_distance_km = total_distance_km + :d,
                total_duration_min = total_duration_min + :t,
                planned_end = planned_end + :delta
            WHERE id = :route_id
        """),
        {"d": added_distance_km, "t": added_duration_min, "delta": delta, "route_id": route_id},
    )

    return {
        "station_name": station["name"] or station["brand"] or "АЗС без названия",
        "station_id": str(station["id"]),
        "new_stop_id": new_stop_id,
        "detour_min": added_duration_min,
    }


def plan_fuel_stops_for_route(
    conn,
    route_id: str,
    current_fuel_liters: float,
    tank_liters: float,
    consumption_l_100km: float,
    safety_margin_l: float = 20.0,
    max_insertions: int = 3,
) -> list:
    """
    Проактивная проверка: проходит по уже сохранённому маршруту и
    вставляет заправки там, где иначе бак опустеет ниже
    safety_margin_l. Вызывается сразу после того, как маршрут построен
    и сохранён (см. app/routers/optimization.py).

    Возвращает список вставленных точек заправки (см.
    insert_refuel_stop_after) — пустой список, если топлива хватило на
    весь маршрут без вмешательства. Если по пути не нашлось ни одной
    подходящей АЗС, вставка прекращается и в список добавляется запись
    с полем "error" — маршрут при этом НЕ откатывается: он остаётся
    сохранённым, просто без гарантии, что топлива хватит до конца
    (диспетчер должен разобраться вручную).
    """
    from ..db import text

    inserted = []

    for _ in range(max_insertions):
        stops = conn.execute(
            text("""
                SELECT id, sequence_no, stop_type,
                       ST_Y(location::geometry) AS lat, ST_X(location::geometry) AS lon
                FROM route_stops WHERE route_id = :route_id ORDER BY sequence_no
            """),
            {"route_id": route_id},
        ).mappings().all()
        segments = conn.execute(
            text("SELECT from_stop_id, distance_km FROM route_segments WHERE route_id = :route_id"),
            {"route_id": route_id},
        ).mappings().all()
        distances_by_from_stop_id = {str(s["from_stop_id"]): float(s["distance_km"]) for s in segments}

        stops_as_dicts = [dict(s) for s in stops]
        for s in stops_as_dicts:
            s["id"] = str(s["id"])

        low_fuel_stop = find_first_low_fuel_stop(
            stops_as_dicts,
            distances_by_from_stop_id,
            start_fuel_liters=current_fuel_liters,
            tank_liters=tank_liters,
            consumption_l_100km=consumption_l_100km,
            safety_margin_l=safety_margin_l,
        )
        if low_fuel_stop is None:
            break

        try:
            result = insert_refuel_stop_after(
                conn, route_id, low_fuel_stop["sequence_no"],
                low_fuel_stop["lat"], low_fuel_stop["lon"], is_emergency=False,
            )
        except RuntimeError as exc:
            inserted.append({"error": str(exc), "after_sequence_no": low_fuel_stop["sequence_no"]})
            break
        inserted.append(result)

    return inserted
