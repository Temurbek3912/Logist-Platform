"""
Браузерная проверка клиентского приложения (frontend-client/): отслеживание
посылки по коду и самостоятельное оформление заявки.

По тому же образцу, что и frontend-dispatcher/scripts/e2e-crud.py: esbuild
собирает приложение, Chromium (Playwright) кликает по настоящему собранному
коду, backend подменяется в памяти на уровне сети — повторяет контракт
реального backend (GET /orders/{id}/track, POST /orders), а не его SQL.
Пропорционально меньше диспетчерского теста — здесь всего два экрана.

Запуск (нужны node_modules с esbuild и `pip install playwright` +
`playwright install chromium`):
    python3 scripts/e2e-client.py
Переменные: ESBUILD — путь к esbuild (по умолчанию node_modules/.bin/esbuild).
"""
import json
import os
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
# Подмена backend использует НАСТОЯЩУЮ проверку полей и НАСТОЯЩИЙ ограничитель заявок (не переписанные
# заново правила): иначе «тест зелёный» говорил бы только о том, что подмена согласна сама с собой.
sys.path.insert(0, str(ROOT.parent / "backend-stack" / "backend"))
from app.services.order_intake import IntakeConfig, IntakeGuard, OrderProblem, prepare_new_order  # noqa: E402

ESBUILD = os.environ.get("ESBUILD", str(ROOT / "node_modules/.bin/esbuild"))
API = "http://api.test"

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
out = Path(tempfile.mkdtemp(prefix="logist-client-e2e-"))
subprocess.run(
    [ESBUILD, "src/main.jsx", "--bundle", f"--outfile={out}/app.js", "--loader:.js=jsx",
     f'--define:import.meta.env.VITE_API_URL="{API}"', '--define:process.env.NODE_ENV="development"',
     "--format=iife", "--log-level=warning"],
    cwd=ROOT, check=True,
)
subprocess.run([ESBUILD, "src/styles.css", f"--outfile={out}/app.css", "--log-level=warning"], cwd=ROOT, check=True)
HTML = ('<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<link rel="stylesheet" href="/app.css"></head><body><div id="root"></div>'
        '<script src="/app.js"></script></body></html>')


# ------------------------------------------------- «backend» в памяти
def order(oid, status, eta=None, **extra):
    base = {
        "id": oid, "status": status,
        "pickup_address": "Склад №1, Ташкент", "delivery_address": "ул. Афросиаб 12, Самарканд",
        "weight_kg": 120.5, "volume_m3": 0.8,
        "pickup_window_start": "2026-10-02T04:00:00+00:00", "pickup_window_end": "2026-10-02T08:00:00+00:00",
        "delivery_window_start": "2026-10-02T10:00:00+00:00", "delivery_window_end": "2026-10-03T06:00:00+00:00",
        "estimated_delivery": eta,
    }
    base.update(extra)
    return base


class FakeApi:
    def __init__(self):
        self.orders = {
            "o-new": order("o-new", "new"),
            "o-planned": order("o-planned", "planned", eta="2026-10-02T15:00:00+00:00"),
            "o-transit": order("o-transit", "in_transit", eta="2026-10-02T14:30:00+00:00"),
            "o-delivered": order("o-delivered", "delivered", eta=None),
            "o-cancelled": order("o-cancelled", "cancelled", eta=None),
            # Недоставленный заказ: публичный ответ backend — БЕЗ причины, и ETA у него не бывает.
            "o-failed": order("o-failed", "failed", eta=None),
        }
        self.log = []
        self._next_id = 1
        # Настоящий ограничитель с управляемыми часами и малыми лимитами, чтобы упереться в них за один прогон.
        self.clock = 1000.0
        self.guard = IntakeGuard(
            IntakeConfig(per_ip_10min=3, per_ip_day=30, global_hour=60, global_day=400,
                         attempts_per_ip_10min=30, max_inflight=2),
            clock=lambda: self.clock,
        )
        self.ip = "203.0.113.7"
        self.geocoder_down = False        # геокодер не отвечает → 503 geocoder_unavailable
        self.pydantic_list_error = False  # собственный 422 FastAPI со списком в detail
        self.network_down = False         # запрос вообще не доходит до сервера
        self.proxy_429 = False            # ответ обратного прокси: 429, тело — HTML, время ожидания только в заголовке

    @staticmethod
    def _rejection(rej):
        return rej.status, {"detail": {"code": rej.code, "message": rej.message, "retry_after_s": rej.retry_after_s}}

    def create_order(self, body):
        """Тот же порядок, что в routers/orders.py::create_order (его проверяет tests/test_order_intake.py)."""
        rej = self.guard.check_attempt(self.ip)
        if rej:
            return self._rejection(rej)
        if self.pydantic_list_error:
            return 422, {"detail": [{"type": "float_parsing", "loc": ["body", "weight_kg"], "msg": "bad", "input": "x"}]}
        data = dict(body)
        for k in ("pickup_window_start", "pickup_window_end", "delivery_window_start", "delivery_window_end"):
            data[k] = datetime.fromisoformat(data[k].replace("Z", "+00:00"))
        try:
            order_fields = prepare_new_order(data, datetime.now(timezone.utc), public=True)
        except OrderProblem as exc:
            return 422, {"detail": {"code": "invalid_order", "field": exc.field, "reason": exc.reason, "message": exc.message}}
        rej = self.guard.begin_geocoding(self.ip)
        if rej:
            return self._rejection(rej)
        try:
            if self.geocoder_down:
                return 503, {"detail": {"code": "geocoder_unavailable", "message": "down", "retry_after_s": 30}}
            for field in ("pickup_address_text", "delivery_address_text"):
                if "нет-такого" in order_fields[field].lower():
                    return 422, {"detail": {"code": "address_not_found", "field": field, "message": "Адрес не найден"}}
        finally:
            self.guard.end_geocoding()
        new_id = f"new-{self._next_id}"
        self._next_id += 1
        self.orders[new_id] = order(
            new_id, "new",
            pickup_address=order_fields["pickup_address_text"], delivery_address=order_fields["delivery_address_text"],
            weight_kg=order_fields["weight_kg"], volume_m3=order_fields["volume_m3"],
            pickup_window_start=body["pickup_window_start"], pickup_window_end=body["pickup_window_end"],
            delivery_window_start=body["delivery_window_start"], delivery_window_end=body["delivery_window_end"],
        )
        return 200, {"id": new_id}

    def handle(self, method, path, body):
        parts = urlsplit(path)
        p = parts.path
        self.log.append((method, p, body))
        if p == "/orders" and method == "POST":
            return self.create_order(body)
        if p.startswith("/orders/") and p.endswith("/track") and method == "GET":
            oid = p[len("/orders/"):-len("/track")]
            if oid not in self.orders:
                return 404, {"detail": "Заказ не найден"}
            return 200, self.orders[oid]
        return 405, {}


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
        if api.proxy_429:
            return r.fulfill(status=429, headers={"Retry-After": "120"}, content_type="text/html",
                             body="<html><body>Too Many Requests</body></html>")
        body = json.loads(req.post_data) if req.post_data else None
        status, payload = api.handle(req.method, path, body)
        r.fulfill(status=status, content_type="application/json", body=json.dumps(payload))
    page.route(f"{API}/**", route)


def calls(api, method, prefix=""):
    return [(p, b) for m, p, b in api.log if m == method and p.startswith(prefix)]


def fill_valid(page, pickup="ул. Тестовая 1", delivery="ул. Тестовая 2"):
    page.get_by_label("Адрес забора").fill(pickup)
    page.get_by_label("Адрес доставки").fill(delivery)
    page.get_by_label("Длина, см").fill("100")
    page.get_by_label("Ширина, см").fill("50")
    page.get_by_label("Высота, см").fill("40")
    page.get_by_label("Вес, кг").fill("25")


def submit_for_error(page, previous=""):
    """Нажимает «отправить» и ждёт НОВОЕ сообщение об ошибке (не оставшееся от прошлой попытки)."""
    page.locator(".submit-form button[type=submit]").click()
    page.wait_for_function(
        "prev => { const e = document.querySelector('.message.error'); return !!e && e.textContent !== prev; }", arg=previous)
    return page.locator(".message.error").inner_text()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    ctx = browser.new_context(timezone_id="Asia/Tashkent", locale="ru-RU", viewport={"width": 420, "height": 900})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "favicon" not in m.text else None)
    api = FakeApi()
    install_routes(page, api)
    page.goto(API + "/")
    page.wait_for_selector(".app-shell")

    # ---- Начальный экран: вкладка «Отследить» по умолчанию
    check("по умолчанию открыта вкладка «Отследить посылку»",
          "active" in (page.locator(".tab-btn", has_text="Отследить").get_attribute("class") or ""))
    check("заголовок приложения на месте", "Logist" in page.locator(".topbar-title").inner_text())

    # ---- Отслеживание: заказ не найден
    page.get_by_label("Код отслеживания").fill("нет-такого")
    page.get_by_role("button", name="Отследить").click()
    page.locator(".message.error").wait_for()
    check("несуществующий код → понятное «не найдено», а не сырая ошибка",
          "не найдена" in page.locator(".message.error").inner_text())

    # ---- Отслеживание: запланированный заказ (есть ETA)
    page.get_by_label("Код отслеживания").fill("o-planned")
    page.get_by_role("button", name="Отследить").click()
    page.locator(".track-details").wait_for()
    details = page.locator(".track-details").inner_text()
    check("показаны адрес забора и доставки", "Склад №1" in details and "Афросиаб" in details)
    check("показан ETA, а не «пока не определено»", "2026" in details or "окт" in details.lower() or "10" in details)
    check("шаг «Запланирован» — текущий (timeline)",
          "current" in (page.locator(".timeline-step", has_text="Запланирован").get_attribute("class") or ""))
    check("шаг «Принят» уже пройден (done)",
          "done" in (page.locator(".timeline-step", has_text="Принят").get_attribute("class") or ""))
    check("шаг «Доставлен» ещё не пройден",
          "done" not in (page.locator(".timeline-step", has_text="Доставлен").get_attribute("class") or ""))

    # ---- Отслеживание: доставлен, ETA отсутствует — не должно падать
    page.get_by_label("Код отслеживания").fill("o-delivered")
    page.get_by_role("button", name="Отследить").click()
    page.locator(".track-details").wait_for()
    check("для «доставлен» без ETA показано «пока не определено», а не пусто/ошибка",
          "Пока не определено" in page.locator(".track-details").inner_text())
    check("шаг «Доставлен» — пройден и текущий одновременно",
          "done" in (page.locator(".timeline-step", has_text="Доставлен").get_attribute("class") or "")
          and "current" in (page.locator(".timeline-step", has_text="Доставлен").get_attribute("class") or ""))

    # ---- Отслеживание: отменён — таймлайна нет вовсе
    page.get_by_label("Код отслеживания").fill("o-cancelled")
    page.get_by_role("button", name="Отследить").click()
    # .timeline какое-то время отсутствует и во время самой загрузки (пока
    # order ещё null) — ждём не исчезновения таймлайна, а появления именно
    # сообщения об отмене, иначе проверка может сработать слишком рано.
    page.locator(".message.error", has_text="Отменён").wait_for()
    check("для отменённого заказа таймлайна нет, показано сообщение",
          page.locator(".timeline").count() == 0 and page.locator(".message.error", has_text="Отменён").count() == 1)

    # ---- Отслеживание: не доставлен — не пустая шкала, а понятное сообщение
    page.get_by_label("Код отслеживания").fill("o-failed")
    page.get_by_role("button", name="Отследить").click()
    page.locator(".message.error", has_text="Не доставлен").wait_for()
    failed_box = page.locator(".message.error", has_text="Не доставлен")
    check("для недоставленного заказа таймлайна нет — не показываем пустую шкалу «ничего не пройдено»",
          page.locator(".timeline").count() == 0)
    check("клиенту объяснено, что будет дальше (диспетчер свяжется), без внутренней причины",
          "Диспетчер свяжется" in failed_box.inner_text()
          and "клиента нет" not in failed_box.inner_text().lower())
    check("у недоставленного нет строки «ожидаемая доставка: пока не определено» (она вводила бы в заблуждение)",
          "Ожидаемая" not in page.locator(".track-details").inner_text()
          and "Пока не определено" not in page.locator(".track-details").inner_text())
    check("адреса и окна при этом показаны (заказ не «пропал»)",
          "Самарканд" in page.locator(".track-details").inner_text())
    page.locator(".lang-btn", has_text="EN").click()
    check("сообщение о недоставке переводится", "Not delivered" in page.locator(".message.error").inner_text()
          and "We could not complete the delivery" in page.locator(".message.error").inner_text())
    page.locator(".lang-btn", has_text="RU").click()

    # ---- Переключение языка отражается на обоих экранах
    page.locator(".lang-btn", has_text="EN").click()
    check("после переключения языка подписи — по-английски", "Track" in page.get_by_role("button", name="Track").inner_text())
    page.locator(".tab-btn", has_text="Send a parcel").click()
    check("вкладка отправки тоже переведена", page.get_by_text("Parcel details").count() == 1)
    page.locator(".lang-btn", has_text="RU").click()

    # ---- Отправка заявки: авто-объём по размерам, ошибка валидации, успех
    page.locator(".tab-btn", has_text="Отправить").click()
    page.get_by_label("Адрес забора").fill("ул. Тестовая 1")
    page.get_by_label("Адрес доставки").fill("ул. Тестовая 2")
    page.get_by_label("Длина, см").fill("100")
    page.get_by_label("Ширина, см").fill("50")
    page.get_by_label("Высота, см").fill("40")
    check("объём посчитан автоматически по размерам (0.2 м³)", page.get_by_label("Объём, м³").input_value() == "0.2")
    page.get_by_label("Вес, кг").fill("25")

    # Сломанное окно (доставка раньше забора) — backend должен ответить 422.
    # Фиксированная дата в прошлом, а не "сегодня минус час": не должна
    # зависеть от того, когда именно запускается тест.
    page.get_by_label("Доставить не раньше").fill("2020-01-01T00:00")
    page.get_by_role("button", name="Отправить заявку").click()
    page.locator(".message.error").wait_for()
    check("422 от backend → сообщение об ошибке показано, форма не потеряна (не экран успеха)",
          "раньше" in page.locator(".message.error").inner_text()
          and page.get_by_label("Адрес забора").input_value() == "ул. Тестовая 1")

    # Чиним окно и отправляем успешно.
    win = page.get_by_label("Доставить не раньше")
    pickup_start = page.get_by_label("Забрать не раньше").input_value()
    win.fill(pickup_start)
    page.get_by_role("button", name="Отправить заявку").click()
    page.wait_for_selector(".submit-success")
    create_req = calls(api, "POST", "/orders")[-1][1]
    check("в заявке — введённые адрес, вес и авто-объём",
          create_req["pickup_address_text"] == "ул. Тестовая 1" and create_req["weight_kg"] == 25
          and create_req["volume_m3"] == 0.2, create_req)
    check("окна времени ушли в UTC-ISO (с «Z»), а не локальной строкой без пояса",
          create_req["pickup_window_start"].endswith("Z"), create_req["pickup_window_start"])
    check("показан код отслеживания (id нового заказа)",
          "new-1" in page.locator(".tracking-code code").inner_text())

    # ---- «Отследить эту посылку» — переключает вкладку и сразу находит её
    page.get_by_role("button", name="Отследить эту посылку").click()
    page.wait_for_selector(".track-details")
    check("после клика открылась вкладка «Отследить» и код уже найден",
          "ул. Тестовая 1" in page.locator(".track-details").inner_text())


    # =============== Защита заявок: все отказы настоящего backend показаны по-человечески ===============
    # Подмена применяет НАСТОЯЩИЕ prepare_new_order и IntakeGuard (лимит по IP = 3 заявки за 10 минут,
    # одновременно — 2); часы ограничителя управляются тестом. До этого места успешно ушла 1 заявка.
    page.locator(".tab-btn", has_text="Отправить").click()
    fill_valid(page)
    win_labels = ["Забрать не раньше", "Забрать не позже", "Доставить не раньше", "Доставить не позже"]
    win_vals = {l: page.get_by_label(l).input_value() for l in win_labels}
    n_posts = len(calls(api, "POST", "/orders"))

    # S1. сервер занят геокодированием → «занят», с временем ожидания; квота не потрачена
    api.guard.begin_geocoding("other-a"); api.guard.begin_geocoding("other-b")
    msg = submit_for_error(page)
    api.guard.end_geocoding(); api.guard.end_geocoding()
    check("сервер занят (503 intake_busy) → «занят» и «Повторите через 5 с», форма сохранена",
          "занят" in msg and "Повторите через 5 с" in msg and page.get_by_label("Адрес забора").input_value() == "ул. Тестовая 1", msg)

    # S2. вес за пределами → названо поле «Вес, кг», а не «[object Object]»
    page.get_by_label("Вес, кг").fill("200000")
    msg = submit_for_error(page, msg)
    check("вес вне пределов (422 invalid_order/too_large) → в сообщении поле «Вес, кг»",
          "Вес, кг" in msg and "допустимых пределов" in msg and "[object" not in msg, msg)
    page.get_by_label("Вес, кг").fill("25")

    # S3. окна целиком в прошлом (для анонима) → понятное «окно забора уже закончилось»
    page.get_by_label("Забрать не раньше").fill("2020-01-01T00:00")
    page.get_by_label("Забрать не позже").fill("2020-01-01T01:00")
    page.get_by_label("Доставить не раньше").fill("2020-01-01T02:00")
    page.get_by_label("Доставить не позже").fill("2020-01-02T00:00")
    msg = submit_for_error(page, msg)
    check("окна в прошлом → «Окно забора уже закончилось» (проверка даты и времени устройства)",
          "Окно забора уже закончилось" in msg, msg)
    for l, v in win_vals.items():
        page.get_by_label(l).fill(v)

    # S4. собственная проверка типов FastAPI отвечает СПИСКОМ в detail
    api.pydantic_list_error = True
    msg = submit_for_error(page, msg)
    api.pydantic_list_error = False
    check("422 со списком (pydantic) → «Проверьте введённые данные», не «[object Object]»",
          msg == "Проверьте введённые данные." and "[object" not in msg, msg)

    # S5. запрос не дошёл до сервера
    api.network_down = True
    msg = submit_for_error(page, msg)
    api.network_down = False
    check("нет связи → «Нет связи с сервером», а не «Failed to fetch»", "Нет связи с сервером" in msg, msg)

    # S6. геокодер лежит → 503, это не вина клиента
    api.geocoder_down = True
    msg = submit_for_error(page, msg)
    api.geocoder_down = False
    check("геокодер недоступен (503) → «Сервис поиска адресов временно недоступен» + «Повторите через 30 с»",
          "временно недоступен" in msg and "Повторите через 30 с" in msg, msg)

    # S7. адрес не найден → названо ПОЛЕ
    page.get_by_label("Адрес забора").fill("ул. Нет-Такого-Адреса")
    msg = submit_for_error(page, msg)
    check("адрес не найден (422) → названо поле «Адрес забора»",
          "Адрес забора" in msg and "Не удалось найти адрес" in msg, msg)
    page.get_by_label("Адрес забора").fill("ул. Тестовая 1")

    # S8. упёрлись в лимит по IP (успех + геокодер + «адрес не найден» = 3 заявки, геокодирование считается и при отказе)
    msg = submit_for_error(page, msg)
    check("лимит по IP (429) → «слишком много заявок» и сколько ждать («10 мин»), форма не очищена",
          "слишком много заявок" in msg and "Повторите через 10 мин" in msg
          and page.get_by_label("Адрес забора").input_value() == "ул. Тестовая 1", msg)
    check("отказ по лимиту не создал заказ", len(api.orders) == 6 + 1)

    # S9. прошло время ожидания (часы настоящего ограничителя) → та же форма уходит успешно, с окнами по умолчанию
    api.clock += 601
    page.locator(".submit-form button[type=submit]").click()
    page.wait_for_selector(".submit-success")
    check("после ожидания заявка принята (окна по умолчанию проходят настоящую проверку)", len(api.orders) == 6 + 2)

    # S10. те же отказы — на английском и узбекском (текст сервера не просачивается)
    page.get_by_role("button", name="Оформить ещё одну").click()
    fill_valid(page)
    page.locator(".lang-btn", has_text="EN").click()
    api.geocoder_down = True
    msg = submit_for_error(page)
    api.geocoder_down = False
    check("[EN] геокодер недоступен → английский текст и «Try again in 30 s»",
          "address lookup service is temporarily unavailable" in msg and "Try again in 30 s" in msg, msg)
    page.locator(".lang-btn", has_text="O'Z").click()
    page.locator(".submit-form input[required]").first.fill("ул. Нет-Такого-Адреса")   # первое обязательное поле — адрес забора
    msg_uz = submit_for_error(page, msg)
    check("[UZ] адрес не найден → узбекский текст, без русского текста сервера",
          "topilmadi" in msg_uz and "Адрес не найден" not in msg_uz, msg_uz)
    page.locator(".lang-btn", has_text="RU").click()

    # S11. ограничитель обратного прокси (nginx и т.п.): 429 без нашего кода, тело — не JSON, ожидание — в заголовке
    page.locator(".submit-form input[required]").first.fill("ул. Тестовая 1")
    api.proxy_429 = True
    msg = submit_for_error(page, msg_uz)
    api.proxy_429 = False
    check("429 от прокси (HTML, Retry-After: 120) → «слишком много заявок» и «Повторите через 2 мин», без разметки",
          "слишком много заявок" in msg and "Повторите через 2 мин" in msg and "<html" not in msg, msg)

    check("ни на одном экране нет «[object Object]» и «undefined»",
          not any(x in page.inner_text("body") for x in ("[object", "undefined")))
    check("до сервера дошло ровно 10 запросов (S1–S4, S6–S10; обрыв сети S5 не доходит, отказы по лимиту и занятости — тоже запросы)",
          len(calls(api, "POST", "/orders")) - n_posts == 10, len(calls(api, "POST", "/orders")) - n_posts)

    check("нет ошибок JS/консоли (кроме намеренных 404/422/429/503 и обрыва сети)",
          all(any(code in e for code in ("404", "422", "429", "503", "ERR_FAILED")) for e in errors) if errors else True, errors)
    browser.close()

print(f"\n{passed} успешно, {failed} с ошибками")
sys.exit(1 if failed else 0)
