import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.exc import IntegrityError

from .. import audit
from ..db import get_conn, text
from ..auth_deps import auth_config, require_dispatcher
from ..schemas import DriverAccessCodeOut, DriverCreate, DriverOut, DriverUpdate
from ..services.crud import (
    PG_FOREIGN_KEY_VIOLATION,
    PG_UNIQUE_VIOLATION,
    EmptyUpdateError,
    build_update_set,
    pg_error_code,
)
from ..services.auth import Principal, access_code_lookup_hash, generate_access_code

router = APIRouter(prefix="/drivers", tags=["drivers"])

# Имя и телефон живут в users, номер прав и срок — в drivers (см. create_driver).
_USER_FIELDS = {"full_name", "phone"}
_DRIVER_FIELDS = {"license_number", "license_expiry"}


@router.post("", response_model=DriverOut, dependencies=[Depends(require_dispatcher)])
def create_driver(payload: DriverCreate):
    """
    MVP-упрощение: полноценной аутентификации ещё нет (это отдельная
    более поздняя фаза), поэтому создаём связанную запись `users` с
    фиктивным password_hash-заглушкой. Когда появится Auth Service —
    этот эндпоинт нужно будет переписать на использование него вместо
    прямой вставки.
    """
    with get_conn() as conn:
        user_row = conn.execute(
            text("""
                INSERT INTO users (full_name, role, phone, password_hash)
                VALUES (:full_name, 'driver', :phone, 'PLACEHOLDER_NOT_FOR_PROD')
                RETURNING id
            """),
            {"full_name": payload.full_name, "phone": payload.phone},
        ).mappings().one()

        driver_row = conn.execute(
            text("""
                INSERT INTO drivers (user_id, license_number, license_expiry)
                VALUES (:user_id, :license_number, :license_expiry)
                RETURNING id, license_number, license_expiry, status
            """),
            {
                "user_id": user_row["id"],
                "license_number": payload.license_number,
                "license_expiry": payload.license_expiry,
            },
        ).mappings().one()

    return {
        "id": driver_row["id"],
        "full_name": payload.full_name,
        "phone": payload.phone,
        "license_number": driver_row["license_number"],
        "license_expiry": driver_row["license_expiry"],
        "status": driver_row["status"],
    }


@router.get("", response_model=list[DriverOut], dependencies=[Depends(require_dispatcher)])
def list_drivers():
    with get_conn() as conn:
        rows = conn.execute(
            text("""
                SELECT d.id, u.full_name, u.phone, d.license_number,
                       d.license_expiry, d.status, d.access_code_issued_at
                FROM drivers d
                JOIN users u ON u.id = d.user_id
                ORDER BY u.full_name
            """)
        ).mappings().all()
    return [dict(r) for r in rows]


@router.patch("/{driver_id}", response_model=DriverOut, dependencies=[Depends(require_dispatcher)])
def update_driver(driver_id: uuid.UUID, payload: DriverUpdate):
    """Редактирование водителя — меняются только присланные поля."""
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "Нет полей для изменения")

    try:
        user_sql = driver_sql = None
        user_params: dict = {}
        driver_params: dict = {}
        user_changes = {k: v for k, v in changes.items() if k in _USER_FIELDS}
        driver_changes = {k: v for k, v in changes.items() if k in _DRIVER_FIELDS}
        if user_changes:
            user_sql, user_params = build_update_set(user_changes, _USER_FIELDS, {"phone"})
        if driver_changes:
            driver_sql, driver_params = build_update_set(
                driver_changes, _DRIVER_FIELDS, {"license_expiry"}
            )
    except (ValueError, EmptyUpdateError) as exc:
        raise HTTPException(422, str(exc)) from exc

    try:
        with get_conn() as conn:
            current = conn.execute(
                text("SELECT user_id FROM drivers WHERE id = :id FOR UPDATE"),
                {"id": str(driver_id)},
            ).mappings().first()
            if current is None:
                raise HTTPException(404, "Водитель не найден")

            if user_sql:
                conn.execute(
                    text(f"UPDATE users SET {user_sql} WHERE id = :uid"),
                    {**user_params, "uid": str(current["user_id"])},
                )
            if driver_sql:
                conn.execute(
                    text(f"UPDATE drivers SET {driver_sql} WHERE id = :id"),
                    {**driver_params, "id": str(driver_id)},
                )

            row = conn.execute(
                text("""
                    SELECT d.id, u.full_name, u.phone, d.license_number,
                           d.license_expiry, d.status, d.access_code_issued_at
                    FROM drivers d JOIN users u ON u.id = d.user_id
                    WHERE d.id = :id
                """),
                {"id": str(driver_id)},
            ).mappings().one()
    except IntegrityError as exc:
        if pg_error_code(exc) == PG_UNIQUE_VIOLATION:
            raise HTTPException(409, "Водитель с таким номером прав уже есть") from exc
        raise HTTPException(422, "Значения не прошли проверку базы данных") from exc
    return dict(row)


@router.delete("/{driver_id}", status_code=204, dependencies=[Depends(require_dispatcher)])
def delete_driver(driver_id: uuid.UUID, principal: Principal = Depends(require_dispatcher)):
    """
    Удаление водителя вместе с его записью users (drivers.user_id — каскад
    от users). Если водитель уже ездил по маршруту или у него есть журнал
    РТО (routes.driver_id / rto_logs.driver_id — внешние ключи без
    каскада), удалить нельзя — иначе пропали бы история рейсов и учёт
    режима труда и отдыха, который нужно хранить.
    """
    try:
        with get_conn() as conn:
            deleted = conn.execute(
                text("""
                    DELETE FROM users
                    WHERE id = (SELECT user_id FROM drivers WHERE id = :id)
                    RETURNING id
                """),
                {"id": str(driver_id)},
            ).first()
            if deleted is None:
                raise HTTPException(404, "Водитель не найден")
            audit.record(conn, principal.user_id, "driver_deleted", "driver", driver_id)
    except IntegrityError as exc:
        if pg_error_code(exc) == PG_FOREIGN_KEY_VIOLATION:
            raise HTTPException(
                409, "У водителя есть история маршрутов или журнал РТО — удалить нельзя"
            ) from exc
        raise
    return Response(status_code=204)


@router.post("/{driver_id}/access-code", response_model=DriverAccessCodeOut, dependencies=[Depends(require_dispatcher)])
def issue_access_code(driver_id: uuid.UUID, principal: Principal = Depends(require_dispatcher)):
    """
    Выдаёт водителю НОВЫЙ код доступа (старый перестаёт работать для входа).
    Код возвращается один раз — в базе остаётся только его ключевой хеш, так что
    потом его уже не показать: потерянный код выдаётся заново.

    Важно: уже выданные токены этим НЕ отзываются — они живут до конца своего срока
    (DRIVER_SESSION_HOURS). Немедленно отзывает всё только смена AUTH_SECRET
    (см. app/services/auth.py). Если у водителя украли телефон, это надо знать.
    """
    cfg = auth_config()
    for _ in range(5):  # повтор только на случай (ничтожно редкого) совпадения хеша
        code = generate_access_code()
        code_hash = access_code_lookup_hash(cfg, code)
        try:
            with get_conn() as conn:
                row = conn.execute(
                    text("""
                        UPDATE drivers SET access_code_hash = :hash, access_code_issued_at = now()
                        WHERE id = :id
                        RETURNING access_code_issued_at
                    """),
                    {"hash": code_hash, "id": str(driver_id)},
                ).mappings().first()
                if row is not None:
                    audit.record(conn, principal.user_id, "driver_code_issued", "driver", driver_id)
        except IntegrityError as exc:
            if pg_error_code(exc) == PG_UNIQUE_VIOLATION:
                continue
            raise
        if row is None:
            raise HTTPException(404, "Водитель не найден")
        return {"driver_id": driver_id, "code": code, "issued_at": row["access_code_issued_at"]}
    raise HTTPException(500, "Не удалось выдать код доступа, повторите попытку")


@router.delete("/{driver_id}/access-code", status_code=204, dependencies=[Depends(require_dispatcher)])
def revoke_access_code(driver_id: uuid.UUID, principal: Principal = Depends(require_dispatcher)):
    """Отзывает код: войти по нему больше нельзя. Уже выданные токены живут до конца срока."""
    with get_conn() as conn:
        row = conn.execute(
            text("""
                UPDATE drivers SET access_code_hash = NULL, access_code_issued_at = NULL
                WHERE id = :id RETURNING id
            """),
            {"id": str(driver_id)},
        ).mappings().first()
        if row is not None:
            audit.record(conn, principal.user_id, "driver_code_revoked", "driver", driver_id)
    if row is None:
        raise HTTPException(404, "Водитель не найден")
    return Response(status_code=204)
