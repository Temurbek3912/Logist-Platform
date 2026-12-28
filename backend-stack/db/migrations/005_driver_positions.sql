-- Последняя позиция водителя на маршруте (одна строка на водителя; истории передвижений нет намеренно).
-- Для баз, созданных до этой правки; свежая база получает то же из db/schema.sql.
-- Применение:
--   docker compose exec -T db psql -U tms -d tms < db/migrations/005_driver_positions.sql
-- Повторный запуск безопасен (IF NOT EXISTS). На живом Postgres не запускалось.
CREATE TABLE IF NOT EXISTS driver_positions (
    driver_id   UUID PRIMARY KEY REFERENCES drivers(id) ON DELETE CASCADE,
    route_id    UUID REFERENCES routes(id) ON DELETE SET NULL,
    lat         DOUBLE PRECISION NOT NULL,
    lon         DOUBLE PRECISION NOT NULL,
    accuracy_m  REAL,
    speed_mps   REAL,
    heading_deg REAL,
    recorded_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
