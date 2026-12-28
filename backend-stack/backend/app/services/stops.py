"""
Чистая (без FastAPI/SQLAlchemy) логика пооста́новочного отслеживания —
то, чего раньше не было вообще: `POST /routes/{id}/complete` считал весь
рейс доставленным разом, а `emergency-refuel` просил передать
`after_sequence_no` («последнюю пройденную точку»), хотя никто нигде не
хранил, какую точку водитель реально прошёл.

Теперь водитель отмечает каждую остановку (`POST /routes/{route_id}/stops/
{sequence_no}/done`, см. app/routers/driver_app.py), а правила «можно ли
отметить именно эту остановку сейчас» вынесены сюда — отдельным файлом
ровно затем, чтобы их можно было реально прогнать без Postgres
(tests/test_stops.py), как и app/services/crud.py.

Модель сознательно простая:
  * отмечаются только pickup / delivery / refuel / rest. 'depot' — это
    старт и финиш рейса, их руками не отмечают: старт «происходит» в
    момент drive_start, финиш — это сам вызов complete;
  * остановки отмечаются СТРОГО по порядку маршрута. Порядок выбран не
    случайно — на нём держится LIFO-раскладка груза (app/services/
    packing.py): объехать точки в другом порядке значило бы разгружать
    кузов не так, как его укладывали. Цена этого решения — если клиент
    на остановке №3 недоступен, водитель не может отметить №4, пока не
    разрешится №3 (см. «Известные упрощения» в HANDOFF.md);
  * повторная отметка уже отмеченной остановки — не ошибка, а «уже
    сделано» (ответ без изменений): на плохой связи водитель легко нажмёт
    дважды, и второй тап не должен выглядеть как сбой;
  * отмечать можно только в рейсе со статусом 'active' (его выставляет
    drive_start) — до старта и после завершения нельзя.

Неудачная остановка (`decide_stop_fail`) — то, без чего строгий порядок
был бы тупиком: клиента нет дома, отказался принять, адрес не найден, груз
не готов. Водитель отмечает остановку «не получилось» с причиной из
фиксированного списка (`FAIL_REASONS_BY_STOP`) — тогда она считается
пройденной (`actual_departure` заполнено, рейс идёт дальше), но с
`failure_reason`. Если не удалось ЗАБРАТЬ груз, доставка того же заказа
пропускается автоматически (`linked_delivery_to_skip`): везти нечего, и
водитель не должен ехать на адрес, куда ему нечего отдавать. Такая
пропущенная доставка помечается служебной причиной `pickup_failed` и НЕ
считается посещённой (`is_visited`) — иначе «Срочная АЗС» искала бы
заправку от точки, где водитель на самом деле не был.

Вердикт возвращается как данные (verdict + машинный `code` + текст), а не
как исключение: роутер сам выбирает HTTP-статус, а приложение водителя по
`code` показывает сообщение на языке интерфейса — свободный текст
backend-а оно не переводит (см. «Локализация» в HANDOFF.md).
"""
from typing import NamedTuple, Optional, Sequence

# Какие остановки водитель отмечает руками. Всё остальное (в первую
# очередь 'depot') — нет. Список, а не `!= 'depot'`: если в enum stop_type
# появится новое значение, оно НЕ станет молча обязательным к отметке.
MARKABLE_STOP_TYPES = frozenset({"pickup", "delivery", "refuel", "rest"})

# Причины неудачи — коды, а не текст: приложение водителя переводит их на
# язык интерфейса, диспетчер видит на своём. Набор свой у каждого типа
# остановки: «груз не готов» бессмысленно у доставки, «отказался принять» —
# у забора. 'other' есть везде — список не может предусмотреть всё, а
# заставлять водителя выбирать неверную причину хуже, чем честное «другое».
FAIL_REASONS_BY_STOP = {
    "pickup": ("cargo_not_ready", "client_unavailable", "address_not_found", "other"),
    "delivery": ("client_unavailable", "client_refused", "address_not_found", "cargo_damaged", "other"),
}
FAIL_REASONS = frozenset(r for reasons in FAIL_REASONS_BY_STOP.values() for r in reasons)

# Служебная причина автоматически пропущенной доставки (см. шапку файла).
# Её НЕЛЬЗЯ прислать из приложения — в FAIL_REASONS её нет.
SKIPPED_DELIVERY_REASON = "pickup_failed"

VERDICT_MARK = "mark"
VERDICT_ALREADY_DONE = "already_done"
VERDICT_NOT_FOUND = "not_found"
VERDICT_CONFLICT = "conflict"
VERDICT_INVALID = "invalid"


class StopDecision(NamedTuple):
    verdict: str
    code: Optional[str] = None
    message: Optional[str] = None
    # Для code='out_of_order': номер остановки, которую нужно отметить первой.
    expected_sequence_no: Optional[int] = None


def is_markable(stop: dict) -> bool:
    return stop["stop_type"] in MARKABLE_STOP_TYPES


def is_done(stop: dict) -> bool:
    """Пройдена — успешно ИЛИ неудачно (рейс при этом идёт дальше)."""
    return stop.get("actual_departure") is not None


def is_failed(stop: dict) -> bool:
    return stop.get("failure_reason") is not None


def is_visited(stop: dict) -> bool:
    """Водитель реально там был: пройдена и это не автоматический пропуск."""
    return is_done(stop) and stop.get("failure_reason") != SKIPPED_DELIVERY_REASON


def _ordered(stops: Sequence[dict]) -> list[dict]:
    return sorted(stops, key=lambda s: s["sequence_no"])


def next_pending_stop(stops: Sequence[dict]) -> Optional[dict]:
    """Первая по порядку остановка, которую ещё нужно отметить, или None."""
    for stop in _ordered(stops):
        if is_markable(stop) and not is_done(stop):
            return stop
    return None


def all_stops_done(stops: Sequence[dict]) -> bool:
    """Все отмечаемые остановки пройдены (у маршрута без таких — тоже True)."""
    return next_pending_stop(stops) is None


def last_passed_sequence_no(stops: Sequence[dict]) -> Optional[int]:
    """
    `sequence_no` последней пройденной остановки — именно это значение
    ждёт `POST /routes/{id}/emergency-refuel` в `after_sequence_no`.
    Если водитель ещё ничего не отметил — номер самой первой точки
    маршрута (старт), чтобы заправка искалась «после старта». Пустой
    маршрут — None.
    """
    ordered = _ordered(stops)
    if not ordered:
        return None
    done = [s["sequence_no"] for s in ordered if is_markable(s) and is_visited(s)]
    return max(done) if done else ordered[0]["sequence_no"]


def _state_conflict(route_status: str, stops: Sequence[dict], sequence_no: int) -> Optional[StopDecision]:
    """
    Общие для «выполнено» и «не получилось» проверки: рейс начат и не
    закрыт, и очередь дошла именно до этой остановки. None — всё в порядке.
    """
    if route_status != "active":
        if route_status in ("draft", "planned"):
            return StopDecision(
                VERDICT_CONFLICT, "route_not_started", "Рейс ещё не начат — сначала нужно выехать"
            )
        return StopDecision(VERDICT_CONFLICT, "route_closed", "Рейс уже завершён или отменён")

    expected = next_pending_stop(stops)
    if expected is not None and expected["sequence_no"] != sequence_no:
        return StopDecision(
            VERDICT_CONFLICT,
            "out_of_order",
            f"Сначала нужно отметить остановку №{expected['sequence_no']}",
            expected_sequence_no=expected["sequence_no"],
        )
    return None


def decide_stop_done(route_status: str, stops: Sequence[dict], sequence_no: int) -> StopDecision:
    """
    Можно ли сейчас отметить остановку `sequence_no` выполненной.
    Порядок проверок важен: сначала «такой остановки нет» и «её не
    отмечают», потом «уже сделано» (идемпотентность — ответ не зависит
    от того, что рейс с тех пор успели завершить), и только потом
    состояние рейса и очерёдность.
    """
    target = next((s for s in stops if s["sequence_no"] == sequence_no), None)
    if target is None:
        return StopDecision(VERDICT_NOT_FOUND, "stop_not_found", "Остановка не найдена")

    if not is_markable(target):
        return StopDecision(
            VERDICT_CONFLICT,
            "stop_not_markable",
            "Старт и финиш рейса не отмечаются — рейс начинается событием «в путь», "
            "а заканчивается завершением рейса",
        )

    if is_done(target):
        if is_failed(target):
            # Не «уже сделано»: водитель отметил, что НЕ получилось, и молча
            # ответить «успех» значило бы подтвердить доставку, которой не было.
            return StopDecision(
                VERDICT_CONFLICT, "stop_failed", "Эта остановка уже отмечена как неудачная"
            )
        return StopDecision(VERDICT_ALREADY_DONE)

    return _state_conflict(route_status, stops, sequence_no) or StopDecision(VERDICT_MARK)


def decide_stop_fail(
    route_status: str, stops: Sequence[dict], sequence_no: int, reason: str
) -> StopDecision:
    """
    Можно ли сейчас отметить остановку `sequence_no` неудачной с причиной
    `reason`. Те же правила очерёдности и состояния рейса, что у
    `decide_stop_done` (пропустить можно только ту остановку, до которой
    дошла очередь — иначе «пропустить» стало бы способом обойти порядок), и
    отдельные: неудачной бывает только остановка забора или доставки;
    причина — из списка своего типа остановки; успешно пройденную остановку
    потом «не получилось» не сделать (это переписывало бы историю).
    Повторная отметка уже неудачной остановки — не ошибка (двойной тап),
    причина при этом не меняется.
    """
    target = next((s for s in stops if s["sequence_no"] == sequence_no), None)
    if target is None:
        return StopDecision(VERDICT_NOT_FOUND, "stop_not_found", "Остановка не найдена")

    allowed = FAIL_REASONS_BY_STOP.get(target["stop_type"])
    if allowed is None:
        return StopDecision(
            VERDICT_CONFLICT,
            "stop_not_failable",
            "Неудачной можно отметить только остановку забора или доставки груза",
        )

    if reason not in allowed:
        return StopDecision(VERDICT_INVALID, "invalid_reason", "Недопустимая причина для этой остановки")

    if is_done(target):
        if is_failed(target):
            return StopDecision(VERDICT_ALREADY_DONE)
        return StopDecision(
            VERDICT_CONFLICT, "stop_already_done", "Остановка уже отмечена выполненной"
        )

    return _state_conflict(route_status, stops, sequence_no) or StopDecision(VERDICT_MARK)


def linked_delivery_to_skip(stops: Sequence[dict], failed_stop: dict) -> Optional[dict]:
    """
    Остановка доставки, которую нужно пропустить автоматически, когда не
    удалось забрать груз: доставка того же заказа, ещё не пройденная. У
    остановок кроме забора, и у забора без заказа, пропускать нечего.
    """
    if failed_stop["stop_type"] != "pickup" or not failed_stop.get("order_id"):
        return None
    for stop in _ordered(stops):
        if (
            stop["stop_type"] == "delivery"
            and stop.get("order_id") == failed_stop["order_id"]
            and not is_done(stop)
        ):
            return stop
    return None
