"""
Юнит-тесты ядра VRP на синтетических данных — не требуют Postgres/OSRM,
только пакет ortools (см. requirements.txt).

Запуск: cd backend && pytest tests/test_vrp.py -v

ЧЕСТНОЕ ПРЕДУПРЕЖДЕНИЕ: эти тесты написаны, но не запускались — в
песочнице, где готовился проект, нет интернета, чтобы поставить
ortools. Логика проверена вручную построчно; прогоните `pytest`
локально перед тем, как полагаться на зелёный статус.
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.vrp import VrpInput, VrpNode, solve  # noqa: E402


def _time_matrix(coords, speed_kmh: float = 50.0):
    n = len(coords)
    matrix = [[0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            (xi, yi), (xj, yj) = coords[i], coords[j]
            dist_km = math.hypot(xj - xi, yj - yi)
            matrix[i][j] = round(dist_km / speed_kmh * 60)
    return matrix


def _distance_matrix(coords):
    n = len(coords)
    matrix = [[0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            (xi, yi), (xj, yj) = coords[i], coords[j]
            matrix[i][j] = round(math.hypot(xj - xi, yj - yi) * 1000)
    return matrix


def _build_basic_case() -> VrpInput:
    """1 машина, 2 заказа (A и B) — оба физически должны поместиться."""
    coords = [
        (0, 0),  # 0 машина (старт = финиш)
        (2, 1),  # 1 pickup A
        (5, 4),  # 2 delivery A
        (1, 3),  # 3 pickup B
        (4, 6),  # 4 delivery B
    ]
    nodes = [
        VrpNode(kind="vehicle_start_end", lat=coords[0][1], lon=coords[0][0]),
        VrpNode(
            kind="pickup", lat=coords[1][1], lon=coords[1][0], order_id="A",
            demand_weight=500, demand_volume_l=2000, time_window=(0, 120),
        ),
        VrpNode(
            kind="delivery", lat=coords[2][1], lon=coords[2][0], order_id="A",
            demand_weight=-500, demand_volume_l=-2000, time_window=(0, 300),
        ),
        VrpNode(
            kind="pickup", lat=coords[3][1], lon=coords[3][0], order_id="B",
            demand_weight=300, demand_volume_l=1000, time_window=(0, 120),
        ),
        VrpNode(
            kind="delivery", lat=coords[4][1], lon=coords[4][0], order_id="B",
            demand_weight=-300, demand_volume_l=-1000, time_window=(0, 300),
        ),
    ]
    return VrpInput(
        nodes=nodes,
        time_matrix_min=_time_matrix(coords),
        distance_matrix_m=_distance_matrix(coords),
        vehicle_capacity_weight=[2000],
        vehicle_capacity_volume_l=[10000],
        vehicle_starts=[0],
        vehicle_ends=[0],
        pickup_delivery_pairs=[(1, 2), (3, 4)],
        horizon_min=480,
        optimization_effort="fast",
    )


def test_finds_a_solution():
    solution = solve(_build_basic_case())
    assert solution is not None
    assert len(solution.dropped_order_node_pairs) == 0


def test_respects_capacity():
    vrp_input = _build_basic_case()
    solution = solve(vrp_input)
    assert solution is not None

    for vroute in solution.routes:
        load = 0
        for node_idx in vroute.stop_node_indices:
            load += vrp_input.nodes[node_idx].demand_weight
            assert load <= vrp_input.vehicle_capacity_weight[vroute.vehicle_index]
            assert load >= 0


def test_respects_time_windows():
    vrp_input = _build_basic_case()
    solution = solve(vrp_input)
    assert solution is not None

    for vroute in solution.routes:
        for node_idx, arrival in zip(vroute.stop_node_indices, vroute.arrival_min):
            node = vrp_input.nodes[node_idx]
            if node.kind == "vehicle_start_end":
                continue
            tw_open, tw_close = node.time_window
            assert tw_open <= arrival <= tw_close


def test_drops_infeasible_order_instead_of_failing():
    """
    Заказ C весит больше, чем вмещает единственная машина, — по весу его
    физически нельзя обслужить. Решение всё равно должно найтись (для A
    и B), просто без заказа C, а не провалиться целиком.
    """
    vrp_input = _build_basic_case()
    vrp_input.nodes.append(
        VrpNode(
            kind="pickup", lat=9, lon=9, order_id="C",
            demand_weight=100_000, demand_volume_l=1, time_window=(0, 120),
        )
    )
    vrp_input.nodes.append(
        VrpNode(
            kind="delivery", lat=1, lon=9, order_id="C",
            demand_weight=-100_000, demand_volume_l=-1, time_window=(0, 300),
        )
    )
    coords = [(node.lon, node.lat) for node in vrp_input.nodes]
    vrp_input.time_matrix_min = _time_matrix(coords)
    vrp_input.distance_matrix_m = _distance_matrix(coords)
    n = len(vrp_input.nodes)
    vrp_input.pickup_delivery_pairs.append((n - 2, n - 1))

    solution = solve(vrp_input)
    assert solution is not None
    dropped_orders = {
        vrp_input.nodes[p_idx].order_id for p_idx, _ in solution.dropped_order_node_pairs
    }
    assert "C" in dropped_orders
