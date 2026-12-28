"""Pydantic-схемы запросов/ответов API."""
import uuid
from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


# --- Vehicles ---

class VehicleCreate(BaseModel):
    plate_number: str
    model: Optional[str] = None
    body_length_cm: int
    body_width_cm: int
    body_height_cm: int
    max_weight_kg: float
    fuel_tank_liters: float
    fuel_consumption_l_100km: float
    # Груз, уже лежащий в кузове к моменту планирования (кузов может быть
    # заполнен, например, наполовину) — см. app/services/capacity.py.
    # «Не больше вместимости» проверяет роутер (422).
    onboard_weight_kg: float = Field(default=0, ge=0)
    onboard_volume_m3: float = Field(default=0, ge=0)
    # Текущее местоположение машины — понадобится в Фазе 1 (VRP не
    # придумывает "депо" сам, а стартует каждую машину с её текущей
    # позиции). Можно не указывать при создании и выставить позже через
    # PATCH /vehicles/{id}/location.
    current_lat: Optional[float] = None
    current_lon: Optional[float] = None


class VehicleOut(BaseModel):
    id: uuid.UUID
    plate_number: str
    model: Optional[str] = None
    body_length_cm: int
    body_width_cm: int
    body_height_cm: int
    max_weight_kg: float
    fuel_tank_liters: float
    fuel_consumption_l_100km: float
    # Нужен интерфейсу диспетчера для шкалы «Топливо» — раньше не отдавался,
    # из-за чего шкала на реальном backend показывала NaN%.
    current_fuel_liters: Optional[float] = None
    onboard_weight_kg: float = 0
    onboard_volume_m3: float = 0
    status: str


class VehicleUpdate(BaseModel):
    """PATCH /vehicles/{id} — все поля необязательные, меняются только присланные."""
    plate_number: Optional[str] = None
    model: Optional[str] = None
    body_length_cm: Optional[int] = Field(default=None, gt=0)
    body_width_cm: Optional[int] = Field(default=None, gt=0)
    body_height_cm: Optional[int] = Field(default=None, gt=0)
    max_weight_kg: Optional[float] = Field(default=None, gt=0)
    fuel_tank_liters: Optional[float] = Field(default=None, gt=0)
    fuel_consumption_l_100km: Optional[float] = Field(default=None, gt=0)
    onboard_weight_kg: Optional[float] = Field(default=None, ge=0)
    onboard_volume_m3: Optional[float] = Field(default=None, ge=0)
    # 'on_route' система выставляет сама — руками можно только вывести
    # машину в ремонт и вернуть обратно.
    status: Optional[Literal["available", "maintenance"]] = None


class VehicleLocationUpdate(BaseModel):
    lat: float
    lon: float


# --- Drivers (создаём вместе с users для простоты MVP — см. routers/drivers.py) ---

class DriverCreate(BaseModel):
    full_name: str
    phone: Optional[str] = None
    license_number: str
    license_expiry: Optional[str] = None  # формат YYYY-MM-DD


class DriverOut(BaseModel):
    id: uuid.UUID
    full_name: str
    phone: Optional[str] = None
    license_number: str
    license_expiry: Optional[date] = None
    status: str
    # Когда выдан текущий код доступа (None — кода нет). Сам код и его хеш в
    # списки не попадают никогда: код показывается один раз, при выдаче.
    access_code_issued_at: Optional[datetime] = None


class DriverAccessCodeOut(BaseModel):
    driver_id: uuid.UUID
    code: str  # показывается ОДИН раз; в базе хранится только хеш
    issued_at: datetime


class DriverUpdate(BaseModel):
    """PATCH /drivers/{id} — меняются только присланные поля."""
    full_name: Optional[str] = None
    phone: Optional[str] = None
    license_number: Optional[str] = None
    license_expiry: Optional[str] = None  # YYYY-MM-DD или null, чтобы очистить


# --- Orders ---

class OrderCreate(BaseModel):
    client_name: Optional[str] = None
    client_phone: Optional[str] = None
    pickup_address_text: str
    delivery_address_text: str
    weight_kg: float = Field(gt=0)
    volume_m3: float = Field(gt=0)
    length_cm: int
    width_cm: int
    height_cm: int
    cargo_value: Optional[float] = None
    is_fragile: bool = False
    is_stackable: bool = True
    pickup_window_start: datetime
    pickup_window_end: datetime
    delivery_window_start: datetime
    delivery_window_end: datetime


class OrderTrackingOut(BaseModel):
    """
    Публичный вид заказа для GET /orders/{id}/track — сознательно меньше
    полей, чем OrderOut: без client_phone/cargo_value и любых внутренних
    деталей (машина, водитель). Доступ не по логину, а по владению самим
    id — см. app/routers/orders.py::track_order и «Известные упрощения»
    в HANDOFF.md.
    """
    id: uuid.UUID
    status: str
    pickup_address: str
    delivery_address: str
    weight_kg: float
    volume_m3: float
    pickup_window_start: datetime
    pickup_window_end: datetime
    delivery_window_start: datetime
    delivery_window_end: datetime
    # Ожидаемое время доставки — planned_arrival остановки «доставка» в
    # ближайшем незавершённом маршруте, если заказ в него входит. None,
    # пока заказ не запланирован (status='new') или маршрут уже завершён/
    # отменён (в последнем случае заказ должен был вернуться в 'new' —
    # None здесь просто отражает то же самое ещё раз).
    estimated_delivery: Optional[datetime] = None


class OrderUpdate(BaseModel):
    """PATCH /orders/{id} — все поля необязательные, меняются только присланные."""
    client_name: Optional[str] = None
    client_phone: Optional[str] = None
    pickup_address_text: Optional[str] = None
    delivery_address_text: Optional[str] = None
    weight_kg: Optional[float] = Field(default=None, gt=0)
    volume_m3: Optional[float] = Field(default=None, gt=0)
    length_cm: Optional[int] = Field(default=None, gt=0)
    width_cm: Optional[int] = Field(default=None, gt=0)
    height_cm: Optional[int] = Field(default=None, gt=0)
    cargo_value: Optional[float] = None
    is_fragile: Optional[bool] = None
    is_stackable: Optional[bool] = None
    pickup_window_start: Optional[datetime] = None
    pickup_window_end: Optional[datetime] = None
    delivery_window_start: Optional[datetime] = None
    delivery_window_end: Optional[datetime] = None


class OrderOut(BaseModel):
    id: uuid.UUID
    status: str
    pickup_address: str
    delivery_address: str
    weight_kg: float
    volume_m3: float
    # Полная карточка — нужна форме редактирования, чтобы не делать
    # отдельный GET /orders/{id}. Необязательные, чтобы старые клиенты
    # не ломались.
    client_name: Optional[str] = None
    client_phone: Optional[str] = None
    length_cm: Optional[int] = None
    width_cm: Optional[int] = None
    height_cm: Optional[int] = None
    cargo_value: Optional[float] = None
    is_fragile: Optional[bool] = None
    is_stackable: Optional[bool] = None
    pickup_window_start: datetime
    pickup_window_end: datetime
    delivery_window_start: datetime
    delivery_window_end: datetime
    # Причина статуса 'failed' (код, см. app/services/stops.py::FAIL_REASONS);
    # у остальных статусов None. Только диспетчеру — публичное отслеживание
    # (OrderTrackingOut) её не показывает, а OrderCreate не принимает: статус
    # и причина выставляются системой, не клиентом.
    failure_reason: Optional[str] = None


# --- Учётные записи диспетчеров и журнал действий (только администратор) ---

class AccountOut(BaseModel):
    id: uuid.UUID
    login: str
    full_name: str
    is_admin: bool
    is_active: bool
    created_at: datetime


class AccountCreate(BaseModel):
    login: str = Field(max_length=64)
    full_name: str = Field(max_length=200)
    password: str = Field(max_length=256)
    is_admin: bool = False


class AccountUpdate(BaseModel):
    """PATCH /dispatchers/{id} — меняются только присланные поля."""
    full_name: Optional[str] = Field(default=None, max_length=200)
    is_active: Optional[bool] = None
    is_admin: Optional[bool] = None


class PasswordReset(BaseModel):
    new_password: str = Field(max_length=256)


class AuditEntryOut(BaseModel):
    id: int
    at: datetime
    action: str
    target_type: Optional[str] = None
    target_id: Optional[str] = None
    detail: Optional[dict] = None
    actor_login: Optional[str] = None
    actor_name: Optional[str] = None
