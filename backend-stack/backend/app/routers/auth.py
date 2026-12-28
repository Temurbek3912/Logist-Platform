"""
Вход и сведения о себе (см. app/services/auth.py о том, как устроены токены и что в этой модели не делается).

  * POST /auth/dispatcher-login {"login": …, "password": …} — у каждого диспетчера своя учётная запись.
    Токен живёт DISPATCHER_SESSION_HOURS (12 ч), но действует, только пока запись включена и пароль не менялся
    (app/auth_deps.py::_confirm_dispatcher). ПЕРВЫЙ администратор создаётся самим входом: логин `admin` и пароль
    DISPATCHER_PASSWORD из .env — но только пока в системе нет ни одного ВКЛЮЧЁННОГО администратора (первый запуск;
    он же способ вернуть доступ, если все администраторы потеряны: отключите запись admin в базе и войдите так же).
    Пока есть хоть один включённый администратор, DISPATCHER_PASSWORD для входа не годится.
  * GET /auth/me — кто я (имя, логин, администратор ли).
  * POST /auth/change-password — смена своего пароля: прежний пароль обязателен; все остальные сессии этой записи
    завершаются, в ответ — новый токен для этой.
  * POST /auth/driver-login {"code": …} — код доступа водителя (его выдаёт диспетчер: POST /drivers/{id}/access-code).
    Токен живёт DRIVER_SESSION_HOURS (24 ч) и действует только на данные этого водителя.

Перебор ограничен по IP (LoginThrottle): неудачные попытки копятся, после лимита — 429 с Retry-After. На неверный
логин и на неверный пароль отвечаем одинаково (и за одинаковое время — verify_password всегда считает scrypt), на
неверный код и на «код вообще не похож на код» — тоже.

Не проверено на живом Postgres/FastAPI: SQL сверен со схемой вручную, а вся логика вынесена в
app/services/auth.py и протестирована отдельно.
"""
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .. import audit
from ..auth_deps import auth_config, client_key, require_dispatcher
from ..db import get_conn, text
from ..services.auth import (
    BOOTSTRAP_LOGIN,
    PASSWORD_MESSAGES,
    ROLE_DISPATCHER,
    ROLE_DRIVER,
    SESSION_MESSAGES,
    LoginThrottle,
    Principal,
    access_code_lookup_hash,
    check_dispatcher_password,
    hash_password,
    issue_token,
    normalize_login,
    password_problem,
    token_expiry,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])

# Два отдельных счётчика: попытки подобрать пароль диспетчера и коды водителей не
# должны мешать друг другу. У водителей лимит выше — в депо несколько человек
# выходят в сеть через один адрес, и опечатки при вводе кода с телефона неизбежны.
_dispatcher_throttle = LoginThrottle(max_failures=5, window_s=15 * 60)
_driver_throttle = LoginThrottle(max_failures=10, window_s=15 * 60)


class DispatcherLoginRequest(BaseModel):
    login: str = Field(max_length=64)
    password: str = Field(max_length=256)


class DriverLoginRequest(BaseModel):
    code: str = Field(max_length=64)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


class LoginResponse(BaseModel):
    token: str
    role: str
    expires_at: datetime
    driver_id: Optional[uuid.UUID] = None
    # Только у диспетчера:
    login: Optional[str] = None
    full_name: Optional[str] = None
    is_admin: bool = False


class MeOut(BaseModel):
    user_id: uuid.UUID
    login: str
    full_name: str
    is_admin: bool


def _too_many(wait_s: int) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail={"code": "too_many_attempts", "message": "Слишком много попыток входа", "retry_after_s": wait_s},
        headers={"Retry-After": str(wait_s)},
    )


def _response(token: str, role: str, now: float, driver_id=None, account=None) -> LoginResponse:
    return LoginResponse(
        token=token,
        role=role,
        expires_at=datetime.fromtimestamp(token_expiry(auth_config(), role, now=now), tz=timezone.utc),
        driver_id=driver_id,
        login=account["login"] if account else None,
        full_name=account["full_name"] if account else None,
        is_admin=bool(account) and account["role"] == "admin",
    )


def _bootstrap_admin(conn, password: str, now: float):
    """
    Создаёт (или восстанавливает) администратора `admin` с паролем DISPATCHER_PASSWORD — ТОЛЬКО пока в системе нет
    ни одного включённого администратора. Вызывается после проверки пароля; при гонке двух первых входов
    ON CONFLICT (login) оставляет одну запись.
    """
    active = conn.execute(text("SELECT count(*) AS n FROM users WHERE role = 'admin' AND is_active")).mappings().one()["n"]
    if active:
        return None
    return conn.execute(
        text("""
            INSERT INTO users (full_name, role, login, password_hash, is_active, sessions_valid_after)
            VALUES ('Администратор', 'admin', :login, :hash, TRUE, :valid_after)
            ON CONFLICT (login) DO UPDATE SET
                role = 'admin', is_active = TRUE,
                password_hash = EXCLUDED.password_hash,
                sessions_valid_after = EXCLUDED.sessions_valid_after
            RETURNING id, login, full_name, role::text AS role, is_active
        """),
        {"login": BOOTSTRAP_LOGIN, "hash": hash_password(password), "valid_after": datetime.fromtimestamp(now, tz=timezone.utc)},
    ).mappings().one()


@router.post("/dispatcher-login", response_model=LoginResponse)
def dispatcher_login(payload: DispatcherLoginRequest, request: Request):
    key = client_key(request)
    wait = _dispatcher_throttle.retry_after(key)
    if wait:
        raise _too_many(wait)
    cfg = auth_config()
    login = normalize_login(payload.login)
    now = time.time()
    with get_conn() as conn:
        row = None
        if login is not None:
            row = conn.execute(
                text("""
                    SELECT id, login, full_name, role::text AS role, is_active, password_hash
                    FROM users
                    WHERE login = :login AND role IN ('admin', 'dispatcher')
                """),
                {"login": login},
            ).mappings().first()
        # scrypt считается ВСЕГДА (и для несуществующего логина) — время ответа не выдаёт, есть ли такой логин.
        ok = verify_password(row["password_hash"] if row else None, payload.password)
        if not ok and login == BOOTSTRAP_LOGIN and check_dispatcher_password(cfg, payload.password):
            row = _bootstrap_admin(conn, payload.password, now)
            ok = row is not None
        if not ok:
            _dispatcher_throttle.record_failure(key)
            raise HTTPException(401, detail={"code": "invalid_credentials", "message": "Неверный логин или пароль"})
        if not row["is_active"]:
            # Пароль верен — сказать правду уместно: человеку нужно знать, что идти надо к администратору.
            raise HTTPException(401, detail={"code": "account_disabled", "message": SESSION_MESSAGES["account_disabled"]})
        audit.record(conn, str(row["id"]), "login")
    _dispatcher_throttle.record_success(key)
    token = issue_token(cfg, ROLE_DISPATCHER, user_id=str(row["id"]), now=now)
    return _response(token, ROLE_DISPATCHER, now, account=row)


@router.get("/me", response_model=MeOut, dependencies=[Depends(require_dispatcher)])
def me(principal: Principal = Depends(require_dispatcher)):
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT id, login, full_name FROM users WHERE id = :id"), {"id": principal.user_id},
        ).mappings().one()
    return MeOut(user_id=row["id"], login=row["login"], full_name=row["full_name"], is_admin=principal.is_admin)


@router.post("/change-password", response_model=LoginResponse, dependencies=[Depends(require_dispatcher)])
def change_password(payload: ChangePasswordRequest, principal: Principal = Depends(require_dispatcher)):
    # Лимит — на ЗАПИСЬ, а не на адрес: украденная открытая сессия не должна позволять подбирать прежний пароль.
    key = f"pw:{principal.user_id}"
    wait = _dispatcher_throttle.retry_after(key)
    if wait:
        raise _too_many(wait)
    cfg = auth_config()
    now = time.time()
    new_hash = None
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT id, login, full_name, role::text AS role, password_hash FROM users WHERE id = :id FOR UPDATE"),
            {"id": principal.user_id},
        ).mappings().one()
        # Ошибка — НЕ 401: ответ 401 приложение понимает как «сессия кончилась» и выбрасывает человека на вход.
        if not verify_password(row["password_hash"], payload.current_password):
            _dispatcher_throttle.record_failure(key)
            raise HTTPException(403, detail={"code": "wrong_current_password", "message": "Прежний пароль неверен"})
        problem = password_problem(payload.new_password, row["login"])
        if problem is None and payload.new_password == payload.current_password:
            problem = "unchanged"
        if problem:
            raise HTTPException(422, detail={
                "code": "weak_password", "reason": problem,
                "message": PASSWORD_MESSAGES.get(problem, "Новый пароль должен отличаться от прежнего"),
            })
        new_hash = hash_password(payload.new_password)
        conn.execute(
            text("UPDATE users SET password_hash = :hash, sessions_valid_after = :valid_after WHERE id = :id"),
            {"hash": new_hash, "valid_after": datetime.fromtimestamp(now, tz=timezone.utc), "id": principal.user_id},
        )
        audit.record(conn, principal.user_id, "password_changed", "user", principal.user_id)
    _dispatcher_throttle.record_success(key)
    token = issue_token(cfg, ROLE_DISPATCHER, user_id=principal.user_id, now=now)
    return _response(token, ROLE_DISPATCHER, now, account=row)


@router.post("/driver-login", response_model=LoginResponse)
def driver_login(payload: DriverLoginRequest, request: Request):
    key = client_key(request)
    wait = _driver_throttle.retry_after(key)
    if wait:
        raise _too_many(wait)
    cfg = auth_config()
    code_hash = access_code_lookup_hash(cfg, payload.code)
    row = None
    if code_hash is not None:
        with get_conn() as conn:
            row = conn.execute(
                text("SELECT id FROM drivers WHERE access_code_hash = :hash"),
                {"hash": code_hash},
            ).mappings().first()
    if row is None:
        _driver_throttle.record_failure(key)
        raise HTTPException(401, detail={"code": "invalid_code", "message": "Неверный код доступа"})
    _driver_throttle.record_success(key)
    now = time.time()
    driver_id = uuid.UUID(str(row["id"]))
    return _response(issue_token(cfg, ROLE_DRIVER, str(driver_id), now=now), ROLE_DRIVER, now, driver_id)
