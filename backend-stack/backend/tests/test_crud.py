"""
Юнит-тесты app/services/crud.py — чистая логика без Postgres/fastapi,
поэтому реально запускается в песочнице.

Запуск: cd backend && pytest tests/test_crud.py -v
(или python3 tests/test_crud.py — блок в самом низу).
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.crud import (  # noqa: E402
    PG_FOREIGN_KEY_VIOLATION,
    PG_UNIQUE_VIOLATION,
    EmptyUpdateError,
    build_update_set,
    busy_vehicle_and_driver_ids,
    pg_error_code,
    replace_route_pair_error,
    route_cancel_blocker,
    route_complete_blocker,
    route_ownership_error,
    validate_order_windows,
    order_requeue_blocker,
)

ALLOWED = {"plate_number", "model", "max_weight_kg"}
NULLABLE = {"model"}
T0 = datetime(2026, 9, 18, 8, 0, tzinfo=timezone.utc)


def _raises(exc_type, fn):
    try:
        fn()
    except exc_type:
        return True
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"ожидался {exc_type.__name__}, получен {type(e).__name__}: {e}")
    raise AssertionError(f"ожидался {exc_type.__name__}, исключения не было")


def test_build_update_set_basic_and_sorted():
    sql, params = build_update_set({"model": "MAN", "plate_number": "01 A"}, ALLOWED, NULLABLE)
    assert sql == "model = :model, plate_number = :plate_number"
    assert params == {"model": "MAN", "plate_number": "01 A"}


def test_build_update_set_rejects_unknown_column():
    # Ключ вида "id = id --" не должен дойти до SQL ни при каких условиях.
    _raises(ValueError, lambda: build_update_set({"plate_number = 'x' --": 1}, ALLOWED))
    _raises(ValueError, lambda: build_update_set({"status": "x"}, ALLOWED))


def test_build_update_set_null_only_for_nullable():
    sql, params = build_update_set({"model": None}, ALLOWED, NULLABLE)
    assert sql == "model = :model" and params == {"model": None}
    _raises(ValueError, lambda: build_update_set({"plate_number": None}, ALLOWED, NULLABLE))


def test_build_update_set_empty():
    _raises(EmptyUpdateError, lambda: build_update_set({}, ALLOWED))


def test_windows_ok():
    assert validate_order_windows(T0, T0 + timedelta(hours=2), T0 + timedelta(hours=1), T0 + timedelta(hours=5)) is None


def test_windows_each_rule():
    h = lambda n: T0 + timedelta(hours=n)  # noqa: E731
    assert "забора" in validate_order_windows(h(2), h(2), h(3), h(4))
    assert "доставки" in validate_order_windows(h(0), h(1), h(4), h(3))
    assert "раньше" in validate_order_windows(h(2), h(3), h(1), h(5))


def test_windows_naive_and_aware_mix_does_not_crash():
    naive = datetime(2026, 9, 18, 9, 0)  # трактуется как UTC
    assert validate_order_windows(T0, T0 + timedelta(hours=3), naive, T0 + timedelta(hours=6)) is None


def test_pg_error_code():
    class Orig(Exception):
        pgcode = PG_FOREIGN_KEY_VIOLATION

    class Wrapper(Exception):
        orig = Orig()

    assert pg_error_code(Wrapper()) == "23503"
    assert PG_UNIQUE_VIOLATION == "23505"
    assert pg_error_code(ValueError("x")) is None


def test_route_cancel_blocker():
    assert route_cancel_blocker("planned") is None
    assert route_cancel_blocker("draft") is None
    for status in ("active", "completed", "cancelled"):
        assert "нельзя" in route_cancel_blocker(status), status


def test_busy_vehicle_and_driver_ids_no_overlap():
    busy_v, busy_d = busy_vehicle_and_driver_ids([("v1", "d1")], ["v2"], ["d2"])
    assert busy_v == set() and busy_d == set()


def test_busy_vehicle_and_driver_ids_detects_both():
    pairs = [("v1", "d1"), ("v2", "d2")]
    busy_v, busy_d = busy_vehicle_and_driver_ids(pairs, ["v2", "v3"], ["d3"])
    assert busy_v == {"v2"} and busy_d == set()  # d3 свободен, d1/d2 не запрашивались


def test_busy_vehicle_and_driver_ids_same_pair_twice_is_fine():
    # Один и тот же (уже занятый) маршрут не должен давать ложных срабатываний
    # на несвязанные id — пересечение считается независимо для машин и водителей.
    pairs = [("v1", "d1")]
    busy_v, busy_d = busy_vehicle_and_driver_ids(pairs, ["v1"], ["d2"])
    assert busy_v == {"v1"} and busy_d == set()


def test_busy_vehicle_and_driver_ids_empty_inputs():
    assert busy_vehicle_and_driver_ids([], ["v1"], ["d1"]) == (set(), set())
    assert busy_vehicle_and_driver_ids([("v1", "d1")], [], []) == (set(), set())


def test_route_complete_blocker():
    assert route_complete_blocker("active") is None
    for status in ("draft", "planned"):
        assert "не начат" in route_complete_blocker(status), status
    for status in ("completed", "cancelled"):
        assert "уже завершён" in route_complete_blocker(status), status


def test_route_ownership_error():
    import uuid
    a, b = uuid.uuid4(), uuid.uuid4()
    assert route_ownership_error(a, a) is None
    assert route_ownership_error(str(a), a) is None  # UUID и строка из БД — одно и то же
    assert "другому водителю" in route_ownership_error(a, b)


def test_replace_route_pair_error():
    import uuid
    v1, v2, d1, d2 = (uuid.uuid4() for _ in range(4))
    assert replace_route_pair_error(v1, d1, v1, d1) is None
    assert replace_route_pair_error(str(v1), str(d1), v1, d1) is None
    assert "остаться теми же" in replace_route_pair_error(v1, d1, v2, d1)
    assert "остаться теми же" in replace_route_pair_error(v1, d1, v1, d2)


def test_order_requeue_blocker_only_failed_orders_can_return():
    assert order_requeue_blocker("failed") is None
    assert "уже в очереди" in order_requeue_blocker("new")
    for status in ("planned", "in_transit"):
        assert "отменой маршрута" in order_requeue_blocker(status)  # заказ в маршруте — другой путь
    for status in ("delivered", "cancelled"):
        assert "только недоставленный" in order_requeue_blocker(status)


def test_order_requeue_blocker_unknown_status_is_refused_not_allowed():
    # Неизвестный статус не должен молча открывать возврат в очередь.
    assert order_requeue_blocker("weird") is not None



if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
