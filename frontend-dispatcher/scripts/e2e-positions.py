"""
Браузерная проверка вкладки «На рейсе» (где сейчас водители): настоящий Chromium, настоящий собранный код приложения,
подмена backend в памяти (стенд e2e_crud_lib.py).

Подмена строит строки НАСТОЯЩЕЙ present_position из backend (app/services/positions.py): ярлык «на связи / давно не
обновлялась / связи нет», возраст, скорость в км/ч и ссылка на карту посчитаны серверным кодом, а не придуманы. Поэтому
проверяется согласие интерфейса с сервером: например, что точка двухчасовой давности в интерфейсе названа «связи нет».

Часы страницы (page.clock) нужны, чтобы проверить автообновление раз в 15 секунд без реального ожидания.

Что НЕ проверяется: SQL приёма и выдачи позиций (нет Postgres), настоящий приём позиции с телефона и работа при
погашенном экране (см. e2e-position.py у приложения водителя и README), карта (есть только ссылка на OpenStreetMap).

Запуск: python3 scripts/e2e-positions.py
"""
from e2e_crud_lib import *  # noqa: F401,F403,E402
import e2e_crud_lib as lib  # noqa: E402

POLL_MS = 15000


def wait_until(page, pred, timeout_ms=4000, step=100):
    waited = 0
    while waited <= timeout_ms:
        if pred():
            return True
        page.wait_for_timeout(step)
        waited += step
    return False


def fresh(browser, api, network_down=False, clock=False):
    c = make_context(browser)
    pg = c.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and "favicon" not in m.text
          and "status of 500" not in m.text and "Failed to load resource" not in m.text else None)
    install_routes(pg, api)
    if clock:
        pg.clock.install()
    if network_down:
        api.network_down = True
    pg.goto(API + "/")
    pg.wait_for_selector(".order-row", timeout=6000)
    return c, pg, errs


def open_positions(pg):
    pg.get_by_role("tab", name="На рейсе").click()
    pg.locator(".positions-panel").wait_for()


def row(pg, plate):
    return pg.locator(".positions-table tbody tr", has_text=plate)


with sync_playwright() as pw:
    browser = pw.chromium.launch()

    # =============================================== 1. Вкладка есть, доска планирования не теряется
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    check("в шапке три вкладки: Планирование, Отчёты, На рейсе", pg.get_by_role("tab", name="На рейсе").count() == 1 and pg.locator(".view-btn").count() == 3)
    pg.locator(".order-row").first.click()
    selected = pg.locator(".order-row.selected").count()
    check("перед переключением на доске выбран заказ", selected >= 1)
    open_positions(pg)
    pg.locator(".positions-table").wait_for()
    check("«На рейсе»: доски и полосы статистики нет, вкладка выбрана",
          pg.locator(".board").count() == 0 and pg.locator(".stats").count() == 0
          and pg.get_by_role("tab", name="На рейсе").get_attribute("aria-selected") == "true")
    check("запрос позиций ушёл", api.position_gets >= 1)
    pg.get_by_role("tab", name="Планирование").click()
    pg.locator(".order-row").first.wait_for()
    check("вернулись на доску: выбранные заказы не потерялись", pg.locator(".order-row.selected").count() == selected)
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 2. Содержимое: свежесть, возраст, скорость, координаты, карта
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    open_positions(pg)
    pg.locator(".positions-table").wait_for()
    check("по строке на каждый идущий рейс (4)", pg.locator(".positions-table tbody tr").count() == 4)
    live = row(pg, "01 A 123 BC").inner_text()
    check("точка 45 секунд назад: «на связи», возраст, скорость 72 км/ч (20 м/с), координаты, точность",
          all(x in live for x in ("Азиз Каримов", "на связи", "45 с назад", "72 км/ч", "41.31108, 69.24056", "±12 м")), live)
    stale = row(pg, "10 B 777 KL").inner_text()
    check("точка 10 минут назад: «давно не обновлялась», «10 мин назад», скорость и точность неизвестны (прочерк, не 0)",
          "давно не обновлялась" in stale and "10 мин назад" in stale and "км/ч" not in stale and "±" not in stale and "—" in stale, stale)
    lost = row(pg, "20 C 555 MN").inner_text()
    check("точка 2 часа назад: «связи нет», «2 ч 01 мин назад» — старая точка не выдана за текущую; стоит: 0 км/ч",
          "связи нет" in lost and "2 ч 01 мин назад" in lost and "0 км/ч" in lost, lost)
    none = row(pg, "30 D 000 OP").inner_text()
    check("водитель без позиции: явное «позиции пока нет», координат и ссылки нет", "позиции пока нет" in none and row(pg, "30 D 000 OP").locator("a").count() == 0, none)
    check("ярлыки свежести окрашены по классам (live/stale/lost/none)",
          all(pg.locator(f".fresh-badge.{k}").count() == 1 for k in ("live", "stale", "lost", "none")))
    links = pg.locator(".positions-table a")
    check("ссылки на карту: у трёх позиций, в новой вкладке и без доступа к окну диспетчера (noopener)",
          links.count() == 3 and all(links.nth(i).get_attribute("target") == "_blank" and "noopener" in links.nth(i).get_attribute("rel") for i in range(3)))
    href = row(pg, "01 A 123 BC").locator("a").get_attribute("href")
    check("ссылка ведёт на ТОЧКУ этого водителя (координаты в адресе совпадают)", "mlat=41.311081" in href and "mlon=69.240562" in href and href.startswith("https://www.openstreetmap.org/"), href)
    check("пояснение: обновляется само, при погашенном экране может не обновляться, истории нет",
          "каждые 15 секунд" in pg.locator(".positions-note").inner_text() and "истории передвижений нет" in pg.locator(".positions-note").inner_text())
    check("«Обновлено» показано", "Обновлено" in pg.locator(".positions-tools").inner_text())
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 3. Автообновление раз в 15 секунд; пока вкладка закрыта — не опрашиваем
    api = FakeApi()
    c, pg, errs = fresh(browser, api, clock=True)
    open_positions(pg)
    pg.locator(".positions-table").wait_for()
    n = api.position_gets
    api.position_fixture[0]["pos"]["age_s"] = 130          # за это время точка «постарела»: больше 2 минут
    pg.clock.fast_forward(POLL_MS + 500)
    check("через 15 секунд список перечитан сам (без нажатий)", wait_until(pg, lambda: api.position_gets == n + 1))
    check("и точка в таблице сменила ярлык: «на связи» → «давно не обновлялась» (2 мин 10 с — уже не «на связи»)",
          wait_until(pg, lambda: "давно не обновлялась" in row(pg, "01 A 123 BC").inner_text()) and "2 мин назад" in row(pg, "01 A 123 BC").inner_text(), row(pg, "01 A 123 BC").inner_text())
    pg.clock.fast_forward(POLL_MS)
    check("ещё через 15 секунд — ещё одно обновление", wait_until(pg, lambda: api.position_gets == n + 2))
    pg.get_by_role("tab", name="Планирование").click()
    pg.locator(".order-row").first.wait_for()
    m = api.position_gets
    pg.clock.fast_forward(POLL_MS * 3)
    pg.wait_for_timeout(600)
    check("ушли с вкладки — опрос позиций прекращён (нет лишних запросов, пока раздел закрыт)", api.position_gets == m, f"{m} → {api.position_gets}")
    c.close()

    # =============================================== 4. Кнопка «Обновить»
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    open_positions(pg)
    pg.locator(".positions-table").wait_for()
    n = api.position_gets
    api.position_fixture[3]["pos"] = {"age_s": 5, "lat": 41.0, "lon": 69.0, "accuracy_m": 8.0, "speed_mps": 10.0, "heading_deg": 0.0}   # у «нового» водителя появилась позиция
    pg.get_by_role("button", name="Обновить").click()
    check("«Обновить» перечитала список", wait_until(pg, lambda: api.position_gets == n + 1))
    check("у водителя, у которого не было позиции, она появилась: «на связи», 36 км/ч", wait_until(pg, lambda: "на связи" in row(pg, "30 D 000 OP").inner_text()) and "36 км/ч" in row(pg, "30 D 000 OP").inner_text())
    api.hold_positions = 1
    pg.get_by_role("button", name="Обновить").click()
    check("обновление «повисло»", wait_until(pg, lambda: len(api.held) == 1))
    check("пока новый список грузится, прежняя таблица остаётся на экране (не мигает индикатором)",
          pg.locator(".positions-table").count() == 1 and "Загружаю" not in pg.locator(".positions-panel").inner_text())
    release_held(api)
    c.close()

    # =============================================== 5. Ошибки: 500, нет связи, восстановление
    api = FakeApi()
    api.positions_fail = 99
    c, pg, errs = fresh(browser, api)
    open_positions(pg)
    pg.locator(".positions-panel .panel-error").wait_for()
    check("сервер ответил 500: понятное сообщение и «Повторить», а не пустота", "Не удалось загрузить позиции" in pg.locator(".positions-panel .panel-error").inner_text()
          and pg.get_by_role("button", name="Повторить").count() == 1)
    api.positions_fail = 0
    pg.get_by_role("button", name="Повторить").click()
    pg.locator(".positions-table").wait_for()
    check("«Повторить» — таблица появилась", pg.locator(".positions-table tbody tr").count() == 4)
    api.network_down = True
    pg.get_by_role("button", name="Обновить").click()
    pg.locator(".positions-panel .panel-error").wait_for()
    check("нет связи: сказано «Нет связи с сервером», а прежняя таблица УБРАНА (устаревшие позиции вводили бы в заблуждение)",
          "Нет связи с сервером" in pg.locator(".positions-panel .panel-error").inner_text() and pg.locator(".positions-table").count() == 0)
    api.network_down = False
    pg.get_by_role("button", name="Повторить").click()
    pg.locator(".positions-table").wait_for()
    check("связь вернулась → таблица снова на месте", pg.locator(".positions-table tbody tr").count() == 4)
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 6. Гонка ответов: медленный старый ответ не затирает свежий
    api = FakeApi()
    api.hold_positions = 99                      # все ранние запросы (при открытии вкладки; в dev-сборке их два из-за StrictMode) «повиснут»
    c, pg, errs = fresh(browser, api)
    open_positions(pg)
    check("первые ответы «зависли» — виден индикатор загрузки", wait_until(pg, lambda: len(api.held) >= 1) and "Загружаю" in pg.locator(".positions-panel").inner_text())
    api.hold_positions = 0                       # а следующий запрос пройдёт сразу
    api.position_fixture[0]["pos"]["age_s"] = 1000    # к моменту этого запроса точка уже «потеряна»
    pg.get_by_role("button", name="Обновить").click()
    check("второй (свежий) ответ показан: у первого водителя «связи нет»", wait_until(pg, lambda: "связи нет" in row(pg, "01 A 123 BC").inner_text()))
    release_held(api)                                  # приходит ПЕРВЫЙ ответ, со старыми данными («на связи»)
    pg.wait_for_timeout(700)
    check("опоздавший старый ответ выброшен: у первого водителя по-прежнему «связи нет», а не «на связи»",
          "связи нет" in row(pg, "01 A 123 BC").inner_text() and "на связи" not in row(pg, "01 A 123 BC").inner_text())
    c.close()

    # =============================================== 7. Нет идущих рейсов
    api = FakeApi()
    api.position_fixture = []
    c, pg, errs = fresh(browser, api)
    open_positions(pg)
    pg.locator(".positions-panel .alerts-empty").wait_for()
    check("нет идущих рейсов → «Сейчас нет идущих рейсов», таблицы нет", "Сейчас нет идущих рейсов" in pg.locator(".positions-panel").inner_text() and pg.locator(".positions-table").count() == 0)
    c.close()

    # =============================================== 8. Языки
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    open_positions(pg)
    pg.locator(".positions-table").wait_for()
    pg.get_by_role("radio", name="EN").click()
    pg.wait_for_function("document.querySelector('.positions-panel').innerText.includes('Drivers on the road')")
    t = pg.locator(".positions-panel").inner_text()
    check("EN: ярлыки, возраст, скорость и ссылка на английском", all(x in t for x in ("live", "45 s ago", "72 km/h", "Open on map", "no position yet", "no signal")) and "на связи" not in t, t[:400])
    check("EN: вкладка называется «On the road»", pg.get_by_role("tab", name="On the road").count() == 1)
    pg.get_by_role("radio", name="O'Z").click()
    pg.wait_for_function("document.querySelector('.positions-panel').innerText.includes('Reysdagi haydovchilar')")
    t = pg.locator(".positions-panel").inner_text()
    check("UZ: переведено, без русского и английского в таблице", "aloqada" in t and "на связи" not in t and "live" not in t)
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 9. Демо-режим: вкладок нет
    api = FakeApi()
    c, pg, errs = fresh(browser, api, network_down=True)
    check("backend недоступен → демо-режим: ни «На рейсе», ни других вкладок нет (показывать нечего)", pg.locator(".view-switch").count() == 0 and pg.get_by_role("tab", name="На рейсе").count() == 0)
    c.close()

    browser.close()

sys.exit(lib.summary())
