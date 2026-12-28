import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.exc import IntegrityError

from ..auth_deps import require_dispatcher
from ..db import get_conn, text
from ..schemas import VehicleCreate, VehicleLocationUpdate, VehicleOut, VehicleUpdate
from ..services.capacity import onboard_load_error
from ..services.crud import (
    PG_FOREIGN_KEY_VIOLATION,
    PG_UNIQUE_VIOLATION,
    EmptyUpdateError,
    build_update_set,
    pg_error_code,
)

router = APIRouter(prefix="/vehicles", tags=["vehicles"])

_PATCHABLE = {
    "plate_number", "model", "body_length_cm", "body_width_cm",
    "body_height_cm", "max_weight_kg", "fuel_tank_liters",
    "fuel_consumption_l_100km", "status",
    "onboard_weight_kg", "onboard_volume_m3",
}
_NULLABLE = {"model"}

# Один и тот же набор колонок во всех ответах (см. VehicleOut) — раньше
# current_fuel_liters нигде не отдавался, а интерфейс по нему рисует шкалу.
_OUT_COLUMNS = """id, plate_number, model, body_length_cm, body_width_cm,
                          body_height_cm, max_weight_kg, fuel_tank_liters,
                          fuel_consumption_l_100km, current_fuel_liters, onboard_weight_kg, onboard_volume_m3, status"""


@router.post("", response_model=VehicleOut, dependencies=[Depends(require_dispatcher)])
def create_vehicle(payload: VehicleCreate):
    load_error = onboard_load_error(
        payload.onboard_weight_kg, payload.onboard_volume_m3, payload.max_weight_kg,
        payload.body_length_cm * payload.body_width_cm * payload.body_height_cm / 1_000_000,
    )
    if load_error:
        raise HTTPException(422, load_error)

    params = payload.model_dump(exclude={"current_lat", "current_lon"})
    params["lat"] = payload.current_lat
    params["lon"] = payload.current_lon

    with get_conn() as conn:
        row = conn.execute(
            text("""
                INSERT INTO vehicles
                    (plate_number, model, body_length_cm, body_width_cm,
                     body_height_cm, max_weight_kg, fuel_tank_liters,
                     fuel_consumption_l_100km, current_fuel_liters,
                     onboard_weight_kg, onboard_volume_m3,
                     current_location)
                VALUES
                    (:plate_number, :model, :body_length_cm, :body_width_cm,
                     :body_height_cm, :max_weight_kg, :fuel_tank_liters,
                     :fuel_consumption_l_100km, :fuel_tank_liters,
                     :onboard_weight_kg, :onboard_volume_m3,
                     CASE WHEN :lat IS NULL OR :lon IS NULL THEN NULL
                          ELSE ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography
                     END)
                RETURNING id, plate_number, model, body_length_cm,
                          body_width_cm, body_height_cm, max_weight_kg,
                          fuel_tank_liters, fuel_consumption_l_100km,
                          current_fuel_liters, onboard_weight_kg, onboard_volume_m3, status
            """),
            params,
        ).mappings().one()
    # Примечание: current_fuel_liters по умолчанию = ёмкость бака
    # (предполагаем полный бак при регистрации машины) — упрощение MVP.
    return dict(row)


@router.get("", response_model=list[VehicleOut], dependencies=[Depends(require_dispatcher)])
def list_vehicles():
    with get_conn() as conn:
        rows = conn.execute(
            text("""
                SELECT id, plate_number, model, body_length_cm, body_width_cm,
                       body_height_cm, max_weight_kg, fuel_tank_liters,
                       fuel_consumption_l_100km, current_fuel_liters, onboard_weight_kg, onboard_volume_m3, status
                FROM vehicles
                ORDER BY plate_number
            """)
        ).mappings().all()
    return [dict(r) for r in rows]


@router.patch("/{vehicle_id}/location", response_model=VehicleOut, dependencies=[Depends(require_dispatcher)])
def update_vehicle_location(vehicle_id: str, payload: VehicleLocationUpdate):
    """
    Обновляет текущую позицию машины. Понадобится и для Фазы 1 (машина
    должна знать, откуда стартовать), и позже для Tracking Service —
    когда появится реальный GPS-трекинг, он будет дёргать этот же
    эндпоинт (или его аналог) на каждое обновление координат.
    """
    with get_conn() as conn:
        row = conn.execute(
            text("""
                UPDATE vehicles
                SET current_location = ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography
                WHERE id = :vehicle_id
                RETURNING id, plate_number, model, body_length_cm, body_width_cm,
                          body_height_cm, max_weight_kg, fuel_tank_liters,
                          fuel_consumption_l_100km, current_fuel_liters, onboard_weight_kg, onboard_volume_m3, status
            """),
            {"vehicle_id": vehicle_id, "lat": payload.lat, "lon": payload.lon},
        ).mappings().first()
    if row is None:
        raise HTTPException(404, "Машина не найдена")
    return dict(row)


@router.patch("/{vehicle_id}", response_model=VehicleOut, dependencies=[Depends(require_dispatcher)])
def update_vehicle(vehicle_id: uuid.UUID, payload: VehicleUpdate):
    """
    Редактирование машины. Нельзя, пока машина 'on_route'. Если меняется
    объём бака, текущий остаток топлива обрезается до нового бака (иначе
    получили бы «залито 400 л в бак на 300»).

    Известное упрощение: изменение габаритов кузова не пересчитывает
    раскладку уже построенных маршрутов (packing_plans) — они остаются
    посчитанными под старый кузов; при необходимости маршрут нужно
    построить заново.
    """
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "Нет полей для изменения")

    try:
        set_sql, params = build_update_set(changes, _PATCHABLE, _NULLABLE)
    except (ValueError, EmptyUpdateError) as exc:
        raise HTTPException(422, str(exc)) from exc

    if "fuel_tank_liters" in changes:
        set_sql += ", current_fuel_liters = LEAST(current_fuel_liters, :fuel_tank_liters)"
    params["id"] = str(vehicle_id)

    try:
        with get_conn() as conn:
            current = conn.execute(
                text("""
                    SELECT status, max_weight_kg, body_length_cm, body_width_cm, body_height_cm,
                           onboard_weight_kg, onboard_volume_m3
                    FROM vehicles WHERE id = :id FOR UPDATE
                """),
                {"id": str(vehicle_id)},
            ).mappings().first()
            if current is None:
                raise HTTPException(404, "Машина не найдена")
            if current["status"] == "on_route":
                raise HTTPException(409, "Машина сейчас в рейсе — редактировать нельзя")

            # Груз на борту не должен превышать вместимость — проверяем на
            # ИТОГОВЫХ значениях (менялись могут и груз, и грузоподъёмность,
            # и габариты кузова: уменьшили кузов, а груз остался прежним).
            merged = {k: changes.get(k, current[k]) for k in (
                "max_weight_kg", "body_length_cm", "body_width_cm", "body_height_cm",
                "onboard_weight_kg", "onboard_volume_m3",
            )}
            load_error = onboard_load_error(
                float(merged["onboard_weight_kg"]), float(merged["onboard_volume_m3"]),
                float(merged["max_weight_kg"]),
                merged["body_length_cm"] * merged["body_width_cm"] * merged["body_height_cm"] / 1_000_000,
            )
            if load_error:
                raise HTTPException(422, load_error)

            row = conn.execute(
                text(f"UPDATE vehicles SET {set_sql} WHERE id = :id RETURNING {_OUT_COLUMNS}"),
                params,
            ).mappings().one()
    except IntegrityError as exc:
        if pg_error_code(exc) == PG_UNIQUE_VIOLATION:
            raise HTTPException(409, "Машина с таким госномером уже есть") from exc
        raise HTTPException(422, "Значения не прошли проверку базы данных") from exc
    return dict(row)


@router.delete("/{vehicle_id}", status_code=204, dependencies=[Depends(require_dispatcher)])
def delete_vehicle(vehicle_id: uuid.UUID):
    """
    Удаление машины. Если она уже фигурировала хотя бы в одном маршруте
    (routes.vehicle_id — внешний ключ без каскада), удалить нельзя — иначе
    пропала бы история рейсов. Такую машину можно вывести из работы
    статусом 'maintenance' через PATCH.
    """
    try:
        with get_conn() as conn:
            deleted = conn.execute(
                text("DELETE FROM vehicles WHERE id = :id AND status <> 'on_route' RETURNING id"),
                {"id": str(vehicle_id)},
            ).first()
            if deleted is None:
                exists = conn.execute(
                    text("SELECT status FROM vehicles WHERE id = :id"), {"id": str(vehicle_id)}
                ).mappings().first()
                if exists is None:
                    raise HTTPException(404, "Машина не найдена")
                raise HTTPException(409, "Машина сейчас в рейсе — удалить нельзя")
    except IntegrityError as exc:
        if pg_error_code(exc) == PG_FOREIGN_KEY_VIOLATION:
            raise HTTPException(
                409, "Машина уже есть в истории маршрутов — удалить нельзя (можно перевести в ремонт)"
            ) from exc
        raise
    return Response(status_code=204)
