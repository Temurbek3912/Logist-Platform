"""
Роутер РТО для рантайма — бэкенд-часть "встроенного таймера-счётчика
времени в пути для водителя" из ТЗ.

Сам таймер (визуальный компонент) — это, разумеется, часть мобильного
приложения водителя, которого в этом бэкенд-проекте нет. Но приложению
нужен источник истины: куда писать события "начал/закончил вождение",
и откуда брать "сколько я уже еду без перерыва". Это и есть эти два
эндпоинта.

Сознательно простая модель: POST /rto/events только пишет сырое
событие (без попытки на лету пересчитать нарастающие счётчики —
инкрементальный пересчёт при каждой записи легко сделать с ошибкой в
пограничных случаях). GET /rto/status считает текущее состояние по
логу за последние 24 часа каждый раз заново — да, чуть дороже по
чтению, зато корректность проще проверить и объяснить.
"""
import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth_deps import ensure_driver_access, require_actor
from ..services.auth import Principal
from ..services.offline import resolve_event_time
from ..db import get_conn, text
from ..services.crud import route_ownership_error
from ..services.rto import compute_rto_status_from_events, fetch_default_ruleset

router = APIRouter(prefix="/rto", tags=["rto"])

RtoEventType = Literal[
    "drive_start", "drive_pause", "break_start", "break_end", "rest_start", "rest_end"
]


class RtoEventCreate(BaseModel):
    driver_id: uuid.UUID
    route_id: Optional[uuid.UUID] = None
    event_type: RtoEventType
    # Когда событие произошло. По умолчанию — момент получения. Время с телефона проверяется
    # (app/services/offline.py): не из будущего, не старше суток, не раньше последнего события водителя.
    event_time: Optional[datetime] = None
    # Присваивается телефоном в момент действия: повторная отправка не создаёт дубль события.
    client_event_id: Optional[uuid.UUID] = None


class RtoEventOut(BaseModel):
    id: uuid.UUID
    driver_id: uuid.UUID
    event_type: str
    event_time: datetime


class RtoStatusOut(BaseModel):
    driver_id: uuid.UUID
    is_currently_driving: bool
    continuous_driving_min: float
    daily_driving_min: float
    continuous_driving_limit_min: int
    daily_driving_limit_min: int
    needs_break_now: bool
    # Тип последнего события за 24 часа (None — событий нет): по нему
    # приложение водителя понимает, едет ли он, на перерыве или на отдыхе.
    last_event_type: Optional[str] = None


@router.post("/events", response_model=RtoEventOut, dependencies=[Depends(require_actor)])
def log_rto_event(payload: RtoEventCreate, principal: Principal = Depends(require_actor)):
    """
    Пишет сырое событие РТО (см. модуль-докстринг). Дополнительно: событие
    'drive_start' с указанным route_id переводит маршрут из 'planned'/'draft'
    в 'active', его заказы — из 'planned' в 'in_transit' (все разом: это
    момент выезда; в 'delivered' заказ переходит позже, поштучно, в момент
    отметки его доставки — см. app/routers/driver_app.py), а его машину и водителя — из
    'available' в 'on_route' (см. POST /routes/{route_id}/complete в
    app/routers/optimization.py для обратного перехода). Это единственное место в проекте, где статус
    маршрута вообще меняется на 'active' (до водительского приложения
    других источников этого перехода нет). Переход происходит тихо и один
    раз: маршрут не найден, уже активен или уже завершён/отменён — событие
    всё равно пишется, диспетчеру важнее не потерять сырую запись, чем
    получить ошибку на побочном эффекте. Но это относится только к
    статусу маршрута: сам `route_id` и `driver_id` проверяются ДО записи —
    несуществующий водитель или маршрут даёт 404 (раньше — голый 500 от
    внешнего ключа rto_logs), а маршрут, назначенный другому водителю, — 409
    (раньше постороннее значение молча переводило чужой маршрут в 'active').
    Машина/водитель переводятся в
    'on_route' только если сейчас 'available' — если диспетчер успел
    поставить машину на обслуживание, пока маршрут ещё не начался,
    drive_start это не перебьёт. Именно переход маршрута в 'active' и
    делает отмену начатого маршрута надёжной (см.
    app/services/crud.py::route_cancel_blocker) — раньше единственной
    защитой было привходящее совпадение: строка в rto_logs, ссылающаяся на
    маршрут, мешала его удалить через внешний ключ.
    """
    ensure_driver_access(principal, payload.driver_id)
    now = datetime.now(timezone.utc)
    with get_conn() as conn:
        driver_exists = conn.execute(
            text("SELECT 1 FROM drivers WHERE id = :id"), {"id": str(payload.driver_id)}
        ).first()
        if driver_exists is None:
            raise HTTPException(404, "Водитель не найден")
        if payload.route_id:
            route_row = conn.execute(
                text("SELECT driver_id FROM routes WHERE id = :id"),
                {"id": str(payload.route_id)},
            ).mappings().first()
            if route_row is None:
                raise HTTPException(404, "Маршрут не найден")
            ownership_error = route_ownership_error(route_row["driver_id"], payload.driver_id)
            if ownership_error:
                raise HTTPException(409, ownership_error)

        # Время — не раньше последнего события водителя (новое событие нельзя вставить «в прошлое»
        # между уже записанными), не из будущего и не старше суток; см. app/services/offline.py.
        last = conn.execute(
            text("SELECT MAX(event_time) AS t FROM rto_logs WHERE driver_id = :id"),
            {"id": str(payload.driver_id)},
        ).mappings().one()["t"]
        event_time, _adjusted = resolve_event_time(payload.event_time, now, not_before=last)

        row = conn.execute(
            text("""
                INSERT INTO rto_logs (driver_id, route_id, event_type, event_time, client_event_id)
                VALUES (:driver_id, :route_id, :event_type, :event_time, :client_event_id)
                ON CONFLICT (driver_id, client_event_id) WHERE client_event_id IS NOT NULL DO NOTHING
                RETURNING id, driver_id, event_type, event_time
            """),
            {
                "driver_id": str(payload.driver_id),
                "route_id": str(payload.route_id) if payload.route_id else None,
                "event_type": payload.event_type,
                "event_time": event_time,
                "client_event_id": str(payload.client_event_id) if payload.client_event_id else None,
            },
        ).mappings().first()
        if row is None:
            # Тот же client_event_id уже принят (телефон повторил отправку — ответ потерялся): отдаём
            # прежнюю запись и НЕ повторяем побочные эффекты.
            return dict(
                conn.execute(
                    text("""
                        SELECT id, driver_id, event_type, event_time FROM rto_logs
                        WHERE driver_id = :driver_id AND client_event_id = :client_event_id
                    """),
                    {"driver_id": str(payload.driver_id), "client_event_id": str(payload.client_event_id)},
                ).mappings().one()
            )

        if payload.event_type == "drive_start" and payload.route_id:
            activated = conn.execute(
                text("""
                    UPDATE routes SET status = 'active'
                    WHERE id = :route_id AND status IN ('draft', 'planned')
                    RETURNING vehicle_id, driver_id
                """),
                {"route_id": str(payload.route_id)},
            ).mappings().first()
            if activated:
                conn.execute(
                    text("""
                        UPDATE orders SET status = 'in_transit'
                        WHERE status = 'planned'
                          AND id IN (SELECT order_id FROM route_stops
                                     WHERE route_id = :route_id AND order_id IS NOT NULL)
                    """),
                    {"route_id": str(payload.route_id)},
                )
                conn.execute(
                    text("UPDATE vehicles SET status = 'on_route' WHERE id = :id AND status = 'available'"),
                    {"id": str(activated["vehicle_id"])},
                )
                conn.execute(
                    text("UPDATE drivers SET status = 'on_route' WHERE id = :id AND status = 'available'"),
                    {"id": str(activated["driver_id"])},
                )
    return dict(row)


@router.get("/status/{driver_id}", response_model=RtoStatusOut, dependencies=[Depends(require_actor)])
def get_rto_status(driver_id: str, principal: Principal = Depends(require_actor)):
    """
    Считает текущие continuous/daily driving по журналу за последние 24
    часа. Логика намеренно простая (см. предупреждение в шапке файла):
    - `drive_start` открывает отрезок вождения;
    - `drive_pause` / `break_start` / `rest_start` закрывает его и
      прибавляет прошедшее время к обоим счётчикам;
    - `break_end` сбрасывает только continuous (короткий перерыв);
    - `rest_end` сбрасывает continuous И daily (суточный отдых).

    Не пытается угадать, был ли конкретный break_start/rest_start
    "достаточно длинным" перерывом по нормативу — это решает водитель,
    нажимая break_end либо rest_end (тем самым явно заявляя, какой это
    был перерыв). Если нужна проверка "а действительно ли перерыв был
    достаточно долгим" — она уже есть для готовых маршрутов в
    app/services/rto.py::validate_rto_compliance(), сюда можно принести
    ту же идею отдельным шагом, когда появится реальный опыт
    использования этого эндпоинта.
    """
    ensure_driver_access(principal, driver_id)
    with get_conn() as conn:
        events = conn.execute(
            text("""
                SELECT event_type, event_time
                FROM rto_logs
                WHERE driver_id = :driver_id
                  AND event_time >= now() - interval '24 hours'
                ORDER BY event_time ASC
            """),
            {"driver_id": driver_id},
        ).mappings().all()
        ruleset = fetch_default_ruleset(conn)

    status = compute_rto_status_from_events(events, ruleset, now=datetime.now(timezone.utc))

    try:
        driver_uuid = uuid.UUID(driver_id)
    except ValueError as exc:
        raise HTTPException(422, "driver_id должен быть UUID") from exc

    return RtoStatusOut(
        driver_id=driver_uuid,
        is_currently_driving=status["is_currently_driving"],
        continuous_driving_min=status["continuous_driving_min"],
        daily_driving_min=status["daily_driving_min"],
        continuous_driving_limit_min=ruleset["max_continuous_driving_min"],
        daily_driving_limit_min=ruleset["max_daily_driving_min"],
        needs_break_now=status["needs_break_now"],
        last_event_type=status["last_event_type"],
    )
