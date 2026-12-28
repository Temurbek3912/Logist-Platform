"""
Отчёты диспетчеру — «план против факта» по рейсу и разбор РТО.

Роутер намеренно тонкий: достаёт строки из БД и отдаёт их чистым функциям app/services/reports.py, где вся
логика (и её объяснение: что в данных есть, а чего нет, чем отчёт строже счётчика водителя) — там же и
проверена тестами без БД. Здесь только SQL.

ЧЕСТНО ПРО ПРОВЕРКУ: сами SQL-запросы в среде разработки не запускались (нет Postgres). Проверено только, что
каждая колонка, на которую они ссылаются, есть в db/schema.sql (tests/test_reports.py), — это ловит опечатки в
именах, но не ошибки в семантике запроса. При первом запуске стоит открыть один завершённый рейс.

Только диспетчеру: в отчёте есть имена водителей и адреса.
"""
import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth_deps import require_dispatcher
from ..db import get_conn, text
from ..services.reports import build_route_report, summarize_for_list
from ..services.rto import fetch_default_ruleset

router = APIRouter(prefix="/reports", tags=["reports"])

MAX_LIST = 200


class ReportStop(BaseModel):
    sequence_no: int
    stop_type: str
    order_id: Optional[uuid.UUID] = None
    address: Optional[str] = None
    planned_arrival: Optional[datetime] = None
    marked_at: Optional[datetime] = None
    deviation_min: Optional[int] = None
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None
    verdict: str
    failure_reason: Optional[str] = None


class ReportSummary(BaseModel):
    service_stops: int
    marked: int
    in_window: int
    before_window: int
    after_window: int
    failed: int
    skipped: int
    overdue: int
    pending: int
    not_done: int
    on_time_pct: Optional[int] = None
    avg_deviation_min: Optional[int] = None
    max_deviation_min: Optional[int] = None


class ReportSchedule(BaseModel):
    planned_start: Optional[datetime] = None
    planned_end: Optional[datetime] = None
    started_at: Optional[datetime] = None
    last_mark_at: Optional[datetime] = None
    finish_deviation_min: Optional[int] = None
    planned_duration_min: Optional[int] = None
    actual_duration_min: Optional[int] = None


class RtoViolation(BaseModel):
    type: str
    started_at: datetime
    ended_at: datetime
    peak_min: float
    limit_min: int
    exceeded_by_min: float
    ongoing: bool


class RtoFinding(BaseModel):
    type: str
    started_at: datetime
    duration_min: float
    required_min: int


class RtoLimits(BaseModel):
    max_continuous_driving_min: int
    min_short_break_min: int
    max_daily_driving_min: int
    min_daily_rest_min: int


class ReportRto(BaseModel):
    available: bool
    driving_min: Optional[float] = None
    violations: list[RtoViolation]
    findings: list[RtoFinding]
    limits: RtoLimits


class RouteReport(BaseModel):
    route_id: uuid.UUID
    status: str
    plate_number: Optional[str] = None
    driver_name: Optional[str] = None
    generated_at: datetime
    schedule: ReportSchedule
    summary: ReportSummary
    stops: list[ReportStop]
    rto: ReportRto


class RouteReportRow(BaseModel):
    route_id: uuid.UUID
    status: str
    plate_number: Optional[str] = None
    driver_name: Optional[str] = None
    service_stops: int
    marked: int
    after_window: int
    failed: int
    on_time_pct: Optional[int] = None
    last_mark_at: Optional[datetime] = None


# Рейс + номер машины + имя водителя. Общий кусок для списка и для одного отчёта.
_ROUTE_SELECT = """
    SELECT r.id, r.status, r.driver_id, r.total_duration_min, r.total_distance_km,
           v.plate_number, u.full_name AS driver_name
    FROM routes r
    JOIN vehicles v ON v.id = r.vehicle_id
    JOIN drivers d ON d.id = r.driver_id
    JOIN users u ON u.id = d.user_id
"""

# Остановки с окном ЗАКАЗА для своего вида остановки (у забора — окно забора, у доставки — окно доставки)
# и адресом: так сервис не знает про устройство таблиц orders/addresses.
_STOPS_SELECT = """
    SELECT s.route_id, s.sequence_no, s.stop_type, s.order_id,
           s.planned_arrival, s.actual_departure, s.failure_reason,
           CASE s.stop_type WHEN 'pickup' THEN o.pickup_window_start
                            WHEN 'delivery' THEN o.delivery_window_start END AS window_start,
           CASE s.stop_type WHEN 'pickup' THEN o.pickup_window_end
                            WHEN 'delivery' THEN o.delivery_window_end END AS window_end,
           CASE s.stop_type WHEN 'pickup' THEN pa.raw_text
                            WHEN 'delivery' THEN da.raw_text END AS address
    FROM route_stops s
    LEFT JOIN orders o ON o.id = s.order_id
    LEFT JOIN addresses pa ON pa.id = o.pickup_address_id
    LEFT JOIN addresses da ON da.id = o.delivery_address_id
"""


def _route_dict(row) -> dict:
    return {
        "route_id": row["id"],
        "status": row["status"],
        "plate_number": row["plate_number"],
        "driver_name": row["driver_name"],
        "total_duration_min": int(row["total_duration_min"]) if row["total_duration_min"] is not None else None,
        "total_distance_km": float(row["total_distance_km"]) if row["total_distance_km"] is not None else None,
    }


@router.get("/routes", response_model=list[RouteReportRow], dependencies=[Depends(require_dispatcher)])
def list_route_reports(status: Literal["active", "completed", "all"] = "all", limit: int = 50):
    """
    Рейсы, по которым есть что разбирать (идущие и завершённые), от новых к старым, с короткой сводкой по
    остановкам. РТО в списке нет: это лишний запрос по каждому рейсу — он в отчёте по одному рейсу.
    """
    limit = max(1, min(int(limit), MAX_LIST))
    statuses = ["active", "completed"] if status == "all" else [status]
    now = datetime.now(timezone.utc)
    with get_conn() as conn:
        routes = conn.execute(
            text(_ROUTE_SELECT + " WHERE r.status::text = ANY(:statuses) ORDER BY r.created_at DESC LIMIT :limit"),
            {"statuses": statuses, "limit": limit},
        ).mappings().all()
        if not routes:
            return []
        stop_rows = conn.execute(
            text(_STOPS_SELECT + " WHERE s.route_id = ANY(:ids::uuid[]) ORDER BY s.route_id, s.sequence_no"),
            {"ids": [str(r["id"]) for r in routes]},
        ).mappings().all()

    by_route: dict = {}
    for s in stop_rows:
        by_route.setdefault(str(s["route_id"]), []).append(dict(s))
    return [summarize_for_list(_route_dict(r), by_route.get(str(r["id"]), []), now) for r in routes]


@router.get("/routes/{route_id}", response_model=RouteReport, dependencies=[Depends(require_dispatcher)])
def get_route_report(route_id: str):
    """Отчёт по одному рейсу: остановки (план против факта и окна заказов) и РТО (строго, по журналу событий)."""
    now = datetime.now(timezone.utc)
    with get_conn() as conn:
        route = conn.execute(text(_ROUTE_SELECT + " WHERE r.id = :route_id"), {"route_id": route_id}).mappings().first()
        if route is None:
            raise HTTPException(404, "Маршрут не найден")
        stops = [
            dict(s) for s in conn.execute(
                text(_STOPS_SELECT + " WHERE s.route_id = :route_id ORDER BY s.sequence_no"),
                {"route_id": route_id},
            ).mappings().all()
        ]
        route_events = [
            dict(e) for e in conn.execute(
                text("SELECT event_type, event_time FROM rto_logs WHERE route_id = :route_id ORDER BY event_time"),
                {"route_id": route_id},
            ).mappings().all()
        ]
        ruleset = fetch_default_ruleset(conn)

        def fetch_driver_events(since, until):
            return [
                dict(e) for e in conn.execute(
                    text("""
                        SELECT event_type, event_time FROM rto_logs
                        WHERE driver_id = :driver_id AND event_time >= :since AND event_time <= :until
                        ORDER BY event_time
                    """),
                    {"driver_id": str(route["driver_id"]), "since": since, "until": until},
                ).mappings().all()
            ]

        return build_route_report(_route_dict(route), stops, route_events, fetch_driver_events, ruleset, now)
