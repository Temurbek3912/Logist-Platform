-- Учётные записи диспетчеров вместо общего пароля + журнал действий. Для баз, созданных до этой правки;
-- свежая база получает то же из db/schema.sql.
-- Применение:
--   docker compose exec -T db psql -U tms -d tms < db/migrations/006_dispatcher_accounts.sql
-- Повторный запуск безопасен (IF NOT EXISTS). На живом Postgres не запускалось.
--
-- Существующие записи (в том числе водителей) остаются как есть: login = NULL, is_active = TRUE.
-- Первый администратор создаётся входом с логином admin и паролем DISPATCHER_PASSWORD из .env
-- (подробнее — backend-stack/README.md, «Учётные записи диспетчеров»).
ALTER TABLE users ADD COLUMN IF NOT EXISTS login                TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active            BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS sessions_valid_after TIMESTAMPTZ;

CREATE UNIQUE INDEX IF NOT EXISTS users_login_key ON users (login);

CREATE TABLE IF NOT EXISTS audit_log (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    user_id     UUID REFERENCES users(id) ON DELETE SET NULL,
    action      TEXT NOT NULL,
    target_type TEXT,
    target_id   TEXT,
    detail      JSONB
);
CREATE INDEX IF NOT EXISTS audit_log_at_idx ON audit_log (at DESC);
