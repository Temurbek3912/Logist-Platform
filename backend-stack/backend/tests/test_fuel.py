"""
Юнит-тесты app/services/fuel.py — только для find_first_low_fuel_stop(),
единственной части этого модуля без зависимости от БД/OSRM. Реально
прогонялись в этой песочнице (см. README.md — в отличие от кода,
завязанного на ortools или живые Postgres/OSRM-соединения).

Запуск: cd backend && python3 tests/test_fuel.py
(или: pytest tests/test_fuel.py -v)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.fuel import find_first_low_fuel_stop  # noqa: E402


def test_enough_fuel_for_whole_route():
    stops = [
        {"id": "a", "stop_type": "depot"},
        {"id": "b", "stop_type": "pickup"},
        {"id": "c", "stop_type": "delivery"},
    ]
    distances = {"a": 100, "b": 100}  # км
    result = find_first_low_fuel_stop(
        stops, distances,
        start_fuel_liters=200, tank_liters=400,
        consumption_l_100km=30, safety_margin_l=20,
    )
    assert result is None


def test_detects_shortage_before_second_leg():
    stops = [
        {"id": "a", "stop_type": "depot"},
        {"id": "b", "stop_type": "pickup"},
        {"id": "c", "stop_type": "delivery"},
    ]
    distances = {"a": 100, "b": 100}
    result = find_first_low_fuel_stop(
        stops, distances,
        start_fuel_liters=50, tank_liters=400,
        consumption_l_100km=30, safety_margin_l=20,
    )
    # леги: a->b нужно 30л, 50-30=20>=20 (впритык, но ок), остаток 20
    #       b->c нужно 30л, 20-30=-10<20 -> нехватка обнаружена перед этим перегоном
    assert result is not None
    assert result["id"] == "b"


def test_refuel_stop_resets_tank():
    stops = [
        {"id": "a", "stop_type": "depot"},
        {"id": "r", "stop_type": "refuel"},
        {"id": "b", "stop_type": "pickup"},
        {"id": "c", "stop_type": "delivery"},
    ]
    distances = {"a": 50, "r": 100, "b": 100}
    result = find_first_low_fuel_stop(
        stops, distances,
        start_fuel_liters=60, tank_liters=400,
        consumption_l_100km=30, safety_margin_l=20,
    )
    # без заправки на 'r' топлива бы не хватило (60-15=45, 45-30=15<20 на b->c);
    # но 'r' сбрасывает бак до 400 -> дальше топлива с большим запасом
    assert result is None


def test_ignores_stops_without_outgoing_segment():
    # Последняя точка маршрута не имеет исходящего перегона — не должна
    # ломать проверку, даже если её нет в distances.
    stops = [
        {"id": "a", "stop_type": "depot"},
        {"id": "b", "stop_type": "delivery"},
    ]
    distances = {"a": 50}
    result = find_first_low_fuel_stop(
        stops, distances,
        start_fuel_liters=100, tank_liters=400,
        consumption_l_100km=30, safety_margin_l=20,
    )
    assert result is None


def _run_without_pytest():
    tests = [
        test_enough_fuel_for_whole_route,
        test_detects_shortage_before_second_leg,
        test_refuel_stop_resets_tank,
        test_ignores_stops_without_outgoing_segment,
    ]
    for t in tests:
        t()
        print(f"OK: {t.__name__}")
    print(f"\nВсего пройдено: {len(tests)}/{len(tests)}")


if __name__ == "__main__":
    _run_without_pytest()
