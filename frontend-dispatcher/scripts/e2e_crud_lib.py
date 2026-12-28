"""
Общий «стенд» браузерных проверок диспетчерского интерфейса: сборка приложения (esbuild), подмена backend в
памяти на уровне сети (Playwright route) с НАСТОЯЩИМИ правилами сервера (вход, права, возврат заказа в очередь,
причины недоставки, отчёты), помощники. Сценарии лежат в двух файлах — e2e-crud.py (заказы, машины, водители,
маршруты, вход) и e2e-reports.py (раздел «Отчёты»); оба импортируют этот модуль. Разделение нужно, чтобы один
прогон укладывался в лимит времени одной команды (300 с) и сценарии отчётов можно было гонять отдельно.

Переменные: ESBUILD — путь к esbuild (по умолчанию node_modules/.bin/esbuild), SHOTS_DIR — папка для скриншотов.
"""
import json
import uuid
from dataclasses import replace
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
# Правила возврата в очередь и список причин недоставки берём из настоящего backend, а не
# переписываем: тест проверяет согласие интерфейса с серверной логикой (чистые модули, без
# fastapi/Postgres — но и без SQL тоже).
sys.path.insert(0, str(ROOT.parent / "backend-stack" / "backend"))
from app.services.crud import order_requeue_blocker  # noqa: E402
from app.services.positions import present_position  # noqa: E402
from app.services.reports import build_route_report, summarize_for_list  # noqa: E402
from app.services.stops import FAIL_REASONS  # noqa: E402
# Вход и права — тоже НАСТОЯЩИЕ: токены выдаёт и проверяет app/services/auth.py, а кто какой
# эндпоинт может вызывать, решает та же таблица EXPECTED, что проверяет tests/test_auth_policy.py.
# Подмена backend не придумывает свои правила доступа — иначе тест проверял бы согласие
# интерфейса с выдуманным сервером.
from app.services.auth import (  # noqa: E402
    BOOTSTRAP_LOGIN, PASSWORD_MESSAGES, SESSION_MESSAGES, LoginThrottle, TokenError, access_code_lookup_hash,
    account_change_problem, bearer_token_from_header, check_dispatcher_password, generate_access_code, hash_password,
    issue_token, load_auth_config, normalize_full_name, normalize_login, password_problem, session_problem,
    token_expiry, verify_password, verify_token,
)
from app.services.audit import clean_detail  # noqa: E402
sys.path.insert(0, str(ROOT.parent / "backend-stack" / "backend" / "tests"))
from test_auth_policy import EXPECTED as POLICY  # noqa: E402

AUTH_CFG = load_auth_config({"AUTH_SECRET": "e2e-" + "s3cret-" * 8, "DISPATCHER_PASSWORD": "e2e-dispatcher-pass"})
BOOTSTRAP_PASSWORD = "e2e-dispatcher-pass"       # DISPATCHER_PASSWORD из .env: только для первого администратора
# Две учётные записи есть всегда: обычный диспетчер dima (под ним работают все прежние сценарии) и администратор boss.
DISPATCHER_ID = "bbbbbbbb-0000-4000-8000-000000000002"
ADMIN_ID = "aaaaaaaa-0000-4000-8000-000000000001"
PASSWORD = "dima-e2e-pass-1"                     # пароль диспетчера dima
ADMIN_PASSWORD = "boss-e2e-pass-1"
TOKEN_KEY = "logist-dispatcher-token"
CODE_RE = r"^[0-9A-HJKMNP-TV-Z]{5}-[0-9A-HJKMNP-TV-Z]{5}$"

ESBUILD = os.environ.get("ESBUILD", str(ROOT / "node_modules/.bin/esbuild"))


def make_context(browser, token=True, expired=False, user_id=DISPATCHER_ID):
    """
    Контекст браузера диспетчера. По умолчанию уже ВОШЕДШИЙ (токен в sessionStorage) — так без
    изменений работают все прежние сценарии. Токен кладётся один раз (маркер e2e-seeded), чтобы
    после «Выйти» + перезагрузки скрипт не «входил» снова за пользователя.
    """
    c = browser.new_context(timezone_id="Asia/Tashkent", locale="ru-RU", viewport={"width": 1500, "height": 1100},
                            permissions=["clipboard-read", "clipboard-write"])
    if token:
        t = issue_token(AUTH_CFG, "dispatcher", user_id=user_id, now=time.time() - (13 * 3600 if expired else 0))
        c.add_init_script(
            f"if (!sessionStorage.getItem('e2e-seeded')) {{ sessionStorage.setItem('{TOKEN_KEY}', '{t}'); "
            f"sessionStorage.setItem('e2e-seeded', '1'); }}"
        )
    return c
# https, а не http: navigator.clipboard доступен только в безопасном контексте — как и в настоящей
# диспетчерской (localhost или file://).
API = "https://api.test"
# Адрес приложения водителя, по которому диспетчер отправляет ссылку входа (VITE_DRIVER_APP_URL).
DRIVER_APP = "https://driver.example.test"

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
out = Path(tempfile.mkdtemp(prefix="logist-e2e-"))
subprocess.run(
    [ESBUILD, "src/main.jsx", "--bundle", f"--outfile={out}/app.js", "--loader:.js=jsx",
     f'--define:import.meta.env.VITE_API_URL="{API}"',
     f'--define:import.meta.env.VITE_DRIVER_APP_URL="{DRIVER_APP}"', '--define:process.env.NODE_ENV="development"',
     "--format=iife", "--log-level=warning"],
    cwd=ROOT, check=True,
)
HTML = ('<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<link rel="stylesheet" href="/app.css"></head><body><div id="root"></div>'
        '<script src="/app.js"></script></body></html>')

# ------------------------------------------------- «backend» в памяти
def order(i, status="new", w=1000):
    return {
        "id": i, "status": status, "pickup_address": f"Склад {i}", "delivery_address": f"Клиент {i}",
        "weight_kg": w, "volume_m3": 5, "client_name": "ООО Ромашка", "client_phone": None,
        "length_cm": 120, "width_cm": 80, "height_cm": 100, "cargo_value": None,
        "is_fragile": False, "is_stackable": True,
        "pickup_window_start": "2026-09-25T03:00:00+00:00", "pickup_window_end": "2026-09-25T07:00:00+00:00",
        "delivery_window_start": "2026-09-25T05:00:00+00:00", "delivery_window_end": "2026-09-25T12:00:00+00:00",
    }


def vehicle(i, plate, status="available"):
    return {"id": i, "plate_number": plate, "model": "MAN TGX", "body_length_cm": 1360, "body_width_cm": 245,
            "body_height_cm": 270, "max_weight_kg": 20000, "fuel_tank_liters": 400,
            "fuel_consumption_l_100km": 30, "current_fuel_liters": 300, "status": status}


def route(i, vehicle_id, driver_id, order_ids, status="planned"):
    """order_ids: один id (строка) или список — по паре pickup/delivery на каждый."""
    if isinstance(order_ids, str):
        order_ids = [order_ids]
    stop = lambda kind, oid, hh: {"stop_type": kind, "order_id": oid, "planned_arrival": f"2026-09-25T{hh:02d}:00:00+00:00"}  # noqa: E731
    stops = [stop("depot", None, 3)]
    hh = 4
    for oid in order_ids:
        stops.append(stop("pickup", oid, hh)); hh += 1
        stops.append(stop("delivery", oid, hh)); hh += 1
    return {"route_id": i, "vehicle_id": vehicle_id, "driver_id": driver_id, "status": status,
            "total_distance_km": 120.5, "total_duration_min": 180, "packing_utilization_pct": None,
            "packing_layout": [], "stops": stops}


def driver(i, name, lic):
    return {"id": i, "full_name": name, "phone": None, "license_number": lic, "license_expiry": None, "status": "available"}


# ------------------------------------------------- отчёты по рейсам (раздел «Отчёты»)
# Данные для отчётов собирает НАСТОЯЩИЙ сервис backend (app/services/reports.py): подмена не придумывает свои
# вердикты «в окне / после окна» и нарушения РТО — иначе тест проверял бы согласие интерфейса с выдуманным ответом.
# Нормативы — те же, что в rto_rulesets по умолчанию (4.5 ч / 45 мин / 9 ч / 11 ч).
REPORT_RULESET = {"max_continuous_driving_min": 270, "min_short_break_min": 45, "max_daily_driving_min": 540, "min_daily_rest_min": 660}
# «Сейчас» у подмены зафиксировано, чтобы «просрочено» и «идёт сейчас» не зависели от часов, на которых запустили тест.
REPORT_NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)


def _rt(h, m=0):
    return datetime(2026, 1, 5, h, m, tzinfo=timezone.utc)


def _rstop(seq, kind, order=None, planned=None, marked=None, w=(None, None), reason=None, address=None):
    return {"sequence_no": seq, "stop_type": kind, "order_id": order, "address": address, "planned_arrival": planned,
            "actual_departure": marked, "failure_reason": reason, "window_start": w[0], "window_end": w[1]}


def build_report_fixtures():
    """{id: {meta, stops, events}} — три рейса на любой случай: с нарушением РТО, идущий с просрочкой, без событий РТО."""
    return {
        "r-done": {
            "meta": {"route_id": "r-done", "status": "completed", "plate_number": "01 A 123 BC", "driver_name": "Азиз Каримов",
                     "total_duration_min": 360, "total_distance_km": 210.0},
            "stops": [
                _rstop(0, "depot", planned=_rt(8)),
                _rstop(1, "pickup", "o1", _rt(9), _rt(9, 25), (_rt(8), _rt(10)), address="Склад 1"),
                _rstop(2, "delivery", "o1", _rt(12), _rt(13, 30), (_rt(11), _rt(13)), address="Клиент 1"),
                _rstop(3, "pickup", "o2", _rt(10), _rt(10, 5), (_rt(9), _rt(11)), "client_unavailable", "Склад 2"),
                _rstop(4, "delivery", "o2", _rt(11, 30), _rt(10, 5), (_rt(11), _rt(14)), "pickup_failed", "Клиент 2"),
                _rstop(5, "depot", planned=_rt(14)),
            ],
            "events": [{"event_type": "drive_start", "event_time": _rt(8, 5)}, {"event_type": "drive_pause", "event_time": _rt(13, 30)}],
        },
        "r-active": {
            "meta": {"route_id": "r-active", "status": "active", "plate_number": "10 B 777 KL", "driver_name": "Бахтиёр Юсупов",
                     "total_duration_min": 240, "total_distance_km": 90.0},
            "stops": [
                _rstop(0, "depot", planned=_rt(8)),
                _rstop(1, "pickup", "o3", _rt(9), None, (_rt(8), _rt(9, 30)), address="Склад 3"),
                _rstop(2, "delivery", "o3", _rt(14), None, (_rt(10), _rt(23)), address="Клиент 3"),
            ],
            "events": [{"event_type": "drive_start", "event_time": _rt(8)}],
        },
        "r-nodata": {
            "meta": {"route_id": "r-nodata", "status": "completed", "plate_number": "20 C 555 MN", "driver_name": "Илья Петров",
                     "total_duration_min": 120, "total_distance_km": 40.0},
            "stops": [
                _rstop(0, "depot", planned=_rt(8)),
                _rstop(1, "pickup", "o4", _rt(9), _rt(9, 10), (_rt(8), _rt(10)), address="Склад 4"),
            ],
            "events": [],
        },
    }


def _iso_now():
    return datetime.now(timezone.utc).isoformat()


def _jsonable(x):
    if isinstance(x, datetime):
        return x.isoformat()
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    return x


class FakeApi:
    def __init__(self, failed=None):
        self.orders = [order("o1"), order("o2"), order("o-blocked"), order("o-planned", "planned"),
                       order("o-p2", "planned"), order("o-vanish")]
        self.requeue_fails = False
        # --- вход и права (см. authorize / handle_login)
        self.network_down = False
        self.force_401 = False
        self.unknown_endpoints = []   # вызовы, которых нет в таблице политики — ошибка фронтенда
        self.unauthorized = []        # отклонённые запросы (без токена/просроченный/подделанный)
        self.authorized_calls = []    # принятые запросы с настоящим токеном
        self.throttle = LoginThrottle(max_failures=5, window_s=900)
        self.code_hashes = {}         # driver_id -> ключевой хеш выданного кода
        # --- учётные записи (зеркало таблицы users): хеши и проверки — НАСТОЯЩИЕ (app/services/auth.py)
        self.users = [
            {"id": ADMIN_ID, "login": "boss", "full_name": "Главный Админ", "role": "admin", "is_active": True,
             "password_hash": hash_password(ADMIN_PASSWORD), "sessions_valid_after": None, "created_at": _iso_now()},
            {"id": DISPATCHER_ID, "login": "dima", "full_name": "Дмитрий Диспетчер", "role": "dispatcher", "is_active": True,
             "password_hash": hash_password(PASSWORD), "sessions_valid_after": None, "created_at": _iso_now()},
        ]
        self.audit = []               # журнал действий (как GET /audit: новые сверху при выдаче)
        self.current = None           # кто делает текущий запрос (Principal после проверки токена)
        self.pw_throttle = LoginThrottle(max_failures=5, window_s=900)
        self.hold_accounts = 0        # столько ближайших ответов GET /dispatchers «повиснут» (release_held)
        # failed: {id: код причины} — недоставленные заказы, уже лежащие в списке.
        for oid, reason in (failed or {}).items():
            self.orders.append({**order(oid, "failed"), "failure_reason": reason})
        # Два уже построенных маршрута: обычный и «начатый» (отмена → 409).
        self.routes = [route("r-old", "v1", "d1", "o-planned"), route("r-locked", "v2", "d-used", "o-p2")]
        self.vehicles = [vehicle("v1", "01 A 111 AA"), vehicle("v2", "01 B 222 BB"),
                         vehicle("v-used", "01 C 333 CC")]
        self.drivers = [driver("d1", "Азиз Каримов", "AB111"), driver("d2", "Бахтиёр Юсупов", "AB222"),
                        driver("d-used", "Илья Петров", "AB333")]
        self.log = []  # (method, path, body)
        # --- отчёты
        self.report_data = build_report_fixtures()
        self.reports_fail = 0       # столько ближайших запросов к /reports отвечают 500
        self.hold_reports = set()   # id рейсов, чей ОТЧЁТ «повиснет»: посчитан сразу, отдан позже (release_held)
        self.held = []
        # --- позиции водителей («На рейсе»): строки собирает НАСТОЯЩАЯ present_position backend, возраст — от «сейчас» запроса
        self.position_fixture = [
            {"route_id": "p-live", "driver_id": "d-live", "driver_name": "Азиз Каримов", "plate_number": "01 A 123 BC",
             "pos": {"age_s": 45, "lat": 41.311081, "lon": 69.240562, "accuracy_m": 12.4, "speed_mps": 20.0, "heading_deg": 90.0}},
            {"route_id": "p-stale", "driver_id": "d-stale", "driver_name": "Бахтиёр Юсупов", "plate_number": "10 B 777 KL",
             "pos": {"age_s": 600, "lat": 40.1, "lon": 68.9, "accuracy_m": None, "speed_mps": None, "heading_deg": None}},
            {"route_id": "p-lost", "driver_id": "d-lost", "driver_name": "Илья Петров", "plate_number": "20 C 555 MN",
             "pos": {"age_s": 7300, "lat": 39.5, "lon": 67.1, "accuracy_m": 30.0, "speed_mps": 0.0, "heading_deg": 10.0}},
            {"route_id": "p-none", "driver_id": "d-none", "driver_name": "Новый Водитель", "plate_number": "30 D 000 OP", "pos": None},
        ]
        self.position_gets = 0         # сколько раз спрашивали /positions
        self.positions_fail = 0        # столько ближайших запросов /positions отвечают 500
        self.hold_positions = 0        # столько ближайших ответов /positions «повиснут» (release_held)
        self.hold_list_status = set()  # значения status, чей СПИСОК «повиснет» (как hold_reports для отчёта)
        self.report_queries = []    # значения status у запросов списка отчётов (в self.log параметры запроса не хранятся)

    def handle_positions(self, method):
        self.position_gets += 1
        if self.positions_fail > 0:
            self.positions_fail -= 1
            return 500, {"detail": "Internal Server Error"}
        if method != "GET":
            return 405, {}
        now_ = datetime.now(timezone.utc)
        rows = []
        for f in self.position_fixture:
            p = f["pos"]
            row = None if p is None else {"lat": p["lat"], "lon": p["lon"], "accuracy_m": p["accuracy_m"], "speed_mps": p["speed_mps"],
                                          "heading_deg": p["heading_deg"], "recorded_at": now_ - timedelta(seconds=p["age_s"])}
            rows.append({"route_id": f["route_id"], "driver_id": f["driver_id"], "driver_name": f["driver_name"],
                         "plate_number": f["plate_number"], "position": present_position(row, now_)})
        return 200, _jsonable(rows)

    def handle_reports(self, method, ident, query):
        if self.reports_fail > 0:
            self.reports_fail -= 1
            return 500, {"detail": "Internal Server Error"}
        if method != "GET":
            return 405, {}
        if ident == "routes":
            want = (query.get("status") or ["all"])[0]
            self.report_queries.append(want)
            rows = [summarize_for_list(d["meta"], d["stops"], REPORT_NOW) for d in self.report_data.values()
                    if want == "all" or d["meta"]["status"] == want]
            return 200, _jsonable(rows)
        rid = ident[len("routes/"):] if ident.startswith("routes/") else None
        d = self.report_data.get(rid)
        if d is None:
            return 404, {"detail": "Маршрут не найден"}
        events = d["events"]
        fetch = lambda since, until: [e for e in events if since <= e["event_time"] <= until]  # noqa: E731
        return 200, _jsonable(build_route_report(d["meta"], d["stops"], events, fetch, REPORT_RULESET, REPORT_NOW))

    def handle_routes(self, method, ident, query, body):
        if method == "GET":
            requested = query.get("status", ["planned"])[0]
            return 200, [r for r in self.routes if r["status"] == requested]
        if method == "POST" and ident == "plan":
            pair = body["vehicle_driver_pairs"][0]
            replace_id = body.get("replace_route_id")
            old_route = None
            # Зеркалит app/routers/optimization.py::plan_routes: сначала ВСЕ
            # проверки, и только потом изменения — так же, как реальная
            # транзакция откатывается целиком при любом отказе.
            if replace_id:
                if len(body["vehicle_driver_pairs"]) != 1:
                    return 400, {"detail": "replace_route_id работает только для одной пары"}
                old_route = next((r for r in self.routes if r["route_id"] == replace_id), None)
                if old_route is None:
                    return 404, {"detail": "Маршрут для перестроения не найден"}
                if old_route["status"] not in ("draft", "planned") or replace_id == "r-locked":
                    return 409, {"detail": "Маршрут уже начат или завершён — отменить его нельзя"}
                if (old_route["vehicle_id"], old_route["driver_id"]) != (pair["vehicle_id"], pair["driver_id"]):
                    return 422, {"detail": "Перестроение меняет только состав заказов"}
            own = {st["order_id"] for st in old_route["stops"] if st["order_id"]} if old_route else set()
            # "o-vanish" симулирует заказ, который кто-то другой успел забрать —
            # backend в реальности ответил бы тем же 404.
            if "o-vanish" in body["order_ids"]:
                return 404, {"detail": "Заказы не найдены или уже не в статусе 'new'"}
            for oid in body["order_ids"]:
                o = next((x for x in self.orders if x["id"] == oid), None)
                if o is None or (o["status"] != "new" and oid not in own):
                    return 404, {"detail": "Заказы не найдены или уже не в статусе 'new'"}
            # Все проверки пройдены — теперь изменения (одной «транзакцией»).
            if old_route is not None:
                for oid in own:
                    o = next((x for x in self.orders if x["id"] == oid), None)
                    if o and o["status"] == "planned":
                        o["status"] = "new"
                self.routes.remove(old_route)
            new = route(f"r-new-{len(self.log)}", pair["vehicle_id"], pair["driver_id"], body["order_ids"])
            for o in self.orders:
                if o["id"] in body["order_ids"]:
                    o["status"] = "planned"
            self.routes.insert(0, new)
            return 200, {"routes": [new], "dropped_order_ids": [], "rto_warnings": [], "fuel_stops_inserted": [],
                         "packing_warnings": [], "weather_warnings": []}
        item = next((r for r in self.routes if r["route_id"] == ident), None)
        if item is None:
            return 404, {"detail": "Маршрут не найден"}
        if method == "DELETE":
            if ident == "r-locked":
                return 409, {"detail": "Маршрут уже начат"}
            released = []
            for st in item["stops"]:
                o = next((o for o in self.orders if o["id"] == st["order_id"]), None)
                if o and o["status"] == "planned" and o["id"] not in released:
                    o["status"] = "new"
                    released.append(o["id"])
            self.routes.remove(item)
            return 200, {"route_id": ident, "released_order_ids": released}
        return 405, {}

    # ------------------------------------------------------------ учётные записи (зеркало routers/auth.py и routers/dispatchers.py)
    def _audit(self, actor_id, action, target_type=None, target_id=None, detail=None):
        raw = clean_detail(detail)
        self.audit.append({"id": len(self.audit) + 1, "at": _iso_now(), "action": action, "target_type": target_type,
                           "target_id": None if target_id is None else str(target_id),
                           "detail": json.loads(raw) if raw else None, "actor_id": actor_id})

    def _user(self, uid):
        return next((u for u in self.users if u["id"] == str(uid)), None)

    def _account_out(self, u):
        return {"id": u["id"], "login": u["login"], "full_name": u["full_name"], "is_admin": u["role"] == "admin",
                "is_active": u["is_active"], "created_at": u["created_at"]}

    def _bootstrap(self, password, now):
        """Первый администратор: только пока нет ни одного включённого (routers/auth.py::_bootstrap_admin)."""
        if any(u["role"] == "admin" and u["is_active"] for u in self.users):
            return None
        valid_after = datetime.fromtimestamp(now, tz=timezone.utc)
        row = next((u for u in self.users if u["login"] == BOOTSTRAP_LOGIN), None)
        if row is None:
            row = {"id": str(uuid.uuid4()), "login": BOOTSTRAP_LOGIN, "full_name": "Администратор", "created_at": _iso_now()}
            self.users.append(row)
        row.update(role="admin", is_active=True, password_hash=hash_password(password), sessions_valid_after=valid_after)
        return row

    def handle_login(self, body):
        """Зеркалит app/routers/auth.py::dispatcher_login — на НАСТОЯЩИХ проверке пароля, токене и ограничителе."""
        wait = self.throttle.retry_after("ip")
        if wait:
            return 429, {"detail": {"code": "too_many_attempts", "message": "Слишком много попыток входа", "retry_after_s": wait}}
        login = normalize_login(body.get("login"))
        password = body.get("password", "")
        now = time.time()
        row = next((u for u in self.users if u["login"] == login and u["role"] in ("admin", "dispatcher")), None) if login else None
        ok = verify_password(row["password_hash"] if row else None, password)
        if not ok and login == BOOTSTRAP_LOGIN and check_dispatcher_password(AUTH_CFG, password):
            row = self._bootstrap(password, now)
            ok = row is not None
        if not ok:
            self.throttle.record_failure("ip")
            return 401, {"detail": {"code": "invalid_credentials", "message": "Неверный логин или пароль"}}
        if not row["is_active"]:
            return 401, {"detail": {"code": "account_disabled", "message": SESSION_MESSAGES["account_disabled"]}}
        self._audit(row["id"], "login")
        self.throttle.record_success("ip")
        return 200, self._login_response(row, now)

    def _login_response(self, row, now):
        return {"token": issue_token(AUTH_CFG, "dispatcher", user_id=row["id"], now=now), "role": "dispatcher",
                "expires_at": datetime.fromtimestamp(token_expiry(AUTH_CFG, "dispatcher", now=now), tz=timezone.utc).isoformat(),
                "driver_id": None, "login": row["login"], "full_name": row["full_name"], "is_admin": row["role"] == "admin"}

    def handle_me(self):
        u = self._user(self.current.user_id)
        return 200, {"user_id": u["id"], "login": u["login"], "full_name": u["full_name"], "is_admin": u["role"] == "admin"}

    def handle_change_password(self, body):
        key = f"pw:{self.current.user_id}"
        wait = self.pw_throttle.retry_after(key)
        if wait:
            return 429, {"detail": {"code": "too_many_attempts", "message": "Слишком много попыток входа", "retry_after_s": wait}}
        u = self._user(self.current.user_id)
        if not verify_password(u["password_hash"], body.get("current_password", "")):
            self.pw_throttle.record_failure(key)
            return 403, {"detail": {"code": "wrong_current_password", "message": "Прежний пароль неверен"}}
        new = body.get("new_password", "")
        problem = password_problem(new, u["login"])
        if problem is None and new == body.get("current_password", ""):
            problem = "unchanged"
        if problem:
            return 422, {"detail": {"code": "weak_password", "reason": problem, "message": PASSWORD_MESSAGES.get(problem, "unchanged")}}
        now = time.time()
        u["password_hash"] = hash_password(new)
        u["sessions_valid_after"] = datetime.fromtimestamp(now, tz=timezone.utc)
        self._audit(u["id"], "password_changed", "user", u["id"])
        self.pw_throttle.record_success(key)
        return 200, self._login_response(u, now)

    def handle_accounts(self, method, ident, body):
        actor = self.current.user_id
        if method == "GET" and not ident:
            return 200, [self._account_out(u) for u in sorted(self.users, key=lambda u: (not u["is_active"], u["login"]))
                         if u["role"] in ("admin", "dispatcher")]
        if method == "POST" and not ident:
            login = normalize_login(body.get("login"))
            if login is None:
                return 422, {"detail": {"code": "invalid_login", "message": "login"}}
            name = normalize_full_name(body.get("full_name"))
            if name is None:
                return 422, {"detail": {"code": "invalid_name", "message": "name"}}
            problem = password_problem(body.get("password"), login)
            if problem:
                return 422, {"detail": {"code": "weak_password", "reason": problem, "message": PASSWORD_MESSAGES[problem]}}
            if any(u["login"] == login for u in self.users):
                return 409, {"detail": {"code": "login_taken", "message": "Такой логин уже занят"}}
            u = {"id": str(uuid.uuid4()), "login": login, "full_name": name, "role": "admin" if body.get("is_admin") else "dispatcher",
                 "is_active": True, "password_hash": hash_password(body["password"]), "sessions_valid_after": None, "created_at": _iso_now()}
            self.users.append(u)
            self._audit(actor, "account_created", "user", u["id"], {"login": login, "is_admin": bool(body.get("is_admin"))})
            return 200, self._account_out(u)
        target = self._user(ident.split("/")[0])
        if target is None or target["role"] not in ("admin", "dispatcher"):
            return 404, {"detail": {"code": "not_found", "message": "Учётная запись не найдена"}}
        if method == "POST" and ident.endswith("/password"):
            problem = password_problem(body.get("new_password"), target["login"])
            if problem:
                return 422, {"detail": {"code": "weak_password", "reason": problem, "message": PASSWORD_MESSAGES[problem]}}
            target["password_hash"] = hash_password(body["new_password"])
            target["sessions_valid_after"] = datetime.fromtimestamp(time.time(), tz=timezone.utc)
            self._audit(actor, "password_reset", "user", target["id"], {"login": target["login"]})
            return 204, None
        if method == "PATCH":
            changes = {k: v for k, v in body.items() if v is not None}
            if "full_name" in changes:
                changes["full_name"] = normalize_full_name(changes["full_name"])
                if changes["full_name"] is None:
                    return 422, {"detail": {"code": "invalid_name", "message": "name"}}
            if not changes:
                return 422, {"detail": {"code": "nothing_to_change", "message": "x"}}
            others = sum(1 for u in self.users if u["role"] == "admin" and u["is_active"] and u["id"] != target["id"])
            problem = account_change_problem(target, changes, actor, others)
            if problem:
                return 409, {"detail": {"code": problem, "message": problem}}
            if changes.get("is_active") is False and target["is_active"]:
                target["sessions_valid_after"] = datetime.fromtimestamp(time.time(), tz=timezone.utc)
            if "full_name" in changes:
                target["full_name"] = changes["full_name"]
            if "is_active" in changes:
                target["is_active"] = changes["is_active"]
            if "is_admin" in changes:
                target["role"] = "admin" if changes["is_admin"] else "dispatcher"
            self._audit(actor, "account_updated", "user", target["id"], {"login": target["login"], **changes})
            return 200, self._account_out(target)
        return 405, {}

    def handle_audit(self, query):
        limit = int((query.get("limit") or ["100"])[0])
        rows = []
        for e in sorted(self.audit, key=lambda e: -e["id"])[:limit]:
            actor = self._user(e["actor_id"]) if e["actor_id"] else None
            rows.append({**{k: v for k, v in e.items() if k != "actor_id"},
                         "actor_login": actor["login"] if actor else None, "actor_name": actor["full_name"] if actor else None})
        return 200, rows

    def handle_access_code(self, method, driver_id):
        """Зеркалит выдачу/отзыв кода в app/routers/drivers.py; код — настоящий (generate_access_code)."""
        item = next((x for x in self.drivers if x["id"] == driver_id), None)
        if item is None:
            return 404, {"detail": "Водитель не найден"}
        if method == "DELETE":
            self.code_hashes.pop(driver_id, None)
            item["access_code_issued_at"] = None
            return 204, None
        code = generate_access_code()
        self.code_hashes[driver_id] = access_code_lookup_hash(AUTH_CFG, code)
        issued = datetime.now(timezone.utc).isoformat()
        item["access_code_issued_at"] = issued
        return 200, {"driver_id": driver_id, "code": code, "issued_at": issued}

    def mark_failed(self, oid, reason):
        """Водитель отметил «не удалось доставить» — диспетчер об этом не знает, пока не обновит список."""
        o = next(x for x in self.orders if x["id"] == oid)
        o["status"], o["failure_reason"] = "failed", reason

    def handle_requeue(self, oid):
        """Зеркалит app/routers/orders.py::requeue_order — правило берётся из настоящего backend."""
        if self.requeue_fails:
            return 500, {"detail": "boom"}
        item = next((x for x in self.orders if x["id"] == oid), None)
        if item is None:
            return 404, {"detail": "Заказ не найден"}
        blocker = order_requeue_blocker(item["status"])
        if blocker:
            return 409, {"detail": blocker}
        item["status"], item["failure_reason"] = "new", None
        return 200, item

    def handle_rto(self, method, ident, body):
        if method == "POST" and ident == "events":
            # Зеркалит app/routers/rto.py::log_rto_event на реальном backend:
            # 'drive_start' с route_id переводит 'draft'/'planned' → 'active'
            # и заодно машину/водителя маршрута из 'available' в 'on_route'
            # (только если они сейчас 'available' — не перебивает 'maintenance'),
            # тихо и один раз (несуществующий/уже активный маршрут не ошибка).
            # Проверки ДО записи, как на реальном backend (app/routers/rto.py):
            # несуществующий водитель/маршрут — 404, чужой маршрут — 409.
            if not any(d["id"] == body.get("driver_id") for d in self.drivers):
                return 404, {"detail": "Водитель не найден"}
            if body.get("route_id"):
                target = next((r for r in self.routes if r["route_id"] == body["route_id"]), None)
                if target is None:
                    return 404, {"detail": "Маршрут не найден"}
                if target["driver_id"] != body["driver_id"]:
                    return 409, {"detail": "Маршрут назначен другому водителю"}
            if body.get("event_type") == "drive_start" and body.get("route_id"):
                for r in self.routes:
                    if r["route_id"] == body["route_id"] and r["status"] in ("draft", "planned"):
                        r["status"] = "active"
                        for v in self.vehicles:
                            if v["id"] == r["vehicle_id"] and v["status"] == "available":
                                v["status"] = "on_route"
                        for d in self.drivers:
                            if d["id"] == r["driver_id"] and d["status"] == "available":
                                d["status"] = "on_route"
            return 200, {"id": "evt-1", "driver_id": body.get("driver_id"),
                        "event_type": body.get("event_type"), "event_time": "2026-09-25T04:00:00+00:00"}
        return 405, {}

    def handle(self, method, path, body):
        parts = urlsplit(path)
        query = parse_qs(parts.query)
        path = parts.path
        self.log.append((method, path, body))
        kind, _, ident = path.strip("/").partition("/")
        if kind == "auth" and ident == "me":
            return self.handle_me()
        if kind == "auth" and ident == "change-password":
            return self.handle_change_password(body)
        if kind == "dispatchers":
            return self.handle_accounts(method, ident, body)
        if kind == "audit":
            return self.handle_audit(query)
        if kind == "positions":
            return self.handle_positions(method)
        if kind == "reports":
            return self.handle_reports(method, ident, query)
        if kind == "routes":
            return self.handle_routes(method, ident, query, body)
        if kind == "rto":
            return self.handle_rto(method, ident, body)
        if kind == "drivers" and ident.endswith("/access-code") and method in ("POST", "DELETE"):
            return self.handle_access_code(method, ident[:-len("/access-code")])
        if kind == "orders" and method == "POST" and ident.endswith("/requeue"):
            return self.handle_requeue(ident[:-len("/requeue")])
        coll = {"orders": self.orders, "vehicles": self.vehicles, "drivers": self.drivers}[kind]
        if method == "GET":
            return 200, coll
        if method == "POST":
            new = {**body, "id": f"new-{len(coll)}", "status": "new" if kind == "orders" else "available"}
            if kind == "orders":
                new["pickup_address"], new["delivery_address"] = body["pickup_address_text"], body["delivery_address_text"]
            coll.insert(0, new)
            return 200, new
        item = next((x for x in coll if x["id"] == ident), None)
        if item is None:
            return 404, {"detail": "не найдено"}
        if method == "PATCH":
            if kind == "orders" and item["status"] != "new":
                return 409, {"detail": "Заказ уже вошёл в маршрут"}
            if kind == "vehicles" and item["status"] == "on_route":
                return 409, {"detail": "Машина в рейсе"}
            if kind == "vehicles" and "plate_number" in body and any(
                    v["plate_number"] == body["plate_number"] and v["id"] != ident for v in coll):
                return 409, {"detail": "Машина с таким госномером уже есть"}
            for k, v in body.items():
                if k == "pickup_address_text":
                    item["pickup_address"] = v
                elif k == "delivery_address_text":
                    item["delivery_address"] = v
                else:
                    item[k] = v
            return 200, item
        if method == "DELETE":
            if kind == "orders" and (item["status"] != "new" or ident == "o-blocked"):
                return 409, {"detail": "Заказ входит в маршрут"}
            if ident == "v-used" or ident == "d-used":
                return 409, {"detail": "есть история маршрутов"}
            coll.remove(item)
            return 204, None
        return 405, {}


def _policy_regex(template):
    return re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", template) + "$")


_POLICY_RULES = sorted(
    ((m, _policy_regex(p), lvl) for (m, p), lvl in POLICY.items()),
    key=lambda rule: rule[1].pattern.count("[^/]+"),  # точные пути раньше шаблонных
)


def access_level(method, path):
    for m, rx, lvl in _POLICY_RULES:
        if m == method and rx.match(path):
            return lvl
    return None


def authorize(api, method, path, headers):
    """Что сделал бы настоящий backend с этим запросом до обработчика: None — пропустить, иначе (статус, тело)."""
    level = access_level(method, path)
    if level is None:
        api.unknown_endpoints.append((method, path))  # фронтенд зовёт то, чего в политике нет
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
    if principal.role == "dispatcher":
        # как app/auth_deps.py::_confirm_dispatcher: запись есть, включена, токен не старше последней смены пароля
        row = next((u for u in api.users if u["id"] == principal.user_id), None)
        problem = session_problem(row, principal.issued_at)
        if problem:
            api.unauthorized.append((method, path, problem))
            return 401, {"detail": {"code": problem, "message": SESSION_MESSAGES[problem]}}
        principal = replace(principal, is_admin=row["role"] == "admin")
    if level in ("dispatcher", "admin") and principal.role != "dispatcher":
        return 403, {"detail": {"code": "forbidden", "message": "Доступно только диспетчеру"}}
    if level == "admin" and not principal.is_admin:
        return 403, {"detail": {"code": "forbidden_admin", "message": "Нужны права администратора"}}
    api.current = principal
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
        if api.network_down:
            return r.abort("failed")
        body = json.loads(req.post_data) if req.post_data else None
        route_path = path.split("?")[0]
        denied = authorize(api, req.method, route_path, req.headers)
        if denied is not None:
            status, payload = denied
        elif route_path == "/auth/dispatcher-login" and req.method == "POST":
            status, payload = api.handle_login(body)
        else:
            status, payload = api.handle(req.method, path, body)
            held_id = route_path[len("/reports/routes/"):] if route_path.startswith("/reports/routes/") else None
            list_status = (parse_qs(urlsplit(path).query).get("status") or ["all"])[0] if route_path == "/reports/routes" else None
            if req.method == "GET" and route_path == "/dispatchers" and api.hold_accounts > 0:
                api.hold_accounts -= 1
                api.held.append((r, status, payload))  # список посчитан сейчас, придёт позже — как при медленной сети
                return None
            if req.method == "GET" and route_path == "/positions" and api.hold_positions > 0:
                api.hold_positions -= 1
                api.held.append((r, status, payload))
                return None
            if req.method == "GET" and (held_id in api.hold_reports or list_status in api.hold_list_status):
                api.held.append((r, status, payload))  # ответ посчитан сейчас, но придёт позже — как при медленной сети
                return None
        r.fulfill(status=status, content_type="application/json",
                  body="" if payload is None else json.dumps(payload))
    page.route(f"{API}/**", route)


def release_held(api, only=None):
    """Отдать «зависшие» ответы (api.hold_reports). only — id рейса (из последнего сегмента пути) или все."""
    keep, send = [], []
    for item in api.held:
        url = item[0].request.url
        (send if only is None or url.endswith("/" + only) or url.endswith("status=" + only) else keep).append(item)
    api.held = keep
    for r, status, payload in send:
        r.fulfill(status=status, content_type="application/json", body=json.dumps(payload))
    return len(send)


def calls(api, method, prefix=""):
    return [(p, b) for m, p, b in api.log if m == method and p.startswith(prefix)]




def summary():
    """Итог прогона; возвращает код выхода (0 — всё прошло)."""
    print(f"\n{passed} успешно, {failed} с ошибками")
    return 1 if failed else 0
