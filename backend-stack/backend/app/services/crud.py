"""
Чистая (без FastAPI/SQLAlchemy) логика для PATCH/DELETE заказов, машин
и водителей — вынесена отдельно ровно затем, чтобы её можно было
реально прогнать в песочнице без Postgres и без установленного
fastapi (см. tests/test_crud.py).

Что здесь:
  * build_update_set — собирает `SET col = :col, ...` ТОЛЬКО из
    разрешённых колонок (имена колонок идут из белого списка, значения
    — всегда bind-параметры, так что SQL-инъекции через ключи JSON
    невозможны);
  * validate_order_windows — те же три CHECK-условия, что и в
    db/schema.sql, но проверенные заранее, чтобы вместо голого 500 от
    Postgres диспетчер получил понятное 422;
  * pg_error_code — достаёт SQLSTATE из исключения драйвера, чтобы
    роутеры могли отличить нарушение внешнего ключа (23503, «на эту
    запись ссылаются маршруты») и уникальности (23505, «такой номер
    уже есть») от настоящих ошибок.
"""
from datetime import datetime, timezone
from typing import Iterable, Optional

PG_UNIQUE_VIOLATION = "23505"
PG_FOREIGN_KEY_VIOLATION = "23503"


class EmptyUpdateError(ValueError):
    """В запросе не оказалось ни одного изменяемого поля."""


def build_update_set(
    changes: dict,
    allowed: Iterable[str],
    nullable: Iterable[str] = (),
) -> tuple[str, dict]:
    """
    Возвращает (`col1 = :col1, col2 = :col2`, params) для UPDATE.

    * неизвестный ключ → ValueError (а не молчаливое игнорирование —
      опечатка в имени поля не должна выглядеть как успешное сохранение);
    * None для колонки, не входящей в `nullable` → ValueError (иначе
      Postgres ответил бы голым 500 на NOT NULL);
    * пустой набор → EmptyUpdateError.
    """
    allowed_set = set(allowed)
    nullable_set = set(nullable)

    if not changes:
        raise EmptyUpdateError("Нет полей для изменения")

    unknown = sorted(set(changes) - allowed_set)
    if unknown:
        raise ValueError(f"Нельзя изменять поля: {', '.join(unknown)}")

    for key, value in changes.items():
        if value is None and key not in nullable_set:
            raise ValueError(f"Поле {key} не может быть пустым")

    # Порядок — по имени, чтобы SQL был детерминированным (проще в логах/тестах).
    keys = sorted(changes)
    return ", ".join(f"{k} = :{k}" for k in keys), {k: changes[k] for k in keys}


def _as_aware(dt: datetime) -> datetime:
    # Naive-время трактуем как UTC — так его же и запишет Postgres в
    # TIMESTAMPTZ при часовом поясе сессии по умолчанию (UTC). Без этого
    # сравнение naive с aware (из БД) падало бы TypeError.
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def validate_order_windows(
    pickup_start: datetime,
    pickup_end: datetime,
    delivery_start: datetime,
    delivery_end: datetime,
) -> Optional[str]:
    """Текст ошибки (для 422) или None, если окна согласованы."""
    ps, pe = _as_aware(pickup_start), _as_aware(pickup_end)
    ds, de = _as_aware(delivery_start), _as_aware(delivery_end)
    if pe <= ps:
        return "Окно забора: конец должен быть позже начала"
    if de <= ds:
        return "Окно доставки: конец должен быть позже начала"
    if ds < ps:
        return "Доставка не может начинаться раньше начала окна забора"
    return None


def pg_error_code(exc: BaseException) -> Optional[str]:
    """SQLSTATE из исключения SQLAlchemy/psycopg2 (или None)."""
    orig = getattr(exc, "orig", None)
    return getattr(orig, "pgcode", None)


# Маршрут можно отменить, пока по нему ещё не поехали. 'draft' в текущем
# коде не создаётся (план сразу пишет 'planned'), но это законный статус
# схемы — не отказываем ему без причины.
CANCELLABLE_ROUTE_STATUSES = ("draft", "planned")


def route_cancel_blocker(status: str) -> Optional[str]:
    """Текст ошибки (для 409) или None, если маршрут ещё можно отменить."""
    if status in CANCELLABLE_ROUTE_STATUSES:
        return None
    return "Маршрут уже начат или завершён — отменить его нельзя"


# Статусы маршрута, при которых машина/водитель всё ещё считаются занятыми
# им (используется и для «можно ли отменить», и для «можно ли назначить
# машину/водителя на новый план»). НЕ 'completed'/'cancelled' — те
# освобождают ресурс.
NON_TERMINAL_ROUTE_STATUSES = ("draft", "planned", "active")


def busy_vehicle_and_driver_ids(
    non_terminal_pairs: Iterable[tuple],
    vehicle_ids: Iterable,
    driver_ids: Iterable,
) -> tuple[set, set]:
    """
    Пересечение запрошенных на новый план vehicle_ids/driver_ids с теми,
    что уже заняты в других маршрутах.

    `non_terminal_pairs` — уже полученные из БД пары (vehicle_id, driver_id)
    для маршрутов в одном из NON_TERMINAL_ROUTE_STATUSES (запрос — забота
    вызывающего кода: см. app/routers/optimization.py::plan_routes). Эта
    функция сама SQL не строит и БД не трогает — только чистое пересечение
    множеств, поэтому её легко проверить без Postgres (см. tests/test_crud.py).

    Без этой проверки один и тот же грузовик или водитель мог оказаться
    сразу в двух построенных маршрутах одновременно — раньше это было
    возможно, потому что построенные маршруты никак не резервировали свою
    машину и водителя от повторного выбора.
    """
    vehicle_ids = set(vehicle_ids)
    driver_ids = set(driver_ids)
    busy_vehicles = {v for v, _ in non_terminal_pairs if v in vehicle_ids}
    busy_drivers = {d for _, d in non_terminal_pairs if d in driver_ids}
    return busy_vehicles, busy_drivers


def route_complete_blocker(status: str) -> Optional[str]:
    """
    Текст ошибки (для 409) или None, если маршрут можно завершить.

    Завершить можно только маршрут в статусе 'active' — то есть тот, что
    водитель реально начал (см. app/routers/rto.py::log_rto_event,
    drive_start). Ещё не начатый завершать нечего, уже завершённый или
    отменённый — завершать повторно.
    """
    if status == "active":
        return None
    if status in CANCELLABLE_ROUTE_STATUSES:
        return "Маршрут ещё не начат — нечего завершать"
    return "Маршрут уже завершён или отменён"


def order_requeue_blocker(status: str) -> Optional[str]:
    """
    Текст ошибки (для 409) или None, если заказ можно вернуть в очередь.

    Вернуть можно только недоставленный ('failed') заказ: водитель не смог
    его забрать или отдать, и диспетчер решает попробовать снова — после
    возврата заказ снова 'new', его можно поправить (окна, адрес) и
    построить новый маршрут. Заказ, который уже в маршруте, возвращается
    отменой маршрута; доставленный и отменённый возвращать некуда.
    """
    if status == "failed":
        return None
    if status == "new":
        return "Заказ уже в очереди"
    if status in ("planned", "in_transit"):
        return "Заказ в маршруте — вернуть его в очередь можно только отменой маршрута или после неудачной доставки"
    return "Вернуть в очередь можно только недоставленный заказ"


def route_ownership_error(route_driver_id, requested_driver_id) -> Optional[str]:
    """
    Текст ошибки (для 409) или None, если маршрут действительно назначен
    этому водителю. Сравнение по строке — вызывающий код может передать и
    uuid.UUID, и уже строку из БД.

    Раньше ни `drive_start` (app/routers/rto.py::log_rto_event), ни
    завершение маршрута (app/routers/optimization.py::complete_route) не
    сверяли, кому принадлежит маршрут: постороннее значение молча меняло
    статус чужого маршрута.
    """
    if str(route_driver_id) == str(requested_driver_id):
        return None
    return "Маршрут назначен другому водителю"


def replace_route_pair_error(
    route_vehicle_id, route_driver_id, pair_vehicle_id, pair_driver_id
) -> Optional[str]:
    """
    Текст ошибки (для 422) или None, если пара машина+водитель в запросе на
    перестроение совпадает с парой заменяемого маршрута.

    Перестроение «на месте» (`replace_route_id` в POST /routes/plan) меняет
    только состав заказов маршрута; смена машины или водителя — другая
    операция (тогда нужно отменить маршрут и построить новый). Сравнение по
    строке — вызывающий код может передать и uuid.UUID, и значение из БД.
    """
    if str(route_vehicle_id) == str(pair_vehicle_id) and str(route_driver_id) == str(pair_driver_id):
        return None
    return (
        "Перестроение меняет только состав заказов: машина и водитель должны "
        "остаться теми же, что в заменяемом маршруте"
    )
