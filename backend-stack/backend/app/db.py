"""
Тонкий слой доступа к БД.

Сознательное упрощение для Фазы 0: используем SQLAlchemy только как
движок соединений + text() для явных SQL-запросов, без ORM-маппинга
таблиц в классы. Так проще быть уверенным в точном соответствии
запросов схеме `db/schema.sql`, которую мы полностью контролируем
(особенно важно для generated-колонки vehicles.max_volume_m3 и для
geography-колонок, которые ORM обычно требует дополнительных
библиотек типа GeoAlchemy2 для маппинга).
"""
import os
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+psycopg2://tms:tms_password@localhost:5432/tms",
)

engine: Engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)


@contextmanager
def get_conn():
    """Соединение + транзакция на один запрос/операцию (авто-commit/rollback)."""
    with engine.begin() as conn:
        yield conn


__all__ = ["engine", "get_conn", "text"]
