"""
Клиент погоды — Фаза 5.

Сейчас Open-Meteo (https://open-meteo.com) — бесплатно, без ключа, без
лимитов на некоммерческое использование (см. TMS_Architecture_and_Plan.md,
п.1.2). Как и с геокодированием (app/geocoding.py) и роутингом
(app/osrm_client.py) — провайдер спрятан за этим модулем: если после
одобрения проекта решите перейти на платный метео-API с более точным
гиперлокальным прогнозом, менять нужно будет только этот файл.

ЧЕСТНО: этот клиент не прогонялся вживую — в песочнице, где писался
код, нет доступа в интернет. Синтаксис проверен (py_compile), формат
ответа Open-Meteo (поля hourly.*, единицы измерения) сверен с публичной
документацией сервиса по памяти — есть шанс, что при реальном вызове
что-то по мелочи разойдётся (например, набор полей в конкретном плане
API). Проверьте одним реальным вызовом перед тем как полагаться на это
в проде. Чистая логика без сети — app/services/weather.py — протестирована
отдельно (tests/test_weather.py).
"""
import os
from datetime import datetime, timezone
from typing import Optional

import httpx

WEATHER_API_URL = os.environ.get("WEATHER_API_URL", "https://api.open-meteo.com/v1/forecast")


class WeatherError(Exception):
    pass


def _parse_hour(iso_str: str) -> datetime:
    return datetime.strptime(iso_str, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)


def get_weather_at(lat: float, lon: float, at_time: datetime) -> dict:
    """
    Погода в точке (lat, lon) на конкретный момент at_time.

    Один HTTP-вызов на точку, не пакетный запрос на весь маршрут сразу.
    Open-Meteo умеет принимать несколько точек в одном запросе (списком
    через запятую в latitude/longitude), но тогда одному запросу
    соответствует ОДИН общий диапазон дат для всех точек — а перегоны
    одного маршрута могут ожидаться в разные календарные сутки
    (например, многосуточный рейс). Не стал усложнять ради этого:
    перегонов в одном рейсе обычно немного (десятки, не тысячи), так что
    это не тот узкий по стоимости место, что матрица расстояний OSRM
    (см. обоснование N² в TMS_Architecture_and_Plan.md) — оптимизация до
    пакетного запроса остаётся понятным кандидатом, если объём вырастет.

    Возвращает словарь: weathercode (int, стандартные коды WMO),
    precipitation_mm, wind_speed_ms, visibility_m (может быть None —
    не все планы Open-Meteo отдают видимость почасово), temperature_c,
    observed_at (datetime — фактический час, на который взяты данные).
    """
    at_time_utc = at_time.astimezone(timezone.utc) if at_time.tzinfo else at_time.replace(tzinfo=timezone.utc)
    date_str = at_time_utc.date().isoformat()

    response = httpx.get(
        WEATHER_API_URL,
        params={
            "latitude": lat,
            "longitude": lon,
            "hourly": "weathercode,precipitation,windspeed_10m,visibility,temperature_2m",
            "windspeed_unit": "ms",
            "start_date": date_str,
            "end_date": date_str,
            "timezone": "UTC",
        },
        timeout=10.0,
    )
    response.raise_for_status()
    data = response.json()

    hourly = data.get("hourly")
    if not hourly or not hourly.get("time"):
        raise WeatherError(f"Open-Meteo не вернул почасовые данные для ({lat}, {lon})")

    times = hourly["time"]
    target_hour = at_time_utc.replace(minute=0, second=0, microsecond=0)
    target_iso = target_hour.strftime("%Y-%m-%dT%H:%M")

    try:
        idx = times.index(target_iso)
    except ValueError:
        # Точного совпадения часа не нашлось (например, запрошенное время
        # на границе суток) — берём ближайший доступный час, а не падаем.
        idx = min(range(len(times)), key=lambda i: abs(_parse_hour(times[i]) - target_hour))

    def _at(field: str) -> Optional[float]:
        values = hourly.get(field)
        if not values or idx >= len(values):
            return None
        return values[idx]

    return {
        "weathercode": int(_at("weathercode") or 0),
        "precipitation_mm": _at("precipitation"),
        "wind_speed_ms": _at("windspeed_10m"),
        "visibility_m": _at("visibility"),
        "temperature_c": _at("temperature_2m"),
        "observed_at": _parse_hour(times[idx]),
    }
