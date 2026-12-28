"""
Эндпоинты для приложения водителя (frontend-driver/).

Два действия, без которых водительское приложение невозможно:

  * GET  /drivers/{driver_id}/route — «мой рейс»: текущий (в пути) или
    ближайший построенный маршрут ЭТОГО водителя сразу в том виде, в каком
    его рисует экран — с адресами, координатами, окнами, контактом клиента
    и отметкой «пройдено» по каждой остановке. Раньше такого эндпоинта не
    было: `PlannedRoute` отдаёт остановки без адресов (frontend
    диспетчера сам сопоставляет `order_id` с заказом), а у водителя
    списка заказов под рукой нет.
  * POST /routes/{route_id}/stops/{sequence_no}/done — водитель отметил
    остановку выполненной. Закрывает главное «Известное упрощение» ранее:
    маршрут больше не считается доставленным разом — доставка заказа
    фиксируется в момент отметки его остановки 'delivery', и клиент в
    `GET /orders/{id}/track` видит 'delivered' сразу, а не после
    завершения всего рейса. Правила (строгий порядок, идемпотентность,
    только в статусе 'active') — в app/services/stops.py.

  * POST /routes/{route_id}/stops/{sequence_no}/fail — «не получилось»:
    клиента нет, отказ принять, адрес не найден, груз не готов. Без этого
    строгий порядок отметок был бы тупиком (водитель мог только ждать или
    нажать «доставлен», когда это не так). Остановка считается пройденной,
    рейс идёт дальше; заказ становится 'failed' с причиной, диспетчер
    решает, пробовать ли снова (POST /orders/{id}/requeue). Если не удалось
    ЗАБРАТЬ груз, доставка того же заказа пропускается автоматически.

Рейс по-прежнему начинается событием РТО 'drive_start' и заканчивается
`POST /routes/{id}/complete` — эти два эндпоинта не менялись. Отметка
последней остановки сама рейс НЕ завершает: `all_done=true` в ответе —
сигнал приложению показать кнопку «Завершить рейс». Это сознательно:
завершение освобождает машину и водителя, а возврат на базу (финальный
'depot') — тоже часть рейса, и решать, что он закончился, должен
человек, а не последний тап по накладной.

Ответы об ошибках здесь — `detail={"code": ..., "message": ...}`, а не
голая строка, как в остальном API: приложение водителя переводит
сообщение по `code` на язык интерфейса (RU/UZ/EN), а свободный русский
текст оставляет только запасным вариантом.

ЧЕСТНО: SQL сверен со схемой db/schema.sql вручную, но на настоящем
Postgres не запускался (в песочнице, где это писалось, нет ни БД, ни
fastapi). Чистая часть — app/services/stops.py — протестирована
(tests/test_stops.py).
"""
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth_deps import ensure_driver_access, require_actor
from ..services.auth import Principal
from ..db import get_conn, text
from ..services.crud import route_ownership_error
from ..services.offline import resolve_event_time
from ..services.stops import (
    SKIPPED_DELIVERY_REASON,
    VERDICT_ALREADY_DONE,
    VERDICT_CONFLICT,
    VERDICT_INVALID,
    VERDICT_NOT_FOUND,
    all_stops_done,
    decide_stop_done,
    decide_stop_fail,
    is_done,
    is_failed,
    is_markable,
    last_passed_sequence_no,
    linked_delivery_to_skip,
    next_pending_stop,
)

router = APIRouter(tags=["driver-app"])


class DriverStopOut(BaseModel):
    sequence_no: int
    stop_type: str
    order_id: Optional[uuid.UUID] = None
    # Адрес заказа (забор — для pickup, доставка — для delivery). У
    # 'depot' и 'refuel' адреса нет: приложение подписывает их само.
    address: Optional[str] = None
    lat: float
    lon: float
    planned_arrival: Optional[datetime] = None
    # Окно заказа, относящееся именно к этому типу остановки.
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None
    # Что водителю нужно знать на месте (только для pickup/delivery).
    client_name: Optional[str] = None
    client_phone: Optional[str] = None
    weight_kg: Optional[float] = None
    volume_m3: Optional[float] = None
    is_fragile: Optional[bool] = None
    # Название АЗС (только для 'refuel').
    station_name: Optional[str] = None
    # Руками отмечается (не 'depot') и уже отмечено.
    markable: bool
    # Пройдена — успешно ИЛИ нет (тогда ещё failed=True и failure_reason).
    done: bool
    failed: bool = False
    # Код причины; 'pickup_failed' — доставка пропущена автоматически.
    failure_reason: Optional[str] = None
    actual_departure: Optional[datetime] = None


class DriverRouteOut(BaseModel):
    route_id: uuid.UUID
    status: str  # 'planned' — ещё не выехал; 'active' — в пути
    vehicle_id: uuid.UUID
    plate_number: str
    total_distance_km: float
    total_duration_min: int
    stops: list[DriverStopOut]
    # Следующая к отметке остановка (None, если все пройдены).
    next_sequence_no: Optional[int] = None
    all_done: bool
    # Значение для `after_sequence_no` в POST /routes/{id}/emergency-refuel.
    last_passed_sequence_no: Optional[int] = None


class StopDoneRequest(BaseModel):
    # driver_id должен совпадать с водителем из токена (диспетчер — любой): ensure_driver_access.
    driver_id: uuid.UUID
    # Когда водитель отметил на самом деле (приложение хранит действия в очереди, если нет связи).
    # Проверяется: не из будущего, не старше суток, не раньше уже отмеченных остановок рейса.
    occurred_at: Optional[datetime] = None


class StopDoneResponse(BaseModel):
    route_id: uuid.UUID
    sequence_no: int
    # True — остановка уже была отмечена раньше, этот вызов ничего не менял.
    already_done: bool
    actual_departure: datetime
    # Заказ, ставший 'delivered' именно этим вызовом (только для delivery).
    delivered_order_id: Optional[uuid.UUID] = None
    next_sequence_no: Optional[int] = None
    all_done: bool


class StopFailRequest(BaseModel):
    driver_id: uuid.UUID
    occurred_at: Optional[datetime] = None  # см. StopDoneRequest.occurred_at
    # Код из app/services/stops.py::FAIL_REASONS_BY_STOP (свой набор у забора
    # и у доставки). Валидируется правилом, а не типом: список зависит от
    # типа остановки, которого в теле запроса нет.
    reason: str


class StopFailResponse(BaseModel):
    route_id: uuid.UUID
    sequence_no: int
    # True — остановка уже была отмечена неудачной, этот вызов ничего не менял.
    already_done: bool
    # Заказ, ставший 'failed' именно этим вызовом.
    failed_order_id: Optional[uuid.UUID] = None
    # Доставка, пропущенная автоматически из-за несостоявшегося забора.
    skipped_sequence_no: Optional[int] = None
    next_sequence_no: Optional[int] = None
    all_done: bool


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message, **extra})


@router.get("/drivers/{driver_id}/route", response_model=Optional[DriverRouteOut], dependencies=[Depends(require_actor)])
def get_driver_route(driver_id: uuid.UUID, principal: Principal = Depends(require_actor)):
    """
    Текущий рейс водителя: сначала 'active' (он в пути), иначе самый новый
    'planned'. Нет рейса — `null` (это не ошибка, водитель просто свободен);
    несуществующий водитель — 404.
    """
    ensure_driver_access(principal, driver_id)
    with get_conn() as conn:
        if conn.execute(
            text("SELECT 1 FROM drivers WHERE id = :id"), {"id": str(driver_id)}
        ).first() is None:
            raise _err(404, "driver_not_found", "Водитель не найден")

        route = conn.execute(
            text("""
                SELECT r.id, r.status, r.vehicle_id, v.plate_number,
                       r.total_distance_km, r.total_duration_min
                FROM routes r JOIN vehicles v ON v.id = r.vehicle_id
                WHERE r.driver_id = :driver_id AND r.status IN ('planned', 'active')
                ORDER BY (r.status = 'active') DESC, r.created_at DESC
                LIMIT 1
            """),
            {"driver_id": str(driver_id)},
        ).mappings().first()
        if route is None:
            return None

        rows = conn.execute(
            text("""
                SELECT s.sequence_no, s.stop_type, s.order_id,
                       s.planned_arrival, s.actual_departure, s.failure_reason,
                       ST_Y(s.location::geometry) AS lat,
                       ST_X(s.location::geometry) AS lon,
                       o.client_name, o.client_phone,
                       o.weight_kg, o.volume_m3, o.is_fragile,
                       o.pickup_window_start, o.pickup_window_end,
                       o.delivery_window_start, o.delivery_window_end,
                       pa.raw_text AS pickup_address,
                       da.raw_text AS delivery_address,
                       fs.name AS station_name
                FROM route_stops s
                LEFT JOIN orders o ON o.id = s.order_id
                LEFT JOIN addresses pa ON pa.id = o.pickup_address_id
                LEFT JOIN addresses da ON da.id = o.delivery_address_id
                LEFT JOIN refuel_stops rs ON rs.route_stop_id = s.id
                LEFT JOIN fuel_stations fs ON fs.id = rs.fuel_station_id
                WHERE s.route_id = :route_id
                ORDER BY s.sequence_no
            """),
            {"route_id": str(route["id"])},
        ).mappings().all()

    stops_out = []
    for r in rows:
        is_pickup = r["stop_type"] == "pickup"
        is_delivery = r["stop_type"] == "delivery"
        with_order = is_pickup or is_delivery
        stops_out.append(
            DriverStopOut(
                sequence_no=r["sequence_no"],
                stop_type=r["stop_type"],
                order_id=r["order_id"],
                address=(r["pickup_address"] if is_pickup else r["delivery_address"] if is_delivery else None),
                lat=r["lat"],
                lon=r["lon"],
                planned_arrival=r["planned_arrival"],
                window_start=(r["pickup_window_start"] if is_pickup else r["delivery_window_start"] if is_delivery else None),
                window_end=(r["pickup_window_end"] if is_pickup else r["delivery_window_end"] if is_delivery else None),
                client_name=r["client_name"] if with_order else None,
                client_phone=r["client_phone"] if with_order else None,
                weight_kg=float(r["weight_kg"]) if with_order and r["weight_kg"] is not None else None,
                volume_m3=float(r["volume_m3"]) if with_order and r["volume_m3"] is not None else None,
                is_fragile=r["is_fragile"] if with_order else None,
                station_name=r["station_name"] if r["stop_type"] == "refuel" else None,
                markable=is_markable(r),
                done=is_done(r),
                failed=is_failed(r),
                failure_reason=r["failure_reason"],
                actual_departure=r["actual_departure"],
            )
        )

    pending = next_pending_stop(rows)
    return DriverRouteOut(
        route_id=route["id"],
        status=route["status"],
        vehicle_id=route["vehicle_id"],
        plate_number=route["plate_number"],
        total_distance_km=float(route["total_distance_km"] or 0),
        total_duration_min=int(route["total_duration_min"] or 0),
        stops=stops_out,
        next_sequence_no=pending["sequence_no"] if pending else None,
        all_done=all_stops_done(rows),
        last_passed_sequence_no=last_passed_sequence_no(rows),
    )


@router.post("/routes/{route_id}/stops/{sequence_no}/done", response_model=StopDoneResponse, dependencies=[Depends(require_actor)])
def mark_stop_done(route_id: uuid.UUID, sequence_no: int, payload: StopDoneRequest, principal: Principal = Depends(require_actor)):
    """
    Водитель отметил остановку выполненной. Транзакция держит строку
    маршрута (`FOR UPDATE`), поэтому два быстрых тапа подряд не
    разъедутся: второй дождётся первого и получит `already_done`.

    Остановка 'delivery' заодно переводит свой заказ в 'delivered' (из
    'planned'/'in_transit' — как и complete_route; не трогает 'cancelled').
    """
    ensure_driver_access(principal, payload.driver_id)
    now = datetime.now(timezone.utc)
    with get_conn() as conn:
        route = conn.execute(
            text("SELECT status, driver_id FROM routes WHERE id = :id FOR UPDATE"),
            {"id": str(route_id)},
        ).mappings().first()
        if route is None:
            raise _err(404, "route_not_found", "Маршрут не найден")

        ownership_error = route_ownership_error(route["driver_id"], payload.driver_id)
        if ownership_error:
            raise _err(409, "not_your_route", ownership_error)

        stops = [
            dict(r)
            for r in conn.execute(
                text("""
                    SELECT sequence_no, stop_type, order_id, actual_departure, failure_reason
                    FROM route_stops WHERE route_id = :id ORDER BY sequence_no
                """),
                {"id": str(route_id)},
            ).mappings().all()
        ]

        decision = decide_stop_done(route["status"], stops, sequence_no)
        if decision.verdict == VERDICT_NOT_FOUND:
            raise _err(404, decision.code, decision.message)
        if decision.verdict == VERDICT_CONFLICT:
            extra = (
                {"expected_sequence_no": decision.expected_sequence_no}
                if decision.expected_sequence_no is not None
                else {}
            )
            raise _err(409, decision.code, decision.message, **extra)

        target = next(s for s in stops if s["sequence_no"] == sequence_no)
        delivered_order_id = None
        # Время отметки — то, что прислал телефон (после проверки), а не момент получения запроса;
        # не раньше уже отмеченных остановок этого рейса. Решение (можно ли отметить) от времени не зависит.
        ts, _adjusted = resolve_event_time(
            payload.occurred_at, now, not_before=max((s["actual_departure"] for s in stops if s["actual_departure"]), default=None)
        )

        if decision.verdict == VERDICT_ALREADY_DONE:
            departure = target["actual_departure"]
        else:
            marked = conn.execute(
                text("""
                    UPDATE route_stops
                    SET actual_arrival = COALESCE(actual_arrival, :ts), actual_departure = :ts
                    WHERE route_id = :id AND sequence_no = :seq
                    RETURNING actual_departure
                """),
                {"id": str(route_id), "seq": sequence_no, "ts": ts},
            ).mappings().one()
            departure = marked["actual_departure"]
            target["actual_departure"] = departure

            if target["stop_type"] == "delivery" and target["order_id"]:
                delivered = conn.execute(
                    text("""
                        UPDATE orders SET status = 'delivered'
                        WHERE id = :order_id AND status IN ('planned', 'in_transit')
                        RETURNING id
                    """),
                    {"order_id": str(target["order_id"])},
                ).mappings().first()
                if delivered:
                    delivered_order_id = delivered["id"]

    pending = next_pending_stop(stops)
    return StopDoneResponse(
        route_id=route_id,
        sequence_no=sequence_no,
        already_done=decision.verdict == VERDICT_ALREADY_DONE,
        actual_departure=departure,
        delivered_order_id=delivered_order_id,
        next_sequence_no=pending["sequence_no"] if pending else None,
        all_done=all_stops_done(stops),
    )


@router.post("/routes/{route_id}/stops/{sequence_no}/fail", response_model=StopFailResponse, dependencies=[Depends(require_actor)])
def mark_stop_failed(route_id: uuid.UUID, sequence_no: int, payload: StopFailRequest, principal: Principal = Depends(require_actor)):
    """
    Водитель не смог забрать или отдать груз. Транзакция держит строку
    маршрута (`FOR UPDATE`), как и `mark_stop_done`: «выполнено» и «не
    получилось», пришедшие почти одновременно (два телефона, двойной тап),
    не разъедутся — второй увидит итог первого.

    Что происходит за один вызов:
      1. остановка помечается пройденной с причиной (`actual_departure` и
         `failure_reason`) — рейс идёт дальше;
      2. её заказ становится 'failed' с той же причиной (из 'planned' /
         'in_transit'; 'delivered' и 'cancelled' не трогаются);
      3. если это был ЗАБОР — доставка того же заказа закрывается
         автоматически с причиной 'pickup_failed' (без `actual_arrival`:
         водитель туда не ездил). Везти нечего.

    Груз, УЖЕ забранный до неудачной доставки, остаётся в кузове и
    возвращается на базу вместе с машиной — что с ним делать дальше,
    решает диспетчер (`POST /orders/{id}/requeue`). `vehicles.onboard_*`
    автоматически не меняются: это поле диспетчер ведёт вручную.
    """
    ensure_driver_access(principal, payload.driver_id)
    now = datetime.now(timezone.utc)
    with get_conn() as conn:
        route = conn.execute(
            text("SELECT status, driver_id FROM routes WHERE id = :id FOR UPDATE"),
            {"id": str(route_id)},
        ).mappings().first()
        if route is None:
            raise _err(404, "route_not_found", "Маршрут не найден")

        ownership_error = route_ownership_error(route["driver_id"], payload.driver_id)
        if ownership_error:
            raise _err(409, "not_your_route", ownership_error)

        stops = [
            dict(r)
            for r in conn.execute(
                text("""
                    SELECT sequence_no, stop_type, order_id, actual_departure, failure_reason
                    FROM route_stops WHERE route_id = :id ORDER BY sequence_no
                """),
                {"id": str(route_id)},
            ).mappings().all()
        ]

        decision = decide_stop_fail(route["status"], stops, sequence_no, payload.reason)
        if decision.verdict == VERDICT_NOT_FOUND:
            raise _err(404, decision.code, decision.message)
        if decision.verdict == VERDICT_INVALID:
            raise _err(422, decision.code, decision.message)
        if decision.verdict == VERDICT_CONFLICT:
            extra = (
                {"expected_sequence_no": decision.expected_sequence_no}
                if decision.expected_sequence_no is not None
                else {}
            )
            raise _err(409, decision.code, decision.message, **extra)

        target = next(s for s in stops if s["sequence_no"] == sequence_no)
        failed_order_id = None
        skipped_sequence_no = None
        # Время отметки — присланное телефоном и проверенное (см. mark_stop_done).
        ts, _adjusted = resolve_event_time(
            payload.occurred_at, now, not_before=max((s["actual_departure"] for s in stops if s["actual_departure"]), default=None)
        )

        if decision.verdict != VERDICT_ALREADY_DONE:
            conn.execute(
                text("""
                    UPDATE route_stops
                    SET actual_arrival = COALESCE(actual_arrival, :ts), actual_departure = :ts,
                        failure_reason = :reason
                    WHERE route_id = :id AND sequence_no = :seq
                """),
                {"id": str(route_id), "seq": sequence_no, "ts": ts, "reason": payload.reason},
            )
            target["actual_departure"] = ts
            target["failure_reason"] = payload.reason

            if target["order_id"]:
                failed = conn.execute(
                    text("""
                        UPDATE orders SET status = 'failed', failure_reason = :reason
                        WHERE id = :order_id AND status IN ('planned', 'in_transit')
                        RETURNING id
                    """),
                    {"order_id": str(target["order_id"]), "reason": payload.reason},
                ).mappings().first()
                if failed:
                    failed_order_id = failed["id"]

            skip = linked_delivery_to_skip(stops, target)
            if skip is not None:
                conn.execute(
                    text("""
                        UPDATE route_stops
                        SET actual_departure = :ts, failure_reason = :reason
                        WHERE route_id = :id AND sequence_no = :seq
                    """),
                    {"id": str(route_id), "seq": skip["sequence_no"], "ts": ts,
                     "reason": SKIPPED_DELIVERY_REASON},
                )
                skip["actual_departure"] = ts
                skip["failure_reason"] = SKIPPED_DELIVERY_REASON
                skipped_sequence_no = skip["sequence_no"]

    pending = next_pending_stop(stops)
    return StopFailResponse(
        route_id=route_id,
        sequence_no=sequence_no,
        already_done=decision.verdict == VERDICT_ALREADY_DONE,
        failed_order_id=failed_order_id,
        skipped_sequence_no=skipped_sequence_no,
        next_sequence_no=pending["sequence_no"] if pending else None,
        all_done=all_stops_done(stops),
    )
