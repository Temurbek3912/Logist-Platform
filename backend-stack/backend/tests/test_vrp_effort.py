"""
Настройки поиска по режимам расчёта (app/services/vrp.py::search_settings_for_effort)
— чистые данные, без ortools. Сам решатель здесь НЕ запускается (ortools в
песочнице нет), поэтому проверяется только выбор параметров, а не скорость и
качество маршрута.
Запуск: cd backend && python3 tests/test_vrp_effort.py
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_module_parts():
    # vrp.py импортирует ortools на верхнем уровне — достаём только нужные
    # константы и функцию из реального исходника через ast.
    src = (ROOT / "app" / "services" / "vrp.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    wanted = {"EFFORT_TIME_LIMITS_SEC", "SEARCH_STRATEGY_BY_EFFORT", "DEFAULT_SEARCH_STRATEGY",
              "search_settings_for_effort"}
    nodes = []
    for n in tree.body:
        if isinstance(n, ast.Assign) and any(getattr(t, "id", None) in wanted for t in n.targets):
            nodes.append(n)
        elif isinstance(n, ast.FunctionDef) and n.name in wanted:
            nodes.append(n)
    ns = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "vrp.py", "exec"), ns)
    return ns


def test_instant_is_fast_and_stops_at_first_local_optimum():
    ns = load_module_parts()
    first, meta, seconds = ns["search_settings_for_effort"]("instant")
    assert meta == "GREEDY_DESCENT" and first == "PARALLEL_CHEAPEST_INSERTION"
    assert seconds <= 2


def test_other_modes_keep_previous_behaviour():
    ns = load_module_parts()
    for effort, seconds in (("fast", 10), ("balanced", 60), ("thorough", 180)):
        assert ns["search_settings_for_effort"](effort) == ("PATH_CHEAPEST_ARC", "GUIDED_LOCAL_SEARCH", seconds)


def test_unknown_effort_falls_back_like_before():
    ns = load_module_parts()
    assert ns["search_settings_for_effort"]("нечто") == ("PATH_CHEAPEST_ARC", "GUIDED_LOCAL_SEARCH", 60)


def test_instant_is_strictly_the_fastest():
    ns = load_module_parts()
    limits = ns["EFFORT_TIME_LIMITS_SEC"]
    assert limits["instant"] < limits["fast"] < limits["balanced"] < limits["thorough"]


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
