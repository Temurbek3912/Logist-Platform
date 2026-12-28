"""
Optimization Service — Фаза 1.

Сознательное упрощение: пока это роутер внутри общего backend-приложения
(Фазы 0), а не отдельный микросервис. Разделять его в отдельный сервис
имеет смысл, когда: (а) понадобится настоящая очередь фоновых задач
(Celery/RQ) для по-настоящему долгих "thorough"-прогонов, или (б)
нагрузку на оптимизацию нужно будет масштабировать отдельно от CRUD
API. До этого момента разделение — преждевременное усложнение (см.
раздел 1.6 плана проекта).

Долгие прогоны (thorough — до нескольких минут) не блокируют остальные
запросы: FastAPI по умолчанию выполняет `def` (не `async def`)
обработчики в отдельном пуле потоков, так что один долгий OR-Tools
расчёт не останавливает обработку параллельных запросов к остальным
эндпоинтам этого же сервиса.

Геометрия маршрута для карты в этой версии НЕ запрашивается отдельно у
OSRM (это сознательно отложено — лишний HTTP-вызов на каждый перегон,
лишняя точка отказа). Для отображения на карте координат
`route_stops.location` уже достаточно (прямые линии между точками);
точные полилинии по дорогам — простое дополнение следующим шагом,
через OSRM Route API с `overview=full&geometries=geojson` — то же API,
которое уже использовалось в диагностическом /routing/eta.

РТО (Фаза 2): решателю передаются окна-подсказки для перерывов
(app/services/rto.py), но это не гарантия — после решения каждый
маршрут дополнительно и обязательно проверяется детерминированным
валидатором `validate_rto_compliance()`. Найденные нарушения не
блокируют сохранение маршрута (мы не хотим, чтобы несовершенство
эвристики "подсказки" полностью останавливало диспетчера), а
возвращаются в поле `rto_warnings` — диспетчер видит их и решает, что
делать (поменять машину/водителя, добавить остановку на отдых вручную,
и т.п.). Это осознанный компромисс между полезностью инструмента и
тем, что автоматическая генерация РТО-окон пока приближённая.

Топливо (Фаза 3): в отличие от РТО, топливо вообще не участвует в
самой VRP-оптимизации (см. обоснование в app/services/fuel.py) — после
того как маршрут построен и сохранён, отдельным простым проходом
проверяется, хватит ли топлива с текущего уровня машины, и если
где-то не хватит — туда вставляется заправка (см. `check_fuel` в
запросе, поле `fuel_stops_inserted` в ответе).

3D-упаковка (Фаза 4): тот же принцип ещё раз — VRP уже ограничил набор
заказов на машину простыми числами (суммарный вес и объём), а
отдельный проход (app/services/packing.py) проверяет, помещаются ли
эти же коробки физически, с учётом LIFO-порядка разгрузки. Порядок
загрузки/разгрузки берётся из уже построенной последовательности
остановок маршрута — переставлять сам маршрут этот шаг не может, только
предупредить (`packing_warnings`), если геометрия не сходится, хотя вес
и объём формально укладывались.

Погода (Фаза 5): тот же принцип в четвёртый раз — после того как
маршрут построен, заправлен и упакован, отдельный проход
(app/services/weather.py) запрашивает погоду по каждому перегону,
пересчитывает время в пути с поправкой на условия и сдвигает время
последующих точек. Если из-за этого нарушается окно доставки — это
`weather_warnings`, а не автоматическая переоптимизация (см.
обоснование отклонения от исходного плана в шапке app/services/weather.py).

ЧЕСТНОЕ ПРЕДУПРЕЖДЕНИЕ: код синтаксически проверен (py_compile), но не
прогонялся на реальном стеке Postgres+OSRM+ortools — в песочнице, где
он писался, нет интернета для установки зависимостей. SQL-запросы
сверены построчно со схемой db/schema.sql. Логика validate_rto_compliance,
find_first_low_fuel_stop и pack_items (в отличие от остального) реально
протестированы — см. tests/test_rto.py, tests/test_fuel.py и
tests/test_packing.py.
"""
import json
import uuid
from datetime import datetime, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from ..auth_deps import ensure_driver_access, require_actor, require_dispatcher
from ..services.auth import Principal
from ..db import get_conn, text
from ..osrm_client import get_time_distance_matrix
from ..services.crud import (
    NON_TERMINAL_ROUTE_STATUSES,
    PG_FOREIGN_KEY_VIOLATION,
    busy_vehicle_and_driver_ids,
    pg_error_code,
    replace_route_pair_error,
    route_cancel_blocker,
    route_complete_blocker,
    route_ownership_error,
)
from ..services.fuel import plan_fuel_stops_for_route
from ..services.capacity import onboard_block_depth_cm, remaining_capacity, vehicle_max_volume_l
from ..services.packing import CargoItem, pack_items
from ..services.rto import build_break_intervals_for_horizon, fetch_default_ruleset, validate_rto_compliance
from ..services.vrp import VrpInput, VrpNode, solve
from ..services.weather import adjust_route_for_weather

router = APIRouter(prefix="/routes", tags=["optimization"])


class VehicleDriverPair(BaseModel):
    vehicle_id: uuid.UUID
    driver_id: uuid.UUID


class RoutePlanRequest(BaseModel):
    order_ids: list[uuid.UUID]
    vehicle_driver_pairs: list[VehicleDriverPair]
    optimization_effort: Literal["instant", "fast", "balanced", "thorough"] = "balanced"
    # См. app/services/rto.py: True — решатель попробует сразу расставить
    # РТО-перерывы (это подсказка, не гарантия), и в любом случае готовый
    # маршрут проверяется на соответствие нормативу — нарушения (если
    # есть) вернутся в rto_warnings, а не потеряются молча.
    enforce_rto: bool = True
    # См. app/services/fuel.py: True — после построения маршрута
    # проверяем, хватит ли топлива с текущего уровня, и если по пути
    # понадобится дозаправка — вставляем её сами (не как часть общей
    # оптимизации, а отдельным простым проходом).
    check_fuel: bool = True
    # См. app/services/packing.py: True — после сохранения маршрута
    # проверяем, влезает ли груз физически в кузов (с учётом порядка
    # разгрузки), даже если по весу/объёму VRP уже всё разрешил.
    check_packing: bool = True
    # См. app/services/weather.py: True — после сохранения маршрута
    # запрашиваем погоду по каждому перегону и пересчитываем ETA;
    # нарушенные из-за этого окна доставки возвращаются в
    # weather_warnings, а не пересчитывают маршрут автоматически.
    check_weather: bool = True
    # Перестроение маршрута «на месте», АТОМАРНО: новый маршрут строится и
    # записывается в той же транзакции, в которой удаляется старый, а его
    # заказы возвращаются в 'new' (и берутся в план заново, если попали в
    # него). Если построить новый маршрут не удалось — решателя не нашёл
    # решения, ни один заказ не поместился, маршрут уже начат и т.п. — вся
    # транзакция откатывается, а прежний маршрут остаётся как был. Работает
    # только для ОДНОЙ пары машина+водитель, и эта пара должна совпадать с
    # парой заменяемого маршрута (смена машины/водителя — другая операция).
    # Заказы могут быть как 'new', так и уже входящими в заменяемый маршрут.
    replace_route_id: Optional[uuid.UUID] = None


class PlannedStop(BaseModel):
    stop_type: str
    order_id: Optional[uuid.UUID] = None
    planned_arrival: datetime


class PackedItem(BaseModel):
    order_id: uuid.UUID
    x_cm: float  # позиция по ширине кузова
    y_cm: float  # позиция по высоте кузова
    z_cm: float  # позиция по глубине; 0 = дальняя от двери стенка
    length_cm: float  # протяжённость по глубине (после возможного поворота)
    width_cm: float
    height_cm: float


class PlannedRoute(BaseModel):
    route_id: uuid.UUID
    vehicle_id: uuid.UUID
    driver_id: uuid.UUID
    # Всегда 'planned' сразу после построения (см. POST /routes/plan) — в
    # активный маршрут переходит только через RTO-событие 'drive_start'
    # (app/routers/rto.py::log_rto_event), а до водительского приложения
    # интерфейс диспетчера этот переход не инициирует сам.
    status: str = "planned"
    stops: list[PlannedStop]
    total_distance_km: float
    total_duration_min: int
    packing_utilization_pct: Optional[float] = None
    # Координаты каждой коробки в кузове (см. app/services/packing.py) —
    # то же самое, что уже сохраняется в packing_plans.layout_json, просто
    # отдаётся сразу в ответе на план, без отдельного GET-эндпоинта: ровно
    # тот же выбор, что уже сделан для packing_utilization_pct выше.
    # Пусто, если check_packing=false или упаковывать было нечего.
    packing_layout: list[PackedItem] = []
    # Глубина (см) сплошного блока «груз, уже лежащий в кузове» у дальней от
    # двери стенки — интерфейс рисует его серым перед раскладкой. При
    # чтении сохранённого маршрута считается по ТЕКУЩЕМУ грузу на борту
    # машины, а не по тому, что было в момент планирования.
    packing_preloaded_depth_cm: float = 0.0


class PackingWarning(BaseModel):
    route_id: uuid.UUID
    reason: str
    unplaced_order_ids: list[uuid.UUID]


class RtoWarning(BaseModel):
    route_id: uuid.UUID
    segment_index: int
    type: str
    value_min: int
    limit_min: int


class FuelStopInserted(BaseModel):
    route_id: uuid.UUID
    station_name: Optional[str] = None
    detour_min: Optional[int] = None
    error: Optional[str] = None


class WeatherWarning(BaseModel):
    route_id: uuid.UUID
    order_id: uuid.UUID
    delay_min: int
    new_eta: datetime
    window_end: datetime


class RoutePlanResponse(BaseModel):
    routes: list[PlannedRoute]
    dropped_order_ids: list[uuid.UUID]
    rto_warnings: list[RtoWarning] = []
    fuel_stops_inserted: list[FuelStopInserted] = []
    packing_warnings: list[PackingWarning] = []
    weather_warnings: list[WeatherWarning] = []


class RouteCancelResponse(BaseModel):
    route_id: uuid.UUID
    # Заказы, которые вернулись в очередь (status 'planned' → 'new') —
    # интерфейс по ним обновляет список, не перечитывая его целиком.
    released_order_ids: list[uuid.UUID]


class RouteCompleteRequest(BaseModel):
    # Обязательный: без него любой вызов мог бы завершить чужой маршрут.
    # Эндпоинт появился совсем недавно и вызывающих у него ещё нет
    # (приложения водителя нет), поэтому сделать поле обязательным сейчас
    # ничего не ломает.
    driver_id: uuid.UUID


class RouteCompleteResponse(BaseModel):
    route_id: uuid.UUID
    delivered_order_ids: list[uuid.UUID]


def _release_orders_and_delete_route(conn, route_id: str) -> list:
    """
    Возвращает заказы маршрута из 'planned' в 'new' и удаляет сам маршрут
    (точки, перегоны, заправки и раскладка кузова уходят каскадом). Общая
    часть отмены маршрута и его атомарного перестроения. Работает в
    транзакции вызывающего: если после неё что-то пойдёт не так и вызывающий
    код бросит исключение, откатится и это тоже. Если по маршруту уже есть
    записи РТО (внешний ключ rto_logs.route_id без каскада) — он начат,
    и это 409, а не голый 500.
    """
    released = conn.execute(
        text("""
            UPDATE orders SET status = 'new'
            WHERE status = 'planned'
              AND id IN (SELECT order_id FROM route_stops
                         WHERE route_id = :id AND order_id IS NOT NULL)
            RETURNING id
        """),
        {"id": route_id},
    ).mappings().all()
    try:
        conn.execute(text("DELETE FROM routes WHERE id = :id"), {"id": route_id})
    except IntegrityError as exc:
        if pg_error_code(exc) == PG_FOREIGN_KEY_VIOLATION:
            raise HTTPException(
                409, "По маршруту уже есть записи РТО — он начат, отменить его нельзя"
            ) from exc
        raise
    return released


def _uid(value) -> uuid.UUID:
    """Нормализует id, пришедший из БД (psycopg2 может отдать и str, и UUID)."""
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


@router.post("/plan", response_model=RoutePlanResponse, dependencies=[Depends(require_dispatcher)])
def plan_routes(payload: RoutePlanRequest):
    if not payload.order_ids:
        raise HTTPException(400, "Список order_ids пуст")
    if not payload.vehicle_driver_pairs:
        raise HTTPException(400, "Список vehicle_driver_pairs пуст")
    if payload.replace_route_id and len(payload.vehicle_driver_pairs) != 1:
        raise HTTPException(
            400, "replace_route_id работает только для одной пары машина+водитель"
        )

    with get_conn() as conn:
        # Перестроение: заменяемый маршрут должен существовать, быть ещё не
        # начатым и принадлежать ровно этой паре — иначе отказ ДО любых
        # изменений. То же самое проверяется ещё раз под блокировкой в
        # транзакции записи ниже: решатель мог работать долго, и за это
        # время водитель мог начать маршрут.
        if payload.replace_route_id:
            replace_row = conn.execute(
                text("SELECT status, vehicle_id, driver_id FROM routes WHERE id = :id"),
                {"id": str(payload.replace_route_id)},
            ).mappings().first()
            if replace_row is None:
                raise HTTPException(404, "Маршрут для перестроения не найден")
            blocker = route_cancel_blocker(replace_row["status"])
            if blocker:
                raise HTTPException(409, blocker)
            pair0 = payload.vehicle_driver_pairs[0]
            pair_error = replace_route_pair_error(
                replace_row["vehicle_id"], replace_row["driver_id"],
                pair0.vehicle_id, pair0.driver_id,
            )
            if pair_error:
                raise HTTPException(422, pair_error)

        # Заказы: 'new' — как всегда; при перестроении ещё и те 'planned',
        # что уже едут в заменяемом маршруте (иначе их нельзя было бы
        # оставить в новом составе).
        own_orders_clause = ""
        order_params = {"order_ids": [str(i) for i in payload.order_ids]}
        if payload.replace_route_id:
            own_orders_clause = """ OR (o.status = 'planned' AND o.id IN (
                SELECT order_id FROM route_stops
                WHERE route_id = :replace_route_id AND order_id IS NOT NULL))"""
            order_params["replace_route_id"] = str(payload.replace_route_id)
        orders = conn.execute(
            text("""
                SELECT o.id, o.weight_kg, o.volume_m3,
                       o.length_cm, o.width_cm, o.height_cm,
                       o.pickup_window_start, o.pickup_window_end,
                       o.delivery_window_start, o.delivery_window_end,
                       ST_Y(pa.geom::geometry) AS pickup_lat,
                       ST_X(pa.geom::geometry) AS pickup_lon,
                       ST_Y(da.geom::geometry) AS delivery_lat,
                       ST_X(da.geom::geometry) AS delivery_lon
                FROM orders o
                JOIN addresses pa ON pa.id = o.pickup_address_id
                JOIN addresses da ON da.id = o.delivery_address_id
                WHERE o.id = ANY(:order_ids::uuid[])
                  AND (o.status = 'new'""" + own_orders_clause + """)
            """),
            order_params,
        ).mappings().all()

        orders_by_id = {str(row["id"]): row for row in orders}

        found_ids = {_uid(row["id"]) for row in orders}
        missing = [str(i) for i in payload.order_ids if i not in found_ids]
        if missing:
            raise HTTPException(
                404,
                f"Заказы не найдены или уже не в статусе 'new': {missing}",
            )

        vehicle_ids = [p.vehicle_id for p in payload.vehicle_driver_pairs]
        vehicle_rows = conn.execute(
            text("""
                SELECT id, status, max_weight_kg, onboard_weight_kg, onboard_volume_m3,
                       body_length_cm, body_width_cm, body_height_cm,
                       fuel_tank_liters, fuel_consumption_l_100km, current_fuel_liters,
                       ST_Y(current_location::geometry) AS lat,
                       ST_X(current_location::geometry) AS lon
                FROM vehicles
                WHERE id = ANY(:vehicle_ids::uuid[]) AND current_location IS NOT NULL
            """),
            {"vehicle_ids": [str(i) for i in vehicle_ids]},
        ).mappings().all()

        # Водитель раньше не проверялся вовсе: несуществующий driver_id
        # долетал бы до INSERT INTO routes и падал там голым 500 от
        # нарушения внешнего ключа.
        driver_ids = [p.driver_id for p in payload.vehicle_driver_pairs]
        driver_rows = conn.execute(
            text("SELECT id, status FROM drivers WHERE id = ANY(:driver_ids::uuid[])"),
            {"driver_ids": [str(i) for i in driver_ids]},
        ).mappings().all()

        # Кто уже занят другим ещё не завершённым и не отменённым маршрутом —
        # без этой проверки один и тот же грузовик или водитель мог получить
        # сразу два актуальных плана одновременно (см. crud.py).
        busy_sql = "SELECT vehicle_id, driver_id FROM routes WHERE status = ANY(:statuses)"
        busy_params = {"statuses": list(NON_TERMINAL_ROUTE_STATUSES)}
        if payload.replace_route_id:
            # Заменяемый маршрут держит ту же машину и водителя — их ему же
            # и возвращаем, поэтому он не считается «другим текущим».
            busy_sql += " AND id <> :replace_route_id"
            busy_params["replace_route_id"] = str(payload.replace_route_id)
        busy_rows = conn.execute(text(busy_sql), busy_params).mappings().all()

        ruleset = fetch_default_ruleset(conn) if payload.enforce_rto else None

    vehicles_by_id = {_uid(row["id"]): row for row in vehicle_rows}
    missing_vehicles = [str(v) for v in vehicle_ids if v not in vehicles_by_id]
    if missing_vehicles:
        raise HTTPException(
            422,
            "У машин нет current_location (не могут участвовать в "
            f"планировании) или они не найдены: {missing_vehicles}",
        )
    not_available_vehicles = [
        str(v) for v in vehicle_ids if vehicles_by_id[v]["status"] != "available"
    ]
    if not_available_vehicles:
        raise HTTPException(
            409,
            f"Машины сейчас не свободны (в рейсе или в ремонте): {not_available_vehicles}",
        )

    drivers_by_id = {_uid(row["id"]): row for row in driver_rows}
    missing_drivers = [str(d) for d in driver_ids if d not in drivers_by_id]
    if missing_drivers:
        raise HTTPException(404, f"Водители не найдены: {missing_drivers}")
    not_available_drivers = [
        str(d) for d in driver_ids if drivers_by_id[d]["status"] != "available"
    ]
    if not_available_drivers:
        raise HTTPException(409, f"Водители сейчас не свободны: {not_available_drivers}")

    busy_vehicles, busy_drivers = busy_vehicle_and_driver_ids(
        ((_uid(r["vehicle_id"]), _uid(r["driver_id"])) for r in busy_rows),
        vehicle_ids,
        driver_ids,
    )
    if busy_vehicles or busy_drivers:
        raise HTTPException(
            409,
            "Уже заняты другим текущим маршрутом — машины: "
            f"{[str(v) for v in busy_vehicles]}, водители: {[str(d) for d in busy_drivers]}",
        )

    # --- Собираем узлы: сначала по одному на каждую машину (старт=финиш), ---
    # --- затем пара pickup/delivery на каждый заказ.                      ---
    nodes: list[VrpNode] = []
    vehicle_node_index: dict = {}
    for pair in payload.vehicle_driver_pairs:
        v = vehicles_by_id[pair.vehicle_id]
        vehicle_node_index[pair.vehicle_id] = len(nodes)
        nodes.append(VrpNode(kind="vehicle_start_end", lat=v["lat"], lon=v["lon"]))

    planning_epoch = min(row["pickup_window_start"] for row in orders)
    horizon_min = (
        max(
            int((row["delivery_window_end"] - planning_epoch).total_seconds() // 60)
            for row in orders
        )
        + 240  # запас в 4 часа сверху, чтобы не зажимать решателя впритык
    )

    def to_minutes(dt: datetime) -> int:
        return max(0, int((dt - planning_epoch).total_seconds() // 60))

    pickup_delivery_pairs = []
    for row in orders:
        pickup_idx = len(nodes)
        nodes.append(
            VrpNode(
                kind="pickup",
                lat=row["pickup_lat"],
                lon=row["pickup_lon"],
                order_id=str(row["id"]),
                demand_weight=int(row["weight_kg"]),
                demand_volume_l=int(float(row["volume_m3"]) * 1000),
                time_window=(
                    to_minutes(row["pickup_window_start"]),
                    to_minutes(row["pickup_window_end"]),
                ),
            )
        )
        delivery_idx = len(nodes)
        nodes.append(
            VrpNode(
                kind="delivery",
                lat=row["delivery_lat"],
                lon=row["delivery_lon"],
                order_id=str(row["id"]),
                demand_weight=-int(row["weight_kg"]),
                demand_volume_l=-int(float(row["volume_m3"]) * 1000),
                time_window=(
                    to_minutes(row["delivery_window_start"]),
                    to_minutes(row["delivery_window_end"]),
                ),
            )
        )
        pickup_delivery_pairs.append((pickup_idx, delivery_idx))

    coords = [(n.lat, n.lon) for n in nodes]
    time_matrix_min, distance_matrix_m = get_time_distance_matrix(coords)

    vehicle_starts = [vehicle_node_index[p.vehicle_id] for p in payload.vehicle_driver_pairs]

    break_windows_per_vehicle = None
    if ruleset is not None:
        shared_windows = build_break_intervals_for_horizon(ruleset, horizon_min)
        break_windows_per_vehicle = [shared_windows for _ in payload.vehicle_driver_pairs]

    # Остаточная ёмкость с учётом груза, УЖЕ лежащего в кузове (машина может
    # быть заполнена, например, наполовину) — см. app/services/capacity.py.
    capacities = []
    for p_ in payload.vehicle_driver_pairs:
        v_ = vehicles_by_id[p_.vehicle_id]
        cap = remaining_capacity(
            v_["max_weight_kg"], v_["onboard_weight_kg"],
            vehicle_max_volume_l(v_["body_length_cm"], v_["body_width_cm"], v_["body_height_cm"]),
            v_["onboard_volume_m3"],
        )
        if cap[0] <= 0 or cap[1] <= 0:
            raise HTTPException(
                409, f"Машина {p_.vehicle_id} полностью загружена — свободного места нет"
            )
        capacities.append(cap)

    vrp_input = VrpInput(
        nodes=nodes,
        time_matrix_min=time_matrix_min,
        distance_matrix_m=distance_matrix_m,
        vehicle_capacity_weight=[c[0] for c in capacities],
        vehicle_capacity_volume_l=[c[1] for c in capacities],
        vehicle_starts=vehicle_starts,
        vehicle_ends=vehicle_starts,  # машина возвращается туда же, откуда выехала
        pickup_delivery_pairs=pickup_delivery_pairs,
        horizon_min=horizon_min,
        optimization_effort=payload.optimization_effort,
        break_windows_per_vehicle=break_windows_per_vehicle,
    )

    solution = solve(vrp_input)
    if solution is None:
        raise HTTPException(
            409,
            "Решение не найдено даже с возможностью частично отбросить "
            "заказы — проверьте окна времени и вместимость машин.",
        )

    dropped_order_ids = {
        uuid.UUID(nodes[p_idx].order_id) for p_idx, _ in solution.dropped_order_node_pairs
    }

    result_routes: list[PlannedRoute] = []
    rto_warnings: list[RtoWarning] = []
    fuel_stops_inserted: list[FuelStopInserted] = []
    packing_warnings: list[PackingWarning] = []
    weather_warnings: list[WeatherWarning] = []

    with get_conn() as conn:
        if payload.replace_route_id:
            locked = conn.execute(
                text("SELECT status FROM routes WHERE id = :id FOR UPDATE"),
                {"id": str(payload.replace_route_id)},
            ).mappings().first()
            if locked is None:
                raise HTTPException(404, "Маршрут для перестроения не найден")
            blocker = route_cancel_blocker(locked["status"])
            if blocker:
                raise HTTPException(409, blocker)
            _release_orders_and_delete_route(conn, str(payload.replace_route_id))

        for vroute, pair in zip(solution.routes, payload.vehicle_driver_pairs):
            # Машина никуда не поехала (в маршруте только старт=финиш) — пропускаем.
            if len(vroute.stop_node_indices) <= 2 and all(
                nodes[i].kind == "vehicle_start_end" for i in vroute.stop_node_indices
            ):
                continue

            route_row = conn.execute(
                text("""
                    INSERT INTO routes (vehicle_id, driver_id, status)
                    VALUES (:vehicle_id, :driver_id, 'planned')
                    RETURNING id
                """),
                {"vehicle_id": str(pair.vehicle_id), "driver_id": str(pair.driver_id)},
            ).mappings().one()
            route_id = str(route_row["id"])

            if ruleset is not None:
                for violation in validate_rto_compliance(vroute, time_matrix_min, ruleset):
                    rto_warnings.append(
                        RtoWarning(
                            route_id=uuid.UUID(route_id),
                            segment_index=violation["segment_index"],
                            type=violation["type"],
                            value_min=violation["value_min"],
                            limit_min=violation["limit_min"],
                        )
                    )

            stops_out = []
            prev_stop_id = None
            prev_node_idx = None
            total_distance_m = 0
            delivery_sequence_by_order = {}

            for seq, (node_idx, arrival_min) in enumerate(
                zip(vroute.stop_node_indices, vroute.arrival_min)
            ):
                node = nodes[node_idx]
                stop_type = {
                    "vehicle_start_end": "depot",
                    "pickup": "pickup",
                    "delivery": "delivery",
                }[node.kind]
                planned_time = planning_epoch + timedelta(minutes=arrival_min)

                stop_row = conn.execute(
                    text("""
                        INSERT INTO route_stops
                            (route_id, order_id, stop_type, sequence_no,
                             location, planned_arrival, planned_departure)
                        VALUES
                            (:route_id, :order_id, :stop_type, :sequence_no,
                             ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
                             :planned_arrival, :planned_arrival)
                        RETURNING id
                    """),
                    {
                        "route_id": route_id,
                        "order_id": node.order_id,
                        "stop_type": stop_type,
                        "sequence_no": seq,
                        "lon": node.lon,
                        "lat": node.lat,
                        "planned_arrival": planned_time,
                    },
                ).mappings().one()
                stop_id = str(stop_row["id"])

                if prev_stop_id is not None:
                    distance_m = distance_matrix_m[prev_node_idx][node_idx]
                    duration_min = time_matrix_min[prev_node_idx][node_idx]
                    total_distance_m += distance_m
                    conn.execute(
                        text("""
                            INSERT INTO route_segments
                                (route_id, from_stop_id, to_stop_id,
                                 distance_km, base_duration_min)
                            VALUES
                                (:route_id, :from_stop_id, :to_stop_id,
                                 :distance_km, :duration_min)
                        """),
                        {
                            "route_id": route_id,
                            "from_stop_id": prev_stop_id,
                            "to_stop_id": stop_id,
                            "distance_km": round(distance_m / 1000, 2),
                            "duration_min": duration_min,
                        },
                    )

                stops_out.append(
                    PlannedStop(
                        stop_type=stop_type,
                        order_id=uuid.UUID(node.order_id) if node.order_id else None,
                        planned_arrival=planned_time,
                    )
                )
                if stop_type == "delivery" and node.order_id:
                    delivery_sequence_by_order[node.order_id] = seq
                prev_stop_id = stop_id
                prev_node_idx = node_idx

            total_duration_min = vroute.arrival_min[-1] - vroute.arrival_min[0]

            conn.execute(
                text("""
                    UPDATE routes
                    SET total_distance_km = :d, total_duration_min = :t,
                        planned_start = :ps, planned_end = :pe
                    WHERE id = :id
                """),
                {
                    "d": round(total_distance_m / 1000, 2),
                    "t": total_duration_min,
                    "ps": planning_epoch + timedelta(minutes=vroute.arrival_min[0]),
                    "pe": planning_epoch + timedelta(minutes=vroute.arrival_min[-1]),
                    "id": route_id,
                },
            )

            served_order_ids = {
                node.order_id for i in vroute.stop_node_indices if (node := nodes[i]).order_id
            }
            if served_order_ids:
                conn.execute(
                    text("UPDATE orders SET status = 'planned' WHERE id = ANY(:ids::uuid[])"),
                    {"ids": list(served_order_ids)},
                )

            total_distance_km_final = round(total_distance_m / 1000, 2)
            total_duration_min_final = total_duration_min

            if payload.check_fuel:
                vehicle_info = vehicles_by_id[pair.vehicle_id]
                fuel_results = plan_fuel_stops_for_route(
                    conn,
                    route_id,
                    current_fuel_liters=float(vehicle_info["current_fuel_liters"] or 0),
                    tank_liters=float(vehicle_info["fuel_tank_liters"]),
                    consumption_l_100km=float(vehicle_info["fuel_consumption_l_100km"]),
                )
                for fr in fuel_results:
                    fuel_stops_inserted.append(
                        FuelStopInserted(
                            route_id=uuid.UUID(route_id),
                            station_name=fr.get("station_name"),
                            detour_min=fr.get("detour_min"),
                            error=fr.get("error"),
                        )
                    )
                if fuel_results:
                    # Заправки, если вставлялись, поменяли total_distance/duration
                    # прямо в БД (см. insert_refuel_stop_after) — подтягиваем
                    # актуальные значения для ответа. Список stops в ответе при
                    # этом остаётся "как построено VRP", без вставленных
                    # заправок — актуальную полную последовательность точек
                    # показывает GET-эндпоинт маршрута (следующая фаза UI).
                    updated_route = conn.execute(
                        text("SELECT total_distance_km, total_duration_min FROM routes WHERE id = :id"),
                        {"id": route_id},
                    ).mappings().one()
                    total_distance_km_final = float(updated_route["total_distance_km"])
                    total_duration_min_final = int(updated_route["total_duration_min"])

            packing_utilization = None
            packing_layout = []
            if payload.check_packing and delivery_sequence_by_order:
                cargo_items = [
                    CargoItem(
                        order_id=oid,
                        length_cm=float(orders_by_id[oid]["length_cm"]),
                        width_cm=float(orders_by_id[oid]["width_cm"]),
                        height_cm=float(orders_by_id[oid]["height_cm"]),
                        weight_kg=float(orders_by_id[oid]["weight_kg"]),
                        delivery_sequence=delivery_sequence_by_order[oid],
                    )
                    for oid in served_order_ids
                    if oid in delivery_sequence_by_order
                ]
                vehicle_info = vehicles_by_id[pair.vehicle_id]
                packing_result = pack_items(
                    cargo_items,
                    truck_length_cm=float(vehicle_info["body_length_cm"]),
                    truck_width_cm=float(vehicle_info["body_width_cm"]),
                    truck_height_cm=float(vehicle_info["body_height_cm"]),
                    max_weight_kg=float(vehicle_info["max_weight_kg"]),
                    preloaded_weight_kg=float(vehicle_info["onboard_weight_kg"]),
                    preloaded_depth_cm=onboard_block_depth_cm(
                        float(vehicle_info["onboard_volume_m3"]),
                        float(vehicle_info["body_width_cm"]), float(vehicle_info["body_height_cm"]),
                    ),
                )
                packing_utilization = packing_result.utilization_pct
                packing_layout = [
                    PackedItem(
                        order_id=uuid.UUID(p.order_id), x_cm=p.x_cm, y_cm=p.y_cm, z_cm=p.z_cm,
                        length_cm=p.length_cm, width_cm=p.width_cm, height_cm=p.height_cm,
                    )
                    for p in packing_result.placed_items
                ]

                layout_json = json.dumps([
                    {
                        "order_id": p.order_id, "x_cm": p.x_cm, "y_cm": p.y_cm, "z_cm": p.z_cm,
                        "length_cm": p.length_cm, "width_cm": p.width_cm, "height_cm": p.height_cm,
                    }
                    for p in packing_result.placed_items
                ])
                conn.execute(
                    text("""
                        INSERT INTO packing_plans
                            (route_id, vehicle_id, is_feasible, utilization_pct, layout_json)
                        VALUES (:route_id, :vehicle_id, :is_feasible, :utilization_pct, :layout_json)
                    """),
                    {
                        "route_id": route_id,
                        "vehicle_id": str(pair.vehicle_id),
                        "is_feasible": packing_result.is_feasible,
                        "utilization_pct": packing_result.utilization_pct,
                        "layout_json": layout_json,
                    },
                )

                if not packing_result.is_feasible:
                    packing_warnings.append(
                        PackingWarning(
                            route_id=uuid.UUID(route_id),
                            reason=packing_result.reason,
                            unplaced_order_ids=[uuid.UUID(oid) for oid in packing_result.unplaced_order_ids],
                        )
                    )

            if payload.check_weather:
                weather_results = adjust_route_for_weather(conn, route_id)
                for wr in weather_results:
                    weather_warnings.append(
                        WeatherWarning(
                            route_id=uuid.UUID(route_id),
                            order_id=uuid.UUID(wr["order_id"]),
                            delay_min=wr["delay_min"],
                            new_eta=wr["new_eta"],
                            window_end=wr["window_end"],
                        )
                    )
                # Погода могла сдвинуть total_duration_min/planned_end в
                # БД (см. adjust_route_for_weather) даже без единого
                # weather_warning (задержка есть, но ни одно окно не
                # нарушено) — подтягиваем актуальное значение для ответа,
                # тем же приёмом, что и после вставки заправок выше.
                updated_route = conn.execute(
                    text("SELECT total_distance_km, total_duration_min FROM routes WHERE id = :id"),
                    {"id": route_id},
                ).mappings().one()
                total_distance_km_final = float(updated_route["total_distance_km"])
                total_duration_min_final = int(updated_route["total_duration_min"])

            result_routes.append(
                PlannedRoute(
                    route_id=uuid.UUID(route_id),
                    vehicle_id=pair.vehicle_id,
                    driver_id=pair.driver_id,
                    status="planned",
                    stops=stops_out,
                    total_distance_km=total_distance_km_final,
                    total_duration_min=total_duration_min_final,
                    packing_utilization_pct=packing_utilization,
                    packing_layout=packing_layout,
                    packing_preloaded_depth_cm=onboard_block_depth_cm(
                        float(vehicles_by_id[pair.vehicle_id]["onboard_volume_m3"]),
                        float(vehicles_by_id[pair.vehicle_id]["body_width_cm"]),
                        float(vehicles_by_id[pair.vehicle_id]["body_height_cm"]),
                    ),
                )
            )

        if payload.replace_route_id and not result_routes:
            # Ни один заказ не поместился — новый маршрут не создан. Без
            # этого мы бы удалили прежний и не дали ничего взамен; исключение
            # откатывает всю транзакцию, включая уже выполненное удаление.
            raise HTTPException(
                409,
                "Не удалось построить маршрут для выбранных заказов (ни один не "
                "поместился) — прежний маршрут не тронут",
            )

    return RoutePlanResponse(
        routes=result_routes,
        dropped_order_ids=list(dropped_order_ids),
        rto_warnings=rto_warnings,
        fuel_stops_inserted=fuel_stops_inserted,
        packing_warnings=packing_warnings,
        weather_warnings=weather_warnings,
    )


def _load_planned_route(conn, route_id: str) -> Optional[PlannedRoute]:
    """
    Собирает PlannedRoute из сохранённых строк БД (routes + route_stops +
    packing_plans) — одна и та же форма и для GET /routes/{id}, и для
    списка GET /routes. None, если маршрута нет.
    """
    route = conn.execute(
        text("""
            SELECT r.id, r.vehicle_id, r.driver_id, r.status,
                   r.total_distance_km, r.total_duration_min,
                   v.body_width_cm, v.body_height_cm, v.onboard_volume_m3
            FROM routes r JOIN vehicles v ON v.id = r.vehicle_id
            WHERE r.id = :route_id
        """),
        {"route_id": route_id},
    ).mappings().first()
    if route is None:
        return None

    stop_rows = conn.execute(
        text("""
            SELECT stop_type, order_id, planned_arrival
            FROM route_stops WHERE route_id = :route_id
            ORDER BY sequence_no
        """),
        {"route_id": route_id},
    ).mappings().all()

    packing_row = conn.execute(
        text("""
            SELECT utilization_pct, layout_json
            FROM packing_plans WHERE route_id = :route_id
            ORDER BY computed_at DESC LIMIT 1
        """),
        {"route_id": route_id},
    ).mappings().first()

    packing_layout = []
    packing_utilization = None
    if packing_row is not None:
        packing_utilization = (
            float(packing_row["utilization_pct"]) if packing_row["utilization_pct"] is not None else None
        )
        for item in (packing_row["layout_json"] or []):
            packing_layout.append(PackedItem(**item))

    return PlannedRoute(
        route_id=uuid.UUID(str(route["id"])),
        vehicle_id=uuid.UUID(str(route["vehicle_id"])),
        driver_id=uuid.UUID(str(route["driver_id"])),
        status=route["status"],
        stops=[
            PlannedStop(
                stop_type=s["stop_type"],
                order_id=uuid.UUID(str(s["order_id"])) if s["order_id"] else None,
                planned_arrival=s["planned_arrival"],
            )
            for s in stop_rows
        ],
        total_distance_km=float(route["total_distance_km"] or 0),
        total_duration_min=int(route["total_duration_min"] or 0),
        packing_utilization_pct=packing_utilization,
        packing_layout=packing_layout,
        packing_preloaded_depth_cm=onboard_block_depth_cm(
            float(route["onboard_volume_m3"]), float(route["body_width_cm"]), float(route["body_height_cm"]),
        ),
    )


@router.get("", response_model=list[PlannedRoute], dependencies=[Depends(require_dispatcher)])
def list_routes(status: Literal["draft", "planned", "active", "completed", "cancelled"] = "planned"):
    """
    Сохранённые маршруты в заданном статусе (по умолчанию — построенные, но
    ещё не начатые), от новых к старым, в той же форме, что и элементы
    `routes` в ответе POST /routes/plan. Нужен, чтобы после перезагрузки
    страницы диспетчер снова видел построенные маршруты и мог отменить их:
    раньше маршрут можно было увидеть один раз — сразу после плана.
    """
    with get_conn() as conn:
        ids = [
            str(r["id"])
            for r in conn.execute(
                text("SELECT id FROM routes WHERE status = :status ORDER BY created_at DESC"),
                {"status": status},
            ).mappings().all()
        ]
        return [r for r in (_load_planned_route(conn, i) for i in ids) if r is not None]


@router.get("/{route_id}", response_model=PlannedRoute, dependencies=[Depends(require_dispatcher)])
def get_route(route_id: str):
    """
    Отдаёт уже сохранённый маршрут заново — той же формы, что и один
    элемент `routes` в ответе POST /routes/plan. Нужен, чтобы интерфейс
    мог обновить показанный маршрут после действия, которое меняет его
    на backend, но не возвращает маршрут целиком (см. POST
    /routes/{route_id}/emergency-refuel в app/routers/fuel.py — оттуда
    приходит только новая точка и объезд в минутах, без всего маршрута).
    """
    with get_conn() as conn:
        route = _load_planned_route(conn, route_id)
    if route is None:
        raise HTTPException(404, "Маршрут не найден")
    return route


@router.delete("/{route_id}", response_model=RouteCancelResponse, dependencies=[Depends(require_dispatcher)])
def cancel_route(route_id: uuid.UUID):
    """
    Отмена построенного, но не начатого маршрута. Маршрут удаляется целиком
    (точки, перегоны, заправки и раскладка кузова уходят каскадом), а его
    заказы возвращаются в очередь ('planned' → 'new') — их можно снова
    планировать, менять или удалять. Это же единственный способ изменить
    заказ, уже вошедший в маршрут: отменить маршрут, поправить заказ,
    построить заново.

    Историю отменённых планов не храним: маршрут, по которому не ездили,
    ценности как история не имеет, а «отменённая» строка в routes
    навсегда заблокировала бы удаление машины, водителя и заказов
    (внешние ключи без каскада). Отменить можно только маршрут в статусе
    'draft'/'planned' (см. app/services/crud.py::route_cancel_blocker) —
    в 'active' маршрут переводит RTO-событие 'drive_start'
    (app/routers/rto.py::log_rto_event), то есть отмена блокируется, как
    только водитель реально выехал. Проверка на внешний ключ от rto_logs
    ниже — не основная защита, а подстраховка на случай, если по какой-то
    причине статус не обновился, а запись о вождении уже есть.
    """
    try:
        with get_conn() as conn:
            row = conn.execute(
                text("SELECT status FROM routes WHERE id = :id FOR UPDATE"),
                {"id": str(route_id)},
            ).mappings().first()
            if row is None:
                raise HTTPException(404, "Маршрут не найден")
            blocker = route_cancel_blocker(row["status"])
            if blocker:
                raise HTTPException(409, blocker)

            released = _release_orders_and_delete_route(conn, str(route_id))
    except IntegrityError as exc:
        if pg_error_code(exc) == PG_FOREIGN_KEY_VIOLATION:
            raise HTTPException(
                409, "По маршруту уже есть записи РТО — он начат, отменить его нельзя"
            ) from exc
        raise

    return RouteCancelResponse(
        route_id=route_id,
        released_order_ids=[_uid(r["id"]) for r in released],
    )


@router.post("/{route_id}/complete", response_model=RouteCompleteResponse, dependencies=[Depends(require_actor)])
def complete_route(route_id: uuid.UUID, payload: RouteCompleteRequest, principal: Principal = Depends(require_actor)):
    """
    Завершение маршрута — доступно только из статуса 'active' (см.
    app/services/crud.py::route_complete_blocker): ещё не начатый нечего
    завершать, уже завершённый/отменённый нельзя завершить повторно. Как
    и переход в 'active' (app/routers/rto.py::log_rto_event, drive_start),
    у этого действия нет своей кнопки в интерфейсе диспетчера — вызывать
    его будет будущее приложение водителя, когда доставит последний заказ.

    Пооста́новочное отслеживание есть отдельно: водитель отмечает каждую
    остановку через `POST /routes/{id}/stops/{n}/done`
    (app/routers/driver_app.py), и заказ становится 'delivered' в момент
    отметки его доставки. Здесь же — «страховочный» перевод: всё, что к
    завершению рейса ещё не стало 'delivered' (водитель не отмечал
    остановки поштучно — например, завершает рейс сразу), переводится
    разом. Сам `complete` НЕ требует, чтобы все остановки были отмечены:
    приложение водителя показывает кнопку «Завершить рейс» только когда
    они пройдены, но сервер не навязывает это — диспетчер/интеграция
    должны иметь возможность закрыть рейс, даже если водитель не
    отмечал остановки (сломался телефон, нет связи).

    Тело запроса — `{"driver_id": ...}`: завершить маршрут может только
    водитель, которому он назначен (409 иначе), как и `drive_start`.

    Переводит заказы маршрута в 'delivered' из 'planned' ИЛИ 'in_transit' —
    к этому моменту они обычно уже 'in_transit' (см. drive_start), но
    'planned' тоже принимается на случай, если маршрут завершают сразу,
    минуя явный drive_start. Освобождает машину и водителя (status → 'available', но только если
    они всё ещё 'on_route' — не перебивает 'maintenance'/'resting' и
    подобное, если кто-то поменял статус вручную, пока маршрут был в
    пути) и переводит заказы маршрута из 'planned' в 'delivered'.
    """
    ensure_driver_access(principal, payload.driver_id)
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT status, vehicle_id, driver_id FROM routes WHERE id = :id FOR UPDATE"),
            {"id": str(route_id)},
        ).mappings().first()
        if row is None:
            raise HTTPException(404, "Маршрут не найден")
        ownership_error = route_ownership_error(row["driver_id"], payload.driver_id)
        if ownership_error:
            raise HTTPException(409, ownership_error)
        blocker = route_complete_blocker(row["status"])
        if blocker:
            raise HTTPException(409, blocker)

        delivered = conn.execute(
            text("""
                UPDATE orders SET status = 'delivered'
                WHERE status IN ('planned', 'in_transit')
                  AND id IN (SELECT order_id FROM route_stops
                             WHERE route_id = :id AND order_id IS NOT NULL)
                RETURNING id
            """),
            {"id": str(route_id)},
        ).mappings().all()

        conn.execute(text("UPDATE routes SET status = 'completed' WHERE id = :id"), {"id": str(route_id)})
        conn.execute(
            text("UPDATE vehicles SET status = 'available' WHERE id = :id AND status = 'on_route'"),
            {"id": str(row["vehicle_id"])},
        )
        conn.execute(
            text("UPDATE drivers SET status = 'available' WHERE id = :id AND status = 'on_route'"),
            {"id": str(row["driver_id"])},
        )

    return RouteCompleteResponse(
        route_id=route_id,
        delivered_order_ids=[_uid(r["id"]) for r in delivered],
    )
