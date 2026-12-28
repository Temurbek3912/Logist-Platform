"""
Тесты защиты POST /orders: app/services/order_intake.py (проверка полей, лимиты),
app/geocoding.py (сбои геокодера, пауза между обращениями), app/routers/orders.py::create_order
(ПОРЯДОК действий — разбором исходника: fastapi в этой среде нет).

Логика проверяется настоящим кодом. Роутер — только по тексту исходника: порядок «дешёвое →
дорогое», «геокодер вне транзакции БД», «диспетчер вне лимитов анонимов», «место отпускается в
finally». Реальный запрос через FastAPI и SQL вставки на Postgres здесь НЕ запускались.

Запуск: cd backend && python3 tests/test_order_intake.py
"""
import ast
import re
import sys
import threading
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services import order_intake as oi  # noqa: E402
from app.services.order_intake import (  # noqa: E402
    IntakeConfig, IntakeConfigError, IntakeGuard, OrderProblem, load_intake_config, prepare_new_order,
    prepare_order_changes,
)

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
NOW = datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc)
H = timedelta(hours=1)


def good(**over):
    data = {
        "client_name": "Алишер", "client_phone": "+998 90 123-45-67",
        "pickup_address_text": "Ташкент, ул. Навои 1", "delivery_address_text": "Самарканд, ул. Регистан 5",
        "weight_kg": 120.5, "volume_m3": 0.8, "length_cm": 100, "width_cm": 80, "height_cm": 100,
        "cargo_value": 5_000_000.0, "is_fragile": False, "is_stackable": True,
        "pickup_window_start": NOW + H, "pickup_window_end": NOW + 4 * H,
        "delivery_window_start": NOW + 3 * H, "delivery_window_end": NOW + 24 * H,
    }
    data.update(over)
    return data


def problem(public=True, now=NOW, **over):
    try:
        prepare_new_order(good(**over), now, public=public)
    except OrderProblem as exc:
        return exc
    return None


def expect(field, reason, public=True, **over):
    exc = problem(public=public, **over)
    assert exc is not None, f"ожидали отказ {field}/{reason} для {over}, а заявка прошла"
    assert (exc.field, exc.reason) == (field, reason), (exc.field, exc.reason, exc.message)


# =========================================================== проверка полей

def test_a_good_order_passes_and_is_normalised():
    out = prepare_new_order(good(pickup_address_text="  Ташкент,\n  ул.   Навои 1 ", client_name="   "), NOW, public=True)
    assert out["pickup_address_text"] == "Ташкент, ул. Навои 1"
    assert out["client_name"] is None
    assert out["client_phone"] == "+998 90 123-45-67"
    assert out["length_cm"] == 100 and isinstance(out["length_cm"], int)
    assert out["weight_kg"] == 120.5 and out["volume_m3"] == 0.8
    assert all(out[k].tzinfo is not None for k in ("pickup_window_start", "pickup_window_end",
                                                    "delivery_window_start", "delivery_window_end"))


def test_result_has_exactly_the_keys_the_router_binds():
    out = prepare_new_order(good(), NOW, public=True)
    assert set(out) == {
        "client_name", "client_phone", "pickup_address_text", "delivery_address_text", "weight_kg", "volume_m3",
        "length_cm", "width_cm", "height_cm", "cargo_value", "is_fragile", "is_stackable",
        "pickup_window_start", "pickup_window_end", "delivery_window_start", "delivery_window_end",
    }


def test_optional_fields_may_be_absent_or_null():
    data = good()
    for k in ("client_name", "client_phone", "cargo_value"):
        data[k] = None
    out = prepare_new_order(data, NOW, public=True)
    assert out["client_name"] is None and out["client_phone"] is None and out["cargo_value"] is None
    for k in ("client_name", "client_phone", "cargo_value", "is_fragile", "is_stackable"):
        del data[k]
    out = prepare_new_order(data, NOW, public=True)
    assert out["is_fragile"] is False and out["is_stackable"] is True


def test_address_length_boundaries():
    assert problem(pickup_address_text="abc") is None
    expect("pickup_address_text", "too_short", pickup_address_text="ab")
    assert problem(delivery_address_text="я" * 300) is None
    expect("delivery_address_text", "too_long", delivery_address_text="я" * 301)
    # длина считается ПОСЛЕ схлопывания пробелов: 149 + пробел + 150 = 300 проходит, 150 + пробел + 150 = 301 — нет
    assert problem(delivery_address_text=("я" * 149 + " " * 50 + "я" * 150)) is None
    expect("delivery_address_text", "too_long", delivery_address_text=("я" * 150 + " " * 50 + "я" * 150))


def test_huge_text_is_rejected_not_stored():
    expect("pickup_address_text", "too_long", pickup_address_text="x" * 5_000_000)
    expect("client_name", "too_long", client_name="x" * 5_000_000)


def test_address_required_blank_type_and_control_chars():
    expect("pickup_address_text", "required", pickup_address_text="   ")
    expect("pickup_address_text", "required", pickup_address_text=None)
    expect("pickup_address_text", "bad_type", pickup_address_text=12345)
    expect("pickup_address_text", "bad_chars", pickup_address_text="Ташкент\x00, ул. Навои")
    expect("delivery_address_text", "bad_chars", delivery_address_text="Ташкент\x1b[31m")
    assert problem(pickup_address_text="Ташкент,\tул.\nНавои 1") is None   # обычные пробельные — не ошибка


def test_name_and_phone():
    assert problem(client_name="я" * 120) is None
    expect("client_name", "too_long", client_name="я" * 121)
    assert problem(client_phone="(71) 234-56-78") is None
    expect("client_phone", "bad_phone", client_phone="позвоните мне")
    expect("client_phone", "bad_phone", client_phone="12-3")          # меньше 5 цифр
    expect("client_phone", "bad_phone", client_phone="+998; DROP TABLE orders")
    expect("client_phone", "bad_phone", client_phone="+998901234567; DROP TABLE orders")   # цифр хватает — виноват мусор после них
    expect("client_phone", "bad_phone", client_phone="90 123 45 67 ext.a")
    expect("client_phone", "too_long", client_phone="1" * 33)
    assert problem(client_phone="   ") is None                        # пусто — как «не указан»


def test_weight_boundaries_match_what_postgres_can_keep():
    assert problem(weight_kg=0.01) is None
    expect("weight_kg", "too_small", weight_kg=0.009)    # NUMERIC(10,2) округлит 0.004 до 0.00 и нарушит CHECK
    expect("weight_kg", "too_small", weight_kg=0)
    expect("weight_kg", "too_small", weight_kg=-5)
    assert problem(weight_kg=100_000) is None
    expect("weight_kg", "too_large", weight_kg=100_000.01)


def test_volume_boundaries():
    assert problem(volume_m3=0.001) is None
    expect("volume_m3", "too_small", volume_m3=0.0009)
    assert problem(volume_m3=1000) is None
    expect("volume_m3", "too_large", volume_m3=1000.1)


def test_dimension_boundaries_and_integrality():
    for f in ("length_cm", "width_cm", "height_cm"):
        assert problem(**{f: 1}) is None and problem(**{f: 2000}) is None
        expect(f, "too_small", **{f: 0})
        expect(f, "too_small", **{f: -1})
        expect(f, "too_large", **{f: 2001})
        expect(f, "too_large", **{f: 2**31})                 # int32 колонки не переполняется молча
        expect(f, "not_integer", **{f: 10.5})
        assert problem(**{f: 10.0}) is None


def test_cargo_value_boundaries():
    assert problem(cargo_value=0) is None
    assert problem(cargo_value=100_000_000_000) is None
    expect("cargo_value", "too_large", cargo_value=100_000_000_001)
    expect("cargo_value", "too_small", cargo_value=-0.01)


def test_nan_infinity_bool_and_strings_are_not_numbers():
    for bad in (float("nan"), float("inf"), float("-inf")):
        expect("weight_kg", "not_number", weight_kg=bad)
        expect("cargo_value", "not_number", cargo_value=bad)   # NaN иначе лёг бы в NUMERIC как есть
    expect("weight_kg", "not_number", weight_kg=True)
    expect("volume_m3", "not_number", volume_m3="12")
    expect("length_cm", "not_number", length_cm=[1])


def test_limits_fit_the_columns_in_schema_sql():
    schema = (ROOT.parent / "db" / "schema.sql").read_text(encoding="utf-8")

    def numeric(col):
        m = re.search(rf"^\s*{col}\s+NUMERIC\((\d+),(\d+)\)", schema, re.M)
        assert m, f"в schema.sql нет NUMERIC у {col}"
        precision, scale = int(m.group(1)), int(m.group(2))
        return 10 ** (precision - scale), 10 ** -scale

    for col, (lo, hi) in (("weight_kg", oi.WEIGHT_KG_RANGE), ("volume_m3", oi.VOLUME_M3_RANGE),
                          ("cargo_value", oi.CARGO_VALUE_RANGE)):
        cap, step = numeric(col)
        assert hi < cap, f"{col}: максимум {hi} не помещается в колонку (< {cap})"
        if col != "cargo_value":
            assert lo >= step, f"{col}: минимум {lo} меньше шага колонки {step} — округлится в 0"
    for col in ("length_cm", "width_cm", "height_cm"):
        assert re.search(rf"^\s*{col}\s+INTEGER\b", schema, re.M)
    assert oi.DIMENSION_CM_RANGE[1] < 2**31


def test_windows_must_be_consistent():
    expect("windows", "inconsistent", pickup_window_end=NOW + H)                      # конец == начало
    expect("windows", "inconsistent", delivery_window_end=NOW + 3 * H)                # конец == начало
    expect("windows", "inconsistent", delivery_window_start=NOW + H - timedelta(minutes=30))     # доставка раньше забора


def test_a_missing_or_wrong_window_names_the_field():
    expect("pickup_window_start", "required", pickup_window_start=None)
    expect("delivery_window_end", "bad_type", delivery_window_end="2026-10-17T10:00:00Z")


def test_naive_times_are_treated_as_utc_like_the_database_check():
    naive = NOW.replace(tzinfo=None)
    out = prepare_new_order(good(pickup_window_start=naive + H, pickup_window_end=naive + 4 * H,
                                 delivery_window_start=naive + 3 * H, delivery_window_end=naive + 24 * H), NOW, public=True)
    assert out["pickup_window_start"] == NOW + H and out["pickup_window_start"].utcoffset() == timedelta(0)


def test_absurd_dates_are_rejected_for_everyone():
    far = datetime(9999, 1, 1, tzinfo=timezone.utc)
    ancient = datetime(1, 1, 2, tzinfo=timezone.utc)
    for public in (True, False):
        expect("windows", "out_of_range", public=public, delivery_window_end=far)
        expect("windows", "out_of_range", public=public, pickup_window_start=ancient, delivery_window_start=ancient + H,
               pickup_window_end=ancient + 2 * H, delivery_window_end=ancient + 3 * H)


def test_public_time_horizon_boundaries_exact():
    # окно забора может кончиться не раньше, чем час назад
    ok = dict(pickup_window_start=NOW - 5 * H, pickup_window_end=NOW - H, delivery_window_start=NOW - 4 * H, delivery_window_end=NOW + H)
    assert problem(**ok) is None
    expect("windows", "in_past", **{**ok, "pickup_window_end": NOW - H - timedelta(seconds=1)})
    # доставка может начаться не позже, чем через 365 суток
    far_ok = dict(pickup_window_start=NOW + timedelta(days=364), pickup_window_end=NOW + timedelta(days=364, hours=1),
                  delivery_window_start=NOW + timedelta(days=365), delivery_window_end=NOW + timedelta(days=365, hours=1))
    assert problem(**far_ok) is None
    expect("windows", "too_far", **{**far_ok, "delivery_window_start": NOW + timedelta(days=365, seconds=1),
                                    "delivery_window_end": NOW + timedelta(days=366)})


def test_dispatcher_is_not_bound_by_the_public_time_horizon_but_by_structure():
    past = dict(pickup_window_start=NOW - 5 * 24 * H, pickup_window_end=NOW - 4 * 24 * H,
                delivery_window_start=NOW - 4 * 24 * H, delivery_window_end=NOW - 3 * 24 * H)
    expect("windows", "in_past", public=True, **past)
    assert problem(public=False, **past) is None            # задним числом диспетчеру можно
    expect("weight_kg", "too_large", public=False, weight_kg=1e12)   # а структурные границы — для всех


# =========================================================== настройки лимитов

def test_default_config_values():
    cfg = load_intake_config({})
    assert (cfg.per_ip_10min, cfg.per_ip_day, cfg.global_hour, cfg.global_day) == (5, 30, 60, 400)
    assert cfg.attempts_per_ip_10min == 30 and cfg.max_inflight == 2


def test_env_overrides_and_rejects_bad_values_with_the_variable_name():
    cfg = load_intake_config({"PUBLIC_ORDERS_PER_IP_10MIN": " 8 ", "PUBLIC_ORDERS_GLOBAL_DAY": "1000"})
    assert cfg.per_ip_10min == 8 and cfg.global_day == 1000 and cfg.per_ip_day == 30
    for name, raw in (("PUBLIC_ORDERS_PER_IP_DAY", "abc"), ("PUBLIC_ORDERS_GLOBAL_HOUR", "0"),
                      ("PUBLIC_ORDERS_PER_IP_10MIN", "-3"), ("PUBLIC_ORDERS_GLOBAL_DAY", "10000000"),
                      ("PUBLIC_ORDERS_PER_IP_DAY", "2.5")):
        try:
            load_intake_config({name: raw})
        except IntakeConfigError as exc:
            assert name in str(exc), (name, str(exc))
        else:
            raise AssertionError(f"{name}={raw!r} должно быть отвергнуто (режима «лимитов нет» не бывает)")
    try:
        load_intake_config({"PUBLIC_ORDERS_PER_IP_DAY": "x", "PUBLIC_ORDERS_GLOBAL_HOUR": "0"})
    except IntakeConfigError as exc:
        assert "PUBLIC_ORDERS_PER_IP_DAY" in str(exc) and "PUBLIC_ORDERS_GLOBAL_HOUR" in str(exc)   # обе ошибки сразу


# =========================================================== ограничитель

class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def guard(clock=None, **cfg):
    clock = clock or Clock()
    base = dict(per_ip_10min=5, per_ip_day=30, global_hour=60, global_day=400, attempts_per_ip_10min=30, max_inflight=2)
    base.update(cfg)
    return IntakeGuard(IntakeConfig(**base), clock=clock), clock


def admit_and_release(g, ip):
    r = g.begin_geocoding(ip)
    if r is None:
        g.end_geocoding()
    return r


def test_attempts_are_capped_per_ip_and_independent_between_ips():
    g, clock = guard()
    assert all(g.check_attempt("1.1.1.1") is None for _ in range(30))
    r = g.check_attempt("1.1.1.1")
    assert r and (r.status, r.code) == (429, "too_many_requests") and r.retry_after_s == 600
    assert g.check_attempt("2.2.2.2") is None
    clock.t += 599
    r = g.check_attempt("1.1.1.1")
    assert r and r.retry_after_s == 1                       # ровно секунда до освобождения
    clock.t += 1
    assert g.check_attempt("1.1.1.1") is None               # окно прошло — снова можно


def test_retry_after_never_underestimates_with_fractional_clocks():
    # Целые секунды скрывали бы округление вниз: клиент, послушавшийся «подождите N с», приходил бы раньше
    # времени и снова получал отказ. После ожидания ровно retry_after_s заявка ОБЯЗАНА пройти.
    for frac in (0.0, 0.2, 0.5, 0.9):
        g, clock = guard(per_ip_10min=2)
        clock.t = 1000.0 + frac
        for _ in range(2):
            assert admit_and_release(g, "ip") is None
            clock.t += 0.4
        r = admit_and_release(g, "ip")
        assert r and r.code == "rate_limited" and r.retry_after_s >= 1
        clock.t += r.retry_after_s
        assert admit_and_release(g, "ip") is None, f"frac={frac}: подождали {r.retry_after_s} с, а заявку всё равно не приняли"
        g2, clock2 = guard(attempts_per_ip_10min=1)
        clock2.t = 50.3 + frac
        g2.check_attempt("x")
        clock2.t += 0.3
        r2 = g2.check_attempt("x")
        clock2.t += r2.retry_after_s
        assert g2.check_attempt("x") is None


def test_a_rejected_attempt_is_not_recorded_so_the_block_does_not_extend_itself():
    g, clock = guard(attempts_per_ip_10min=2)
    g.check_attempt("ip"); g.check_attempt("ip")
    for _ in range(50):
        assert g.check_attempt("ip") is not None
    clock.t += 600
    assert g.check_attempt("ip") is None                    # 50 отказов окно не продлили


def test_per_ip_ten_minute_quota_and_exact_retry_after():
    g, clock = guard()
    for _ in range(5):
        assert admit_and_release(g, "1.1.1.1") is None
        clock.t += 10
    r = admit_and_release(g, "1.1.1.1")
    assert r and (r.status, r.code) == (429, "rate_limited")
    assert r.retry_after_s == 600 - 50                      # первое событие было 50 с назад
    clock.t += 550
    assert admit_and_release(g, "1.1.1.1") is None


def test_per_ip_daily_quota():
    g, clock = guard(per_ip_10min=5, per_ip_day=12)
    admitted = 0
    for _ in range(4):                                      # 4 пачки по 5 с паузой 11 минут (ограничение 10 мин не мешает)
        for _ in range(5):
            if admit_and_release(g, "ip") is None:
                admitted += 1
        clock.t += 11 * 60
    assert admitted == 12
    r = admit_and_release(g, "ip")
    assert r and r.code == "rate_limited" and r.retry_after_s > 600     # ждать надо уже до конца суточного окна


def test_global_hourly_cap_is_a_503_and_does_not_consume_the_ip_quota():
    g, clock = guard(global_hour=10, per_ip_10min=5)
    for i in range(10):
        assert admit_and_release(g, f"10.0.0.{i}") is None
    r = admit_and_release(g, "10.9.9.9")
    assert (r.status, r.code) == (503, "intake_limited") and r.retry_after_s >= 1
    assert len(g._per_ip["10.9.9.9"]["short"].events) == 0      # отказ по общему потолку квоту этого IP не тронул
    assert g.inflight == 0
    clock.t += 3600
    assert admit_and_release(g, "10.9.9.9") is None


def test_global_daily_cap():
    g, clock = guard(global_hour=1000, global_day=20, per_ip_10min=1000, per_ip_day=1000)
    for i in range(20):
        assert admit_and_release(g, f"ip{i}") is None
        clock.t += 1000
    r = admit_and_release(g, "ip-new")
    assert r and (r.status, r.code) == (503, "intake_limited")


def test_per_ip_rejection_wins_over_global_and_does_not_consume_global():
    g, _ = guard(per_ip_10min=1, global_hour=1)
    assert admit_and_release(g, "a") is None
    r = admit_and_release(g, "a")
    assert r.code == "rate_limited"                          # оба лимита исчерпаны, но виноват этот IP
    assert len(g._global_hour.events) == 1


def test_inflight_gate_limits_parallel_geocoding_and_does_not_burn_quota():
    g, _ = guard(max_inflight=2)
    assert g.begin_geocoding("a") is None and g.begin_geocoding("b") is None
    r = g.begin_geocoding("c")
    assert (r.status, r.code, r.retry_after_s) == (503, "intake_busy", 5)
    assert "c" not in g._per_ip or len(g._per_ip["c"]["short"].events) == 0
    assert len(g._global_hour.events) == 2
    g.end_geocoding()
    assert g.begin_geocoding("c") is None                    # место освободилось
    for _ in range(5):
        g.end_geocoding()
    assert g.inflight == 0                                   # лишние освобождения не уводят счётчик в минус
    assert g.begin_geocoding("d") is None and g.inflight == 1


def test_a_rejected_request_does_not_keep_a_gate_slot():
    g, _ = guard(per_ip_10min=1, max_inflight=3)
    assert g.begin_geocoding("a") is None
    for _ in range(10):
        assert g.begin_geocoding("a") is not None
    assert g.inflight == 1


def test_tracked_keys_are_bounded_and_idle_ones_go_first():
    g, clock = guard(per_ip_10min=100, max_inflight=1000)
    for i in range(3):
        g.begin_geocoding(f"old{i}")
        g.end_geocoding()
    clock.t += 90_000                                        # все записи устарели (> суток)
    g2 = IntakeGuard(g.cfg, clock=clock, max_keys=3)
    for i in range(3):
        g2.begin_geocoding(f"x{i}"); g2.end_geocoding()
    clock.t += 90_000
    g2.begin_geocoding("fresh"); g2.end_geocoding()
    assert len(g2._per_ip) <= 3 and "fresh" in g2._per_ip
    # когда «живые» заполнили таблицу — вытесняется самый старый, а не растёт память
    g3 = IntakeGuard(g.cfg, clock=clock, max_keys=3)
    for ip in ("a", "b", "c", "d"):
        g3.check_attempt(ip)
    assert len(g3._attempts) == 3 and "a" not in g3._attempts and "d" in g3._attempts


def _race(method_name, **cfg):
    # Без замка потоки проходят проверку «до записи» все вместе и принимают больше квоты. Чтобы гонка
    # воспроизводилась, запись замедляем. Лимит (37) НЕ кратен числу потоков (8): при кратном потоки идут
    # «в ногу» и перелёта не видно даже без замка — так живая мутация и пережила первую версию этого теста.
    import time as _time
    original_add = oi._Log.add

    def slow_add(self, now):
        _time.sleep(0.002)
        original_add(self, now)

    oi._Log.add = slow_add
    try:
        g, _ = guard(**cfg)
        accepted = []

        def worker():
            n = 0
            for _ in range(25):
                if getattr(g, method_name)("same-ip") is None:
                    n += 1
            accepted.append(n)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return g, sum(accepted)
    finally:
        oi._Log.add = original_add


def test_geocoding_quota_check_and_record_are_atomic_across_threads():
    g, accepted = _race("begin_geocoding", per_ip_10min=37, per_ip_day=10_000, global_hour=10_000,
                        global_day=10_000, max_inflight=10**6)
    assert accepted == 37, accepted
    assert g.inflight == 37


def test_attempt_cap_check_and_record_are_atomic_across_threads():
    _, accepted = _race("check_attempt", attempts_per_ip_10min=37)
    assert accepted == 37, accepted


def test_global_cap_is_atomic_across_threads_and_ips():
    # общий потолок — один на всех: потоки с РАЗНЫХ адресов тоже не должны его перелетать
    import time as _time
    original_add = oi._Log.add

    def slow_add(self, now):
        _time.sleep(0.002)
        original_add(self, now)

    oi._Log.add = slow_add
    try:
        g, _ = guard(global_hour=37, per_ip_10min=1000, per_ip_day=1000, global_day=1000, max_inflight=10**6)
        accepted = []

        def worker(i):
            n = 0
            for _ in range(25):
                if g.begin_geocoding(f"ip{i}") is None:
                    n += 1
            accepted.append(n)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sum(accepted) == 37, sum(accepted)
    finally:
        oi._Log.add = original_add


# =========================================================== роутер create_order (по исходнику)

def _create_order():
    src = (APP / "routers" / "orders.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "create_order")
    return src, fn


def _parents(root):
    parent = {}
    for node in ast.walk(root):
        for child in ast.iter_child_nodes(node):
            parent[child] = node
    return parent


def _calls(fn, name):
    out = []
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            called = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if called == name:
                out.append(n)
    return out


def _pos(node):
    return (node.lineno, node.col_offset)


def test_create_order_is_still_public_and_the_principal_is_only_optional():
    src, fn = _create_order()
    deco = fn.decorator_list[0]
    assert not any(kw.arg == "dependencies" for kw in deco.keywords), "публичный путь не должен получить require_*"
    args = [a.arg for a in fn.args.args]
    assert args[:3] == ["payload", "request", "principal"]
    default = fn.args.defaults[args.index("principal") - len(args)]
    assert "Depends(optional_principal)" in ast.get_source_segment(src, default)
    signature = "\n".join(src.splitlines()[fn.lineno - 1:fn.body[0].lineno - 1])
    assert "require_dispatcher" not in signature and "require_actor" not in signature


def test_cheap_checks_come_before_expensive_ones():
    src, fn = _create_order()
    attempt = _pos(_calls(fn, "check_attempt")[0])
    prepare = _pos(_calls(fn, "prepare_new_order")[0])
    begin = _pos(_calls(fn, "begin_geocoding")[0])
    geocodes = [_pos(c) for c in _calls(fn, "_geocode_or_http")]
    opened = _pos(_calls(fn, "get_conn")[0])
    assert attempt < prepare < begin < min(geocodes) <= max(geocodes) < opened


def test_the_geocoder_is_never_called_inside_the_database_transaction():
    src, fn = _create_order()
    parent = _parents(fn)
    for call in _calls(fn, "_geocode_or_http") + _calls(fn, "geocode_address"):
        node = call
        while node in parent:
            node = parent[node]
            if isinstance(node, ast.With):
                assert "get_conn" not in ast.get_source_segment(src, node.items[0].context_expr), "геокодер внутри транзакции БД"
    # и сама транзакция не держит ничего, кроме вставок
    with_conn = next(n for n in ast.walk(fn) if isinstance(n, ast.With) and "get_conn" in ast.get_source_segment(src, n.items[0].context_expr))
    assert not _calls(with_conn, "_geocode_or_http") and not _calls(with_conn, "geocode_address")


def test_validation_failure_is_a_422_with_a_machine_code_before_any_quota_is_spent():
    src, fn = _create_order()
    parent = _parents(fn)
    prep = _calls(fn, "prepare_new_order")[0]
    kws = {k.arg: ast.get_source_segment(src, k.value) for k in prep.keywords}
    assert kws == {"public": "public"}
    assert "datetime.now(timezone.utc)" in ast.get_source_segment(src, prep)
    try_node = parent[parent[prep]]
    assert isinstance(try_node, ast.Try) and any(h.type.id == "OrderProblem" for h in try_node.handlers)
    handler = ast.get_source_segment(src, try_node.handlers[0])
    assert "_problem_to_http(exc)" in handler
    conv = src[src.index("def _problem_to_http"):src.index("def _raise_rejection")]
    assert "422" in conv and '"invalid_order"' in conv and "exc.field" in conv and "exc.reason" in conv


def test_only_anonymous_callers_are_limited_and_the_slot_is_always_released():
    src, fn = _create_order()
    parent = _parents(fn)
    assert re.search(r"public = principal is None or principal\.role != ROLE_DISPATCHER", src)
    for name in ("check_attempt", "begin_geocoding", "end_geocoding"):
        calls = _calls(fn, name)
        assert len(calls) == 1, name
        node, guarded = calls[0], False
        while node in parent:
            node = parent[node]
            if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "public":
                guarded = True
        assert guarded, f"{name}: вызывается не только для анонимов — диспетчер попал бы под лимиты"
    end = _calls(fn, "end_geocoding")[0]
    node = end
    while node in parent and not isinstance(node, ast.Try):
        node = parent[node]
    assert isinstance(node, ast.Try) and end in [n for s in node.finalbody for n in ast.walk(s)], "end_geocoding не в finally"
    body_calls = [c for s in node.body for c in ast.walk(s) if isinstance(c, ast.Call)]
    assert any(getattr(c.func, "id", None) == "_geocode_or_http" for c in body_calls), "finally должен охватывать геокодирование"
    # и место берётся ДО try, иначе при отказе его нечем было бы отпускать
    assert _pos(_calls(fn, "begin_geocoding")[0]) < _pos(node)


def test_the_insert_binds_exactly_the_prepared_values_not_the_raw_payload():
    src, fn = _create_order()
    seg = ast.get_source_segment(src, fn)
    assert seg.count("model_dump(") == 1 and "prepare_new_order(payload.model_dump()" in seg
    sql = re.search(r"INSERT INTO orders(.*?)RETURNING", seg, re.S).group(1)
    binds = set(re.findall(r":(\w+)", sql))
    prepared = set(prepare_new_order(good(), NOW, public=True)) - {"pickup_address_text", "delivery_address_text"}
    prepared |= {"pickup_address_id", "delivery_address_id", "created_by"}
    assert binds == prepared, (binds ^ prepared)
    # автор — только у заявки диспетчера и только из подтверждённой учётной записи, не из тела запроса
    assert 'order["created_by"] = None if public else principal.user_id' in seg
    assert "created_by" not in set(prepare_new_order(good(created_by="x"), NOW, public=True)), "created_by не должен приходить из тела"
    assert re.search(r"\n\s+order,\n\s+\)\.mappings\(\)\.one\(\)", seg), "параметры вставки — не подготовленный словарь"


def test_database_check_violations_are_a_422_not_a_500():
    src, fn = _create_order()
    handlers = [h for t in ast.walk(fn) if isinstance(t, ast.Try) for h in t.handlers]
    segs = [ast.get_source_segment(src, h) for h in handlers]
    assert any("IntegrityError" in s and "422" in s for s in segs)


def test_geocoder_failures_map_to_422_and_503_and_patch_uses_the_same_mapping():
    src = (APP / "routers" / "orders.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_geocode_or_http")
    handlers = {h.type.id: h for t in ast.walk(fn) if isinstance(t, ast.Try) for h in t.handlers}
    assert set(handlers) == {"GeocodingError", "GeocodingUnavailable"}

    def raised(handler):
        call = next(n for n in ast.walk(handler) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "HTTPException")
        status = next(k.value.value for k in call.keywords if k.arg == "status_code")
        return status, ast.get_source_segment(src, call)

    status, seg = raised(handlers["GeocodingError"])
    assert status == 422 and '"address_not_found"' in seg
    status, seg = raised(handlers["GeocodingUnavailable"])
    assert status == 503 and '"geocoder_unavailable"' in seg and '"Retry-After"' in seg
    assert "geocode_address(" not in src.replace("geocode_address(raw_text)", "").replace("import geocode_address", "")  # единственный вызов — в _geocode_or_http
    assert "_insert_address(conn, new_text, text_key)" in src


def test_rejections_carry_retry_after_both_in_body_and_header():
    src = (APP / "routers" / "orders.py").read_text(encoding="utf-8")
    body = src[src.index("def _raise_rejection"):src.index('@router.post("", response_model=OrderOut)')]
    assert "rejection.status" in body and '"Retry-After"' in body and '"retry_after_s"' in body and "rejection.code" in body


def test_main_validates_intake_settings_at_import_before_routers():
    main = (APP / "main.py").read_text(encoding="utf-8")
    assert main.index("\norders.intake_guard()") < main.index("app.include_router(")


def test_intake_guard_is_a_single_cached_instance():
    src = (APP / "routers" / "orders.py").read_text(encoding="utf-8")
    assert re.search(r"@lru_cache\(maxsize=1\)\ndef intake_guard\(\)", src)
    assert "load_intake_config(os.environ)" in src


def test_settings_are_documented_in_env_example():
    env = (ROOT.parent / ".env.example").read_text(encoding="utf-8")
    for name, _ in oi._ENV_FIELDS:
        assert name in env, f"{name} не описана в .env.example"


def test_compose_passes_the_limit_variables_into_the_container():
    # переменные в docker-compose передаются поимённо: без строки здесь значение из .env до backend не дойдёт
    compose = (ROOT.parent / "docker-compose.yml").read_text(encoding="utf-8")
    for name, _ in oi._ENV_FIELDS:
        assert f"{name}: ${{{name}:-}}" in compose, f"{name} не передаётся в контейнер backend"


# =========================================================== PATCH /orders: проверка присланных полей

def changes_problem(changes, now=NOW):
    try:
        prepare_order_changes(changes, now)
    except OrderProblem as exc:
        return (exc.field, exc.reason)
    return None


def test_patch_validates_only_what_was_sent_and_adds_nothing():
    assert prepare_order_changes({"client_phone": "+998 90 123-45-67"}, NOW) == {"client_phone": "+998 90 123-45-67"}
    assert prepare_order_changes({"weight_kg": 12.5}, NOW) == {"weight_kg": 12.5}
    out = prepare_order_changes({"pickup_address_text": "  Ташкент,\n ул. Навои 1 ", "is_fragile": 1}, NOW)
    assert out == {"pickup_address_text": "Ташкент, ул. Навои 1", "is_fragile": True}
    assert out["is_fragile"] is True and prepare_order_changes({"is_stackable": 0}, NOW)["is_stackable"] is False   # 1 == True в Python: сравнивать надо по типу


def test_patch_uses_the_same_boundaries_as_creation():
    assert changes_problem({"weight_kg": 0.009}) == ("weight_kg", "too_small")
    assert changes_problem({"weight_kg": 100_000.01}) == ("weight_kg", "too_large")
    assert changes_problem({"weight_kg": float("nan")}) == ("weight_kg", "not_number")
    assert changes_problem({"volume_m3": 1000.1}) == ("volume_m3", "too_large")
    for f in ("length_cm", "width_cm", "height_cm"):
        assert changes_problem({f: 0}) == (f, "too_small") and changes_problem({f: 2001}) == (f, "too_large")
        assert changes_problem({f: 10.5}) == (f, "not_integer") and changes_problem({f: 2**31}) == (f, "too_large")
        assert changes_problem({f: 2000}) is None and changes_problem({f: 1}) is None
    assert changes_problem({"cargo_value": 1e11 + 1}) == ("cargo_value", "too_large")
    assert changes_problem({"cargo_value": float("inf")}) == ("cargo_value", "not_number")
    assert changes_problem({"pickup_address_text": "x" * 301}) == ("pickup_address_text", "too_long")
    assert changes_problem({"delivery_address_text": "ab"}) == ("delivery_address_text", "too_short")
    assert changes_problem({"client_name": "x" * 121}) == ("client_name", "too_long")
    assert changes_problem({"client_phone": "позвоните"}) == ("client_phone", "bad_phone")
    assert changes_problem({"pickup_address_text": "Ташкент\x00"}) == ("pickup_address_text", "bad_chars")


def test_patch_null_means_clear_only_for_the_nullable_fields():
    out = prepare_order_changes({"client_name": None, "client_phone": "  ", "cargo_value": None}, NOW)
    assert out == {"client_name": None, "client_phone": None, "cargo_value": None}
    for f in ("weight_kg", "volume_m3", "length_cm", "width_cm", "height_cm", "is_fragile", "is_stackable",
              "pickup_address_text", "delivery_address_text", *oi._WINDOW_FIELDS):
        assert changes_problem({f: None}) is not None and changes_problem({f: None})[1] == "required", f


def test_patch_windows_are_normalised_and_bounded_but_not_horizon_limited():
    naive = (NOW + H).replace(tzinfo=None)
    out = prepare_order_changes({"pickup_window_start": naive}, NOW)
    assert out["pickup_window_start"] == NOW + H and out["pickup_window_start"].tzinfo is not None
    assert changes_problem({"pickup_window_start": NOW - timedelta(days=5)}) is None          # задним числом диспетчеру можно
    assert changes_problem({"delivery_window_end": datetime(9999, 1, 1, tzinfo=timezone.utc)}) == ("windows", "out_of_range")
    assert changes_problem({"delivery_window_end": "2026-10-17T10:00:00Z"}) == ("delivery_window_end", "bad_type")


def test_messages_name_fields_the_way_the_form_does_never_by_code_identifier():
    samples = [
        ("create", dict(weight_kg=1e12)), ("create", dict(volume_m3=0)), ("create", dict(length_cm=0)), ("create", dict(width_cm=10.5)),
        ("create", dict(pickup_address_text="x" * 400)), ("create", dict(delivery_address_text="a")), ("create", dict(client_name="x" * 200)),
        ("create", dict(cargo_value=-1)), ("create", dict(pickup_window_start=None)), ("create", dict(delivery_window_end="x")),
        ("create", dict(pickup_window_start=datetime(1, 1, 2, tzinfo=timezone.utc))),
    ]
    for _, over in samples:
        exc = problem(**over)
        assert exc is not None and "_" not in exc.message, exc and exc.message
    for ch in ({"weight_kg": 0}, {"length_cm": None}, {"pickup_window_end": "x"}, {"delivery_address_text": "x" * 400}):
        try:
            prepare_order_changes(ch, NOW)
        except OrderProblem as exc:
            assert "_" not in exc.message, exc.message
        else:
            raise AssertionError(ch)
    assert "Вес, кг" in problem(weight_kg=1e12).message and "Адрес забора" in problem(pickup_address_text="x" * 400).message
    for field in list(oi.FIELD_LABELS):
        assert oi._label(field) != field
    # подписи каждого поля, которое проверяется, существуют
    for field in ("pickup_address_text", "delivery_address_text", "client_name", "client_phone", "weight_kg", "volume_m3", "length_cm",
                  "width_cm", "height_cm", "cargo_value", *oi._WINDOW_FIELDS):
        assert field in oi.FIELD_LABELS, field


def test_patch_leaves_unknown_keys_for_the_update_builder_to_reject():
    assert prepare_order_changes({"status": "delivered"}, NOW) == {"status": "delivered"}


def test_update_order_validates_before_touching_the_database_or_the_geocoder():
    src = (APP / "routers" / "orders.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "update_order")
    prep = _calls(fn, "prepare_order_changes")
    assert len(prep) == 1
    assert _pos(prep[0]) < _pos(_calls(fn, "get_conn")[0]) and _pos(prep[0]) < _pos(_calls(fn, "_insert_address")[0])
    parent = _parents(fn)
    node = prep[0]
    while node in parent and not isinstance(node, ast.Try):
        node = parent[node]
    assert isinstance(node, ast.Try) and any(h.type.id == "OrderProblem" for h in node.handlers)
    assert "_problem_to_http(exc)" in ast.get_source_segment(src, node.handlers[0])
    seg = ast.get_source_segment(src, fn)
    assert "changes = prepare_order_changes(changes, datetime.now(timezone.utc))" in seg


# =========================================================== развёртывание

def test_compose_forwards_the_proxy_address_setting_and_never_trusts_everyone_by_default():
    compose = (ROOT.parent / "docker-compose.yml").read_text(encoding="utf-8")
    assert "FORWARDED_ALLOW_IPS: ${FORWARDED_ALLOW_IPS:-127.0.0.1}" in compose
    assert "FORWARDED_ALLOW_IPS=*" not in compose and "forwarded-allow-ips=*" not in compose.lower()
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "forwarded-allow-ips" not in dockerfile.lower(), "адрес прокси задаётся переменной окружения, а не зашит в образ"
    env = (ROOT.parent / ".env.example").read_text(encoding="utf-8")
    assert "FORWARDED_ALLOW_IPS" in env


# =========================================================== геокодер

def _geocoding_module():
    try:
        import httpx  # noqa: F401
    except ImportError:
        stub = types.ModuleType("httpx")

        class HTTPError(Exception):
            pass

        stub.HTTPError = HTTPError
        stub.get = lambda *a, **k: None
        sys.modules["httpx"] = stub
    from app import geocoding
    return geocoding


class FakeResponse:
    def __init__(self, payload=None, status_error=None, json_error=None):
        self.payload, self.status_error, self.json_error = payload, status_error, json_error

    def raise_for_status(self):
        if self.status_error:
            raise self.status_error

    def json(self):
        if self.json_error:
            raise self.json_error
        return self.payload


def _with_response(geo, response_or_exc):
    def fake_get(*a, **k):
        if isinstance(response_or_exc, BaseException):
            raise response_or_exc
        return response_or_exc
    geo.httpx.get = fake_get
    geo._last_call_ts = 0.0
    geo._MIN_INTERVAL_SEC = 0.0


def test_geocoder_success_parses_numbers():
    geo = _geocoding_module()
    _with_response(geo, FakeResponse([{"lat": "41.31", "lon": "69.27", "display_name": "Ташкент"}]))
    assert geo.geocode_address("Ташкент") == {"lat": 41.31, "lon": 69.27, "display_name": "Ташкент"}


def test_geocoder_not_found_is_an_input_error_not_an_outage():
    geo = _geocoding_module()
    _with_response(geo, FakeResponse([]))
    try:
        geo.geocode_address("asdfgh")
    except geo.GeocodingError:
        pass
    else:
        raise AssertionError("ожидали GeocodingError")
    assert not issubclass(geo.GeocodingUnavailable, geo.GeocodingError)
    assert not issubclass(geo.GeocodingError, geo.GeocodingUnavailable)


def test_geocoder_outages_become_geocoding_unavailable():
    geo = _geocoding_module()
    http_error = geo.httpx.HTTPError("boom")
    cases = {
        "сеть/таймаут": http_error,
        "5xx": FakeResponse([{"lat": "1", "lon": "2"}], status_error=http_error),   # тело похоже на ответ, но статус — ошибка
        "не JSON": FakeResponse(json_error=ValueError("not json")),
        "не список": FakeResponse({"error": "rate limited"}),
        "нет lat": FakeResponse([{"lon": "1"}]),
        "lat не число": FakeResponse([{"lat": "abc", "lon": "1"}]),
        "элемент не словарь": FakeResponse(["x"]),
        "lat null": FakeResponse([{"lat": None, "lon": "1"}]),
    }
    for label, case in cases.items():
        _with_response(geo, case)
        try:
            geo.geocode_address("Ташкент")
        except geo.GeocodingUnavailable:
            pass
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"{label}: ожидали GeocodingUnavailable, получили {exc!r}") from exc
        else:
            raise AssertionError(f"{label}: ожидали GeocodingUnavailable")


def test_geocoder_pause_is_enforced_while_holding_the_lock():
    geo = _geocoding_module()
    _with_response(geo, FakeResponse([{"lat": "1", "lon": "2"}]))
    geo._MIN_INTERVAL_SEC = 1.0
    clock = {"t": 100.0}
    sleeps, held = [], []
    real_time = geo.time
    fake_time = types.SimpleNamespace(
        monotonic=lambda: clock["t"],
        sleep=lambda s: (sleeps.append(round(s, 3)), held.append(geo._throttle_lock.locked()), clock.__setitem__("t", clock["t"] + s)),
    )
    geo.time = fake_time
    try:
        geo._last_call_ts = 0.0
        geo.geocode_address("a")            # первый вызов: с прошлого прошло много — без паузы
        clock["t"] += 0.25
        geo.geocode_address("b")            # через 0.25 с — ждём оставшиеся 0.75
        geo.geocode_address("c")            # сразу — ждём полную секунду
    finally:
        geo.time = real_time
    assert sleeps == [0.75, 1.0], sleeps
    assert all(held), "пауза должна выдерживаться под замком, иначе параллельные потоки её обходят"


def test_geocoder_concurrent_callers_are_spaced_out():
    geo = _geocoding_module()
    _with_response(geo, FakeResponse([{"lat": "1", "lon": "2"}]))
    geo._MIN_INTERVAL_SEC = 0.05
    starts = []
    orig = geo.httpx.get

    def stamped(*a, **k):
        import time as _t
        starts.append(_t.monotonic())
        return orig(*a, **k)

    geo.httpx.get = stamped
    geo._last_call_ts = 0.0
    threads = [threading.Thread(target=geo.geocode_address, args=("x",)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    starts.sort()
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(starts) == 6 and min(gaps) >= 0.045, gaps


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
