-- =====================================================================
-- TMS / VRP система: схема базы данных
-- PostgreSQL 15+ / PostGIS 3.x
-- =====================================================================

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pgcrypto; -- для gen_random_uuid()

-- =====================================================================
-- ENUM-типы
-- =====================================================================

CREATE TYPE user_role AS ENUM ('admin', 'dispatcher', 'driver');
CREATE TYPE driver_status AS ENUM ('available', 'on_route', 'resting', 'off_duty');
CREATE TYPE vehicle_status AS ENUM ('available', 'on_route', 'maintenance');
CREATE TYPE order_status AS ENUM ('new', 'planned', 'in_transit', 'delivered', 'cancelled', 'failed');
CREATE TYPE route_status AS ENUM ('draft', 'planned', 'active', 'completed', 'cancelled');
CREATE TYPE stop_type AS ENUM ('depot', 'pickup', 'delivery', 'refuel', 'rest');
CREATE TYPE rto_event_type AS ENUM ('drive_start', 'drive_pause', 'break_start', 'break_end', 'rest_start', 'rest_end');
CREATE TYPE weather_condition AS ENUM ('clear', 'rain', 'snow', 'ice', 'fog', 'storm');

-- =====================================================================
-- Пользователи и водители
-- =====================================================================

CREATE TABLE users (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    full_name     TEXT NOT NULL,
    role          user_role NOT NULL,
    phone         TEXT,
    email         TEXT UNIQUE,
    password_hash TEXT NOT NULL,
    -- Вход диспетчера и администратора (см. app/services/auth.py): логин строчными буквами и пароль.
    -- У записей водителей (role = 'driver') логина нет — они входят по коду доступа, а не по паролю;
    -- password_hash у них — заглушка, которая НЕ является хешем и ни с каким паролем не проходит проверку.
    login                 TEXT,
    is_active             BOOLEAN NOT NULL DEFAULT TRUE,
    -- Токены диспетчера, выданные РАНЬШЕ этого момента, недействительны (смена/сброс пароля, отключение записи).
    sessions_valid_after  TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Не частичный: на него опирается INSERT ... ON CONFLICT (login) при создании первого администратора.
CREATE UNIQUE INDEX users_login_key ON users (login);

-- Журнал действий диспетчеров и администраторов: кто и что сделал. Только для чтения через API (GET /audit,
-- администратор). Просмотры (отчёты, позиции водителей) не пишутся — их было бы больше, чем всего остального.
CREATE TABLE audit_log (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    user_id     UUID REFERENCES users(id) ON DELETE SET NULL,
    action      TEXT NOT NULL,
    target_type TEXT,
    target_id   TEXT,
    detail      JSONB
);
CREATE INDEX audit_log_at_idx ON audit_log (at DESC);

CREATE TABLE drivers (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    license_number  TEXT NOT NULL UNIQUE,
    license_expiry  DATE,
    status          driver_status NOT NULL DEFAULT 'available',
    rto_ruleset_id  UUID, -- FK на rto_rulesets, добавляется ниже после её создания
    -- Вход водителя в приложение. В базе НЕ сам код, а его ключевой HMAC-хеш
    -- (app/services/auth.py::access_code_lookup_hash): код короткий (50 бит), и
    -- утечка обычных хешей позволила бы перебрать его оффлайн. NULL — кода нет,
    -- водитель войти не может. Смена AUTH_SECRET обнуляет все коды.
    access_code_hash       TEXT,
    access_code_issued_at  TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX drivers_access_code_hash_key ON drivers (access_code_hash)
    WHERE access_code_hash IS NOT NULL;

-- =====================================================================
-- Транспорт
-- =====================================================================

CREATE TABLE vehicles (
    id                        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    plate_number              TEXT NOT NULL UNIQUE,
    model                     TEXT,
    body_length_cm            INTEGER NOT NULL,
    body_width_cm             INTEGER NOT NULL,
    body_height_cm            INTEGER NOT NULL,
    max_weight_kg             NUMERIC(10,2) NOT NULL,
    max_volume_m3             NUMERIC(10,3) GENERATED ALWAYS AS (
                                  (body_length_cm::NUMERIC / 100) *
                                  (body_width_cm::NUMERIC / 100) *
                                  (body_height_cm::NUMERIC / 100)
                              ) STORED,
    fuel_tank_liters          NUMERIC(8,2) NOT NULL,
    fuel_consumption_l_100km  NUMERIC(6,2) NOT NULL, -- средний расход, л/100км
    current_fuel_liters       NUMERIC(8,2),
    -- Груз, уже лежащий в кузове к моменту планирования (см.
    -- db/migrations/001_vehicle_onboard_load.sql); «не больше вместимости»
    -- проверяет приложение.
    onboard_weight_kg         NUMERIC(10,2) NOT NULL DEFAULT 0 CHECK (onboard_weight_kg >= 0),
    onboard_volume_m3         NUMERIC(10,3) NOT NULL DEFAULT 0 CHECK (onboard_volume_m3 >= 0),
    current_location          GEOGRAPHY(Point, 4326),
    status                    vehicle_status NOT NULL DEFAULT 'available',
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_vehicles_location ON vehicles USING GIST (current_location);

-- =====================================================================
-- Адреса (геокодированные, переиспользуются заказами)
-- =====================================================================

CREATE TABLE addresses (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    raw_text    TEXT NOT NULL,
    city        TEXT,
    geom        GEOGRAPHY(Point, 4326) NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_addresses_geom ON addresses USING GIST (geom);

-- =====================================================================
-- Заказы
-- =====================================================================

CREATE TABLE orders (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_name            TEXT,
    client_phone           TEXT,
    pickup_address_id      UUID NOT NULL REFERENCES addresses(id),
    delivery_address_id    UUID NOT NULL REFERENCES addresses(id),
    weight_kg              NUMERIC(10,2) NOT NULL CHECK (weight_kg > 0),
    volume_m3              NUMERIC(10,3) NOT NULL CHECK (volume_m3 > 0),
    length_cm              INTEGER NOT NULL,
    width_cm               INTEGER NOT NULL,
    height_cm              INTEGER NOT NULL,
    cargo_value            NUMERIC(14,2),
    is_fragile             BOOLEAN NOT NULL DEFAULT FALSE,
    is_stackable           BOOLEAN NOT NULL DEFAULT TRUE,
    pickup_window_start    TIMESTAMPTZ NOT NULL,
    pickup_window_end      TIMESTAMPTZ NOT NULL,
    delivery_window_start  TIMESTAMPTZ NOT NULL,
    delivery_window_end    TIMESTAMPTZ NOT NULL,
    status                 order_status NOT NULL DEFAULT 'new',
    -- Причина статуса 'failed' (код из app/services/stops.py::FAIL_REASONS);
    -- пусто у всех остальных статусов, очищается при возврате в очередь.
    failure_reason         TEXT,
    created_by             UUID REFERENCES users(id),
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),

    CHECK (pickup_window_end > pickup_window_start),
    CHECK (delivery_window_end > delivery_window_start),
    CHECK (delivery_window_start >= pickup_window_start)
);

CREATE INDEX idx_orders_status ON orders (status);
CREATE INDEX idx_orders_pickup_window ON orders (pickup_window_start, pickup_window_end);

-- =====================================================================
-- Маршруты (рейсы)
-- =====================================================================

CREATE TABLE routes (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    vehicle_id        UUID NOT NULL REFERENCES vehicles(id),
    driver_id         UUID NOT NULL REFERENCES drivers(id),
    status            route_status NOT NULL DEFAULT 'draft',
    planned_start     TIMESTAMPTZ,
    planned_end       TIMESTAMPTZ,
    actual_start      TIMESTAMPTZ,
    actual_end        TIMESTAMPTZ,
    total_distance_km NUMERIC(10,2),
    total_duration_min INTEGER,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_routes_status ON routes (status);
CREATE INDEX idx_routes_vehicle ON routes (vehicle_id);
CREATE INDEX idx_routes_driver ON routes (driver_id);

-- Точки внутри маршрута (забор/доставка/заправка/отдых)
CREATE TABLE route_stops (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_id           UUID NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    order_id           UUID REFERENCES orders(id), -- NULL для refuel/rest/depot
    stop_type          stop_type NOT NULL,
    sequence_no        INTEGER NOT NULL,
    location           GEOGRAPHY(Point, 4326) NOT NULL,
    planned_arrival    TIMESTAMPTZ,
    planned_departure  TIMESTAMPTZ,
    actual_arrival     TIMESTAMPTZ,
    actual_departure   TIMESTAMPTZ,
    -- Остановка пройдена, но неудачно (клиента нет, отказ и т.п.). Тогда
    -- actual_departure тоже заполнено — «пройдена» и «успешна» не одно и то же.
    -- 'pickup_failed' — служебная метка: доставка пропущена автоматически,
    -- потому что груз не забрали (водитель туда не ездил).
    failure_reason     TEXT,

    UNIQUE (route_id, sequence_no)
);

CREATE INDEX idx_route_stops_route ON route_stops (route_id);
CREATE INDEX idx_route_stops_location ON route_stops USING GIST (location);

-- Перегоны между точками (для геометрии и поправки на погоду)
CREATE TABLE route_segments (
    id                          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_id                    UUID NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    from_stop_id                UUID NOT NULL REFERENCES route_stops(id),
    to_stop_id                  UUID NOT NULL REFERENCES route_stops(id),
    distance_km                 NUMERIC(10,2) NOT NULL,
    base_duration_min           INTEGER NOT NULL,       -- время по OSRM без поправок
    weather_adjusted_duration_min INTEGER,               -- время с учётом погоды
    geom                        GEOGRAPHY(LineString, 4326),

    UNIQUE (route_id, from_stop_id, to_stop_id)
);

CREATE INDEX idx_route_segments_route ON route_segments (route_id);
CREATE INDEX idx_route_segments_geom ON route_segments USING GIST (geom);

-- =====================================================================
-- Топливо / АЗС
-- =====================================================================

CREATE TABLE fuel_stations (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    osm_id         BIGINT UNIQUE,
    name           TEXT,
    brand          TEXT,
    location       GEOGRAPHY(Point, 4326) NOT NULL,
    fuel_types     TEXT[] NOT NULL DEFAULT '{}', -- напр. {diesel, ad_blue}
    is_active      BOOLEAN NOT NULL DEFAULT TRUE,
    last_synced_at TIMESTAMPTZ
);

CREATE INDEX idx_fuel_stations_location ON fuel_stations USING GIST (location);

CREATE TABLE refuel_stops (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_id         UUID NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    route_stop_id    UUID NOT NULL REFERENCES route_stops(id) ON DELETE CASCADE,
    fuel_station_id  UUID NOT NULL REFERENCES fuel_stations(id),
    planned_liters   NUMERIC(8,2),
    is_emergency     BOOLEAN NOT NULL DEFAULT FALSE, -- true = вставлено кнопкой "Срочная АЗС"
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_refuel_stops_route ON refuel_stops (route_id);

-- =====================================================================
-- РТО (режим труда и отдыха)
-- =====================================================================

-- Нормативы — данные, а не константы в коде (разные юрисдикции/компании)
CREATE TABLE rto_rulesets (
    id                          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    jurisdiction_code           TEXT NOT NULL,      -- напр. 'EU_AETR', 'UZ_DEFAULT'
    name                        TEXT NOT NULL,
    max_continuous_driving_min  INTEGER NOT NULL,   -- напр. 270 (4.5ч)
    min_short_break_min         INTEGER NOT NULL,   -- напр. 45
    max_daily_driving_min       INTEGER NOT NULL,   -- напр. 540 (9ч)
    min_daily_rest_min          INTEGER NOT NULL,   -- напр. 660 (11ч)
    is_default                  BOOLEAN NOT NULL DEFAULT FALSE
);

ALTER TABLE drivers
    ADD CONSTRAINT fk_drivers_rto_ruleset
    FOREIGN KEY (rto_ruleset_id) REFERENCES rto_rulesets(id);

-- Журнал событий вождения/отдыха — на основе него строится живой счётчик
-- Последняя позиция водителя на маршруте (одна строка на водителя; истории передвижений НЕТ намеренно).
-- Пишется только пока у водителя есть идущий рейс (app/routers/positions.py), показывается диспетчеру.
CREATE TABLE driver_positions (
    driver_id   UUID PRIMARY KEY REFERENCES drivers(id) ON DELETE CASCADE,
    route_id    UUID REFERENCES routes(id) ON DELETE SET NULL,
    lat         DOUBLE PRECISION NOT NULL,
    lon         DOUBLE PRECISION NOT NULL,
    accuracy_m  REAL,
    speed_mps   REAL,
    heading_deg REAL,
    recorded_at TIMESTAMPTZ NOT NULL, -- когда точка снята по словам телефона (после проверки)
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE rto_logs (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    driver_id              UUID NOT NULL REFERENCES drivers(id),
    route_id               UUID REFERENCES routes(id),
    event_type             rto_event_type NOT NULL,
    event_time             TIMESTAMPTZ NOT NULL,
    continuous_driving_sec INTEGER, -- накопленное непрерывное вождение на момент события
    daily_driving_sec      INTEGER, -- накопленное вождение за сутки на момент события
    -- Идентификатор события, присвоенный телефоном в момент действия: повторная отправка (потерялся ответ)
    -- не создаёт дубль. NULL — у событий без идентификатора (старые клиенты, диспетчер).
    client_event_id        UUID,
    -- event_time — когда событие произошло по словам телефона (после проверки, см. app/services/offline.py);
    -- created_at — когда его получил сервер. Их разница — задержка, по ней видно «задним числом».
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_rto_logs_driver_time ON rto_logs (driver_id, event_time);
CREATE UNIQUE INDEX rto_logs_client_event_key ON rto_logs (driver_id, client_event_id)
    WHERE client_event_id IS NOT NULL;

-- =====================================================================
-- Погода
-- =====================================================================

CREATE TABLE weather_snapshots (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_segment_id  UUID REFERENCES route_segments(id) ON DELETE CASCADE,
    location          GEOGRAPHY(Point, 4326) NOT NULL,
    observed_at       TIMESTAMPTZ NOT NULL,
    condition         weather_condition NOT NULL,
    precipitation_mm  NUMERIC(6,2),
    temperature_c     NUMERIC(5,2),
    wind_speed_ms     NUMERIC(5,2),
    visibility_m      INTEGER,
    speed_factor      NUMERIC(3,2) NOT NULL DEFAULT 1.00 -- 1.00 = обычная скорость, 0.6 = 60%
);

CREATE INDEX idx_weather_segment ON weather_snapshots (route_segment_id);
CREATE INDEX idx_weather_location ON weather_snapshots USING GIST (location);

-- =====================================================================
-- 3D-упаковка
-- =====================================================================

CREATE TABLE packing_plans (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    route_id        UUID NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    vehicle_id      UUID NOT NULL REFERENCES vehicles(id),
    is_feasible     BOOLEAN NOT NULL,
    utilization_pct NUMERIC(5,2), -- % заполнения объёма кузова
    layout_json     JSONB,        -- координаты каждой коробки в кузове (для визуализации)
    computed_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_packing_plans_route ON packing_plans (route_id);

-- =====================================================================
-- Стартовые данные: набор РТО по умолчанию (EU/AETR — можно добавить свой)
-- =====================================================================

INSERT INTO rto_rulesets (jurisdiction_code, name, max_continuous_driving_min,
                           min_short_break_min, max_daily_driving_min,
                           min_daily_rest_min, is_default)
VALUES ('EU_AETR', 'EU/AETR стандарт (4.5ч/45мин, 9ч/сутки)', 270, 45, 540, 660, TRUE);
