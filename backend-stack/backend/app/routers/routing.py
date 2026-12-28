import os

import httpx
from fastapi import APIRouter, Depends, HTTPException

from ..auth_deps import require_dispatcher

router = APIRouter(prefix="/routing", tags=["routing"])

OSRM_URL = os.environ.get("OSRM_URL", "http://localhost:5000")


@router.get("/eta", dependencies=[Depends(require_dispatcher)])
def get_eta(from_lat: float, from_lon: float, to_lat: float, to_lon: float):
    """
    Диагностический эндпоинт: подтверждает, что OSRM поднят и отвечает
    на реальные запросы. В Фазе 1 матрица времени будет запрашиваться
    напрямую из Optimization Service (для сразу многих точек через
    /table/..., а не через этот роут) — этот эндпоинт нужен just чтобы
    убедиться, что вся инфраструктура склеена, ещё до того как
    появится сама VRP-логика.
    """
    url = f"{OSRM_URL}/route/v1/driving/{from_lon},{from_lat};{to_lon},{to_lat}"
    try:
        response = httpx.get(url, params={"overview": "false"}, timeout=10.0)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"OSRM недоступен: {exc}") from exc

    data = response.json()
    if data.get("code") != "Ok" or not data.get("routes"):
        raise HTTPException(status_code=404, detail="Маршрут не найден")

    route = data["routes"][0]
    return {
        "distance_km": round(route["distance"] / 1000, 2),
        "duration_min": round(route["duration"] / 60, 1),
    }
