"""
Учётные записи диспетчеров и администраторов — управляет только администратор (`require_admin`).

Записей не удаляют, а отключают: на них ссылаются заказы (orders.created_by) и журнал действий, и «кто это был»
должно оставаться видно. Отключение, смена роли и сброс пароля действуют НЕМЕДЛЕННО — токены проверяются по базе
(app/auth_deps.py::_confirm_dispatcher; для отключения и сброса пароля дополнительно выставляется
users.sessions_valid_after, чтобы повторное включение не воскресило старые токены).

Защита от самоблокировки (app/services/auth.py::account_change_problem): нельзя отключить или разжаловать себя и
нельзя остаться без включённого администратора. Все изменения пишутся в журнал в той же транзакции.

Не проверено на живом Postgres/FastAPI: SQL сверен со схемой вручную, логика — в app/services/auth.py.
"""
import time
import uuid
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.exc import IntegrityError

from .. import audit
from ..auth_deps import require_admin
from ..db import get_conn, text
from ..schemas import AccountCreate, AccountOut, AccountUpdate, PasswordReset
from ..services.auth import (
    PASSWORD_MESSAGES,
    Principal,
    account_change_problem,
    hash_password,
    normalize_full_name,
    normalize_login,
    password_problem,
)
from ..services.crud import PG_UNIQUE_VIOLATION, pg_error_code

router = APIRouter(prefix="/dispatchers", tags=["dispatchers"])

_ACCOUNT_COLUMNS = "id, login, full_name, (role = 'admin') AS is_admin, is_active, created_at"
_CHANGE_MESSAGES = {
    "cannot_modify_self": "Нельзя отключить или разжаловать самого себя",
    "last_admin": "Нельзя оставить систему без включённого администратора",
}


def _422(code: str, message: str, **extra) -> HTTPException:
    return HTTPException(422, detail={"code": code, "message": message, **extra})


def _checked_password(password: str, login: str) -> None:
    problem = password_problem(password, login)
    if problem:
        raise _422("weak_password", PASSWORD_MESSAGES[problem], reason=problem)


@router.get("", response_model=List[AccountOut], dependencies=[Depends(require_admin)])
def list_accounts():
    with get_conn() as conn:
        rows = conn.execute(
            text(f"""
                SELECT {_ACCOUNT_COLUMNS} FROM users
                WHERE login IS NOT NULL AND role IN ('admin', 'dispatcher')
                ORDER BY is_active DESC, login
            """)
        ).mappings().all()
    return [dict(r) for r in rows]


@router.post("", response_model=AccountOut, dependencies=[Depends(require_admin)])
def create_account(payload: AccountCreate, principal: Principal = Depends(require_admin)):
    login = normalize_login(payload.login)
    if login is None:
        raise _422("invalid_login", "Логин: 3–40 символов, строчные латинские буквы, цифры, точка, дефис, подчёркивание")
    full_name = normalize_full_name(payload.full_name)
    if full_name is None:
        raise _422("invalid_name", "Имя: от 1 до 120 символов")
    _checked_password(payload.password, login)
    password_hash = hash_password(payload.password)  # ~50 мс процессора — до того, как займём соединение с базой
    try:
        with get_conn() as conn:
            row = conn.execute(
                text(f"""
                    INSERT INTO users (full_name, role, login, password_hash)
                    VALUES (:full_name, CAST(:role AS user_role), :login, :hash)
                    RETURNING {_ACCOUNT_COLUMNS}
                """),
                {"full_name": full_name, "role": "admin" if payload.is_admin else "dispatcher",
                 "login": login, "hash": password_hash},
            ).mappings().one()
            audit.record(conn, principal.user_id, "account_created", "user", row["id"],
                         {"login": login, "is_admin": payload.is_admin})
    except IntegrityError as exc:
        if pg_error_code(exc) == PG_UNIQUE_VIOLATION:
            raise HTTPException(409, detail={"code": "login_taken", "message": "Такой логин уже занят"}) from exc
        raise
    return dict(row)


@router.patch("/{account_id}", response_model=AccountOut, dependencies=[Depends(require_admin)])
def update_account(account_id: uuid.UUID, payload: AccountUpdate, principal: Principal = Depends(require_admin)):
    changes = payload.model_dump(exclude_unset=True)
    if "full_name" in changes:
        changes["full_name"] = normalize_full_name(changes["full_name"])
        if changes["full_name"] is None:
            raise _422("invalid_name", "Имя: от 1 до 120 символов")
    changes = {k: v for k, v in changes.items() if v is not None}
    if not changes:
        raise _422("nothing_to_change", "Нет полей для изменения")

    with get_conn() as conn:
        # Замок на всех включённых администраторов: два одновременных «разжаловать» не оставят систему без админа.
        admins = conn.execute(text("SELECT id FROM users WHERE role = 'admin' AND is_active FOR UPDATE")).mappings().all()
        target = conn.execute(
            text("""
                SELECT id, login, full_name, role::text AS role, is_active FROM users
                WHERE id = :id AND login IS NOT NULL AND role IN ('admin', 'dispatcher') FOR UPDATE
            """),
            {"id": str(account_id)},
        ).mappings().first()
        if target is None:
            raise HTTPException(404, detail={"code": "not_found", "message": "Учётная запись не найдена"})
        others = sum(1 for a in admins if str(a["id"]) != str(account_id))
        problem = account_change_problem(target, changes, principal.user_id, others)
        if problem:
            raise HTTPException(409, detail={"code": problem, "message": _CHANGE_MESSAGES[problem]})
        disabling = changes.get("is_active") is False and target["is_active"]
        row = conn.execute(
            text(f"""
                UPDATE users SET
                    full_name = COALESCE(:full_name, full_name),
                    role = CAST(COALESCE(:role, role::text) AS user_role),
                    is_active = COALESCE(:is_active, is_active),
                    sessions_valid_after = COALESCE(:valid_after, sessions_valid_after)
                WHERE id = :id
                RETURNING {_ACCOUNT_COLUMNS}
            """),
            {
                "id": str(account_id),
                "full_name": changes.get("full_name"),
                "role": None if "is_admin" not in changes else ("admin" if changes["is_admin"] else "dispatcher"),
                "is_active": changes.get("is_active"),
                # отключённую запись нельзя «воскресить» старыми токенами, просто включив обратно
                "valid_after": datetime.fromtimestamp(time.time(), tz=timezone.utc) if disabling else None,
            },
        ).mappings().one()
        audit.record(conn, principal.user_id, "account_updated", "user", account_id,
                     {"login": target["login"], **changes})
    return dict(row)


@router.post("/{account_id}/password", status_code=204, dependencies=[Depends(require_admin)])
def reset_password(account_id: uuid.UUID, payload: PasswordReset, principal: Principal = Depends(require_admin)):
    """Задаёт новый пароль и завершает все сессии этой записи (включая текущую, если это своя)."""
    with get_conn() as conn:
        target = conn.execute(
            text("""
                SELECT id, login FROM users
                WHERE id = :id AND login IS NOT NULL AND role IN ('admin', 'dispatcher') FOR UPDATE
            """),
            {"id": str(account_id)},
        ).mappings().first()
        if target is None:
            raise HTTPException(404, detail={"code": "not_found", "message": "Учётная запись не найдена"})
        _checked_password(payload.new_password, target["login"])
        conn.execute(
            text("UPDATE users SET password_hash = :hash, sessions_valid_after = :valid_after WHERE id = :id"),
            {"hash": hash_password(payload.new_password),
             "valid_after": datetime.fromtimestamp(time.time(), tz=timezone.utc), "id": str(account_id)},
        )
        audit.record(conn, principal.user_id, "password_reset", "user", account_id, {"login": target["login"]})
    return Response(status_code=204)
