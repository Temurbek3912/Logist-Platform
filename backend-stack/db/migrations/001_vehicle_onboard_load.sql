-- Частичная загрузка машины: груз, который уже лежит в кузове к моменту
-- планирования (например, кузов заполнен наполовину). Для баз, созданных
-- до этой правки; свежая база получает те же колонки из db/schema.sql.
-- Применение:
--   docker compose exec -T db psql -U tms -d tms < db/migrations/001_vehicle_onboard_load.sql
-- Повторный запуск безопасен (IF NOT EXISTS).
-- «Не больше вместимости» проверяет приложение (app/services/capacity.py::
-- onboard_load_error), а не база: CHECK по сгенерированной колонке
-- max_volume_m3 намеренно не добавлен — это DDL, который нельзя было
-- проверить на живом Postgres, а ошибка в нём сломала бы инициализацию.
ALTER TABLE vehicles
    ADD COLUMN IF NOT EXISTS onboard_weight_kg NUMERIC(10,2) NOT NULL DEFAULT 0
        CHECK (onboard_weight_kg >= 0);
ALTER TABLE vehicles
    ADD COLUMN IF NOT EXISTS onboard_volume_m3 NUMERIC(10,3) NOT NULL DEFAULT 0
        CHECK (onboard_volume_m3 >= 0);
