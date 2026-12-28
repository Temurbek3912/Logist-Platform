"""
Тесты позиции водителя (app/services/positions.py, app/routers/positions.py).

Логика — чистые функции, проверяется настоящий код без БД и fastapi. SQL роутера в этой среде не запускался (нет
Postgres): статические тесты сверяют колонки со схемой и наличие защит в тексте запросов — это ловит опечатки и
случайное удаление защиты, но не ошибки в смысле запроса.

Запуск: cd backend && python3 tests/test_positions.py
"""
import ast
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.positions import (  # noqa: E402
    ERROR_MESSAGES, LIVE_MAX_AGE, MAX_ACCURACY_M, MAX_FIX_AGE, MAX_SPEED_MPS, STALE_MAX_AGE,
    freshness, is_newer, map_url, present_position, speed_kmh, validate_fix,
)
from test_reports import _schema_columns  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)


def fix(lat=41.3, lon=69.2, acc=10.0, speed=15.0, heading=90.0, at=None):
    return validate_fix(lat, lon, acc, speed, heading, NOW if at is None else at, NOW)


# --------------------------------------------------------------------------- проверка точки


def test_valid_fix_is_accepted_and_normalised():
    f, err = fix()
    assert err is None and f == {"lat": 41.3, "lon": 69.2, "accuracy_m": 10.0, "speed_mps": 15.0, "heading_deg": 90.0, "recorded_at": NOW}


def test_optional_fields_may_be_missing():
    f, err = validate_fix(41.3, 69.2, None, None, None, None, NOW)
    assert err is None and f["accuracy_m"] is None and f["speed_mps"] is None and f["heading_deg"] is None
    assert f["recorded_at"] == NOW        # нет времени — «сейчас»


def test_coordinates_are_range_checked_with_inclusive_borders():
    assert validate_fix(90, 180, None, None, None, None, NOW)[1] is None
    assert validate_fix(-90, -180, None, None, None, None, NOW)[1] is None
    for lat, lon in ((90.0001, 10), (-90.0001, 10), (10, 180.0001), (10, -180.0001)):
        assert validate_fix(lat, lon, None, None, None, None, NOW)[1] == "invalid_coordinates", (lat, lon)


def test_non_finite_and_non_numbers_are_rejected():
    for bad in (float("nan"), float("inf"), float("-inf"), "41.3", None, True):
        assert validate_fix(bad, 10, None, None, None, None, NOW)[1] == "invalid_coordinates", bad
        assert validate_fix(10, bad, None, None, None, None, NOW)[1] == "invalid_coordinates", bad


def test_null_island_is_a_failed_fix_not_a_place():
    assert validate_fix(0, 0, None, None, None, None, NOW)[1] == "null_island"
    assert validate_fix(0, 10, None, None, None, None, NOW)[1] is None    # экватор или нулевой меридиан по отдельности — настоящие места
    assert validate_fix(10, 0, None, None, None, None, NOW)[1] is None


def test_accuracy_limit_is_inclusive_and_negative_is_invalid():
    assert fix(acc=MAX_ACCURACY_M)[1] is None
    assert fix(acc=MAX_ACCURACY_M + 0.1)[1] == "accuracy_too_low"
    assert fix(acc=-1.0)[1] == "invalid_coordinates"
    assert fix(acc=0.0)[1] is None


def test_speed_limit_is_inclusive_and_negative_or_nan_is_invalid():
    assert fix(speed=MAX_SPEED_MPS)[1] is None
    assert fix(speed=MAX_SPEED_MPS + 0.1)[1] == "invalid_speed"
    assert fix(speed=-0.1)[1] == "invalid_speed"
    assert fix(speed=float("nan"))[1] == "invalid_speed"
    assert fix(speed=0.0)[1] is None


def test_heading_is_zero_to_just_below_360():
    assert fix(heading=0.0)[1] is None and fix(heading=359.9)[1] is None
    assert fix(heading=360.0)[1] == "invalid_heading" and fix(heading=-1.0)[1] == "invalid_heading"


def test_fix_older_than_ten_minutes_is_rejected_ten_exactly_is_fine():
    assert fix(at=NOW - MAX_FIX_AGE)[1] is None
    assert fix(at=NOW - MAX_FIX_AGE - timedelta(seconds=1))[1] == "fix_too_old"


def test_a_fix_from_the_future_is_clamped_to_now_so_it_cannot_block_later_ones():
    f, err = fix(at=NOW + timedelta(hours=3))
    assert err is None and f["recorded_at"] == NOW
    f2, _ = fix(at=NOW + timedelta(seconds=30))
    assert f2["recorded_at"] == NOW


def test_naive_time_is_treated_as_utc_like_now():
    f, err = validate_fix(41.3, 69.2, None, None, None, datetime(2026, 1, 5, 11, 59), NOW)
    assert err is None and f["recorded_at"] == datetime(2026, 1, 5, 11, 59, tzinfo=timezone.utc)


def test_every_error_code_has_a_russian_message():
    codes = {"invalid_coordinates", "null_island", "accuracy_too_low", "invalid_speed", "invalid_heading", "fix_too_old"}
    assert set(ERROR_MESSAGES) == codes and all(ERROR_MESSAGES[c].strip() for c in codes)


# --------------------------------------------------------------------------- «новее», свежесть, представление


def test_only_a_strictly_newer_fix_replaces_the_stored_one():
    t = NOW
    assert is_newer(t, None) is True
    assert is_newer(t, t - timedelta(seconds=1)) is True
    assert is_newer(t, t) is False                        # повтор той же точки
    assert is_newer(t - timedelta(seconds=1), t) is False  # запоздавшая отправка


def test_freshness_borders_are_inclusive():
    assert freshness(NOW, NOW) == "live"
    assert freshness(NOW - LIVE_MAX_AGE, NOW) == "live"
    assert freshness(NOW - LIVE_MAX_AGE - timedelta(seconds=1), NOW) == "stale"
    assert freshness(NOW - STALE_MAX_AGE, NOW) == "stale"
    assert freshness(NOW - STALE_MAX_AGE - timedelta(seconds=1), NOW) == "lost"
    assert freshness(NOW - timedelta(days=2), NOW) == "lost"


def test_speed_is_converted_to_kmh_and_none_stays_none():
    assert speed_kmh(10.0) == 36 and speed_kmh(0.0) == 0 and speed_kmh(None) is None
    assert speed_kmh(27.8) == 100
    assert speed_kmh(5.5) == 20          # 19.8 км/ч округляется, а не отбрасывается


def test_map_link_points_at_the_exact_point_with_a_marker():
    u = map_url(41.311081, 69.240562)
    assert u == "https://www.openstreetmap.org/?mlat=41.311081&mlon=69.240562#map=15/41.311081/69.240562"
    assert map_url(-33.5, -70.25).startswith("https://www.openstreetmap.org/?mlat=-33.500000&mlon=-70.250000")


def test_present_position_for_the_dispatcher():
    row = {"lat": 41.3, "lon": 69.2, "accuracy_m": 12.0, "speed_mps": 20.0, "heading_deg": 45.0, "recorded_at": NOW - timedelta(seconds=90)}
    p = present_position(row, NOW)
    assert (p["age_s"], p["freshness"], p["speed_kmh"], p["accuracy_m"], p["heading_deg"]) == (90, "live", 72, 12.0, 45.0)
    assert p["map_url"] == map_url(41.3, 69.2) and p["recorded_at"] == row["recorded_at"]
    old = present_position({**row, "recorded_at": NOW - timedelta(minutes=20)}, NOW)
    assert old["freshness"] == "lost" and old["age_s"] == 1200


def test_no_position_yet_is_none_not_a_fake_point():
    assert present_position(None, NOW) is None
    assert present_position({"lat": None, "lon": None, "recorded_at": None}, NOW) is None


def test_age_never_goes_negative_when_clocks_disagree():
    row = {"lat": 41.3, "lon": 69.2, "recorded_at": NOW + timedelta(seconds=5)}
    assert present_position(row, NOW)["age_s"] == 0


# --------------------------------------------------------------------------- роутер: колонки, защиты, согласие моделей


def _router_src():
    return (ROOT / "app" / "routers" / "positions.py").read_text(encoding="utf-8")


def _router_sql():
    tree = ast.parse(_router_src())
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and re.search(r"\b(SELECT|INSERT)\b", n.value)]


def test_service_is_pure_it_imports_nothing_but_the_standard_library():
    tree = ast.parse((ROOT / "app" / "services" / "positions.py").read_text(encoding="utf-8"))
    mods = {n.module if isinstance(n, ast.ImportFrom) else a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in (n.names if isinstance(n, ast.Import) else [None])}
    assert mods <= {"math", "datetime", "typing"}, mods


def test_every_column_the_sql_mentions_exists_in_the_schema():
    cols = _schema_columns()
    assert "driver_positions" in cols, "таблица позиций должна быть в db/schema.sql"
    full = "\n".join(_router_sql())
    aliases = {"r": "routes", "v": "vehicles", "d": "drivers", "u": "users", "p": "driver_positions"}
    missing = []
    for m in re.finditer(r"\b(\w+)\.(\w+)\b", full):
        a, c = m.groups()
        if a in aliases and c not in cols[aliases[a]]:
            missing.append(f"{a}.{c}")
        if a == "driver_positions" and c not in cols["driver_positions"]:
            missing.append(f"driver_positions.{c}")
    ins = re.search(r"INSERT INTO driver_positions \(([^)]*)\)", full)
    assert ins, "не нашли INSERT"
    for c in [x.strip() for x in ins.group(1).split(",")]:
        if c not in cols["driver_positions"]:
            missing.append(f"INSERT.{c}")
    assert not missing, missing


def test_upsert_ignores_older_points_in_the_sql_itself():
    sql = "\n".join(_router_sql())
    assert "ON CONFLICT (driver_id) DO UPDATE" in sql
    assert "WHERE driver_positions.recorded_at < EXCLUDED.recorded_at" in sql        # то же правило, что is_newer()


def _function(name):
    tree = ast.parse(_router_src())
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def test_position_is_accepted_only_for_a_driver_with_an_active_route():
    fn = _function("report_position")
    consts = [n.value for n in ast.walk(fn) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    # запрос рейса — именно ЭТОЙ функции (а не списка ниже): водитель ищется по идущему рейсу
    assert any("FROM routes" in c and "driver_id = :driver_id" in c and "status = 'active'" in c for c in consts)
    # и если рейса нет — 409 `no_active_route` БЕЗ записи: проверка стоит в `if route is None:` и поднимает исключение
    guards = [n for n in ast.walk(fn) if isinstance(n, ast.If) and isinstance(n.test, ast.Compare)
              and isinstance(n.test.left, ast.Name) and n.test.left.id == "route"
              and isinstance(n.test.ops[0], ast.Is) and isinstance(n.test.comparators[0], ast.Constant) and n.test.comparators[0].value is None]
    assert len(guards) == 1
    raises = [n for n in ast.walk(guards[0]) if isinstance(n, ast.Raise)]
    assert len(raises) == 1 and "no_active_route" in ast.dump(raises[0]) and "409" in ast.dump(raises[0])
    # защита стоит РАНЬШЕ записи по порядку выполнения: if-блок раньше вызова с INSERT
    insert_calls = [n for n in ast.walk(fn) if isinstance(n, ast.Constant) and isinstance(n.value, str) and "INSERT INTO driver_positions" in n.value]
    assert guards[0].lineno < insert_calls[0].lineno


def test_no_history_table_only_the_latest_position_is_kept():
    sql = "\n".join(_router_sql())
    inserts = re.findall(r"INSERT INTO (\w+)", sql)
    assert inserts == ["driver_positions"]
    assert "driver_positions_history" not in (ROOT.parent / "db" / "schema.sql").read_text(encoding="utf-8")
    schema_cols = _schema_columns()["driver_positions"]
    assert "driver_id" in schema_cols and "id" not in schema_cols          # ключ — сам водитель: одна строка на водителя


def test_driver_can_only_report_their_own_position():
    src = _router_src()
    assert "ensure_driver_access(principal, payload.driver_id)" in src
    assert src.index("ensure_driver_access") < src.index("validate_fix(") < src.index("get_conn()")


def test_dispatcher_listing_is_dispatcher_only_and_keeps_routes_without_a_position():
    src = _router_src()
    assert '"/positions", response_model=list[DriverOnRoute], dependencies=[Depends(require_dispatcher)]' in src
    assert "LEFT JOIN driver_positions" in src


def test_router_models_match_what_the_service_produces():
    tree = ast.parse(_router_src())
    models = {n.name: [t.target.id for t in n.body if isinstance(t, ast.AnnAssign)] for n in tree.body if isinstance(n, ast.ClassDef)}
    row = {"lat": 41.3, "lon": 69.2, "accuracy_m": 5.0, "speed_mps": 1.0, "heading_deg": 1.0, "recorded_at": NOW}
    assert set(present_position(row, NOW)) == set(models["PositionOut"])
    assert set(models["DriverOnRoute"]) == {"route_id", "driver_id", "driver_name", "plate_number", "position"}


def test_the_migration_creates_the_same_table_as_the_schema():
    mig = (ROOT.parent / "db" / "migrations" / "005_driver_positions.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS driver_positions" in mig
    cols = _schema_columns()["driver_positions"]
    start = mig.index("CREATE TABLE IF NOT EXISTS driver_positions (") + len("CREATE TABLE IF NOT EXISTS driver_positions (")
    body = mig[start:mig.index(");", start)]
    mig_cols = {l.strip().split(" ")[0] for l in body.splitlines() if l.strip() and not l.strip().startswith("--")}
    assert mig_cols == cols, (mig_cols, cols)


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {e!r}")
    print(f"\n{len(tests) - failed} успешно" + (f", {failed} с ошибкой" if failed else ""))
    sys.exit(1 if failed else 0)
