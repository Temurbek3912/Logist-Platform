"""
Юнит-тесты app/services/packing.py — чистая Python-логика без БД/сети,
реально прогонялась в этой песочнице (в отличие от кода, завязанного на
ortools или живые Postgres/OSRM-соединения — см. README.md).

Запуск: cd backend && python3 tests/test_packing.py
(или: pytest tests/test_packing.py -v)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.packing import CargoItem, pack_items  # noqa: E402


def test_four_equal_boxes_fill_one_cross_section():
    # Кузов 400x200x200, 4 коробки 100x100x100 — должны улечься в один
    # слой по глубине (2x2 по сечению), не расходуя весь кузов.
    items = [
        CargoItem(order_id=f"o{i}", length_cm=100, width_cm=100, height_cm=100,
                  weight_kg=200, delivery_sequence=1)
        for i in range(4)
    ]
    result = pack_items(items, truck_length_cm=400, truck_width_cm=200,
                         truck_height_cm=200, max_weight_kg=2000)
    assert result.is_feasible
    assert len(result.placed_items) == 4
    assert result.unplaced_order_ids == []
    # Объём: 4 * 100^3 / (400*200*200) = 4 000 000 / 16 000 000 = 25%
    assert abs(result.utilization_pct - 25.0) < 0.1
    # Все 4 должны поместиться в один слой по глубине (z < 100 у всех)
    assert all(p.z_cm < 100 for p in result.placed_items)


def test_overweight_is_infeasible_without_placing_anything():
    items = [
        CargoItem(order_id="heavy1", length_cm=100, width_cm=100, height_cm=100,
                  weight_kg=15000, delivery_sequence=1),
        CargoItem(order_id="heavy2", length_cm=100, width_cm=100, height_cm=100,
                  weight_kg=10000, delivery_sequence=2),
    ]
    result = pack_items(items, truck_length_cm=1000, truck_width_cm=250,
                         truck_height_cm=250, max_weight_kg=20000)
    assert not result.is_feasible
    assert result.placed_items == []
    assert set(result.unplaced_order_ids) == {"heavy1", "heavy2"}
    assert "вес" in result.reason.lower()


def test_lifo_order_places_last_delivery_closest_to_back_wall():
    # Два предмета крупнее половины ширины кузова -- физически не влезут
    # рядом, окажутся в разных слоях по глубине. Заказ с более ПОЗДНЕЙ
    # доставкой (delivery_sequence больше) должен оказаться БЛИЖЕ к
    # дальней стенке (меньший z) -- его грузят первым.
    items = [
        CargoItem(order_id="delivered_first", length_cm=150, width_cm=150, height_cm=150,
                  weight_kg=500, delivery_sequence=1),
        CargoItem(order_id="delivered_last", length_cm=150, width_cm=150, height_cm=150,
                  weight_kg=500, delivery_sequence=2),
    ]
    result = pack_items(items, truck_length_cm=400, truck_width_cm=200,
                         truck_height_cm=200, max_weight_kg=2000)
    assert result.is_feasible
    by_id = {p.order_id: p for p in result.placed_items}
    assert by_id["delivered_last"].z_cm < by_id["delivered_first"].z_cm


def test_too_much_cargo_reports_unplaced_items():
    # Кузов заведомо мал для такого количества груза по длине.
    items = [
        CargoItem(order_id=f"o{i}", length_cm=150, width_cm=150, height_cm=150,
                  weight_kg=300, delivery_sequence=i)
        for i in range(10)
    ]
    result = pack_items(items, truck_length_cm=300, truck_width_cm=160,
                         truck_height_cm=160, max_weight_kg=10000)
    assert not result.is_feasible
    assert len(result.unplaced_order_ids) > 0
    assert len(result.placed_items) + len(result.unplaced_order_ids) == 10


def test_empty_cargo_is_trivially_feasible():
    result = pack_items([], truck_length_cm=1000, truck_width_cm=250, truck_height_cm=250)
    assert result.is_feasible
    assert result.utilization_pct == 0.0


def _run_without_pytest():
    tests = [
        test_four_equal_boxes_fill_one_cross_section,
        test_overweight_is_infeasible_without_placing_anything,
        test_lifo_order_places_last_delivery_closest_to_back_wall,
        test_too_much_cargo_reports_unplaced_items,
        test_empty_cargo_is_trivially_feasible,
    ]
    for t in tests:
        t()
        print(f"OK: {t.__name__}")
    print(f"\nВсего пройдено: {len(tests)}/{len(tests)}")


if __name__ == "__main__":
    _run_without_pytest()
