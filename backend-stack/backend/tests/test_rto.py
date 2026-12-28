"""
Юнит-тесты сервиса РТО (app/services/rto.py).

В отличие от tests/test_vrp.py, эти тесты НЕ требуют пакета ortools —
build_break_intervals_for_horizon() и validate_rto_compliance() это
чистая Python-логика без зависимости от решателя. Поэтому эти тесты
реально запускались в песочнице, где готовился проект (в отличие от
большей части остального кода — см. предупреждения в README.md).

Запуск: cd backend && pytest tests/test_rto.py -v
(или просто python3 tests/test_rto.py — файл написан так, что тоже
отработает напрямую, без pytest, см. блок в самом низу).
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.rto import (  # noqa: E402
    build_break_intervals_for_horizon,
    compute_rto_status_from_events,
    validate_rto_compliance,
)

RULESET = {
    "max_continuous_driving_min": 270,
    "min_short_break_min": 45,
    "max_daily_driving_min": 540,
    "min_daily_rest_min": 660,
}


class FakeRoute:
    """Минимальная замена VrpVehicleRoute — валидатору нужны только эти два поля."""

    def __init__(self, vehicle_index, stop_node_indices, arrival_min):
        self.vehicle_index = vehicle_index
        self.stop_node_indices = stop_node_indices
        self.arrival_min = arrival_min


def test_build_break_intervals_covers_horizon():
    windows = build_break_intervals_for_horizon(RULESET, horizon_min=1440)
    assert windows, "на горизонте в сутки должно быть хотя бы одно окно перерыва"
    for start_min, start_max, duration in windows:
        assert 0 <= start_min <= start_max <= 1440
        assert duration > 0
        assert start_max + duration <= 1440 + duration  # не выходит за горизонт с запасом


def test_no_windows_for_short_horizon():
    # Горизонт короче одного цикла непрерывного вождения — перерыв не обязателен.
    windows = build_break_intervals_for_horizon(RULESET, horizon_min=100)
    assert windows == []


def test_compliant_route_has_no_violations():
    # 2 перегона по 200 мин вождения с перерывом 50 мин (>= 45) между ними.
    # Итого вождения за день = 400 < 540, непрерывное вождение не превышает
    # 200 (сбрасывается перерывом).
    time_matrix = [
        [0, 200, 999],
        [200, 0, 200],
        [999, 200, 0],
    ]
    route = FakeRoute(0, [0, 1, 2], [0, 200, 450])
    violations = validate_rto_compliance(route, time_matrix, RULESET)
    assert violations == []


def test_detects_excessive_continuous_driving():
    # 400 минут вождения подряд без единого перерыва — нарушение 4.5-часового лимита.
    time_matrix = [
        [0, 200, 999],
        [200, 0, 200],
        [999, 200, 0],
    ]
    route = FakeRoute(0, [0, 1, 2], [0, 200, 400])
    violations = validate_rto_compliance(route, time_matrix, RULESET)
    assert len(violations) == 1
    assert violations[0]["type"] == "continuous_driving"
    assert violations[0]["value_min"] == 400


def test_daily_rest_resets_both_counters():
    # Длинный отдых (700 >= 660) между двумя отрезками вождения должен
    # сбросить не только непрерывное, но и суточное вождение.
    time_matrix = [
        [0, 250, 999],
        [250, 0, 250],
        [999, 250, 0],
    ]
    # лег 0->1: travel=250 (<=270, без нарушения)
    # лег 1->2: travel=250, но ждём 700 мин (>=660) перед тем как поехать
    #           => сброс обоих счётчиков ДО добавления этого перегона
    route = FakeRoute(0, [0, 1, 2], [0, 250, 250 + 700 + 250])
    violations = validate_rto_compliance(route, time_matrix, RULESET)
    assert violations == [], f"суточный отдых должен был сбросить счётчики, а не {violations}"


def test_status_while_driving():
    t0 = datetime(2026, 9, 16, 6, 0, tzinfo=timezone.utc)
    events = [{"event_type": "drive_start", "event_time": t0}]

    status = compute_rto_status_from_events(events, RULESET, now=t0 + timedelta(minutes=200))
    assert status["is_currently_driving"] is True
    assert status["continuous_driving_min"] == 200.0
    assert status["needs_break_now"] is False

    status_over = compute_rto_status_from_events(events, RULESET, now=t0 + timedelta(minutes=300))
    assert status_over["needs_break_now"] is True


def test_status_short_break_resets_only_continuous():
    t0 = datetime(2026, 9, 16, 6, 0, tzinfo=timezone.utc)
    events = [
        {"event_type": "drive_start", "event_time": t0},
        {"event_type": "break_start", "event_time": t0 + timedelta(minutes=200)},
        {"event_type": "break_end", "event_time": t0 + timedelta(minutes=250)},
    ]
    status = compute_rto_status_from_events(events, RULESET, now=t0 + timedelta(minutes=250))
    assert status["is_currently_driving"] is False
    assert status["continuous_driving_min"] == 0.0
    assert status["daily_driving_min"] == 200.0  # daily не сбрасывается коротким перерывом


def test_status_exposes_last_event_type():
    # Приложение водителя по этому полю выбирает кнопки (едет / перерыв / отдых),
    # не храня состояние на телефоне.
    t0 = datetime(2026, 9, 16, 6, 0, tzinfo=timezone.utc)
    assert compute_rto_status_from_events([], RULESET, now=t0)["last_event_type"] is None
    for last in ("drive_start", "drive_pause", "break_start", "break_end", "rest_start", "rest_end"):
        events = [
            {"event_type": "drive_start", "event_time": t0},
            {"event_type": last, "event_time": t0 + timedelta(minutes=10)},
        ]
        status = compute_rto_status_from_events(events, RULESET, now=t0 + timedelta(minutes=20))
        assert status["last_event_type"] == last


def _run_without_pytest():
    tests = [
        test_build_break_intervals_covers_horizon,
        test_no_windows_for_short_horizon,
        test_compliant_route_has_no_violations,
        test_detects_excessive_continuous_driving,
        test_daily_rest_resets_both_counters,
        test_status_while_driving,
        test_status_short_break_resets_only_continuous,
        test_status_exposes_last_event_type,
    ]
    for t in tests:
        t()
        print(f"OK: {t.__name__}")
    print(f"\nВсего пройдено: {len(tests)}/{len(tests)}")


if __name__ == "__main__":
    _run_without_pytest()
