"""
Тесты частичной загрузки машины: app/services/capacity.py и параметры
предзагрузки в app/services/packing.py::pack_items — чистая логика, без БД.
Запуск: cd backend && python3 tests/test_capacity.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.capacity import (  # noqa: E402
    onboard_block_depth_cm,
    onboard_load_error,
    remaining_capacity,
    vehicle_max_volume_l,
)
from app.services.packing import CargoItem, pack_items  # noqa: E402


def test_vehicle_max_volume_l():
    assert vehicle_max_volume_l(1360, 245, 270) == 89964  # 13.6 * 2.45 * 2.7 м³ ≈ 89.96 м³ (вниз)


def test_remaining_capacity_half_loaded():
    # Кузов заполнен наполовину: и по весу, и по объёму.
    w, v = remaining_capacity(20000, 10000, 90000, 45.0)
    assert (w, v) == (10000, 45000)


def test_remaining_capacity_never_negative_and_rounds_down():
    assert remaining_capacity(1000, 1500, 1000, 5.0) == (0, 0)
    assert remaining_capacity(1000.9, 0.5, 1000, 0.0) == (1000, 1000)  # 1000.4 → 1000


def test_remaining_capacity_zero_onboard_is_unchanged():
    assert remaining_capacity(20000, 0, 89964, 0) == (20000, 89964)


def test_onboard_block_depth_cm():
    # 30 м³ на сечении 2.45 × 2.7 м → блок ≈ 453.5 см глубиной
    d = onboard_block_depth_cm(30.0, 245, 270)
    assert abs(d - 30 * 1_000_000 / (245 * 270)) < 1e-6
    assert onboard_block_depth_cm(0, 245, 270) == 0.0
    assert onboard_block_depth_cm(5, 0, 270) == 0.0


def test_onboard_load_error():
    assert onboard_load_error(0, 0, 20000, 90) is None
    assert onboard_load_error(20000, 90, 20000, 90) is None  # ровно впритык допустимо
    assert "отрицательными" in onboard_load_error(-1, 0, 20000, 90)
    assert "грузоподъёмности" in onboard_load_error(20001, 0, 20000, 90)
    assert "вместимости" in onboard_load_error(0, 90.1, 20000, 90)


def _item(oid, seq, l=100, w=100, h=100, kg=100):
    return CargoItem(order_id=oid, length_cm=l, width_cm=w, height_cm=h, weight_kg=kg, delivery_sequence=seq)


def test_pack_default_behaviour_unchanged():
    r = pack_items([_item("a", 1)], 400, 200, 200, max_weight_kg=1000)
    assert r.is_feasible and r.placed_items[0].z_cm == 0.0


def test_pack_places_new_boxes_in_front_of_preloaded_block():
    r = pack_items([_item("a", 1)], 400, 200, 200, max_weight_kg=1000, preloaded_depth_cm=150)
    assert r.is_feasible
    assert r.placed_items[0].z_cm == 150.0  # начинается сразу за блоком, а не с нуля


def test_pack_rejects_when_preloaded_leaves_no_room():
    # Блок занял 350 из 400 см; коробка глубиной 100 см уже не помещается.
    r = pack_items([_item("a", 1)], 400, 200, 200, max_weight_kg=1000, preloaded_depth_cm=350)
    assert not r.is_feasible and r.unplaced_order_ids == ["a"]


def test_pack_weight_check_includes_preloaded_weight():
    ok = pack_items([_item("a", 1, kg=400)], 400, 200, 200, max_weight_kg=1000, preloaded_weight_kg=500)
    assert ok.is_feasible
    bad = pack_items([_item("a", 1, kg=600)], 400, 200, 200, max_weight_kg=1000, preloaded_weight_kg=500)
    assert not bad.is_feasible and "с грузом на борту" in bad.reason


def test_pack_utilization_counts_preloaded_volume():
    # Кузов 400×200×200; блок 200 см глубиной = ровно половина объёма.
    r = pack_items([], 400, 200, 200, preloaded_depth_cm=200)
    assert r.utilization_pct == 50.0
    r2 = pack_items([_item("a", 1, l=100, w=200, h=200)], 400, 200, 200, preloaded_depth_cm=200)
    assert r2.utilization_pct == 75.0  # 50% на борту + 25% новая коробка


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
