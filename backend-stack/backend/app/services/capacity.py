"""
Частичная загрузка машины — чистая логика (без БД/fastapi/ortools, поэтому
реально тестируется: tests/test_capacity.py).

Модель. У машины есть `onboard_weight_kg` и `onboard_volume_m3` — груз, который
УЖЕ лежит в кузове к моменту планирования. Он считается остающимся на борту
весь маршрут (консервативно: мы не знаем, где его будут выгружать), поэтому:
  * решателю (VRP) отдаётся остаточная ёмкость — максимум минус то, что уже
    на борту, по весу и по объёму;
  * при 3D-укладке груз на борту представлен сплошным блоком у дальней от
    двери стенки на всё сечение кузова (глубина считается из его объёма —
    onboard_block_depth_cm), новые коробки укладываются перед ним. Это
    приближение: реальная форма и расположение груза на борту неизвестны.
"""
from typing import Optional


def vehicle_max_volume_l(length_cm, width_cm, height_cm) -> int:
    """Вместимость кузова в литрах (целое, округление вниз — в безопасную сторону)."""
    return int((length_cm / 100) * (width_cm / 100) * (height_cm / 100) * 1000)


def remaining_capacity(
    max_weight_kg, onboard_weight_kg, max_volume_l, onboard_volume_m3
) -> tuple[int, int]:
    """
    (свободный вес в кг, свободный объём в литрах) — целые, не меньше нуля,
    округление вниз. Именно эти числа идут в VrpInput как ёмкость машины.
    """
    free_weight = max(0, int(float(max_weight_kg) - float(onboard_weight_kg)))
    free_volume = max(0, int(float(max_volume_l) - float(onboard_volume_m3) * 1000))
    return free_weight, free_volume


def onboard_block_depth_cm(onboard_volume_m3, width_cm, height_cm) -> float:
    """
    Глубина сплошного блока «груз на борту» (см) на всё сечение кузова:
    объём / (ширина × высота). 0, если нечего или размеры некорректны.
    """
    if not onboard_volume_m3 or onboard_volume_m3 <= 0 or width_cm <= 0 or height_cm <= 0:
        return 0.0
    return float(onboard_volume_m3) * 1_000_000 / (float(width_cm) * float(height_cm))


def onboard_load_error(
    onboard_weight_kg, onboard_volume_m3, max_weight_kg, max_volume_m3
) -> Optional[str]:
    """Текст ошибки (для 422) или None, если груз на борту допустим."""
    if onboard_weight_kg < 0 or onboard_volume_m3 < 0:
        return "Вес и объём груза на борту не могут быть отрицательными"
    if onboard_weight_kg > max_weight_kg:
        return "Вес груза на борту больше грузоподъёмности машины"
    if onboard_volume_m3 > max_volume_m3:
        return "Объём груза на борту больше вместимости кузова"
    return None
