"""
Позиция водителя на маршруте: приём от приложения водителя и показ диспетчеру.

  * POST /driver/position — водитель (или диспетчер за него) присылает свою позицию. Принимается ТОЛЬКО пока у
    водителя есть идущий рейс (иначе 409 `no_active_route`): вне рейса сервер позицию не пишет, даже если
    приложение её шлёт. Хранится одна строка на водителя — последняя; запоздавшая (более старая) точка
    игнорируется. Истории передвижений нет намеренно.
  * GET /positions — диспетчеру: идущие рейсы с последней позицией водителя (или `null`, если её ещё не было), её
    возрастом и «свежестью» (на связи / давно не обновлялась / связи нет).

Вся логика проверки и представления — app/services/positions.py (проверена без БД). Здесь только SQL.
ЧЕСТНО: SQL не запускался на настоящем Postgres (нет БД в среде разработки) — см. tests/test_positions.py, где проверено
лишь, что все колонки есть в db/schema.sql.
"""
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth_deps import ensure_driver_access, require_actor, require_dispatcher
from ..db import get_conn, text
from ..services.auth import Principal
from ..services.positions import ERROR_MESSAGES, present_position, validate_fix

router = APIRouter(tags=["positions"])


class PositionIn(BaseModel):
    driver_id: uuid.UUID
    lat: float
    lon: float
    accuracy_m: Optional[float] = None
    speed_mps: Optional[float] = None
    heading_deg: Optional[float] = None
    recorded_at: Optional[datetime] = None


class PositionStored(BaseModel):
    stored: bool  # False — пришла более старая точка, чем уже сохранённая (игнорируется)


class PositionOut(BaseModel):
    lat: float
    lon: float
    accuracy_m: Optional[float] = None
    speed_kmh: Optional[int] = None
    heading_deg: Optional[float] = None
    recorded_at: datetime
    age_s: int
    freshness: str
    map_url: str


class DriverOnRoute(BaseModel):
    route_id: uuid.UUID
    driver_id: uuid.UUID
    driver_name: Optional[str] = None
    plate_number: Optional[str] = None
    position: Optional[PositionOut] = None


@router.post("/driver/position", response_model=PositionStored, dependencies=[Depends(require_actor)])
def report_position(payload: PositionIn, principal: Principal = Depends(require_actor)):
    """Принять позицию. Ошибки — `detail={"code", "message"}`, как у остальных водительских эндпоинтов."""
    ensure_driver_access(principal, payload.driver_id)
    now = datetime.now(timezone.utc)
    fix, error = validate_fix(
        payload.lat, payload.lon, payload.accuracy_m, payload.speed_mps, payload.heading_deg, payload.recorded_at, now,
    )
    if error:
        raise HTTPException(422, {"code": error, "message": ERROR_MESSAGES[error]})
    with get_conn() as conn:
        route = conn.execute(
            text("SELECT id FROM routes WHERE driver_id = :driver_id AND status = 'active' LIMIT 1"),
            {"driver_id": str(payload.driver_id)},
        ).mappings().first()
        if route is None:
            raise HTTPException(409, {"code": "no_active_route", "message": "У водителя нет идущего рейса: позиция не принимается"})
        stored = conn.execute(
            text("""
                INSERT INTO driver_positions (driver_id, route_id, lat, lon, accuracy_m, speed_mps, heading_deg, recorded_at, received_at)
                VALUES (:driver_id, :route_id, :lat, :lon, :accuracy_m, :speed_mps, :heading_deg, :recorded_at, :received_at)
                ON CONFLICT (driver_id) DO UPDATE SET
                    route_id = EXCLUDED.route_id, lat = EXCLUDED.lat, lon = EXCLUDED.lon, accuracy_m = EXCLUDED.accuracy_m,
                    speed_mps = EXCLUDED.speed_mps, heading_deg = EXCLUDED.heading_deg,
                    recorded_at = EXCLUDED.recorded_at, received_at = EXCLUDED.received_at
                WHERE driver_positions.recorded_at < EXCLUDED.recorded_at
                RETURNING driver_id
            """),
            {"driver_id": str(payload.driver_id), "route_id": str(route["id"]), "received_at": now, **fix},
        ).first()
    return {"stored": stored is not None}


@router.get("/positions", response_model=list[DriverOnRoute], dependencies=[Depends(require_dispatcher)])
def list_positions():
    """Идущие рейсы с последней позицией водителя. Рейсы без позиции остаются в списке (`position: null`)."""
    now = datetime.now(timezone.utc)
    with get_conn() as conn:
        rows = conn.execute(
            text("""
                SELECT r.id AS route_id, r.driver_id, u.full_name AS driver_name, v.plate_number,
                       p.lat, p.lon, p.accuracy_m, p.speed_mps, p.heading_deg, p.recorded_at
                FROM routes r
                JOIN vehicles v ON v.id = r.vehicle_id
                JOIN drivers d ON d.id = r.driver_id
                JOIN users u ON u.id = d.user_id
                LEFT JOIN driver_positions p ON p.driver_id = r.driver_id
                WHERE r.status = 'active'
                ORDER BY u.full_name
            """)
        ).mappings().all()
    return [
        {
            "route_id": r["route_id"], "driver_id": r["driver_id"], "driver_name": r["driver_name"],
            "plate_number": r["plate_number"], "position": present_position(dict(r), now),
        }
        for r in rows
    ]
