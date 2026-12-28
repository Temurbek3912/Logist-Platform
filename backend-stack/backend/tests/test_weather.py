"""
Юнит-тесты app/services/weather.py — только для compute_speed_factor() и
map_weather_code_to_condition(), единственных частей этого модуля без
зависимости от БД/сети. Реально прогонялись в этой песочнице (см.
README.md — в отличие от adjust_route_for_weather(), завязанной на живой
Postgres и Open-Meteo).

Запуск: cd backend && python3 tests/test_weather.py
(или: pytest tests/test_weather.py -v)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.weather import (  # noqa: E402
    compute_speed_factor,
    map_weather_code_to_condition,
)


def test_clear_weather_no_slowdown():
    assert compute_speed_factor("clear") == 1.0


def test_clear_weather_ignores_precipitation_field():
    # Условие "clear" не должно замедлять маршрут, даже если по ошибке
    # передали ненулевые осадки/ветер — сначала смотрим на condition.
    assert compute_speed_factor("clear", precipitation_mm=5.0, wind_speed_ms=25.0) == 1.0


def test_light_rain_mild_slowdown():
    factor = compute_speed_factor("rain", precipitation_mm=1.0)
    assert factor == 0.9


def test_heavy_rain_stronger_slowdown():
    factor = compute_speed_factor("rain", precipitation_mm=10.0)
    assert factor == 0.6


def test_rain_thresholds_are_inclusive_boundaries():
    # Ровно на границе (2.5 мм/ч) должен применяться коэффициент "лёгкого"
    # дождя, а не следующей ступени — проверяем строгое <= в реализации.
    assert compute_speed_factor("rain", precipitation_mm=2.5) == 0.9


def test_heavy_snow_slowdown():
    factor = compute_speed_factor("snow", precipitation_mm=6.0)
    assert factor == 0.4


def test_ice_is_fixed_low_factor_regardless_of_precipitation():
    assert compute_speed_factor("ice", precipitation_mm=0.0) == 0.5
    assert compute_speed_factor("ice", precipitation_mm=50.0) == 0.5


def test_fog_depends_on_visibility():
    assert compute_speed_factor("fog", visibility_m=50) == 0.5
    assert compute_speed_factor("fog", visibility_m=1000) == 0.85


def test_fog_without_visibility_data_falls_back_to_mildest_bucket():
    # Некоторые тарифные планы Open-Meteo не отдают visibility почасово —
    # get_weather_at() в этом случае передаст visibility_m=None.
    assert compute_speed_factor("fog", visibility_m=None) == 0.85


def test_storm_with_high_wind_gets_extra_penalty():
    normal = compute_speed_factor("storm", wind_speed_ms=5.0)
    windy = compute_speed_factor("storm", wind_speed_ms=25.0)
    assert normal == 0.5
    assert windy == round(0.5 * 0.9, 2)
    assert windy < normal


def test_unknown_condition_treated_as_clear():
    assert compute_speed_factor("something_unexpected") == 1.0


def test_map_code_clear():
    assert map_weather_code_to_condition(0) == "clear"
    assert map_weather_code_to_condition(2) == "clear"  # переменная облачность


def test_map_code_rain():
    assert map_weather_code_to_condition(61) == "rain"
    assert map_weather_code_to_condition(80) == "rain"


def test_map_code_snow():
    assert map_weather_code_to_condition(73) == "snow"
    assert map_weather_code_to_condition(85) == "snow"


def test_map_code_ice():
    assert map_weather_code_to_condition(56) == "ice"
    assert map_weather_code_to_condition(67) == "ice"


def test_map_code_fog():
    assert map_weather_code_to_condition(45) == "fog"


def test_map_code_storm():
    assert map_weather_code_to_condition(95) == "storm"
    assert map_weather_code_to_condition(99) == "storm"


def test_map_unknown_code_defaults_to_clear():
    assert map_weather_code_to_condition(3) == "clear"  # пасмурно, но без осадков


def _run_without_pytest():
    tests = [
        test_clear_weather_no_slowdown,
        test_clear_weather_ignores_precipitation_field,
        test_light_rain_mild_slowdown,
        test_heavy_rain_stronger_slowdown,
        test_rain_thresholds_are_inclusive_boundaries,
        test_heavy_snow_slowdown,
        test_ice_is_fixed_low_factor_regardless_of_precipitation,
        test_fog_depends_on_visibility,
        test_fog_without_visibility_data_falls_back_to_mildest_bucket,
        test_storm_with_high_wind_gets_extra_penalty,
        test_unknown_condition_treated_as_clear,
        test_map_code_clear,
        test_map_code_rain,
        test_map_code_snow,
        test_map_code_ice,
        test_map_code_fog,
        test_map_code_storm,
        test_map_unknown_code_defaults_to_clear,
    ]
    for t in tests:
        t()
        print(f"OK: {t.__name__}")
    print(f"\nВсего пройдено: {len(tests)}/{len(tests)}")


if __name__ == "__main__":
    _run_without_pytest()
