"""
Браузерная проверка ОФЛАЙН-ОЧЕРЕДИ приложения водителя (frontend-driver/): настоящий Chromium нажимает
кнопки в настоящем собранном коде, а связь пропадает и возвращается.

Подмена backend (e2e_driver_lib.py) для этих сценариев умеет то, чего не было раньше:
  * принимает время действия с телефона (`occurred_at`, `event_time`) и проверяет его НАСТОЯЩИМ
    app/services/offline.py::resolve_event_time (не из будущего, не старше суток, не раньше последнего события);
  * требует, чтобы `client_event_id` был UUID (как pydantic в app/routers/rto.py) и не записывает событие
    РТО второй раз при повторной отправке (как ON CONFLICT DO NOTHING);
  * умеет «обработать запрос и оборвать ответ» (api.drop_responses), «упасть с 500» (api.http_errors) и
    «задержать ответ чтения, пока на экране что-то нажали» (api.hold_gets + release_held).

Что НЕ проверяется: настоящая нестабильная сеть телефона (связь «пропадает» подменой запросов, а не радиоэфиром),
фоновая работа при погашенном экране, SQL и HTTP-слой FastAPI.

Запуск: python3 scripts/e2e-offline.py (нужны те же зависимости, что у e2e-driver.py).
"""
from e2e_driver_lib import *  # noqa: F401,F403,E402
import e2e_driver_lib as lib  # noqa: E402

QUEUE_KEY = "logist-driver-queue"


def boot(browser, api, init=None, **kw):
    """Открыть приложение уже вошедшим водителем. `init` — JS, который выполнится до загрузки приложения."""
    ctx, page, errors = new_page(browser, api, driver_in_storage=True, **kw)
    if init:
        page.add_init_script(init)
    page.goto(API + "/")
    return ctx, page, errors


def wait_until(page, pred, timeout_ms=6000, step=100):
    waited = 0
    while waited <= timeout_ms:
        if pred():
            return True
        page.wait_for_timeout(step)
        waited += step
    return False


def code_input(pg, text):
    pg.get_by_label("Код доступа").fill(text)
    pg.get_by_role("button", name="Войти").click()


def row_class(page, n):
    return page.locator(".stop-row").nth(n).get_attribute("class") or ""


# Первая пауза автоповтора очереди — 5 с (queue.js::BASE_DELAY_MS). Ожидания «очередь ушла» здесь короче
# этой паузы: иначе тест проходил бы и без события «связь вернулась» / кнопки / возврата на экран —
# просто потому, что очередь через 5 с отправилась бы сама по таймеру.
FAST = 3000
# После нажатия кнопки на ~0.8 с серые (App.jsx::TAP_GUARD_MS). Проверяя «кнопка серая из-за очереди»,
# сначала пережидаем это время — иначе проверка проходила бы из-за «остывания», а не из-за очереди.
TAP_COOLDOWN_MS = 1100


def pending_text(page):
    return page.locator(".sync-pending").inner_text() if page.locator(".sync-pending").count() else ""


with sync_playwright() as pw:
    browser = pw.chromium.launch()

    # =============================================== Q1–Q3. Без связи → перезагрузка → связь вернулась
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    check("пока всё отправлено, баннера «Не отправлено» нет", page.locator(".sync-pending").count() == 0)

    api.fail_network = True
    tapped_at = now()
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    check("без связи экран ответил сразу: следующая остановка — доставка",
          "пр. Амира Темура, 9" in page.locator(".next-stop").inner_text())
    check("без связи нет красной ошибки — нажатие не потеряно, а ждёт отправки",
          page.locator(".message.error").count() == 0)
    check("баннер: «Не отправлено: 1»", "Не отправлено: 1" in pending_text(page))
    check("строка забора в списке уже отмечена", "done" in row_class(page, 1))
    page.locator(".lang-btn", has_text="EN").click()
    check("баннер переводится при смене языка (EN)", "Not sent: 1" in pending_text(page))
    page.locator(".lang-btn", has_text="O'Z").click()
    check("баннер переводится при смене языка (UZ)", "Yuborilmagan: 1" in pending_text(page))
    page.locator(".lang-btn", has_text="RU").click()

    q = stored_queue(page)
    check("в памяти телефона одна запись: отметка забора, рейс и водитель верные, время — момент нажатия",
          len(q) == 1 and q[0]["type"] == "stop_done" and q[0]["sequenceNo"] == 1 and q[0]["routeId"] == "r1"
          and q[0]["driverId"] == DRIVER and abs((parse_dt(q[0]["occurredAt"]) - tapped_at).total_seconds()) < 3, str(q))
    check("до сервера ничего не дошло", not calls(api, "POST", "/routes/r1/stops") and not api.received)
    item_id = q[0]["id"]

    page.reload()
    page.locator(".sync-pending").wait_for()
    q2 = stored_queue(page)
    check("перезагрузка без связи: очередь жива (та же запись) и баннер на месте",
          len(q2) == 1 and q2[0]["id"] == item_id and "Не отправлено: 1" in pending_text(page))
    check("перезагрузка без связи: приложение не упало (ошибок JS нет)", not errors, str(errors))

    page.wait_for_timeout(1500)  # чтобы время нажатия и время отправки заметно различались
    go_online(page, api)
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    rec = [x for x in api.received if x[0] == "/routes/r1/stops/1/done"]
    check("связь вернулась → отметка дошла ровно один раз", len(rec) == 1, str(len(rec)))
    claimed = parse_dt(rec[0][1]["occurred_at"])
    check("в запросе время НАЖАТИЯ, а не отправки (разница с получением ≥ 1.4 с)",
          (rec[0][2] - claimed).total_seconds() >= 1.4, str((rec[0][2] - claimed).total_seconds()))
    check("на сервере остановка записана временем нажатия", api.route["stops"][1]["actual_departure"] == claimed)
    check("очередь на телефоне пуста", stored_queue(page) == [])
    page.wait_for_function("document.querySelectorAll('.message.error').length === 0")
    check("после отправки экран сверился с сервером: следующая — доставка, ошибок нет",
          "пр. Амира Темура, 9" in page.locator(".next-stop").inner_text() and page.locator(".message.error").count() == 0)
    ctx.close()

    # =============================================== Q4. Потерянный ответ на отметку остановки
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.drop_responses = 1
    page.get_by_role("button", name="Груз забрал").click()
    check("ответ потерян: запрос на сервер ДОШЁЛ", wait_until(page, lambda: len(api.received) == 1))
    first_time = api.route["stops"][1]["actual_departure"]
    check("сервер отметку принял", first_time is not None)
    page.wait_for_timeout(300)
    check("телефон об этом не знает: отметка всё ещё «не отправлена»", "Не отправлено: 1" in pending_text(page))
    page.get_by_role("button", name="Отправить сейчас").click()
    page.locator(".message.success", has_text="уже была отмечена").wait_for(timeout=FAST)
    check("повтор → сервер отвечает «уже отмечено» — водитель видит это, а не ошибку",
          page.locator(".message.error").count() == 0)
    rec = [x for x in api.received if x[0] == "/routes/r1/stops/1/done"]
    check("запрос ушёл дважды, оба с одним и тем же временем нажатия",
          len(rec) == 2 and rec[0][1]["occurred_at"] == rec[1][1]["occurred_at"])
    check("повтор НЕ перезаписал отметку на сервере", api.route["stops"][1]["actual_departure"] == first_time)
    check("очередь опустела", page.locator(".sync-pending").count() == 0 and stored_queue(page) == [])
    ctx.close()

    # =============================================== Q5. Потерянный ответ на событие РТО (дедупликация)
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Остановка", exact=True).wait_for()
    api.drop_responses = 1
    page.get_by_role("button", name="Остановка", exact=True).click()
    check("ответ потерян: событие на сервер дошло", wait_until(page, lambda: len(api.received) == 1))
    page.wait_for_timeout(300)
    check("экран сразу показал «Стоите» (не ждал ответа)",
          "Стоите" in page.locator("section[aria-label='Время за рулём'] .state-pill").inner_text())
    page.get_by_role("button", name="Отправить сейчас").click()
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    rt = [x for x in api.received if x[0] == "/rto/events"]
    cids = {x[1]["client_event_id"] for x in rt}
    check("запрос ушёл дважды, оба с ОДНИМ client_event_id и одним event_time",
          len(rt) == 2 and len(cids) == 1 and rt[0][1]["event_time"] == rt[1][1]["event_time"])
    check("client_event_id — настоящий UUID (иначе сервер ответил бы 422 и событие пропало)",
          bool(re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", next(iter(cids)))))
    check("на сервере событие записано ОДИН раз: выезд (был) и остановка (одна)",
          [e["event_type"] for e in api.events] == ["drive_start", "drive_pause"], str(api.events))
    check("событие записано временем нажатия", api.events[-1]["event_time"] == parse_dt(rt[0][1]["event_time"]))
    ctx.close()

    # =============================================== Q6. «Выехать» без связи, затем отметка — порядок сохранён
    api = FakeApi("planned")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Выехать").wait_for()
    api.fail_network = True
    page.get_by_role("button", name="Выехать").click()
    page.get_by_role("button", name="Груз забрал").wait_for()
    check("«Выехать» без связи: рейс «В пути», счётчик «Вы за рулём», появились кнопки РТО и «Срочная АЗС»",
          "В пути" in page.locator(".state-pill.route-active").inner_text()
          and "Вы за рулём" in page.locator("section[aria-label='Время за рулём']").inner_text()
          and page.locator(".rto-controls button").count() == 3 and page.locator(".btn-refuel").count() == 1)
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    check("в очереди два действия: «Не отправлено: 2»", "Не отправлено: 2" in pending_text(page))
    check("в памяти порядок: выезд, потом отметка забора",
          [(i["type"], i.get("eventType") or i.get("sequenceNo")) for i in stored_queue(page)]
          == [("rto_event", "drive_start"), ("stop_done", 1)])
    go_online(page, api)
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    order = [(m, p) for m, p, _b in api.log if m == "POST"]
    check("на сервер ушло по порядку: сначала выезд, потом отметка (без выезда сервер отказал бы: рейс не начат)",
          order == [("POST", "/rto/events"), ("POST", "/routes/r1/stops/1/done")], str(order))
    check("рейс на сервере «active», забор отмечен, ошибок на экране нет",
          api.route["status"] == "active" and api.route["stops"][1]["actual_departure"] is not None
          and page.locator(".message.error").count() == 0)
    ctx.close()

    # =============================================== Q6b. Перерыв без связи: счётчик меняется сразу
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Перерыв", exact=True).wait_for()
    api.fail_network = True
    page.get_by_role("button", name="Перерыв", exact=True).click()
    page.get_by_role("button", name="Закончить перерыв").wait_for()
    check("«Перерыв» без связи: состояние «Перерыв», остальные кнопки РТО скрыты, баннер на месте",
          page.locator(".state-pill.state-break").count() == 1 and page.locator(".rto-controls button").count() == 1
          and "Не отправлено: 1" in pending_text(page))
    go_online(page, api)
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    check("перерыв дошёл ровно один раз, со временем нажатия",
          [e["event_type"] for e in api.events] == ["drive_start", "break_start"]
          and api.events[-1]["event_time"] == parse_dt(api.received[0][1]["event_time"]))
    ctx.close()

    # =============================================== Q7. Сервер отказал (рейс отменён) — водитель предупреждён, очередь не застряла
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.fail_network = True
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    api.route = None  # диспетчер отменил рейс, пока телефон был без связи
    go_online(page, api)
    page.locator(".sync-rejected").wait_for(timeout=FAST)
    txt = page.locator(".sync-rejected").inner_text()
    check("отказ показан: что не принято (с адресом остановки) и почему (рейс отменён диспетчером)",
          "Не принято" in txt and "ул. Навои, 1" in txt and "диспетчер его отменил" in txt, txt)
    check("отказавшее действие убрано из очереди (не повторяется вечно) и из памяти телефона",
          page.locator(".sync-pending").count() == 0 and stored_queue(page) == [])
    page.locator(".empty").wait_for()
    check("экран перечитан: «Рейсов пока нет»", "Рейсов пока нет" in page.locator(".empty").inner_text())
    page.locator(".lang-btn", has_text="EN").click()
    check("сообщение об отказе переводится при смене языка",
          "Not accepted" in page.locator(".sync-rejected").inner_text())
    page.locator(".lang-btn", has_text="RU").click()
    page.locator(".sync-rejected .link-btn").click()
    check("сообщение закрывается крестиком", page.locator(".sync-rejected").count() == 0)
    ctx.close()

    # =============================================== Q7b. Отказ первого действия не блокирует следующие
    api = FakeApi("active", two_orders=True)
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.fail_network = True
    page.get_by_role("button", name="Груз забрал").click()           # забор A (остановка 1)
    page.get_by_role("button", name="Груз забрал").click()           # забор B (остановка 2) — кнопка та же, после «остывания»
    page.get_by_role("button", name="Груз доставлен").wait_for()
    check("без связи отмечены два забора: «Не отправлено: 2»", "Не отправлено: 2" in pending_text(page))
    api.fail_behind_back(1, "client_unavailable")  # на другом устройстве забор A уже отмечен как неудачный
    go_online(page, api)
    page.locator(".sync-rejected").wait_for(timeout=FAST)
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    check("первая отметка отклонена (остановка уже неудачная), но вторая ПРОШЛА — очередь не застряла",
          "уже отмечена как неудачная" in page.locator(".sync-rejected").inner_text()
          and api.route["stops"][2]["actual_departure"] is not None)
    ctx.close()

    # =============================================== Q8. «Завершить рейс» и «Срочная АЗС» — только при пустой очереди
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    check("при пустой очереди «Срочная АЗС» доступна", page.locator(".btn-refuel").is_enabled())
    api.fail_network = True
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").click()
    page.get_by_role("button", name="Завершить рейс").wait_for()
    page.wait_for_timeout(TAP_COOLDOWN_MS)  # «остывание» после нажатия кончилось: серой кнопку теперь держит только очередь
    check("все остановки отмечены, но очередь не ушла: «Завершить рейс» серая, и подсказка говорит почему",
          primary(page).is_disabled() and "должны уйти" in page.locator(".action-hint").inner_text())
    check("«Срочная АЗС» тоже недоступна, с пояснением",
          page.locator(".btn-refuel").is_disabled() and "станет доступна" in page.locator(".blocked-hint").inner_text())
    check("ни завершения, ни заправки на сервер не ушло",
          not calls(api, "POST", "/routes/r1/complete") and not calls(api, "POST", "/routes/r1/emergency-refuel"))
    go_online(page, api)
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    page.wait_for_function("!document.querySelector('.action-bar .btn-primary').disabled")
    check("очередь ушла → «Завершить рейс» стала доступна, подсказка прежняя («Все остановки пройдены»)",
          primary(page).is_enabled() and "Все остановки пройдены" in page.locator(".action-hint").inner_text())
    check("«Срочная АЗС» снова доступна", page.locator(".btn-refuel").is_enabled())
    primary(page).click()
    page.locator(".empty").wait_for()
    check("рейс завершён, заказ доставлен (доставка отмечена именно очередью)",
          api.orders["o1"] == "delivered" and len(calls(api, "POST", "/routes/r1/complete")) == 1)
    ctx.close()

    # =============================================== Q9. Двойной тап
    api = FakeApi("active", two_orders=True)
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.fail_network = True
    page.locator(".action-bar .btn-primary").dblclick()
    page.wait_for_timeout(300)
    check("двойной тап = ОДНО действие в очереди (второй тап не отметил следующую остановку)",
          len(stored_queue(page)) == 1 and "Не отправлено: 1" in pending_text(page), str(stored_queue(page)))
    check("следующая остановка — второй забор (его никто не пропустил)",
          "ул. Бабура, 5" in page.locator(".next-stop").inner_text())
    ctx.close()

    # Быстрый, но «человеческий» повторный тап: через 0.3 с на том же месте. Кнопка на этом месте уже другая
    # (следующая остановка), и случайно отметить её нельзя.
    api = FakeApi("active", two_orders=True)
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.fail_network = True
    box = page.locator(".action-bar .btn-primary").bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.click(cx, cy)
    page.wait_for_timeout(300)
    page.mouse.click(cx, cy)
    page.wait_for_timeout(300)
    check("повторный тап через 0.3 с игнорируется: в очереди одно действие",
          len(stored_queue(page)) == 1, str(stored_queue(page)))
    page.wait_for_timeout(TAP_COOLDOWN_MS)
    page.mouse.click(cx, cy)
    page.wait_for_timeout(300)
    check("а тап через секунду — уже новое намеренное действие (вторая остановка)",
          len(stored_queue(page)) == 2 and [i["sequenceNo"] for i in stored_queue(page)] == [1, 2])
    ctx.close()

    # =============================================== Q10. Выход с неотправленными действиями
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.fail_network = True
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    page.get_by_role("button", name="Выйти", exact=True).click()
    page.get_by_role("alertdialog").wait_for()
    dlg = page.get_by_role("alertdialog").inner_text()
    check("выход с очередью: вопрос с числом действий, а не молчаливый выход",
          "Выйти без отправки" in dlg and "Не отправлено: 1" in dlg and page.locator(".gate").count() == 0, dlg)
    page.get_by_role("button", name="Остаться").click()
    check("«Остаться» закрывает вопрос; водитель на месте, очередь цела",
          page.get_by_role("alertdialog").count() == 0 and page.locator(".plate").count() == 1
          and len(stored_queue(page)) == 1)
    page.get_by_role("button", name="Выйти", exact=True).click()
    page.get_by_role("button", name="Выйти и потерять").click()
    page.wait_for_selector(".gate")
    check("«Выйти и потерять» → экран входа; сессия и очередь на телефоне стёрты",
          page.evaluate(f"localStorage.getItem('{SESSION_KEY}')") is None and stored_queue(page) == [])
    api.fail_network = False
    code_input(page, DRIVER_CODE)
    page.locator(".plate").wait_for()
    page.get_by_role("button", name="Груз забрал").wait_for()
    check("после нового входа потерянное действие не воскресло: ничего не отправлено, забор ждёт отметки",
          not calls(api, "POST", "/routes/r1/stops") and page.locator(".sync-pending").count() == 0)
    ctx.close()

    # =============================================== Q10b. Выход без очереди — без вопросов
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    page.get_by_role("button", name="Выйти", exact=True).click()
    page.wait_for_selector(".gate")
    check("очередь пуста → «Выйти» выходит сразу, без вопроса", page.get_by_role("alertdialog").count() == 0)
    ctx.close()

    # =============================================== Q11. Сессия истекла при отправке (401): очередь не теряется
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.fail_network = True
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    queued_at = stored_queue(page)[0]["occurredAt"]
    api.force_401 = True
    go_online(page, api)
    page.wait_for_selector(".gate")
    check("401 при отправке → экран входа с «Сессия истекла»",
          "Сессия истекла" in page.locator(".message.error").inner_text())
    check("401 НЕ стирает очередь: отметка по-прежнему на телефоне", len(stored_queue(page)) == 1)
    api.force_401 = False
    code_input(page, DRIVER_CODE)
    page.locator(".plate").wait_for()
    check("после нового входа очередь доходит сама, сразу", wait_until(page, lambda: len(api.received) == 1, timeout_ms=FAST))
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    check("доходит с ИСХОДНЫМ временем нажатия (не со временем нового входа)",
          api.route["stops"][1]["actual_departure"] == parse_dt(queued_at) and stored_queue(page) == [])
    ctx.close()

    # =============================================== Q12. Очередь чужого водителя на телефоне
    own = {"id": "own1", "type": "stop_done", "driverId": DRIVER, "routeId": "r1", "sequenceNo": 1,
           "occurredAt": (now() - timedelta(seconds=30)).isoformat()}
    foreign = {"id": "f1", "type": "stop_done", "driverId": OTHER_DRIVER, "routeId": "r1", "sequenceNo": 1,
               "occurredAt": (now() - timedelta(seconds=40)).isoformat()}
    seed = ("if (!sessionStorage.getItem('e2e-queue')) { "
            f"localStorage.setItem('{QUEUE_KEY}', JSON.stringify({json.dumps([foreign, own])})); "
            "sessionStorage.setItem('e2e-queue', '1'); }")
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api, init=seed)
    page.locator(".plate").wait_for()
    check("своё действие из очереди на телефоне отправилось при открытии приложения",
          wait_until(page, lambda: api.route["stops"][1]["actual_departure"] is not None, timeout_ms=FAST))
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    check("чужое действие НЕ отправлено никогда: нет ни одного запроса от имени другого водителя, 403 не было",
          not api.forbidden and all(b.get("driver_id") in (DRIVER, None) for _p, b in
                                    [(p, b) for _m, p, b in api.log if b]), str(api.forbidden))
    check("чужое действие стёрто с телефона, баннера нет", stored_queue(page) == [] and page.locator(".sync-pending").count() == 0)
    ctx.close()

    # =============================================== Q13. Телефон не даёт сохранить очередь
    blocker = ("(() => { const orig = Storage.prototype.setItem; Storage.prototype.setItem = function (k, v) { "
               f"if (k === '{QUEUE_KEY}') throw new DOMException('full', 'QuotaExceededError'); "
               "return orig.call(this, k, v); }; })();")
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api, init=blocker)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.fail_network = True
    page.get_by_role("button", name="Груз забрал").click()
    page.locator(".sync-not-persistent").wait_for()
    check("запись в память не удалась → водителю сказано, что очередь пропадёт при закрытии приложения",
          "пропадут" in page.locator(".sync-not-persistent").inner_text() and stored_queue(page) == [])
    check("но экран всё равно работает (очередь держится в памяти страницы)",
          "Не отправлено: 1" in pending_text(page) and page.get_by_role("button", name="Груз доставлен").count() == 1)
    go_online(page, api)
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    check("и из памяти страницы отметка дошла до сервера", api.route["stops"][1]["actual_departure"] is not None
          and page.locator(".sync-not-persistent").count() == 0)
    ctx.close()

    # =============================================== Q14. Временная ошибка сервера (500): повтор по таймеру
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.http_errors = [500]
    page.get_by_role("button", name="Груз забрал").click()
    page.locator(".sync-pending").wait_for()
    page.wait_for_timeout(600)
    check("500: отметка ждёт, красной ошибки нет, сервер её НЕ обработал",
          "Не отправлено: 1" in pending_text(page) and page.locator(".message.error").count() == 0 and not api.received)
    page.locator(".sync-pending").wait_for(state="detached", timeout=12000)
    check("повтор по таймеру (≈5 с) дошёл сам, без нажатий; отметка принята один раз",
          len(api.received) == 1 and api.route["stops"][1]["actual_departure"] is not None)
    ctx.close()

    # =============================================== Q15. Устаревший ответ чтения не откатывает экран
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.hold_gets = 2
    trigger_refresh(page)  # обновление «повисло»: ответ сервера посчитан ДО отметки и придёт позже
    check("обновление идёт (ответы задержаны)", wait_until(page, lambda: len(api.held) == 2))
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    check("отметка отправлена и очередь пуста — и только ПОТОМ приходят устаревшие ответы",
          api.route["stops"][1]["actual_departure"] is not None and len(api.held) == 2)
    wait_until(page, lambda: len(calls(api, "GET", "/drivers/")) >= 3)  # сверка после отправки уже прошла
    release_held(api)
    page.wait_for_timeout(700)
    check("устаревший ответ выброшен: экран не «мигнул» назад к забору, следующая — доставка",
          page.get_by_role("button", name="Груз доставлен").count() == 1
          and page.get_by_role("button", name="Груз забрал").count() == 0
          and "пр. Амира Темура, 9" in page.locator(".next-stop").inner_text())
    ctx.close()

    # =============================================== Q16. Очередь просыпается при возврате на экран
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.fail_network = True
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    api.fail_network = False  # связь есть, но события «online» не было (в фоне браузер его мог не прислать)
    page.wait_for_timeout(500)
    check("без события пробуждения очередь пока лежит", "Не отправлено: 1" in pending_text(page))
    trigger_refresh(page)     # водитель вернулся в приложение
    page.locator(".sync-pending").wait_for(state="detached", timeout=FAST)
    check("возврат на экран (visibilitychange) разбудил очередь — отметка дошла",
          api.route["stops"][1]["actual_departure"] is not None)
    ctx.close()

    # =============================================== Q17. Чистые данные в хранилище: испорченная очередь не роняет приложение
    api = FakeApi("active")
    junk = "if (!sessionStorage.getItem('e2e-junk')) { localStorage.setItem('" + QUEUE_KEY + "', '{не json'); sessionStorage.setItem('e2e-junk','1'); }"
    ctx, page, errors = boot(browser, api, init=junk)
    page.get_by_role("button", name="Груз забрал").wait_for()
    check("испорченная запись очереди → приложение работает с пустой очередью", page.locator(".sync-pending").count() == 0
          and not errors, str(errors))
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    check("и новые действия уходят нормально", wait_until(page, lambda: len(api.received) == 1))
    ctx.close()

    # =============================================== Q18. Очередь переполнена: новое действие НЕ принимается молча
    # Телефон давно без связи (или сервер лежит), в очереди предел действий. Водитель должен узнать, что
    # его нажатие не сохранилось, а не думать, что всё записано.
    full = [{"id": f"x{i}", "type": "rto_event", "driverId": DRIVER, "routeId": "r1", "eventType": "drive_pause",
             "clientEventId": str(uuid.uuid4()), "occurredAt": (now() - timedelta(minutes=500 - i)).isoformat()}
            for i in range(200)]
    seed_full = ("if (!sessionStorage.getItem('e2e-full')) { "
                 f"localStorage.setItem('{QUEUE_KEY}', JSON.stringify({json.dumps(full)})); "
                 "sessionStorage.setItem('e2e-full', '1'); }")
    api = FakeApi("active")
    api.http_errors = [503] * 400   # сервер не принимает отметки: очередь не рассасывается
    ctx, page, errors = boot(browser, api, init=seed_full)
    page.get_by_role("button", name="Груз забрал").wait_for()
    check("в очереди предел действий (200)", "Не отправлено: 200" in pending_text(page), pending_text(page))
    page.get_by_role("button", name="Груз забрал").click()
    page.locator(".message.error", has_text="Слишком много неотправленных").wait_for(timeout=FAST)
    check("переполнение: водителю сказано прямо, очередь не выросла, экран не «отметил» остановку",
          len(stored_queue(page)) == 200 and page.get_by_role("button", name="Груз забрал").count() == 1)
    ctx.close()

    # =============================================== Q19. Окно «Срочная АЗС» открыто, и тут в очереди появилось действие
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Остановка", exact=True).wait_for()
    page.locator(".btn-refuel").click()
    page.get_by_role("alertdialog").wait_for()
    check("очередь пуста → окно подтверждения «Найти» активно", page.get_by_role("button", name="Найти").is_enabled())
    api.fail_network = True
    page.get_by_role("button", name="Остановка", exact=True).click()   # водитель нажал кнопку РТО, не закрыв окно
    page.wait_for_timeout(TAP_COOLDOWN_MS)
    check("пока окно открыто, в очереди появилось действие → «Найти» стала серой (заправка встала бы не туда)",
          page.get_by_role("button", name="Найти").is_disabled())
    check("и на сервер заправка не ушла", not calls(api, "POST", "/routes/r1/emergency-refuel"))
    ctx.close()

    # =============================================== Q20. Очередь опустела, а сверка с сервером ещё в пути: экран не мигает
    # Отметка ушла, очередь пуста, но свежий снимок рейса ещё не пришёл: в состоянии приложения пока СТАРЫЙ
    # снимок (до отметки). Экран не должен на это время вернуться к «до нажатия».
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    api.hold_gets = 2   # ответы на сверку после отправки повисят
    page.get_by_role("button", name="Груз забрал").click()
    check("отметка ушла, очередь пуста, сверка с сервером в пути", wait_until(page, lambda: len(api.held) == 2)
          and page.locator(".sync-pending").count() == 0 and stored_queue(page) == [])
    page.wait_for_timeout(300)
    check("пока сверка в пути, экран НЕ вернулся к «до нажатия»: следующая — доставка, забор отмечен",
          page.get_by_role("button", name="Груз доставлен").count() == 1
          and page.get_by_role("button", name="Груз забрал").count() == 0 and "done" in row_class(page, 1))
    release_held(api)
    page.wait_for_timeout(500)
    check("после прихода снимка сервера экран тот же (наложение и снимок согласны)",
          page.get_by_role("button", name="Груз доставлен").count() == 1 and "done" in row_class(page, 1)
          and page.locator(".message.error").count() == 0)
    ctx.close()

    # =============================================== Q21. Отправленное действие не «залипает» поверх новых данных сервера
    # После сверки действие из наложения убирается: дальше экран = снимок сервера. Иначе, если на сервере
    # что-то изменилось помимо этого телефона (диспетчер, второе устройство), экран продолжал бы врать.
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Остановка", exact=True).wait_for()
    page.get_by_role("button", name="Остановка", exact=True).click()
    page.get_by_role("button", name="Продолжить движение").wait_for()
    page.wait_for_timeout(700)  # отправка и сверка прошли
    check("остановка отправлена и подтверждена сервером: «Стоите»",
          "Стоите" in page.locator("section[aria-label='Время за рулём'] .state-pill").inner_text()
          and [e["event_type"] for e in api.events] == ["drive_start", "drive_pause"])
    api.events.append({"event_type": "drive_start", "event_time": now()})  # водитель тронулся с другого устройства
    trigger_refresh(page)
    page.wait_for_function("document.querySelector(\"section[aria-label='Время за рулём'] .state-pill\").innerText.includes('Вы за рулём')",
                           timeout=FAST)
    check("после сверки экран показывает правду сервера («Вы за рулём»), старая «остановка» поверх не лежит",
          "Вы за рулём" in page.locator("section[aria-label='Время за рулём'] .state-pill").inner_text())
    ctx.close()

    browser.close()

sys.exit(lib.summary())
