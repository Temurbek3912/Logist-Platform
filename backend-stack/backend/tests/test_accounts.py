"""
Тесты логики учётных записей диспетчеров (app/services/auth.py): пароли, логины, действие сессии,
правила изменения записи. Без FastAPI и Postgres. Обвязка (роутеры, SQL) здесь НЕ запускалась —
о ней см. tests/test_accounts_wiring.py (разбор исходников) и HANDOFF.md.

Запуск: cd backend && python3 tests/test_accounts.py
"""
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import auth  # noqa: E402
from app.services.auth import (  # noqa: E402
    PASSWORD_MAX_LENGTH, PASSWORD_MESSAGES, SESSION_MESSAGES, account_change_problem, hash_password,
    normalize_login, password_problem, session_problem, verify_password,
)

PW = "correct horse battery"
ME = "9a1c5e7b-2d34-4f68-8b90-1c2d3e4f5a6b"
OTHER = "11111111-2222-4333-8444-555555555555"
T0 = 1_800_000_000


# ----------------------------------------------------------------- пароли

def test_hash_has_the_expected_shape_and_never_contains_the_password():
    h = hash_password(PW)
    parts = h.split("$")
    assert parts[:4] == ["scrypt", "16384", "8", "1"] and len(parts) == 6
    assert PW not in h and "horse" not in h


def test_same_password_gets_different_salts_and_both_verify():
    a, b = hash_password(PW), hash_password(PW)
    assert a != b and a.split("$")[4] != b.split("$")[4]
    assert verify_password(a, PW) and verify_password(b, PW)


def test_wrong_password_and_near_misses_are_rejected():
    h = hash_password(PW)
    for bad in ("", " ", PW + " ", PW.upper(), PW[:-1], PW + "x", "другой пароль", None):
        assert verify_password(h, bad) is False, bad


def test_unicode_and_long_passwords_work():
    for pw in ("пароль-на-русском-языке", "ключ 🔑 password!", "x" * PASSWORD_MAX_LENGTH):
        assert verify_password(hash_password(pw), pw)


def test_broken_or_foreign_hashes_never_verify_and_never_crash():
    h = hash_password(PW)
    salt = h.split("$")[4]
    bad_hashes = [
        None, "", "PLACEHOLDER_NOT_FOR_PROD", "scrypt", "scrypt$", "scrypt$16384$8$1$$", "a$b$c$d$e$f",
        "bcrypt$16384$8$1$" + salt + "$" + h.split("$")[5],
        "scrypt$16384$8$1$" + salt,                              # нет хеша
        "scrypt$16384$8$1$" + salt + "$" + "AAAA",               # хеш не той длины
        "scrypt$16384$8$1$!!!$!!!",                              # не base64
        "scrypt$1048576$8$1$" + salt + "$" + h.split("$")[5],    # чужие параметры: не даём базе заставить сервер съесть память
        "scrypt$16384$8$1$AAAA$" + h.split("$")[5],              # соль слишком короткая
        "x" * 5000,
        12345,
    ]
    for bad in bad_hashes:
        assert verify_password(bad, PW) is False, repr(bad)[:60]
        assert verify_password(bad, "PLACEHOLDER_NOT_FOR_PROD") is False


def test_a_missing_login_can_never_verify_even_with_the_password_the_dummy_hash_is_made_from():
    # Для несуществующего логина сравнение идёт с «пустышкой», посчитанной из слова `dummy`. Ответ ОБЯЗАН быть False
    # и для него: иначе любой мог бы войти под выдуманным логином, угадав слово из исходников.
    for stored in (None, "", "PLACEHOLDER_NOT_FOR_PROD", "garbage", "scrypt$1$2$3$4$5"):
        for pw in ("dummy", "dummy ", "Dummy", PW):
            assert verify_password(stored, pw) is False, (stored, pw)


def test_a_hash_with_a_too_short_salt_or_wrong_length_digest_is_not_accepted_even_if_it_is_genuine():
    weak = hash_password(PW, salt=b"abc")                   # посчитан честно, но соль слишком короткая
    assert verify_password(weak, PW) is False
    ok = hash_password(PW, salt=b"12345678")                 # 8 байт — допустимый минимум
    assert verify_password(ok, PW) is True
    parts = hash_password(PW).split("$")
    longer = "$".join(parts[:5] + [parts[5] + "AAAA"])       # хеш длиннее 32 байт
    assert verify_password(longer, PW) is False


def test_placeholder_of_driver_accounts_cannot_be_used_to_log_in():
    # записи водителей заведены с этой заглушкой вместо хеша — «войти» по ней нельзя ни с каким паролем
    stub = "PLACEHOLDER_NOT_FOR_PROD"
    for pw in (stub, "", "password", PW):
        assert verify_password(stub, pw) is False


def test_verify_always_does_the_expensive_work_so_timing_does_not_reveal_a_login():
    real = hash_password(PW)
    verify_password(real, "warm up")
    def took(stored):
        t = time.perf_counter()
        verify_password(stored, "some password value")
        return time.perf_counter() - t
    t_real, t_missing, t_broken = (min(took(x) for _ in range(4)) for x in (real, None, "PLACEHOLDER_NOT_FOR_PROD"))
    # у несуществующего логина и у заглушки время того же порядка, что у настоящей записи (а не «мгновенно»)
    assert t_missing > t_real * 0.5 and t_broken > t_real * 0.5, (t_real, t_missing, t_broken)
    assert t_real > 0.005, "scrypt не выполняется? слишком быстро"


# ----------------------------------------------------------------- логины

def test_login_normalisation():
    assert normalize_login(" Ali.Valiyev ") == "ali.valiyev"
    assert normalize_login("ADMIN") == "admin"
    assert normalize_login("a-b_c.1") == "a-b_c.1"
    assert normalize_login("a" * 40) == "a" * 40


def test_bad_logins_are_rejected():
    for bad in (None, 5, "", "ab", "a" * 41, "-ab", ".ab", "a b", "али", "a@b.c", "ab;", "a\nb", "ab\x00", "a/b", "A\u0301bc"):
        assert normalize_login(bad) is None, repr(bad)


# ----------------------------------------------------------------- требования к паролю

def test_password_requirements():
    assert password_problem("a" * 10) is None
    assert password_problem("a" * 9) == "too_short"
    assert password_problem("a" * PASSWORD_MAX_LENGTH) is None
    assert password_problem("a" * (PASSWORD_MAX_LENGTH + 1)) == "too_long"
    assert password_problem(None) == "too_short" and password_problem(12345678901) == "too_short"


def test_placeholders_and_login_as_password_are_refused():
    assert password_problem("change-me-please") == "placeholder"
    assert password_problem("ПАРОЛЬ-ЗАГЛУШКА") != "ok"
    assert password_problem("alisher.valiyev", "alisher.valiyev") == "same_as_login"
    assert password_problem("  Alisher.Valiyev ", "alisher.valiyev") == "same_as_login"
    assert password_problem("alisher.valiyev", "other.login") is None


def test_every_problem_code_has_a_message():
    for code in ("too_short", "too_long", "placeholder", "same_as_login"):
        assert PASSWORD_MESSAGES[code]


# ----------------------------------------------------------------- действие сессии

def acct(**over):
    base = {"role": "dispatcher", "is_active": True, "sessions_valid_after": None}
    base.update(over)
    return base


def at(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def test_a_normal_active_account_keeps_its_session():
    assert session_problem(acct(), T0) is None
    assert session_problem(acct(role="admin"), T0) is None


def test_missing_driver_and_unknown_role_rows_are_not_dispatcher_sessions():
    assert session_problem(None, T0) == "account_missing"
    assert session_problem(acct(role="driver"), T0) == "account_missing"    # токен диспетчера не должен открыться записью водителя
    assert session_problem(acct(role="root"), T0) == "account_missing"
    assert session_problem({}, T0) == "account_missing"


def test_disabled_account_is_cut_off_immediately():
    assert session_problem(acct(is_active=False), T0) == "account_disabled"
    assert session_problem(acct(is_active=None), T0) == "account_disabled"


def test_tokens_issued_before_sessions_valid_after_are_revoked_exactly_at_the_boundary():
    row = acct(sessions_valid_after=at(T0 + 100))
    assert session_problem(row, T0 + 99) == "session_revoked"
    assert session_problem(row, T0 + 100) is None           # выдан в ту же секунду (новый токен после смены пароля) — жив
    assert session_problem(row, T0 + 101) is None


def test_fractional_valid_after_does_not_kill_the_token_issued_in_the_same_second():
    row = acct(sessions_valid_after=at(T0 + 100.9))
    assert session_problem(row, T0 + 100) is None and session_problem(row, T0 + 99) == "session_revoked"


def test_token_without_issue_time_or_odd_valid_after_is_treated_as_revoked_not_valid():
    assert session_problem(acct(sessions_valid_after=at(T0)), None) == "session_revoked"
    assert session_problem(acct(sessions_valid_after="2026-01-01"), T0) == "session_revoked"
    assert session_problem(acct(sessions_valid_after=None), None) is None   # отзывов не было — выдача не важна


def test_reenabling_an_account_does_not_revive_old_tokens_if_valid_after_was_set_on_disable():
    # администратор отключил запись в T0+50 (sessions_valid_after = T0+50), потом включил обратно
    row = acct(is_active=True, sessions_valid_after=at(T0 + 50))
    assert session_problem(row, T0) == "session_revoked" and session_problem(row, T0 + 60) is None


def test_every_session_problem_has_a_message():
    for code in ("account_missing", "account_disabled", "session_revoked"):
        assert SESSION_MESSAGES[code]


# ----------------------------------------------------------------- правила изменения записи

def target(**over):
    base = {"id": OTHER, "role": "dispatcher", "is_active": True}
    base.update(over)
    return base


def test_ordinary_edits_are_allowed():
    assert account_change_problem(target(), {"full_name": "Новое имя"}, ME, 0) is None
    assert account_change_problem(target(), {"is_active": False}, ME, 0) is None
    assert account_change_problem(target(), {"is_admin": True}, ME, 0) is None
    assert account_change_problem(target(is_active=False), {"is_active": True}, ME, 0) is None


def test_nobody_can_disable_or_demote_themselves():
    me = target(id=ME, role="admin")
    assert account_change_problem(me, {"is_active": False}, ME, 5) == "cannot_modify_self"
    assert account_change_problem(me, {"is_admin": False}, ME, 5) == "cannot_modify_self"
    assert account_change_problem(me, {"is_admin": False, "is_active": False}, ME, 5) == "cannot_modify_self"
    assert account_change_problem(me, {"full_name": "Я"}, ME, 0) is None               # имя себе менять можно
    assert account_change_problem(me, {"is_admin": True, "is_active": True}, ME, 0) is None
    assert account_change_problem(target(id=ME.upper(), role="admin"), {"is_active": False}, ME, 5) == "cannot_modify_self"


def test_the_last_active_admin_cannot_be_removed_by_someone_else_either():
    last = target(role="admin")
    assert account_change_problem(last, {"is_active": False}, ME, 0) == "last_admin"
    assert account_change_problem(last, {"is_admin": False}, ME, 0) == "last_admin"
    assert account_change_problem(last, {"is_active": False}, ME, 1) is None            # другой администратор остаётся
    assert account_change_problem(last, {"is_admin": False}, ME, 1) is None
    assert account_change_problem(last, {"full_name": "x"}, ME, 0) is None


def test_inactive_admin_is_not_a_seat_to_protect_and_dispatchers_are_never_last():
    assert account_change_problem(target(role="admin", is_active=False), {"is_admin": False}, ME, 0) is None
    assert account_change_problem(target(role="dispatcher"), {"is_active": False}, ME, 0) is None


def test_promoting_keeps_the_seat():
    assert account_change_problem(target(role="admin"), {"is_admin": True}, ME, 0) is None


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
