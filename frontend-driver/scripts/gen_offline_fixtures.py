"""
Генератор сценариев для проверки src/overlay.js НАСТОЯЩИМИ серверными правилами.

Приложение водителя повторяет часть серверной логики на JS (чтобы экран реагировал мгновенно, пока
действия лежат в очереди): порядок остановок, пропуск доставки при неудачном заборе, «последняя
посещённая точка», свёртка событий РТО. Дублирование опасно: правило поменяют на сервере — клиент молча
разойдётся. Поэтому этот скрипт случайно (но воспроизводимо, seed фиксирован) строит рейсы и
последовательности действий, прогоняет их через НАСТОЯЩИЙ backend-stack/backend/app/services/stops.py и
rto.py и печатает JSON: исходное состояние, действия из очереди и то, что должен показать экран. Дальше
scripts/offline-check.mjs сверяет с этим src/overlay.js.

Запуск вручную: python3 scripts/gen_offline_fixtures.py > /tmp/fixtures.json
"""
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "backend-stack" / "backend"
sys.path.insert(0, str(BACKEND))

from app.services.rto import compute_rto_status_from_events  # noqa: E402
from app.services.stops import (  # noqa: E402
    FAIL_REASONS_BY_STOP, SKIPPED_DELIVERY_REASON, VERDICT_MARK, all_stops_done, decide_stop_done,
    decide_stop_fail, is_done, is_failed, is_markable, last_passed_sequence_no, linked_delivery_to_skip,
    next_pending_stop,
)

RULESET = {"max_continuous_driving_min": 270, "max_daily_driving_min": 540}
T_BASE = datetime(2026, 10, 8, 6, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


# ------------------------------------------------------------------ рейсы и остановки

def build_route(rng):
    """depot, затем перемешанные остановки (у каждого заказа забор раньше доставки), иногда заправка, depot."""
    n_orders = rng.randint(1, 4)
    pool = []
    for k in range(n_orders):
        pool.append(("pickup", f"o{k}"))
    rng.shuffle(pool)
    seq_types = []
    pending_deliveries = []
    for t in pool:
        seq_types.append(t)
        pending_deliveries.append(("delivery", t[1]))
        # доставки могут вставляться в любой момент ПОСЛЕ своего забора
        if rng.random() < 0.5 and pending_deliveries:
            seq_types.append(pending_deliveries.pop(rng.randrange(len(pending_deliveries))))
    rng.shuffle(pending_deliveries)
    seq_types.extend(pending_deliveries)
    if rng.random() < 0.35:
        seq_types.insert(rng.randint(1, len(seq_types)), ("refuel", None))
    stops = [{"sequence_no": 0, "stop_type": "depot", "order_id": None}]
    for i, (typ, oid) in enumerate(seq_types, start=1):
        stops.append({"sequence_no": i, "stop_type": typ, "order_id": oid})
    stops.append({"sequence_no": len(stops), "stop_type": "depot", "order_id": None})
    for s in stops:
        s["actual_departure"] = None
        s["failure_reason"] = None
    return stops


def server_apply(stops, seq, kind, reason, when):
    """Что делает серверный роутер при отметке (driver_app.py), на настоящих правилах решения."""
    target = next(s for s in stops if s["sequence_no"] == seq)
    target["actual_departure"] = when
    if kind == "fail":
        target["failure_reason"] = reason
        skip = linked_delivery_to_skip(stops, target)
        if skip is not None:
            skip["actual_departure"] = when
            skip["failure_reason"] = SKIPPED_DELIVERY_REASON


def js_stop(s):
    """Остановка в том виде, в каком её отдаёт GET /drivers/{id}/route."""
    return {
        "sequence_no": s["sequence_no"], "stop_type": s["stop_type"], "order_id": s["order_id"],
        "markable": is_markable(s), "done": is_done(s), "failed": is_failed(s),
        "failure_reason": s["failure_reason"],
        "actual_departure": iso(s["actual_departure"]) if s["actual_departure"] else None,
    }


def route_scenario(rng, idx):
    stops = build_route(rng)
    when = T_BASE
    # Сервер уже знает о части остановок (они отмечены раньше, чем телефон ушёл без связи)
    for _ in range(rng.randint(0, 2)):
        nxt = next_pending_stop(stops)
        if nxt is None:
            break
        when += timedelta(minutes=rng.randint(5, 20))
        can_fail = nxt["stop_type"] in FAIL_REASONS_BY_STOP and rng.random() < 0.3
        reason = rng.choice(FAIL_REASONS_BY_STOP[nxt["stop_type"]]) if can_fail else None
        server_apply(stops, nxt["sequence_no"], "fail" if can_fail else "done", reason, when)
    initial = [js_stop(s) for s in stops]
    planned = rng.random() < 0.2 and all(not is_done(s) for s in stops)
    # Как настоящий GET /drivers/{id}/route: вместе с готовыми производными полями (их считает сервер).
    route = {
        "route_id": f"r{idx}", "status": "planned" if planned else "active", "stops": initial,
        "next_sequence_no": (next_pending_stop(stops) or {}).get("sequence_no"),
        "all_done": all_stops_done(stops),
        "last_passed_sequence_no": last_passed_sequence_no(stops),
    }

    items = []
    if planned:
        items.append({"type": "rto_event", "driverId": "d", "routeId": route["route_id"], "eventType": "drive_start",
                      "clientEventId": f"e{idx}", "occurredAt": iso(when + timedelta(minutes=1)), "id": f"i{idx}-0"})
        when += timedelta(minutes=1)
    status = "active"
    n_actions = rng.randint(0, 6)
    for k in range(n_actions):
        nxt = next_pending_stop(stops)
        if nxt is None:
            break
        when += timedelta(minutes=rng.randint(3, 25))
        fail = nxt["stop_type"] in FAIL_REASONS_BY_STOP and rng.random() < 0.35
        reason = rng.choice(FAIL_REASONS_BY_STOP[nxt["stop_type"]]) if fail else None
        decision = (decide_stop_fail(status, stops, nxt["sequence_no"], reason) if fail
                    else decide_stop_done(status, stops, nxt["sequence_no"]))
        assert decision.verdict == VERDICT_MARK, (idx, nxt, decision)   # генератор строит только допустимое
        server_apply(stops, nxt["sequence_no"], "fail" if fail else "done", reason, when)
        item = {"type": "stop_fail" if fail else "stop_done", "driverId": "d", "routeId": route["route_id"],
                "sequenceNo": nxt["sequence_no"], "occurredAt": iso(when), "id": f"i{idx}-{k + 1}"}
        if fail:
            item["reason"] = reason
        items.append(item)

    expected = {
        "status": status,
        "stops": [{"sequence_no": s["sequence_no"], "done": is_done(s), "failed": is_failed(s),
                   "failure_reason": s["failure_reason"]} for s in stops],
        "next_sequence_no": (next_pending_stop(stops) or {}).get("sequence_no"),
        "all_done": all_stops_done(stops),
        "last_passed_sequence_no": last_passed_sequence_no(stops),
    }
    return {"route": route, "items": items, "expected": expected}


# ------------------------------------------------------------------ РТО

def next_rto_event(rng, driving):
    """Правдоподобное следующее событие: то, что приложение предложило бы водителю."""
    if driving:
        return rng.choice(["drive_pause", "break_start", "rest_start", "drive_pause"])
    return rng.choice(["drive_start", "drive_start", "drive_start", "break_end", "rest_end", "break_start", "rest_start"])


def rto_scenario(rng, idx):
    t = T_BASE
    events, driving = [], False
    for _ in range(rng.randint(0, 6)):
        t += timedelta(minutes=rng.randint(10, 90))
        ev = next_rto_event(rng, driving)
        events.append({"event_type": ev, "event_time": t})
        driving = ev == "drive_start" if ev == "drive_start" else (False if ev in ("drive_pause", "break_start", "rest_start") else driving)
    pending = []
    for _ in range(rng.randint(1, 5)):
        t += timedelta(minutes=rng.randint(5, 80))
        ev = next_rto_event(rng, driving)
        pending.append({"event_type": ev, "event_time": t})
        driving = ev == "drive_start" if ev == "drive_start" else (False if ev in ("drive_pause", "break_start", "rest_start") else driving)

    last_base = events[-1]["event_time"] if events else T_BASE
    # Момент последнего удачного опроса: после последнего события на сервере, но, возможно, УЖЕ ПОСЛЕ
    # некоторых из ещё не отправленных (опрос прошёл, а очередь нет) — самый тонкий случай.
    t0 = last_base + timedelta(minutes=rng.randint(0, 60)) if rng.random() < 0.5 else pending[rng.randrange(len(pending))]["event_time"] + timedelta(minutes=rng.randint(0, 30))
    t0 = max(t0, last_base)
    t1 = max(t0, pending[-1]["event_time"]) + timedelta(minutes=rng.randint(0, 45))

    status0 = compute_rto_status_from_events(events, RULESET, now=t0)
    expected = compute_rto_status_from_events(events + pending, RULESET, now=t1)
    return {
        "raw": {
            "is_currently_driving": status0["is_currently_driving"],
            "continuous_driving_min": status0["continuous_driving_min"],
            "daily_driving_min": status0["daily_driving_min"],
            "continuous_driving_limit_min": RULESET["max_continuous_driving_min"],
            "daily_driving_limit_min": RULESET["max_daily_driving_min"],
            "needs_break_now": status0["needs_break_now"],
            "last_event_type": status0["last_event_type"],
        },
        "fetched_at": iso(t0),
        "now": iso(t1),
        "items": [{"type": "rto_event", "driverId": "d", "routeId": None, "eventType": p["event_type"],
                   "clientEventId": f"c{idx}-{i}", "occurredAt": iso(p["event_time"]), "id": f"r{idx}-{i}"}
                  for i, p in enumerate(pending)],
        "expected": {
            "is_currently_driving": expected["is_currently_driving"],
            "continuous_driving_min": expected["continuous_driving_min"],
            "daily_driving_min": expected["daily_driving_min"],
            "last_event_type": expected["last_event_type"],
        },
    }


def main():
    rng = random.Random(20261008)
    out = {
        "routes": [route_scenario(rng, i) for i in range(300)],
        "rto": [rto_scenario(rng, i) for i in range(300)],
    }
    json.dump(out, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
