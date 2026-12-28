"""
Браузерная проверка «приложение открывается без связи»: service worker (public/sw.js) + снимок рейса
(src/snapshot.js) + офлайн-очередь вместе, в настоящем Chromium.

Отличие от e2e-driver.py и e2e-offline.py: там запросы подменяются средствами Playwright, а service worker
на подменённых адресах не работает. Здесь приложение раздаёт НАСТОЯЩИЙ HTTP-сервер (127.0.0.1 — для браузера
«безопасный контекст», воркер разрешён), а подмена backend (e2e_driver_lib.FakeApi, с настоящими правилами
сервера) подключена к нему же. «Связь пропала» = сервер остановлен (соединение отклоняется — как без сети);
«связь есть, а данных нет» = сервер принял соединение и молчит.

Сборка имитирует Vite: assets/index-<хеш>.js и .css, index.html — настоящий frontend-driver/index.html с
подставленными файлами, public/* рядом. Реальный `vite build` в песочнице не запускался (нет vite) — воркер
поэтому разбирает HTML общими правилами, а не знает имён файлов.

Запуск: python3 scripts/e2e-shell.py
"""
from e2e_driver_lib import *  # noqa: F401,F403,E402
import e2e_driver_lib as lib  # noqa: E402

import hashlib  # noqa: E402
import http.server  # noqa: E402
import shutil  # noqa: E402
import socket  # noqa: E402
import threading  # noqa: E402

CACHE_NAME = "logist-driver-shell"
SHELL_KEY_SUFFIX = "/__shell__"
SNAPSHOT_KEY = "logist-driver-snapshot"
PLATE = "01 A 123 BC"


# ----------------------------------------------------------------------------------------- сборка «как Vite»
def build_site(dest, origin, marker="v1", sw_note=""):
    """Собирает приложение в dest: index.html, assets/index-<хеш>.{js,css}, sw.js, icon.svg, manifest."""
    shutil.rmtree(dest, ignore_errors=True)
    (dest / "assets").mkdir(parents=True)
    tmp = dest / "_tmp"
    tmp.mkdir()
    subprocess.run(
        [ESBUILD, "src/main.jsx", "--bundle", "--minify", "--format=esm", f"--outfile={tmp}/app.js", "--loader:.js=jsx",
         f'--define:import.meta.env.VITE_API_URL="{origin}"', "--define:import.meta.env.PROD=true",
         '--define:import.meta.env.BASE_URL="/"', '--define:process.env.NODE_ENV="production"',
         f"--banner:js=/* build {marker} */", "--log-level=warning"],
        cwd=ROOT, check=True)
    subprocess.run([ESBUILD, "src/styles.css", "--minify", f"--outfile={tmp}/app.css", "--log-level=warning"], cwd=ROOT, check=True)
    names = {}
    for ext in ("js", "css"):
        data = (tmp / f"app.{ext}").read_bytes()
        names[ext] = f"index-{hashlib.sha256(data).hexdigest()[:8]}.{ext}"
        (dest / "assets" / names[ext]).write_bytes(data)
    shutil.rmtree(tmp)
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    script = '<script type="module" src="/src/main.jsx"></script>'
    assert script in html
    html = html.replace(script, f'<script type="module" crossorigin src="/assets/{names["js"]}"></script>')
    html = html.replace("</head>", f'  <link rel="stylesheet" crossorigin href="/assets/{names["css"]}">\n</head>')
    (dest / "index.html").write_text(html, encoding="utf-8")
    for f in (ROOT / "public").iterdir():
        shutil.copy(f, dest / f.name)
    if sw_note:
        with open(dest / "sw.js", "a", encoding="utf-8") as fh:
            fh.write(f"\n// {sw_note}\n")
    return {"js": f"/assets/{names['js']}", "css": f"/assets/{names['css']}"}


# ----------------------------------------------------------------------------------------- HTTP-сервер
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
        ".svg": "image/svg+xml", ".webmanifest": "application/manifest+json"}


class Site:
    """Сервер приложения + backend (FakeApi). down() — «связи нет», up() — «связь вернулась», hang — «молчит»."""

    def __init__(self, api, site_dir):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        self.origin = f"http://127.0.0.1:{self.port}"
        self.api = api
        self.site_dir = site_dir
        self.hang = False      # на заход (GET /) не отвечать: «связь есть, а данных нет»
        self.index_override = None  # (статус, HTML) вместо приложения на КАЖДЫЙ заход: «ответил не наш сервер» (Wi-Fi с входом, ошибка прокси)
        self.index_queue = []       # то же, но по очереди на заходы подряд; None — отдать настоящее приложение
        self.log = []          # (метод, путь) всех запросов, дошедших до сервера
        self.server = None

    def up(self):
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, body, ctype, extra=None):
                data = body if isinstance(body, bytes) else body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _handle(self):
                method, path = self.command, self.path
                route_path = path.split("?")[0]
                site.log.append((method, route_path))
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                if method == "GET":
                    if route_path == "/":
                        nxt = site.index_queue.pop(0) if site.index_queue else site.index_override
                        if nxt:
                            return self._send(nxt[0], nxt[1], "text/html; charset=utf-8")
                    if route_path == "/" and site.hang:
                        time.sleep(30)  # молчим; обработчик «daemon», остановке сервера не мешает
                        return
                    rel = "index.html" if route_path == "/" else route_path.lstrip("/")
                    f = (site.site_dir / rel)
                    if f.is_file() and site.site_dir in f.resolve().parents:
                        nocache = rel in ("index.html", "sw.js")
                        return self._send(200, f.read_bytes(), MIME.get(f.suffix, "application/octet-stream"),
                                          {"Cache-Control": "no-cache" if nocache else "public, max-age=31536000, immutable"})
                api = site.api
                body = json.loads(raw) if raw else None
                headers = {k.lower(): v for k, v in self.headers.items()}
                denied = authorize(api, method, route_path, headers, body)
                is_action = method == "POST" and bool(re.match(r"^/rto/events$|^/routes/[^/]+/stops/[^/]+/(done|fail)$", route_path))
                if denied is not None:
                    status, payload = denied
                elif route_path == "/auth/driver-login" and method == "POST":
                    status, payload = api.handle_driver_login(body)
                else:
                    if is_action:
                        api.received.append((route_path, body, now()))
                    status, payload = api.handle(method, path, body)
                self._send(status, json.dumps(payload), "application/json")

            do_GET = do_POST = do_PATCH = do_DELETE = do_PUT = _handle

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.server = Server(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def down(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


# ----------------------------------------------------------------------------------------- помощники
def new_ctx(browser, site, session=True, hang_fonts=False):
    ctx = browser.new_context(timezone_id="Asia/Tashkent", locale="ru-RU", viewport={"width": 390, "height": 844})
    ctx.held = []
    if hang_fonts:
        ctx.route("https://fonts.googleapis.com/**", lambda r: ctx.held.append(r))  # запрос повисает: «шрифты не грузятся»
    ctx.route("https://fonts.gstatic.com/**", lambda r: r.abort("failed"))
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text
            and "net::ERR" not in m.text else None)
    if session:
        page.add_init_script("if (!sessionStorage.getItem('e2e-seeded')) { "
                             f"localStorage.setItem('{SESSION_KEY}', JSON.stringify({json.dumps(seeded_session('valid'))})); "
                             "sessionStorage.setItem('e2e-seeded', '1'); }")
    return ctx, page, errors


def close_ctx(ctx):
    """Закрыть контекст, предварительно отпустив «зависшие» запросы (иначе Playwright печатает шум при закрытии)."""
    for r in ctx.held:
        try:
            r.abort("failed")
        except Exception:
            pass
    ctx.close()


def cache_urls(page):
    return page.evaluate(f"caches.open('{CACHE_NAME}').then(c => c.keys()).then(ks => ks.map(k => k.url))")


def wait_controlled(page):
    page.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.controller !== null", timeout=15000)


def wait_cached(page, site, urls):
    """Ждёт, пока в кэше появится вся оболочка (воркер кладёт её при установке)."""
    want = {site.origin + u for u in urls}
    ok = False
    for _ in range(80):
        have = set(cache_urls(page))
        if want <= have:
            ok = True
            break
        page.wait_for_timeout(100)
    return ok


def loaded_resources(page):
    return page.evaluate("performance.getEntriesByType('resource').map(r => r.name)")


def wait_until(page, pred, timeout_ms=6000, step=100):
    waited = 0
    while waited <= timeout_ms:
        if pred():
            return True
        page.wait_for_timeout(step)
        waited += step
    return False


def plate_visible(page, timeout=8000):
    try:
        page.locator(".plate").wait_for(timeout=timeout)
        return page.locator(".plate").inner_text() == PLATE
    except Exception:
        return False


work = Path(tempfile.mkdtemp(prefix="logist-shell-e2e-"))

with sync_playwright() as pw:
    browser = pw.chromium.launch()

    # ================================================================== A. Первый заход: воркер ставится, кэш — ровно оболочка
    api = FakeApi("active")
    site = Site(api, work / "site")
    files = build_site(site.site_dir, site.origin)
    site.up()
    ctx, page, errors = new_ctx(browser, site, hang_fonts=True)
    t0 = time.time()
    # Не ждём событие `load`: оно по определению ждёт ВСЕ подресурсы, и зависший шрифт его задержит. Важно другое —
    # не блокируется ли запуск приложения: с обычным <link rel="stylesheet"> скрипты ждут стили, и рейс не появится.
    page.goto(site.origin + "/", wait_until="commit", timeout=10000)
    shown = plate_visible(page, timeout=6000)
    check("шрифты Google не отвечают — приложение всё равно запускается и показывает рейс (стили шрифтов не блокируют показ)",
          shown and time.time() - t0 < 7, f"{time.time() - t0:.1f} с")
    wait_controlled(page)
    check("service worker установлен и управляет страницей", True)
    check("в кэше оболочка целиком: HTML, скрипт и стиль", wait_cached(page, site, [files["js"], files["css"]]))
    urls = cache_urls(page)
    check("в кэше ТОЛЬКО оболочка: три записи, без шрифтов, API и иконок",
          len(urls) == 3 and all(u.startswith(site.origin) for u in urls) and not any(("/drivers/" in u or "/rto/" in u or "fonts" in u) for u in urls), str(urls))
    check("снимок рейса сохранён на телефоне", page.evaluate(f"localStorage.getItem('{SNAPSHOT_KEY}')") is not None)
    check("ошибок JS нет", not errors, str(errors))

    # ================================================================== C. Открыть без связи: оболочка + снимок + очередь
    site.down()
    page.reload(wait_until="domcontentloaded")
    check("без связи страница открывается (из кэша воркера), а не «нет подключения к сети»", page.title() == "Logist — водитель", page.title())
    check("без связи виден последний рейс (из снимка)", plate_visible(page))
    page.locator(".message.error", has_text="Нет связи").first.wait_for(timeout=8000)
    check("и честное «Нет связи с сервером»", "Нет связи" in page.locator(".message.error").first.inner_text())
    check("следующая остановка видна: можно работать", "ул. Навои, 1" in page.locator(".next-stop").inner_text())
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    check("отметка без связи и без сервера: экран ответил, баннер «Не отправлено: 1»",
          "Не отправлено: 1" in page.locator(".sync-pending").inner_text() and not api.received)
    page.wait_for_timeout(1200)
    tap_time = parse_dt(page.evaluate("JSON.parse(localStorage.getItem('logist-driver-queue'))[0].occurredAt"))
    site.up()
    page.evaluate("window.dispatchEvent(new Event('online'))")
    page.locator(".sync-pending").wait_for(state="detached", timeout=4000)
    check("связь вернулась → отметка дошла с временем НАЖАТИЯ (а не отправки)",
          len(api.received) == 1 and api.route["stops"][1]["actual_departure"] == tap_time
          and (api.received[0][2] - tap_time).total_seconds() >= 1.0)
    page.locator(".message.error").first.wait_for(state="detached", timeout=6000)
    check("«Нет связи» исчезло после первого же удачного обмена", page.locator(".message.error").count() == 0)
    check("ошибок JS нет (при всём этом)", not errors, str(errors))

    # ================================================================== H. Воркер не трогает запросы к серверу
    n0 = len([1 for m, p in site.log if m == "GET" and p.startswith("/drivers/")])
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    check("запрос данных рейса доходит до сервера (воркер его не подменяет)",
          wait_until(page, lambda: len([1 for m, p in site.log if m == "GET" and p.startswith("/drivers/")]) > n0))
    check("и в кэше воркера по-прежнему только оболочка", len(cache_urls(page)) == 3)

    # ================================================================== L. «Сессия истекла» снимок рейса НЕ стирает
    api.force_401 = True
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_selector(".gate", timeout=6000)
    check("401 → экран входа «сессия истекла»", "Сессия истекла" in page.locator(".message.error").inner_text())
    check("снимок рейса при этом остался (тот же водитель войдёт снова и увидит рейс сразу)",
          page.evaluate(f"localStorage.getItem('{SNAPSHOT_KEY}')") is not None)
    api.force_401 = False
    page.get_by_label("Код доступа").fill(DRIVER_CODE)
    page.get_by_role("button", name="Войти").click()
    check("после нового входа рейс на месте", plate_visible(page))

    # ================================================================== B. Код доступа в ссылке не попадает в кэш
    page.goto(site.origin + "/?code=SECRETCODE123", wait_until="domcontentloaded")
    page.locator(".plate").wait_for()
    page.wait_for_timeout(600)
    keys = cache_urls(page)
    body_url = page.evaluate(f"caches.open('{CACHE_NAME}').then(c => c.keys()).then(async ks => {{ const k = ks.find(k => k.url.endsWith('{SHELL_KEY_SUFFIX}')); const r = await (await caches.open('{CACHE_NAME}')).match(k); return r.url; }})")
    check("код доступа из ссылки не попал в адреса кэша", not any("SECRETCODE123" in k or "code=" in k for k in keys), str(keys))
    check("и в сохранённый ответ (его адрес пуст, а не адрес захода с кодом)", body_url == "" , body_url)

    # ================================================================== I. Ручной «Выйти» стирает снимок
    page.get_by_role("button", name="Выйти", exact=True).click()
    page.wait_for_selector(".gate")
    check("после ручного выхода снимка рейса на телефоне нет", page.evaluate(f"localStorage.getItem('{SNAPSHOT_KEY}')") is None)
    site.down()
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".gate", timeout=8000)
    check("без связи после выхода открывается экран входа (оболочка из кэша), чужих данных нет", page.locator(".plate").count() == 0)
    close_ctx(ctx)
    site.down()

    # ================================================================== D. Без связи и БЕЗ снимка
    api = FakeApi("active")
    site = Site(api, work / "site")
    files = build_site(site.site_dir, site.origin)
    site.up()
    ctx, page, errors = new_ctx(browser, site)
    page.goto(site.origin + "/", wait_until="domcontentloaded")
    page.locator(".plate").wait_for()
    wait_controlled(page)
    wait_cached(page, site, [files["js"], files["css"]])
    page.evaluate(f"localStorage.removeItem('{SNAPSHOT_KEY}')")
    site.down()
    page.reload(wait_until="domcontentloaded")
    page.locator(".message.error", has_text="Нет связи").first.wait_for(timeout=8000)
    check("без связи и без снимка приложение открывается и честно говорит «Нет связи» (не белый экран)",
          page.title() == "Logist — водитель" and page.locator(".plate").count() == 0 and page.locator("#root *").count() > 3)
    check("и ошибок JS нет", not errors, str(errors))

    # ================================================================== J. Снимок ДРУГОГО водителя не показывается
    other = {"v": 1, "driverId": OTHER_DRIVER, "fetchedAt": int(time.time() * 1000) - 60000, "rto": None,
             "route": {"route_id": "rX", "plate_number": "99 Z 999 ZZ", "status": "active", "stops": [],
                       "total_distance_km": 1, "total_duration_min": 1}}
    page.evaluate(f"localStorage.setItem('{SNAPSHOT_KEY}', {json.dumps(json.dumps(other))})")
    page.reload(wait_until="domcontentloaded")
    page.locator(".message.error", has_text="Нет связи").first.wait_for(timeout=8000)
    check("снимок другого водителя на этом телефоне не показывается", "99 Z 999 ZZ" not in page.content())
    check("и стирается при входе (на телефоне не остаётся чужого рейса)", page.evaluate(f"localStorage.getItem('{SNAPSHOT_KEY}')") is None)

    # ================================================================== K. Снимок старше суток не показывается
    stale = dict(other, driverId=DRIVER, fetchedAt=int(time.time() * 1000) - 25 * 3600 * 1000)
    stale["route"] = dict(other["route"], plate_number="88 Y 888 YY")
    page.evaluate(f"localStorage.setItem('{SNAPSHOT_KEY}', {json.dumps(json.dumps(stale))})")
    page.reload(wait_until="domcontentloaded")
    page.locator(".message.error", has_text="Нет связи").first.wait_for(timeout=8000)
    check("снимок старше суток не показывается", "88 Y 888 YY" not in page.content())
    close_ctx(ctx)
    site.down()

    # ================================================================== E. Обновление: новая сборка, старые файлы вычищаются
    api = FakeApi("active")
    site = Site(api, work / "site")
    files1 = build_site(site.site_dir, site.origin, marker="v1")
    site.up()
    ctx, page, errors = new_ctx(browser, site)
    page.goto(site.origin + "/", wait_until="domcontentloaded")
    page.locator(".plate").wait_for()
    wait_controlled(page)
    wait_cached(page, site, [files1["js"], files1["css"]])
    files2 = build_site(site.site_dir, site.origin, marker="v2-новая-версия")
    check("вторая сборка действительно другая (другие хеши в именах)", files2["js"] != files1["js"])
    page.reload(wait_until="domcontentloaded")
    page.locator(".plate").wait_for()
    check("онлайн заход получил НОВУЮ версию", any(files2["js"] in r for r in loaded_resources(page)))
    check("в кэш легла новая оболочка, файлы прошлой версии вычищены",
          wait_until(page, lambda: set(cache_urls(page)) == {site.origin + files2["js"], site.origin + files2["css"], site.origin + SHELL_KEY_SUFFIX}),
          str(cache_urls(page)))
    site.down()
    page.reload(wait_until="domcontentloaded")
    check("без связи открывается уже НОВАЯ версия, из кэша", plate_visible(page) and any(files2["js"] in r for r in loaded_resources(page)))
    check("а старой нет", not any(files1["js"] in r for r in loaded_resources(page)))
    close_ctx(ctx)

    # ================================================================== E2. Обновился сам воркер: ставится, старые кэши убираются
    site.up()
    ctx, page, errors = new_ctx(browser, site)
    page.goto(site.origin + "/", wait_until="domcontentloaded")
    page.locator(".plate").wait_for()
    wait_controlled(page)
    wait_cached(page, site, [files2["js"], files2["css"]])
    page.evaluate("caches.open('logist-driver-v0').then(c => c.put('/old', new Response('x')))")
    files3 = build_site(site.site_dir, site.origin, marker="v3", sw_note="обновлённый воркер")
    page.reload(wait_until="domcontentloaded")
    check("новая версия воркера при активации удаляет кэши прежних версий",
          wait_until(page, lambda: "logist-driver-v0" not in page.evaluate("caches.keys()"), 10000))
    check("оболочка новой версии лежит в кэше целиком, лишнего нет",
          wait_until(page, lambda: set(cache_urls(page)) == {site.origin + files3["js"], site.origin + files3["css"], site.origin + SHELL_KEY_SUFFIX}, 8000),
          str(cache_urls(page)))
    site.down()
    page.reload(wait_until="domcontentloaded")
    check("и без связи открывается версия с обновлённым воркером", plate_visible(page) and any(files3["js"] in r for r in loaded_resources(page)))
    close_ctx(ctx)

    # ================================================================== G. «Связь есть, а данных нет»: воркер не ждёт вечно
    site.up()
    ctx, page, errors = new_ctx(browser, site)
    page.goto(site.origin + "/", wait_until="domcontentloaded")
    page.locator(".plate").wait_for()
    wait_controlled(page)
    wait_cached(page, site, [files2["js"], files2["css"]])
    site.hang = True
    t0 = time.time()
    page.goto(site.origin + "/", wait_until="commit", timeout=15000)
    opened = plate_visible(page, timeout=12000)
    elapsed = time.time() - t0
    check("сервер принял соединение и молчит: приложение всё равно открывается (из кэша), не ждёт его", opened, f"{elapsed:.1f} с")
    check("и открывается быстро: за время ожидания воркера (3 с) + запас, а не за 30 с молчания сервера", elapsed < 9, f"{elapsed:.1f} с")
    site.hang = False
    close_ctx(ctx)
    site.down()

    # ================================================================== F. Установка «всё или ничего»
    api = FakeApi("active")
    site = Site(api, work / "site")
    files = build_site(site.site_dir, site.origin)
    (site.site_dir / files["css"].lstrip("/")).unlink()   # в HTML стиль указан, а файла нет (недокатили сборку)
    site.up()
    ctx, page, errors = new_ctx(browser, site)
    page.goto(site.origin + "/", wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    state = page.evaluate("navigator.serviceWorker.getRegistration().then(r => r ? !!(r.active || r.waiting) : false)")
    check("в сборке не хватает файла → воркер НЕ ставится (кэш не объявляет себя готовым при неполной оболочке)", state is False, str(state))
    check("кэш пуст (ничего не положено наполовину)", cache_urls(page) == [])
    check("приложение при этом работает как обычно (воркер — улучшение, а не условие)", page.title() == "Logist — водитель")
    close_ctx(ctx)
    site.down()

    # ================================================================== F2. Сервер ответил ошибкой в момент установки
    api = FakeApi("active")
    site = Site(api, work / "site")
    build_site(site.site_dir, site.origin)
    # Первый заход — настоящее приложение (оно и регистрирует воркер), а запрос УСТАНОВКИ воркера получает ошибку.
    site.index_queue = [None, (500, "<!doctype html><html><body>Ошибка сервера</body></html>")]
    site.up()
    ctx, page, errors = new_ctx(browser, site)
    page.goto(site.origin + "/", wait_until="domcontentloaded")
    page.locator(".plate").wait_for()
    page.wait_for_timeout(2000)
    check("приложение загрузилось, а установке воркера сервер ответил 500 → воркер не ставится, кэш пуст (страницу с ошибкой оболочкой не считаем)",
          page.evaluate("navigator.serviceWorker.getRegistration().then(r => r ? !!(r.active || r.waiting) : false)") is False
          and cache_urls(page) == [])
    close_ctx(ctx)
    site.down()

    # ================================================================== M. Ответил не наш сервер (Wi-Fi с входом, ошибка прокси)
    api = FakeApi("active")
    site = Site(api, work / "site")
    files = build_site(site.site_dir, site.origin)
    site.up()
    ctx, page, errors = new_ctx(browser, site)
    page.goto(site.origin + "/", wait_until="domcontentloaded")
    page.locator(".plate").wait_for()
    wait_controlled(page)
    wait_cached(page, site, [files["js"], files["css"]])
    shell_html = page.evaluate(f"caches.open('{CACHE_NAME}').then(c => c.keys()).then(ks => caches.open('{CACHE_NAME}').then(c => c.match(ks.find(k => k.url.endsWith('{SHELL_KEY_SUFFIX}'))))).then(r => r.text())")
    for status, label, html in ((200, "страница входа в Wi-Fi (код 200, но не наше приложение)", "<!doctype html><html><body><form>Войдите в сеть Wi-Fi</form></body></html>"),
                                (502, "ошибка прокси 502", "<!doctype html><html><body>Bad Gateway</body></html>"),
                                (503, "сервер на обслуживании 503", "<!doctype html><html><body>Maintenance</body></html>")):
        site.index_override = (status, html)
        page.goto(site.origin + "/", wait_until="domcontentloaded")
        check(f"{label}: водитель видит своё приложение (из кэша), а не чужую страницу", plate_visible(page))
        page.wait_for_timeout(500)
        after = page.evaluate(f"caches.open('{CACHE_NAME}').then(c => c.keys()).then(ks => caches.open('{CACHE_NAME}').then(c => c.match(ks.find(k => k.url.endsWith('{SHELL_KEY_SUFFIX}'))))).then(r => r.text())")
        check(f"{label}: в кэше осталась настоящая оболочка (чужая страница её не затёрла)", after == shell_html)
    site.index_override = None
    close_ctx(ctx)
    site.down()

    browser.close()

shutil.rmtree(work, ignore_errors=True)
sys.exit(lib.summary())
