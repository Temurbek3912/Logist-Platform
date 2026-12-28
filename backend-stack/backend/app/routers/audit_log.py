"""
Журнал действий — только чтение и только администратору. Что в него пишется — app/services/audit.py.
Не проверено на живом Postgres/FastAPI: SQL сверен со схемой вручную.
"""
from typing import List

from fastapi import APIRouter, Depends, Query

from ..auth_deps import require_admin
from ..db import get_conn, text
from ..schemas import AuditEntryOut

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("", response_model=List[AuditEntryOut], dependencies=[Depends(require_admin)])
def list_audit(limit: int = Query(100, ge=1, le=500)):
    """Последние записи, новые сверху."""
    with get_conn() as conn:
        rows = conn.execute(
            text("""
                SELECT a.id, a.at, a.action, a.target_type, a.target_id, a.detail,
                       u.login AS actor_login, u.full_name AS actor_name
                FROM audit_log a
                LEFT JOIN users u ON u.id = a.user_id
                ORDER BY a.at DESC, a.id DESC
                LIMIT :limit
            """),
            {"limit": limit},
        ).mappings().all()
    return [dict(r) for r in rows]
