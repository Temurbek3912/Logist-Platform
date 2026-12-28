"""
Браузерная проверка приложения водителя (frontend-driver/): настоящий
Chromium (Playwright) кликает по настоящему собранному коду (esbuild).

Backend подменяется в памяти на уровне сети — НО правила в этой подмене не
переписаны заново, а берутся из настоящих модулей backend-stack:
  * app/services/stops.py   — можно ли отметить остановку (порядок,
                              идемпотентность, статус рейса);
  * app/services/crud.py    — кто может завершить рейс, чей это рейс;
  * app/services/rto.py     — расчёт счётчиков времени за рулём.
Поэтому тест проверяет СРАЗУ и интерфейс, и его согласие с серверной
логикой. Чего он не проверяет: SQL (нужен Postgres) и HTTP-слой FastAPI —
форма ответов подмены повторяет app/routers/driver_app.py вручную.

Запуск (нужны node_modules с esbuild, react, react-dom и
`pip install playwright` + `playwright install chromium`):
    python3 scripts/e2e-driver.py
Переменные: ESBUILD — путь к esbuild (по умолчанию node_modules/.bin/esbuild);
SHOTS_DIR — если задана, в эту папку кладутся скриншоты ключевых экранов
(для глазной проверки вёрстки — автоматические проверки её не заменяют).
"""
from e2e_driver_lib import *  # noqa: F401,F403,E402
import e2e_driver_lib as lib  # noqa: E402

with sync_playwright() as pw:
    browser = pw.chromium.launch()

    # =================================================================== A. Вход по коду доступа
    api = FakeApi("planned")
    ctx, page, errors = new_page(browser, api)
    page.goto(API + "/")
    page.wait_for_selector(".gate")
    check("без сохранённой сессии показан экран входа", page.locator(".gate").count() == 1)
    check("на экране входа нет кнопки выхода", page.get_by_role("button", name="Выйти").count() == 0)
    check("до входа не сделано НИ ОДНОГО запроса к данным (рейс, РТО)",
          not [c for c in api.log if c[1].startswith(("/drivers", "/rto", "/routes"))])

    page.get_by_label("Код доступа").fill("привет")
    page.get_by_role("button", name="Войти").click()
    check("не похоже на код → подсказка сразу и БЕЗ запроса к серверу",
          "не похоже на код доступа" in page.locator(".message.error").inner_text() and not api.login_attempts)

    page.get_by_label("Код доступа").fill("ABCDE-FGHJK")  # по формату код, но не тот
    page.get_by_role("button", name="Войти").click()
    page.locator(".message.error", has_text="Неверный код доступа").wait_for()
    check("неверный код → «Неверный код доступа» из кода ошибки backend, не сырой JSON; сессии нет",
          len(api.login_attempts) == 1 and page.evaluate(f"localStorage.getItem('{SESSION_KEY}')") is None)

    typed = DRIVER_CODE.lower().replace("-", "  ")  # как могли ввести с бумажки: строчными, с пробелами
    page.get_by_label("Код доступа").fill(f"  {typed}  ")
    page.get_by_role("button", name="Войти").click()
    page.locator(".plate").wait_for()
    check("верный код (строчными, с пробелами) → основной экран", page.locator(".plate").inner_text() == "01 A 123 BC")
    saved = json.loads(page.evaluate(f"localStorage.getItem('{SESSION_KEY}')"))
    check("сессия сохранена; токен настоящий — backend-овская проверка принимает его как ЭТОГО водителя",
          saved["driverId"] == DRIVER and verify_token(AUTH_CFG, saved["token"]).driver_id == DRIVER
          and isinstance(saved["expiresAt"], int))
    check("в сохранённой сессии нет самого кода доступа (только токен)",
          DRIVER_CODE not in json.dumps(saved) and DRIVER_CODE.replace("-", "") not in json.dumps(saved))
    check("все запросы после входа ушли с токеном; ни одного отклонённого и неизвестного",
          len(api.authorized_calls) >= 2 and not api.unauthorized and not api.forbidden and not api.unknown_endpoints,
          (api.unauthorized, api.forbidden, api.unknown_endpoints))

    # =================================================================== B. Рейс ещё не начат
    check("статус «Ждёт выезда»", "Ждёт выезда" in page.locator(".state-pill.route-planned").inner_text())
    check("главная кнопка — «Выехать»", primary(page).inner_text() == "Выехать")
    nxt = page.locator(".next-stop").inner_text()
    check("первая остановка: адрес, клиент, груз, хрупкое",
          "ул. Навои, 1" in nxt and "Иванов И." in nxt and "120 кг" in nxt and "Хрупкое" in nxt)
    check("«Первая остановка», а не «Следующая»", "Первая остановка" in nxt)
    check("номер клиента — ссылка tel:", page.locator('a[href="tel:+998901234567"]').count() == 1)
    check("есть ссылки на Google и Яндекс карты",
          page.locator('a[href*="google.com/maps"]').count() == 1 and page.locator('a[href*="yandex.com/maps"]').count() == 1)
    check("до выезда нет кнопок РТО и «Срочной АЗС»",
          page.locator(".rto-controls").count() == 0 and page.locator(".btn-refuel").count() == 0)
    y = lambda sel: page.locator(sel).first.bounding_box()["y"]  # noqa: E731
    check("следующая остановка выше счётчика РТО (важнее «прямо сейчас»)",
          y(".next-stop") < y("section[aria-label='Время за рулём']"))
    check("у старта/финиша нет дублирующей подписи («Старт» один раз)",
          page.locator(".stop-row").first.inner_text().lower().count("старт") == 1
          and page.locator(".stop-row").last.inner_text().lower().count("финиш") == 1)
    check("заголовок не переносится на вторую строку",
          page.locator(".topbar-title").bounding_box()["height"] < 30)
    check("список остановок: 4 строки, «Старт» и «Финиш»",
          page.locator(".stop-row").count() == 4
          and "старт" in page.locator(".stop-row").first.inner_text().lower()
          and "финиш" in page.locator(".stop-row").last.inner_text().lower())

    shot(page, "1-planned")

    # =================================================================== C. Язык
    page.locator(".lang-btn", has_text="EN").click()
    check("переключение на английский: кнопка «Depart»", primary(page).inner_text() == "Depart")
    check("язык запомнен", page.evaluate("localStorage.getItem('logist-driver-lang')") == "en")
    page.locator(".lang-btn", has_text="O'Z").click()
    check("узбекский: кнопка «Yo'lga chiqish»", primary(page).inner_text() == "Yo'lga chiqish")
    check("узбекский: реальные данные (адрес) не переведены", "ул. Навои, 1" in page.locator(".next-stop").inner_text())
    page.locator(".lang-btn", has_text="RU").click()

    # =================================================================== D. Выехать
    primary(page).click()
    page.get_by_role("button", name="Груз забрал").wait_for()
    ev = calls(api, "POST", "/rto/events")
    check("«Выехать» → одно событие drive_start с id рейса и водителя",
          len(ev) == 1 and ev[0][1]["event_type"] == "drive_start"
          and ev[0][1]["route_id"] == "r1" and ev[0][1]["driver_id"] == DRIVER)
    check("статус «В пути»", "В пути" in page.locator(".state-pill.route-active").inner_text())
    check("счётчик: «Вы за рулём» и три кнопки РТО",
          "Вы за рулём" in page.locator(".rto-card, section[aria-label='Время за рулём']").inner_text()
          and page.locator(".rto-controls button").count() == 3)
    check("появилась «Срочная АЗС»", page.locator(".btn-refuel").count() == 1)
    check("«Следующая остановка» (уже не «Первая»)", "Следующая остановка" in page.locator(".next-stop").inner_text())

    shot(page, "2-active")

    # =================================================================== E. РТО: перерыв
    page.get_by_role("button", name="Перерыв", exact=True).click()
    page.get_by_role("button", name="Закончить перерыв").wait_for()
    check("перерыв → событие break_start", calls(api, "POST", "/rto/events")[-1][1]["event_type"] == "break_start")
    check("на перерыве: состояние «Перерыв», остальные кнопки РТО скрыты",
          "Перерыв" in page.locator(".state-pill.state-break").inner_text() and page.locator(".rto-controls button").count() == 1)
    page.get_by_role("button", name="Закончить перерыв").click()
    page.get_by_role("button", name="Продолжить движение").wait_for()
    check("конец перерыва → break_end, состояние «Стоите»",
          calls(api, "POST", "/rto/events")[-1][1]["event_type"] == "break_end"
          and "Стоите" in page.locator("section[aria-label='Время за рулём'] .state-pill").inner_text())
    page.get_by_role("button", name="Продолжить движение").click()
    page.get_by_role("button", name="Остановка", exact=True).wait_for()
    check("«Продолжить движение» → drive_start, снова три кнопки",
          calls(api, "POST", "/rto/events")[-1][1]["event_type"] == "drive_start" and page.locator(".rto-controls button").count() == 3)

    # =================================================================== F. Нет связи при чтении рейса
    # (Нажатия без связи — отдельная история, они уходят в очередь: см. e2e-offline.py.)
    api.fail_network = True
    trigger_refresh(page)
    page.locator(".message.error", has_text="Нет связи").first.wait_for()
    check("нет сети: понятное сообщение, а не «Failed to fetch»", "Нет связи с сервером" in page.locator(".message.error").first.inner_text())
    check("нет сети: ОДНО сообщение, а не два одинаковых подряд", page.locator(".message.error").count() == 1)
    check("нет сети: прежний экран остаётся (рейс не пропал)", page.locator(".plate").inner_text() == "01 A 123 BC")
    page.locator(".lang-btn", has_text="EN").click()
    check("сообщение об ошибке переводится при смене языка (хранится код, не текст)",
          "No connection" in page.locator(".message.error").first.inner_text())
    page.locator(".lang-btn", has_text="RU").click()
    api.fail_network = False
    page.get_by_role("button", name="Обновить").first.click()
    page.wait_for_function("document.querySelectorAll('.message.error').length === 0")
    check("связь вернулась → «Обновить» убирает ошибку", page.locator(".message.error").count() == 0)

    # =================================================================== G. «Уже отмечено»
    api.mark_done_behind_back(1)  # например, водитель отметил на втором устройстве
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    check("повторная отметка уже отмеченной остановки — не ошибка, а «уже была отмечена»",
          "уже была отмечена" in page.locator(".message.success").inner_text()
          and page.locator(".message.error").count() == 0)
    check("после этого экран показывает следующую остановку (доставка)",
          "пр. Амира Темура, 9" in page.locator(".next-stop").inner_text())

    # =================================================================== H. Срочная АЗС
    page.locator(".btn-refuel").click()
    check("«Срочная АЗС» сначала спрашивает подтверждение, ничего не отправляя",
          page.get_by_role("alertdialog").count() == 1 and not calls(api, "POST", "/routes/r1/emergency-refuel"))
    page.get_by_role("button", name="Отмена").click()
    check("отмена закрывает диалог без запроса",
          page.get_by_role("alertdialog").count() == 0 and not calls(api, "POST", "/routes/r1/emergency-refuel"))
    page.locator(".btn-refuel").click()
    page.get_by_role("button", name="Найти", exact=True).click()
    page.locator(".message.success", has_text="Орбита").wait_for()
    rf = calls(api, "POST", "/routes/r1/emergency-refuel")
    check("запрос с after_sequence_no = последняя пройденная точка (1) и позицией из геолокации",
          len(rf) == 1 and rf[0][1]["after_sequence_no"] == 1
          and abs(rf[0][1]["current_lat"] - 41.311) < 1e-6 and abs(rf[0][1]["current_lon"] - 69.279) < 1e-6)
    check("итог: «Добавлена АЗС «АЗС Орбита», объезд ≈ 7 мин»", "7 мин" in page.locator(".message.success").inner_text())
    check("в списке теперь 5 остановок, и АЗС стоит перед доставкой",
          page.locator(".stop-row").count() == 5 and "АЗС Орбита" in page.locator(".stop-row").nth(2).inner_text())
    check("следующая остановка — заправка, кнопка «Заправился»",
          "АЗС Орбита" in page.locator(".next-stop").inner_text() and primary(page).inner_text() == "Заправился")
    primary(page).click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    marks = calls(api, "POST", "/routes/r1/stops/")
    check("«Заправился» отмечает остановку №2 (новую АЗС), а не доставку",
          marks[-1][0] == "/routes/r1/stops/2/done")

    shot(page, "3-after-refuel")

    # =================================================================== J. Превышение лимита вождения
    api.events = [{"event_type": "drive_start", "event_time": now() - timedelta(minutes=280)}]
    page.reload()
    page.locator(".rto-alert").wait_for()
    check("280 мин без перерыва при лимите 270 → «Пора сделать перерыв»",
          "Пора сделать перерыв" in page.locator(".rto-alert").inner_text())
    y = lambda sel: page.locator(sel).first.bounding_box()["y"]  # noqa: E731
    check("предупреждение стоит НАД карточкой следующей остановки (первое, что видит водитель)",
          y(".rto-alert") < y(".next-stop"))
    check("шкала «Без перерыва» красная (100%)",
          page.locator(".meter-bar.tone-over").count() >= 1
          and page.locator(".meter-bar").first.get_attribute("aria-valuenow") == "100")

    shot(page, "4-over-limit")

    # =================================================================== I. Доставка (двойной тап) и завершение
    btn = page.get_by_role("button", name="Груз доставлен")
    before = len(calls(api, "POST", "/routes/r1/stops/3/done"))
    btn.evaluate("el => { el.click(); el.click(); }")  # два клика в одном такте — как нервный двойной тап
    page.get_by_role("button", name="Завершить рейс").wait_for()
    check("двойной тап → на сервер ушёл ОДИН запрос на отметку",
          len(calls(api, "POST", "/routes/r1/stops/3/done")) - before == 1)
    check("заказ стал delivered сразу при отметке доставки, не при завершении рейса",
          api.orders["o1"] == "delivered" and api.route["status"] == "active")
    check("все остановки пройдены → подсказка «Завершайте рейс…»", "Все остановки пройдены" in page.locator(".action-hint").inner_text())
    shot(page, "5-all-done")
    primary(page).click()
    page.locator(".empty").wait_for()
    cp = calls(api, "POST", "/routes/r1/complete")
    check("«Завершить рейс» → один запрос с driver_id", len(cp) == 1 and cp[0][1] == {"driver_id": DRIVER})
    check("после завершения: «Рейс завершён» и «Рейсов пока нет»",
          "Рейс завершён" in page.locator(".message.success").inner_text() and "Рейсов пока нет" in page.locator(".empty").inner_text())
    check("после завершения нет нижней панели действия", primary(page).count() == 0)

    # =================================================================== K. Выход
    page.get_by_role("button", name="Выйти").click()
    page.wait_for_selector(".gate")
    check("выход → экран входа, сессия стёрта", page.evaluate(f"localStorage.getItem('{SESSION_KEY}')") is None)
    page.goto(f"{API}/?driver={DRIVER}")  # СТАРАЯ ссылка вида ?driver=<id> — больше не должна никого впускать
    page.wait_for_selector(".gate")
    check("старая ссылка ?driver=<id> НЕ входит (иначе знание id водителя снова открывало бы его рейс)",
          page.locator(".gate").count() == 1 and page.locator(".plate").count() == 0)
    check("ошибок JS в консоли за весь сценарий нет", not errors, extra=str(errors))
    ctx.close()

    # =================================================================== L. Рейс отменён диспетчером
    api = FakeApi("active")
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.route = None  # диспетчер отменил рейс, пока водитель смотрел на экран
    page.get_by_role("button", name="Груз забрал").click()
    page.locator(".empty").wait_for()
    check("рейс отменён → «не найден… отменил диспетчер», а потом «Рейсов пока нет» (экран пере-читан)",
          "диспетчер его отменил" in page.locator(".message.error").inner_text()
          and "Рейсов пока нет" in page.locator(".empty").inner_text())
    ctx.close()

    # =================================================================== M. Нет разрешения на геолокацию
    api = FakeApi("active")
    ctx, page, errors = new_page(browser, api, geo=False, driver_in_storage=True)
    page.goto(API + "/")
    page.locator(".btn-refuel").wait_for()
    page.locator(".btn-refuel").click()
    page.get_by_role("button", name="Найти", exact=True).click()
    page.locator(".message.error", has_text="геопозиции").wait_for()
    check("геолокация запрещена → понятное сообщение, запрос на сервер не уходил",
          "Нет доступа к геопозиции" in page.locator(".message.error").inner_text()
          and not calls(api, "POST", "/routes/r1/emergency-refuel"))
    ctx.close()

    # =================================================================== O. На маршруте нет подходящей АЗС
    api = FakeApi("active")
    api.refuel_fails = True
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.locator(".btn-refuel").wait_for()
    page.locator(".btn-refuel").click()
    page.get_by_role("button", name="Найти", exact=True).click()
    page.locator(".message.error", has_text="АЗС").wait_for()
    check("422 «АЗС не найдена» → «Не удалось найти АЗС по маршруту», маршрут не тронут",
          "Не удалось найти АЗС" in page.locator(".message.error").inner_text() and page.locator(".stop-row").count() == 4)
    ctx.close()

    # =================================================================== N. Водителя удалили
    api = FakeApi("planned")
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.locator(".plate").wait_for()
    api.driver_exists = False
    page.reload()
    page.wait_for_selector(".gate")
    page.locator(".message.error", has_text="не найден").wait_for()
    check("водителя удалили, пока сессия хранилась на телефоне → экран входа с понятной ошибкой, сессия забыта",
          "Водитель не найден" in page.locator(".message.error").inner_text()
          and page.evaluate(f"localStorage.getItem('{SESSION_KEY}')") is None)
    ctx.close()

    # =================================================================== P. Без рейса
    api = FakeApi("planned")
    api.route = None
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.locator(".empty").wait_for()
    check("у водителя нет рейса → «Рейсов пока нет», без ошибок и кнопок РТО",
          page.locator(".message.error").count() == 0 and page.locator(".rto-controls").count() == 0)
    check("при пустом состоянии нет нижней панели", primary(page).count() == 0)
    ctx.close()

    # =================================================================== R. Не удалось ЗАБРАТЬ → доставка пропускается
    api = FakeApi("active", two_orders=True)
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.get_by_role("button", name="Груз забрал").wait_for()
    check("у забора есть «Не удалось забрать» (и нет «Не удалось доставить»)",
          page.get_by_role("button", name="Не удалось забрать").count() == 1
          and page.get_by_role("button", name="Не удалось доставить").count() == 0)
    page.get_by_role("button", name="Не удалось забрать").click()
    page.get_by_role("dialog").wait_for()
    shown = [b.get_attribute("data-reason") for b in page.get_by_role("dialog").locator("[data-reason]").all()]
    check("причины забора в окне = причины backend (список из настоящего stops.py, порядок тот же)",
          shown == list(FAIL_REASONS_BY_STOP["pickup"]), extra=str(shown))
    check("пока причина не выбрана, «Отметить» неактивна",
          page.get_by_role("button", name="Отметить", exact=True).is_disabled())
    shot(page, "6-fail-sheet")
    page.get_by_role("button", name="Назад").click()
    check("«Назад» закрывает окно, ничего не отправив",
          page.get_by_role("dialog").count() == 0 and not calls(api, "POST", "/routes/r1/stops/1/fail"))

    page.get_by_role("button", name="Не удалось забрать").click()
    page.get_by_role("radio", name="Груз не готов").click()
    check("после выбора причина помечена, «Отметить» активна",
          page.get_by_role("radio", name="Груз не готов").get_attribute("aria-checked") == "true"
          and page.get_by_role("button", name="Отметить", exact=True).is_enabled())
    page.get_by_role("button", name="Отметить", exact=True).click()
    page.locator(".message.success", has_text="пропускаем").wait_for()
    fl = calls(api, "POST", "/routes/r1/stops/1/fail")
    check("на сервер ушёл ОДИН запрос с кодом причины и driver_id",
          len(fl) == 1 and {k: v for k, v in fl[0][1].items() if k != "occurred_at"}
          == {"driver_id": DRIVER, "reason": "cargo_not_ready"})
    check("и со временем нажатия (occurred_at): корректная ISO-дата не старше минуты",
          abs((now() - parse_dt(fl[0][1]["occurred_at"])).total_seconds()) < 60)
    check("заказ A стал failed с причиной, заказ B не тронут",
          api.orders["A"] == "failed" and api.order_reasons["A"] == "cargo_not_ready" and api.orders["B"] == "in_transit")
    check("окно закрылось само", page.get_by_role("dialog").count() == 0)
    check("в списке две неудачные строки: забор A и автоматически пропущенная доставка A",
          page.locator(".stop-row.failed").count() == 2)
    rows = page.locator(".stop-row.failed")
    check("у забора A видна причина, у доставки A — «пропущено, груз не забран»",
          "Груз не готов" in rows.nth(0).inner_text() and "Пропущено" in rows.nth(1).inner_text())
    check("следующая остановка — забор заказа B (доставку A водитель не посещает)",
          "ул. Бабура, 5" in page.locator(".next-stop").inner_text())
    shot(page, "7-after-pickup-failed")

    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    check("после забора B следующая остановка — доставка B, а не пропущенная доставка A",
          "ул. Мустакиллик, 7" in page.locator(".next-stop").inner_text())
    page.get_by_role("button", name="Груз доставлен").click()
    page.get_by_role("button", name="Завершить рейс").wait_for()
    check("подсказка у «Завершить рейс» называет число недоставленных (1, а не 2 — пропуск не считается)",
          "не доставлено: 1" in page.locator(".action-hint").inner_text())
    primary(page).click()
    page.locator(".empty").wait_for()
    check("после завершения рейса A остаётся failed (не «доставлен»), B — доставлен",
          api.orders == {"A": "failed", "B": "delivered"})
    check("ошибок JS в консоли нет (неудачный забор)", not errors, extra=str(errors))
    ctx.close()

    # =================================================================== S. Не удалось ДОСТАВИТЬ
    api = FakeApi("active")
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.get_by_role("button", name="Груз забрал").wait_for()
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    page.get_by_role("button", name="Не удалось доставить").click()
    page.get_by_role("dialog").wait_for()
    shown = [b.get_attribute("data-reason") for b in page.get_by_role("dialog").locator("[data-reason]").all()]
    check("причины доставки в окне = причины backend",
          shown == list(FAIL_REASONS_BY_STOP["delivery"]), extra=str(shown))
    check("у доставки нет причины «груз не готов» (она только для забора)", "cargo_not_ready" not in shown)
    page.get_by_role("radio", name="Клиента нет на месте").click()
    page.get_by_role("button", name="Отметить", exact=True).click()
    page.locator(".message.success", has_text="остаётся в машине").wait_for()
    check("доставка неудачна: заказ failed с причиной, доставка не «пропущена автоматически»",
          api.orders["o1"] == "failed" and api.order_reasons["o1"] == "client_unavailable"
          and calls(api, "POST", "/routes/r1/stops/2/fail")[0][1]["reason"] == "client_unavailable")
    page.get_by_role("button", name="Завершить рейс").wait_for()
    check("подсказка: «не доставлено: 1»", "не доставлено: 1" in page.locator(".action-hint").inner_text())
    check("в списке одна неудачная строка (доставка), забор остался успешным",
          page.locator(".stop-row.failed").count() == 1 and page.locator(".stop-row.done").count() >= 2)
    primary(page).click()
    page.locator(".empty").wait_for()
    check("завершение рейса НЕ превратило недоставленный заказ в доставленный",
          api.orders["o1"] == "failed")
    ctx.close()

    # =================================================================== T. Устаревший экран: другое устройство уже отметило неудачу
    api = FakeApi("active")
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.fail_behind_back(1, "client_unavailable")  # на экране этого телефона забор ещё «ждёт»
    page.get_by_role("button", name="Груз забрал").click()
    page.locator(".message.error", has_text="неудачная").wait_for()
    check("«выполнено» на уже неудачной остановке — ошибка, а не молчаливый успех «доставлено»",
          "уже отмечена как неудачная" in page.locator(".message.error").inner_text()
          and api.orders["o1"] == "failed")
    page.get_by_role("button", name="Завершить рейс").wait_for()
    check("после ошибки экран перечитан: остановки пройдены, можно завершать",
          page.locator(".stop-row.failed").count() == 2)
    ctx.close()

    api = FakeApi("active")
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.get_by_role("button", name="Не удалось забрать").wait_for()
    api.fail_behind_back(1, "client_unavailable")
    page.get_by_role("button", name="Не удалось забрать").click()
    page.get_by_role("radio", name="Не нашёл адрес").click()
    page.get_by_role("button", name="Отметить", exact=True).click()
    page.locator(".message.success", has_text="уже была отмечена").wait_for()
    check("повторное «не получилось» — не ошибка; причина первого отчёта не перезаписана",
          api.order_reasons["o1"] == "client_unavailable" and page.locator(".message.error").count() == 0)
    ctx.close()

    # =================================================================== U. Нет связи в момент «не получилось»
    # Раньше без связи показывалась ошибка и ничего не сохранялось. Теперь действие встаёт в очередь:
    # экран обновляется сразу, а на сервер оно уходит, когда вернётся связь.
    api = FakeApi("active")
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.get_by_role("button", name="Не удалось забрать").wait_for()
    page.get_by_role("button", name="Не удалось забрать").click()
    page.get_by_role("radio", name="Клиента нет на месте").click()
    api.fail_network = True
    page.get_by_role("button", name="Отметить", exact=True).click()
    page.locator(".sync-pending").wait_for()
    check("нет связи: ошибки нет, экран уже показывает неудачный забор, заказ на сервере пока не тронут",
          page.locator(".message.error").count() == 0 and page.locator(".stop-row.failed").count() == 2
          and api.orders["o1"] == "in_transit")
    check("баннер: «Не отправлено: 1»", "Не отправлено: 1" in page.locator(".sync-pending").inner_text())
    go_online(page, api)
    page.locator(".sync-pending").wait_for(state="detached")
    check("связь вернулась → отметка дошла ровно один раз, заказ failed с причиной",
          len(calls(api, "POST", "/routes/r1/stops/1/fail")) == 1 and api.orders["o1"] == "failed"
          and api.order_reasons["o1"] == "client_unavailable")
    ctx.close()

    # =================================================================== V. Остальные состояния без «не получилось»
    api = FakeApi("planned")
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.get_by_role("button", name="Выехать").wait_for()
    check("до выезда «не получилось» нет", page.locator(".btn-fail-link").count() == 0)
    ctx.close()

    api = FakeApi("active")
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.get_by_role("button", name="Не удалось забрать").wait_for()
    page.locator(".btn-refuel").click()
    page.get_by_role("button", name="Найти", exact=True).click()
    page.locator(".message.success", has_text="Орбита").wait_for()
    check("следующая остановка — заправка: у неё «не получилось» нет (неудачным бывает только забор/доставка)",
          page.locator(".btn-fail-link").count() == 0 and primary(page).inner_text() == "Заправился")
    ctx.close()

    # Escape закрывает окно
    api = FakeApi("active")
    ctx, page, errors = new_page(browser, api, driver_in_storage=True)
    page.goto(API + "/")
    page.get_by_role("button", name="Не удалось забрать").click()
    page.get_by_role("dialog").wait_for()
    page.keyboard.press("Escape")
    check("Escape закрывает окно «не получилось» без отправки",
          page.get_by_role("dialog").count() == 0 and not calls(api, "POST", "/routes/r1/stops/1/fail"))
    ctx.close()

    # =================================================================== БЕЗОПАСНОСТЬ: вход и сессия
    def code_input(pg, text):
        pg.get_by_label("Код доступа").fill(text)
        pg.get_by_role("button", name="Войти").click()

    # ---- S1. Те же строки, что у backend: решение «похоже на код» в интерфейсе = в настоящем normalize_access_code
    api = FakeApi("planned")
    api.throttle = LoginThrottle(10_000, 900)   # в этом сценарии блокировка не нужна
    ctx, page, errors = new_page(browser, api)
    page.goto(API + "/")
    page.wait_for_selector(".gate")
    samples = ["ABCDE-FGHJK", "abcde fghjk", "ABCDEFGHJK", "A-B-C-D-E-F-G-H-J-K", "OIL0O1LI0O", "0123456789", "ZZZZZ-ZZZZZ",
               "ABCDE-FGHJ", "ABCDE-FGHJKM", "ABCDE-FGHJU", "ABCDE-FGHJK!", "", "   ", "ПРИВЕТ-ПРИВЕ", "ABCDE_FGHJK", "ABCDE FGHJ K"]
    mismatches = []
    for sample in samples:
        before = len(api.login_attempts)
        code_input(page, sample)
        expected = normalize_access_code(sample) is not None
        sent = False
        for _ in range(40):                       # до 2 с ждём, пока запрос дойдёт до подмены сервера
            if len(api.login_attempts) > before:
                sent = True
                break
            page.wait_for_timeout(50)
        if sent != expected:
            mismatches.append((sample, "интерфейс отправил" if sent else "интерфейс отклонил", "backend: код" if expected else "backend: не код"))
    check(f"решение «это похоже на код» совпадает с настоящим backend на {len(samples)} строках (регистр, пробелы, дефисы, O/0, I/L/1, U, лишние символы)",
          not mismatches, str(mismatches))
    ctx.close()

    # ---- S2. Перебор: блокировка настоящим ограничителем, сообщение в минутах «вверх», перевод на лету
    api = FakeApi("planned")
    api.throttle = LoginThrottle(5, 100)         # 100 с — не кратно минуте, чтобы округление было видно
    ctx, page, errors = new_page(browser, api)
    page.goto(API + "/")
    page.wait_for_selector(".gate")
    for i in range(5):
        code_input(page, f"ABCDE-FGHJ{'KMNPQ'[i]}")
        page.locator(".message.error", has_text="Неверный код доступа").wait_for()
        page.get_by_label("Код доступа").fill("")
    code_input(page, DRIVER_CODE)               # ВЕРНЫЙ код после пяти неудач — всё равно отказ, пока не истечёт окно
    page.locator(".message.error", has_text="Слишком много").wait_for()
    check("после 5 неудач ждать ~100 с показано как «2 мин» (округление вверх, не «1» и не «0»)",
          "через 2 мин" in page.locator(".message.error").inner_text(), page.locator(".message.error").inner_text())
    check("даже верный код не пускает, пока блокировка не снята; сессии нет",
          page.locator(".plate").count() == 0 and page.evaluate(f"localStorage.getItem('{SESSION_KEY}')") is None)
    page.locator(".lang-btn", has_text="EN").click()
    check("сообщение о блокировке переводится сразу при смене языка",
          "Too many failed attempts" in page.locator(".message.error").inner_text()
          and "2 min" in page.locator(".message.error").inner_text(), page.locator(".message.error").inner_text())
    ctx.close()

    # ---- S3. Ссылка от диспетчера: ?code=
    api = FakeApi("planned")
    ctx, page, errors = new_page(browser, api)
    page.goto(f"{API}/?foo=1&code={DRIVER_CODE}")
    page.locator(".plate").wait_for()
    check("ссылка ?code=<код> входит сразу, без ввода",  page.locator(".gate").count() == 0)
    check("код стёрт из адресной строки (остальные параметры сохранены)", "code=" not in page.url and page.url.endswith("?foo=1"), page.url)
    dump = page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    check("кода нет ни в localStorage, ни в sessionStorage — только токен",
          DRIVER_CODE not in dump and DRIVER_CODE.replace("-", "") not in dump)
    check("приложению отправлен нормализованный код (10 символов), на сервер ушла одна попытка входа",
          api.login_attempts == [DRIVER_CODE.replace("-", "")], api.login_attempts)
    ctx.close()

    api = FakeApi("planned")
    ctx, page, errors = new_page(browser, api)
    page.goto(f"{API}/?code=ABCDEFGHJK")
    page.locator(".message.error", has_text="Неверный код доступа").wait_for()
    check("ссылка с неверным кодом → экран входа с понятной ошибкой, и код всё равно стёрт из адреса",
          page.locator(".gate").count() == 1 and "code=" not in page.url, page.url)
    ctx.close()

    api = FakeApi("planned")
    ctx, page, errors = new_page(browser, api, session="valid")
    page.goto(f"{API}/?code=ZZZZZZZZZZ")
    page.locator(".plate").wait_for()
    check("если водитель УЖЕ вошёл, чужая ссылка его вход не перезаписывает (и попытки входа нет)",
          not api.login_attempts and page.locator(".plate").inner_text() == "01 A 123 BC" and "code=" not in page.url, (api.login_attempts, page.url))
    ctx.close()

    # ---- S4. Срок сессии
    api = FakeApi("planned")
    ctx, page, errors = new_page(browser, api, session="expired_locally")
    page.goto(API + "/")
    page.wait_for_selector(".gate")
    check("срок сессии, записанный на телефоне, вышел → экран входа и «Сессия истекла», НИ ОДНОГО запроса с мёртвым токеном",
          "Сессия истекла" in page.locator(".message.error").inner_text() and not api.log and not api.unauthorized)
    check("мёртвая сессия стёрта с телефона", page.evaluate(f"localStorage.getItem('{SESSION_KEY}')") is None)
    ctx.close()

    api = FakeApi("planned")
    ctx, page, errors = new_page(browser, api, session="expired_on_server")
    page.goto(API + "/")
    page.locator(".message.error", has_text="Сессия истекла").wait_for()
    check("сервер счёл токен просроченным → экран входа и «Сессия истекла», сессия стёрта, данных нет",
          page.locator(".gate").count() == 1 and page.locator(".plate").count() == 0
          and page.evaluate(f"localStorage.getItem('{SESSION_KEY}')") is None and any(u[2] == "expired" for u in api.unauthorized),
          api.unauthorized)
    ctx.close()

    api = FakeApi("active")
    ctx, page, errors = new_page(browser, api, session="valid")
    page.goto(API + "/")
    page.locator(".plate").wait_for()
    api.force_401 = True                        # сменили секрет / токен отозван посреди рейса
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # приложение перечитывает данные при возврате на вкладку
    page.locator(".gate").wait_for()
    check("401 посреди работы → экран входа с «Сессия истекла», сессия стёрта, экран с рейсом убран",
          "Сессия истекла" in page.locator(".message.error").inner_text() and page.locator(".plate").count() == 0
          and page.evaluate(f"localStorage.getItem('{SESSION_KEY}')") is None)
    api.force_401 = False
    code_input(page, DRIVER_CODE)
    page.locator(".plate").wait_for()
    check("после повторного ввода кода работа продолжается", page.locator(".gate").count() == 0)
    ctx.close()

    # ---- S5. Чужой токен
    api = FakeApi("planned")
    ctx, page, errors = new_page(browser, api, session="other_drivers_token")
    page.goto(API + "/")
    page.locator(".message.error", has_text="Нет доступа").wait_for()
    check("токен ДРУГОГО водителя при подставленном чужом id (правка localStorage) → сервер отвечает 403, рейс НЕ показан",
          page.locator(".plate").count() == 0 and api.forbidden and all(f[2] == "other driver" for f in api.forbidden)
          and not api.authorized_calls, (api.forbidden, api.authorized_calls))
    ctx.close()

    api = FakeApi("planned")
    ctx, page, errors = new_page(browser, api, session="dispatcher_token")
    page.goto(API + "/")
    page.locator(".plate").wait_for()
    check("токен диспетчера действует и за водителя (диспетчер вправе всё, что водитель)",
          page.locator(".plate").inner_text() == "01 A 123 BC" and not api.forbidden)
    ctx.close()

    # ---- S6. Нет связи при входе
    api = FakeApi("planned")
    api.fail_network = True
    ctx, page, errors = new_page(browser, api)
    page.goto(API + "/")
    page.wait_for_selector(".gate")
    code_input(page, DRIVER_CODE)
    page.locator(".message.error", has_text="Нет связи").wait_for()
    check("нет связи при входе → «Нет связи», а не «неверный код»; сессии нет",
          "Неверный код" not in page.locator(".message.error").inner_text()
          and page.evaluate(f"localStorage.getItem('{SESSION_KEY}')") is None)
    api.fail_network = False
    code_input(page, DRIVER_CODE)
    page.locator(".plate").wait_for()
    check("связь вернулась → тот же код входит с первой попытки (ничего не заблокировалось)", page.locator(".gate").count() == 0)
    ctx.close()

    browser.close()

sys.exit(lib.summary())
