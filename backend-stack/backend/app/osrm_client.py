"""Клиент к OSRM Table API — матрица времени/расстояний одним запросом."""
import os

import httpx

OSRM_URL = os.environ.get("OSRM_URL", "http://localhost:5000")

# Используется, когда OSRM не смог построить путь между конкретной парой
# точек (например, точка вне дорожной сети) — большое число вместо None,
# чтобы решатель просто избегал такой пары, а не падал на TypeError.
UNREACHABLE_TIME_MIN = 999_999
UNREACHABLE_DISTANCE_M = 999_999_999


def get_time_distance_matrix(coords: list[tuple[float, float]]):
    """
    coords — список (lat, lon), тот же порядок и длина, что и у узлов VRP.
    Возвращает (time_matrix_min, distance_matrix_m) — оба NxN.
    Один HTTP-вызов на весь набор точек сразу (а не N^2 отдельных
    запросов) — см. обсуждение в TMS_Architecture_and_Plan.md, почему
    это принципиально для стоимости и скорости на матрицах такого рода.
    """
    coord_str = ";".join(f"{lon},{lat}" for lat, lon in coords)
    url = f"{OSRM_URL}/table/v1/driving/{coord_str}"

    response = httpx.get(url, params={"annotations": "duration,distance"}, timeout=30.0)
    response.raise_for_status()
    data = response.json()
    if data.get("code") != "Ok":
        raise RuntimeError(f"OSRM Table API вернул ошибку: {data.get('code')}")

    durations_sec = data["durations"]
    distances_m = data["distances"]

    time_matrix_min = [
        [round(d / 60) if d is not None else UNREACHABLE_TIME_MIN for d in row]
        for row in durations_sec
    ]
    distance_matrix_m = [
        [round(d) if d is not None else UNREACHABLE_DISTANCE_M for d in row]
        for row in distances_m
    ]
    return time_matrix_min, distance_matrix_m


def get_single_route(from_lat: float, from_lon: float, to_lat: float, to_lon: float) -> dict:
    """
    Возвращает {'distance_m': .., 'duration_min': ..} для одной пары точек
    через OSRM Route API. Используется там, где нужен только один
    перегон (сервис топлива при сравнении кандидатов АЗС), а не вся
    матрица сразу.
    """
    url = f"{OSRM_URL}/route/v1/driving/{from_lon},{from_lat};{to_lon},{to_lat}"
    response = httpx.get(url, params={"overview": "false"}, timeout=10.0)
    response.raise_for_status()
    data = response.json()
    if data.get("code") != "Ok" or not data.get("routes"):
        raise RuntimeError(f"OSRM Route API: маршрут не найден ({data.get('code')})")
    route = data["routes"][0]
    return {"distance_m": route["distance"], "duration_min": route["duration"] / 60}
