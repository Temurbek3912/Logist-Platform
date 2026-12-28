import logging
import os
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.exc import IntegrityError

from ..auth_deps import client_key, optional_principal, require_dispatcher
from ..db import get_conn, text
from ..geocoding import GeocodingError, GeocodingUnavailable, geocode_address
from ..schemas import OrderCreate, OrderOut, OrderTrackingOut, OrderUpdate
from ..services.auth import ROLE_DISPATCHER, Principal
from ..services.crud import (
    PG_FOREIGN_KEY_VIOLATION,
    EmptyUpdateError,
    build_update_set,
    pg_error_code,
    order_requeue_blocker,
    validate_order_windows,
)
from ..services.order_intake import (
    IntakeGuard,
    OrderProblem,
    Rejection,
    load_intake_config,
    prepare_new_order,
    prepare_order_changes,
)

_log = logging.getLogger("logist.intake")

router = APIRouter(prefix="/orders", tags=["orders"])

# Общий SELECT для списка и для ответа после PATCH — одна и та же форма
# OrderOut в обоих местах (включая полную карточку для формы редактирования).
_ORDER_SELECT = """
    SELECT o.id, o.status, o.weight_kg, o.volume_m3,
           o.client_name, o.client_phone,
           o.length_cm, o.width_cm, o.height_cm,
           o.cargo_value, o.is_fragile, o.is_stackable,
           o.pickup_window_start, o.pickup_window_end,
           o.delivery_window_start, o.delivery_window_end,
           o.failure_reason,
           pa.raw_text AS pickup_address, da.raw_text AS delivery_address
    FROM orders o
    JOIN addresses pa ON pa.id = o.pickup_address_id
    JOIN addresses da ON da.id = o.delivery_address_id
"""

# Колонки orders, которые разрешено менять через PATCH (адреса — отдельно,
# через геокодирование; status — только системой/планировщиком).
_PATCHABLE = {
    "client_name", "client_phone", "weight_kg", "volume_m3",
    "length_cm", "width_cm", "height_cm", "cargo_value",
    "is_fragile", "is_stackable",
    "pickup_window_start", "pickup_window_end",
    "delivery_window_start", "delivery_window_end",
    "pickup_address_id", "delivery_address_id",
}
_NULLABLE = {"client_name", "client_phone", "cargo_value"}
_WINDOW_FIELDS = (
    "pickup_window_start", "pickup_window_end",
    "delivery_window_start", "delivery_window_end",
)


@lru_cache(maxsize=1)
def intake_guard() -> IntakeGuard:
    """
    Лимиты анонимных заявок. Читаются и проверяются один раз; main.py вызывает это при
    импорте — неверное значение PUBLIC_ORDERS_* останавливает запуск с понятным текстом
    (как и настройки входа), а не молча подменяется умолчанием.
    """
    return IntakeGuard(load_intake_config(os.environ))


def _geocode_or_http(raw_text: str, field: str) -> dict:
    """Геокодирование с переводом сбоев в HTTP: «не найден» — 422 (ввод), «сервис недоступен» — 503."""
    try:
        return geocode_address(raw_text)
    except GeocodingError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "address_not_found", "field": field, "message": str(exc)},
        ) from exc
    except GeocodingUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "geocoder_unavailable",
                    "message": "Сервис поиска адресов временно недоступен — повторите позже",
                    "retry_after_s": 30},
            headers={"Retry-After": "30"},
        ) from exc


def _insert_geocoded_address(conn, raw_text: str, geo: dict) -> str:
    row = conn.execute(
        text("""
            INSERT INTO addresses (raw_text, geom)
            VALUES (:raw_text,
                    ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography)
            RETURNING id
        """),
        {"raw_text": raw_text, "lon": geo["lon"], "lat": geo["lat"]},
    ).mappings().one()
    return row["id"]


def _insert_address(conn, raw_text: str, field: str) -> str:
    """Для PATCH (только диспетчер): геокодирование внутри уже открытой транзакции."""
    return _insert_geocoded_address(conn, raw_text, _geocode_or_http(raw_text, field))


def _drop_orphan_addresses(conn, address_ids: list) -> None:
    """Удаляет адреса, на которые больше не ссылается ни один заказ."""
    ids = [str(i) for i in address_ids if i]
    if not ids:
        return
    conn.execute(
        text("""
            DELETE FROM addresses a
            WHERE a.id = ANY(:ids::uuid[])
              AND NOT EXISTS (
                  SELECT 1 FROM orders o
                  WHERE o.pickup_address_id = a.id OR o.delivery_address_id = a.id
              )
        """),
        {"ids": ids},
    )


def _problem_to_http(exc: OrderProblem) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"code": "invalid_order", "field": exc.field, "reason": exc.reason, "message": exc.message},
    )


def _raise_rejection(rejection: Rejection, ip: str) -> None:
    # Пер-IP отказы не пишем в журнал по одному: во время атаки это сам был бы поток записей.
    # Общий потолок и занятость — редкие и важные события, их видно.
    if rejection.code in ("intake_limited", "intake_busy"):
        _log.warning("intake rejected: code=%s ip=%s retry_after=%ss", rejection.code, ip, rejection.retry_after_s)
    raise HTTPException(
        status_code=rejection.status,
        detail={"code": rejection.code, "message": rejection.message, "retry_after_s": rejection.retry_after_s},
        headers={"Retry-After": str(rejection.retry_after_s)},
    )


@router.post("", response_model=OrderOut)
def create_order(
    payload: OrderCreate,
    request: Request,
    principal: Optional[Principal] = Depends(optional_principal),
):
    """
    Новая заявка. ПУБЛИЧНЫЙ путь (форма клиентского приложения), он же — путь диспетчера;
    диспетчер (верный токен) под лимиты анонимных заявок не попадает, проверка полей
    одинакова для всех. Порядок важен (см. app/services/order_intake.py — зачем):
    сначала дешёвое, потом дорогое, и ни одного обращения к геокодеру, пока заявка не
    признана годной и не получила место:
      1. потолок на любые попытки с этого IP;
      2. проверка и нормализация полей → 422 `invalid_order`;
      3. квоты и место в очереди на геокодирование → 429/503;
      4. геокодирование БЕЗ открытой транзакции БД;
      5. одна короткая транзакция: два адреса и заказ.
    """
    public = principal is None or principal.role != ROLE_DISPATCHER
    guard = intake_guard()
    ip = client_key(request)

    if public:
        rejection = guard.check_attempt(ip)
        if rejection:
            _raise_rejection(rejection, ip)

    try:
        order = prepare_new_order(payload.model_dump(), datetime.now(timezone.utc), public=public)
    except OrderProblem as exc:
        raise _problem_to_http(exc) from exc
    pickup_text = order.pop("pickup_address_text")
    delivery_text = order.pop("delivery_address_text")
    # Автор — только у заявки диспетчера (по подтверждённой учётной записи); у заявки с формы клиента его нет.
    order["created_by"] = None if public else principal.user_id

    if public:
        rejection = guard.begin_geocoding(ip)
        if rejection:
            _raise_rejection(rejection, ip)
    try:
        pickup_geo = _geocode_or_http(pickup_text, "pickup_address_text")
        delivery_geo = (
            pickup_geo if delivery_text == pickup_text
            else _geocode_or_http(delivery_text, "delivery_address_text")
        )
    finally:
        if public:
            guard.end_geocoding()

    try:
        with get_conn() as conn:
            order["pickup_address_id"] = _insert_geocoded_address(conn, pickup_text, pickup_geo)
            order["delivery_address_id"] = _insert_geocoded_address(conn, delivery_text, delivery_geo)

            row = conn.execute(
                text("""
                    INSERT INTO orders
                        (client_name, client_phone, pickup_address_id,
                         delivery_address_id, weight_kg, volume_m3, length_cm,
                         width_cm, height_cm, cargo_value, is_fragile,
                         is_stackable, pickup_window_start, pickup_window_end,
                         delivery_window_start, delivery_window_end, created_by)
                    VALUES
                        (:client_name, :client_phone, :pickup_address_id,
                         :delivery_address_id, :weight_kg, :volume_m3, :length_cm,
                         :width_cm, :height_cm, :cargo_value, :is_fragile,
                         :is_stackable, :pickup_window_start, :pickup_window_end,
                         :delivery_window_start, :delivery_window_end, :created_by)
                    RETURNING id, status, weight_kg, volume_m3,
                              client_name, client_phone,
                              length_cm, width_cm, height_cm,
                              cargo_value, is_fragile, is_stackable,
                              pickup_window_start, pickup_window_end,
                              delivery_window_start, delivery_window_end
                """),
                order,
            ).mappings().one()
    except IntegrityError as exc:
        # Страховка: проверка полей выше должна пропускать только то, что принимает база, но
        # лучше понятный 422, чем голый 500, если схема и проверка когда-нибудь разойдутся.
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_order", "field": None, "reason": "database",
                    "message": "Значения не прошли проверку базы данных"},
        ) from exc

    return {
        **dict(row),
        "pickup_address": pickup_text,
        "delivery_address": delivery_text,
    }


@router.get("/{order_id}/track", response_model=OrderTrackingOut)
def track_order(order_id: uuid.UUID):
    """
    Публичное отслеживание — для клиентского приложения
    (frontend-client/), без какой-либо аутентификации. Единственная
    защита — сам `order_id`: это случайный UUID, который клиент получает
    один раз при оформлении заказа (см. POST /orders) и должен сохранить
    сам, как номер посылки. У этого эндпоинта осознанно нет списка «все
    мои заказы» — только просмотр ОДНОГО, если знаешь его id, поэтому
    нельзя перебором узнать чужие. Настоящей аутентификации в проекте нет
    вообще (см. «Известные упрощения» в HANDOFF.md) — это тот же уровень
    защиты, что и у остального API, просто применённый к тому, что и так
    не выдаёт данных других клиентов без знания конкретного id.
    """
    with get_conn() as conn:
        row = conn.execute(
            text(_ORDER_SELECT + " WHERE o.id = :id"), {"id": str(order_id)}
        ).mappings().first()
        if row is None:
            raise HTTPException(404, "Заказ не найден")

        eta_row = conn.execute(
            text("""
                SELECT rs.planned_arrival
                FROM route_stops rs
                JOIN routes r ON r.id = rs.route_id
                WHERE rs.order_id = :id AND rs.stop_type = 'delivery'
                  AND r.status IN ('planned', 'active')
                ORDER BY r.created_at DESC
                LIMIT 1
            """),
            {"id": str(order_id)},
        ).mappings().first()

    return {
        "id": row["id"],
        "status": row["status"],
        "pickup_address": row["pickup_address"],
        "delivery_address": row["delivery_address"],
        "weight_kg": row["weight_kg"],
        "volume_m3": row["volume_m3"],
        "pickup_window_start": row["pickup_window_start"],
        "pickup_window_end": row["pickup_window_end"],
        "delivery_window_start": row["delivery_window_start"],
        "delivery_window_end": row["delivery_window_end"],
        # ETA — только пока заказ ещё предстоит доставить. Для недоставленного
        # ('failed') и уже доставленного заказа остановка «доставка» в
        # активном маршруте всё ещё существует, и без этой проверки клиент
        # видел бы «ожидаемая доставка …» у посылки, которой уже не будет.
        "estimated_delivery": (
            eta_row["planned_arrival"]
            if eta_row and row["status"] in ("planned", "in_transit")
            else None
        ),
    }


@router.get("", response_model=list[OrderOut], dependencies=[Depends(require_dispatcher)])
def list_orders(status: str | None = None):
    query = _ORDER_SELECT
    params: dict = {}
    if status:
        query += " WHERE o.status = :status"
        params["status"] = status
    query += " ORDER BY o.created_at DESC"

    with get_conn() as conn:
        rows = conn.execute(text(query), params).mappings().all()
    return [dict(r) for r in rows]


@router.patch("/{order_id}", response_model=OrderOut, dependencies=[Depends(require_dispatcher)])
def update_order(order_id: uuid.UUID, payload: OrderUpdate):
    """
    Редактирование заказа. Разрешено только пока статус 'new': заказ,
    уже вошедший в маршрут ('planned' и дальше), заложен в расписание,
    упаковку и ETA — молча менять его вес или окна значило бы получить
    маршрут, который больше не соответствует заказу. Чтобы изменить такой
    заказ, его нужно вывести из маршрута (отмены маршрута пока нет —
    см. «Известные упрощения» в README).

    Адрес геокодируется заново ТОЛЬКО если текст реально изменился —
    публичный Nominatim ограничен ~1 запросом/сек, а повторное
    геокодирование того же текста могло бы ещё и сдвинуть точку.
    """
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "Нет полей для изменения")
    # Те же границы и тот же формат ошибки, что у создания, — ДО обращения к БД и геокодеру.
    try:
        changes = prepare_order_changes(changes, datetime.now(timezone.utc))
    except OrderProblem as exc:
        raise _problem_to_http(exc) from exc

    try:
        with get_conn() as conn:
            current = conn.execute(
                text(_ORDER_SELECT + " WHERE o.id = :id FOR UPDATE OF o"),
                {"id": str(order_id)},
            ).mappings().first()
            if current is None:
                raise HTTPException(404, "Заказ не найден")
            if current["status"] != "new":
                raise HTTPException(
                    409,
                    "Заказ уже вошёл в маршрут — редактировать можно только новые заказы",
                )

            old_addr = conn.execute(
                text("SELECT pickup_address_id, delivery_address_id FROM orders WHERE id = :id"),
                {"id": str(order_id)},
            ).mappings().one()
            replaced_addresses = []

            for text_key, id_key, cur_key in (
                ("pickup_address_text", "pickup_address_id", "pickup_address"),
                ("delivery_address_text", "delivery_address_id", "delivery_address"),
            ):
                if text_key not in changes:
                    continue
                new_text = changes.pop(text_key)
                if new_text is None or not new_text.strip():
                    raise HTTPException(422, "Адрес не может быть пустым")
                if new_text != current[cur_key]:
                    changes[id_key] = _insert_address(conn, new_text, text_key)
                    replaced_addresses.append(old_addr[id_key])

            merged_windows = {
                f: changes.get(f, current[f]) for f in _WINDOW_FIELDS
            }
            window_error = validate_order_windows(
                merged_windows["pickup_window_start"],
                merged_windows["pickup_window_end"],
                merged_windows["delivery_window_start"],
                merged_windows["delivery_window_end"],
            )
            if window_error:
                raise HTTPException(422, window_error)

            if changes:
                try:
                    set_sql, params = build_update_set(changes, _PATCHABLE, _NULLABLE)
                except (ValueError, EmptyUpdateError) as exc:
                    raise HTTPException(422, str(exc)) from exc
                params["id"] = str(order_id)
                conn.execute(text(f"UPDATE orders SET {set_sql} WHERE id = :id"), params)

            _drop_orphan_addresses(conn, replaced_addresses)

            row = conn.execute(
                text(_ORDER_SELECT + " WHERE o.id = :id"), {"id": str(order_id)}
            ).mappings().one()
    except IntegrityError as exc:
        # Страховка на случай, если проверка выше что-то пропустила
        # (например, CHECK по весу/объёму) — лучше 422, чем голый 500.
        raise HTTPException(422, "Значения не прошли проверку базы данных") from exc

    return dict(row)


@router.post("/{order_id}/requeue", response_model=OrderOut, dependencies=[Depends(require_dispatcher)])
def requeue_order(order_id: uuid.UUID):
    """
    Вернуть недоставленный заказ в очередь: 'failed' → 'new', причина
    очищается. Дальше заказ ведёт себя как любой новый — его можно
    поправить (PATCH: окна, адрес, телефон) и построить новый маршрут.

    Решение «пробовать ли снова» принимает диспетчер, поэтому автоматически
    это не делается: клиент, отказавшийся принять груз, и клиента, которого
    просто не было дома, ждут разные разговоры. Правило — в
    app/services/crud.py::order_requeue_blocker (409 иначе).
    """
    with get_conn() as conn:
        current = conn.execute(
            text("SELECT status FROM orders WHERE id = :id FOR UPDATE"),
            {"id": str(order_id)},
        ).mappings().first()
        if current is None:
            raise HTTPException(404, "Заказ не найден")
        blocker = order_requeue_blocker(current["status"])
        if blocker:
            raise HTTPException(409, blocker)
        conn.execute(
            text("UPDATE orders SET status = 'new', failure_reason = NULL WHERE id = :id"),
            {"id": str(order_id)},
        )
        row = conn.execute(
            text(_ORDER_SELECT + " WHERE o.id = :id"), {"id": str(order_id)}
        ).mappings().one()
    return dict(row)


@router.delete("/{order_id}", status_code=204, dependencies=[Depends(require_dispatcher)])
def delete_order(order_id: uuid.UUID):
    """
    Удаление заказа. Только для статуса 'new' и только если заказ не
    входит ни в один маршрут: иначе в истории маршрутов остались бы точки
    без заказа. Уже спланированный заказ удалять нельзя — для него нужна
    отмена (статус 'cancelled'), которой пока нет.
    """
    try:
        with get_conn() as conn:
            row = conn.execute(
                text("""
                    SELECT status, pickup_address_id, delivery_address_id
                    FROM orders WHERE id = :id FOR UPDATE
                """),
                {"id": str(order_id)},
            ).mappings().first()
            if row is None:
                raise HTTPException(404, "Заказ не найден")
            if row["status"] != "new":
                raise HTTPException(
                    409, "Заказ уже вошёл в маршрут — удалять можно только новые заказы"
                )
            conn.execute(text("DELETE FROM orders WHERE id = :id"), {"id": str(order_id)})
            _drop_orphan_addresses(
                conn, [row["pickup_address_id"], row["delivery_address_id"]]
            )
    except IntegrityError as exc:
        if pg_error_code(exc) == PG_FOREIGN_KEY_VIOLATION:
            raise HTTPException(409, "Заказ входит в маршрут — удалить нельзя") from exc
        raise
    return Response(status_code=204)
