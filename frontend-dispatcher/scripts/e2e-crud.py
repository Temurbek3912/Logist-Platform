"""
Браузерная проверка редактирования/удаления заказов, машин и водителей и
построения/отмены маршрутов.

В отличие от scripts/ssr-check.mjs (рендер без кликов) здесь настоящий
Chromium кликает по настоящему собранному приложению. Backend
подменяется в памяти на уровне сети (Playwright route): он повторяет
правила реального backend — 409 для не-новых заказов, для начатого маршрута, для машин/водителей
с историей маршрутов, для дубля госномера; 404 для уже удалённых.
Поэтому проверяется интерфейс и контракт запросов (какие поля уходят в
PATCH, в каком формате время), а НЕ SQL самого backend.

Запуск (нужны node_modules с esbuild и `pip install playwright` +
`playwright install chromium`):
    python3 scripts/e2e-crud.py
Переменные: ESBUILD — путь к esbuild (по умолчанию node_modules/.bin/esbuild);
SHOTS_DIR — если задана, в неё кладутся скриншоты: список с недоставленными заказами, экран входа, выданный код доступа.
"""

from e2e_crud_lib import *  # noqa: F401,F403,E402
import e2e_crud_lib as lib  # noqa: E402

# ---------------------------------------------------------------- тесты
with sync_playwright() as pw:
    browser = pw.chromium.launch()
    # Часовой пояс диспетчера — Ташкент (UTC+5): именно на нём ломалось бы
    # время окон, если бы форма слала «наивную» строку без пояса.
    ctx = make_context(browser)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "favicon" not in m.text else None)
    api = FakeApi()
    install_routes(page, api)
    page.goto(API + "/")
    page.wait_for_selector(".order-row")

    # ---- Загрузка / шкала топлива
    check("реальный режим (нет демо-баннера)", page.locator(".offline-banner").count() == 0)
    check("шкала топлива без NaN", "NaN" not in page.locator("body").inner_text())
    check("шкала топлива показывает 75%", "75%" in page.locator(".fleet-row").first.inner_text())

    # ---- Кто получает кнопки
    edit_btns = page.locator('.order-item button[aria-label^="Изменить"]')
    check("кнопки «Изменить» только у новых заказов (4 из 6)", edit_btns.count() == 4, edit_btns.count())
    check("у запланированного заказа кнопок нет",
          page.locator(".order-item", has_text="Клиент o-planned").locator(".row-actions").count() == 0)
    check("построенные маршруты восстановлены при загрузке (2 вкладки)", page.locator(".route-tab").count() == 2,
          page.locator(".route-tab").count())

    sel_count = lambda: page.locator(".panel-head .count").first.inner_text()  # noqa: E731
    check("выбрано 0", sel_count().startswith("0"), sel_count())

    # ---- Клик/клавиши по кнопке не переключают выбор строки
    o1 = page.locator(".order-item", has_text="Клиент o1")
    o1.locator('button[aria-label^="Изменить"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".new-entity-title")
    check("Enter на «Изменить» открыл форму", page.locator(".new-entity-title").inner_text().lower() == "редактирование")
    check("…и НЕ переключил выбор заказа", sel_count().startswith("0"), sel_count())

    # ---- Форма предзаполнена; часовой пояс round-trip
    check("адрес забора предзаполнен", page.get_by_label("Адрес забора").input_value() == "Склад o1")
    check("вес предзаполнен", page.get_by_label("Вес, кг").input_value() == "1000")
    check("окно забора показано в ЛОКАЛЬНОМ времени (03:00Z → 08:00 Ташкент)",
          page.get_by_label("Забор — начало окна").input_value() == "2026-09-25T08:00")

    # ---- Меняем только вес → в PATCH уходит только вес
    page.get_by_label("Вес, кг").fill("1234")
    page.get_by_role("button", name="Сохранить").click()
    page.wait_for_selector(".new-entity-title", state="detached")
    patch = calls(api, "PATCH", "/orders/o1")
    check("PATCH заказа ушёл ровно один раз", len(patch) == 1, patch)
    check("в PATCH только изменённое поле (адреса/окна не шлются)", patch and patch[0][1] == {"weight_kg": 1234.0}, patch)
    check("список обновился (1.2 т)", "1.2 т" in page.locator(".order-item", has_text="Клиент o1").inner_text())

    # ---- Без изменений — запроса нет
    o1.locator('button[aria-label^="Изменить"]').click()
    page.get_by_role("button", name="Сохранить").click()
    page.wait_for_selector(".new-entity-title", state="detached")
    check("без изменений PATCH не отправляется", len(calls(api, "PATCH", "/orders/o1")) == 1)

    # ---- Меняем окно → UTC-ISO, а не «наивная» строка
    o1.locator('button[aria-label^="Изменить"]').click()
    page.get_by_label("Забор — начало окна").fill("2026-09-25T09:00")
    page.get_by_role("button", name="Сохранить").click()
    page.wait_for_selector(".new-entity-title", state="detached")
    patch = calls(api, "PATCH", "/orders/o1")[-1][1]
    check("окно ушло как UTC-ISO (09:00 Ташкент → 04:00Z)",
          patch == {"pickup_window_start": "2026-09-25T04:00:00.000Z"}, patch)

    # ---- Отмена редактирования
    o1.locator('button[aria-label^="Изменить"]').click()
    page.get_by_label("Вес, кг").fill("999")
    page.get_by_role("button", name="Отмена").click()
    check("Отмена закрыла форму без запроса", page.locator(".new-entity-title").count() == 0
          and len(calls(api, "PATCH", "/orders/o1")) == 2)

    # ---- Создание тоже шлёт UTC-ISO
    page.get_by_role("button", name="Новый заказ").click()
    for label, val in [("Адрес забора", "A"), ("Адрес доставки", "B"), ("Вес, кг", "10"), ("Объём, м³", "1"),
                       ("Длина, см", "10"), ("Ширина, см", "10"), ("Высота, см", "10"),
                       ("Забор — начало окна", "2026-09-25T08:00"), ("Забор — конец окна", "2026-09-25T12:00"),
                       ("Доставка — начало окна", "2026-09-25T10:00"), ("Доставка — конец окна", "2026-09-25T18:00")]:
        page.get_by_label(label).fill(val)
    page.get_by_role("button", name="Сохранить").click()
    page.wait_for_selector(".new-entity-message.success")
    created = calls(api, "POST", "/orders")[-1][1]
    check("создание: окно забора ушло как UTC-ISO", created["pickup_window_start"] == "2026-09-25T03:00:00.000Z", created)

    # ---- Удаление заказа: два шага
    o2 = page.locator(".order-item", has_text="Клиент o2")
    o2.click()  # выбрать заказ
    check("o2 выбран", sel_count().startswith("1"), sel_count())
    o2.locator('button[aria-label^="Удалить"]').click()
    check("после первого клика — вопрос «Удалить?», запроса ещё нет",
          "Удалить?" in o2.inner_text() and not calls(api, "DELETE", "/orders/o2"))
    o2.get_by_role("button", name="Нет", exact=True).click()
    check("«Нет» вернул значки, запроса нет", o2.locator('button[aria-label^="Удалить"]').count() == 1
          and not calls(api, "DELETE", "/orders/o2"))
    o2.locator('button[aria-label^="Удалить"]').click()
    o2.get_by_role("button", name="Да", exact=True).click()
    page.wait_for_selector(".order-item:has-text('Клиент o2')", state="detached")
    check("DELETE ушёл и строка исчезла", len(calls(api, "DELETE", "/orders/o2")) == 1)
    check("удалённый заказ снят с выбора", sel_count().startswith("0"), sel_count())

    # ---- Отказ backend (409) — понятное сообщение, строка остаётся
    ob = page.locator(".order-item", has_text="Клиент o-blocked")
    ob.locator('button[aria-label^="Удалить"]').click()
    ob.get_by_role("button", name="Да", exact=True).click()
    ob.locator(".row-action-error").wait_for()
    check("409 → локализованное сообщение", "уже есть в маршрутах" in ob.inner_text(), ob.inner_text())
    check("…а строка осталась", ob.count() == 1)

    # ---- Машины
    v1 = page.locator(".fleet-row", has_text="01 A 111 AA")
    v1.locator('button[aria-label^="Изменить"]').click()
    check("в форме редактирования машины нет широты/долготы", page.get_by_label("Текущая широта").count() == 0)
    page.get_by_label("Статус").select_option("maintenance")
    page.get_by_role("button", name="Сохранить").click()
    page.wait_for_selector(".fleet-row.editing", state="detached")
    check("PATCH машины: только статус", calls(api, "PATCH", "/vehicles/v1")[-1][1] == {"status": "maintenance"})
    check("машина в ремонте стала недоступной для выбора", "disabled" in (v1.get_attribute("class") or ""))

    v1.locator('button[aria-label^="Изменить"]').click()
    page.get_by_label("Госномер").fill("01 B 222 BB")  # уже занят машиной v2
    page.get_by_role("button", name="Сохранить").click()
    page.wait_for_selector(".new-entity-message.error")
    check("дубль госномера (409) → сообщение о конфликте, форма осталась",
          "Конфликт" in page.locator(".new-entity-message.error").inner_text() and page.locator(".fleet-row.editing").count() == 1)
    page.get_by_role("button", name="Отмена").click()

    # ---- Груз, уже лежащий в кузове («машина принимает заказ, уже
    # заполненная наполовину») ------------------------------------------
    v1.locator('button[aria-label^="Изменить"]').click()
    check("поля груза на борту предзаполнены нулями по умолчанию",
          page.get_by_label("Груз на борту, кг").input_value() == "0"
          and page.get_by_label("Груз на борту, м³").input_value() == "0")
    page.get_by_label("Груз на борту, кг").fill("10000")
    page.get_by_label("Груз на борту, м³").fill("45")
    page.get_by_role("button", name="Сохранить").click()
    page.wait_for_selector(".fleet-row.editing", state="detached")
    check("PATCH машины: только груз на борту (diff, не весь payload)",
          calls(api, "PATCH", "/vehicles/v1")[-1][1] == {"onboard_weight_kg": 10000.0, "onboard_volume_m3": 45.0})
    v1.locator(".gauge-row", has_text="загрузка").get_by_text("50%").wait_for()
    check("индикатор «загрузка» показывает реальную долю (10000/20000 кг = 50%), а не всегда 0",
          "50%" in v1.locator(".gauge-row", has_text="загрузка").inner_text())

    vu = page.locator(".fleet-row", has_text="01 C 333 CC")
    vu.locator('button[aria-label^="Удалить"]').click()
    vu.get_by_role("button", name="Да", exact=True).click()
    vu.locator(".row-action-error").wait_for()
    check("машина с историей маршрутов не удаляется (409)", vu.count() == 1 and "уже есть в маршрутах" in vu.inner_text())

    # ---- Водители
    check("список водителей свёрнут", page.locator(".drivers-row").count() == 0)
    page.get_by_role("button", name=re.compile("Водители")).click()
    check("список раскрылся: 3 водителя", page.locator(".drivers-row").count() == 3, page.locator(".drivers-row").count())
    d1 = page.locator(".drivers-row", has_text="Азиз Каримов")
    d1.locator('button[aria-label^="Изменить"]').click()
    page.get_by_label("ФИО").fill("Азиз К. Каримов")
    page.get_by_role("button", name="Сохранить").click()
    page.wait_for_selector(".drivers-row.editing", state="detached")
    check("PATCH водителя: только ФИО", calls(api, "PATCH", "/drivers/d1")[-1][1] == {"full_name": "Азиз К. Каримов"})
    check("имя обновилось в списке", page.locator(".drivers-row", has_text="Азиз К. Каримов").count() == 1)

    du = page.locator(".drivers-row", has_text="Илья Петров")
    du.locator('button[aria-label^="Удалить"]').click()
    du.get_by_role("button", name="Да", exact=True).click()
    du.locator(".row-action-error").wait_for()
    check("водитель с историей не удаляется (409)", du.count() == 1)

    d2 = page.locator(".drivers-row", has_text="Бахтиёр Юсупов")
    d2.locator('button[aria-label^="Удалить"]').click()
    d2.get_by_role("button", name="Да", exact=True).click()
    page.wait_for_selector(".drivers-row:has-text('Бахтиёр Юсупов')", state="detached")
    check("свободный водитель удалён", len(calls(api, "DELETE", "/drivers/d2")) == 1)

    # ---- Выбранный водитель исчезает из назначений после удаления
    # (01 C 333 CC ещё ни в одном маршруте не участвует на этом этапе —
    # 01 B 222 BB и 01 A 111 AA уже заняты фикстурными маршрутами r-locked
    # и r-old и теперь недоступны для выбора, см. committedVehicleIds ниже)
    page.locator(".fleet-row", has_text="01 C 333 CC").locator(".fleet-row-main").click()
    options = page.locator(".fleet-driver-select option").all_inner_texts()
    check("в выпадающем списке водителей нет удалённого", not any("Юсупов" in o for o in options), options)
    page.locator(".fleet-row", has_text="01 C 333 CC").locator(".fleet-row-main").click()  # снимаем выбор

    # ---- Занятость машины/водителя другим текущим маршрутом (r-old, r-locked
    # существуют с самого начала — восстановлены при первой же загрузке, но
    # то, что restorePlannedRoutes() успел отработать, гарантированно
    # известно только с явным ожиданием, а не по факту, что прошло много
    # других шагов теста) -----
    # 01 A 111 AA (v1) уже переведена в «на обслуживании» в самом первом
    # сценарии CRUD-теста выше (проверка PATCH статуса) и с тех пор так и
    # остаётся — а она же с самого начала участвует в фикстурном маршруте
    # r-old. Это удобный случай проверить, что при ДВУХ причинах
    # недоступности статус не дублируется: ремонт важнее, «в другом
    # маршруте» рядом не показывается (см. `vehicle.status !== 'maintenance'`
    # в FleetPanel.jsx).
    v1_html = page.locator(".fleet-row", has_text="01 A 111 AA").inner_html()
    check("01 A 111 AA: ремонт и «занята маршрутом» одновременно — тег не дублируется",
          "На обслуживании" in v1_html and "уже в другом маршруте" not in v1_html, v1_html[:200])
    check("01 B 222 BB (в r-locked) тоже занята — раньше эта проверка отсутствовала вовсе",
          "уже в другом маршруте" in page.locator(".fleet-row", has_text="01 B 222 BB").inner_text().lower())
    check("занятую машину нельзя выбрать (клик по строке ничего не делает)",
          "disabled" in (page.locator(".fleet-row", has_text="01 B 222 BB").get_attribute("class") or ""))
    page.locator(".fleet-row", has_text="01 B 222 BB").locator(".fleet-row-main").click()
    check("…клик действительно не выбрал её",
          "selected" not in (page.locator(".fleet-row", has_text="01 B 222 BB").get_attribute("class") or ""))

    # ---- Маршруты: восстановление, отмена, построение --------------------
    page.reload()  # сбрасываем выбор на клиенте; «backend» помнит состояние
    page.wait_for_selector(".route-tab")
    tabs = lambda: page.locator(".route-tab").all_inner_texts()  # noqa: E731
    check("после перезагрузки построенные маршруты снова на экране", sorted(tabs()) == ["01 A 111 AA", "01 B 222 BB"], tabs())

    # начатый маршрут: отмена → 409, маршрут остаётся
    page.locator(".route-tab", has_text="01 B 222 BB").click()
    page.get_by_role("button", name="Отменить маршрут").click()
    check("отмена маршрута требует подтверждения (запроса ещё нет)",
          "Заказы вернутся в очередь" in page.locator(".route-cancel").inner_text() and not calls(api, "DELETE", "/routes"))
    page.get_by_role("button", name="Да, отменить").click()
    page.wait_for_selector(".route-cancel .row-action-error")
    check("начатый маршрут (409) → понятное сообщение", "уже начат" in page.locator(".route-cancel").inner_text())
    check("…и маршрут остался", len(tabs()) == 2)

    # обычный маршрут: «Нет», затем «Да»
    page.locator(".route-tab", has_text="01 A 111 AA").click()
    check("сообщение об ошибке не «переехало» на другую вкладку", page.locator(".route-cancel .row-action-error").count() == 0)
    page.get_by_role("button", name="Отменить маршрут").click()
    page.get_by_role("button", name="Нет", exact=True).click()
    check("«Нет» вернул кнопку, запроса нет", page.get_by_role("button", name="Отменить маршрут").count() == 1
          and len(calls(api, "DELETE", "/routes/r-old")) == 0)
    page.get_by_role("button", name="Отменить маршрут").click()
    page.get_by_role("button", name="Да, отменить").click()
    page.wait_for_selector(".route-tab", state="detached")
    check("маршрут отменён: DELETE ушёл, осталась одна вкладка → вкладок нет", len(calls(api, "DELETE", "/routes/r-old")) == 1)
    po = page.locator(".order-item", has_text="Клиент o-planned")
    check("заказ отменённого маршрута вернулся в «новые» и снова редактируется",
          po.locator('button[aria-label^="Изменить"]').count() == 1 and "Новый" in po.inner_text(), po.inner_text())
    check("остался только начатый маршрут", "01 B 222 BB" in page.locator(".route-panel").inner_text())

    # построение нового маршрута: список заказов обновляется, выбор снимается
    o1 = page.locator(".order-item", has_text="Клиент o1")
    o1.locator(".order-row").click()
    page.locator(".fleet-row", has_text="01 C 333 CC").locator(".fleet-row-main").click()
    page.locator(".fleet-row", has_text="01 C 333 CC").locator(".fleet-driver-select").select_option("d1")
    # Режим «мгновенно» («как в Яндекс») — четвёртая, самая быстрая кнопка.
    page.locator(".effort-btn", has_text="Мгновенно").click()
    page.get_by_role("button", name="Построить маршруты").click()
    page.wait_for_selector(".route-tab")
    plan_req = calls(api, "POST", "/routes/plan")[-1][1]
    check("в план ушли выбранный заказ, пара машина+водитель и режим «мгновенно»",
          plan_req["order_ids"] == ["o1"] and plan_req["vehicle_driver_pairs"] == [{"vehicle_id": "v-used", "driver_id": "d1"}]
          and plan_req["optimization_effort"] == "instant", plan_req)
    check("после плана заказ o1 стал «запланирован» (обновлён с backend): кнопок нет",
          o1.locator(".row-actions").count() == 0 and "Запланирован" in o1.inner_text(), o1.inner_text())
    check("…и снят с выбора", sel_count().startswith("0"), sel_count())
    check("новый план не затёр ранее построенный маршрут (2 вкладки, новый первым)",
          tabs() == ["01 C 333 CC", "01 B 222 BB"], tabs())

    # ---- Перестроение маршрута «на месте» («Изменить состав») -------------
    # Технически это отмена + новое построение (два уже проверенных выше
    # эндпоинта), но с точки зрения диспетчера — один шаг в один клик.
    new_tab = page.locator(".route-tab", has_text="01 C 333 CC")
    new_tab.click()
    page.get_by_role("button", name="Изменить состав").click()
    check("полоса редактирования показывает предвыбранный заказ (o1) — выбрано 1",
          "1" in page.locator(".route-edit-bar-count").inner_text())
    check("вкладку этого маршрута больше нельзя отменить напрямую (кнопки «Отменить маршрут» нет)",
          page.locator(".route-panel").get_by_role("button", name="Отменить маршрут").count() == 0)
    check("верхняя кнопка «Построить маршруты» отключена во время редактирования",
          "disabled" in (page.get_by_role("button", name="Построить маршруты").get_attribute("class") or "")
          or page.get_by_role("button", name="Построить маршруты").is_disabled())
    o1_row = page.locator(".order-item", has_text="Клиент o1")
    check("заказ o1 (уже в этом маршруте) помечен и по-прежнему выбран, хотя статус не «новый»",
          # .order-editing-tag визуально в верхнем регистре (text-transform) — сравниваем без учёта регистра.
          "этом маршруте" in o1_row.inner_text().lower() and o1_row.locator(".order-row.selected").count() == 1, o1_row.inner_text())

    # добавляем в маршрут ещё один (действительно новый) заказ
    ob_row = page.locator(".order-item", has_text="Клиент o-blocked")
    ob_row.locator(".order-row").click()
    check("после добавления второго заказа счётчик стал 2", "2" in page.locator(".route-edit-bar-count").inner_text())

    deletes_before = len(calls(api, "DELETE", "/routes"))
    old_route_id = next(r["route_id"] for r in api.routes if r["vehicle_id"] == "v-used")
    page.get_by_role("button", name="Пересчитать маршрут").click()
    page.wait_for_selector(".route-edit-bar", state="detached")
    # Атомарность: перестроение — ОДИН запрос с replace_route_id, а не
    # «отмена, потом построение» (между ними маршрут можно было потерять).
    check("перестроение не делает отдельного DELETE маршрута", len(calls(api, "DELETE", "/routes")) == deletes_before)
    rebuild_plan = calls(api, "POST", "/routes/plan")[-1][1]
    check("один POST с replace_route_id старого маршрута, обоими заказами и той же парой машина+водитель",
          rebuild_plan.get("replace_route_id") == old_route_id
          and set(rebuild_plan["order_ids"]) == {"o1", "o-blocked"}
          and rebuild_plan["vehicle_driver_pairs"] == [{"vehicle_id": "v-used", "driver_id": "d1"}], rebuild_plan)
    check("старого маршрута больше нет, новый — с обоими заказами (внутри fake-backend)",
          all(r["route_id"] != old_route_id for r in api.routes)
          and any(r["vehicle_id"] == "v-used" and {st["order_id"] for st in r["stops"] if st["order_id"]} == {"o1", "o-blocked"}
                  for r in api.routes))
    # refreshOrders() после построения — отдельный (не дожидаемый) запрос;
    # статус в строке заказа обновляется чуть позже, чем скрывается полоса
    # редактирования — ждём именно текст, а не только исчезновение полосы.
    o1_row.get_by_text("Запланирован").wait_for()
    ob_row.get_by_text("Запланирован").wait_for()
    check("оба заказа теперь «запланированы» без кнопок изменить/удалить",
          o1_row.locator(".row-actions").count() == 0 and ob_row.locator(".row-actions").count() == 0)
    check("вкладок маршрутов по-прежнему две (не три) — старая заменена, а не добавлена", len(tabs()) == 2, tabs())
    check("режим редактирования закрыт, выбор заказов сброшен",
          page.locator(".route-edit-bar").count() == 0 and sel_count().startswith("0"), sel_count())

    # «Отмена» в полосе редактирования — без единого запроса к backend
    calls_before = len(api.log)
    page.locator(".route-tab", has_text="01 C 333 CC").click()
    page.get_by_role("button", name="Изменить состав").click()
    page.get_by_role("button", name="Отмена").click()
    check("«Отмена» закрыла полосу редактирования без единого запроса", page.locator(".route-edit-bar").count() == 0
          and len(api.log) == calls_before, len(api.log) - calls_before)

    # начатый маршрут: «Пересчитать» после 409 не закрывает редактирование —
    # диспетчер должен увидеть причину, не потеряв контекст (какой маршрут
    # редактировал), а не столкнуться с тем, что вкладка просто пропала.
    page.locator(".route-tab", has_text="01 B 222 BB").click()
    page.get_by_role("button", name="Изменить состав").click()
    page.get_by_role("button", name="Пересчитать маршрут").click()
    page.locator(".route-edit-bar .row-action-error").wait_for()
    check("начатый маршрут (409 при перестроении) → понятное сообщение, полоса осталась",
          "уже начат" in page.locator(".route-edit-bar").inner_text() and page.locator(".route-edit-bar").count() == 1)
    check("…и заказ этого маршрута не тронут (остался «запланирован»)",
          "Запланирован" in page.locator(".order-item", has_text="Клиент o-p2").inner_text())
    page.get_by_role("button", name="Отмена").click()

    # заказ «пропал» (кто-то другой успел его забрать) — АТОМАРНОСТЬ: backend
    # отвечает 404 ДО любых изменений, поэтому прежний маршрут и его заказы
    # остаются как были, а полоса редактирования — на экране с причиной.
    # Раньше (отмена + построение двумя запросами) маршрут в этом случае
    # терялся, а заказы возвращались в очередь.
    page.locator(".route-tab", has_text="01 C 333 CC").click()
    page.get_by_role("button", name="Изменить состав").click()
    o1_row.locator(".order-row").click()  # снимаем o1
    ov_row = page.locator(".order-item", has_text="Клиент o-vanish")
    ov_row.locator(".order-row").click()  # выбираем заказ, который backend уже не найдёт
    page.get_by_role("button", name="Пересчитать маршрут").click()
    page.locator(".route-edit-bar .row-action-error").wait_for()
    bar_text = page.locator(".route-edit-bar").inner_text()
    check("гонка (404) → причина в полосе редактирования и «прежний маршрут сохранён»",
          "Прежний маршрут сохранён" in bar_text and "не найдены" in bar_text, bar_text)
    check("маршрут НЕ потерян — обе вкладки на месте", len(tabs()) == 2, tabs())
    check("его заказы не тронуты (o1 и o-blocked по-прежнему «запланированы»)",
          "Запланирован" in o1_row.inner_text() and "Запланирован" in ob_row.inner_text())
    check("в fake-backend маршрут v-used по-прежнему на месте с обоими заказами",
          any(r["vehicle_id"] == "v-used" and {st["order_id"] for st in r["stops"] if st["order_id"]} == {"o1", "o-blocked"}
              for r in api.routes))
    page.get_by_role("button", name="Отмена").click()
    check("после «Отмена» полоса закрыта, верхняя кнопка построения снова доступна",
          page.locator(".route-edit-bar").count() == 0
          and not page.get_by_role("button", name="Построить маршруты").is_disabled())

    # теперь отменяем этот маршрут обычным способом — возвращаемся к состоянию
    # «остался только r-locked», от которого зависят следующие сценарии
    page.locator(".route-tab", has_text="01 C 333 CC").click()
    page.get_by_role("button", name="Отменить маршрут").click()
    page.get_by_role("button", name="Да, отменить").click()
    page.wait_for_selector(".route-tab", state="detached")
    # Один оставшийся маршрут вкладок не рисует вовсе (route-tabs показывается
    # только при routes.length > 1) — опознаём его по содержимому остановок
    # (r-locked — единственный, где есть o-p2).
    panel_text = page.locator(".route-panel").inner_text()
    check("после отмены остался только r-locked",
          len(tabs()) == 0 and "Склад o-p2" in panel_text and "Склад o1" not in panel_text
          and "Склад o-blocked" not in panel_text,
          panel_text)
    o1_row.get_by_text("Новый").wait_for()
    ob_row.get_by_text("Новый").wait_for()
    check("освобождённые заказы (o1, o-blocked) снова «новые»",
          "Новый" in o1_row.inner_text() and "Новый" in ob_row.inner_text())

    page.reload()
    page.wait_for_selector(".order-row")
    check("после перезагрузки остался только начатый маршрут",
          "Маршрут для 01 B 222 BB готов" in page.locator(".route-panel").inner_text())

    # ---- Маршрут «в пути» (active) ------------------------------------
    # Кнопки-отправителя такого события в этом интерфейсе нет и не должно
    # быть — событие пишет будущее приложение водителя (см. HANDOFF.md).
    # Симулируем его напрямую HTTP-запросом (тот же fetch, что сделало бы
    # то приложение) — это ровно тот контракт, который проверяет backend-тест
    # log_rto_event, только с браузерной стороны.
    check("до события маршрут ещё не активен — кнопки на месте",
          page.get_by_role("button", name="Отменить маршрут").count() == 1)
    def post_rto_event(driver_id, route_id, with_token=True):
        # Возвращает HTTP-статус ответа — как его увидело бы приложение водителя. Теперь с
        # токеном: диспетчер вправе слать события за любого водителя (with_token=False — без входа).
        return page.evaluate(
            """async ([api, driverId, routeId, tokenKey, withToken]) => {
                const headers = { 'Content-Type': 'application/json' };
                const token = sessionStorage.getItem(tokenKey);
                if (withToken && token) headers.Authorization = 'Bearer ' + token;
                const r = await fetch(api + '/rto/events', {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ driver_id: driverId, route_id: routeId, event_type: 'drive_start' }),
                });
                return r.status;
            }""",
            [API, driver_id, route_id, TOKEN_KEY, with_token],
        )

    check("запрос события РТО БЕЗ токена отклоняется настоящими правилами (401), маршрут не тронут",
          post_rto_event("d-used", "r-locked", with_token=False) == 401
          and page.get_by_role("button", name="Отменить маршрут").count() == 1)

    # Отказы ДО записи: чужой водитель и несуществующий маршрут не должны
    # ни менять статус маршрута, ни падать голым 500.
    check("drive_start чужого водителя (d1 вместо d-used) → 409", post_rto_event("d1", "r-locked") == 409)
    check("drive_start несуществующего маршрута → 404", post_rto_event("d-used", "r-nope") == 404)
    check("drive_start несуществующего водителя → 404", post_rto_event("d-nope", "r-locked") == 404)
    check("после отказов маршрут всё ещё не активен (внутри fake-backend)",
          next(r for r in api.routes if r["route_id"] == "r-locked")["status"] == "planned")
    check("drive_start правильного водителя → 200", post_rto_event("d-used", "r-locked") == 200)
    check("статус не обновляется мгновенно без перезагрузки (в интерфейсе нет live-обновлений)",
          page.get_by_role("button", name="Отменить маршрут").count() == 1)

    page.reload()
    page.wait_for_selector(".order-row")
    panel_after_start = page.locator(".route-panel").inner_text()
    check("после перезагрузки маршрут показан как «В пути»", "В пути" in panel_after_start, panel_after_start)
    check("…и у него больше нет кнопок «Отменить»/«Изменить состав»",
          page.get_by_role("button", name="Отменить маршрут").count() == 0
          and page.get_by_role("button", name="Изменить состав").count() == 0)

    # ---- Синхронизация статуса машины/водителя с активным маршрутом -------
    # drive_start выше должен был перевести саму машину и водителя из
    # 'available' в 'on_route' (не только маршрут в 'active') — это то, чего
    # раньше не происходило вообще (см. HANDOFF.md): PATCH/DELETE машины
    # полагались только на статус, который никогда не выставлялся.
    v2_html_after_start = page.locator(".fleet-row", has_text="01 B 222 BB").inner_html()
    check("статус машины стал «В пути» (vehicles.status = 'on_route')",
          "В пути" in v2_html_after_start, v2_html_after_start[:300])
    check("собственный статус «В пути» уже объясняет недоступность — тег «занята маршрутом» рядом не дублируется",
          "уже в другом маршруте" not in page.locator(".fleet-row", has_text="01 B 222 BB").inner_text().lower())
    check("машина всё равно недоступна для выбора (через committed, а не только через статус)",
          "disabled" in (page.locator(".fleet-row", has_text="01 B 222 BB").get_attribute("class") or ""))
    check("у машины, ставшей «в рейсе», пропали кнопки «изменить»/«удалить» "
          "(manageable теперь реально сработал на настоящем переходе, а не на статичной фикстуре)",
          page.locator(".fleet-row", has_text="01 B 222 BB").locator(".row-actions").count() == 0)

    # ---- Английский интерфейс
    page.locator(".lang-btn", has_text="EN").click()
    check("подписи кнопок переведены (Edit/Delete)",
          page.locator('.order-item button[aria-label^="Edit"]').count() >= 1
          and page.locator('.order-item button[aria-label^="Delete"]').count() >= 1)

    # Chromium сам пишет в консоль «Failed to load resource … NNN» на каждый
    # неудачный ответ — в тесте их ровно десять намеренных: семь 409 (заказ в
    # маршруте, дубль госномера, машина и водитель с историей, начатый
    # маршрут — дважды: прямая отмена и отмена внутри перестроения, и
    # drive_start чужого водителя) и три 404 (гонка «заказ пропал между
    # отменой и построением», drive_start несуществующего маршрута и
    # несуществующего водителя). Остальное — ошибка.
    conflicts = [e for e in errors if "status of 409" in e]
    races = [e for e in errors if "status of 404" in e]
    unauth = [e for e in errors if "status of 401" in e]  # намеренный запрос без токена (см. post_rto_event)
    other = [e for e in errors if "status of 409" not in e and "status of 404" not in e and "status of 401" not in e]
    check("нет ошибок JS/консоли (кроме 7 намеренных 409, 3 намеренных 404 и одного намеренного 401 без токена)",
          not other and len(conflicts) == 7 and len(races) == 3 and len(unauth) == 1, errors)

    # =================================================================== Недоставленные заказы
    def fresh(api_obj, with_clock=False):
        c = make_context(browser)
        pg = c.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and "favicon" not in m.text
              and "status of 404" not in m.text and "status of 409" not in m.text and "status of 500" not in m.text else None)
        if with_clock:
            pg.clock.install()
        install_routes(pg, api_obj)
        pg.goto(API + "/")
        pg.wait_for_selector(".order-row", timeout=5000)
        return c, pg, errs

    item = lambda pg, oid: pg.locator(".order-item", has_text=f"Клиент {oid}")  # noqa: E731

    def shot(pg, name):  # скриншоты для глазной проверки вёрстки, только если задан SHOTS_DIR
        d = os.environ.get("SHOTS_DIR")
        if d:
            Path(d).mkdir(parents=True, exist_ok=True)
            pg.screenshot(path=str(Path(d) / f"{name}.png"))

    # ---- A/B. Видны с причиной; возврат в очередь делает заказ новым
    api2 = FakeApi(failed={"f1": "client_unavailable", "f2": "client_refused"})
    c2, p2, errs2 = fresh(api2)
    shot(p2, "dispatcher-failed-orders")
    check("недоставленные заказы видны в списке, у каждого своя причина на русском",
          "Клиента нет на месте" in item(p2, "f1").inner_text() and "Клиент отказался принять" in item(p2, "f2").inner_text())
    row_box = item(p2, "f1").locator(".order-row").bounding_box()
    note_box = item(p2, "f1").locator(".order-failed-note").bounding_box()
    check("вёрстка: у недоставленного текст заказа не сжат в узкую колонку (ширина строки ≥ 250px)",
          row_box["width"] >= 250, row_box)
    check("вёрстка: блок с причиной стоит ПОД строкой заказа, а не сбоку",
          note_box["y"] >= row_box["y"] + row_box["height"] - 2 and note_box["width"] >= 250, (row_box, note_box))
    check("статус недоставленного — «Не доставлен», а не голый код",
          "Не доставлен" in item(p2, "f1").inner_text() and "failed" not in item(p2, "f1").inner_text())
    check("недоставленный заказ нельзя выбрать в маршрут (нет чекбокса) и нет «изменить/удалить»",
          item(p2, "f1").locator('[role="checkbox"]').count() == 0 and item(p2, "f1").locator(".row-actions").count() == 0)
    check("у каждого недоставленного есть «Вернуть в очередь»",
          p2.get_by_role("button", name="Вернуть в очередь").count() == 2)

    item(p2, "f1").get_by_role("button", name="Вернуть в очередь").click()
    p2.locator(".order-item", has_text="Клиент f1").locator('[role="checkbox"]').wait_for(timeout=5000)
    check("возврат в очередь: ровно один POST /orders/f1/requeue",
          len(calls(api2, "POST", "/orders/f1/requeue")) == 1)
    check("заказ стал новым: «Новый», причины нет, его можно выбрать и редактировать/удалять",
          "Новый" in item(p2, "f1").inner_text() and "Причина" not in item(p2, "f1").inner_text()
          and item(p2, "f1").locator('button[aria-label^="Изменить"]').count() == 1)
    check("второй недоставленный остался как был", "Не доставлен" in item(p2, "f2").inner_text()
          and p2.get_by_role("button", name="Вернуть в очередь").count() == 1)
    item(p2, "f1").locator(".order-row").click()
    check("возвращённый заказ можно сразу выбрать для нового маршрута", "1" in p2.locator(".panel-head .count").first.inner_text())

    # ---- C. Гонка: другой диспетчер уже вернул заказ → список просто обновляется, без ошибки
    api2.orders[[o["id"] for o in api2.orders].index("f2")].update(status="new", failure_reason=None)
    item(p2, "f2").get_by_role("button", name="Вернуть в очередь").click()
    p2.locator(".order-item", has_text="Клиент f2").locator('[role="checkbox"]').wait_for(timeout=5000)
    check("409 (статус уже другой): строка обновилась по свежему списку, без сообщения об ошибке",
          "Новый" in item(p2, "f2").inner_text() and p2.locator(".row-action-error").count() == 0)
    c2.close()

    # ---- D. Заказа уже нет (404) → строка исчезает
    api3 = FakeApi(failed={"f3": "other"})
    c3, p3, errs3 = fresh(api3)
    api3.orders = [o for o in api3.orders if o["id"] != "f3"]
    item(p3, "f3").get_by_role("button", name="Вернуть в очередь").click()
    item(p3, "f3").wait_for(state="detached", timeout=5000)
    check("404: заказа больше нет — строка убрана, ошибки нет", item(p3, "f3").count() == 0 and p3.locator(".row-action-error").count() == 0)

    # ---- E. Настоящий сбой (500): понятное сообщение, кнопку можно нажать снова
    api3.orders.append({**order("f4", "failed"), "failure_reason": "cargo_damaged"})
    api3.requeue_fails = True
    p3.reload()
    p3.wait_for_selector(".order-row", timeout=5000)
    item(p3, "f4").get_by_role("button", name="Вернуть в очередь").click()
    p3.locator(".row-action-error").wait_for(timeout=5000)
    check("сбой сервера: сообщение на языке интерфейса, а не «500: boom»",
          "Не удалось вернуть заказ в очередь" in p3.locator(".row-action-error").inner_text()
          and "boom" not in p3.locator(".row-action-error").inner_text())
    check("после сбоя кнопка снова активна, заказ остался недоставленным",
          item(p3, "f4").get_by_role("button", name="Вернуть в очередь").is_enabled() and "Не доставлен" in item(p3, "f4").inner_text())
    api3.requeue_fails = False
    item(p3, "f4").get_by_role("button", name="Вернуть в очередь").click()
    p3.locator(".order-item", has_text="Клиент f4").locator('[role="checkbox"]').wait_for(timeout=5000)
    check("повторное нажатие после восстановления сервера срабатывает", "Новый" in item(p3, "f4").inner_text())
    c3.close()

    # ---- F. Все причины настоящего backend имеют перевод; списки интерфейса и backend совпадают
    reasons = sorted(FAIL_REASONS)
    api4 = FakeApi(failed={f"r-{code}": code for code in reasons})
    c4, p4, errs4 = fresh(api4)
    texts = {code: item(p4, f"r-{code}").locator(".order-failed-note .reason strong").inner_text() for code in reasons}
    check("каждая причина настоящего backend показана переводом, а не кодом",
          all(t and "_" not in t and "failReason" not in t for t in texts.values()), str(texts))
    check("у разных причин разные подписи (нет двух одинаковых)", len(set(texts.values())) == len(reasons), str(texts))
    import re as _re
    ui_codes = set(_re.findall(r"'([a-z_]+)'", (ROOT / "src/utils.js").read_text(encoding="utf-8").split("FAIL_REASON_CODES = [")[1].split("]")[0]))
    check("список причин в диспетчерском интерфейсе = FAIL_REASONS настоящего backend (ни лишних, ни недостающих)",
          ui_codes == set(FAIL_REASONS), f"интерфейс={sorted(ui_codes)} backend={reasons}")
    c4.close()

    # ---- G. Автообновление: заказ стал недоставленным, пока диспетчер смотрел на экран
    api5 = FakeApi()
    c5, p5, errs5 = fresh(api5, with_clock=True)
    before = len(calls(api5, "GET", "/orders"))
    check("до опроса заказ o2 — новый", "Новый" in item(p5, "o2").inner_text())
    api5.mark_failed("o2", "client_refused")
    p5.clock.fast_forward("00:31")
    p5.locator(".order-item", has_text="Клиент o2").get_by_role("button", name="Вернуть в очередь").wait_for(timeout=5000)
    check("через 30 с список обновился сам: o2 недоставлен, причина показана, перезагрузка не нужна",
          "Не доставлен" in item(p5, "o2").inner_text() and "Клиент отказался принять" in item(p5, "o2").inner_text())
    check("опрос — один запрос за интервал (а не шквал)", len(calls(api5, "GET", "/orders")) - before == 1,
          len(calls(api5, "GET", "/orders")) - before)

    # ---- H. Опрос не стирает выбор во время правки состава маршрута
    p5.locator(".route-tab", has_text="01 A 111 AA").click()
    p5.get_by_role("button", name="Изменить состав").click()
    p5.locator(".route-edit-bar-count").wait_for(timeout=5000)
    check("в режиме правки выбран заказ маршрута (1)", "1" in p5.locator(".route-edit-bar-count").inner_text())
    mark = len(calls(api5, "GET", "/orders"))
    p5.clock.fast_forward("01:05")
    p5.wait_for_timeout(300)
    check("в режиме правки состава опрос НЕ выполняется (иначе он снял бы выбор с запланированных заказов)",
          len(calls(api5, "GET", "/orders")) == mark, len(calls(api5, "GET", "/orders")) - mark)
    check("…и набор заказов в правке цел", "1" in p5.locator(".route-edit-bar-count").inner_text())
    p5.locator(".route-edit-bar").get_by_role("button", name="Отмена").click()
    p5.wait_for_timeout(200)
    mark = len(calls(api5, "GET", "/orders"))
    p5.clock.fast_forward("00:31")
    p5.wait_for_function("true")
    p5.wait_for_timeout(300)
    check("после выхода из правки опрос возобновился", len(calls(api5, "GET", "/orders")) > mark,
          len(calls(api5, "GET", "/orders")) - mark)
    check("ошибок JS в сценариях недоставки нет", not (errs2 or errs3 or errs4 or errs5), str(errs2 + errs3 + errs4 + errs5))
    c5.close()

    # =================================================================== ВХОД
    def anon(api_obj, with_clock=False, expired=False, token=False):
        c = make_context(browser, token=token or expired, expired=expired)
        pg = c.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and "favicon" not in m.text
              and "status of 40" not in m.text and "status of 429" not in m.text and "Failed to load resource" not in m.text else None)
        if with_clock:
            pg.clock.install()
        install_routes(pg, api_obj)
        pg.goto(API + "/")
        return c, pg, errs

    def login(pg, password, user="dima"):
        pg.get_by_label("Логин").fill(user)
        pg.get_by_label("Пароль").fill(password)
        pg.get_by_role("button", name="Войти", exact=True).click()

    # ---- 1. Без входа данных нет вообще
    api6 = FakeApi()
    c6, p6, errs6 = anon(api6)
    p6.get_by_label("Пароль").wait_for(timeout=5000)
    shot(p6, "dispatcher-login")
    check("без токена — экран входа, а не интерфейс", p6.locator(".login-card").count() == 1 and p6.locator(".order-row").count() == 0)
    check("на экране входа нет «Все сервисы в норме» (до входа это было бы неправдой) и нет кнопки «Выйти»",
          "в норме" not in p6.locator("body").inner_text() and p6.get_by_role("button", name="Выйти").count() == 0)
    check("до входа не сделано НИ ОДНОГО запроса за данными (ни заказов, ни машин, ни водителей)",
          not [c for c in api6.log if c[1] in ("/orders", "/vehicles", "/drivers")])
    check("кнопка «Войти» неактивна, пока пароль и логин пусты", p6.get_by_role("button", name="Войти", exact=True).is_disabled())
    check("поле пароля скрывает ввод (type=password)", p6.get_by_label("Пароль").get_attribute("type") == "password")

    # ---- 2. Неверный пароль
    login(p6, "неверный-пароль")
    p6.locator(".login-error").wait_for(timeout=5000)
    check("неверный пароль → «Неверный логин или пароль.» (не «401: …»), токена нет",
          p6.locator(".login-error").inner_text() == "Неверный логин или пароль."
          and p6.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')") is None)
    check("после неверного пароля интерфейс по-прежнему закрыт", p6.locator(".order-row").count() == 0)
    check("демо-кнопки после НЕВЕРНОГО пароля нет (она только для «сервер недоступен»: иначе это обход входа)",
          p6.get_by_role("button", name="Открыть демо без сервера").count() == 0)

    # ---- 3. Верный пароль: данные, токен, выход
    login(p6, PASSWORD)
    p6.locator(".order-row").first.wait_for(timeout=5000)
    check("верный пароль → интерфейс с данными", p6.locator(".order-row").count() > 0 and p6.locator(".login-card").count() == 0)
    tok = p6.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')")
    check("токен сохранён в sessionStorage и НЕ в localStorage",
          bool(tok) and tok.count(".") == 1 and p6.evaluate(f"localStorage.getItem('{TOKEN_KEY}')") is None)
    check("токен настоящий: backend-овская проверка принимает его как диспетчера",
          verify_token(AUTH_CFG, tok).role == "dispatcher")
    check("все запросы после входа ушли с токеном; ни одного отклонённого",
          len(api6.authorized_calls) >= 3 and not api6.unauthorized and not api6.unknown_endpoints,
          (api6.unauthorized, api6.unknown_endpoints))
    check("«Все сервисы в норме» и «Выйти» появились после входа",
          "в норме" in p6.locator("body").inner_text() and p6.get_by_role("button", name="Выйти").count() == 1)
    p6.get_by_role("button", name="Выйти").click()
    p6.get_by_label("Пароль").wait_for(timeout=5000)
    check("выход → экран входа, токен стёрт", p6.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')") is None)
    check("после выхода в памяти страницы нет заказов прежнего сеанса",
          p6.locator(".order-row").count() == 0 and "Клиент" not in p6.locator("body").inner_text())
    p6.reload()
    p6.get_by_label("Пароль").wait_for(timeout=5000)
    check("перезагрузка после выхода НЕ входит заново сама", p6.locator(".order-row").count() == 0)
    check("ошибок JS на пути входа/выхода нет", not errs6, str(errs6))
    c6.close()

    # ---- 4. Перебор пароля: блокировка настоящим ограничителем
    api7 = FakeApi()
    api7.throttle = LoginThrottle(max_failures=5, window_s=100)  # 100 с — НЕ кратно минуте, чтобы округление было видно
    c7, p7, errs7 = anon(api7)
    p7.get_by_label("Пароль").wait_for(timeout=5000)
    for i in range(5):
        login(p7, f"неверный-{i}")
        p7.locator(".login-error", has_text="Неверный логин или пароль").wait_for(timeout=5000)
    login(p7, PASSWORD)  # ВЕРНЫЙ пароль после пяти неудач — всё равно отказ, пока не истечёт окно
    p7.locator(".login-error", has_text="Слишком много").wait_for(timeout=5000)
    msg = p7.locator(".login-error").inner_text()
    check("после 5 неудач вход закрыт; ждать ~100 с показано как «2 мин» (округление ВВЕРХ, не «1» и не «0»)",
          "через 2 мин" in msg, msg)
    check("даже верный пароль не пускает, пока блокировка не снята", p7.locator(".order-row").count() == 0
          and p7.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')") is None)
    p7.locator(".lang-btn", has_text="EN").click()
    check("сообщение о блокировке переводится сразу при смене языка (хранится причина, а не готовый текст)",
          "Too many failed attempts" in p7.locator(".login-error").inner_text()
          and "min" in p7.locator(".login-error").inner_text(), p7.locator(".login-error").inner_text())
    c7.close()

    # ---- 5. Просроченный токен при загрузке: экран входа с пояснением, а НЕ демо-данные
    api8 = FakeApi()
    c8, p8, errs8 = anon(api8, expired=True)
    p8.get_by_label("Пароль").wait_for(timeout=8000)
    check("просроченный токен → экран входа и «Сессия истекла»", "Сессия истекла" in p8.locator("body").inner_text())
    check("при этом демо-данные НЕ подставлены (выдуманные заказы не должны сойти за настоящие)",
          p8.locator(".offline-banner").count() == 0 and p8.locator(".order-row").count() == 0)
    check("просроченный токен стёрт и повторно не отправляется", p8.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')") is None)
    c8.close()

    # ---- 6. Сессия истекла посреди работы (опрос заказов получает 401)
    api9 = FakeApi()
    c9, p9, errs9 = anon(api9, with_clock=True, token=True)
    p9.locator(".order-row").first.wait_for(timeout=5000)
    api9.force_401 = True  # секрет сменили / токен отозван
    p9.clock.fast_forward("00:31")
    p9.get_by_label("Пароль").wait_for(timeout=8000)
    check("401 посреди работы → экран входа с «Сессия истекла», без демо-данных",
          "Сессия истекла" in p9.locator("body").inner_text() and p9.locator(".offline-banner").count() == 0
          and p9.locator(".order-row").count() == 0)
    api9.force_401 = False
    login(p9, PASSWORD)
    p9.locator(".order-row").first.wait_for(timeout=5000)
    check("после повторного входа работа продолжается", p9.locator(".order-row").count() > 0 and p9.locator(".login-card").count() == 0)
    c9.close()

    # ---- 7. Сервер недоступен при входе: сообщение + демо, и демо не требует сервера
    api10 = FakeApi()
    api10.network_down = True
    c10, p10, errs10 = anon(api10)
    p10.get_by_label("Пароль").wait_for(timeout=5000)
    check("до сбоя кнопки демо нет (она только для «сервер недоступен»)", p10.get_by_role("button", name="Открыть демо без сервера").count() == 0)
    login(p10, "что-угодно")
    p10.locator(".login-error", has_text="Не удалось связаться").wait_for(timeout=5000)
    check("сервер недоступен → отдельное сообщение (не «неверный пароль») и кнопка демо",
          "Неверный логин" not in p10.locator(".login-error").inner_text()
          and p10.get_by_role("button", name="Открыть демо без сервера").count() == 1)
    p10.get_by_role("button", name="Открыть демо без сервера").click()
    p10.locator(".offline-banner").wait_for(timeout=5000)
    check("демо открывается без сервера: есть баннер демо и демо-заказы", p10.locator(".order-row").count() > 0)
    check("в демо нет ни одного запроса к данным и нет токена",
          not [c for c in api10.log if c[1] in ("/orders", "/vehicles", "/drivers")]
          and p10.evaluate(f"sessionStorage.getItem('{TOKEN_KEY}')") is None)
    check("из демо можно выйти обратно на экран входа", p10.get_by_role("button", name="Выйти").count() == 1)
    p10.get_by_role("button", name="Выйти").click()
    p10.get_by_label("Пароль").wait_for(timeout=5000)
    check("после выхода из демо — снова экран входа", p10.locator(".offline-banner").count() == 0)
    c10.close()

    # ---- 8. Коды доступа водителей
    api11 = FakeApi()
    c11, p11, errs11 = anon(api11, token=True)
    p11.locator(".order-row").first.wait_for(timeout=5000)
    p11.get_by_role("button", name="Водители").click()
    d1 = p11.locator(".drivers-row", has_text="Азиз Каримов")
    check("у водителя без кода: «Кода доступа нет» и «Выдать код»",
          "Кода доступа нет" in d1.inner_text() and d1.get_by_role("button", name="Выдать код").count() == 1)
    check("строка водителя не сломана (текст не сжат): ширина имени ≥ 100px",
          d1.locator(".drivers-name").bounding_box()["width"] >= 100, d1.locator(".drivers-name").bounding_box())
    d1.get_by_role("button", name="Выдать код").click()
    d1.locator("[data-testid=access-code-value]").wait_for(timeout=5000)
    code1 = d1.locator("[data-testid=access-code-value]").inner_text()
    import re as _re2
    shot(p11, "dispatcher-access-code")
    check("выдан настоящий код формата ABCDE-FGHJK (без путаемых букв I, L, O, U)", _re2.match(CODE_RE, code1) is not None, code1)
    check("запрос выдачи ушёл с токеном и ровно один", len(calls(api11, "POST", "/drivers/d1/access-code")) == 1)
    check("на сервере сохранён ХЕШ кода, и он совпадает с настоящим access_code_lookup_hash",
          api11.code_hashes["d1"] == access_code_lookup_hash(AUTH_CFG, code1) and code1 not in str(api11.code_hashes))
    check("сказано, что код показывается один раз, и что уже выданные входы не прерываются",
          "один раз" in d1.inner_text() and "не прерывает" in d1.inner_text())
    check("состояние стало «Код выдан …», а ссылка входа построена из VITE_DRIVER_APP_URL",
          "Код выдан" in d1.inner_text() and d1.get_by_role("button", name="Скопировать ссылку").count() == 1)
    d1.get_by_role("button", name="Скопировать код").click()
    p11.wait_for_timeout(200)
    check("«Скопировать код» кладёт в буфер именно выданный код", p11.evaluate("navigator.clipboard.readText()") == code1)
    d1.get_by_role("button", name="Скопировать ссылку").click()
    p11.wait_for_timeout(200)
    check("«Скопировать ссылку» кладёт ссылку вида <адрес приложения водителя>/?code=<код>",
          p11.evaluate("navigator.clipboard.readText()") == f"{DRIVER_APP}/?code={code1}")
    d1.get_by_role("button", name="Закрыть", exact=True).click()
    check("после «Закрыть» код с экрана исчезает и больше не показывается", d1.locator("[data-testid=access-code-value]").count() == 0)
    p11.reload()
    p11.locator(".order-row").first.wait_for(timeout=5000)
    p11.get_by_role("button", name="Водители").click()
    check("после перезагрузки код тоже не виден (его просто нет в ответах сервера)",
          code1 not in p11.locator("body").inner_text()
          and "Код выдан" in p11.locator(".drivers-row", has_text="Азиз Каримов").inner_text())
    d1 = p11.locator(".drivers-row", has_text="Азиз Каримов")
    check("если код уже есть — вместо «Выдать код» кнопки «Выдать новый код» и «Отозвать код»",
          d1.get_by_role("button", name="Выдать новый код").count() == 1 and d1.get_by_role("button", name="Отозвать код").count() == 1
          and d1.get_by_role("button", name="Выдать код", exact=True).count() == 0)
    d1.get_by_role("button", name="Выдать новый код").click()
    check("перевыдача требует подтверждения и предупреждает, что старый код перестанет работать",
          "Старый код перестанет работать" in d1.inner_text() and len(calls(api11, "POST", "/drivers/d1/access-code")) == 1)
    d1.get_by_role("button", name="Отмена").click()
    check("«Отмена» ничего не отправляет", len(calls(api11, "POST", "/drivers/d1/access-code")) == 1)
    d1.get_by_role("button", name="Выдать новый код").click()
    d1.get_by_role("alertdialog").get_by_role("button", name="Выдать новый код").click()
    d1.locator("[data-testid=access-code-value]").wait_for(timeout=5000)
    code2 = d1.locator("[data-testid=access-code-value]").inner_text()
    check("новый код отличается от прежнего, и на сервере остался хеш ТОЛЬКО нового",
          code2 != code1 and api11.code_hashes["d1"] == access_code_lookup_hash(AUTH_CFG, code2)
          and api11.code_hashes["d1"] != access_code_lookup_hash(AUTH_CFG, code1))
    d1.get_by_role("button", name="Закрыть", exact=True).click()
    d1.get_by_role("button", name="Отозвать код").click()
    check("отзыв требует подтверждения", "Отозвать код?" in d1.inner_text() and not calls(api11, "DELETE", "/drivers/d1/access-code"))
    d1.get_by_role("alertdialog").get_by_role("button", name="Отозвать код").click()
    d1.get_by_text("Кода доступа нет").wait_for(timeout=5000)
    check("после отзыва: DELETE ушёл, хеш на сервере удалён, состояние «Кода доступа нет»",
          len(calls(api11, "DELETE", "/drivers/d1/access-code")) == 1 and "d1" not in api11.code_hashes)
    check("ни один запрос кода не остался без токена", not api11.unauthorized and not api11.unknown_endpoints,
          (api11.unauthorized, api11.unknown_endpoints))
    check("ошибок JS в сценариях кодов нет", not errs11, str(errs11))
    c11.close()

    # ---- 8б. Копирование не удалось (нет буфера, браузер запретил) — НЕ говорим «Скопировано»
    api13 = FakeApi()
    c13 = make_context(browser)
    p13 = c13.new_page()
    p13.add_init_script("""
        Object.defineProperty(navigator, 'clipboard', { value: { writeText: () => Promise.reject(new Error('denied')) } });
        document.execCommand = () => false;
    """)
    install_routes(p13, api13)
    p13.goto(API + "/")
    p13.locator(".order-row").first.wait_for(timeout=5000)
    p13.get_by_role("button", name="Водители").click()
    dd = p13.locator(".drivers-row", has_text="Азиз Каримов")
    dd.get_by_role("button", name="Выдать код").click()
    dd.locator("[data-testid=access-code-value]").wait_for(timeout=5000)
    dd.get_by_role("button", name="Скопировать код").click()
    p13.wait_for_timeout(400)
    check("копирование не удалось → «Скопировано» НЕ показано (это была бы неправда), кнопка прежняя",
          dd.get_by_role("button", name="Скопировано").count() == 0 and dd.get_by_role("button", name="Скопировать код").count() == 1)
    check("при этом код по-прежнему виден на экране — его можно взять вручную",
          dd.locator("[data-testid=access-code-value]").inner_text() != "")
    c13.close()

    # ---- 9. Сбой выдачи кода — понятное сообщение
    api12 = FakeApi()
    c12, p12, errs12 = anon(api12, token=True)
    p12.locator(".order-row").first.wait_for(timeout=5000)
    p12.get_by_role("button", name="Водители").click()
    api12.drivers[:] = [d for d in api12.drivers if d["id"] != "d2"]  # водителя удалили, пока диспетчер смотрел на экран
    p12.locator(".drivers-row", has_text="Бахтиёр Юсупов").get_by_role("button", name="Выдать код").click()
    p12.locator(".row-action-error", has_text="кодом доступа").wait_for(timeout=5000)
    check("код водителю, которого уже нет (404) → понятное сообщение на языке интерфейса, а не «404: …»",
          "404" not in p12.locator(".row-action-error").inner_text())
    c12.close()

    browser.close()

sys.exit(lib.summary())
