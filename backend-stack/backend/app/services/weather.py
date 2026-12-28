"""
Сервис погоды — Фаза 5.

Как и в трёх предыдущих после-проходах проекта (РТО — app/services/rto.py,
топливо — app/services/fuel.py, упаковка — app/services/packing.py),
погода НЕ становится частью самой VRP-оптимизации. Маршрут строится как
обычно (Фазы 1-4), а этот модуль отдельным простым проходом по уже
готовому и сохранённому маршруту:

1. для каждого перегона (route_segments) берёт координату середины
   перегона и ожидаемое время его прохождения, запрашивает погоду на
   этот момент (app/weather_client.py);
2. переводит код погоды и её интенсивность в коэффициент замедления
   speed_factor (compute_speed_factor — чистая функция, реально
   протестирована, см. tests/test_weather.py);
3. пересчитывает weather_adjusted_duration_min = base_duration_min /
   speed_factor и сдвигает planned_arrival/planned_departure всех точек
   ПОСЛЕ этого перегона на разницу;
4. если из-за накопленного сдвига точка доставки перестаёт укладываться
   в delivery_window_end своего заказа — это ПРЕДУПРЕЖДЕНИЕ
   (weather_warnings в ответе POST /routes/plan), а не автоматическая
   переоптимизация.

ОТКЛОНЕНИЕ ОТ ПЕРВОНАЧАЛЬНОГО ПЛАНА (TMS_Architecture_and_Plan.md,
раздел 4, шаг 9): там был предложен "точечный пере-запуск VRP только
для затронутого участка" при нарушении окна из-за погоды. Решил не
делать так — по той же причине, по которой РТО/топливо/упаковка уже
трижды сделаны как "посчитали → проверили → предупредили", а не
"посчитали → автоматически переиграли": частичный пере-запуск OR-Tools
для одного участка маршрута — нетривиальная отдельная задача (нужно
корректно "заморозить" уже пройденную водителем часть и передать
решателю правильные оставшиеся ограничения), и вводить её неявно
четвёртым способом в проекте, который сам просил не быть громоздким, —
плохой компромисс. Предупреждение отдаёт решение диспетчеру, как и с
остальными тремя проверками. Если на практике этого предупреждения
окажется недостаточно — осмысленный кандидат на Фазу 6, а не на скрытое
расширение этой.

ВАЖНО (не идемпотентно): adjust_route_for_weather() рассчитан на ОДИН
вызов сразу после построения маршрута (см. app/routers/optimization.py,
как и plan_fuel_stops_for_route). Повторный вызов на одном и том же
route_id повторно сдвинет уже сдвинутые точки — живой пересчёт при
изменившемся прогнозе для уже активного рейса в эту фазу не входит (см.
README.md, "Известные упрощения").
"""
from datetime import timedelta
from typing import Optional

# Сопоставление кода погоды Open-Meteo (стандартные коды WMO weather
# interpretation codes — их использует большинство метео-провайдеров, не
# только Open-Meteo, так что смена провайдера вряд ли потребует менять
# эту таблицу) значению ENUM weather_condition из db/schema.sql.
_STORM_CODES = {95, 96, 99}
_ICE_CODES = {56, 57, 66, 67}          # изморозь/ледяной дождь
_SNOW_CODES = {71, 73, 75, 77, 85, 86}
_RAIN_CODES = {51, 53, 55, 61, 63, 65, 80, 81, 82}
_FOG_CODES = {45, 48}


def map_weather_code_to_condition(code: int) -> str:
    if code in _STORM_CODES:
        return "storm"
    if code in _ICE_CODES:
        return "ice"
    if code in _SNOW_CODES:
        return "snow"
    if code in _RAIN_CODES:
        return "rain"
    if code in _FOG_CODES:
        return "fog"
    return "clear"


# Коэффициенты замедления — практическая эвристика (не физическая
# модель): порядок величины соответствует общим рекомендациям по
# безопасному снижению скорости в сложных условиях. Вынесены в константы
# модуля, а не зашиты внутрь функции, чтобы компания могла откалибровать
# их под свой парк/регион, не трогая саму логику выбора.
CLEAR_FACTOR = 1.0
# (порог видимости в метрах, коэффициент) — по возрастанию порога
FOG_FACTORS = [(100, 0.5), (500, 0.7), (float("inf"), 0.85)]
# (порог осадков мм/ч, коэффициент) — по возрастанию порога
RAIN_FACTORS = [(2.5, 0.9), (7.6, 0.75), (float("inf"), 0.6)]
SNOW_FACTORS = [(1.0, 0.7), (4.0, 0.55), (float("inf"), 0.4)]
ICE_FACTOR = 0.5
STORM_FACTOR = 0.5
HIGH_WIND_MS = 20.0            # сильный ветер — дополнительная поправка
HIGH_WIND_EXTRA_PENALTY = 0.9  # умножается на основной коэффициент


def compute_speed_factor(
    condition: str,
    precipitation_mm: float = 0.0,
    wind_speed_ms: float = 0.0,
    visibility_m: Optional[float] = None,
) -> float:
    """
    Коэффициент замедления: 1.0 — обычная скорость, 0.6 — 60% от обычной.
    Чистая функция без сети/БД — реально протестирована, см.
    tests/test_weather.py.
    """
    precipitation_mm = precipitation_mm or 0.0
    wind_speed_ms = wind_speed_ms or 0.0

    if condition == "fog":
        vis = visibility_m if visibility_m is not None else float("inf")
        factor = next(f for threshold, f in FOG_FACTORS if vis <= threshold)
    elif condition == "rain":
        factor = next(f for threshold, f in RAIN_FACTORS if precipitation_mm <= threshold)
    elif condition == "snow":
        factor = next(f for threshold, f in SNOW_FACTORS if precipitation_mm <= threshold)
    elif condition == "ice":
        factor = ICE_FACTOR
    elif condition == "storm":
        factor = STORM_FACTOR
    else:  # "clear" и любой нераспознанный код — считаем обычной погодой
        factor = CLEAR_FACTOR

    if wind_speed_ms >= HIGH_WIND_MS and condition != "clear":
        factor *= HIGH_WIND_EXTRA_PENALTY

    return round(factor, 2)


def adjust_route_for_weather(conn, route_id: str) -> list[dict]:
    """
    Проходит по уже сохранённому маршруту перегон за перегоном,
    запрашивает погоду на ожидаемое время прохождения середины перегона,
    сохраняет снимок в weather_snapshots, при необходимости пересчитывает
    weather_adjusted_duration_min и сдвигает время последующих точек.

    Если погодный сервис недоступен для конкретного перегона — этот
    перегон просто остаётся без поправки (маршрут в целом не
    откатывается), как и в plan_fuel_stops_for_route.

    Возвращает список предупреждений о нарушенных из-за погоды окнах
    доставки (пустой список — если всё уложилось).
    """
    from ..db import text
    from ..weather_client import get_weather_at

    segments = conn.execute(
        text("""
            SELECT rs.id, rs.base_duration_min,
                   fst.planned_departure AS from_departure,
                   tst.planned_arrival AS to_arrival, tst.id AS to_stop_id,
                   tst.sequence_no AS to_seq,
                   ST_Y(fst.location::geometry) AS from_lat, ST_X(fst.location::geometry) AS from_lon,
                   ST_Y(tst.location::geometry) AS to_lat, ST_X(tst.location::geometry) AS to_lon
            FROM route_segments rs
            JOIN route_stops fst ON fst.id = rs.from_stop_id
            JOIN route_stops tst ON tst.id = rs.to_stop_id
            WHERE rs.route_id = :route_id
            ORDER BY fst.sequence_no
        """),
        {"route_id": route_id},
    ).mappings().all()

    warnings: list[dict] = []
    cumulative_delay = timedelta(0)

    def check_window(to_stop_id, current_arrival) -> None:
        order_row = conn.execute(
            text("""
                SELECT o.id AS order_id, o.delivery_window_end
                FROM route_stops rst
                JOIN orders o ON o.id = rst.order_id
                WHERE rst.id = :stop_id AND rst.stop_type = 'delivery'
            """),
            {"stop_id": str(to_stop_id)},
        ).mappings().first()
        if order_row and current_arrival > order_row["delivery_window_end"]:
            warnings.append({
                "route_id": route_id,
                "order_id": str(order_row["order_id"]),
                "delay_min": round(cumulative_delay.total_seconds() / 60),
                "new_eta": current_arrival,
                "window_end": order_row["delivery_window_end"],
            })

    for seg in segments:
        expected_time = seg["from_departure"] + cumulative_delay
        mid_lat = (seg["from_lat"] + seg["to_lat"]) / 2
        mid_lon = (seg["from_lon"] + seg["to_lon"]) / 2

        try:
            weather = get_weather_at(mid_lat, mid_lon, expected_time)
        except Exception:
            # Тот же принцип отказоустойчивости, что и в
            # find_best_refuel_candidate (app/services/fuel.py): один
            # недоступный внешний вызов не должен ронять обработку всего
            # маршрута — этот перегон остаётся без погодной поправки.
            if cumulative_delay.total_seconds() > 0:
                check_window(seg["to_stop_id"], seg["to_arrival"] + cumulative_delay)
            continue

        condition = map_weather_code_to_condition(weather["weathercode"])
        speed_factor = compute_speed_factor(
            condition,
            precipitation_mm=weather["precipitation_mm"],
            wind_speed_ms=weather["wind_speed_ms"],
            visibility_m=weather["visibility_m"],
        )

        conn.execute(
            text("""
                INSERT INTO weather_snapshots
                    (route_segment_id, location, observed_at, condition,
                     precipitation_mm, temperature_c, wind_speed_ms, visibility_m, speed_factor)
                VALUES
                    (:segment_id, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
                     :observed_at, :condition, :precip, :temp, :wind, :visibility, :speed_factor)
            """),
            {
                "segment_id": str(seg["id"]),
                "lon": mid_lon, "lat": mid_lat,
                "observed_at": weather["observed_at"],
                "condition": condition,
                "precip": weather["precipitation_mm"],
                "temp": weather["temperature_c"],
                "wind": weather["wind_speed_ms"],
                "visibility": weather["visibility_m"],
                "speed_factor": speed_factor,
            },
        )

        if speed_factor < 1.0:
            adjusted_duration_min = round(seg["base_duration_min"] / speed_factor)
            extra_delay = timedelta(minutes=adjusted_duration_min - seg["base_duration_min"])

            conn.execute(
                text("UPDATE route_segments SET weather_adjusted_duration_min = :d WHERE id = :id"),
                {"d": adjusted_duration_min, "id": str(seg["id"])},
            )
            conn.execute(
                text("""
                    UPDATE route_stops
                    SET planned_arrival = planned_arrival + :delta,
                        planned_departure = planned_departure + :delta
                    WHERE route_id = :route_id AND sequence_no >= :seq
                """),
                {"route_id": route_id, "seq": seg["to_seq"], "delta": extra_delay},
            )
            cumulative_delay += extra_delay

        if cumulative_delay.total_seconds() > 0:
            check_window(seg["to_stop_id"], seg["to_arrival"] + cumulative_delay)

    if cumulative_delay.total_seconds() > 0:
        conn.execute(
            text("""
                UPDATE routes
                SET total_duration_min = total_duration_min + :extra_min,
                    planned_end = planned_end + :delta
                WHERE id = :route_id
            """),
            {
                "extra_min": round(cumulative_delay.total_seconds() / 60),
                "delta": cumulative_delay,
                "route_id": route_id,
            },
        )

    return warnings
