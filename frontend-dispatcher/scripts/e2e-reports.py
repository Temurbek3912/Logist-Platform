"""
Браузерная проверка раздела «Отчёты» диспетчерского интерфейса: настоящий Chromium кликает по настоящему
собранному приложению, а backend подменён в памяти (стенд e2e_crud_lib.py).

Важное свойство подмены для этих сценариев: отчёты ей строит НАСТОЯЩИЙ сервис backend
(app/services/reports.py — вердикты «в окне / после окна», нарушения РТО), а не придуманный ответ. Поэтому здесь
проверяется согласие интерфейса с серверной логикой: что водитель, опоздавший по окну заказа, в интерфейсе
помечен «После окна», а превышение 4.5 часов вождения показано цифрами. Сам SQL роутера отчётов не проверяется
(нет Postgres) — см. backend-stack/backend/tests/test_reports.py.

Запуск: python3 scripts/e2e-reports.py
"""
from zoneinfo import ZoneInfo

from e2e_crud_lib import *  # noqa: F401,F403,E402
import e2e_crud_lib as lib  # noqa: E402

TASHKENT = ZoneInfo("Asia/Tashkent")  # часовой пояс контекста браузера (make_context): UTC+5


def hhmm(dt):
    """Как покажет интерфейс время из ответа сервера (UTC) в Ташкенте."""
    return dt.astimezone(TASHKENT).strftime("%H:%M")


def wait_until(page, pred, timeout_ms=4000, step=100):
    waited = 0
    while waited <= timeout_ms:
        if pred():
            return True
        page.wait_for_timeout(step)
        waited += step
    return False


def fresh(browser, api, network_down=False):
    c = make_context(browser)
    pg = c.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    # Преднамеренные ответы 404/500 от подмены браузер печатает как console.error — это не ошибка интерфейса.
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and "favicon" not in m.text
          and "status of 404" not in m.text and "status of 500" not in m.text and "Failed to load resource" not in m.text else None)
    install_routes(pg, api)
    if network_down:
        api.network_down = True
    pg.goto(API + "/")
    pg.wait_for_selector(".order-row", timeout=6000)
    return c, pg, errs


def open_reports(pg):
    pg.get_by_role("tab", name="Отчёты").click()
    pg.locator(".reports-board").wait_for()


def row(pg, plate):
    return pg.locator(".report-row", has_text=plate)


def detail_text(pg):
    return pg.locator(".report-detail").inner_text()


def list_gets(api):
    """Запросы списка отчётов (путь /reports/routes без id; параметры запроса в self.log не хранятся)."""
    return [p for m, p, b in api.log if m == "GET" and p == "/reports/routes"]


def detail_gets(api, rid):
    return [p for m, p, b in api.log if m == "GET" and p == f"/reports/routes/{rid}"]


with sync_playwright() as pw:
    browser = pw.chromium.launch()

    # =============================================== 1. Вкладки: «Планирование» ↔ «Отчёты», состояние доски не теряется
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    check("в реальном режиме есть переключатель разделов", pg.locator(".view-switch").count() == 1)
    check("по умолчанию открыто «Планирование» (выбрана ровно одна вкладка)",
          pg.get_by_role("tab", name="Планирование").get_attribute("aria-selected") == "true"
          and pg.get_by_role("tab", name="Отчёты").get_attribute("aria-selected") == "false")
    pg.locator(".order-row").first.click()
    selected_before = pg.locator(".order-row.selected").count()
    check("перед переключением на доске выбран заказ", selected_before >= 1, str(selected_before))
    open_reports(pg)
    pg.locator(".report-row").first.wait_for()
    check("в «Отчётах» доски планирования и полосы статистики нет",
          pg.locator(".board").count() == 0 and pg.locator(".order-row").count() == 0 and pg.locator(".stats").count() == 0)
    check("«Отчёты» — выбранная вкладка", pg.get_by_role("tab", name="Отчёты").get_attribute("aria-selected") == "true")
    check("список показывает три рейса", pg.locator(".report-row").count() == 3, str(pg.locator(".report-row").count()))
    pg.get_by_role("tab", name="Планирование").click()
    pg.locator(".order-row").first.wait_for()
    check("вернулись на доску: выбранные заказы не потерялись", pg.locator(".order-row.selected").count() == selected_before)
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 2. Список: сводка по строкам и фильтры
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    open_reports(pg)
    pg.locator(".report-row").first.wait_for()
    done = row(pg, "01 A 123 BC").inner_text()
    check("рейс с нарушениями: номер, водитель, статус и сводка (2 из 4 отмечено, 50% не позже окна, 1 после окна, 1 не получилось)",
          all(x in done for x in ("Азиз Каримов", "Завершён", "отмечено 2 из 4", "не позже окна: 50%", "после окна: 1", "не получилось: 1")), done)
    active = row(pg, "10 B 777 KL").inner_text()
    check("идущий рейс без отметок: нет процента, а просроченное окно засчитано в «после окна»",
          "Идёт" in active and "отмечено 0 из 2" in active and "не позже окна" not in active and "после окна: 1" in active, active)
    clean = row(pg, "20 C 555 MN").inner_text()
    check("рейс без претензий: 100% и ни «после окна», ни «не получилось»",
          "не позже окна: 100%" in clean and "после окна" not in clean and "не получилось" not in clean, clean)
    check("фильтр по умолчанию «Все»", pg.get_by_role("radio", name="Все").get_attribute("aria-checked") == "true")
    pg.get_by_role("radio", name="Идущие").click()
    pg.wait_for_function("document.querySelectorAll('.report-row').length === 1")
    check("«Идущие»: на сервер ушёл status=active, в списке один рейс", api.report_queries[-1] == "active"
          and row(pg, "10 B 777 KL").count() == 1, str(api.report_queries))
    pg.get_by_role("radio", name="Завершённые").click()
    pg.wait_for_function("document.querySelectorAll('.report-row').length === 2")
    check("«Завершённые»: status=completed, два рейса", api.report_queries[-1] == "completed" and row(pg, "10 B 777 KL").count() == 0, str(api.report_queries))
    pg.get_by_role("radio", name="Все").click()
    pg.wait_for_function("document.querySelectorAll('.report-row').length === 3")
    check("«Все» возвращает три рейса и status=all", api.report_queries[-1] == "all" and pg.locator(".report-row").count() == 3)
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 3. Подробный отчёт: остановки, итог, сроки, РТО
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    open_reports(pg)
    check("до выбора рейса — подсказка «Выберите рейс в списке»", "Выберите рейс" in pg.locator(".report-detail").inner_text())
    row(pg, "01 A 123 BC").click()
    pg.locator(".report-table").wait_for()
    t = detail_text(pg)
    check("заголовок: номер и водитель, статус", "01 A 123 BC" in t and "Азиз Каримов" in t and "Завершён" in t)
    check("выбранная строка в списке подсвечена и помечена aria-pressed",
          row(pg, "01 A 123 BC").get_attribute("aria-pressed") == "true" and pg.locator(".report-row.selected").count() == 1)
    rows = pg.locator(".report-table tbody tr")
    check("в таблице строка на каждую остановку (6)", rows.count() == 6, str(rows.count()))
    r1, r2, r3, r4 = rows.nth(1).inner_text(), rows.nth(2).inner_text(), rows.nth(3).inner_text(), rows.nth(4).inner_text()
    check("забор вовремя: «В окне», отметка в Ташкентском времени, отклонение +25 мин",
          "В окне" in r1 and hhmm(lib._rt(9, 25)) in r1 and "+25 мин" in r1 and "Склад 1" in r1, r1)
    check("доставка позже окна: «После окна» и отклонение +1 ч 30 мин",
          "После окна" in r2 and hhmm(lib._rt(13, 30)) in r2 and "+1 ч 30 мин" in r2, r2)
    check("«Не получилось» с понятной причиной и без отклонения", "Не получилось" in r3 and "Клиента нет на месте" in r3 and "мин" not in r3.split("Не получилось")[0].split("\n")[-1], r3)
    check("доставка при несостоявшемся заборе — «Пропущено: груз не забран» (а не «опоздание»)", "Пропущено: груз не забран" in r4, r4)
    check("окно заказа показано в Ташкентском времени", f"{hhmm(lib._rt(8))} – {hhmm(lib._rt(10))}" in r1.replace("\n", " ") or hhmm(lib._rt(8)) in r1, r1)
    tiles = pg.locator(".report-tile").all_inner_texts()
    flat = " | ".join(x.replace("\n", " ") for x in tiles)
    check("плитки итога: в окне 1, после окна 1, не получилось 1, пропущено 1",
          all(x in flat for x in ("1 В окне", "1 После окна", "1 Не получилось", "1 Пропущено")), flat)
    check("доля «не позже окна»: 50% (1 из 2 отмеченных)", "50% (1 из 2 отмеченных)" in t, t[:400])
    check("сроки: плановое начало, начало рейса и конец относительно плана (+1 ч 30 мин), длительность план/факт",
          hhmm(lib._rt(8)) in t and hhmm(lib._rt(8, 5)) in t and "Конец относительно плана" in t and "план 6 ч 00 мин, факт 5 ч 25 мин" in t, t[:900])
    check("РТО: превышение непрерывного вождения показано цифрами (5 ч 25 мин при норме 4 ч 30 мин, на 55 мин)",
          "Непрерывное вождение 5 ч 25 мин при норме 4 ч 30 мин" in t and "превышение на 55 мин" in t, t[-900:])
    check("РТО: нормы показаны", "Нормы: непрерывно 4 ч 30 мин" in t)
    check("раздел «Как читать отчёт» есть и честно говорит про самоотчёт и время погрузки",
          pg.locator(".report-notes").count() == 1 and "самоотчёт" in pg.locator(".report-notes").text_content() and "время погрузки" in pg.locator(".report-notes").text_content())
    check("без превышений-пустышек: нет «Превышений нормы не найдено» при нарушении", "Превышений нормы не найдено" not in t)
    check("«Как читать отчёт» свёрнут, но виден; по клику раскрывается и читается",
          pg.locator(".report-notes summary").is_visible() and not pg.locator(".report-notes p").first.is_visible())
    pg.locator(".report-notes summary").click()
    check("после клика пояснение видно", pg.locator(".report-notes p").first.is_visible())

    row(pg, "20 C 555 MN").click()
    pg.wait_for_function("document.querySelector('.report-detail h2') && document.querySelector('.report-detail h2').innerText.includes('20 C 555 MN')")
    t = detail_text(pg)
    check("рейс без событий РТО: прямо сказано, что проверять нечем (не «всё хорошо»)",
          "нет событий РТО" in t and "Превышений нормы не найдено" not in t, t[-500:])
    check("и нормы всё равно показаны", "Нормы:" in t)

    row(pg, "10 B 777 KL").click()
    pg.wait_for_function("document.querySelector('.report-detail h2') && document.querySelector('.report-detail h2').innerText.includes('10 B 777 KL')")
    t = detail_text(pg)
    check("идущий рейс: «Просрочено» (окно забора прошло без отметки) и «Ожидается» (доставка впереди)",
          "Просрочено" in t and "Ожидается" in t, t[:700])
    check("идущий рейс: вождение 4 ч в норме — «Превышений нормы не найдено», время за рулём 4 ч 00 мин",
          "Превышений нормы не найдено" in t and "4 ч 00 мин" in t, t[-500:])
    check("у идущего рейса ещё нет конца относительно плана и длительности (не из чего считать)",
          "Конец относительно плана" not in t and "Длительность" not in t)
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 4. Гонка ответов: «медленный» отчёт не должен затереть выбранный
    api = FakeApi()
    api.hold_reports = {"r-done"}
    c, pg, errs = fresh(browser, api)
    open_reports(pg)
    pg.locator(".report-row").first.wait_for()
    row(pg, "01 A 123 BC").click()
    check("отчёт первого рейса «повис» — виден индикатор загрузки", wait_until(pg, lambda: len(api.held) == 1) and "Загружаю" in detail_text(pg))
    row(pg, "20 C 555 MN").click()
    pg.wait_for_function("document.querySelector('.report-detail h2') && document.querySelector('.report-detail h2').innerText.includes('20 C 555 MN')")
    release_held(api)
    pg.wait_for_timeout(700)
    check("опоздавший ответ первого рейса выброшен: на экране отчёт ВЫБРАННОГО рейса, а не чужой",
          "20 C 555 MN" in pg.locator(".report-detail h2").inner_text() and "01 A 123 BC" not in pg.locator(".report-detail h2").inner_text()
          and pg.locator(".report-table tbody tr").count() == 2, pg.locator(".report-detail h2").inner_text())
    check("и подсвечен в списке именно выбранный", row(pg, "20 C 555 MN").get_attribute("aria-pressed") == "true" and row(pg, "01 A 123 BC").get_attribute("aria-pressed") == "false")
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 4b. Гонка ответов для СПИСКА: быстрая смена фильтра
    api = FakeApi()
    api.hold_list_status = {"completed"}
    c, pg, errs = fresh(browser, api)
    open_reports(pg)
    pg.locator(".report-row").first.wait_for()
    pg.get_by_role("radio", name="Завершённые").click()          # этот список «повиснет»
    check("список «Завершённые» повис", wait_until(pg, lambda: len(api.held) == 1))
    pg.get_by_role("radio", name="Идущие").click()               # а этот придёт сразу
    pg.wait_for_function("document.querySelectorAll('.report-row').length === 1")
    release_held(api)
    pg.wait_for_timeout(700)
    check("опоздавший список «Завершённые» выброшен: при фильтре «Идущие» остался один идущий рейс",
          pg.locator(".report-row").count() == 1 and row(pg, "10 B 777 KL").count() == 1
          and pg.get_by_role("radio", name="Идущие").get_attribute("aria-checked") == "true", str(pg.locator(".report-row").count()))
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 4c. «Обновить» не гасит открытый отчёт; выбор другого рейса — гасит
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    open_reports(pg)
    row(pg, "01 A 123 BC").click()
    pg.locator(".report-table").wait_for()
    api.hold_reports = {"r-done"}
    pg.locator(".reports-toolbar button").click()
    check("обновление отчёта «повисло» (запрос ушёл, ответа нет)", wait_until(pg, lambda: len(api.held) == 1))
    check("пока свежий отчёт грузится, прежний остаётся на экране (не мигает «Загружаю…»)",
          pg.locator(".report-table").count() == 1 and "Загружаю" not in detail_text(pg) and "01 A 123 BC" in pg.locator(".report-detail h2").inner_text())
    release_held(api)
    api.hold_reports = {"r-nodata"}
    row(pg, "20 C 555 MN").click()
    check("а выбор ДРУГОГО рейса, пока его отчёт грузится, прежний отчёт убирает: виден индикатор, а не чужие данные",
          wait_until(pg, lambda: len(api.held) == 1) and "Загружаю" in detail_text(pg) and "01 A 123 BC" not in detail_text(pg) and pg.locator(".report-table").count() == 0)
    release_held(api)
    pg.wait_for_function("document.querySelector('.report-detail h2') && document.querySelector('.report-detail h2').innerText.includes('20 C 555 MN')")
    c.close()

    # =============================================== 5. Ошибки: список, отчёт, нет связи — с повтором
    api = FakeApi()
    # Сбой «залипает» (а не на один запрос): в dev-сборке React.StrictMode запускает эффект загрузки дважды, и первый
    # неудачный запрос выбросила бы защита от устаревших ответов — сценарий проверял бы не то. Снимаем сбой явно.
    api.reports_fail = 99
    c, pg, errs = fresh(browser, api)
    open_reports(pg)
    pg.locator(".report-list .panel-error").wait_for()
    check("список не загрузился (500): понятное сообщение и кнопка «Повторить», а не пустота",
          "Не удалось загрузить отчёты" in pg.locator(".report-list .panel-error").inner_text() and pg.get_by_role("button", name="Повторить").count() == 1)
    api.reports_fail = 0
    pg.get_by_role("button", name="Повторить").click()
    pg.locator(".report-row").first.wait_for()
    check("«Повторить» — список появился", pg.locator(".report-row").count() == 3)
    api.reports_fail = 99
    row(pg, "01 A 123 BC").click()
    pg.locator(".report-detail .panel-error").wait_for()
    check("отчёт не загрузился (500): сообщение в правой панели, список слева цел",
          "Не удалось загрузить отчёты" in pg.locator(".report-detail .panel-error").inner_text() and pg.locator(".report-row").count() == 3)
    api.reports_fail = 0
    pg.locator(".report-detail").get_by_role("button", name="Повторить").click()
    pg.locator(".report-table").wait_for()
    check("повтор отчёта сработал", "01 A 123 BC" in pg.locator(".report-detail h2").inner_text())
    api.network_down = True
    pg.locator(".reports-toolbar button").click()
    pg.locator(".report-list .panel-error").wait_for()
    check("нет связи при обновлении: сказано именно «Нет связи с сервером» (не общее «не удалось»)",
          "Нет связи с сервером" in pg.locator(".report-list .panel-error").inner_text())
    api.network_down = False
    pg.get_by_role("button", name="Повторить").first.click()
    pg.locator(".report-row").first.wait_for()
    check("связь вернулась → список снова на месте", pg.locator(".report-row").count() == 3)
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 6. Фильтр убирает выбранный рейс → чужой отчёт не остаётся
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    open_reports(pg)
    row(pg, "01 A 123 BC").click()
    pg.locator(".report-table").wait_for()
    pg.get_by_role("radio", name="Идущие").click()
    pg.wait_for_function("document.querySelectorAll('.report-row').length === 1")
    pg.wait_for_function("document.querySelector('.report-detail').innerText.includes('Выберите рейс')")
    check("выбранный рейс исчез из списка по фильтру → его отчёт убран, снова «Выберите рейс»",
          "01 A 123 BC" not in detail_text(pg) and pg.locator(".report-row.selected").count() == 0)
    c.close()

    # =============================================== 7. «Обновить» подтягивает свежие данные
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    open_reports(pg)
    row(pg, "10 B 777 KL").click()
    pg.locator(".report-table").wait_for()
    check("до обновления есть «Просрочено»", "Просрочено" in detail_text(pg) and "отмечено 0 из 2" in row(pg, "10 B 777 KL").inner_text())
    n_list, n_detail = len(list_gets(api)), len(detail_gets(api, "r-active"))
    api.report_data["r-active"]["stops"][1]["actual_departure"] = lib._rt(9, 10)   # водитель отметил забор (в окне)
    pg.locator(".reports-toolbar button").click()
    check("«Обновить» перезапросил и список, и открытый отчёт",
          wait_until(pg, lambda: len(list_gets(api)) == n_list + 1 and len(detail_gets(api, "r-active")) == n_detail + 1))
    pg.wait_for_function("document.querySelector('.report-table') && !document.querySelector('.report-detail').innerText.includes('Просрочено')")
    check("в отчёте появилась отметка: просроченного больше нет, «В окне» 1", "В окне" in detail_text(pg) and "Просрочено" not in detail_text(pg))
    check("в списке обновилась сводка: «отмечено 1 из 2»", "отмечено 1 из 2" in row(pg, "10 B 777 KL").inner_text())
    check("выбранный рейс остался выбранным после обновления", row(pg, "10 B 777 KL").get_attribute("aria-pressed") == "true")
    c.close()

    # =============================================== 8. Язык: отчёт переводится на лету
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    open_reports(pg)
    row(pg, "01 A 123 BC").click()
    pg.locator(".report-table").wait_for()
    pg.get_by_role("radio", name="EN").click()
    pg.wait_for_function("document.querySelector('.report-detail').innerText.includes('Stops: plan vs actual')")
    t = detail_text(pg)
    check("EN: итоги по остановкам и причины на английском, без русских остатков в таблице",
          "After window" in t and "In window" in t and "Skipped: cargo not picked up" in t and "Не получилось" not in t and "После окна" not in t, t[:600])
    check("EN: РТО и отклонения на английском", "Continuous driving 5 h 25 min against a limit of 4 h 30 min" in t and "+25 min" in t, t[-700:])
    check("EN: вкладки и список тоже", pg.get_by_role("tab", name="Reports").count() == 1 and "marked" in row(pg, "01 A 123 BC").inner_text())
    pg.get_by_role("radio", name="O'Z").click()
    pg.wait_for_function("document.querySelector('.report-detail').innerText.includes('Bajarilmadi') || document.querySelector('.report-detail').innerText.includes('Oynadan keyin')")
    check("UZ: отчёт переведён (нет русского и нет английского в итогах)", "Oynadan keyin" in detail_text(pg) and "After window" not in detail_text(pg) and "После окна" not in detail_text(pg))
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    # =============================================== 9. Демо-режим (backend недоступен): раздела «Отчёты» нет
    api = FakeApi()
    c, pg, errs = fresh(browser, api, network_down=True)
    check("backend недоступен → демо-режим (баннер), а вкладок нет: читать отчёты не из чего",
          pg.locator(".offline-banner").count() == 1 and pg.locator(".view-switch").count() == 0)
    c.close()

    # =============================================== 10. Разделы не ломают друг друга при обновлении данных доски
    api = FakeApi()
    c, pg, errs = fresh(browser, api)
    open_reports(pg)
    row(pg, "01 A 123 BC").click()
    pg.locator(".report-table").wait_for()
    pg.wait_for_timeout(300)
    check("в «Отчётах» запросы доски (заказы/машины) не мешают: открытый отчёт на месте", "01 A 123 BC" in pg.locator(".report-detail h2").inner_text())
    check("ошибок JS нет", not errs, str(errs))
    c.close()

    browser.close()

sys.exit(lib.summary())
