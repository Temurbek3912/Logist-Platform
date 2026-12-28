"""
Браузерная проверка учётных записей диспетчеров: настоящий Chromium, настоящий собранный код приложения, подмена backend
в памяти (стенд e2e_crud_lib.py).

Подмена применяет НАСТОЯЩИЕ правила backend (app/services/auth.py): хеширование и проверку пароля, требования к паролю и
логину, действие сессии (отключена ли запись, не старше ли токен последней смены пароля), правила изменения записи
(нельзя отключить себя) и уровни доступа из таблицы tests/test_auth_policy.py. Поэтому проверяется согласие интерфейса с
серверной логикой, а не с выдуманной.

Что НЕ проверяется: SQL (ON CONFLICT, FOR UPDATE, приведение к enum) — на настоящем Postgres не запускался; сам FastAPI-слой.

Запуск: python3 scripts/e2e-accounts.py
"""
from e2e_crud_lib import *  # noqa: F401,F403,E402
import e2e_crud_lib as lib  # noqa: E402

RAW_FETCH = """async ([m, p, b]) => {
  const t = sessionStorage.getItem('logist-dispatcher-token');
  const r = await fetch('https://api.test' + p, {method: m, headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + t}, body: b ? JSON.stringify(b) : undefined});
  let j = null; try { j = await r.json(); } catch (e) {}
  return [r.status, j];
}"""


def raw(pg, method, path, body=None):
    """Запрос с токеном страницы МИМО интерфейса: что скажет сервер, если интерфейс не остановит."""
    return pg.evaluate(RAW_FETCH, [method, path, body])


def open_context(browser, api, user_id=ADMIN_ID, anon=False, wait_board=True):
    c = make_context(browser, token=not anon, user_id=user_id)
    pg = c.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and "favicon" not in m.text
          and "Failed to load resource" not in m.text else None)
    install_routes(pg, api)
    pg.goto(API + "/")
    if not anon and wait_board:
        pg.wait_for_selector(".order-row", timeout=6000)
    return c, pg, errs


def login_form(pg, user, password):
    pg.get_by_label("Логин").fill(user)
    pg.get_by_label("Пароль").fill(password)
    pg.get_by_role("button", name="Войти", exact=True).click()


def open_accounts(pg):
    pg.get_by_role("tab", name="Учётные записи").click()
    pg.locator(".acc-table").first.wait_for(timeout=5000)


def create_form(pg, name, login, password, admin=False):
    f = pg.locator(".acc-create")
    f.locator(".login-field input[type=text]").nth(0).fill(name)
    f.locator(".login-field input[type=text]").nth(1).fill(login)
    f.locator("input[type=password]").fill(password)
    box = f.locator("input[type=checkbox]")
    if box.is_checked() != admin:
        box.click()
    f.get_by_role("button", name="Создать").click()


def user(api, login):
    return next(u for u in api.users if u["login"] == login)


with sync_playwright() as pw:
    browser = pw.chromium.launch()

    # =============================================== 1. Кто вошёл: имя, смена пароля, вкладка администратора
    api = FakeApi()
    c, pg, errs = open_context(browser, api, ADMIN_ID)
    pg.get_by_text("Главный Админ").wait_for(timeout=5000)
    check("после перезагрузки страницы имя берётся у сервера (/auth/me): «Главный Админ» в шапке",
          pg.locator(".topbar-user").inner_text() == "Главный Админ")
    check("у администратора есть «Сменить пароль» и вкладка «Учётные записи»",
          pg.get_by_role("button", name="Сменить пароль").count() == 1 and pg.get_by_role("tab", name="Учётные записи").count() == 1)
    c.close()

    api = FakeApi()
    c, pg, errs = open_context(browser, api, DISPATCHER_ID)
    pg.get_by_text("Дмитрий Диспетчер").wait_for(timeout=5000)
    check("у обычного диспетчера вкладки «Учётные записи» НЕТ, а «Сменить пароль» есть",
          pg.get_by_role("tab", name="Учётные записи").count() == 0 and pg.get_by_role("button", name="Сменить пароль").count() == 1)
    check("интерфейс обычного диспетчера не обращается ни к /dispatchers, ни к /audit",
          not [x for x in api.log if x[1].startswith("/dispatchers") or x[1].startswith("/audit")])
    status, body = raw(pg, "GET", "/dispatchers")
    check("а если обратиться к /dispatchers в обход интерфейса — сервер говорит 403 forbidden_admin",
          status == 403 and body["detail"]["code"] == "forbidden_admin", (status, body))
    status, body = raw(pg, "GET", "/audit")
    check("так же и журнал (/audit) закрыт для обычного диспетчера", status == 403, (status, body))
    status, body = raw(pg, "POST", "/dispatchers", {"login": "evil", "full_name": "X", "password": "very-long-password-1"})
    check("создать запись обычный диспетчер не может (403), и записи не появилось",
          status == 403 and not [u for u in api.users if u["login"] == "evil"], (status, body))
    c.close()

    # =============================================== 2. Администратор: список, создание, ошибки
    api = FakeApi()
    c, pg, errs = open_context(browser, api, ADMIN_ID)
    open_accounts(pg)
    check("список: две записи, у СВОЕЙ — пометка «(вы)»",
          pg.locator("tr[data-login]").count() == 2 and "(вы)" in pg.locator("tr[data-login='boss']").inner_text())
    check("у своей строки нет «Отключить» и «Сделать диспетчером», у чужой — есть",
          pg.locator("tr[data-login='boss']").get_by_role("button", name="Отключить").count() == 0
          and pg.locator("tr[data-login='boss']").get_by_role("button", name="Сделать диспетчером").count() == 0
          and pg.locator("tr[data-login='dima']").get_by_role("button", name="Отключить").count() == 1)
    check("«Создать» неактивна, пока форма пуста", pg.locator(".acc-create").get_by_role("button", name="Создать").is_disabled())

    create_form(pg, "Ольга Новая", "olga", "olga-e2e-pass-1")
    pg.locator("tr[data-login='olga']").wait_for(timeout=5000)
    check("создана запись olga: роль «Диспетчер», статус «Включена», сообщение об успехе",
          "Диспетчер" in pg.locator("tr[data-login='olga']").inner_text() and "Включена" in pg.locator("tr[data-login='olga']").inner_text()
          and pg.locator(".login-notice", has_text="Учётная запись создана").count() == 1)
    check("форма очищена после создания", pg.locator(".acc-create input[type=password]").input_value() == "")
    check("пароль хранится только хешем (scrypt), открытого пароля у сервера нет",
          user(api, "olga")["password_hash"].startswith("scrypt$") and "olga-e2e-pass-1" not in json.dumps(api.users, default=str))
    check("в журнале: «Создал(а) учётную запись» с логином и ролью, имя автора — «Главный Админ»",
          pg.locator(".acc-table").nth(1).locator("tr", has_text="Создал(а) учётную запись").inner_text().count("Главный Админ") == 1
          and "olga · диспетчер" in pg.locator(".acc-table").nth(1).inner_text())

    create_form(pg, "Другая Ольга", "olga", "another-pass-12345")
    pg.locator(".acc-create .login-error").wait_for(timeout=5000)
    check("занятый логин → «Такой логин уже занят.» у формы, новой строки нет",
          pg.locator(".acc-create .login-error").inner_text() == "Такой логин уже занят." and pg.locator("tr[data-login]").count() == 3)
    create_form(pg, "Слабый", "weak1", "short")
    pg.wait_for_function("() => document.querySelector('.acc-create .login-error')?.textContent.includes('короче')", timeout=5000)
    check("короткий пароль → «Пароль короче 10 символов.» (правило настоящего сервера)", "weak1" not in [u["login"] for u in api.users])
    create_form(pg, "Заготовка", "stub1", "change-me-please")
    pg.wait_for_function("() => document.querySelector('.acc-create .login-error')?.textContent.includes('заготовку')", timeout=5000)
    check("пароль-заготовка отвергнут", "stub1" not in [u["login"] for u in api.users])
    create_form(pg, "Кривой", "Bad Login!", "long-enough-pass-1")
    pg.wait_for_function("() => document.querySelector('.acc-create .login-error')?.textContent.includes('Логин:')", timeout=5000)
    check("кривой логин отвергнут", len([u for u in api.users if u["login"] == "Bad Login!"]) == 0)
    create_form(pg, "Совпадает", "same-pw-login", "same-pw-login")
    pg.wait_for_function("() => document.querySelector('.acc-create .login-error')?.textContent.includes('совпадать')", timeout=5000)
    check("пароль, равный логину, отвергнут", "same-pw-login" not in [u["login"] for u in api.users])

    # =============================================== 3. Защита от самоблокировки
    status, body = raw(pg, "PATCH", f"/dispatchers/{ADMIN_ID}", {"is_active": False})
    check("отключить САМОГО СЕБЯ в обход интерфейса — 409 cannot_modify_self, запись цела",
          status == 409 and body["detail"]["code"] == "cannot_modify_self" and user(api, "boss")["is_active"], (status, body))
    status, body = raw(pg, "PATCH", f"/dispatchers/{ADMIN_ID}", {"is_admin": False})
    check("разжаловать себя — 409", status == 409 and user(api, "boss")["role"] == "admin", (status, body))
    status, body = raw(pg, "PATCH", "/dispatchers/00000000-0000-4000-8000-00000000dead", {"is_active": False})
    check("несуществующая запись — 404", status == 404, (status, body))

    # =============================================== 4. Отключение действует НЕМЕДЛЕННО
    olga_id = user(api, "olga")["id"]
    c2, pg2, errs2 = open_context(browser, api, olga_id)
    check("olga вошла (токен с её id) и видит доску", pg2.locator(".order-row").count() > 0)
    pg.locator("tr[data-login='olga']").get_by_role("button", name="Отключить").click()
    pg.locator("tr[data-login='olga']", has_text="Отключена").wait_for(timeout=5000)
    check("после «Отключить» строка olga: «Отключена», кнопка сменилась на «Включить»",
          pg.locator("tr[data-login='olga']").get_by_role("button", name="Включить").count() == 1)
    pg2.reload()
    pg2.get_by_label("Пароль").wait_for(timeout=8000)
    check("olga со СТАРЫМ токеном (не истёк!) выброшена на вход с пояснением «учётная запись отключена»",
          pg2.locator(".login-card").count() == 1 and pg2.locator(".login-notice", has_text="отключена").count() == 1
          and pg2.locator(".order-row").count() == 0)
    check("токена в sessionStorage не осталось", pg2.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')") is None)
    login_form(pg2, "olga", "olga-e2e-pass-1")
    pg2.locator(".login-error").wait_for(timeout=5000)
    check("а войти заново отключённая запись не может: «Учётная запись отключена»",
          "отключена" in pg2.locator(".login-error").inner_text() and pg2.locator(".order-row").count() == 0, pg2.locator(".login-error").inner_text())
    c2.close()

    pg.locator("tr[data-login='olga']").get_by_role("button", name="Включить").click()
    pg.locator("tr[data-login='olga']", has_text="Включена").wait_for(timeout=5000)
    c3, pg3, errs3 = open_context(browser, api, anon=True)
    pg3.get_by_label("Пароль").wait_for(timeout=5000)
    login_form(pg3, "olga", "olga-e2e-pass-1")
    pg3.wait_for_selector(".order-row", timeout=6000)
    check("после «Включить» olga входит прежним паролем", pg3.locator(".topbar-user").inner_text() == "Ольга Новая")
    check("повторное включение не воскресило бы старый токен: sessionStorage теперь с НОВЫМ токеном после входа", pg3.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')") is not None)
    c3.close()

    # =============================================== 5. Роль, сброс пароля
    pg.locator("tr[data-login='olga']").get_by_role("button", name="Сделать администратором").click()
    pg.locator("tr[data-login='olga']", has_text="Администратор").wait_for(timeout=5000)
    check("olga сделана администратором", user(api, "olga")["role"] == "admin")
    pg.locator("tr[data-login='olga']").get_by_role("button", name="Сделать диспетчером").click()
    pg.locator("tr[data-login='olga']", has_text="Диспетчер").wait_for(timeout=5000)
    check("и снова диспетчером", user(api, "olga")["role"] == "dispatcher")

    create_form(pg, "Админ Второй", "admin2", "admin2-e2e-pass-1", admin=True)
    pg.locator("tr[data-login='admin2']").wait_for(timeout=5000)
    check("флажок «Администратор» при создании действует: в строке «Администратор», на сервере роль admin",
          "Администратор" in pg.locator("tr[data-login='admin2']").inner_text() and user(api, "admin2")["role"] == "admin")

    # медленный ответ на СТАРЫЙ запрос списка не должен затереть более свежий список
    api.hold_accounts = 1
    pg.get_by_role("button", name="Обновить").first.click()          # запрос A «повиснет» (в нём — список без новой записи)
    pg.wait_for_timeout(200)
    create_form(pg, "Свежая Запись", "fresh1", "fresh1-e2e-pass-1")
    pg.locator("tr[data-login='fresh1']").wait_for(timeout=5000)
    rows_before = pg.locator("tr[data-login]").count()
    check("отпущенный СТАРЫЙ ответ (без записи fresh1) не затирает свежий список: запись fresh1 на месте",
          lib.release_held(api) == 1 and (pg.wait_for_timeout(300) or True) and pg.locator("tr[data-login='fresh1']").count() == 1
          and pg.locator("tr[data-login]").count() == rows_before)

    c4, pg4, errs4 = open_context(browser, api, DISPATCHER_ID)
    pg.locator("tr[data-login='dima']").get_by_role("button", name="Сбросить пароль").click()
    pg.locator("tr[data-login='dima'] .acc-reset input").fill("short")
    pg.locator("tr[data-login='dima'] .acc-reset").get_by_role("button", name="Задать").click()
    pg.locator("tr[data-login='dima'] .acc-reset .login-error").wait_for(timeout=5000)
    check("слабый новый пароль при сбросе отвергнут, поле осталось открытым",
          "короче" in pg.locator("tr[data-login='dima'] .acc-reset .login-error").inner_text() and pg.locator("tr[data-login='dima'] .acc-reset").count() == 1)
    pg.locator("tr[data-login='dima'] .acc-reset input").fill("dima-new-pass-2026")
    pg.locator("tr[data-login='dima'] .acc-reset").get_by_role("button", name="Задать").click()
    pg.locator(".login-notice", has_text="Пароль задан").wait_for(timeout=5000)
    check("сброс пароля: сообщение, поле закрылось", pg.locator("tr[data-login='dima'] .acc-reset").count() == 0)
    pg4.reload()
    pg4.get_by_label("Пароль").wait_for(timeout=8000)
    check("сессия dima завершена сбросом пароля: он на экране входа с пояснением «сессия завершена»",
          pg4.locator(".login-notice", has_text="Сессия завершена").count() == 1 and pg4.locator(".order-row").count() == 0)
    login_form(pg4, "dima", PASSWORD)
    pg4.locator(".login-error").wait_for(timeout=5000)
    check("СТАРЫЙ пароль dima больше не подходит", pg4.locator(".login-error").inner_text() == "Неверный логин или пароль.")
    login_form(pg4, "dima", "dima-new-pass-2026")
    pg4.wait_for_selector(".order-row", timeout=6000)
    check("а новый — подходит, и интерфейс работает", pg4.locator(".topbar-user").inner_text() == "Дмитрий Диспетчер")
    c4.close()

    # =============================================== 6. Журнал: кто что сделал, секретов в нём нет
    pg.get_by_role("button", name="Обновить").first.click()
    pg.wait_for_timeout(300)
    log = pg.locator(".acc-table").nth(1).inner_text()
    check("в журнале: вход dima, сброс пароля, отключение/включение, смена роли — с именами авторов",
          all(x in log for x in ("Вход", "Сбросил(а) пароль", "Изменил(а) учётную запись", "отключена", "включена", "теперь администратор", "Главный Админ", "Дмитрий Диспетчер")), log[:300])
    dump = json.dumps(api.audit, ensure_ascii=False) + pg.locator("body").inner_text()
    check("в журнале и на экране нет ни одного пароля, хеша и токена",
          not any(x in dump for x in ("olga-e2e-pass-1", "dima-new-pass-2026", "another-pass", "scrypt$", PASSWORD, ADMIN_PASSWORD)))
    check("журнал отдаётся новыми сверху", [e["id"] for e in raw(pg, "GET", "/audit?limit=50")[1]] == sorted([e["id"] for e in api.audit], reverse=True))
    check("ограничение limit действует", len(raw(pg, "GET", "/audit?limit=2")[1]) == 2)
    check("ошибок JS нет (администратор)", not errs, str(errs))
    c.close()

    # =============================================== 7. Смена своего пароля
    api = FakeApi()
    c, pg, errs = open_context(browser, api, DISPATCHER_ID)
    old_token = pg.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')")
    pg.get_by_role("button", name="Сменить пароль").click()
    dlg = pg.get_by_role("dialog")
    dlg.wait_for(timeout=3000)
    check("диалог: три поля, «Сменить пароль» неактивна, пока не заполнены", dlg.locator("input[type=password]").count() == 3
          and dlg.get_by_role("button", name="Сменить пароль").is_disabled())

    def fill_dialog(cur, new, rep):
        dlg.locator("input[type=password]").nth(0).fill(cur)
        dlg.locator("input[type=password]").nth(1).fill(new)
        dlg.locator("input[type=password]").nth(2).fill(rep)
        dlg.get_by_role("button", name="Сменить пароль").click()

    fill_dialog(PASSWORD, "brand-new-pass-1", "other-pass-123")
    dlg.locator(".login-error").wait_for(timeout=3000)
    check("повтор не совпал → сообщение, на сервер ничего не ушло", "не совпадают" in dlg.locator(".login-error").inner_text()
          and not [x for x in api.log if x[1] == "/auth/change-password"])
    fill_dialog(PASSWORD, "short", "short")
    check("слишком короткий → «короче 10 символов» без запроса", "короче 10" in dlg.locator(".login-error").inner_text()
          and not [x for x in api.log if x[1] == "/auth/change-password"])
    fill_dialog("совсем-не-тот-пароль", "brand-new-pass-1", "brand-new-pass-1")
    pg.wait_for_function("() => document.querySelector('[role=dialog] .login-error')?.textContent.includes('неверен')", timeout=5000)
    check("неверный ПРЕЖНИЙ пароль → «Прежний пароль неверен.», человек остался в системе (ответ 403, а не 401)",
          pg.get_by_role("dialog").count() == 1 and pg.locator(".login-card").count() == 0
          and pg.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')") == old_token)
    fill_dialog(PASSWORD, PASSWORD, PASSWORD)
    pg.wait_for_function("() => document.querySelector('[role=dialog] .login-error')?.textContent.includes('отличаться')", timeout=5000)
    check("новый пароль, равный прежнему, отвергнут: пароль на сервере прежний, токен прежний",
          lib.verify_password(user(api, "dima")["password_hash"], PASSWORD) and pg.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')") == old_token)
    fill_dialog(PASSWORD, "brand-new-pass-1", "brand-new-pass-1")
    pg.locator("[role=dialog] .login-notice").wait_for(timeout=5000)
    new_token = pg.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')")
    check("пароль изменён: сообщение, а токен в sessionStorage — НОВЫЙ", new_token and new_token != old_token)
    pg.get_by_role("button", name="Закрыть").click()
    pg.get_by_role("button", name="Выйти").wait_for()
    pg.reload()
    pg.wait_for_selector(".order-row", timeout=6000)
    check("после смены пароля и перезагрузки человек остался в системе (его токен остался действующим)",
          pg.locator(".login-card").count() == 0 and pg.locator(".topbar-user").inner_text() == "Дмитрий Диспетчер")
    c5 = browser.new_context(timezone_id="Asia/Tashkent", locale="ru-RU")
    pg5 = c5.new_page()
    # токен кладётся ОДИН раз (маркер): иначе после выхода и перезагрузки он «воскресал» бы при каждой загрузке
    pg5.add_init_script(f"if (!sessionStorage.getItem('e2e-seeded')) {{ sessionStorage.setItem('{TOKEN_KEY}', '{old_token}'); sessionStorage.setItem('e2e-seeded', '1'); }}")
    install_routes(pg5, api)
    pg5.goto(API + "/")
    pg5.get_by_label("Пароль").wait_for(timeout=8000)
    check("СТАРЫЙ токен (другое устройство) после смены пароля отозван: вход с пояснением «сессия завершена»",
          pg5.locator(".login-notice", has_text="Сессия завершена").count() == 1)
    c5.close()
    pw_audit = [e for e in api.audit if e["action"] == "password_changed"]
    check("смена пароля записана в журнал один раз, без пароля в подробностях", len(pw_audit) == 1 and pw_audit[0]["detail"] is None)
    check("ошибок JS нет (диспетчер)", not errs, str(errs))
    c.close()

    # =============================================== 8. Перебор пароля смены: лимит по записи
    api = FakeApi()
    api.pw_throttle = LoginThrottle(max_failures=3, window_s=100)
    c, pg, errs = open_context(browser, api, DISPATCHER_ID)
    for _ in range(3):
        status, body = raw(pg, "POST", "/auth/change-password", {"current_password": "nope", "new_password": "valid-new-pass-1"})
        assert status == 403
    status, body = raw(pg, "POST", "/auth/change-password", {"current_password": PASSWORD, "new_password": "valid-new-pass-1"})
    check("после трёх неверных «прежних» паролей даже верный не принимается: 429 с временем ожидания",
          status == 429 and body["detail"]["retry_after_s"] >= 1 and user(api, "dima")["password_hash"] != "", (status, body))
    c.close()

    # =============================================== 9. Первый администратор: логин admin + пароль из .env — один раз
    api = FakeApi()
    api.users = []                                         # свежая установка: записей нет вообще
    c, pg, errs = open_context(browser, api, anon=True)
    pg.get_by_label("Пароль").wait_for(timeout=5000)
    login_form(pg, "admin", "не-тот-пароль-из-env")
    pg.locator(".login-error").wait_for(timeout=5000)
    check("свежая установка: неверный пароль из .env не создаёт администратора", api.users == [])
    login_form(pg, "dima", BOOTSTRAP_PASSWORD)
    pg.wait_for_function("() => document.querySelector('.login-error')?.textContent.includes('Неверный')", timeout=5000)
    check("пароль из .env годится ТОЛЬКО для логина admin, не для чужого", api.users == [])
    login_form(pg, "admin", BOOTSTRAP_PASSWORD)
    pg.wait_for_selector(".order-row", timeout=6000)
    check("логин admin + DISPATCHER_PASSWORD создаёт первого администратора и пускает",
          len(api.users) == 1 and api.users[0]["role"] == "admin" and pg.get_by_role("tab", name="Учётные записи").count() == 1)
    check("пароль первого администратора хранится хешем", api.users[0]["password_hash"].startswith("scrypt$"))
    pg.get_by_role("button", name="Выйти").click()
    pg.get_by_label("Пароль").wait_for(timeout=5000)
    login_form(pg, "admin", BOOTSTRAP_PASSWORD)
    pg.wait_for_selector(".order-row", timeout=6000)
    check("и входит им же (пароль из .env стал паролем этой записи)", len(api.users) == 1)
    api.users[0]["password_hash"] = lib.hash_password("changed-in-app-1234")      # администратор сменил пароль в приложении
    pg.get_by_role("button", name="Выйти").click()
    pg.get_by_label("Пароль").wait_for(timeout=5000)
    login_form(pg, "admin", BOOTSTRAP_PASSWORD)
    pg.locator(".login-error").wait_for(timeout=5000)
    check("после смены пароля пароль из .env для входа БОЛЬШЕ не годится (пока есть включённый администратор)",
          pg.locator(".order-row").count() == 0 and "Неверный логин" in pg.locator(".login-error").inner_text())
    api.users[0]["is_active"] = False                       # все администраторы потеряны: запись отключили в базе
    login_form(pg, "admin", BOOTSTRAP_PASSWORD)
    pg.wait_for_selector(".order-row", timeout=6000)
    check("восстановление: администратор отключён → пароль из .env снова включает запись admin и возвращает ей этот пароль",
          api.users[0]["is_active"] and len(api.users) == 1)
    c.close()

    # =============================================== 10. Запомненный логин, перевод, ошибок JS нет
    api = FakeApi()
    c, pg, errs = open_context(browser, api, anon=True)
    pg.get_by_label("Пароль").wait_for(timeout=5000)
    check("поле логина — username, пароля — current-password (менеджер паролей браузера)",
          pg.get_by_label("Логин").get_attribute("autocomplete") == "username" and pg.get_by_label("Пароль").get_attribute("autocomplete") == "current-password")
    login_form(pg, "  DIMA  ", PASSWORD)
    pg.wait_for_selector(".order-row", timeout=6000)
    check("логин вводится в любом регистре и с пробелами по краям", pg.locator(".topbar-user").inner_text() == "Дмитрий Диспетчер")
    check("после входа через форму имя известно из ответа входа — лишнего запроса /auth/me нет",
          not [x for x in api.log if x[1] == "/auth/me"], str([x[1] for x in api.log]))
    check("последний логин запомнен (не пароль)", pg.evaluate("localStorage.getItem('logist-dispatcher-login')") == "DIMA"
          and "dima-e2e-pass-1" not in pg.evaluate("JSON.stringify(Object.assign({}, localStorage))"))
    pg.get_by_role("button", name="Выйти").click()
    pg.get_by_label("Пароль").wait_for(timeout=5000)
    check("после выхода поле логина уже заполнено", pg.get_by_label("Логин").input_value() == "DIMA")
    c.close()

    api = FakeApi()
    c, pg, errs = open_context(browser, api, ADMIN_ID)
    pg.locator(".lang-btn", has_text="EN").click()
    pg.get_by_role("tab", name="Accounts").click()
    pg.locator(".acc-table").first.wait_for(timeout=5000)
    create_form_en = pg.locator(".acc-create")
    create_form_en.locator(".login-field input[type=text]").nth(0).fill("Dima Two")
    create_form_en.locator(".login-field input[type=text]").nth(1).fill("dima")
    create_form_en.locator("input[type=password]").fill("long-enough-pass-1")
    create_form_en.get_by_role("button", name="Create").click()
    pg.locator(".acc-create .login-error").wait_for(timeout=5000)
    check("[EN] занятый логин → английский текст, без русского текста сервера",
          pg.locator(".acc-create .login-error").inner_text() == "That username is already taken."
          and "Такой логин" not in pg.locator("body").inner_text())
    check("[EN] заголовки и журнал на английском", pg.get_by_role("heading", name="Dispatcher accounts").count() == 1
          and pg.get_by_role("heading", name="Activity log").count() == 1)
    pg.locator(".lang-btn", has_text="O'Z").click()
    check("[UZ] тот же экран на узбекском, а введённое в форму не потеряно при смене языка",
          pg.get_by_role("heading", name="Dispetcherlar hisoblari").count() == 1
          and pg.locator(".acc-create .login-field input[type=text]").nth(0).input_value() == "Dima Two")
    check("ошибок JS нет (перевод)", not errs, str(errs))
    c.close()

    browser.close()

sys.exit(lib.summary())
