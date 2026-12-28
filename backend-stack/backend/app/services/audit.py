"""
Журнал действий — чистая логика (SQL — в app/audit.py; тесты — tests/test_accounts_wiring.py).

Пишется ТОЛЬКО то, что меняет права или выдаёт доступ: вход, смена и сброс пароля, создание и изменение
учётных записей, выдача и отзыв кода доступа водителя, удаление водителя. Просмотры (отчёты, позиции
водителей) и обычная работа (заказы, рейсы) не пишутся: первых было бы больше, чем всего остального, а
вторые уже оставляют след в самих данных (orders.created_by).

В `detail` НИКОГДА не попадают секреты: пароли, коды доступа, токены, хеши — `clean_detail` выбрасывает такие
ключи на любой глубине, чтобы ошибка вызывающего кода не превратилась в утечку через журнал.
"""
import json
from typing import Optional

ACTIONS = frozenset({
    "login",
    "password_changed",      # человек сменил пароль себе
    "password_reset",        # администратор сбросил пароль другому
    "account_created",
    "account_updated",       # имя, роль, включение/отключение
    "driver_code_issued",
    "driver_code_revoked",
    "driver_deleted",
})

_SECRET_KEYS = ("password", "passwd", "secret", "token", "hash", "code")
DETAIL_MAX_CHARS = 2000


def check_action(action: str) -> str:
    if action not in ACTIONS:
        raise ValueError(f"неизвестное действие журнала: {action!r}")
    return action


def _scrub(value, depth=0):
    if depth > 4:
        return None
    if isinstance(value, dict):
        return {str(k): _scrub(v, depth + 1) for k, v in value.items()
                if not any(part in str(k).lower() for part in _SECRET_KEYS)}
    if isinstance(value, (list, tuple)):
        return [_scrub(v, depth + 1) for v in value[:50]]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def clean_detail(detail) -> Optional[str]:
    """JSON-строка для колонки `detail` (или None), без секретных ключей и не длиннее DETAIL_MAX_CHARS."""
    if detail is None:
        return None
    text = json.dumps(_scrub(detail), ensure_ascii=False, sort_keys=True)
    if len(text) > DETAIL_MAX_CHARS:
        return json.dumps({"truncated": True})
    return text
