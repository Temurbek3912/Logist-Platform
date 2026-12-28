-- Коды доступа водителей (аутентификация). Для баз, созданных до этой правки;
-- свежая база получает то же из db/schema.sql.
-- Применение:
--   docker compose exec -T db psql -U tms -d tms < db/migrations/003_driver_access_codes.sql
-- Повторный запуск безопасен (IF NOT EXISTS). На живом Postgres не запускалось.
--
-- В access_code_hash лежит ключевой HMAC-хеш кода, а не сам код; существующие
-- водители остаются без кода (NULL) и войти не смогут, пока диспетчер не выдаст
-- его: POST /drivers/{id}/access-code.
ALTER TABLE drivers ADD COLUMN IF NOT EXISTS access_code_hash      TEXT;
ALTER TABLE drivers ADD COLUMN IF NOT EXISTS access_code_issued_at TIMESTAMPTZ;

CREATE UNIQUE INDEX IF NOT EXISTS drivers_access_code_hash_key ON drivers (access_code_hash)
    WHERE access_code_hash IS NOT NULL;
