"""Запись в журнал действий (см. app/services/audit.py — что пишется и чего там быть не может)."""
from typing import Optional

from .db import text
from .services.audit import check_action, clean_detail


def record(conn, user_id: Optional[str], action: str, target_type: Optional[str] = None,
           target_id: Optional[str] = None, detail=None) -> None:
    """Пишет в той же транзакции, что и само действие: нет действия — нет записи, и наоборот."""
    conn.execute(
        text("""
            INSERT INTO audit_log (user_id, action, target_type, target_id, detail)
            VALUES (:user_id, :action, :target_type, :target_id, CAST(:detail AS jsonb))
        """),
        {
            "user_id": user_id,
            "action": check_action(action),
            "target_type": target_type,
            "target_id": None if target_id is None else str(target_id),
            "detail": clean_detail(detail),
        },
    )
