"""
vrp_optimizer.py
================
Базовый пример решения VRP (Vehicle Routing Problem) для системы планирования
маршрутов грузового транспорта.

Что демонстрирует:
  - несколько машин с разной вместимостью (вес И объём — два независимых
    измерения);
  - временные окна забора/доставки;
  - pickup & delivery: заказ сначала забирается, потом доставляется той же
    машиной, в правильном порядке;
  - параметр "думать дольше/тщательнее" (time_limit + метаэвристика) —
    именно та настройка, которая отвечает на требование "пусть хорошенько
    подумает, а не решает на скорую руку";
  - (опционально) обязательный перерыв водителя (РТО) как ограничение на
    измерении времени.

Требует: pip install ortools

ВАЖНО (честно предупреждаю): в песочнице, где готовился этот файл, нет
доступа в интернет, поэтому пакет ortools нельзя было установить и
фактически прогнать скрипт. Синтаксис файла проверен (python -m py_compile),
но сам решатель не запускался. Основной блок (CVRP + Pickup&Delivery +
временные окна + вместимость) — это стандартный, многократно
задокументированный паттерн OR-Tools, в его правильности я уверен.
Блок `add_rto_breaks()` использует более специфичный API break-интервалов —
его я явно пометил как экспериментальный и рекомендую проверить на
актуальной версии ortools у себя локально перед продакшен-использованием.

В проде:
  - data['time_matrix'] заменяется вызовом OSRM Table API
    (POST http://localhost:5000/table/v1/driving/lon1,lat1;lon2,lat2;...)
  - data['orders'] заполняется из таблицы `orders` в PostgreSQL
  - data['vehicle_capacities_*'] — из таблицы `vehicles`
  - data['rto_ruleset'] — из таблицы `rto_rulesets`
"""

import math

from ortools.constraint_solver import pywrapcp
from ortools.constraint_solver import routing_enums_pb2


def create_data_model():
    """Синтетические данные для демонстрации (4 заказа, 2 машины)."""
    data = {}

    # --- Координаты узлов (условная плоскость, км) ---
    # 0 = депо, далее пары (pickup, delivery) для заказов A..D
    data['locations'] = [
        (0, 0),    # 0  депо
        (5, 2),    # 1  A: pickup
        (12, 8),   # 2  A: delivery
        (3, 10),   # 3  B: pickup
        (9, 15),   # 4  B: delivery
        (15, 3),   # 5  C: pickup
        (18, 10),  # 6  C: delivery
        (7, 7),    # 7  D: pickup
        (14, 14),  # 8  D: delivery
    ]

    avg_speed_kmh = 50.0
    n = len(data['locations'])
    time_matrix = [[0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            xi, yi = data['locations'][i]
            xj, yj = data['locations'][j]
            dist_km = math.hypot(xj - xi, yj - yi)
            time_matrix[i][j] = round(dist_km / avg_speed_kmh * 60)  # минуты
    data['time_matrix'] = time_matrix

    # --- Заказы: (pickup_idx, delivery_idx, вес_кг, объём_м3) ---
    data['orders'] = [
        (1, 2, 800, 3.5),   # A
        (3, 4, 1200, 5.0),  # B
        (5, 6, 500, 2.0),   # C
        (7, 8, 1500, 6.0),  # D
    ]
    data['pickups_deliveries'] = [(p, d) for p, d, _, _ in data['orders']]

    # --- Спрос по весу/объёму на каждый узел (депо = 0) ---
    demand_weight = [0] * n
    demand_volume = [0.0] * n
    for p, d, w, v in data['orders']:
        demand_weight[p] = w
        demand_weight[d] = -w
        demand_volume[p] = v
        demand_volume[d] = -v
    data['demand_weight'] = demand_weight
    data['demand_volume'] = demand_volume

    # --- Временные окна, минуты от начала рабочего дня (0 = 08:00) ---
    data['time_windows'] = [
        (0, 600),    # 0 депо (рабочий день до 18:00)
        (0, 180),    # 1 A pickup
        (60, 300),   # 2 A delivery
        (0, 240),    # 3 B pickup
        (120, 400),  # 4 B delivery
        (30, 200),   # 5 C pickup
        (150, 450),  # 6 C delivery
        (0, 150),    # 7 D pickup
        (90, 350),   # 8 D delivery
    ]

    # --- Машины ---
    data['num_vehicles'] = 2
    data['depot'] = 0
    data['vehicle_capacities_weight'] = [3000, 2000]  # кг
    data['vehicle_capacities_volume'] = [12.0, 8.0]   # м3

    # --- Норматив РТО (для экспериментального блока breaks) ---
    data['rto_ruleset'] = {
        'max_continuous_driving_min': 270,  # 4.5 часа
        'min_short_break_min': 45,
    }

    return data


def add_rto_breaks(routing, data, time_dimension):
    """
    ЭКСПЕРИМЕНТАЛЬНЫЙ блок: обязательный перерыв водителя (РТО).

    Паттерн взят из официальных примеров OR-Tools "Vehicle Routing Problem
    with Breaks": на каждую машину заводится интервал фиксированной
    длительности (например 45 минут), который решатель обязан вставить
    где-то в разрешённом окне маршрута (не позже max_continuous_driving_min
    минут от старта).

    НЕ протестировано в этой песочнице (нет интернета, чтобы поставить
    ortools) — перед продакшен-использованием прогнать локально и
    свериться с документацией установленной у вас версии OR-Tools.
    """
    solver = routing.solver()
    # Время "обслуживания" в каждом узле (для простоты считаем 0 —
    # в проде сюда можно подставить время погрузки/разгрузки).
    node_visit_transit = {index: 0 for index in range(routing.Size())}

    for vehicle_id in range(data['num_vehicles']):
        break_interval = solver.FixedDurationIntervalVar(
            0,                                              # earliest start
            data['rto_ruleset']['max_continuous_driving_min'],  # latest start
            data['rto_ruleset']['min_short_break_min'],      # длительность
            False,                                           # обязателен
            f'RTO break vehicle {vehicle_id}')
        time_dimension.SetBreakIntervalsOfVehicle(
            [break_interval], vehicle_id, node_visit_transit)


def print_solution(data, manager, routing, solution, time_dimension):
    total_time = 0
    for vehicle_id in range(data['num_vehicles']):
        index = routing.Start(vehicle_id)
        plan = f"Маршрут машины {vehicle_id}:\n"
        while not routing.IsEnd(index):
            node = manager.IndexToNode(index)
            time_var = time_dimension.CumulVar(index)
            plan += f"  узел {node} | прибытие ~{solution.Min(time_var)} мин от начала дня\n"
            index = solution.Value(routing.NextVar(index))
        node = manager.IndexToNode(index)
        time_var = time_dimension.CumulVar(index)
        plan += f"  узел {node} (возврат на депо) | ~{solution.Min(time_var)} мин\n"
        print(plan)
        total_time += solution.Min(time_var)
    print(f"Суммарное время всех машин: {total_time} мин")


def main(enable_rto_breaks: bool = False, time_limit_seconds: int = 30):
    data = create_data_model()

    manager = pywrapcp.RoutingIndexManager(
        len(data['time_matrix']), data['num_vehicles'], data['depot'])
    routing = pywrapcp.RoutingModel(manager)

    # --- Время как коллбэк стоимости проезда ---
    def time_callback(from_index, to_index):
        from_node = manager.IndexToNode(from_index)
        to_node = manager.IndexToNode(to_index)
        return data['time_matrix'][from_node][to_node]

    transit_callback_index = routing.RegisterTransitCallback(time_callback)
    routing.SetArcCostEvaluatorOfAllVehicles(transit_callback_index)

    routing.AddDimension(
        transit_callback_index,
        60,     # slack: разрешённое ожидание на точке, мин
        1440,   # горизонт: максимум минут на маршрут (сутки)
        False,  # не обнулять cumul на старте у каждой машины
        'Time')
    time_dimension = routing.GetDimensionOrDie('Time')

    # Временные окна для каждого узла
    for node, (tw_open, tw_close) in enumerate(data['time_windows']):
        index = manager.NodeToIndex(node)
        time_dimension.CumulVar(index).SetRange(tw_open, tw_close)

    # Временные окна для старта/финиша каждой машины (по депо)
    depot_window = data['time_windows'][data['depot']]
    for vehicle_id in range(data['num_vehicles']):
        start_index = routing.Start(vehicle_id)
        end_index = routing.End(vehicle_id)
        time_dimension.CumulVar(start_index).SetRange(*depot_window)
        time_dimension.CumulVar(end_index).SetRange(*depot_window)
        routing.AddVariableMinimizedByFinalizer(
            time_dimension.CumulVar(start_index))
        routing.AddVariableMinimizedByFinalizer(
            time_dimension.CumulVar(end_index))

    # --- Вместимость по весу ---
    def weight_callback(from_index):
        node = manager.IndexToNode(from_index)
        return data['demand_weight'][node]

    weight_callback_index = routing.RegisterUnaryTransitCallback(weight_callback)
    routing.AddDimensionWithVehicleCapacity(
        weight_callback_index, 0,
        data['vehicle_capacities_weight'], True, 'Weight')

    # --- Вместимость по объёму (переводим м3 в литры, чтобы остаться в int) ---
    def volume_callback(from_index):
        node = manager.IndexToNode(from_index)
        return int(data['demand_volume'][node] * 1000)

    volume_callback_index = routing.RegisterUnaryTransitCallback(volume_callback)
    routing.AddDimensionWithVehicleCapacity(
        volume_callback_index, 0,
        [int(v * 1000) for v in data['vehicle_capacities_volume']],
        True, 'Volume')

    # --- Pickup & Delivery: одна машина, забор строго до доставки ---
    for pickup_node, delivery_node in data['pickups_deliveries']:
        pickup_index = manager.NodeToIndex(pickup_node)
        delivery_index = manager.NodeToIndex(delivery_node)
        routing.AddPickupAndDelivery(pickup_index, delivery_index)
        routing.solver().Add(
            routing.VehicleVar(pickup_index) == routing.VehicleVar(delivery_index))
        routing.solver().Add(
            time_dimension.CumulVar(pickup_index)
            <= time_dimension.CumulVar(delivery_index))

    if enable_rto_breaks:
        add_rto_breaks(routing, data, time_dimension)

    # --- Параметры поиска ---
    # time_limit — это и есть рычаг "думать быстро" vs "думать тщательно".
    search_parameters = pywrapcp.DefaultRoutingSearchParameters()
    search_parameters.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC)
    search_parameters.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH)
    search_parameters.time_limit.FromSeconds(time_limit_seconds)

    solution = routing.SolveWithParameters(search_parameters)

    if solution:
        print_solution(data, manager, routing, solution, time_dimension)
    else:
        print("Решение не найдено — проверьте окна времени/вместимость "
              "или увеличьте time_limit_seconds.")


if __name__ == '__main__':
    # enable_rto_breaks=True включает экспериментальный блок РТО-перерывов
    main(enable_rto_breaks=False, time_limit_seconds=30)
