"""
Роутер топлива и АЗС — Фаза 3.

POST /routes/{route_id}/emergency-refuel — это и есть кнопка «Срочная
АЗС / забыл заправиться» из ТЗ: одно нажатие — ищем ближайшую
подходящую АЗС и перестраиваем маршрут с минимальным отклонением,
затрагивая только хвост маршрута (не весь рейс заново). Использует ту
же логику вставки, что и проактивная проверка при планировании (Фаза
3, app/services/fuel.py) — разница только в источнике координат
поиска: тут это живая позиция водителя, а не точка из уже
запланированного маршрута.
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth_deps import ensure_driver_access, require_actor, require_dispatcher
from ..services.auth import Principal
from ..db import get_conn, text
from ..services.fuel import find_nearby_fuel_stations, insert_refuel_stop_after

router = APIRouter(tags=["fuel"])


class FuelStationOut(BaseModel):
    id: uuid.UUID
    name: str | None = None
    brand: str | None = None
    lat: float
    lon: float
    straight_distance_m: float


@router.get("/fuel-stations/nearby", response_model=list[FuelStationOut], dependencies=[Depends(require_dispatcher)])
def nearby_fuel_stations(lat: float, lon: float, limit: int = 5):
    """
    Ближайшие АЗС по прямой (для показа на карте/в списке кандидатов).
    Реальное время в пути для конкретной пары точек считает OSRM — это
    делает /routes/{route_id}/emergency-refuel при выборе лучшего
    варианта, здесь достаточно быстрой прикидки по прямой.
    """
    with get_conn() as conn:
        rows = find_nearby_fuel_stations(conn, lat, lon, limit=limit)
    return rows


class EmergencyRefuelRequest(BaseModel):
    after_sequence_no: int  # последняя точка маршрута, которую водитель уже прошёл
    current_lat: float
    current_lon: float


class EmergencyRefuelResponse(BaseModel):
    station_name: str
    station_id: uuid.UUID
    new_stop_id: uuid.UUID
    detour_min: int


@router.post("/routes/{route_id}/emergency-refuel", response_model=EmergencyRefuelResponse, dependencies=[Depends(require_actor)])
def emergency_refuel(route_id: str, payload: EmergencyRefuelRequest, principal: Principal = Depends(require_actor)):
    with get_conn() as conn:
        route = conn.execute(
            text("SELECT id, vehicle_id, driver_id FROM routes WHERE id = :route_id"),
            {"route_id": route_id},
        ).mappings().first()
        if route is None:
            raise HTTPException(404, "Маршрут не найден")
        # В теле запроса водителя нет — чей это маршрут, берём из самого маршрута. Водитель
        # может перестроить только СВОЙ маршрут (диспетчер — любой); у маршрута без
        # водителя (driver_id NULL) водителю доступа нет.
        ensure_driver_access(principal, route["driver_id"])

        try:
            result = insert_refuel_stop_after(
                conn,
                route_id,
                payload.after_sequence_no,
                payload.current_lat,
                payload.current_lon,
                is_emergency=True,
            )
        except RuntimeError as exc:
            raise HTTPException(422, str(exc)) from exc

        # Экстренная заправка = предполагаем полный бак после неё.
        conn.execute(
            text("""
                UPDATE vehicles SET current_fuel_liters = fuel_tank_liters
                WHERE id = :vehicle_id
            """),
            {"vehicle_id": str(route["vehicle_id"])},
        )

    return EmergencyRefuelResponse(
        station_name=result["station_name"],
        station_id=uuid.UUID(result["station_id"]),
        new_stop_id=uuid.UUID(result["new_stop_id"]),
        detour_min=result["detour_min"],
    )
