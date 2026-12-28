"""
Отчёт диспетчеру по рейсу: «план против факта» по остановкам и разбор РТО по журналу событий.

Весь расчёт здесь — чистые функции без БД (как в services/stops.py и services/rto.py), чтобы его можно было
проверить без Postgres и fastapi (tests/test_reports.py). Роутер app/routers/reports.py только достаёт строки
из БД и вызывает эти функции.

Что в данных ЕСТЬ, а чего НЕТ — от этого зависит, что отчёт вправе утверждать:

* Факт по остановке — один момент: когда водитель нажал «выполнено». `actual_arrival` и `actual_departure`
  при этом совпадают (приложение водителя не определяет прибытие само). Значит, это конец обслуживания, а не
  приезд: водитель мог приехать раньше и грузиться.
* Плановое время отъезда равно плановому прибытию: время обслуживания планировщик не закладывает. Поэтому
  «отклонение от плана» (`deviation_min`) включает время погрузки/разгрузки и само по себе опоздание не
  доказывает. Опоздание определяется по ОКНУ заказа: отметка после конца окна.
* Если отметка сделана до конца окна, опоздания точно не было (приезд не позже отметки). Если после —
  водитель мог приехать вовремя и долго грузиться: отчёт честно называет это «после окна», а не «опоздал».
* У самого рейса `actual_start`/`actual_end` не заполняются; начало рейса берётся из журнала РТО (первое событие
  с этим рейсом), конец — по последней отметке.
* Время отметки и событий приходит с телефона и может быть набрано без связи (app/services/offline.py): это
  самоотчёт водителя в границах «не из будущего, не старше суток, не раньше предыдущего события», не тахограф.

РТО в отчёте СТРОЖЕ счётчика в приложении водителя. Счётчик обнуляется по нажатию «Закончить перерыв» (так
проще водителю и так считает compute_rto_status_from_events), а отчёт смотрит на фактическую паузу в вождении:
непрерывное вождение сбрасывается паузой не короче `min_short_break_min`, суточное — не короче `min_daily_rest_min`.
Перерыв из нескольких коротких (15+30) не засчитывается — это сознательное упрощение в строгую сторону.
"""
from datetime import timedelta

SERVICE_STOP_TYPES = ("pickup", "delivery")

# Служебная метка автоматического пропуска доставки, когда груз не забрали (см. services/stops.py).
PICKUP_FAILED = "pickup_failed"

VERDICTS = ("in_window", "before_window", "after_window", "failed", "skipped", "overdue", "pending", "not_done", "other")


def _minutes(delta):
    """Разница во времени в минутах, округлённая до целых (знак сохраняется)."""
    return int(round(delta.total_seconds() / 60))


def stop_verdict(stop, route_status, now):
    """
    Итог по одной остановке:
      other         — не погрузка/разгрузка (склад, заправка, отдых): окна нет, судить нечем;
      skipped       — доставку пропустили автоматически, груз не забрали (вина не доставки);
      failed        — водитель отметил «не получилось»;
      in_window     — отмечено внутри окна заказа;
      before_window — отмечено ДО начала окна (приехать раньше можно, но отметка раньше окна — повод проверить);
      after_window  — отмечено после конца окна (опоздание или долгое обслуживание, отличить нельзя);
      overdue       — отметки нет, а окно уже закончилось, рейс идёт;
      pending       — отметки нет, окно ещё не закончилось (или окна нет), рейс идёт;
      not_done      — отметки нет, а рейс уже завершён или отменён.
    """
    if stop["stop_type"] not in SERVICE_STOP_TYPES:
        return "other"
    reason = stop.get("failure_reason")
    if reason == PICKUP_FAILED:
        return "skipped"
    if reason:
        return "failed"
    marked = stop.get("actual_departure")
    start, end = stop.get("window_start"), stop.get("window_end")
    if marked is not None:
        if end is not None and marked > end:
            return "after_window"
        if start is not None and marked < start:
            return "before_window"
        return "in_window"
    if route_status in ("completed", "cancelled"):
        return "not_done"
    if end is not None and now > end:
        return "overdue"
    return "pending"


def analyze_stops(stops, route_status, now):
    """
    `stops` — список словарей по порядку остановок: sequence_no, stop_type, order_id, address (необязательно),
    planned_arrival, actual_departure, failure_reason, window_start, window_end (окно заказа для этого вида
    остановки: у забора — окно забора, у доставки — окно доставки). Возвращает {"stops": [...], "summary": {...}}.
    """
    rows = []
    deviations = []
    counts = {v: 0 for v in VERDICTS}
    for s in stops:
        verdict = stop_verdict(s, route_status, now)
        counts[verdict] += 1
        marked = s.get("actual_departure")
        planned = s.get("planned_arrival")
        deviation = None
        # Отклонение считаем только у остановок, которые водитель реально отметил выполненными: у «не получилось»
        # отметка — это момент отказа, а не обслуживания, смешивать их нельзя.
        if verdict in ("in_window", "before_window", "after_window") and marked is not None and planned is not None:
            deviation = _minutes(marked - planned)
            deviations.append(deviation)
        rows.append({
            "sequence_no": s["sequence_no"],
            "stop_type": s["stop_type"],
            "order_id": s.get("order_id"),
            "address": s.get("address"),
            "planned_arrival": planned,
            "marked_at": marked,
            "deviation_min": deviation,
            "window_start": s.get("window_start"),
            "window_end": s.get("window_end"),
            "verdict": verdict,
            "failure_reason": s.get("failure_reason"),
        })

    marked_total = counts["in_window"] + counts["before_window"] + counts["after_window"]
    service_total = sum(1 for s in stops if s["stop_type"] in SERVICE_STOP_TYPES)
    summary = {
        "service_stops": service_total,
        "marked": marked_total,
        "in_window": counts["in_window"],
        "before_window": counts["before_window"],
        "after_window": counts["after_window"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "overdue": counts["overdue"],
        "pending": counts["pending"],
        "not_done": counts["not_done"],
        # Доля отметок НЕ позже конца окна среди всех отмеченных выполненными. None — отмеченных ещё нет.
        "on_time_pct": round(100 * (counts["in_window"] + counts["before_window"]) / marked_total) if marked_total else None,
        "avg_deviation_min": round(sum(deviations) / len(deviations)) if deviations else None,
        "max_deviation_min": max(deviations) if deviations else None,
    }
    return {"stops": rows, "summary": summary}


def driving_intervals(events, now):
    """
    Отрезки вождения [(начало, конец, идёт_ли_сейчас)] из журнала событий (по возрастанию времени).
    drive_start открывает отрезок, drive_pause / break_start / rest_start закрывает; повторный drive_start на
    ходу и остановка без вождения игнорируются; незакрытый отрезок продолжается до `now`.
    """
    intervals = []
    since = None
    for ev in events:
        et, t = ev["event_type"], ev["event_time"]
        if et == "drive_start":
            if since is None:
                since = t
        elif et in ("drive_pause", "break_start", "rest_start"):
            if since is not None:
                intervals.append((since, max(t, since), False))
                since = None
    if since is not None:
        intervals.append((since, max(now, since), True))
    return intervals


def analyze_rto(events, ruleset, now, period_start=None, period_end=None):
    """
    Строгий разбор РТО по журналу событий водителя (см. docstring модуля).

    Возвращает {"driving_min": …, "violations": [...], "findings": [...]}.
      violations — превышения: «continuous_driving» (непрерывное вождение дольше нормы без паузы нужной длины)
        и «daily_driving» (вождение за сутки дольше нормы без суточного отдыха). У каждого started_at — момент,
        когда норма была пройдена, ended_at — когда вождение остановилось (или `now`, если ongoing), peak_min —
        сколько набралось, exceeded_by_min — на сколько превышена норма.
      findings — «short_break» / «short_rest»: водитель нажал «перерыв»/«отдых», но вождение возобновилось раньше,
        чем прошло положенное время. Они объясняют, почему счётчик не обнулился.
    `period_start`/`period_end` ограничивают, какие нарушения относить к этому рейсу (журнал для расчёта счётчиков
    берётся шире — с запасом до начала рейса). Без границ — все.
    """
    max_cont = ruleset["max_continuous_driving_min"] * 60
    max_daily = ruleset["max_daily_driving_min"] * 60
    min_break = ruleset["min_short_break_min"] * 60
    min_rest = ruleset["min_daily_rest_min"] * 60

    intervals = driving_intervals(events, now)
    violations = []
    cont = daily = 0
    prev_end = None
    driving_sec = 0

    for start, end, ongoing in intervals:
        if prev_end is not None:
            gap = (start - prev_end).total_seconds()
            if gap >= min_rest:
                cont = daily = 0
            elif gap >= min_break:
                cont = 0
        d = (end - start).total_seconds()
        for kind, before, limit in (("continuous_driving", cont, max_cont), ("daily_driving", daily, max_daily)):
            if before + d > limit:
                violations.append({
                    "type": kind,
                    "started_at": start + timedelta(seconds=max(0, limit - before)),
                    "ended_at": end,
                    "peak_min": round((before + d) / 60, 1),
                    "limit_min": limit // 60,
                    "exceeded_by_min": round((before + d - limit) / 60, 1),
                    "ongoing": ongoing,
                })
        cont += d
        daily += d
        prev_end = end

        if (period_start is None or end >= period_start) and (period_end is None or start <= period_end):
            lo = start if period_start is None else max(start, period_start)
            hi = end if period_end is None else min(end, period_end)
            if hi > lo:
                driving_sec += (hi - lo).total_seconds()

    if period_start is not None or period_end is not None:
        violations = [
            v for v in violations
            if (period_end is None or v["started_at"] <= period_end) and (period_start is None or v["ended_at"] >= period_start)
        ]

    findings = []
    for i, ev in enumerate(events):
        if ev["event_type"] not in ("break_start", "rest_start"):
            continue
        t0 = ev["event_time"]
        resumed = next((e["event_time"] for e in events[i + 1:] if e["event_type"] == "drive_start"), None)
        if resumed is None:
            continue  # водитель ещё отдыхает (или события кончились): судить рано
        duration = (resumed - t0).total_seconds()
        required, kind = (min_break, "short_break") if ev["event_type"] == "break_start" else (min_rest, "short_rest")
        if duration < required:
            if (period_end is None or t0 <= period_end) and (period_start is None or resumed >= period_start):
                findings.append({
                    "type": kind,
                    "started_at": t0,
                    "duration_min": round(duration / 60, 1),
                    "required_min": required // 60,
                })

    return {"driving_min": round(driving_sec / 60, 1), "violations": violations, "findings": findings}


def route_period(events_for_route, marks, now, route_status):
    """
    Границы рейса по данным: (started_at, ended_at). Начало — первое событие РТО с этим рейсом; конец — позже из
    последнего такого события и последней отметки остановки для завершённого/отменённого рейса, `now` — для идущего.
    None в начале — событий с этим рейсом нет (РТО по рейсу судить не по чему).
    """
    times = [e["event_time"] for e in events_for_route]
    started = min(times) if times else None
    if route_status in ("completed", "cancelled"):
        candidates = times + [m for m in marks if m is not None]
        ended = max(candidates) if candidates else None
    else:
        ended = now
    return started, ended


# Запас до начала рейса, с которого берётся журнал водителя для счётчиков: вождение накапливается и из прошлого
# рейса того же дня (та же глубина, что у GET /rto/status — сутки).
RTO_LOOKBACK = timedelta(hours=24)


def build_route_report(route, stops, route_events, fetch_driver_events, ruleset, now):
    """
    Собирает отчёт по рейсу. `route` — {route_id, status, plate_number, driver_name, total_duration_min,
    total_distance_km}; `stops` — как для analyze_stops; `route_events` — события РТО с route_id этого рейса;
    `fetch_driver_events(since, until)` — функция, достающая события ВОДИТЕЛЯ за период (по возрастанию времени):
    роутер подставляет запрос в БД, а границы известны только здесь (начало и конец рейса считаются по данным),
    поэтому события запрашиваются лишь для нужного окна, а не за всё время.
    """
    stop_part = analyze_stops(stops, route["status"], now)
    rows = stop_part["stops"]
    marks = [r["marked_at"] for r in rows if r["verdict"] in ("in_window", "before_window", "after_window")]
    started, ended = route_period(route_events, marks, now, route["status"])

    service_rows = [r for r in rows if r["stop_type"] in SERVICE_STOP_TYPES and r["planned_arrival"] is not None]
    planned_start = rows[0]["planned_arrival"] if rows and rows[0]["planned_arrival"] is not None else None
    planned_end = max((r["planned_arrival"] for r in service_rows), default=None)
    last_mark = max(marks) if marks else None
    sm = stop_part["summary"]
    all_done = sm["service_stops"] > 0 and sm["pending"] + sm["overdue"] + sm["not_done"] == 0
    schedule = {
        "planned_start": planned_start,
        "planned_end": planned_end,
        "started_at": started,
        "last_mark_at": last_mark,
        # На сколько последняя отметка позже планового конца; только когда по каждой остановке есть исход.
        "finish_deviation_min": _minutes(last_mark - planned_end) if (all_done and last_mark and planned_end) else None,
        "planned_duration_min": route.get("total_duration_min"),
        "actual_duration_min": _minutes(last_mark - started) if (started and last_mark and all_done) else None,
    }

    if started is None or ended is None:
        rto = {"available": False, "driving_min": None, "violations": [], "findings": []}
    else:
        events = fetch_driver_events(started - RTO_LOOKBACK, ended)
        rto = {"available": True, **analyze_rto(events, ruleset, now, period_start=started, period_end=ended)}
    rto["limits"] = {
        "max_continuous_driving_min": ruleset["max_continuous_driving_min"],
        "min_short_break_min": ruleset["min_short_break_min"],
        "max_daily_driving_min": ruleset["max_daily_driving_min"],
        "min_daily_rest_min": ruleset["min_daily_rest_min"],
    }

    return {
        "route_id": route["route_id"],
        "status": route["status"],
        "plate_number": route.get("plate_number"),
        "driver_name": route.get("driver_name"),
        "generated_at": now,
        "schedule": schedule,
        "summary": sm,
        "stops": rows,
        "rto": rto,
    }


def summarize_for_list(route, stops, now):
    """Строка списка отчётов: только остановки (без журнала РТО — для списка это лишние запросы по каждому рейсу)."""
    part = analyze_stops(stops, route["status"], now)
    s = part["summary"]
    marks = [r["marked_at"] for r in part["stops"] if r["verdict"] in ("in_window", "before_window", "after_window")]
    return {
        "route_id": route["route_id"],
        "status": route["status"],
        "plate_number": route.get("plate_number"),
        "driver_name": route.get("driver_name"),
        "service_stops": s["service_stops"],
        "marked": s["marked"],
        "after_window": s["after_window"] + s["overdue"],  # отметки после окна плюс окна, которые уже прошли без отметки
        "failed": s["failed"],
        "on_time_pct": s["on_time_pct"],
        "last_mark_at": max(marks) if marks else None,
    }
