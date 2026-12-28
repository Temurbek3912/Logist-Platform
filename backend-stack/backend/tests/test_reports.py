"""
Тесты отчёта диспетчеру (app/services/reports.py, app/routers/reports.py).

Расчёт — чистые функции, поэтому проверяется настоящий код без БД и без fastapi. Сам SQL роутера в этой
среде запустить нельзя (нет Postgres): последние тесты лишь сверяют, что каждая колонка, на которую он
ссылается, существует в db/schema.sql, и что роутер не тянет логику в себя. Это ловит опечатки в именах, а не
ошибки в смысле запроса — при первом запуске на настоящей базе стоит открыть один завершённый рейс.

Запуск: cd backend && python3 tests/test_reports.py
"""
import ast
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.reports import (  # noqa: E402
    analyze_rto, analyze_stops, build_route_report, driving_intervals, stop_verdict, summarize_for_list,
)
from app.services.rto import compute_rto_status_from_events  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RULESET = {"max_continuous_driving_min": 270, "min_short_break_min": 45, "max_daily_driving_min": 540, "min_daily_rest_min": 660}
UTC = timezone.utc


def T(h, m=0, day=5):
    return datetime(2026, 1, day, h, m, tzinfo=UTC)


def stop(seq, kind="pickup", planned=None, marked=None, w=(None, None), reason=None, order="o1"):
    return {"sequence_no": seq, "stop_type": kind, "order_id": order if kind in ("pickup", "delivery") else None,
            "address": f"addr{seq}", "planned_arrival": planned, "actual_departure": marked, "failure_reason": reason,
            "window_start": w[0], "window_end": w[1]}


def ev(kind, t):
    return {"event_type": kind, "event_time": t}


NOW = T(20)

# ----------------------------------------------------------------------------------- вердикт по остановке


def test_marked_inside_window_is_in_window_and_borders_count_as_inside():
    w = (T(9), T(11))
    assert stop_verdict(stop(1, marked=T(10), w=w), "active", NOW) == "in_window"
    assert stop_verdict(stop(1, marked=T(11), w=w), "active", NOW) == "in_window"   # ровно в конце окна — не опоздание
    assert stop_verdict(stop(1, marked=T(9), w=w), "active", NOW) == "in_window"    # ровно в начале — не рано


def test_marked_after_window_end_is_after_window_and_before_start_is_before_window():
    w = (T(9), T(11))
    assert stop_verdict(stop(1, marked=T(11, 1), w=w), "active", NOW) == "after_window"
    assert stop_verdict(stop(1, marked=T(8, 59), w=w), "active", NOW) == "before_window"


def test_failed_and_skipped_ignore_any_mark_time():
    w = (T(9), T(11))
    assert stop_verdict(stop(1, marked=T(15), w=w, reason="client_unavailable"), "active", NOW) == "failed"
    assert stop_verdict(stop(2, "delivery", marked=T(15), w=w, reason="pickup_failed"), "active", NOW) == "skipped"


def test_unmarked_stop_is_pending_overdue_or_not_done_depending_on_window_and_route_status():
    w = (T(9), T(22))
    assert stop_verdict(stop(1, w=w), "active", NOW) == "pending"                       # окно ещё идёт
    assert stop_verdict(stop(1, w=(T(9), T(18))), "active", NOW) == "overdue"           # окно прошло, отметки нет
    assert stop_verdict(stop(1, w=(None, None)), "active", NOW) == "pending"            # окна нет — «просрочено» не вывести
    assert stop_verdict(stop(1, w=w), "completed", NOW) == "not_done"
    assert stop_verdict(stop(1, w=w), "cancelled", NOW) == "not_done"


def test_non_service_stops_have_no_verdict():
    for kind in ("depot", "refuel", "rest"):
        assert stop_verdict(stop(0, kind, marked=T(10)), "active", NOW) == "other"


# ----------------------------------------------------------------------------------- разбор остановок


def test_deviation_is_mark_minus_plan_in_minutes_and_only_for_marked_stops():
    rows = analyze_stops([
        stop(1, planned=T(10), marked=T(10, 25), w=(T(9), T(12))),                    # +25
        stop(2, "delivery", planned=T(11), marked=T(10, 40), w=(T(9), T(12))),        # -20: раньше плана
        stop(3, planned=T(12), marked=T(12, 5), reason="client_unavailable"),          # отказ — отклонения нет
        stop(4, "delivery", planned=T(13)),                                            # не отмечено
    ], "active", NOW)["stops"]
    assert [r["deviation_min"] for r in rows] == [25, -20, None, None]


def test_deviation_rounds_to_whole_minutes():
    r = analyze_stops([stop(1, planned=T(10), marked=T(10, 0) + timedelta(seconds=89), w=(T(9), T(12)))], "active", NOW)["stops"][0]
    assert r["deviation_min"] == 1


def test_summary_counts_and_on_time_share_treat_early_as_not_late():
    stops = [
        stop(0, "depot", planned=T(8)),
        stop(1, planned=T(10), marked=T(10), w=(T(9), T(11))),                          # в окне
        stop(2, planned=T(10), marked=T(8), w=(T(9), T(11))),                           # рано
        stop(3, "delivery", planned=T(11), marked=T(13), w=(T(9), T(12))),             # после окна
        stop(4, planned=T(11), reason="vehicle_problem"),                               # не получилось
        stop(5, "delivery", planned=T(12), reason="pickup_failed"),                     # пропущено
        stop(6, planned=T(12), w=(T(9), T(15))),                                        # просрочено (окно кончилось в 15, сейчас 20)
        stop(7, "delivery", planned=T(23), w=(T(9), T(23))),                            # ещё ждём
        stop(8, "depot", planned=T(23)),
    ]
    s = analyze_stops(stops, "active", NOW)["summary"]
    assert (s["service_stops"], s["marked"], s["in_window"], s["before_window"], s["after_window"]) == (7, 3, 1, 1, 1)
    assert (s["failed"], s["skipped"], s["overdue"], s["pending"], s["not_done"]) == (1, 1, 1, 1, 0)
    assert s["on_time_pct"] == 67          # (1 в окне + 1 рано) из 3 отмеченных
    assert s["avg_deviation_min"] == round((0 + (-120) + 120) / 3) == 0
    assert s["max_deviation_min"] == 120


def test_summary_with_nothing_marked_yet_has_no_percentage_and_no_deviation():
    s = analyze_stops([stop(1, planned=T(10), w=(T(9), T(23)))], "active", NOW)["summary"]
    assert s["on_time_pct"] is None and s["avg_deviation_min"] is None and s["max_deviation_min"] is None and s["marked"] == 0


def test_rows_keep_order_address_and_window():
    r = analyze_stops([stop(3, "delivery", planned=T(10), marked=T(10), w=(T(9), T(11)))], "active", NOW)["stops"][0]
    assert (r["sequence_no"], r["stop_type"], r["address"], r["window_start"], r["window_end"], r["verdict"]) == (
        3, "delivery", "addr3", T(9), T(11), "in_window")


# ----------------------------------------------------------------------------------- отрезки вождения


def test_driving_intervals_from_events():
    iv = driving_intervals([ev("drive_start", T(8)), ev("drive_pause", T(10)), ev("drive_start", T(11)), ev("break_start", T(12))], NOW)
    assert iv == [(T(8), T(10), False), (T(11), T(12), False)]


def test_open_interval_runs_to_now_and_is_marked_ongoing():
    assert driving_intervals([ev("drive_start", T(18))], NOW) == [(T(18), NOW, True)]


def test_repeated_start_and_stray_pause_are_ignored():
    iv = driving_intervals([ev("drive_pause", T(7)), ev("drive_start", T(8)), ev("drive_start", T(9)), ev("rest_start", T(10))], NOW)
    assert iv == [(T(8), T(10), False)]


# ----------------------------------------------------------------------------------- строгий разбор РТО


def test_five_hours_without_a_break_is_one_continuous_violation_with_exact_numbers():
    r = analyze_rto([ev("drive_start", T(6)), ev("drive_pause", T(11))], RULESET, NOW)
    assert [v["type"] for v in r["violations"]] == ["continuous_driving"]
    v = r["violations"][0]
    assert v["started_at"] == T(10, 30) and v["ended_at"] == T(11)       # норма 4.5 ч пройдена в 10:30
    assert (v["peak_min"], v["limit_min"], v["exceeded_by_min"], v["ongoing"]) == (300.0, 270, 30.0, False)
    assert r["driving_min"] == 300.0


def test_exactly_the_limit_is_not_a_violation():
    r = analyze_rto([ev("drive_start", T(6)), ev("drive_pause", T(10, 30))], RULESET, NOW)
    assert r["violations"] == []


def test_a_pause_of_forty_five_minutes_resets_continuous_driving_but_forty_four_does_not():
    ok = analyze_rto([ev("drive_start", T(5)), ev("drive_pause", T(9)), ev("drive_start", T(9, 45)), ev("drive_pause", T(13, 45))], RULESET, NOW)
    assert ok["violations"] == []                                              # 4 ч, пауза 45 мин, 4 ч
    bad = analyze_rto([ev("drive_start", T(5)), ev("drive_pause", T(9)), ev("drive_start", T(9, 44)), ev("drive_pause", T(13, 44))], RULESET, NOW)
    assert [v["type"] for v in bad["violations"]] == ["continuous_driving"]    # пауза 44 мин не считается перерывом
    assert bad["violations"][0]["peak_min"] == 480.0


def test_daily_driving_limit_is_checked_separately_from_continuous():
    # 5 ч + перерыв 1 ч + 5 ч = 10 ч за сутки: непрерывно ≤ 4.5 нет (5 ч > 4.5), поэтому берём 4 + 4 + 2
    events = [ev("drive_start", T(4)), ev("drive_pause", T(8)), ev("drive_start", T(9)), ev("drive_pause", T(13)),
              ev("drive_start", T(14)), ev("drive_pause", T(16))]
    r = analyze_rto(events, RULESET, NOW)
    assert [v["type"] for v in r["violations"]] == ["daily_driving"]
    assert (r["violations"][0]["peak_min"], r["violations"][0]["exceeded_by_min"]) == (600.0, 60.0)
    assert r["violations"][0]["started_at"] == T(15)                           # 9 ч набралось в 15:00


def test_daily_rest_of_eleven_hours_resets_the_daily_counter_but_ten_fifty_nine_does_not():
    day = [ev("drive_start", T(4)), ev("drive_pause", T(8)), ev("drive_start", T(9)), ev("drive_pause", T(13))]   # 8 ч за день
    nxt = lambda gap_min: [ev("drive_start", T(13) + timedelta(minutes=gap_min)), ev("drive_pause", T(13) + timedelta(minutes=gap_min + 120))]
    assert analyze_rto(day + nxt(660), RULESET, NOW + timedelta(days=2))["violations"] == []                  # отдых 11 ч
    r = analyze_rto(day + nxt(659), RULESET, NOW + timedelta(days=2))
    assert [v["type"] for v in r["violations"]] == ["daily_driving"]                                           # 10 ч 59 мин — мало


def test_ongoing_driving_beyond_the_limit_is_reported_as_ongoing_until_now():
    r = analyze_rto([ev("drive_start", T(14))], RULESET, NOW)                  # едет 6 ч
    v = r["violations"][0]
    assert v["ongoing"] is True and v["ended_at"] == NOW and v["peak_min"] == 360.0


def test_the_report_is_stricter_than_the_drivers_counter_a_five_minute_break_does_not_count():
    events = [ev("drive_start", T(6)), ev("break_start", T(10)), ev("break_end", T(10, 5)), ev("drive_start", T(10, 10)), ev("drive_pause", T(11, 10))]
    live = compute_rto_status_from_events(events, RULESET, T(11, 10))
    assert live["continuous_driving_min"] == 60.0                              # счётчик водителя обнулили по «Закончить перерыв»
    r = analyze_rto(events, RULESET, T(11, 10))
    assert [v["type"] for v in r["violations"]] == ["continuous_driving"] and r["violations"][0]["peak_min"] == 300.0
    assert [f["type"] for f in r["findings"]] == ["short_break"]               # и отчёт объясняет почему: перерыв 10 мин
    assert r["findings"][0]["duration_min"] == 10.0 and r["findings"][0]["required_min"] == 45


def test_short_break_finding_measures_until_driving_resumes_not_until_break_end():
    # «Закончить перерыв» нажали через 20 мин, но поехали только через 50: фактическая пауза 50 мин ≥ 45 — находки нет
    long_enough = [ev("drive_start", T(6)), ev("break_start", T(9)), ev("break_end", T(9, 20)), ev("drive_start", T(9, 50))]
    assert analyze_rto(long_enough, RULESET, NOW)["findings"] == []
    # и наоборот: перерыв «закончен» через час, а поехали через 30 мин после начала — пауза 30 мин, это находка
    short = [ev("drive_start", T(6)), ev("break_start", T(9)), ev("drive_start", T(9, 30))]
    f = analyze_rto(short, RULESET, NOW)["findings"]
    assert [(x["type"], x["duration_min"]) for x in f] == [("short_break", 30.0)]


def test_short_break_boundary_forty_five_is_enough_forty_four_is_not():
    mk = lambda gap: [ev("drive_start", T(6)), ev("break_start", T(9)), ev("drive_start", T(9) + timedelta(minutes=gap))]
    assert analyze_rto(mk(45), RULESET, NOW)["findings"] == []
    assert [x["type"] for x in analyze_rto(mk(44), RULESET, NOW)["findings"]] == ["short_break"]


def test_break_without_resumed_driving_is_not_judged_yet():
    assert analyze_rto([ev("drive_start", T(6)), ev("break_start", T(10))], RULESET, NOW)["findings"] == []


def test_short_rest_is_a_finding_with_the_required_daily_rest():
    events = [ev("drive_start", T(4)), ev("rest_start", T(12)), ev("rest_end", T(20)), ev("drive_start", T(20, 5))]
    f = analyze_rto(events, RULESET, T(21))["findings"]
    assert [(x["type"], x["required_min"]) for x in f] == [("short_rest", 660)] and f[0]["duration_min"] == 485.0


def test_period_limits_decide_which_violations_belong_to_the_route_and_how_much_driving_counts():
    # вчерашнее превышение к сегодняшнему рейсу не относится, а вождение считается только внутри рейса
    events = [ev("drive_start", T(3, day=4)), ev("drive_pause", T(9, day=4)),
              ev("drive_start", T(6)), ev("drive_pause", T(8))]
    r = analyze_rto(events, RULESET, NOW, period_start=T(5), period_end=T(9))
    assert r["violations"] == [] and r["driving_min"] == 120.0
    all_ = analyze_rto(events, RULESET, NOW)
    assert len(all_["violations"]) == 1 and all_["violations"][0]["started_at"] == T(7, 30, day=4)


def test_driving_that_straddles_the_route_boundary_is_counted_only_inside_it():
    # вождение 4:00–7:00 началось ДО рейса (он с 5:00), а 8:00–10:00 закончилось ПОСЛЕ его конца (в 9:00)
    events = [ev("drive_start", T(4)), ev("drive_pause", T(7)), ev("drive_start", T(8)), ev("drive_pause", T(10))]
    r = analyze_rto(events, RULESET, NOW, period_start=T(5), period_end=T(9))
    assert r["driving_min"] == 180.0                                           # 2 ч (5:00–7:00) + 1 ч (8:00–9:00), а не 5 ч


def test_counters_carry_in_from_before_the_route():
    # 4 ч до начала рейса (с пауз 30 мин, т.е. без сброса) + 1 ч уже на рейсе = превышение, начавшееся на рейсе
    events = [ev("drive_start", T(1)), ev("drive_pause", T(5)), ev("drive_start", T(5, 30)), ev("drive_pause", T(6, 30))]
    r = analyze_rto(events, RULESET, NOW, period_start=T(5, 30), period_end=T(6, 30))
    assert [v["type"] for v in r["violations"]] == ["continuous_driving"] and r["violations"][0]["started_at"] == T(5, 30) + timedelta(minutes=30)


# ----------------------------------------------------------------------------------- отчёт целиком


ROUTE = {"route_id": "r1", "status": "completed", "plate_number": "01 A 123 BC", "driver_name": "Иван", "total_duration_min": 300, "total_distance_km": 120.0}


def full_stops(marked_last=T(13, 30)):
    return [
        stop(0, "depot", planned=T(8)),
        stop(1, planned=T(9), marked=T(9, 20), w=(T(8), T(10))),
        stop(2, "delivery", planned=T(12), marked=marked_last, w=(T(11), T(13))),
        stop(3, "depot", planned=T(14)),
    ]


def test_full_report_for_a_completed_route():
    route_events = [ev("drive_start", T(8, 5)), ev("drive_pause", T(13, 30))]
    seen = {}

    def fetch(since, until):
        seen["since"], seen["until"] = since, until
        return route_events

    rep = build_route_report(ROUTE, full_stops(), route_events, fetch, RULESET, NOW)
    assert rep["route_id"] == "r1" and rep["plate_number"] == "01 A 123 BC" and rep["driver_name"] == "Иван" and rep["generated_at"] == NOW
    sc = rep["schedule"]
    assert (sc["planned_start"], sc["planned_end"], sc["started_at"], sc["last_mark_at"]) == (T(8), T(12), T(8, 5), T(13, 30))
    assert sc["finish_deviation_min"] == 90 and sc["actual_duration_min"] == 325 and sc["planned_duration_min"] == 300
    assert rep["summary"]["after_window"] == 1 and rep["summary"]["in_window"] == 1
    assert seen == {"since": T(8, 5) - timedelta(hours=24), "until": T(13, 30)}   # журнал берётся с запасом сутки и до конца рейса
    assert rep["rto"]["available"] is True and [v["type"] for v in rep["rto"]["violations"]] == ["continuous_driving"]  # 5 ч 25 мин без пауз
    assert rep["rto"]["limits"] == RULESET


def test_finish_and_actual_duration_are_unknown_while_stops_remain_open():
    stops = full_stops()
    stops[2] = stop(2, "delivery", planned=T(12), w=(T(11), T(23)))               # доставка ещё впереди
    rep = build_route_report({**ROUTE, "status": "active"}, stops, [ev("drive_start", T(8, 5))], lambda a, b: [ev("drive_start", T(8, 5))], RULESET, NOW)
    assert rep["schedule"]["finish_deviation_min"] is None and rep["schedule"]["actual_duration_min"] is None
    assert rep["schedule"]["last_mark_at"] == T(9, 20)


def test_report_without_route_events_has_no_rto_and_does_not_query_the_journal():
    def boom(a, b):
        raise AssertionError("журнал запрашивать нельзя: у рейса нет событий")

    rep = build_route_report(ROUTE, full_stops(), [], boom, RULESET, NOW)
    assert rep["rto"]["available"] is False and rep["rto"]["violations"] == [] and rep["rto"]["driving_min"] is None
    assert rep["rto"]["limits"]["max_continuous_driving_min"] == 270              # нормы показываем и так


def test_active_route_period_ends_now_so_ongoing_overdrive_shows_up():
    stops = [stop(0, "depot", planned=T(8)), stop(1, planned=T(9), marked=T(9, 20), w=(T(8), T(10)))]
    events = [ev("drive_start", T(14))]
    rep = build_route_report({**ROUTE, "status": "active"}, stops, events, lambda a, b: events, RULESET, NOW)
    v = rep["rto"]["violations"]
    assert len(v) == 1 and v[0]["ongoing"] is True


def test_list_row_counts_overdue_with_after_window_and_reports_last_mark():
    stops = [stop(1, planned=T(10), marked=T(12), w=(T(9), T(11))), stop(2, "delivery", planned=T(11), w=(T(9), T(15))),
             stop(3, planned=T(12), reason="client_unavailable")]
    row = summarize_for_list({**ROUTE, "status": "active"}, stops, NOW)
    assert (row["service_stops"], row["marked"], row["after_window"], row["failed"], row["on_time_pct"], row["last_mark_at"]) == (3, 1, 2, 1, 0, T(12))
    assert set(row) == {"route_id", "status", "plate_number", "driver_name", "service_stops", "marked", "after_window", "failed", "on_time_pct", "last_mark_at"}


def test_overdue_starts_only_after_the_window_end_not_at_it():
    assert stop_verdict(stop(1, w=(T(9), NOW)), "active", NOW) == "pending"                       # сейчас ровно конец окна
    assert stop_verdict(stop(1, w=(T(9), NOW - timedelta(seconds=1))), "active", NOW) == "overdue"


def test_finish_deviation_is_unknown_when_a_stop_was_never_done_on_a_completed_route():
    stops = full_stops()
    stops[2] = stop(2, "delivery", planned=T(12), w=(T(11), T(13)))                             # не отмечена, а рейс завершён
    rep = build_route_report(ROUTE, stops, [], lambda a, b: [], RULESET, NOW)
    assert rep["summary"]["not_done"] == 1
    assert rep["schedule"]["finish_deviation_min"] is None and rep["schedule"]["actual_duration_min"] is None


def test_completed_route_period_ends_at_the_later_of_last_event_and_last_mark():
    got = {}

    def fetch(since, until):
        got["until"] = until
        return []

    events = [ev("drive_start", T(8, 5)), ev("drive_pause", T(13, 0))]
    build_route_report(ROUTE, full_stops(marked_last=T(13, 40)), events, fetch, RULESET, NOW)
    assert got["until"] == T(13, 40)                                                           # отметка позже последнего события
    build_route_report(ROUTE, full_stops(marked_last=T(12, 0)), [ev("drive_start", T(8, 5)), ev("drive_pause", T(13, 50))], fetch, RULESET, NOW)
    assert got["until"] == T(13, 50)                                                           # событие позже последней отметки


def test_cancelled_route_has_no_overdue_only_not_done():
    s = analyze_stops([stop(1, w=(T(9), T(10)))], "cancelled", NOW)["summary"]
    assert (s["not_done"], s["overdue"], s["pending"]) == (1, 0, 0)


# ----------------------------------------------------------------------------------- чистота и SQL роутера


def test_service_is_pure_it_imports_nothing_but_datetime():
    tree = ast.parse((ROOT / "app" / "services" / "reports.py").read_text(encoding="utf-8"))
    mods = {n.module if isinstance(n, ast.ImportFrom) else a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in (n.names if isinstance(n, ast.Import) else [None])}
    assert mods == {"datetime"}, mods


def _schema_columns():
    sql = (ROOT.parent / "db" / "schema.sql").read_text(encoding="utf-8")
    cols = {}
    skip = {"primary", "unique", "check", "foreign", "constraint", "generated", "references"}
    for m in re.finditer(r"CREATE TABLE\s+(\w+)\s*\((.*?)\n\);", sql, re.S):
        names = set()
        for line in m.group(2).splitlines():
            first = line.strip().split(" ")[0].strip(",")
            if re.fullmatch(r"[a-z_][a-z0-9_]*", first) and first not in skip:
                names.add(first)
        cols[m.group(1)] = names
    for f in [ROOT.parent / "db" / "schema.sql", *sorted((ROOT.parent / "db" / "migrations").glob("*.sql"))]:
        for m in re.finditer(r"ALTER TABLE\s+(\w+)\s+ADD COLUMN(?: IF NOT EXISTS)?\s+(\w+)", f.read_text(encoding="utf-8")):
            cols.setdefault(m.group(1), set()).add(m.group(2))
    return cols


def _router_sql():
    tree = ast.parse((ROOT / "app" / "routers" / "reports.py").read_text(encoding="utf-8"))
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and "SELECT" in n.value]


_KEYWORDS = {"on", "where", "left", "join", "order", "inner", "group", "limit", "right", "cross"}


def test_every_column_the_router_sql_mentions_exists_in_the_schema():
    cols = _schema_columns()
    sqls = _router_sql()
    assert len(sqls) >= 4, "ожидались запросы маршрута, остановок, событий рейса и событий водителя"
    full = "\n".join(sqls)
    aliases = {}
    for m in re.finditer(r"(?:FROM|JOIN)\s+(\w+)(?:\s+(?:AS\s+)?(\w+))?", full):
        table, alias = m.group(1), m.group(2)
        if table not in cols:
            continue
        aliases[(alias if alias and alias.lower() not in _KEYWORDS else table)] = table
    assert {"r", "v", "d", "u", "s", "o", "pa", "da"} <= set(aliases), aliases
    missing = []
    for m in re.finditer(r"\b(\w+)\.(\w+)\b", full):
        a, c = m.groups()
        if a in aliases and c not in cols[aliases[a]]:
            missing.append(f"{a}.{c} ({aliases[a]})")
    # одиночные запросы без псевдонимов (журнал РТО): имена колонок перед операторами сравнения и в списке SELECT
    for sql in sqls:
        if re.search(r"FROM\s+rto_logs\b", sql) and not re.search(r"JOIN", sql):
            for c in re.findall(r"\b(\w+)\s*(?:=|>=|<=)\s*:", sql) + re.findall(r"SELECT\s+([\w, ]+?)\s+FROM", sql)[0].replace(" ", "").split(","):
                if c not in cols["rto_logs"]:
                    missing.append(f"{c} (rto_logs)")
    assert not missing, missing


def test_every_report_field_the_router_returns_is_produced_by_the_service_and_vice_versa():
    # поля pydantic-моделей роутера должны совпадать с ключами, которые строит сервис: иначе ответ уйдёт без поля или упадёт
    tree = ast.parse((ROOT / "app" / "routers" / "reports.py").read_text(encoding="utf-8"))
    models = {n.name: [t.target.id for t in n.body if isinstance(t, ast.AnnAssign)] for n in tree.body if isinstance(n, ast.ClassDef)}
    rep = build_route_report(ROUTE, full_stops(), [ev("drive_start", T(8, 5)), ev("drive_pause", T(13, 30))],
                             lambda a, b: [ev("drive_start", T(8, 5)), ev("drive_pause", T(13, 30))], RULESET, NOW)
    assert set(rep) == set(models["RouteReport"])
    assert set(rep["schedule"]) == set(models["ReportSchedule"])
    assert set(rep["summary"]) == set(models["ReportSummary"])
    assert set(rep["stops"][0]) == set(models["ReportStop"])
    assert set(rep["rto"]) == set(models["ReportRto"])
    assert set(rep["rto"]["limits"]) == set(models["RtoLimits"])
    assert set(rep["rto"]["violations"][0]) == set(models["RtoViolation"])
    f = analyze_rto([ev("drive_start", T(6)), ev("break_start", T(9)), ev("drive_start", T(9, 10))], RULESET, NOW)["findings"][0]
    assert set(f) == set(models["RtoFinding"])
    row = summarize_for_list(ROUTE, full_stops(), NOW)
    assert set(row) == set(models["RouteReportRow"])


def test_router_is_thin_it_does_not_reimplement_the_analysis():
    src = (ROOT / "app" / "routers" / "reports.py").read_text(encoding="utf-8")
    assert "build_route_report" in src and "summarize_for_list" in src
    assert "timedelta" not in src and "total_seconds" not in src       # арифметики времени в роутере быть не должно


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
