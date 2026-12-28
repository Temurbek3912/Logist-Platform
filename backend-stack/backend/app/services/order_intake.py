"""
Приём заявок через POST /orders — проверка полей и защита от спама. Чистая логика
(без FastAPI/Postgres/httpx): тонкая обвязка — app/routers/orders.py::create_order,
тесты — tests/test_order_intake.py.

ЗАЧЕМ. POST /orders — единственный «пишущий» путь, открытый без входа (форма
«отправить посылку» клиентского приложения). До этого он был устроен так, что один
скрипт мог положить всю систему, и для этого не требовалось ничего взламывать:
  * каждая заявка — два обращения к внешнему геокодеру (Nominatim, ≈1 запрос в
    секунду, и он банит за злоупотребление) и столько же секунд работы потока;
  * геокодирование шло ВНУТРИ открытой транзакции БД: поток и соединение с базой
    были заняты всё это время, то есть несколько десятков одновременных заявок
    исчерпывали и потоки, и пул соединений — вставал весь API, включая водителей;
  * у полей не было ни предельной длины, ни разумных границ: текст в мегабайты,
    вес в «бесконечность», NaN в стоимости, размер за пределами int32, вес 0.004
    (Postgres округлит до 0.00 и нарушит CHECK) — всё это доходило до базы и
    возвращалось голым 500, уже ПОСЛЕ двух платных обращений к геокодеру;
  * окна времени проверялись только базой (CHECK), а не заранее — снова 500.

ЧТО ДЕЛАЕТ ЭТОТ МОДУЛЬ.
  1. `prepare_new_order` — проверка и нормализация полей ДО любых дорогих действий.
     Диапазоны выбраны так, чтобы всё, что они пропускают, помещалось в колонки
     `db/schema.sql` (NUMERIC(10,2), NUMERIC(10,3), NUMERIC(14,2), INTEGER) и
     проходило CHECK-и. Нарушение — `OrderProblem` (в роутере → 422).
  2. `IntakeGuard` — ограничение «анонимных» заявок: по IP (за 10 минут и за сутки),
     по всей системе (за час и за сутки), число одновременных геокодирований,
     отдельный дешёвый лимит на ЛЮБЫЕ попытки (в том числе негодные). Диспетчер со
     своим токеном под эти лимиты не попадает (решает роутер).

ОГОВОРКИ (сознательные; их же — в README):
  * счётчики живут в памяти ОДНОГО процесса и обнуляются при перезапуске. При
    нескольких воркерах uvicorn пределы растут кратно их числу; общий счётчик
    потребовал бы Redis или таблицы в БД — отдельный шаг;
  * ключ — IP, который видит приложение. За обратным прокси это адрес прокси (лимит
    «по IP» превратится в общий), пока uvicorn не запущен с `--proxy-headers` и
    доверенным `--forwarded-allow-ips`;
  * это ограничитель скорости, а не опознание человека: распределённый спам с
    тысяч адресов он удерживает только общим потолком (`global_hour`/`global_day`),
    то есть ценой того, что при атаке отказ получат и настоящие клиенты. От такого
    спама защищает только проверка «человек ли это» (CAPTCHA) — она требует
    внешнего провайдера и ключей, это решение владельца;
  * число отслеживаемых IP ограничено (`max_keys`): поток запросов с огромного
    числа адресов вытесняет старые записи, а не раздувает память.
"""
import math
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable, Deque, Dict, Mapping, Optional
from collections import deque

from .crud import validate_order_windows

# ------------------------------------------------------------ границы полей

MIN_ADDRESS_LEN = 3
MAX_ADDRESS_LEN = 300
MAX_NAME_LEN = 120
MIN_PHONE_DIGITS = 5
MAX_PHONE_LEN = 32

# (минимум, максимум) включительно. Минимумы — наименьшее значение, которое Postgres
# не округлит до нуля в своей колонке (weight_kg — NUMERIC(10,2), volume_m3 —
# NUMERIC(10,3)); максимумы — с запасом над самым большим реальным грузом и всегда
# заметно меньше предела колонки.
WEIGHT_KG_RANGE = (0.01, 100_000.0)
VOLUME_M3_RANGE = (0.001, 1_000.0)
DIMENSION_CM_RANGE = (1, 2_000)
CARGO_VALUE_RANGE = (0.0, 100_000_000_000.0)

# Все четыре момента времени — не дальше этого от «сейчас» (в обе стороны): отсекает
# год 1 и год 9999, но не мешает диспетчеру внести заказ задним числом.
MAX_TIME_SKEW = timedelta(days=3650)
# Только для анонимной заявки: окно забора не должно кончаться давно (часы на
# телефоне могут врать, поэтому с запасом) и доставка не должна начинаться через годы.
PUBLIC_MAX_PAST = timedelta(hours=1)
PUBLIC_MAX_FUTURE = timedelta(days=365)

_PHONE_RE = re.compile(r"[0-9+()\-\s.]+")
# Управляющие символы, кроме обычных пробельных (их мы схлопываем в пробел).
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


# Подписи полей в сообщениях — те же слова, что стоят в форме заказа диспетчерской (newOrder.* в её словаре), чтобы
# «Поле «weight_kg» не больше 100000» не показывалось человеку с именами из кода.
FIELD_LABELS = {
    "pickup_address_text": "Адрес забора",
    "delivery_address_text": "Адрес доставки",
    "client_name": "Имя клиента",
    "client_phone": "Телефон клиента",
    "weight_kg": "Вес, кг",
    "volume_m3": "Объём, м³",
    "length_cm": "Длина, см",
    "width_cm": "Ширина, см",
    "height_cm": "Высота, см",
    "cargo_value": "Стоимость груза",
    "pickup_window_start": "Забор — начало окна",
    "pickup_window_end": "Забор — конец окна",
    "delivery_window_start": "Доставка — начало окна",
    "delivery_window_end": "Доставка — конец окна",
}


def _label(field: str) -> str:
    return FIELD_LABELS.get(field, field)


class OrderProblem(Exception):
    """
    Заявка не прошла проверку. `field` — имя поля запроса (для окон — "windows"),
    `reason` — машинный код причины (клиентское приложение переводит по нему и по
    полю), `message` — текст по-русски для диспетчера и журналов.
    """

    def __init__(self, field: str, reason: str, message: str):
        super().__init__(f"{field}: {reason}: {message}")
        self.field = field
        self.reason = reason
        self.message = message


def normalize_text(value: str) -> str:
    """Любые пробельные подряд (в том числе переводы строки и табуляция) → один пробел."""
    return " ".join(value.split())


def _text(data: Mapping, field: str, *, required: bool, max_len: int, min_len: int = 1) -> Optional[str]:
    raw = data.get(field)
    if raw is None:
        if required:
            raise OrderProblem(field, "required", f"Поле «{_label(field)}» обязательно")
        return None
    if not isinstance(raw, str):
        raise OrderProblem(field, "bad_type", f"Поле «{_label(field)}» должно быть текстом")
    if _CONTROL_RE.search(raw):
        raise OrderProblem(field, "bad_chars", f"В поле «{_label(field)}» недопустимые управляющие символы")
    clean = normalize_text(raw)
    if not clean:
        if required:
            raise OrderProblem(field, "required", f"Поле «{_label(field)}» не может быть пустым")
        return None
    if len(clean) < min_len:
        raise OrderProblem(field, "too_short", f"Поле «{_label(field)}» слишком короткое")
    if len(clean) > max_len:
        raise OrderProblem(field, "too_long", f"Поле «{_label(field)}» длиннее {max_len} символов")
    return clean


def _phone(data: Mapping) -> Optional[str]:
    value = _text(data, "client_phone", required=False, max_len=MAX_PHONE_LEN)
    if value is None:
        return None
    digits = sum(ch.isdigit() for ch in value)
    if not _PHONE_RE.fullmatch(value) or digits < MIN_PHONE_DIGITS:
        raise OrderProblem("client_phone", "bad_phone", "Телефон: только цифры, +, -, скобки и пробелы (не меньше 5 цифр)")
    return value


def _number(data: Mapping, field: str, lo: float, hi: float, *, required: bool = True) -> Optional[float]:
    raw = data.get(field)
    if raw is None:
        if required:
            raise OrderProblem(field, "required", f"Поле «{_label(field)}» обязательно")
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float, Decimal)):
        raise OrderProblem(field, "not_number", f"Поле «{_label(field)}» должно быть числом")
    value = float(raw)
    if not math.isfinite(value):
        raise OrderProblem(field, "not_number", f"Поле «{_label(field)}» должно быть конечным числом")
    if value < lo:
        raise OrderProblem(field, "too_small", f"Поле «{_label(field)}» не меньше {lo:g}")
    if value > hi:
        raise OrderProblem(field, "too_large", f"Поле «{_label(field)}» не больше {hi:g}")
    return value


def _dimension(data: Mapping, field: str) -> int:
    lo, hi = DIMENSION_CM_RANGE
    value = _number(data, field, lo, hi)
    if value != int(value):
        raise OrderProblem(field, "not_integer", f"Поле «{_label(field)}» — целое число сантиметров")
    return int(value)


def _aware(dt: datetime) -> datetime:
    # Как и в crud.validate_order_windows: время без пояса — UTC.
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


_WINDOW_FIELDS = ("pickup_window_start", "pickup_window_end", "delivery_window_start", "delivery_window_end")


def _windows(data: Mapping, now: datetime, public: bool) -> Dict[str, datetime]:
    out: Dict[str, datetime] = {}
    for field in _WINDOW_FIELDS:
        raw = data.get(field)
        if raw is None:
            raise OrderProblem(field, "required", f"Поле «{_label(field)}» обязательно")
        if not isinstance(raw, datetime):
            raise OrderProblem(field, "bad_type", f"Поле «{_label(field)}» должно быть датой и временем")
        out[field] = _aware(raw)
    now = _aware(now)
    for field, value in out.items():
        if abs(value - now) > MAX_TIME_SKEW:
            raise OrderProblem("windows", "out_of_range", f"Поле «{_label(field)}»: дата слишком далеко от сегодняшней")
    order_error = validate_order_windows(*(out[f] for f in _WINDOW_FIELDS))
    if order_error:
        raise OrderProblem("windows", "inconsistent", order_error)
    if public:
        if out["pickup_window_end"] < now - PUBLIC_MAX_PAST:
            raise OrderProblem("windows", "in_past", "Окно забора уже закончилось — проверьте дату и время")
        if out["delivery_window_start"] > now + PUBLIC_MAX_FUTURE:
            raise OrderProblem("windows", "too_far", "Окно доставки начинается слишком нескоро")
    return out


def prepare_new_order(data: Mapping, now: datetime, *, public: bool) -> Dict[str, object]:
    """
    Проверяет и нормализует заявку; возвращает словарь с теми же ключами, что и
    OrderCreate (адреса — текстом, окна — с часовым поясом, пустые необязательные
    поля — None). Первое найденное нарушение — `OrderProblem`.

    `public=True` — заявка анонимная (форма клиента): добавляются границы по
    времени (окно забора не давно в прошлом, доставка не через годы). Диспетчеру
    они не нужны: структурные проверки (длины, диапазоны, согласованность окон)
    одинаковы для всех, потому что их требует сама база.
    """
    out: Dict[str, object] = {}
    out["pickup_address_text"] = _text(data, "pickup_address_text", required=True,
                                       max_len=MAX_ADDRESS_LEN, min_len=MIN_ADDRESS_LEN)
    out["delivery_address_text"] = _text(data, "delivery_address_text", required=True,
                                         max_len=MAX_ADDRESS_LEN, min_len=MIN_ADDRESS_LEN)
    out["client_name"] = _text(data, "client_name", required=False, max_len=MAX_NAME_LEN)
    out["client_phone"] = _phone(data)
    out["weight_kg"] = _number(data, "weight_kg", *WEIGHT_KG_RANGE)
    out["volume_m3"] = _number(data, "volume_m3", *VOLUME_M3_RANGE)
    out["length_cm"] = _dimension(data, "length_cm")
    out["width_cm"] = _dimension(data, "width_cm")
    out["height_cm"] = _dimension(data, "height_cm")
    out["cargo_value"] = _number(data, "cargo_value", *CARGO_VALUE_RANGE, required=False)
    out["is_fragile"] = bool(data.get("is_fragile", False))
    out["is_stackable"] = bool(data.get("is_stackable", True))
    out.update(_windows(data, now, public))
    return out


_PATCH_NUMBERS = {
    "weight_kg": WEIGHT_KG_RANGE,
    "volume_m3": VOLUME_M3_RANGE,
}
_PATCH_NULLABLE = {"client_name", "client_phone", "cargo_value"}


def prepare_order_changes(changes: Mapping, now: datetime) -> Dict[str, object]:
    """
    Проверка и нормализация PATCH /orders/{id} (только диспетчер): проверяются ТОЛЬКО присланные поля, и теми же
    границами, что у новой заявки, — иначе правка обходила бы всё, что защищает создание (текст в мегабайты,
    NaN, значение за пределами колонки: последнее Postgres отвергает как DataError, а не IntegrityError, то есть
    голым 500). Ключи, которых не прислали, в результате не появляются; неизвестные ключи проходят без изменений
    (их отвергнет `crud.build_update_set`). `None` допустим только у client_name/client_phone/cargo_value («очистить»);
    у остальных — `required`. Согласованность окон с ТЕКУЩИМИ значениями заказа проверяет роутер (нужна строка из БД).
    """
    out: Dict[str, object] = dict(changes)
    now = _aware(now)
    for field, value in changes.items():
        if field in ("pickup_address_text", "delivery_address_text"):
            out[field] = _text(changes, field, required=True, max_len=MAX_ADDRESS_LEN, min_len=MIN_ADDRESS_LEN)
        elif field == "client_name":
            out[field] = _text(changes, field, required=False, max_len=MAX_NAME_LEN)
        elif field == "client_phone":
            out[field] = _phone(changes)
        elif field in _PATCH_NUMBERS:
            out[field] = _number(changes, field, *_PATCH_NUMBERS[field])
        elif field in ("length_cm", "width_cm", "height_cm"):
            if value is None:
                raise OrderProblem(field, "required", f"Поле «{_label(field)}» не может быть пустым")
            out[field] = _dimension(changes, field)
        elif field == "cargo_value":
            out[field] = _number(changes, field, *CARGO_VALUE_RANGE, required=False)
        elif field in ("is_fragile", "is_stackable"):
            if value is None:
                raise OrderProblem(field, "required", f"Поле «{_label(field)}» не может быть пустым")
            out[field] = bool(value)
        elif field in _WINDOW_FIELDS:
            if value is None:
                raise OrderProblem(field, "required", f"Поле «{_label(field)}» не может быть пустым")
            if not isinstance(value, datetime):
                raise OrderProblem(field, "bad_type", f"Поле «{_label(field)}» должно быть датой и временем")
            value = _aware(value)
            if abs(value - now) > MAX_TIME_SKEW:
                raise OrderProblem("windows", "out_of_range", f"Поле «{_label(field)}»: дата слишком далеко от сегодняшней")
            out[field] = value
    return out


# ------------------------------------------------------------ ограничение скорости

class IntakeConfigError(Exception):
    """Настройки лимитов неверны — приложение не должно запускаться."""


@dataclass(frozen=True)
class IntakeConfig:
    per_ip_10min: int = 5      # заявок с одного IP за 10 минут
    per_ip_day: int = 30       # заявок с одного IP за сутки
    global_hour: int = 60      # заявок со ВСЕХ анонимных адресов за час
    global_day: int = 400      # … и за сутки
    # Не настраиваются через окружение — смысла менять их отдельно нет:
    attempts_per_ip_10min: int = 30   # любых POST /orders с IP за 10 минут, и негодных тоже
    max_inflight: int = 2             # одновременных геокодирований на всю систему


_ENV_FIELDS = (
    ("PUBLIC_ORDERS_PER_IP_10MIN", "per_ip_10min"),
    ("PUBLIC_ORDERS_PER_IP_DAY", "per_ip_day"),
    ("PUBLIC_ORDERS_GLOBAL_HOUR", "global_hour"),
    ("PUBLIC_ORDERS_GLOBAL_DAY", "global_day"),
)
_MAX_LIMIT = 1_000_000


def load_intake_config(env: Mapping[str, str]) -> IntakeConfig:
    """
    Значения по умолчанию, переопределяемые переменными окружения. Режима «лимитов
    нет» намеренно не бывает (как и «защита выключена» у входа): минимум — 1.
    Неверное значение — ошибка запуска с понятным текстом, а не молчаливая подмена.
    """
    values = {}
    problems = []
    for name, attr in _ENV_FIELDS:
        raw = (env.get(name) or "").strip()
        if not raw:
            continue
        try:
            value = int(raw)
        except ValueError:
            problems.append(f"{name} должно быть целым числом, получено {raw!r}")
            continue
        if not 1 <= value <= _MAX_LIMIT:
            problems.append(f"{name} должно быть от 1 до {_MAX_LIMIT}, получено {value}")
            continue
        values[attr] = value
    if problems:
        raise IntakeConfigError("; ".join(problems))
    return IntakeConfig(**values)


@dataclass(frozen=True)
class Rejection:
    """Отказ принять заявку: HTTP-статус, машинный код, текст по-русски, сколько секунд ждать."""
    status: int
    code: str
    message: str
    retry_after_s: int


class _Log:
    """Скользящее окно: не более `limit` событий за `window_s` секунд."""

    __slots__ = ("limit", "window_s", "events")

    def __init__(self, limit: int, window_s: int):
        self.limit = limit
        self.window_s = window_s
        self.events: Deque[float] = deque()

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_s
        while self.events and self.events[0] <= cutoff:
            self.events.popleft()

    def retry_after(self, now: float) -> int:
        """0 — можно; иначе сколько секунд до освобождения места (не меньше 1)."""
        self._prune(now)
        if len(self.events) < self.limit:
            return 0
        return max(1, math.ceil(self.events[0] + self.window_s - now))

    def add(self, now: float) -> None:
        self.events.append(now)

    def idle(self, now: float) -> bool:
        self._prune(now)
        return not self.events


class IntakeGuard:
    """
    Решает, принимать ли анонимную заявку. Все методы потокобезопасны (FastAPI
    выполняет обычные эндпоинты в пуле потоков): проверка и учёт — под одним замком,
    поэтому отказ не «съедает» часть квот, а два запроса не пролезают в одно место.

    Порядок вызова в роутере:
      1. `check_attempt(ip)` — сразу, до разбора содержимого: дешёвый потолок на
         ЛЮБЫЕ попытки (в том числе негодные — они стоят нам разбора и журнала);
      2. `prepare_new_order(...)` — проверка полей (негодная заявка квоту не тратит);
      3. `begin_geocoding(ip)` — квоты и место в очереди на геокодирование;
         если вернул None — обязательно `end_geocoding()` в `finally`;
      4. вставка в БД — уже БЕЗ занятого места (оно держится только на время
         обращений к внешнему геокодеру).
    """

    def __init__(self, cfg: IntakeConfig = IntakeConfig(), clock: Callable[[], float] = time.monotonic,
                 max_keys: int = 10_000):
        if max_keys < 1:
            raise ValueError("max_keys должно быть положительным")
        self.cfg = cfg
        self._clock = clock
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._attempts: Dict[str, _Log] = {}
        self._per_ip: Dict[str, Dict[str, _Log]] = {}
        self._global_hour = _Log(cfg.global_hour, 3600)
        self._global_day = _Log(cfg.global_day, 86400)
        self._inflight = 0

    # ---- служебное
    def _evict_if_full(self, table: Dict, now: float) -> None:
        if len(table) < self._max_keys:
            return
        for key in list(table):
            value = table[key]
            logs = value.values() if isinstance(value, dict) else (value,)
            if all(log.idle(now) for log in logs):
                del table[key]
        while len(table) >= self._max_keys:  # всё ещё занято «живыми» — вытесняем самых старых
            del table[next(iter(table))]

    # ---- 1. любые попытки
    def check_attempt(self, ip: str) -> Optional[Rejection]:
        with self._lock:
            now = self._clock()
            log = self._attempts.get(ip)
            if log is None:
                self._evict_if_full(self._attempts, now)
                log = self._attempts[ip] = _Log(self.cfg.attempts_per_ip_10min, 600)
            wait = log.retry_after(now)
            if wait:
                return Rejection(429, "too_many_requests", "Слишком много запросов — подождите немного", wait)
            log.add(now)
            return None

    # ---- 3. геокодирование
    def begin_geocoding(self, ip: str) -> Optional[Rejection]:
        with self._lock:
            now = self._clock()
            if self._inflight >= self.cfg.max_inflight:
                return Rejection(503, "intake_busy", "Сервер сейчас занят заявками — повторите через несколько секунд", 5)
            logs = self._per_ip.get(ip)
            if logs is None:
                self._evict_if_full(self._per_ip, now)
                logs = self._per_ip[ip] = {
                    "short": _Log(self.cfg.per_ip_10min, 600),
                    "day": _Log(self.cfg.per_ip_day, 86400),
                }
            wait = max(logs["short"].retry_after(now), logs["day"].retry_after(now))
            if wait:
                return Rejection(429, "rate_limited", "С вашего адреса отправлено слишком много заявок — повторите позже", wait)
            wait = max(self._global_hour.retry_after(now), self._global_day.retry_after(now))
            if wait:
                return Rejection(503, "intake_limited", "Приём заявок через форму временно ограничен — повторите позже или позвоните диспетчеру", wait)
            logs["short"].add(now)
            logs["day"].add(now)
            self._global_hour.add(now)
            self._global_day.add(now)
            self._inflight += 1
            return None

    def end_geocoding(self) -> None:
        with self._lock:
            if self._inflight > 0:
                self._inflight -= 1

    @property
    def inflight(self) -> int:
        with self._lock:
            return self._inflight
