"""
Тесты пооста́новочного отслеживания (app/services/stops.py + текст
app/routers/driver_app.py).

Чистая логика (`decide_stop_done`, `next_pending_stop`, ...) реально
выполняется — без Postgres и fastapi. Для самого роутера, как и в
tests/test_order_lifecycle.py, проверяется только ТЕКСТ исходника: что
нужные SQL-условия физически присутствуют. Что SQL корректно отрабатывает
на настоящем Postgres — эти тесты НЕ доказывают.

Запуск: cd backend && python3 tests/test_stops.py   (или pytest)
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.stops import (  # noqa: E402
    FAIL_REASONS,
    FAIL_REASONS_BY_STOP,
    SKIPPED_DELIVERY_REASON,
    VERDICT_ALREADY_DONE,
    VERDICT_CONFLICT,
    VERDICT_INVALID,
    VERDICT_MARK,
    VERDICT_NOT_FOUND,
    all_stops_done,
    decide_stop_done,
    decide_stop_fail,
    is_visited,
    last_passed_sequence_no,
    linked_delivery_to_skip,
    next_pending_stop,
)


def _stop(seq, stop_type, done=False, order_id=None, failure_reason=None):
    if order_id is None and stop_type in ("pickup", "delivery"):
        order_id = f"o{seq}"
    return {
        "sequence_no": seq,
        "stop_type": stop_type,
        "order_id": order_id,
        "actual_departure": "2026-10-03T10:00:00+00:00" if (done or failure_reason) else None,
        "failure_reason": failure_reason,
    }


def _route(*done_seqs):
    """depot, pickup, pickup, delivery, delivery, depot — типичный рейс из двух заказов."""
    types = ["depot", "pickup", "pickup", "delivery", "delivery", "depot"]
    return [_stop(i, t, done=i in done_seqs) for i, t in enumerate(types)]


# ---------------------------------------------------------------- порядок

def test_next_pending_skips_depot_and_done():
    assert next_pending_stop(_route())["sequence_no"] == 1  # старт-депо не в счёт
    assert next_pending_stop(_route(1, 2))["sequence_no"] == 3
    assert next_pending_stop(_route(1, 2, 3, 4)) is None  # финальное депо руками не отмечают


def test_next_pending_independent_of_input_order():
    shuffled = list(reversed(_route(1)))
    assert next_pending_stop(shuffled)["sequence_no"] == 2


def test_all_stops_done():
    assert not all_stops_done(_route(1, 2, 3))
    assert all_stops_done(_route(1, 2, 3, 4))
    assert all_stops_done([_stop(0, "depot"), _stop(1, "depot")])  # нечего отмечать


def test_unknown_stop_type_is_not_silently_required():
    # Новый тип в enum не должен стать «обязательным к отметке» молча.
    stops = _route(1, 2, 3, 4) + [_stop(6, "weighbridge")]
    assert all_stops_done(stops)
    assert decide_stop_done("active", stops, 6).code == "stop_not_markable"


def test_last_passed_sequence_no():
    assert last_passed_sequence_no([]) is None
    assert last_passed_sequence_no(_route()) == 0  # ничего не пройдено → «после старта»
    assert last_passed_sequence_no(_route(1)) == 1
    assert last_passed_sequence_no(_route(1, 2)) == 2
    assert last_passed_sequence_no(_route(1, 2, 3, 4)) == 4


def test_last_passed_with_inserted_refuel_stop():
    # После «Срочной АЗС» (emergency-refuel) в маршруте появилась новая точка.
    stops = [_stop(0, "depot"), _stop(1, "pickup", done=True), _stop(2, "refuel"),
             _stop(3, "delivery"), _stop(4, "depot")]
    assert next_pending_stop(stops)["sequence_no"] == 2
    assert decide_stop_done("active", stops, 2).verdict == VERDICT_MARK
    assert decide_stop_done("active", stops, 3).code == "out_of_order"


# ---------------------------------------------------------------- вердикты

def test_mark_next_stop_in_active_route():
    d = decide_stop_done("active", _route(), 1)
    assert d.verdict == VERDICT_MARK and d.code is None


def test_out_of_order_names_the_expected_stop():
    d = decide_stop_done("active", _route(1), 4)
    assert d.verdict == VERDICT_CONFLICT
    assert d.code == "out_of_order" and d.expected_sequence_no == 2
    assert "№2" in d.message


def test_not_found():
    d = decide_stop_done("active", _route(), 99)
    assert d.verdict == VERDICT_NOT_FOUND and d.code == "stop_not_found"


def test_depot_cannot_be_marked():
    for seq in (0, 5):
        d = decide_stop_done("active", _route(), seq)
        assert d.verdict == VERDICT_CONFLICT and d.code == "stop_not_markable"


def test_not_started_route():
    for status in ("draft", "planned"):
        d = decide_stop_done(status, _route(), 1)
        assert d.verdict == VERDICT_CONFLICT and d.code == "route_not_started"


def test_closed_route():
    for status in ("completed", "cancelled"):
        d = decide_stop_done(status, _route(), 1)
        assert d.verdict == VERDICT_CONFLICT and d.code == "route_closed"


def test_repeat_tap_is_idempotent_even_after_route_closed():
    # Двойной тап на плохой связи — не ошибка; и ответ не зависит от того,
    # что рейс с тех пор завершили.
    assert decide_stop_done("active", _route(1), 1).verdict == VERDICT_ALREADY_DONE
    assert decide_stop_done("completed", _route(1, 2, 3, 4), 4).verdict == VERDICT_ALREADY_DONE


def test_already_done_checked_before_order():
    # Остановка 1 уже отмечена, хотя «следующая» — 2: повторная отметка 1 — не out_of_order.
    assert decide_stop_done("active", _route(1), 1).verdict == VERDICT_ALREADY_DONE


# ------------------------------------------------- текст роутера (SQL)

def _router_src():
    return (ROOT / "app/routers/driver_app.py").read_text(encoding="utf-8")


def test_router_locks_route_row_and_checks_owner():
    src = _router_src()
    i = src.index("def mark_stop_done")
    block = src[i:]
    assert "FROM routes WHERE id = :id FOR UPDATE" in block  # два тапа подряд не разъезжаются
    assert "route_ownership_error" in block  # чужой маршрут отметить нельзя


def test_router_delivery_marks_order_delivered_safely():
    src = _router_src()
    i = src.index("def mark_stop_done")
    block = src[i:]
    assert "UPDATE orders SET status = 'delivered'" in block
    # Не трогаем 'cancelled' и уже 'delivered' — только planned/in_transit, как complete_route.
    assert "status IN ('planned', 'in_transit')" in block
    assert 'target["stop_type"] == "delivery"' in block


def test_router_arrival_not_overwritten():
    block = _router_src()[_router_src().index("def mark_stop_done"):]
    assert "actual_arrival = COALESCE(actual_arrival, :ts)" in block


def test_router_does_not_complete_route_by_itself():
    # Сознательно: завершение маршрута освобождает машину/водителя — это отдельное явное действие.
    block = _router_src()[_router_src().index("def mark_stop_done"):]
    assert "UPDATE routes" not in block
    assert "UPDATE vehicles" not in block and "UPDATE drivers" not in block


def test_router_is_registered_in_main():
    main = (ROOT / "app/main.py").read_text(encoding="utf-8")
    assert "driver_app" in main and "app.include_router(driver_app.router)" in main


def test_get_route_prefers_active_over_planned():
    src = _router_src()
    i = src.index("def get_driver_route")
    block = src[i:i + 2500]
    assert "(r.status = 'active') DESC" in block
    assert "r.status IN ('planned', 'active')" in block


# ============================================================ «не получилось»

def _linked_route(*, pickup_done=False, delivery_done=False):
    """depot, pickup A, pickup B, delivery A, delivery B, depot — заказы A и B связаны парами."""
    return [
        _stop(0, "depot"),
        _stop(1, "pickup", done=pickup_done, order_id="A"),
        _stop(2, "pickup", order_id="B"),
        _stop(3, "delivery", done=delivery_done, order_id="A"),
        _stop(4, "delivery", order_id="B"),
        _stop(5, "depot"),
    ]


def test_reasons_are_per_stop_type_and_other_is_always_available():
    assert "cargo_not_ready" in FAIL_REASONS_BY_STOP["pickup"]
    assert "cargo_not_ready" not in FAIL_REASONS_BY_STOP["delivery"]  # «груз не готов» у доставки бессмысленно
    assert "client_refused" in FAIL_REASONS_BY_STOP["delivery"]
    assert "client_refused" not in FAIL_REASONS_BY_STOP["pickup"]
    for t in ("pickup", "delivery"):
        assert "other" in FAIL_REASONS_BY_STOP[t]
    assert FAIL_REASONS == set(FAIL_REASONS_BY_STOP["pickup"]) | set(FAIL_REASONS_BY_STOP["delivery"])


def test_internal_skip_marker_cannot_be_sent_by_the_app():
    assert SKIPPED_DELIVERY_REASON not in FAIL_REASONS
    # забор — следующая к отметке остановка, служебную причину прислать нельзя
    d = decide_stop_fail("active", _route(), 1, SKIPPED_DELIVERY_REASON)
    assert d.verdict == VERDICT_INVALID and d.code == "invalid_reason"
    # доставка — тоже
    d = decide_stop_fail("active", _route(1, 2), 3, SKIPPED_DELIVERY_REASON)
    assert d.verdict == VERDICT_INVALID and d.code == "invalid_reason"


def test_fail_next_pickup_with_valid_reason():
    d = decide_stop_fail("active", _route(), 1, "client_unavailable")
    assert d.verdict == VERDICT_MARK and d.code is None


def test_fail_rejects_reason_of_the_other_stop_type():
    assert decide_stop_fail("active", _route(1, 2), 3, "cargo_not_ready").code == "invalid_reason"
    assert decide_stop_fail("active", _route(), 1, "client_refused").code == "invalid_reason"
    assert decide_stop_fail("active", _route(), 1, "").code == "invalid_reason"
    assert decide_stop_fail("active", _route(), 1, "whatever").verdict == VERDICT_INVALID


def test_only_pickup_and_delivery_can_fail():
    stops = [_stop(0, "depot"), _stop(1, "refuel"), _stop(2, "rest"), _stop(3, "pickup"), _stop(4, "depot")]
    for seq in (0, 1, 2, 4):
        d = decide_stop_fail("active", stops, seq, "other")
        assert d.verdict == VERDICT_CONFLICT and d.code == "stop_not_failable", seq


def test_fail_follows_the_same_order_rule_so_skip_cannot_bypass_it():
    d = decide_stop_fail("active", _route(1), 4, "client_unavailable")
    assert d.verdict == VERDICT_CONFLICT and d.code == "out_of_order" and d.expected_sequence_no == 2


def test_fail_needs_a_started_and_open_route():
    for status, code in (("draft", "route_not_started"), ("planned", "route_not_started"),
                         ("completed", "route_closed"), ("cancelled", "route_closed")):
        d = decide_stop_fail(status, _route(), 1, "other")
        assert d.verdict == VERDICT_CONFLICT and d.code == code


def test_fail_not_found():
    assert decide_stop_fail("active", _route(), 99, "other").verdict == VERDICT_NOT_FOUND


def test_cannot_fail_a_stop_already_done_successfully():
    d = decide_stop_fail("active", _route(1), 1, "client_unavailable")
    assert d.verdict == VERDICT_CONFLICT and d.code == "stop_already_done"  # историю не переписываем


def test_repeat_fail_is_idempotent_and_keeps_original_reason():
    stops = _route()
    stops[1] = _stop(1, "pickup", failure_reason="client_unavailable")
    d = decide_stop_fail("active", stops, 1, "client_unavailable")
    assert d.verdict == VERDICT_ALREADY_DONE
    # даже если повтор пришёл уже после закрытия рейса
    assert decide_stop_fail("completed", stops, 1, "other").verdict == VERDICT_ALREADY_DONE


def test_done_on_a_failed_stop_is_a_conflict_not_a_silent_success():
    stops = _route()
    stops[1] = _stop(1, "pickup", failure_reason="client_unavailable")
    d = decide_stop_done("active", stops, 1)
    assert d.verdict == VERDICT_CONFLICT and d.code == "stop_failed"  # «доставлено» там, где не доставили, — ложь


def test_failed_stop_counts_as_passed_so_the_route_moves_on():
    stops = _route()
    stops[1] = _stop(1, "pickup", failure_reason="client_unavailable")
    assert next_pending_stop(stops)["sequence_no"] == 2
    assert decide_stop_done("active", stops, 2).verdict == VERDICT_MARK


def test_all_failed_route_can_still_finish():
    stops = [_stop(0, "depot"), _stop(1, "pickup", failure_reason="other"),
             _stop(2, "delivery", failure_reason=SKIPPED_DELIVERY_REASON), _stop(3, "depot")]
    assert all_stops_done(stops) and next_pending_stop(stops) is None


# ------------------------------------------------- автопропуск доставки

def test_failed_pickup_skips_the_linked_delivery_of_the_same_order_only():
    stops = _linked_route()
    skip = linked_delivery_to_skip(stops, stops[1])  # забор заказа A
    assert skip["sequence_no"] == 3 and skip["order_id"] == "A"


def test_failed_delivery_skips_nothing():
    stops = _linked_route(pickup_done=True)
    assert linked_delivery_to_skip(stops, stops[3]) is None
    assert linked_delivery_to_skip(stops, stops[4]) is None


def test_no_skip_for_pickup_without_order_or_when_delivery_already_done():
    s0 = _stop(1, "pickup", order_id="A")
    s0["order_id"] = None
    assert linked_delivery_to_skip([s0], s0) is None
    stops = _linked_route(delivery_done=True)
    assert linked_delivery_to_skip(stops, stops[1]) is None


def test_skipped_delivery_is_not_a_visited_stop():
    stops = _linked_route()
    stops[1] = _stop(1, "pickup", failure_reason="cargo_not_ready", order_id="A")
    stops[3] = _stop(3, "delivery", failure_reason=SKIPPED_DELIVERY_REASON, order_id="A")
    assert is_visited(stops[1])          # на забор водитель приехал — груз не отдали
    assert not is_visited(stops[3])      # на доставку не ездил
    # «Срочная АЗС» ищет заправку от последней ПОСЕЩЁННОЙ точки, а не от пропущенной доставки
    assert last_passed_sequence_no(stops) == 1


def test_failed_delivery_is_a_visited_stop():
    stops = _linked_route(pickup_done=True)
    stops[3] = _stop(3, "delivery", failure_reason="client_unavailable", order_id="A")
    assert is_visited(stops[3]) and last_passed_sequence_no(stops) == 3


def test_full_walk_one_order_fails_pickup_the_other_delivers():
    stops = _linked_route()
    assert decide_stop_fail("active", stops, 1, "cargo_not_ready").verdict == VERDICT_MARK
    stops[1] = _stop(1, "pickup", failure_reason="cargo_not_ready", order_id="A")
    stops[3] = _stop(3, "delivery", failure_reason=SKIPPED_DELIVERY_REASON, order_id="A")
    assert next_pending_stop(stops)["sequence_no"] == 2          # едем за заказом B
    stops[2] = _stop(2, "pickup", done=True, order_id="B")
    assert next_pending_stop(stops)["sequence_no"] == 4          # доставка A перепрыгнута
    stops[4] = _stop(4, "delivery", done=True, order_id="B")
    assert all_stops_done(stops)


# ------------------------------------------------- текст роутера (SQL)

def test_fail_router_locks_route_checks_owner_and_validates_with_the_rule():
    block = _router_src()[_router_src().index("def mark_stop_failed"):]
    assert "FROM routes WHERE id = :id FOR UPDATE" in block
    assert "route_ownership_error" in block
    assert "decide_stop_fail(" in block
    assert "VERDICT_INVALID" in block and "_err(422" in block  # неверная причина — 422, не 409


def test_fail_router_marks_order_failed_without_touching_closed_orders():
    block = _router_src()[_router_src().index("def mark_stop_failed"):]
    assert "UPDATE orders SET status = 'failed', failure_reason = :reason" in block
    assert "status IN ('planned', 'in_transit')" in block  # delivered/cancelled не трогаем


def test_fail_router_skips_linked_delivery_with_marker_and_no_arrival():
    block = _router_src()[_router_src().index("def mark_stop_failed"):]
    assert "linked_delivery_to_skip(stops, target)" in block
    assert '"reason": SKIPPED_DELIVERY_REASON' in block
    # SQL автопропуска: берём только его текст (до закрывающих кавычек) и проверяем, что
    # «прибытие» в нём не ставится — на пропущенную доставку водитель не ездил.
    start = block.index("SET actual_departure = :ts, failure_reason = :reason")
    skip_sql = block[start:block.index('"""', start)]
    assert "actual_arrival" not in skip_sql


def test_fail_router_does_not_complete_the_route():
    block = _router_src()[_router_src().index("def mark_stop_failed"):]
    assert "UPDATE routes" not in block and "UPDATE vehicles" not in block and "UPDATE drivers" not in block


def test_driver_route_exposes_failed_and_reason():
    src = _router_src()
    assert "s.failure_reason" in src[src.index("def get_driver_route"):]
    assert "failed=is_failed(r)" in src


def test_done_router_reads_failure_reason_for_stop_failed_rule():
    src = _router_src()
    block = src[src.index("def mark_stop_done"):src.index("def mark_stop_failed")]
    assert "SELECT sequence_no, stop_type, order_id, actual_departure, failure_reason" in block


def test_schema_and_migration_carry_the_new_status_and_columns():
    schema = (ROOT.parent / "db/schema.sql").read_text(encoding="utf-8")
    assert "'cancelled', 'failed')" in schema
    assert schema.count("failure_reason") >= 2  # orders и route_stops
    mig = (ROOT.parent / "db/migrations/002_failed_delivery.sql").read_text(encoding="utf-8")
    assert "ADD VALUE IF NOT EXISTS 'failed'" in mig
    assert mig.count("ADD COLUMN IF NOT EXISTS failure_reason") == 2
    # ALTER TYPE ... ADD VALUE нельзя в транзакции (PG < 12) — файл не должен её открывать.
    code_lines = [ln.strip().upper() for ln in mig.splitlines() if not ln.strip().startswith("--")]
    assert not any(ln.startswith(("BEGIN", "START TRANSACTION", "COMMIT")) for ln in code_lines)


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
