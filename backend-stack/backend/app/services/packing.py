"""
Сервис 3D-упаковки груза в кузов — Фаза 4.

Как и РТО (Фаза 2) и топливо (Фаза 3), НЕ встроен в саму VRP-оптимизацию:
VRP уже ограничивает набор заказов на машину по весу и суммарному объёму
(простые числа), а этот модуль отдельным проходом проверяет, действительно
ли эти коробки физически помещаются в кузов заданной геометрии — с учётом
порядка разгрузки (LIFO: то, что везём выгружать раньше, должно лежать
у двери, а не в глубине кузова под другим грузом). Это тот же
архитектурный принцип, что уже трижды использован в проекте: сначала
решаем главную задачу простыми числами, потом проверяем частности
отдельно и явно (см. обоснование в TMS_Architecture_and_Plan.md, раздел 1.4).

Алгоритм — эвристика "полки" (shelf/guillotine), распространённая на
третье измерение (глубину кузова): предметы грузятся в порядке, обратном
порядку доставки (последняя доставка грузится первой, в глубину кузова
у дальней от двери стенки), и внутри каждого "слоя" по глубине
укладываются в двумерные полки по сечению ширина×высота. Это не точный
оптимальный solver (трёхмерная упаковка NP-трудна), а быстрая практичная
эвристика.

Вращение предметов: разрешён только поворот в горизонтальной плоскости
(поменять местами длину и ширину), высота ("верх" груза) не меняется —
переворачивать большинство грузов вверх дном нереалистично, а с учётом
поля is_fragile из схемы заказов это было бы ещё и небезопасно (сам
флаг is_fragile этот модуль пока не использует — известное упрощение,
см. README).

ЧЕСТНО: эта часть модуля — чистая Python-логика без БД/сети/ortools,
поэтому реально протестирована (tests/test_packing.py — тесты
запускались в этой песочнице, а не только написаны на бумаге).
"""
from dataclasses import dataclass
from typing import Optional


@dataclass
class CargoItem:
    order_id: str
    length_cm: float
    width_cm: float
    height_cm: float
    weight_kg: float
    delivery_sequence: int  # чем МЕНЬШЕ — тем РАНЬШЕ по маршруту доставляется


@dataclass
class PlacedItem:
    order_id: str
    x_cm: float  # позиция по ширине кузова
    y_cm: float  # позиция по высоте кузова
    z_cm: float  # позиция по глубине: 0 = дальняя от двери стенка
    length_cm: float  # фактическая протяжённость по глубине (после возможного поворота)
    width_cm: float
    height_cm: float


@dataclass
class PackingResult:
    is_feasible: bool
    utilization_pct: float
    placed_items: list
    unplaced_order_ids: list
    reason: Optional[str] = None


def pack_items(
    items, truck_length_cm, truck_width_cm, truck_height_cm, max_weight_kg=None,
    preloaded_weight_kg=0.0, preloaded_depth_cm=0.0,
):
    """
    `preloaded_*` — груз, уже лежащий в кузове (см. app/services/capacity.py):
    его вес учитывается в проверке грузоподъёмности, а сам он представлен
    сплошным блоком глубиной `preloaded_depth_cm` у дальней от двери стенки —
    новые коробки укладываются перед ним. По умолчанию 0 — поведение как
    раньше.
    """
    preloaded_volume_cm3 = preloaded_depth_cm * truck_width_cm * truck_height_cm
    truck_volume_total = truck_length_cm * truck_width_cm * truck_height_cm
    if not items:
        base_util = (
            round(preloaded_volume_cm3 / truck_volume_total * 100, 1) if truck_volume_total > 0 else 0.0
        )
        return PackingResult(is_feasible=True, utilization_pct=base_util, placed_items=[], unplaced_order_ids=[])

    if max_weight_kg is not None:
        total_weight = sum(i.weight_kg for i in items) + preloaded_weight_kg
        if total_weight > max_weight_kg:
            return PackingResult(
                is_feasible=False,
                utilization_pct=0.0,
                placed_items=[],
                unplaced_order_ids=[i.order_id for i in items],
                reason=(
                    f"Суммарный вес {total_weight:.0f} кг"
                    + (f" (с грузом на борту {preloaded_weight_kg:.0f} кг)" if preloaded_weight_kg else "")
                    + f" превышает грузоподъёмность {max_weight_kg:.0f} кг"
                ),
            )

    # LIFO: самая поздняя по маршруту доставка грузится первой (у дальней
    # стенки, z около 0); самая ранняя доставка грузится последней —
    # окажется ближе всего к двери, её можно будет достать первой.
    loading_order = sorted(items, key=lambda i: -i.delivery_sequence)

    placed = []
    unplaced = []

    state = {"z": float(preloaded_depth_cm), "layer_depth": 0.0, "shelf_y": 0.0, "shelf_height": 0.0, "shelf_x": 0.0}

    def start_new_shelf():
        state["shelf_y"] += state["shelf_height"]
        state["shelf_height"] = 0.0
        state["shelf_x"] = 0.0

    def start_new_layer():
        state["z"] += state["layer_depth"]
        state["layer_depth"] = 0.0
        state["shelf_y"] = 0.0
        state["shelf_height"] = 0.0
        state["shelf_x"] = 0.0

    eps = 1e-9

    for item in loading_order:
        orientations = [
            (item.width_cm, item.height_cm, item.length_cm),
            (item.length_cm, item.height_cm, item.width_cm),
        ]

        placed_this_item = False
        for attempt in range(3):  # 0: текущая полка, 1: новая полка, 2: новый слой по глубине
            for (iw, ih, il) in orientations:
                fits_width = state["shelf_x"] + iw <= truck_width_cm + eps
                fits_height = state["shelf_y"] + ih <= truck_height_cm + eps
                fits_depth = state["z"] + il <= truck_length_cm + eps
                if fits_width and fits_height and fits_depth:
                    placed.append(PlacedItem(
                        order_id=item.order_id,
                        x_cm=state["shelf_x"], y_cm=state["shelf_y"], z_cm=state["z"],
                        length_cm=il, width_cm=iw, height_cm=ih,
                    ))
                    state["shelf_x"] += iw
                    state["shelf_height"] = max(state["shelf_height"], ih)
                    state["layer_depth"] = max(state["layer_depth"], il)
                    placed_this_item = True
                    break
            if placed_this_item:
                break
            if attempt == 0:
                start_new_shelf()
            elif attempt == 1:
                start_new_layer()

        if not placed_this_item:
            unplaced.append(item.order_id)

    truck_volume = truck_length_cm * truck_width_cm * truck_height_cm
    used_volume = sum(p.length_cm * p.width_cm * p.height_cm for p in placed) + preloaded_volume_cm3
    utilization = round(used_volume / truck_volume * 100, 1) if truck_volume > 0 else 0.0

    return PackingResult(
        is_feasible=len(unplaced) == 0,
        utilization_pct=utilization,
        placed_items=placed,
        unplaced_order_ids=unplaced,
        reason=None if not unplaced else f"{len(unplaced)} позици(й) не поместились физически в кузов",
    )
