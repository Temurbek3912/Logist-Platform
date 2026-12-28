"""
Общий «стенд» браузерных проверок приложения водителя: сборка приложения (esbuild), подмена backend в
памяти на настоящих модулях backend-stack, настоящие токены, помощники для страниц. Сценарии лежат в
двух файлах — e2e-driver.py (основной рейс, вход, «не получилось») и e2e-offline.py (офлайн-очередь);
оба импортируют этот модуль. Разделение нужно только потому, что один файл не укладывался в лимит
времени одной команды в песочнице (300 с).

Настройки — переменные окружения: ESBUILD (путь к esbuild, по умолчанию node_modules/.bin/esbuild),
SHOTS_DIR (папка для скриншотов ключевых экранов).
"""
import json
import os
import subprocess
import sys
import re
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT.parent / "backend-stack" / "backend"
sys.path.insert(0, str(BACKEND))

from app.services.crud import route_complete_blocker, route_ownership_error  # noqa: E402
from app.services.offline import resolve_event_time  # noqa: E402
from app.services.positions import ERROR_MESSAGES as POSITION_ERRORS, is_newer, validate_fix  # noqa: E402
from app.services.rto import compute_rto_status_from_events  # noqa: E402
from app.services.stops import (  # noqa: E402
    FAIL_REASONS_BY_STOP, SKIPPED_DELIVERY_REASON,
    VERDICT_ALREADY_DONE, VERDICT_CONFLICT, VERDICT_INVALID, VERDICT_NOT_FOUND,
    all_stops_done, decide_stop_done, decide_stop_fail, is_done, is_failed, is_markable,
    last_passed_sequence_no, linked_delivery_to_skip, next_pending_stop,
)

# Вход и права — НАСТОЯЩИЕ: токены выдаёт и проверяет app/services/auth.py, «чьи это данные» решает
# настоящая driver_access_error, а какой эндпоинт кому доступен — та же таблица EXPECTED, что проверяет
# backend-тест tests/test_auth_policy.py. Подмена не придумывает свои правила доступа.
from app.services.auth import (  # noqa: E402
    LoginThrottle, TokenError, access_code_lookup_hash, bearer_token_from_header, driver_access_error,
    generate_access_code, issue_token, load_auth_config, normalize_access_code, token_expiry, verify_token,
)
sys.path.insert(0, str(BACKEND / "tests"))
from test_auth_policy import EXPECTED as POLICY  # noqa: E402

AUTH_CFG = load_auth_config({"AUTH_SECRET": "e2e-driver-" + "s3cret-" * 6, "DISPATCHER_PASSWORD": "e2e-dispatcher-pass"})
DRIVER_CODE = generate_access_code()            # код, который «выдал диспетчер» водителю DRIVER
SESSION_KEY = "logist-driver-session"
ESBUILD = os.environ.get("ESBUILD", str(ROOT / "node_modules/.bin/esbuild"))
# https, а не http: геолокация в Chrome работает только в «безопасном контексте».
API = "https://api.test"
RULESET = {"max_continuous_driving_min": 270, "max_daily_driving_min": 540}

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"OK   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {extra}")


# ---------------------------------------------------------------- сборка
out = Path(tempfile.mkdtemp(prefix="logist-driver-e2e-"))
subprocess.run(
    [ESBUILD, "src/main.jsx", "--bundle", f"--outfile={out}/app.js", "--loader:.js=jsx",
     f'--define:import.meta.env.VITE_API_URL="{API}"', '--define:process.env.NODE_ENV="development"',
     "--format=iife", "--log-level=warning"],
    cwd=ROOT, check=True,
)
subprocess.run([ESBUILD, "src/styles.css", f"--outfile={out}/app.css", "--log-level=warning"], cwd=ROOT, check=True)
HTML = ('<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<link rel="stylesheet" href="/app.css"></head><body><div id="root"></div>'
        '<script src="/app.js"></script></body></html>')

DRIVER = "3f2b8c1e-7a4d-4e9b-9c55-0a1b2c3d4e5f"
OTHER_DRIVER = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def now():
    return datetime.now(timezone.utc)


def parse_dt(value):
    """ISO-строка с телефона → datetime (как разбирает pydantic); не строка → None."""
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# ------------------------------------------------- «backend» в памяти
class FakeApi:
    def __init__(self, status="planned", two_orders=False):
        t0 = now()
        self.driver_exists = True
        self.fail_network = False
        # --- вход и права (см. authorize / handle_driver_login)
        self.force_401 = False
        self.unknown_endpoints = []   # вызовы, которых нет в таблице политики, — ошибка фронтенда
        self.unauthorized = []        # отклонённые запросы (без токена / просрочен / подделан)
        self.forbidden = []           # токен верный, но данные чужого водителя
        self.authorized_calls = []    # принятые запросы с настоящим токеном
        self.login_attempts = []      # коды, с которыми пытались войти
        self.throttle = LoginThrottle(max_failures=5, window_s=900)
        self.code_hash = access_code_lookup_hash(AUTH_CFG, DRIVER_CODE)
        self.refuel_fails = False
        # --- офлайн-очередь: чего подмена умеет сверх обычного ответа (см. install_routes)
        self.positions = {}       # последняя принятая позиция водителя (как таблица driver_positions)
        self.position_calls = []  # тела всех запросов позиции, дошедших до обработчика (в т.ч. отклонённых)
        self.position_no_route = False  # сервер «не видит идущего рейса» для позиции, хотя GET рейса отдаёт его как идущий (выезд ещё не дошёл)
        self.drop_responses = 0   # столько ближайших отметок/событий РТО «потеряют ответ»: сервер их ОБРАБОТАЛ, ответ оборван
        self.http_errors = []     # статусы (500, 503…), которыми ответить на ближайшие отметки/события РТО, НЕ обрабатывая
        self.hold_gets = 0        # столько ближайших GET рейса/РТО «зависнут»: ответ посчитан сразу, отдан позже (release_held)
        self.held = []
        self.received = []        # (путь, тело, момент получения сервером) отметок и событий РТО — для сверки времени
        self.rto_ids = {}         # client_event_id → ответ: дедупликация, как ON CONFLICT DO NOTHING в app/routers/rto.py
        self.log = []
        self.orders = {"o1": "planned"}
        self.order_reasons = {}
        self.events = []
        self.route = {
            "id": "r1", "status": status, "driver_id": DRIVER, "plate": "01 A 123 BC",
            "stops": [
                self._stop(0, "depot", t0),
                self._stop(1, "pickup", t0 + timedelta(minutes=20), order_id="o1",
                           address="ул. Навои, 1", client_name="Иванов И.", client_phone="+998901234567",
                           weight_kg=120.4, volume_m3=1.46, is_fragile=True,
                           window=(t0, t0 + timedelta(hours=3))),
                self._stop(2, "delivery", t0 + timedelta(hours=2), order_id="o1",
                           address="пр. Амира Темура, 9", weight_kg=120.4, volume_m3=1.46, is_fragile=False,
                           window=(t0 + timedelta(hours=1), t0 + timedelta(hours=6))),
                self._stop(3, "depot", t0 + timedelta(hours=3)),
            ],
        }
        if two_orders:
            # Два заказа, связанные парами: забор A, забор B, доставка A, доставка B.
            self.orders = {"A": "planned", "B": "planned"}
            self.route["stops"] = [
                self._stop(0, "depot", t0),
                self._stop(1, "pickup", t0 + timedelta(minutes=20), order_id="A", address="ул. Навои, 1",
                           client_name="Иванов И.", weight_kg=50, volume_m3=0.5, is_fragile=False),
                self._stop(2, "pickup", t0 + timedelta(minutes=40), order_id="B", address="ул. Бабура, 5",
                           client_name="Петров П.", weight_kg=70, volume_m3=0.7, is_fragile=False),
                self._stop(3, "delivery", t0 + timedelta(hours=2), order_id="A", address="пр. Амира Темура, 9",
                           weight_kg=50, volume_m3=0.5, is_fragile=False),
                self._stop(4, "delivery", t0 + timedelta(hours=3), order_id="B", address="ул. Мустакиллик, 7",
                           weight_kg=70, volume_m3=0.7, is_fragile=False),
                self._stop(5, "depot", t0 + timedelta(hours=4)),
            ]
        if status == "active":
            for k in self.orders:
                self.orders[k] = "in_transit"
            self.events.append({"event_type": "drive_start", "event_time": now()})

    @staticmethod
    def _stop(seq, stop_type, planned, **kw):
        window = kw.pop("window", (None, None))
        return {
            "sequence_no": seq, "stop_type": stop_type, "order_id": kw.pop("order_id", None),
            "planned_arrival": planned, "actual_departure": None,
            "lat": 41.3 + seq / 100, "lon": 69.2 + seq / 100,
            "address": kw.pop("address", None), "window_start": window[0], "window_end": window[1],
            "client_name": kw.pop("client_name", None), "client_phone": kw.pop("client_phone", None),
            "weight_kg": kw.pop("weight_kg", None), "volume_m3": kw.pop("volume_m3", None),
            "is_fragile": kw.pop("is_fragile", None), "station_name": kw.pop("station_name", None),
            "failure_reason": None,
        }

    # --- то, что НЕ в UI: «за спиной» водителя
    def mark_done_behind_back(self, seq):
        for s in self.route["stops"]:
            if s["sequence_no"] == seq:
                s["actual_departure"] = now()

    def _apply_fail(self, seq, reason, ts=None):
        """То же, что делает роутер: остановка → неудачна, заказ → failed, доставка связанного заказа → пропуск."""
        target = next(s for s in self.route["stops"] if s["sequence_no"] == seq)
        ts = ts or now()
        target["actual_departure"], target["failure_reason"] = ts, reason
        failed = None
        oid = target["order_id"]
        if oid and self.orders.get(oid) in ("planned", "in_transit"):
            self.orders[oid], self.order_reasons[oid] = "failed", reason
            failed = oid
        skip = linked_delivery_to_skip(self.route["stops"], target)
        if skip is not None:
            skip["actual_departure"], skip["failure_reason"] = ts, SKIPPED_DELIVERY_REASON
        return failed, (skip["sequence_no"] if skip else None)

    def fail_behind_back(self, seq, reason):  # например, водитель отметил на втором устройстве
        self._apply_fail(seq, reason)

    @staticmethod
    def _iso(v):
        return v.isoformat() if isinstance(v, datetime) else v

    def _driver_stop(self, s):
        wo = s["stop_type"] in ("pickup", "delivery")
        return {
            "sequence_no": s["sequence_no"], "stop_type": s["stop_type"], "order_id": s["order_id"],
            "address": s["address"], "lat": s["lat"], "lon": s["lon"],
            "planned_arrival": self._iso(s["planned_arrival"]),
            "window_start": self._iso(s["window_start"]), "window_end": self._iso(s["window_end"]),
            "client_name": s["client_name"] if wo else None, "client_phone": s["client_phone"] if wo else None,
            "weight_kg": s["weight_kg"] if wo else None, "volume_m3": s["volume_m3"] if wo else None,
            "is_fragile": s["is_fragile"] if wo else None,
            "station_name": s["station_name"] if s["stop_type"] == "refuel" else None,
            "markable": is_markable(s), "done": is_done(s), "failed": is_failed(s),
            "failure_reason": s["failure_reason"], "actual_departure": self._iso(s["actual_departure"]),
        }

    def _err(self, status, code, message, **extra):
        return status, {"detail": {"code": code, "message": message, **extra}}

    def _stop_time(self, claimed):
        """Время отметки остановки — так же, как в роутере: присланное телефоном, но в границах offline.resolve_event_time."""
        last = max((x["actual_departure"] for x in self.route["stops"] if isinstance(x["actual_departure"], datetime)),
                   default=None)
        return resolve_event_time(parse_dt(claimed), now(), not_before=last)[0]

    def handle_driver_login(self, body):
        """Зеркалит app/routers/auth.py::driver_login — на НАСТОЯЩИХ ограничителе, хешировании кода и токене."""
        self.login_attempts.append(body.get("code"))
        wait = self.throttle.retry_after("ip")
        if wait:
            return 429, {"detail": {"code": "too_many_attempts", "message": "Слишком много попыток входа", "retry_after_s": wait}}
        h = access_code_lookup_hash(AUTH_CFG, body.get("code"))
        if h is None or h != self.code_hash or not self.driver_exists:   # «не код» и «нет такого кода» — один ответ
            self.throttle.record_failure("ip")
            return 401, {"detail": {"code": "invalid_code", "message": "Неверный код доступа"}}
        self.throttle.record_success("ip")
        now = time.time()
        return 200, {"token": issue_token(AUTH_CFG, "driver", DRIVER, now=now), "role": "driver",
                     "expires_at": datetime.fromtimestamp(token_expiry(AUTH_CFG, "driver", now=now), tz=timezone.utc).isoformat(),
                     "driver_id": DRIVER}

    def handle(self, method, path, body):
        p = urlsplit(path).path
        self.log.append((method, p, body))
        r = self.route

        if p.startswith("/drivers/") and p.endswith("/route") and method == "GET":
            did = p[len("/drivers/"):-len("/route")]
            if did != DRIVER or not self.driver_exists:
                return self._err(404, "driver_not_found", "Водитель не найден")
            if r is None or r["status"] not in ("planned", "active"):
                return 200, None
            nxt = next_pending_stop(r["stops"])
            return 200, {
                "route_id": r["id"], "status": r["status"], "vehicle_id": "v1", "plate_number": r["plate"],
                "total_distance_km": 183.4, "total_duration_min": 245,
                "stops": [self._driver_stop(s) for s in r["stops"]],
                "next_sequence_no": nxt["sequence_no"] if nxt else None,
                "all_done": all_stops_done(r["stops"]),
                "last_passed_sequence_no": last_passed_sequence_no(r["stops"]),
            }

        if p == "/driver/position" and method == "POST":
            # Порядок и правила — как в app/routers/positions.py: сначала проверка точки (422), потом «есть ли идущий
            # рейс» (409), потом запись только если точка строго новее сохранённой. Проверка точки — НАСТОЯЩИЙ код.
            self.position_calls.append(body)
            fix, err = validate_fix(body.get("lat"), body.get("lon"), body.get("accuracy_m"), body.get("speed_mps"),
                                    body.get("heading_deg"), parse_dt(body.get("recorded_at")), now())
            if err:
                return self._err(422, err, POSITION_ERRORS[err])
            if self.position_no_route or r is None or r["status"] != "active":
                return self._err(409, "no_active_route", "У водителя нет идущего рейса: позиция не принимается")
            stored = self.positions.get(DRIVER)
            if stored is None or is_newer(fix["recorded_at"], stored["recorded_at"]):
                self.positions[DRIVER] = fix
                return 200, {"stored": True}
            return 200, {"stored": False}

        if p.startswith("/rto/status/") and method == "GET":
            evs = sorted(self.events, key=lambda e: e["event_time"])
            st = compute_rto_status_from_events(evs, RULESET, now=now())
            return 200, {
                "driver_id": DRIVER, "is_currently_driving": st["is_currently_driving"],
                "continuous_driving_min": st["continuous_driving_min"], "daily_driving_min": st["daily_driving_min"],
                "continuous_driving_limit_min": RULESET["max_continuous_driving_min"],
                "daily_driving_limit_min": RULESET["max_daily_driving_min"],
                "needs_break_now": st["needs_break_now"], "last_event_type": st["last_event_type"],
            }

        if p == "/rto/events" and method == "POST":
            if body["driver_id"] != DRIVER or not self.driver_exists:
                return 404, {"detail": "Водитель не найден"}
            if body.get("route_id"):
                if r is None:
                    return 404, {"detail": "Маршрут не найден"}
                err = route_ownership_error(r["driver_id"], body["driver_id"])
                if err:
                    return 409, {"detail": err}
            cid = body.get("client_event_id")
            if cid is not None:
                try:
                    uuid.UUID(str(cid))
                except ValueError:  # pydantic: client_event_id: Optional[uuid.UUID] — не UUID → 422
                    return 422, {"detail": [{"loc": ["body", "client_event_id"], "msg": "value is not a valid uuid"}]}
                if cid in self.rto_ids:  # повтор: событие уже записано, отдаём прежний ответ и НИЧЕГО не меняем
                    return 200, self.rto_ids[cid]
            last = max((e["event_time"] for e in self.events), default=None)
            ts, _adjusted = resolve_event_time(parse_dt(body.get("event_time")), now(), not_before=last)
            self.events.append({"event_type": body["event_type"], "event_time": ts})
            if body["event_type"] == "drive_start" and r and r["status"] in ("draft", "planned"):
                r["status"] = "active"
                for k in self.orders:
                    if self.orders[k] == "planned":
                        self.orders[k] = "in_transit"
            out = {"id": str(uuid.uuid4()), "driver_id": DRIVER, "event_type": body["event_type"],
                   "event_time": ts.isoformat()}
            if cid is not None:
                self.rto_ids[cid] = out
            return 200, out

        if p.startswith("/routes/") and "/stops/" in p and p.endswith("/done") and method == "POST":
            rid, rest = p[len("/routes/"):].split("/stops/")
            seq = int(rest[:-len("/done")])
            if r is None or r["id"] != rid:
                return self._err(404, "route_not_found", "Маршрут не найден")
            err = route_ownership_error(r["driver_id"], body["driver_id"])
            if err:
                return self._err(409, "not_your_route", err)
            d = decide_stop_done(r["status"], r["stops"], seq)
            if d.verdict == VERDICT_NOT_FOUND:
                return self._err(404, d.code, d.message)
            if d.verdict == VERDICT_CONFLICT:
                extra = {"expected_sequence_no": d.expected_sequence_no} if d.expected_sequence_no is not None else {}
                return self._err(409, d.code, d.message, **extra)
            target = next(s for s in r["stops"] if s["sequence_no"] == seq)
            delivered = None
            if d.verdict != VERDICT_ALREADY_DONE:
                target["actual_departure"] = self._stop_time(body.get("occurred_at"))
                if target["stop_type"] == "delivery" and target["order_id"]:
                    if self.orders.get(target["order_id"]) in ("planned", "in_transit"):
                        self.orders[target["order_id"]] = "delivered"
                        delivered = target["order_id"]
            nxt = next_pending_stop(r["stops"])
            return 200, {
                "route_id": r["id"], "sequence_no": seq, "already_done": d.verdict == VERDICT_ALREADY_DONE,
                "actual_departure": self._iso(target["actual_departure"]), "delivered_order_id": delivered,
                "next_sequence_no": nxt["sequence_no"] if nxt else None, "all_done": all_stops_done(r["stops"]),
            }

        if p.startswith("/routes/") and "/stops/" in p and p.endswith("/fail") and method == "POST":
            rid, rest = p[len("/routes/"):].split("/stops/")
            seq = int(rest[:-len("/fail")])
            if r is None or r["id"] != rid:
                return self._err(404, "route_not_found", "Маршрут не найден")
            err = route_ownership_error(r["driver_id"], body["driver_id"])
            if err:
                return self._err(409, "not_your_route", err)
            d = decide_stop_fail(r["status"], r["stops"], seq, body["reason"])
            if d.verdict == VERDICT_NOT_FOUND:
                return self._err(404, d.code, d.message)
            if d.verdict == VERDICT_INVALID:
                return self._err(422, d.code, d.message)
            if d.verdict == VERDICT_CONFLICT:
                extra = {"expected_sequence_no": d.expected_sequence_no} if d.expected_sequence_no is not None else {}
                return self._err(409, d.code, d.message, **extra)
            already = d.verdict == VERDICT_ALREADY_DONE
            failed, skipped = (None, None) if already else self._apply_fail(
                seq, body["reason"], self._stop_time(body.get("occurred_at")))
            nxt = next_pending_stop(r["stops"])
            return 200, {
                "route_id": r["id"], "sequence_no": seq, "already_done": already,
                "failed_order_id": failed, "skipped_sequence_no": skipped,
                "next_sequence_no": nxt["sequence_no"] if nxt else None, "all_done": all_stops_done(r["stops"]),
            }

        if p.startswith("/routes/") and p.endswith("/complete") and method == "POST":
            if r is None:
                return 404, {"detail": "Маршрут не найден"}
            err = route_ownership_error(r["driver_id"], body["driver_id"])
            if err:
                return 409, {"detail": err}
            blocker = route_complete_blocker(r["status"])
            if blocker:
                return 409, {"detail": blocker}
            delivered_now = [k for k, v in self.orders.items() if v in ("planned", "in_transit")]
            for k in delivered_now:  # как UPDATE orders ... WHERE status IN ('planned','in_transit')
                self.orders[k] = "delivered"
            r["status"] = "completed"
            return 200, {"route_id": r["id"], "delivered_order_ids": delivered_now}

        if p.startswith("/routes/") and p.endswith("/emergency-refuel") and method == "POST":
            if self.refuel_fails:
                return 422, {"detail": "Не найдено ни одной доступной АЗС поблизости"}
            after = body["after_sequence_no"]
            for s in r["stops"]:
                if s["sequence_no"] > after:
                    s["sequence_no"] += 1
            new = self._stop(after + 1, "refuel", now() + timedelta(minutes=15), station_name="АЗС Орбита")
            new["lat"], new["lon"] = body["current_lat"], body["current_lon"]
            r["stops"].append(new)
            r["stops"].sort(key=lambda s: s["sequence_no"])
            return 200, {"station_name": "АЗС Орбита", "station_id": str(uuid.uuid4()),
                         "new_stop_id": str(uuid.uuid4()), "detour_min": 7}

        return 405, {}


def _policy_regex(template):
    return re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", template) + "$")


_POLICY_RULES = sorted(
    ((m, _policy_regex(pth), lvl) for (m, pth), lvl in POLICY.items()),
    key=lambda rule: rule[1].pattern.count("[^/]+"),  # точные пути раньше шаблонных
)


def access_level(method, path):
    for m, rx, lvl in _POLICY_RULES:
        if m == method and rx.match(path):
            return lvl
    return None


def requested_driver(api, method, path, body):
    """Чьи данные трогает запрос — так же, как это определяют настоящие обработчики."""
    for rx in (r"^/drivers/([^/]+)/route$", r"^/rto/status/([^/]+)$"):
        m = re.match(rx, path)
        if m:
            return m.group(1)
    if method == "POST" and re.match(r"^/rto/events$|^/driver/position$|^/routes/[^/]+/(stops/[^/]+/(done|fail)|complete)$", path):
        return (body or {}).get("driver_id")
    if method == "POST" and re.match(r"^/routes/[^/]+/emergency-refuel$", path):
        return api.route["driver_id"] if api.route else None   # водитель берётся из самого маршрута
    return None


def authorize(api, method, path, headers, body):
    """Что сделал бы настоящий backend до обработчика: None — пропустить, иначе (статус, тело)."""
    level = access_level(method, path)
    if level is None:
        api.unknown_endpoints.append((method, path))
        return 404, {"detail": "Not Found"}
    if level == "public":
        return None
    if api.force_401:
        api.unauthorized.append((method, path, "forced"))
        return 401, {"detail": {"code": "token_invalid", "message": "Недействительный токен"}}
    token = bearer_token_from_header(headers.get("authorization"))
    if token is None:
        api.unauthorized.append((method, path, "no token"))
        return 401, {"detail": {"code": "not_authenticated", "message": "Требуется вход"}}
    try:
        principal = verify_token(AUTH_CFG, token)
    except TokenError as exc:
        api.unauthorized.append((method, path, exc.code))
        return 401, {"detail": {"code": "token_expired" if exc.code == "expired" else "token_invalid", "message": "x"}}
    if level == "dispatcher" and principal.role != "dispatcher":
        api.forbidden.append((method, path, "role"))
        return 403, {"detail": {"code": "forbidden", "message": "Доступно только диспетчеру"}}
    if level == "actor":
        err = driver_access_error(principal, requested_driver(api, method, path, body))
        if err:
            api.forbidden.append((method, path, "other driver"))
            return 403, {"detail": {"code": "forbidden_driver", "message": err}}
    api.authorized_calls.append((method, path))
    return None


def install_routes(page, api):
    def route(r):
        req = r.request
        path = req.url[len(API):] or "/"
        if path.split("?")[0] == "/":
            return r.fulfill(status=200, content_type="text/html", body=HTML)
        if path == "/app.js":
            return r.fulfill(status=200, content_type="application/javascript", body=(out / "app.js").read_text())
        if path == "/app.css":
            return r.fulfill(status=200, content_type="text/css", body=(out / "app.css").read_text())
        if api.fail_network:
            return r.abort("failed")
        body = json.loads(req.post_data) if req.post_data else None
        route_path = path.split("?")[0]
        denied = authorize(api, req.method, route_path, req.headers, body)
        # «Действие» водителя — то, что идёт через очередь: отметка остановки или событие РТО.
        is_action = req.method == "POST" and bool(
            re.match(r"^/rto/events$|^/routes/[^/]+/stops/[^/]+/(done|fail)$", route_path))
        if denied is not None:
            status, payload = denied
        elif route_path == "/auth/driver-login" and req.method == "POST":
            status, payload = api.handle_driver_login(body)
        elif is_action and api.http_errors:
            # Сервер «упал»: запрос НЕ обработан (в отличие от drop_responses, где обработан, а ответ потерян).
            status, payload = api.http_errors.pop(0), {"detail": "Internal Server Error"}
        else:
            if is_action:
                api.received.append((route_path, body, now()))
            status, payload = api.handle(req.method, path, body)
            if is_action and api.drop_responses > 0:
                api.drop_responses -= 1
                return r.abort("failed")  # запрос дошёл и выполнен, а ответ до телефона не добрался
        if req.method == "GET" and api.hold_gets > 0 and route_path.startswith(("/drivers/", "/rto/status/")):
            api.hold_gets -= 1
            api.held.append((r, status, payload))  # ответ уже посчитан (с СЕГОДНЯШНИМ состоянием), но отдан позже
            return None
        return r.fulfill(status=status, content_type="application/json", body=json.dumps(payload))
    page.route(f"{API}/**", route)


def release_held(api):
    """Отдать «зависшие» ответы GET (api.hold_gets) — устаревшие к этому моменту, как при медленной сети."""
    held, api.held = api.held, []
    for r, status, payload in held:
        r.fulfill(status=status, content_type="application/json", body=json.dumps(payload))
    return len(held)


def trigger_refresh(page):
    """Заставить приложение перечитать рейс: так же, как при возврате на вкладку (visibilitychange)."""
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


def go_online(page, api):
    """Связь вернулась: подмена снова отвечает, а у страницы — событие `online` (оно будит очередь)."""
    api.fail_network = False
    page.evaluate("window.dispatchEvent(new Event('online'))")


def stored_queue(page):
    """Очередь, как она лежит на телефоне (localStorage)."""
    raw = page.evaluate("localStorage.getItem('logist-driver-queue')")
    return json.loads(raw) if raw else []


def calls(api, method, prefix=""):
    return [(p, b) for m, p, b in api.log if m == method and p.startswith(prefix)]


def seeded_session(kind):
    """Содержимое сохранённой сессии для теста. Токены — настоящие (issue_token)."""
    now = time.time()
    if kind == "valid":
        t = issue_token(AUTH_CFG, "driver", DRIVER, now=now)
        return {"token": t, "driverId": DRIVER, "expiresAt": int((now + 24 * 3600) * 1000)}
    if kind == "expired_locally":      # срок, записанный на телефоне, уже прошёл
        t = issue_token(AUTH_CFG, "driver", DRIVER, now=now - 25 * 3600)
        return {"token": t, "driverId": DRIVER, "expiresAt": int((now - 3600) * 1000)}
    if kind == "expired_on_server":    # на телефоне срок «ещё не вышел», а сервер уже считает токен просроченным
        t = issue_token(AUTH_CFG, "driver", DRIVER, now=now - 25 * 3600)
        return {"token": t, "driverId": DRIVER, "expiresAt": int((now + 3600) * 1000)}
    if kind == "other_drivers_token":  # токен ДРУГОГО водителя при чужом id в сессии — попытка выдать себя за DRIVER
        t = issue_token(AUTH_CFG, "driver", OTHER_DRIVER, now=now)
        return {"token": t, "driverId": DRIVER, "expiresAt": int((now + 24 * 3600) * 1000)}
    if kind == "dispatcher_token":     # токен диспетчера действует и за водителя (он вправе всё, что водитель)
        t = issue_token(AUTH_CFG, "dispatcher", user_id="bbbbbbbb-0000-4000-8000-000000000002", now=now)
        return {"token": t, "driverId": DRIVER, "expiresAt": int((now + 12 * 3600) * 1000)}
    raise ValueError(kind)


def new_page(browser, api, geo=True, driver_in_storage=False, lang="ru-RU", session=None):
    kwargs = dict(timezone_id="Asia/Tashkent", locale=lang, viewport={"width": 390, "height": 844})
    if geo:
        kwargs.update(permissions=["geolocation"], geolocation={"latitude": 41.311, "longitude": 69.279})
    ctx = browser.new_context(**kwargs)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text)
            if m.type == "error" and "Failed to load resource" not in m.text else None)
    kind = session or ("valid" if driver_in_storage else None)
    if kind:
        # Кладётся один раз (маркер e2e-seeded в sessionStorage): после «Выйти» + перезагрузки сценарий не
        # должен «входить» за водителя заново.
        page.add_init_script(
            "if (!sessionStorage.getItem('e2e-seeded')) { "
            f"localStorage.setItem('{SESSION_KEY}', JSON.stringify({json.dumps(seeded_session(kind))})); "
            "sessionStorage.setItem('e2e-seeded', '1'); }"
        )
    install_routes(page, api)
    return ctx, page, errors


def shot(page, name):
    d = os.environ.get("SHOTS_DIR")
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(d) / f"{name}.png"), full_page=True)


def primary(page):
    return page.locator(".action-bar .btn-primary")




def summary():
    """Итог прогона; возвращает код выхода (0 — всё прошло)."""
    print(f"\n{passed} успешно, {failed} с ошибкой")
    return 1 if failed else 0
