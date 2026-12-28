"""
Тесты ядра аутентификации (app/services/auth.py): токены, коды доступа,
настройки, ограничение перебора, правила доступа. Без FastAPI и Postgres.

Особое внимание — попыткам обмана: подделанный/подменённый токен, чужой
ключ, истёкший срок, повышение роли правкой содержимого, токен без
подписи. Эти тесты проверялись мутациями (см. HANDOFF.md): сознательная
поломка проверки подписи/срока/роли обязана их ронять.

Запуск: cd backend && python3 tests/test_auth.py
"""
import base64
import hashlib
import hmac
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services import auth  # noqa: E402
from app.services.auth import (  # noqa: E402
    AuthConfigError, LoginThrottle, Principal, TokenError,
    access_code_lookup_hash, bearer_token_from_header, check_dispatcher_password,
    driver_access_error, generate_access_code, issue_token, load_auth_config,
    normalize_access_code, verify_token,
)

SECRET = "x" * 20 + "Kj3pQ9vLm2Zr7TnB5wYc"  # 40 символов, не «заготовка»
ENV = {"AUTH_SECRET": SECRET, "DISPATCHER_PASSWORD": "correct-horse-battery"}
CFG = load_auth_config(ENV)
DRIVER = "3f2b8c1e-7a4d-4e9b-9c55-0a1b2c3d4e5f"
UID = "9a1c5e7b-2d34-4f68-8b90-1c2d3e4f5a6b"   # id записи диспетчера в users
OTHER = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
T0 = 1_800_000_000


def rejects(fn, code):
    try:
        fn()
    except TokenError as e:
        assert e.code == code, f"ожидали {code}, получили {e.code}"
        return
    raise AssertionError(f"токен принят, а должен быть отклонён ({code})")


def b64e(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def sign_with(key, body):
    return b64e(hmac.new(key, body.encode(), hashlib.sha256).digest())


def forge(payload, key=None):
    """Токен с произвольным содержимым, подписанный `key` (по умолчанию — настоящим ключом токенов)."""
    key = key or hmac.new(CFG.secret, b"logist/token/v1", hashlib.sha256).digest()
    body = b64e(json.dumps(payload, separators=(",", ":")).encode())
    return f"{body}.{sign_with(key, body)}"


# ====================================================================== настройки

def test_valid_config_loads_with_defaults():
    assert CFG.dispatcher_session_s == 12 * 3600 and CFG.driver_session_s == 24 * 3600
    assert CFG.secret == SECRET.encode()


def test_missing_secrets_refuse_to_start_with_a_clear_message():
    for env in ({}, {"AUTH_SECRET": SECRET}, {"DISPATCHER_PASSWORD": "correct-horse-battery"}):
        try:
            load_auth_config(env)
        except AuthConfigError as e:
            assert "AUTH_SECRET" in str(e) or "DISPATCHER_PASSWORD" in str(e)
        else:
            raise AssertionError(f"запуск без настроек {env} не запрещён")


def test_both_problems_are_reported_at_once():
    try:
        load_auth_config({})
    except AuthConfigError as e:
        assert "AUTH_SECRET" in str(e) and "DISPATCHER_PASSWORD" in str(e)


def test_short_secret_and_short_password_rejected():
    for bad in ({**ENV, "AUTH_SECRET": "a" * 31}, {**ENV, "DISPATCHER_PASSWORD": "short"}):
        try:
            load_auth_config(bad)
        except AuthConfigError:
            continue
        raise AssertionError(f"слабая настройка принята: {bad}")


def test_placeholders_from_env_example_rejected():
    for bad in ({**ENV, "AUTH_SECRET": "change-me-" + "x" * 40},
                {**ENV, "AUTH_SECRET": "Replace_Me" + "y" * 40},
                {**ENV, "DISPATCHER_PASSWORD": "change-me-please"},
                {**ENV, "DISPATCHER_PASSWORD": "password123456"}):
        try:
            load_auth_config(bad)
        except AuthConfigError as e:
            assert "заготовк" in str(e)
            continue
        raise AssertionError(f"заготовка принята: {bad}")


def test_session_hours_parsed_and_bounded():
    cfg = load_auth_config({**ENV, "DISPATCHER_SESSION_HOURS": "8", "DRIVER_SESSION_HOURS": " 16 "})
    assert cfg.dispatcher_session_s == 8 * 3600 and cfg.driver_session_s == 16 * 3600
    for bad in ("0", "-3", "abc", "9999", "1.5"):
        try:
            load_auth_config({**ENV, "DRIVER_SESSION_HOURS": bad})
        except AuthConfigError:
            continue
        raise AssertionError(f"срок {bad!r} принят")


def test_dispatcher_password_check():
    assert check_dispatcher_password(CFG, "correct-horse-battery")
    for bad in ("", "wrong", "correct-horse-batter", "correct-horse-battery ", None):
        assert not check_dispatcher_password(CFG, bad)


def _read_env_file(path):
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def test_env_example_verbatim_cannot_start_a_server_with_a_known_password():
    # Самая частая ошибка — скопировать .env.example и забыть заменить значения. Такой
    # сервер не должен запускаться: пароль из репозитория знает каждый, кто его читал.
    example = _read_env_file(ROOT.parent / ".env.example")
    assert "AUTH_SECRET" in example and "DISPATCHER_PASSWORD" in example
    try:
        load_auth_config(example)
    except AuthConfigError as e:
        assert "заготовк" in str(e)
        assert "AUTH_SECRET" in str(e) and "DISPATCHER_PASSWORD" in str(e)
    else:
        raise AssertionError(".env.example, скопированный без правок, запускает сервер")


def test_compose_passes_every_auth_setting_to_the_backend():
    compose = (ROOT.parent / "docker-compose.yml").read_text(encoding="utf-8")
    for name in ("AUTH_SECRET", "DISPATCHER_PASSWORD", "DISPATCHER_SESSION_HOURS", "DRIVER_SESSION_HOURS"):
        assert f"{name}: ${{{name}:-}}" in compose, name


def test_empty_compose_substitution_is_treated_as_missing_not_as_a_value():
    # `${AUTH_SECRET:-}` без .env даёт пустую строку — это «не задано», запуск запрещён.
    try:
        load_auth_config({"AUTH_SECRET": "", "DISPATCHER_PASSWORD": "", "DISPATCHER_SESSION_HOURS": "", "DRIVER_SESSION_HOURS": ""})
    except AuthConfigError:
        pass
    else:
        raise AssertionError("пустые настройки приняты")
    cfg = load_auth_config({**ENV, "DISPATCHER_SESSION_HOURS": "", "DRIVER_SESSION_HOURS": ""})
    assert cfg.dispatcher_session_s == 12 * 3600 and cfg.driver_session_s == 24 * 3600  # пустой срок = по умолчанию


# ====================================================================== токены

def test_roundtrip_dispatcher_and_driver():
    t = issue_token(CFG, "dispatcher", user_id=UID, now=T0)
    assert verify_token(CFG, t, now=T0 + 10) == Principal("dispatcher", user_id=UID, issued_at=T0)
    t = issue_token(CFG, "driver", DRIVER, now=T0)
    assert verify_token(CFG, t, now=T0 + 10) == Principal("driver", DRIVER, issued_at=T0)


def test_dispatcher_user_id_is_normalized_and_signed():
    t = issue_token(CFG, "dispatcher", user_id=UID.upper(), now=T0)
    assert verify_token(CFG, t, now=T0).user_id == UID
    body, sig = t.split(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    evil = b64e(json.dumps({**payload, "u": OTHER}, separators=(",", ":")).encode())
    rejects(lambda: verify_token(CFG, f"{evil}.{sig}", now=T0), "bad_signature")   # чужой id записи подписью не подделать


def test_driver_id_is_normalized():
    t = issue_token(CFG, "driver", DRIVER.upper(), now=T0)
    assert verify_token(CFG, t, now=T0).driver_id == DRIVER


def test_expiry_is_enforced_by_the_server_at_the_exact_boundary():
    t = issue_token(CFG, "driver", DRIVER, now=T0)
    ttl = CFG.driver_session_s
    verify_token(CFG, t, now=T0 + ttl - 1)
    rejects(lambda: verify_token(CFG, t, now=T0 + ttl), "expired")
    rejects(lambda: verify_token(CFG, t, now=T0 + ttl + 86400), "expired")


def test_dispatcher_and_driver_have_their_own_lifetimes():
    cfg = load_auth_config({**ENV, "DISPATCHER_SESSION_HOURS": "2", "DRIVER_SESSION_HOURS": "10"})
    d, r = issue_token(cfg, "dispatcher", user_id=UID, now=T0), issue_token(cfg, "driver", DRIVER, now=T0)
    rejects(lambda: verify_token(cfg, d, now=T0 + 2 * 3600), "expired")
    verify_token(cfg, r, now=T0 + 2 * 3600)


def test_tampered_payload_is_rejected_role_escalation_impossible():
    t = issue_token(CFG, "driver", DRIVER, now=T0)
    body, sig = t.split(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    for change in ({"r": "dispatcher"}, {"d": OTHER}, {"exp": payload["exp"] + 10**9}):
        evil = b64e(json.dumps({**payload, **change}, separators=(",", ":")).encode())
        rejects(lambda e=evil: verify_token(CFG, f"{e}.{sig}", now=T0), "bad_signature")


def test_signature_swapped_from_another_token_is_rejected():
    a, b = issue_token(CFG, "driver", DRIVER, now=T0), issue_token(CFG, "driver", OTHER, now=T0)
    rejects(lambda: verify_token(CFG, a.split(".")[0] + "." + b.split(".")[1], now=T0), "bad_signature")


def test_token_signed_with_another_secret_is_rejected():
    other = load_auth_config({**ENV, "AUTH_SECRET": "Z" * 40})
    rejects(lambda: verify_token(CFG, issue_token(other, "dispatcher", user_id=UID, now=T0), now=T0), "bad_signature")


def test_token_without_signature_or_with_empty_parts_is_rejected():
    t = issue_token(CFG, "dispatcher", user_id=UID, now=T0)
    body = t.split(".")[0]
    for bad in (body, body + ".", "." + t.split(".")[1], "", ".", "a.b.c", f"{body}.{body}"):
        try:
            verify_token(CFG, bad, now=T0)
        except TokenError:
            continue
        raise AssertionError(f"принят: {bad!r}")


def test_garbage_inputs_never_crash_only_reject():
    for bad in (None, 123, b"bytes", "x" * 5000, "ключ.подпись", "a b.c d", "%%%.%%%", "eyJ.eyJ", "....."):
        try:
            verify_token(CFG, bad, now=T0)
        except TokenError:
            continue
        raise AssertionError(f"принят: {bad!r}")


def test_code_hash_cannot_be_used_as_a_token_signature_separate_keys():
    # Хеш кода доступа и подпись токена получаются из РАЗНЫХ производных ключей.
    body = b64e(json.dumps({"v": 1, "r": "dispatcher", "iat": T0, "exp": T0 + 999}, separators=(",", ":")).encode())
    code_key = hmac.new(CFG.secret, b"logist/access-code/v1", hashlib.sha256).digest()
    rejects(lambda: verify_token(CFG, f"{body}.{sign_with(code_key, body)}", now=T0), "bad_signature")
    raw_secret = f"{body}.{sign_with(CFG.secret, body)}"  # и сырой AUTH_SECRET как ключ — тоже не годится
    rejects(lambda: verify_token(CFG, raw_secret, now=T0), "bad_signature")


def test_validly_signed_but_inconsistent_payloads_are_rejected():
    good = {"v": 1, "iat": T0, "exp": T0 + 999}
    cases = [
        ({**good, "r": "driver"}, "malformed"),                          # водитель без id
        ({**good, "r": "driver", "d": "not-a-uuid"}, "malformed"),
        ({**good, "r": "dispatcher", "d": DRIVER}, "malformed"),         # диспетчер с чужим id
        ({**good, "r": "admin"}, "malformed"),                           # неизвестная роль
        ({**good, "r": "dispatcher", "exp": "9999999999"}, "malformed"),  # срок строкой
        ({**good, "r": "dispatcher", "exp": True}, "malformed"),         # срок-bool
        ({**good, "r": "dispatcher", "exp": None}, "malformed"),
        ({**good, "r": "dispatcher", "v": 2}, "unsupported"),
        ({**good, "r": "dispatcher"}, "unsupported"),                    # токен диспетчера без id записи (до учётных записей)
        ({**good, "r": "dispatcher", "u": "not-a-uuid"}, "malformed"),
        ({**good, "r": "dispatcher", "u": UID, "d": DRIVER}, "malformed"),   # диспетчер с id водителя
        ({**good, "r": "driver", "d": DRIVER, "u": UID}, "malformed"),   # водитель с id записи диспетчера
        ({"v": 1, "r": "driver", "d": DRIVER, "exp": T0 + 999}, "malformed"),        # нет iat
        ({**good, "r": "driver", "d": DRIVER, "iat": True}, "malformed"),            # iat — bool
        ({**good, "r": "driver", "d": DRIVER, "iat": str(T0)}, "malformed"),
        ({"r": "dispatcher", "exp": T0 + 999}, "unsupported"),           # без версии
    ]
    for payload, code in cases:
        rejects(lambda p=payload: verify_token(CFG, forge(p), now=T0), code)


def test_validly_signed_non_object_payload_is_rejected():
    for payload in ([1, 2], "str", 7, None):
        body = b64e(json.dumps(payload).encode())
        tok = f"{body}.{sign_with(hmac.new(CFG.secret, b'logist/token/v1', hashlib.sha256).digest(), body)}"
        rejects(lambda t=tok: verify_token(CFG, t, now=T0), "unsupported")  # подписано верно, но это не объект


def test_issue_token_rejects_inconsistent_arguments():
    for args, kw in ((("admin", None), {}), (("driver", None), {}), (("dispatcher", DRIVER), {"user_id": UID}),
                     (("driver", "not-a-uuid"), {}), (("dispatcher", None), {}),              # диспетчер без id записи
                     (("dispatcher", None), {"user_id": "not-a-uuid"}), (("driver", DRIVER), {"user_id": UID})):
        try:
            issue_token(CFG, *args, now=T0, **kw)
        except ValueError:
            continue
        raise AssertionError(f"выдан токен для {args} {kw}")


def test_tokens_differ_between_issues_of_different_time_but_are_deterministic_for_same_input():
    assert issue_token(CFG, "dispatcher", user_id=UID, now=T0) == issue_token(CFG, "dispatcher", user_id=UID, now=T0)
    assert issue_token(CFG, "dispatcher", user_id=UID, now=T0) != issue_token(CFG, "dispatcher", user_id=UID, now=T0 + 1)


def test_bearer_header_parsing():
    assert bearer_token_from_header("Bearer abc.def") == "abc.def"
    assert bearer_token_from_header("bearer   abc.def  ") == "abc.def"
    assert bearer_token_from_header("BEARER x") == "x"
    for bad in (None, "", "Bearer", "Bearer ", "Basic abc", "abc.def", "Bearerabc"):
        assert bearer_token_from_header(bad) is None, bad


# ====================================================================== коды доступа

def test_generated_codes_have_the_right_shape_and_alphabet():
    for _ in range(200):
        code = generate_access_code()
        assert len(code) == 11 and code[5] == "-"
        assert set(code.replace("-", "")) <= set(auth.CODE_ALPHABET)
        assert not (set(code) & set("ILOU"))  # без путаемых букв
        assert normalize_access_code(code) == code.replace("-", "")


def test_generated_codes_do_not_repeat():
    assert len({generate_access_code() for _ in range(2000)}) == 2000


def test_generator_uses_the_injected_source_and_full_alphabet():
    seen = {ch for _ in range(400) for ch in generate_access_code().replace("-", "")}
    assert seen == set(auth.CODE_ALPHABET), "алфавит используется не весь — возможен перекос"
    assert generate_access_code(lambda alphabet: alphabet[0]) == "00000-00000"


def test_normalization_forgives_typing_but_not_wrong_codes():
    canon = "ABCDE" + "FGHJK"
    for raw in ("ABCDE-FGHJK", "abcde-fghjk", " abcde fghjk ", "ABCDEFGHJK", "A-B-C-D-E-F-G-H-J-K", "abcde\tfghjk"):
        assert normalize_access_code(raw) == canon, raw
    assert normalize_access_code("0123456789") == "0123456789"
    assert normalize_access_code("OIl0O1lI0O") == "0110011100"  # O→0, I→1, L→1
    for bad in (None, 5, "", "ABCDE-FGHJ", "ABCDE-FGHJKM", "ABCDE-FGHJU", "ABCDE-FGHJ!", "ПРИВЕТ-ПРИВЕ", "ABCDE-FGHJK!"):
        assert normalize_access_code(bad) is None, bad


def test_lookup_hash_is_stable_keyed_and_ignores_formatting():
    a = access_code_lookup_hash(CFG, "ABCDE-FGHJK")
    assert a == access_code_lookup_hash(CFG, "abcde fghjk") == access_code_lookup_hash(CFG, "ABCDEFGHJK")
    assert len(a) == 64 and all(c in "0123456789abcdef" for c in a)
    assert a != access_code_lookup_hash(CFG, "ABCDE-FGHJM")
    other = load_auth_config({**ENV, "AUTH_SECRET": "Q" * 40})
    assert a != access_code_lookup_hash(other, "ABCDE-FGHJK")  # смена секрета обнуляет коды
    plain = hashlib.sha256(b"ABCDEFGHJK").hexdigest()
    assert a != plain  # не голый SHA-256 — оффлайн-перебор по утечке базы без секрета невозможен


def test_code_hash_and_token_signature_use_different_derived_keys():
    # Закрепляем именно разделение ключей: хеш кода — от своего ключа, не от ключа токенов
    # и не от сырого AUTH_SECRET.
    token_key = hmac.new(CFG.secret, b"logist/token/v1", hashlib.sha256).digest()
    code_key = hmac.new(CFG.secret, b"logist/access-code/v1", hashlib.sha256).digest()
    got = access_code_lookup_hash(CFG, "ABCDE-FGHJK")
    assert got == hmac.new(code_key, b"ABCDEFGHJK", hashlib.sha256).hexdigest()
    assert got != hmac.new(token_key, b"ABCDEFGHJK", hashlib.sha256).hexdigest()
    assert got != hmac.new(CFG.secret, b"ABCDEFGHJK", hashlib.sha256).hexdigest()
    assert token_key != code_key


def test_password_is_compared_in_constant_time_source_guard():
    # Поведением это не проверить (`==` даёт тот же ответ, отличается только время), поэтому
    # проверяем исходник: сравнение обязано идти через compare_digest, а не через ==.
    import inspect
    src = inspect.getsource(check_dispatcher_password)
    assert "compare_digest" in src and "== cfg" not in src and "candidate ==" not in src


def test_lookup_hash_none_for_things_that_cannot_be_codes():
    for bad in (None, "", "short", "ABCDE-FGHJU", 7):
        assert access_code_lookup_hash(CFG, bad) is None


# ====================================================================== права

def test_driver_access_rules():
    disp, drv = Principal("dispatcher"), Principal("driver", DRIVER)
    assert driver_access_error(disp, DRIVER) is None and driver_access_error(disp, OTHER) is None
    assert driver_access_error(disp, None) is None
    assert driver_access_error(drv, DRIVER) is None
    assert driver_access_error(drv, DRIVER.upper()) is None
    assert driver_access_error(drv, uuid.UUID(DRIVER)) is None
    for other in (OTHER, None, "", "not-a-uuid"):
        assert driver_access_error(drv, other) is not None, other


def test_driver_without_id_and_unknown_role_get_nothing():
    assert driver_access_error(Principal("driver", None), DRIVER) is not None
    assert driver_access_error(Principal("stranger", DRIVER), DRIVER) is not None


# ====================================================================== перебор

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_throttle_blocks_after_max_failures_and_reports_wait():
    c = Clock()
    th = LoginThrottle(3, 60, clock=c)
    for _ in range(2):
        th.record_failure("ip")
        assert th.retry_after("ip") == 0
    th.record_failure("ip")
    wait = th.retry_after("ip")
    assert 59 <= wait <= 61
    c.t += 30
    assert 29 <= th.retry_after("ip") <= 31


def test_throttle_unblocks_when_window_passes():
    c = Clock()
    th = LoginThrottle(2, 60, clock=c)
    th.record_failure("ip"); th.record_failure("ip")
    assert th.retry_after("ip") > 0
    c.t += 61
    assert th.retry_after("ip") == 0


def test_throttle_keys_are_independent_and_success_resets():
    c = Clock()
    th = LoginThrottle(2, 60, clock=c)
    th.record_failure("a"); th.record_failure("a")
    assert th.retry_after("a") > 0 and th.retry_after("b") == 0
    th.record_success("a")
    assert th.retry_after("a") == 0


def test_throttle_old_failures_expire_individually():
    c = Clock()
    th = LoginThrottle(3, 60, clock=c)
    th.record_failure("ip"); c.t += 40
    th.record_failure("ip"); c.t += 40   # первая уже старше 60 c
    th.record_failure("ip")
    assert th.retry_after("ip") == 0     # в окне только две


def test_throttle_does_not_grow_without_bound():
    c = Clock()
    th = LoginThrottle(2, 60, clock=c, max_keys=50)
    for i in range(500):
        th.record_failure(f"ip-{i}")
    assert len(th._failures) <= 50
    for _ in range(200):
        th.record_failure("same")
    assert len(th._failures["same"]) <= 2


def test_throttle_rejects_nonsense_limits():
    for args in ((0, 60), (3, 0), (-1, 5)):
        try:
            LoginThrottle(*args)
        except ValueError:
            continue
        raise AssertionError(f"принято {args}")


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
