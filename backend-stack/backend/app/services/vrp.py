"""
Ядро VRP-решения на OR-Tools (Фаза 1).

Сознательно не знает про БД и про OSRM — принимает уже готовые данные
(матрицы, спрос, окна) и возвращает абстрактную структуру решения.
Это специально сделано так, чтобы можно было протестировать эту
функцию на синтетических данных без поднятия Postgres/OSRM
(см. tests/test_vrp.py) — ровно то же соображение, что и в
vrp_optimizer.py из корневого пакета материалов проекта.

Машины стартуют и финишируют каждая в своей текущей позиции
(vehicle.current_location), а не в одном общем "депо" — это ближе к
реальности (машины стоят на разных стоянках) и не требует придумывать
несуществующий в схеме БД адрес центрального склада.

ЧЕСТНОЕ ПРЕДУПРЕЖДЕНИЕ: этот модуль написан и синтаксически проверен
(python -m py_compile) в песочнице без доступа в интернет, поэтому
пакет ortools нельзя было установить и фактически прогнать решение.
Блок с AddDisjunction (возможность "уронить" заказ целиком, если он
физически никуда не помещается) и блок с SetBreakIntervalsOfVehicle
(окна-подсказки для РТО-перерывов, см. app/services/rto.py) —
задокументированные официальные паттерны OR-Tools, но я не смог
прогнать их локально — при первом реальном использовании стоит
проверить на живых данных. РТО-окна — это именно подсказка модели, а
не гарантия; обязательную проверку соблюдения нормативов делает
app/services/rto.py::validate_rto_compliance() уже по готовому
маршруту (эта часть — чистая Python-логика и реально протестирована,
см. tests/test_rto.py).
"""
from dataclasses import dataclass
from typing import Optional

from ortools.constraint_solver import pywrapcp
from ortools.constraint_solver import routing_enums_pb2

EFFORT_TIME_LIMITS_SEC = {
    "instant": 2,
    "fast": 10,
    "balanced": 60,
    "thorough": 180,
}

# Настройки поиска по режиму — чистые данные (имена членов перечислений
# OR-Tools строкой), поэтому их можно проверить без установленного ortools
# (tests/test_vrp_effort.py). «instant» — режим «как в Яндекс»: без
# метаэвристики (GREEDY_DESCENT останавливается на первом же локальном
# оптимуме, а не работает до конца лимита времени) и со вставкой
# «дешевейший на каждом шаге» (PARALLEL_CHEAPEST_INSERTION — рекомендуемая
# стратегия для задач «забор→доставка»). Ответ приходит за секунды, но это
# НЕ оптимальный маршрут: качество заметно ниже, чем у остальных режимов.
# Остальные режимы работают как раньше (PATH_CHEAPEST_ARC +
# GUIDED_LOCAL_SEARCH до конца лимита времени).
SEARCH_STRATEGY_BY_EFFORT = {
    "instant": ("PARALLEL_CHEAPEST_INSERTION", "GREEDY_DESCENT"),
}
DEFAULT_SEARCH_STRATEGY = ("PATH_CHEAPEST_ARC", "GUIDED_LOCAL_SEARCH")


def search_settings_for_effort(effort: str) -> tuple:
    """(first_solution_strategy, local_search_metaheuristic, секунды) для режима."""
    first, meta = SEARCH_STRATEGY_BY_EFFORT.get(effort, DEFAULT_SEARCH_STRATEGY)
    return first, meta, EFFORT_TIME_LIMITS_SEC.get(effort, 60)

# Штраф за то, что заказ не попал ни в один маршрут в этом прогоне.
# Должен быть заметно больше любого правдоподобного выигрыша по
# расстоянию/времени, иначе решатель начнёт "отбрасывать" заказы
# просто чтобы срезать путь, а не только когда это единственный выход.
DROP_PENALTY = 1_000_000


@dataclass
class VrpNode:
    kind: str  # "vehicle_start_end" | "pickup" | "delivery"
    lat: float
    lon: float
    order_id: Optional[str] = None       # для pickup/delivery
    demand_weight: int = 0               # кг; на pickup +вес, на delivery -вес
    demand_volume_l: int = 0             # литры (объём_м3 * 1000); аналогично со знаком
    time_window: tuple = (0, 0)          # (открытие, закрытие) в минутах от planning_epoch


@dataclass
class VrpInput:
    nodes: list                          # list[VrpNode]
    time_matrix_min: list                # list[list[int]]
    distance_matrix_m: list              # list[list[int]]
    vehicle_capacity_weight: list        # list[int], кг, по числу машин
    vehicle_capacity_volume_l: list      # list[int], литры, по числу машин
    vehicle_starts: list                 # list[int] — индекс узла старта на машину
    vehicle_ends: list                   # list[int] — индекс узла финиша на машину
    pickup_delivery_pairs: list          # list[tuple[int, int]]
    horizon_min: int
    optimization_effort: str = "balanced"
    allow_drop: bool = True
    # list[list[tuple[start_min, start_max, duration_min]]] — по одному
    # списку окон-подсказок на каждую машину (см. app/services/rto.py,
    # build_break_intervals_for_horizon). None/пусто — РТО не учитывается
    # решателем вовсе (как в Фазе 1).
    break_windows_per_vehicle: Optional[list] = None


@dataclass
class VrpVehicleRoute:
    vehicle_index: int
    stop_node_indices: list   # включая старт и финиш
    arrival_min: list         # параллельно stop_node_indices


@dataclass
class VrpSolution:
    routes: list                        # list[VrpVehicleRoute]
    dropped_order_node_pairs: list      # list[tuple[pickup_idx, delivery_idx]]


def solve(vrp_input: VrpInput) -> Optional[VrpSolution]:
    num_nodes = len(vrp_input.nodes)
    num_vehicles = len(vrp_input.vehicle_starts)

    manager = pywrapcp.RoutingIndexManager(
        num_nodes, num_vehicles, vrp_input.vehicle_starts, vrp_input.vehicle_ends
    )
    routing = pywrapcp.RoutingModel(manager)

    def time_callback(from_index, to_index):
        from_node = manager.IndexToNode(from_index)
        to_node = manager.IndexToNode(to_index)
        return vrp_input.time_matrix_min[from_node][to_node]

    transit_callback_index = routing.RegisterTransitCallback(time_callback)
    routing.SetArcCostEvaluatorOfAllVehicles(transit_callback_index)

    routing.AddDimension(
        transit_callback_index,
        240,                     # slack: разрешённое ожидание на точке, мин
        vrp_input.horizon_min,   # горизонт планирования
        False,
        "Time",
    )
    time_dimension = routing.GetDimensionOrDie("Time")

    # Временные окна — только для pickup/delivery узлов. Узлы старта/финиша
    # машин НЕ зажимаем через NodeToIndex(): один и тот же внешний узел
    # используется у машины и как Start(), и как End(), а NodeToIndex()
    # для узлов, задействованных сразу в нескольких ролях, даёт
    # непредсказуемо один из внутренних индексов — можно случайно
    # зажать не тот. Дефолтный диапазон (0, horizon_min) из AddDimension
    # для машин и так корректен (машина может стартовать в любой момент
    # в пределах горизонта).
    for node_idx, node in enumerate(vrp_input.nodes):
        if node.kind == "vehicle_start_end":
            continue
        index = manager.NodeToIndex(node_idx)
        tw_open, tw_close = node.time_window
        time_dimension.CumulVar(index).SetRange(tw_open, tw_close)

    for v in range(num_vehicles):
        start_index = routing.Start(v)
        end_index = routing.End(v)
        routing.AddVariableMinimizedByFinalizer(time_dimension.CumulVar(start_index))
        routing.AddVariableMinimizedByFinalizer(time_dimension.CumulVar(end_index))

    def weight_callback(from_index):
        node = manager.IndexToNode(from_index)
        return vrp_input.nodes[node].demand_weight

    weight_cb_index = routing.RegisterUnaryTransitCallback(weight_callback)
    routing.AddDimensionWithVehicleCapacity(
        weight_cb_index, 0, vrp_input.vehicle_capacity_weight, True, "Weight"
    )

    def volume_callback(from_index):
        node = manager.IndexToNode(from_index)
        return vrp_input.nodes[node].demand_volume_l

    volume_cb_index = routing.RegisterUnaryTransitCallback(volume_callback)
    routing.AddDimensionWithVehicleCapacity(
        volume_cb_index, 0, vrp_input.vehicle_capacity_volume_l, True, "Volume"
    )

    for pickup_idx, delivery_idx in vrp_input.pickup_delivery_pairs:
        pickup_index = manager.NodeToIndex(pickup_idx)
        delivery_index = manager.NodeToIndex(delivery_idx)
        routing.AddPickupAndDelivery(pickup_index, delivery_index)
        routing.solver().Add(
            routing.VehicleVar(pickup_index) == routing.VehicleVar(delivery_index)
        )
        routing.solver().Add(
            time_dimension.CumulVar(pickup_index)
            <= time_dimension.CumulVar(delivery_index)
        )
        if vrp_input.allow_drop:
            # Официальный паттерн OR-Tools для "опциональных" пар
            # pickup+delivery: обе точки — в один disjunction с общим
            # штрафом, чтобы решатель мог уронить заказ только целиком
            # (не забрать без доставки и наоборот), если для него
            # физически нет места ни у одной машины.
            routing.AddDisjunction([pickup_index, delivery_index], DROP_PENALTY)

    if vrp_input.break_windows_per_vehicle:
        # РТО-окна как подсказка решателю (см. предупреждение в начале
        # модуля — это не гарантия соблюдения нормативов сама по себе,
        # окончательный контроль — validate_rto_compliance()).
        solver = routing.solver()
        node_visit_transit = {index: 0 for index in range(routing.Size())}
        for v in range(num_vehicles):
            if v >= len(vrp_input.break_windows_per_vehicle):
                continue
            windows = vrp_input.break_windows_per_vehicle[v]
            if not windows:
                continue
            intervals = [
                solver.FixedDurationIntervalVar(
                    start_min, start_max, duration, False, f"RTO break {v}-{i}"
                )
                for i, (start_min, start_max, duration) in enumerate(windows)
            ]
            time_dimension.SetBreakIntervalsOfVehicle(intervals, v, node_visit_transit)

    search_parameters = pywrapcp.DefaultRoutingSearchParameters()
    first_name, meta_name, time_limit = search_settings_for_effort(vrp_input.optimization_effort)
    search_parameters.first_solution_strategy = getattr(
        routing_enums_pb2.FirstSolutionStrategy, first_name
    )
    search_parameters.local_search_metaheuristic = getattr(
        routing_enums_pb2.LocalSearchMetaheuristic, meta_name
    )
    search_parameters.time_limit.FromSeconds(time_limit)

    solution = routing.SolveWithParameters(search_parameters)
    if solution is None:
        return None

    routes = []
    for v in range(num_vehicles):
        index = routing.Start(v)
        node_indices = []
        arrivals = []
        while not routing.IsEnd(index):
            node = manager.IndexToNode(index)
            node_indices.append(node)
            arrivals.append(solution.Min(time_dimension.CumulVar(index)))
            index = solution.Value(routing.NextVar(index))
        node = manager.IndexToNode(index)
        node_indices.append(node)
        arrivals.append(solution.Min(time_dimension.CumulVar(index)))
        routes.append(
            VrpVehicleRoute(vehicle_index=v, stop_node_indices=node_indices, arrival_min=arrivals)
        )

    dropped_pairs = []
    for pickup_idx, delivery_idx in vrp_input.pickup_delivery_pairs:
        pickup_index = manager.NodeToIndex(pickup_idx)
        if solution.Value(routing.NextVar(pickup_index)) == pickup_index:
            dropped_pairs.append((pickup_idx, delivery_idx))

    return VrpSolution(routes=routes, dropped_order_node_pairs=dropped_pairs)
