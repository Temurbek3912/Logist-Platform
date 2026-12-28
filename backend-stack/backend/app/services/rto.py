"""
Сервис РТО (режим труда и отдыха водителя) — Фаза 2.

Состоит из двух принципиально разных по надёжности частей, и это
разделение сделано осознанно:

1. `build_break_intervals_for_horizon()` — генерирует ПРИБЛИЖЁННЫЕ окна,
   в которые решателю (OR-Tools) хорошо бы поставить перерыв. Это лишь
   подсказка модели, а не строгая гарантия: OR-Tools умеет резервировать
   интервалы времени под перерыв (`SetBreakIntervalsOfVehicle`), но
   спецификация "не более 4.5 часов НЕПРЕРЫВНОГО вождения между любыми
   двумя перерывами" в общем виде — уже не совсем то, что этот API
   формально гарантирует; ближе к истине сказать, что он резервирует
   время, а не считает бегущий счётчик вождения. Настоящую строгую
   гарантию такого рода в OR-Tools можно получить только более сложным
   моделированием (например, отдельное измерение-счётчик со сбросом),
   что не входит в эту фазу.

2. `validate_rto_compliance()` — простая, детерминированная, полностью
   протестированная (см. tests/test_rto.py, тесты реально запускались
   в этой песочнице, т.к. не требуют ortools) проверка УЖЕ ГОТОВОГО
   маршрута по факту: правда ли нормативы соблюдены. Это и есть
   настоящий контроль качества — предложение из пункта 1 используется
   как попытка сразу получить более удобное для водителя расписание, а
   пункт 2 — как обязательный "приёмочный" фильтр перед тем, как
   маршрут уйдёт водителю. Если API 1 не сработает идеально — API 2 всё
   равно поймает нарушение и вернёт его дispatcher'у как предупреждение
   (см. app/routers/optimization.py).

Рекомендация: не полагайтесь только на пункт 1 как на источник
регуляторной гарантии — относитесь к нему как к оптимизационной
подсказке, а к пункту 2 как к обязательной проверке.
"""


def fetch_default_ruleset(conn) -> dict:
    """
    MVP-упрощение: используем один общий норматив по умолчанию
    (`is_default = TRUE` в rto_rulesets) для всех водителей. Схема БД
    уже поддерживает привязку конкретного норматива к водителю
    (`drivers.rto_ruleset_id`) — это довести до конца просто не
    успевало войти в эту фазу; когда понадобится (например, водители в
    разных странах) — замените этот SELECT на JOIN через
    drivers.rto_ruleset_id.
    """
    from ..db import text  # локальный импорт, чтобы не тянуть db.py на уровне модуля

    row = conn.execute(
        text("""
            SELECT max_continuous_driving_min, min_short_break_min,
                   max_daily_driving_min, min_daily_rest_min
            FROM rto_rulesets
            WHERE is_default = TRUE
            LIMIT 1
        """)
    ).mappings().first()
    if row is None:
        raise RuntimeError(
            "Нет норматива РТО по умолчанию — проверьте таблицу rto_rulesets "
            "(в db/schema.sql уже есть один INSERT с is_default=TRUE)."
        )
    return dict(row)


def build_break_intervals_for_horizon(ruleset: dict, horizon_min: int) -> list:
    """
    Возвращает список (start_min, start_max, duration_min) — окна-подсказки
    для OR-Tools. Отдельно генерируются короткие перерывы (после каждого
    max_continuous_driving_min) и суточный отдых (после каждого
    max_daily_driving_min), с запасом по времени начала (±60 / ±120 мин),
    чтобы у решателя было пространство для манёвра.
    """
    windows = []

    k = 1
    while k * ruleset["max_continuous_driving_min"] < horizon_min:
        center = k * ruleset["max_continuous_driving_min"]
        duration = ruleset["min_short_break_min"]
        start_max = min(horizon_min - duration, center + 60)
        if start_max < 0:
            k += 1
            continue
        start_min = max(0, min(center - 60, start_max))
        windows.append((start_min, start_max, duration))
        k += 1

    k = 1
    while k * ruleset["max_daily_driving_min"] < horizon_min:
        center = k * ruleset["max_daily_driving_min"]
        duration = ruleset["min_daily_rest_min"]
        start_max = min(horizon_min - duration, center + 120)
        if start_max < 0:
            k += 1
            continue
        start_min = max(0, min(center - 120, start_max))
        windows.append((start_min, start_max, duration))
        k += 1

    return windows


def validate_rto_compliance(vroute, time_matrix_min: list, ruleset: dict) -> list:
    """
    Детерминированная проверка готового маршрута по факту.

    Логика: идём по маршруту перегон за перегоном; время в пути каждого
    перегона (`time_matrix_min`) считаем вождением, а разницу между
    временем в пути и фактическим временем прибытия следующей точки
    (`arrival_min`) — ожиданием/остановкой на месте. Если это ожидание
    достаточно длинное — засчитываем его как короткий перерыв (сбрасывает
    только счётчик непрерывного вождения) или суточный отдых (сбрасывает
    оба счётчика).

    Возвращает список нарушений (пустой список = всё соблюдено), каждое —
    словарь с полями vehicle_index/segment_index/type/value_min/limit_min.
    """
    violations = []
    continuous_driving = 0
    daily_driving = 0
    stops = vroute.stop_node_indices
    arrivals = vroute.arrival_min

    for i in range(len(stops) - 1):
        from_node, to_node = stops[i], stops[i + 1]
        leg_travel = time_matrix_min[from_node][to_node]
        leg_total = arrivals[i + 1] - arrivals[i]
        wait_time = max(0, leg_total - leg_travel)

        # Ожидание относится к точке ПЕРЕД этим перегоном (машина стоит на
        # месте i, потом едет к i+1) — значит, если это ожидание было
        # достаточно долгим, чтобы засчитаться как перерыв/отдых, счётчики
        # нужно сбросить ДО того, как мы прибавим время в пути этого
        # перегона, а не после.
        if wait_time >= ruleset["min_daily_rest_min"]:
            continuous_driving = 0
            daily_driving = 0
        elif wait_time >= ruleset["min_short_break_min"]:
            continuous_driving = 0

        continuous_driving += leg_travel
        daily_driving += leg_travel

        if continuous_driving > ruleset["max_continuous_driving_min"]:
            violations.append({
                "vehicle_index": vroute.vehicle_index,
                "segment_index": i,
                "type": "continuous_driving",
                "value_min": continuous_driving,
                "limit_min": ruleset["max_continuous_driving_min"],
            })
        if daily_driving > ruleset["max_daily_driving_min"]:
            violations.append({
                "vehicle_index": vroute.vehicle_index,
                "segment_index": i,
                "type": "daily_driving",
                "value_min": daily_driving,
                "limit_min": ruleset["max_daily_driving_min"],
            })

    return violations


def compute_rto_status_from_events(events: list, ruleset: dict, now) -> dict:
    """
    Чистая логика для GET /rto/status/{driver_id} — вынесена сюда из
    роутера именно для того, чтобы её можно было протестировать без
    БД (см. tests/test_rto.py). `events` — список словарей/объектов с
    полями event_type и event_time (datetime), отсортированных по
    возрастанию event_time. `now` — текущее время (передаётся явно,
    а не берётся из datetime.now() внутри функции, чтобы тесты были
    воспроизводимыми).

    Правила: drive_start открывает отрезок вождения; drive_pause /
    break_start / rest_start закрывает его и прибавляет прошедшее время
    к обоим счётчикам; break_end сбрасывает только continuous
    (короткий перерыв); rest_end сбрасывает continuous И daily
    (суточный отдых).
    """
    continuous_sec = 0
    daily_sec = 0
    driving_since = None

    for ev in events:
        event_type = ev["event_type"]
        event_time = ev["event_time"]

        if event_type == "drive_start":
            driving_since = event_time
        elif event_type in ("drive_pause", "break_start", "rest_start"):
            if driving_since is not None:
                elapsed = max(0, int((event_time - driving_since).total_seconds()))
                continuous_sec += elapsed
                daily_sec += elapsed
                driving_since = None
        elif event_type == "break_end":
            continuous_sec = 0
        elif event_type == "rest_end":
            continuous_sec = 0
            daily_sec = 0

    is_currently_driving = driving_since is not None
    if driving_since is not None:
        elapsed = max(0, int((now - driving_since).total_seconds()))
        continuous_sec += elapsed
        daily_sec += elapsed

    continuous_min = round(continuous_sec / 60, 1)
    daily_min = round(daily_sec / 60, 1)

    return {
        "is_currently_driving": is_currently_driving,
        "continuous_driving_min": continuous_min,
        "daily_driving_min": daily_min,
        "needs_break_now": continuous_min >= ruleset["max_continuous_driving_min"],
        # Нужен приложению водителя, чтобы показать правильные кнопки (едет /
        # на перерыве / на отдыхе) без хранения состояния на телефоне: после
        # смены телефона или очистки данных экран всё равно покажет то же.
        # None — за последние 24 часа событий нет.
        "last_event_type": events[-1]["event_type"] if events else None,
    }
