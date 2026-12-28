"""
Зависимости FastAPI для защиты эндпоинтов — тонкая обвязка над app/services/auth.py
(вся логика и тесты — там; здесь только превращение результата в HTTP-ответ).

Четыре уровня доступа, и каждый эндпоинт обязан явно заявить один из них:
  * `Depends(require_admin)` — только администратор (учётные записи, журнал действий);
  * `Depends(require_dispatcher)` — диспетчер (и администратор);
  * `Depends(require_actor)` — диспетчер ИЛИ водитель; обработчик обязан
    сам вызвать `ensure_driver_access(principal, driver_id)`, чтобы водитель
    не мог действовать за другого;
  * ничего — публичный эндпоинт. Таких всего несколько, и они перечислены
    поимённо в tests/test_auth_policy.py: новый эндпоинт без явного решения
    о доступе ломает этот тест, а не остаётся молча открытым.

Ответы об ошибке — `detail: {"code": …, "message": …}`, как у эндпоинтов
водителя: приложения переводят сообщение по `code` на язык интерфейса.
"""
import os
from dataclasses import replace
from functools import lru_cache
from typing import Optional

from fastapi import Depends, HTTPException, Request

from .db import get_conn, text
from .services.auth import (
    ROLE_DISPATCHER,
    SESSION_MESSAGES,
    AuthConfig,
    Principal,
    TokenError,
    bearer_token_from_header,
    driver_access_error,
    load_auth_config,
    session_problem,
    verify_token,
)


@lru_cache(maxsize=1)
def auth_config() -> AuthConfig:
    """
    Настройки читаются и проверяются один раз. main.py вызывает это при
    импорте — приложение с неверными/пропущенными AUTH_SECRET и
    DISPATCHER_PASSWORD не запускается вовсе (AuthConfigError с понятным
    текстом), а не стартует с открытым API.
    """
    return load_auth_config(os.environ)


def _unauthorized(code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail={"code": code, "message": message},
        headers={"WWW-Authenticate": "Bearer"},
    )


def _confirm_dispatcher(principal: Principal) -> Principal:
    """
    Токен диспетчера — это подпись под id записи; действует ли запись СЕЙЧАС (есть, не отключена, токен не
    старше последней смены пароля), решает база: один короткий запрос на запрос диспетчера. Из-за этого
    отключение записи и смена пароля работают немедленно, а не «когда истечёт токен». Права администратора
    тоже берутся из базы, а не из токена: снятая роль перестаёт действовать сразу.
    """
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT role::text AS role, is_active, sessions_valid_after FROM users WHERE id = :id"),
            {"id": principal.user_id},
        ).mappings().first()
    problem = session_problem(row, principal.issued_at)
    if problem:
        raise _unauthorized(problem, SESSION_MESSAGES[problem])
    return replace(principal, is_admin=(row["role"] == "admin"))


def current_principal(request: Request) -> Principal:
    token = bearer_token_from_header(request.headers.get("authorization"))
    if token is None:
        raise _unauthorized("not_authenticated", "Требуется вход")
    try:
        principal = verify_token(auth_config(), token)
    except TokenError as exc:
        if exc.code == "expired":
            raise _unauthorized("token_expired", "Сессия истекла — войдите снова") from None
        raise _unauthorized("token_invalid", "Недействительный токен") from None
    if principal.role == ROLE_DISPATCHER:
        principal = _confirm_dispatcher(principal)
    return principal


def optional_principal(request: Request) -> Optional[Principal]:
    """
    Кто пришёл, если токен есть и действует; во всех остальных случаях (нет токена, истёк, подделан, запись
    отключена) — None, а НЕ ошибка. Для публичных эндпоинтов, которым нужно лишь отличить диспетчера от
    анонима (сейчас — POST /orders: у анонимных заявок есть лимиты, а у диспетчерских — автор). Права этот
    результат не выдаёт: публичный эндпоинт остаётся публичным.
    """
    try:
        return current_principal(request)
    except HTTPException:
        return None


def client_key(request: Request) -> str:
    """
    Ключ клиента для ограничителей — IP, который видит приложение. За обратным прокси это
    адрес прокси, пока uvicorn не запущен с `--proxy-headers` и доверенным
    `--forwarded-allow-ips` (подробнее — у LoginThrottle и IntakeGuard).
    """
    return request.client.host if request.client else "unknown"


def require_dispatcher(principal: Principal = Depends(current_principal)) -> Principal:
    if principal.role != ROLE_DISPATCHER:
        raise HTTPException(403, detail={"code": "forbidden", "message": "Доступно только диспетчеру"})
    return principal


def require_admin(principal: Principal = Depends(require_dispatcher)) -> Principal:
    if not principal.is_admin:
        raise HTTPException(403, detail={"code": "forbidden_admin", "message": "Нужны права администратора"})
    return principal


def require_actor(principal: Principal = Depends(current_principal)) -> Principal:
    """Диспетчер или водитель. Права водителя на КОНКРЕТНЫЕ данные — через ensure_driver_access."""
    return principal


def ensure_driver_access(principal: Principal, driver_id) -> None:
    error = driver_access_error(principal, driver_id)
    if error:
        raise HTTPException(403, detail={"code": "forbidden_driver", "message": error})
