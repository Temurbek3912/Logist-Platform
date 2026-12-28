"""
Тесты проверки времени событий с телефона (app/services/offline.py) и того, что роутеры им пользуются.
Запуск: cd backend && python3 tests/test_offline.py
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.offline import (  # noqa: E402
    ADJUSTED_BEFORE_LAST, ADJUSTED_FUTURE, ADJUSTED_TOO_OLD, MAX_BACKDATE, MAX_FUTURE_SKEW, resolve_event_time,
)
from app.services.rto import compute_rto_status_from_events  # noqa: E402

NOW = datetime(2026, 10, 8, 12, 0, tzinfo=timezone.utc)
RULESET = {"max_continuous_driving_min": 270, "max_daily_driving_min": 540}


def test_no_claimed_time_uses_server_time_like_old_clients():
    assert resolve_event_time(None, NOW) == (NOW, None)


def test_reasonable_past_time_is_accepted_as_is_this_is_what_offline_replay_needs():
    for ago in (timedelta(seconds=1), timedelta(minutes=45), timedelta(hours=5), MAX_BACKDATE - timedelta(seconds=1)):
        assert resolve_event_time(NOW - ago, NOW) == (NOW - ago, None), ago


def test_future_time_beyond_skew_is_replaced_with_server_time():
    t, why = resolve_event_time(NOW + MAX_FUTURE_SKEW + timedelta(seconds=1), NOW)
    assert (t, why) == (NOW, ADJUSTED_FUTURE)
    assert resolve_event_time(NOW + timedelta(days=100), NOW) == (NOW, ADJUSTED_FUTURE)


def test_small_clock_skew_is_tolerated_and_clamped_to_now():
    # Часы телефона убежали на минуту вперёд — это не подделка; время не должно быть «из будущего».
    assert resolve_event_time(NOW + timedelta(seconds=90), NOW) == (NOW, None)
    assert resolve_event_time(NOW + MAX_FUTURE_SKEW, NOW) == (NOW, None)


def test_too_old_time_is_replaced_and_boundary_is_exact():
    assert resolve_event_time(NOW - MAX_BACKDATE, NOW) == (NOW - MAX_BACKDATE, None)           # ровно сутки — ещё можно
    assert resolve_event_time(NOW - MAX_BACKDATE - timedelta(seconds=1), NOW) == (NOW, ADJUSTED_TOO_OLD)
    assert resolve_event_time(datetime(2020, 1, 1, tzinfo=timezone.utc), NOW) == (NOW, ADJUSTED_TOO_OLD)


def test_event_cannot_be_inserted_before_the_last_recorded_one():
    last = NOW - timedelta(hours=2)
    # раньше последнего события — поднимается до него (нельзя вставить «в прошлое» между существующими)
    assert resolve_event_time(NOW - timedelta(hours=3), NOW, not_before=last) == (last, ADJUSTED_BEFORE_LAST)
    # ровно в момент последнего и позже — как есть
    assert resolve_event_time(last, NOW, not_before=last) == (last, None)
    assert resolve_event_time(NOW - timedelta(hours=1), NOW, not_before=last) == (NOW - timedelta(hours=1), None)


def test_first_reason_is_kept_when_two_apply():
    last = NOW - timedelta(hours=1)
    t, why = resolve_event_time(NOW + timedelta(days=3), NOW, not_before=last)
    assert (t, why) == (NOW, ADJUSTED_FUTURE)             # из будущего → «сейчас», это уже не раньше последнего
    t, why = resolve_event_time(NOW - timedelta(days=3), NOW, not_before=last)
    assert (t, why) == (NOW, ADJUSTED_TOO_OLD)


def test_naive_datetimes_are_treated_as_utc_not_a_crash():
    # pydantic пропускает время без пояса; сравнение aware с naive дало бы TypeError (HTTP 500).
    naive = (NOW - timedelta(hours=1)).replace(tzinfo=None)
    t, why = resolve_event_time(naive, NOW)
    assert why is None and t == NOW - timedelta(hours=1) and t.tzinfo is not None
    t, _ = resolve_event_time(NOW, NOW.replace(tzinfo=None))
    assert t.tzinfo is not None


def test_other_timezones_compare_correctly():
    tashkent = timezone(timedelta(hours=5))
    claimed = (NOW - timedelta(hours=2)).astimezone(tashkent)   # тот же момент, записанный в +05:00
    t, why = resolve_event_time(claimed, NOW)
    assert why is None and t == NOW - timedelta(hours=2)


def test_floor_above_now_does_not_crash():
    floor = NOW + timedelta(minutes=10)                          # странная запись «из будущего» уже в базе
    t, why = resolve_event_time(NOW, NOW, not_before=floor)
    assert t == floor and why == ADJUSTED_BEFORE_LAST


# -------------------------------------------- что это значит для счётчика РТО (интеграция с настоящим расчётом)

def test_backdated_pause_cannot_hide_driving_time():
    """Сценарий подделки: выехал в 8:00, сейчас 11:00, шлёт «пауза» со временем 8:05, чтобы скрыть почти 3 часа."""
    start = NOW - timedelta(hours=3)
    events = [{"event_type": "drive_start", "event_time": start}]
    honest = compute_rto_status_from_events(events + [{"event_type": "drive_pause", "event_time": NOW}], RULESET, now=NOW)
    assert honest["continuous_driving_min"] == 180.0
    forged_time, why = resolve_event_time(start + timedelta(minutes=5), NOW, not_before=start)
    forged = compute_rto_status_from_events(events + [{"event_type": "drive_pause", "event_time": forged_time}], RULESET, now=NOW)
    # ЧЕСТНО: граница это ПРОПУСКАЕТ (8:05 позже последнего события и не старше суток) — см. докстринг модуля
    assert why is None and forged["continuous_driving_min"] == 5.0
    # …а вот вставить «пауза» РАНЬШЕ «выезда» уже нельзя
    t, why = resolve_event_time(start - timedelta(hours=1), NOW, not_before=start)
    assert t == start and why == ADJUSTED_BEFORE_LAST


def test_future_event_cannot_distort_the_counter():
    start = NOW - timedelta(hours=1)
    t, why = resolve_event_time(NOW + timedelta(days=100), NOW, not_before=start)
    status = compute_rto_status_from_events(
        [{"event_type": "drive_start", "event_time": start}, {"event_type": "drive_pause", "event_time": t}], RULESET, now=NOW)
    assert why == ADJUSTED_FUTURE and status["continuous_driving_min"] == 60.0       # а не 100 суток


# -------------------------------------------- роутеры действительно пользуются проверкой (по исходникам)

def _src(name):
    return (ROOT / "app/routers" / name).read_text(encoding="utf-8")


def test_rto_router_validates_time_and_deduplicates_by_client_event_id():
    src = _src("rto.py")
    block = src[src.index("def log_rto_event"):src.index('@router.get("/status/{driver_id}"')]
    assert "resolve_event_time(" in block and "payload.event_time or datetime.now" not in block
    assert "not_before" in block and "MAX(event_time)" in block.replace("max(event_time)", "MAX(event_time)")
    assert "ON CONFLICT (driver_id, client_event_id) WHERE client_event_id IS NOT NULL DO NOTHING" in block
    assert "client_event_id" in src[src.index("class RtoEventCreate"):src.index("class RtoEventOut")]


def test_duplicate_rto_event_does_not_repeat_route_activation_side_effects_block():
    # Повтор (потерялся ответ) возвращает прежнюю запись; побочные эффекты drive_start идемпотентны сами
    # (UPDATE … WHERE status IN ('draft','planned')), но повторять их незачем.
    block = _src("rto.py")
    block = block[block.index("def log_rto_event"):block.index('@router.get("/status/{driver_id}"')]
    assert "if row is None" in block or "duplicate" in block.lower()


def test_stop_routers_accept_and_validate_occurred_at():
    src = _src("driver_app.py")
    assert "occurred_at: Optional[datetime] = None" in src[src.index("class StopDoneRequest"):src.index("class StopDoneResponse")]
    assert "occurred_at: Optional[datetime] = None" in src[src.index("class StopFailRequest"):src.index("class StopFailResponse")]
    for fn in ("def mark_stop_done", "def mark_stop_failed"):
        block = src[src.index(fn):]
        end = block.find("\n@router.", 5)
        block = block if end == -1 else block[:end]
        import re
        assert re.search(r"resolve_event_time\(\s*payload\.occurred_at", block), fn
        assert "datetime.now(timezone.utc)" in block                      # сервер по-прежнему знает своё «сейчас»
        assert '"ts": ts' in block and '"ts": now' not in block, fn      # в базу идёт проверенное время, а не серверное «сейчас»


def test_schema_and_migration_for_idempotent_rto_events():
    schema = (ROOT.parent / "db/schema.sql").read_text(encoding="utf-8")
    assert "client_event_id" in schema[schema.index("CREATE TABLE rto_logs"):schema.index("idx_rto_logs_driver_time")]
    assert "rto_logs_client_event_key" in schema
    mig = (ROOT.parent / "db/migrations/004_offline_queue.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS client_event_id" in mig and "CREATE UNIQUE INDEX IF NOT EXISTS rto_logs_client_event_key" in mig
    assert "WHERE client_event_id IS NOT NULL" in mig


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
