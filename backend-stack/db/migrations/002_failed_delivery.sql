-- Статус «не доставлен» и пропуск остановки (водитель не смог забрать или
-- доставить груз: клиента нет, отказ, адрес не найден). Для баз, созданных
-- до этой правки; свежая база получает то же из db/schema.sql.
-- Применение:
--   docker compose exec -T db psql -U tms -d tms < db/migrations/002_failed_delivery.sql
-- Повторный запуск безопасен (IF NOT EXISTS).
--
-- ВАЖНО: ALTER TYPE ... ADD VALUE нельзя выполнять внутри транзакции на
-- PostgreSQL ниже 12, а добавленное значение нельзя использовать в той же
-- транзакции, где оно добавлено. Поэтому файл запускается через psql как
-- есть (каждая команда — отдельная транзакция) и НЕ оборачивается в
-- BEGIN/COMMIT. Сам DDL на живом Postgres не запускался (в песочнице, где
-- это писалось, его нет) — синтаксис сверен с документацией.
ALTER TYPE order_status ADD VALUE IF NOT EXISTS 'failed';

ALTER TABLE orders      ADD COLUMN IF NOT EXISTS failure_reason TEXT;
ALTER TABLE route_stops ADD COLUMN IF NOT EXISTS failure_reason TEXT;
