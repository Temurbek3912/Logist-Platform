-- Офлайн-очередь приложения водителя: идемпотентные события РТО.
-- Для баз, созданных до этой правки; свежая база получает то же из db/schema.sql.
-- Применение:
--   docker compose exec -T db psql -U tms -d tms < db/migrations/004_offline_queue.sql
-- Повторный запуск безопасен (IF NOT EXISTS). На живом Postgres не запускалось.
--
-- client_event_id — идентификатор, который телефон присваивает событию В МОМЕНТ действия. Если ответ
-- сервера потерялся и телефон повторил отправку, второе такое же событие не создаётся (иначе счётчик
-- РТО увидел бы, например, два «выезда»). У событий без идентификатора (старые клиенты, диспетчер)
-- поле пустое и ограничение не действует.
ALTER TABLE rto_logs ADD COLUMN IF NOT EXISTS client_event_id UUID;

CREATE UNIQUE INDEX IF NOT EXISTS rto_logs_client_event_key ON rto_logs (driver_id, client_event_id)
    WHERE client_event_id IS NOT NULL;
