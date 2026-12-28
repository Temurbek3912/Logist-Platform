"""
Браузерная проверка передачи позиции водителя диспетчеру: настоящий Chromium (эмуляция геолокации и управляемые
часы страницы), настоящий собранный код приложения, подмена backend (e2e_driver_lib.py).

Подмена принимает позицию НАСТОЯЩИМИ validate_fix и is_newer (app/services/positions.py) с тем же порядком проверок,
что у роутера: сначала точка (422), потом «есть ли идущий рейс» (409), потом запись только если точка новее. Поэтому
здесь проверяется согласие приложения с серверными правилами — например, что точка с точностью 5 км действительно
отклоняется сервером, а приложение на это не «ломается».

Часы страницы (page.clock) нужны, чтобы не ждать интервал в 30 секунд по-настоящему: fast_forward сдвигает время для
троттлинга приложения; новые точки приходят от эмулированной геолокации (ctx.set_geolocation).

Что НЕ проверяется: настоящая работа геолокации на телефоне и при погашенном экране (веб-страница в фоне не получает
позицию — для этого нужна нативная обёртка, см. README), SQL приёма позиции (нет Postgres).

Запуск: python3 scripts/e2e-position.py
"""
from e2e_driver_lib import *  # noqa: F401,F403,E402
import e2e_driver_lib as lib  # noqa: E402

INTERVAL_MS = 30000


def wait_until(page, pred, timeout_ms=6000, step=100):
    waited = 0
    while waited <= timeout_ms:
        if pred():
            return True
        page.wait_for_timeout(step)
        waited += step
    return False


def boot(browser, api, geo=True, clock=True):
    ctx, page, errors = new_page(browser, api, geo=geo, driver_in_storage=True)
    if clock:
        page.clock.install()          # время страницы идёт само, но его можно промотать: fast_forward
    page.goto(API + "/")
    return ctx, page, errors


def line(page):
    return page.locator(".position-status")


def emit(ctx, page, lat, lon, accuracy=None, jump_ms=INTERVAL_MS + 1000):
    """Пройти интервал троттлинга и выдать приложению новую точку."""
    page.clock.fast_forward(jump_ms)
    pt = {"latitude": lat, "longitude": lon}
    if accuracy is not None:
        pt["accuracy"] = accuracy
    ctx.set_geolocation(pt)


with sync_playwright() as pw:
    browser = pw.chromium.launch()

    # =============================================== 1. Идущий рейс: позиция уходит, водитель это видит
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.locator(".plate").wait_for()
    check("позиция дошла до сервера", wait_until(page, lambda: len(api.position_calls) >= 1))
    page.wait_for_timeout(500)
    check("и ровно ОДИН раз (двойной запуск эффекта в dev-сборке и перезапуски не плодят отправки)", len(api.position_calls) == 1, str(len(api.position_calls)))
    c = api.position_calls[0]
    check("в запросе водитель, координаты и время замера (ISO), без лишнего",
          c["driver_id"] == DRIVER and c["lat"] == 41.311 and c["lon"] == 69.279 and isinstance(c["recorded_at"], str)
          and abs((now() - parse_dt(c["recorded_at"])).total_seconds()) < 60, str(c))
    check("поля, которых браузер не знает (скорость, направление), не выдуманы: null, а не 0",
          c["speed_mps"] is None and c["heading_deg"] is None, str(c))
    check("сервер принял и сохранил (последняя позиция водителя)", api.positions.get(DRIVER, {}).get("lat") == 41.311)
    line(page).wait_for()
    check("водитель видит, что позиция передаётся диспетчеру",
          line(page).get_attribute("data-state") == "ok" and "передаётся диспетчеру" in line(page).inner_text())
    check("ошибок JS нет", not errors, str(errors))
    ctx.close()

    # =============================================== 2. Не чаще раза в 30 секунд; потом — свежая точка
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.locator(".plate").wait_for()
    wait_until(page, lambda: len(api.position_calls) >= 1)
    for i in range(4):
        ctx.set_geolocation({"latitude": 41.32 + i / 100, "longitude": 69.28})
        page.wait_for_timeout(150)
    page.wait_for_timeout(300)
    check("точки, пришедшие в пределах интервала, не отправляются (1 запрос, а не 5)", len(api.position_calls) == 1, str(len(api.position_calls)))
    emit(ctx, page, 41.5, 69.5)
    check("через интервал уходит следующая", wait_until(page, lambda: len(api.position_calls) == 2))
    check("и это СВЕЖАЯ точка, а не первая", api.position_calls[1]["lat"] == 41.5 and api.position_calls[1]["lon"] == 69.5, str(api.position_calls[1]))
    check("сервер хранит одну (последнюю) позицию, а не историю", api.positions[DRIVER]["lat"] == 41.5 and len(api.positions) == 1)
    ctx.close()

    # =============================================== 3. Запланированный рейс: пока не выехал — позиции нет; выехал — пошла
    api = FakeApi("planned")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Выехать").wait_for()
    page.wait_for_timeout(800)
    check("рейс ещё не начат: позиция не отправляется и строки о ней нет", not api.position_calls and line(page).count() == 0)
    page.get_by_role("button", name="Выехать").click()
    page.get_by_role("button", name="Груз забрал").wait_for()
    for _ in range(3):
        if api.positions:
            break
        emit(ctx, page, 41.33, 69.33)
        page.wait_for_timeout(600)
    check("рейс начат → позиция пошла и сервер её принял (рейс на сервере уже идущий)", DRIVER in api.positions and api.route["status"] == "active")
    check("водителю показано, что позиция передаётся", wait_until(page, lambda: line(page).count() == 1 and line(page).get_attribute("data-state") == "ok"))
    ctx.close()

    # =============================================== 4. «Выехать» без связи: нет связи → честно сказано → связь вернулась → позиция пошла сама
    api = FakeApi("planned")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Выехать").wait_for()
    api.fail_network = True
    page.get_by_role("button", name="Выехать").click()
    page.get_by_role("button", name="Груз забрал").wait_for()
    for _ in range(3):
        if line(page).count() and line(page).get_attribute("data-state") == "error":
            break
        emit(ctx, page, 41.34, 69.34)
        page.wait_for_timeout(500)
    line(page).wait_for()
    check("без связи водитель видит «Позиция не передана (нет связи)» (а не тишину и не «передаётся»)",
          line(page).get_attribute("data-state") == "error" and "не передана" in line(page).inner_text(), line(page).inner_text())
    check("до сервера в это время ничего не дошло", not api.positions)
    api.fail_network = False
    page.evaluate("window.dispatchEvent(new Event('online'))")      # очередь отправила «Выехать»
    check("выезд дошёл до сервера (очередь), рейс идущий", wait_until(page, lambda: api.route["status"] == "active", 4000))
    for _ in range(3):
        if api.positions:
            break
        emit(ctx, page, 41.35, 69.35)
        page.wait_for_timeout(600)
    check("связь вернулась → позиция пошла САМА, без перезапуска приложения", DRIVER in api.positions and api.positions[DRIVER]["lat"] in (41.34, 41.35, 41.311))
    check("строка снова «передаётся»", wait_until(page, lambda: line(page).count() == 1 and line(page).get_attribute("data-state") == "ok"))
    ctx.close()

    # =============================================== 5. Сервер пока не видит идущего рейса (409): молчим, слежение не умирает
    # Это ровно случай «выезд ещё не дошёл до сервера»: приложение считает рейс идущим, а сервер — нет. Флаг подмены
    # держит ответ 409 на позицию, не трогая выдачу рейса, поэтому опрос рейса НЕ останавливает слежение (в отличие от п. 5б).
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.locator(".plate").wait_for()
    wait_until(page, lambda: len(api.position_calls) >= 1)
    first = dict(api.positions[DRIVER])
    api.position_no_route = True
    emit(ctx, page, 41.6, 69.6)
    check("сервер ответил 409 no_active_route — запрос был", wait_until(page, lambda: len(api.position_calls) == 2))
    page.wait_for_timeout(300)
    check("позиция на сервере НЕ изменилась (вне рейса не принимается)", api.positions[DRIVER] == first)
    check("рейс на экране на месте (опрос его не убрал), а строка о позиции молчит — водителя не пугаем",
          page.locator(".plate").count() == 1 and wait_until(page, lambda: line(page).count() == 0))
    api.position_no_route = False
    emit(ctx, page, 41.7, 69.7)
    check("когда сервер увидел рейс — позиция пошла САМА, без перезапуска и без нажатий",
          wait_until(page, lambda: api.positions[DRIVER]["lat"] in (41.6, 41.7)) and api.positions[DRIVER] != first)
    check("строка снова «передаётся»", wait_until(page, lambda: line(page).count() == 1 and line(page).get_attribute("data-state") == "ok"))
    ctx.close()

    # =============================================== 5б. Диспетчер завершил рейс: слежение прекращается, а вернулся рейс — возобновляется
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.locator(".plate").wait_for()
    wait_until(page, lambda: len(api.position_calls) >= 1)
    first = dict(api.positions[DRIVER])
    api.route["status"] = "completed"
    emit(ctx, page, 41.6, 69.6)         # промотка заодно запускает 30-секундный опрос рейса, и он видит «завершён»
    check("рейс завершён на сервере → у водителя «Рейсов пока нет» и строки о позиции нет",
          wait_until(page, lambda: page.locator(".empty").count() == 1) and line(page).count() == 0)
    check("позиция на сервере не изменилась (вне рейса не принимается)", api.positions[DRIVER] == first)
    api.route["status"] = "active"
    # После возврата рейса слежение запускается заново. Свежую точку выдаём повторно: Chromium сравнивает возраст
    # кэшированной точки с ПОДМОТАННЫМИ часами страницы и считает её устаревшей, а новая приходит только при изменении
    # эмулируемой позиции (в жизни GPS шлёт точки непрерывно).
    resumed = False
    for i in range(4):
        emit(ctx, page, 41.7 + i / 100, 69.7)
        if wait_until(page, lambda: page.locator(".plate").count() == 1 and api.positions[DRIVER] != first, 2500):
            resumed = True
            break
    check("рейс снова идущий → рейс вернулся на экран и слежение возобновилось", resumed)
    ctx.close()

    # =============================================== 6. Геолокация запрещена
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api, geo=False)
    page.locator(".plate").wait_for()
    line(page).wait_for()
    check("запрет геолокации: водитель видит причину и что делать",
          line(page).get_attribute("data-state") == "denied" and "Геолокация запрещена" in line(page).inner_text() and "настройках" in line(page).inner_text())
    page.wait_for_timeout(500)
    check("запрос позиции не отправляется", not api.position_calls)
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").wait_for()
    check("остальное приложение работает как обычно (отметки идут)", wait_until(page, lambda: any(p.endswith("/done") for _m, p, _b in api.log)))
    ctx.close()

    # =============================================== 7. Слишком неточная точка: сервер отклоняет, приложение не ломается и оправляется
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.locator(".plate").wait_for()
    wait_until(page, lambda: len(api.position_calls) >= 1)
    emit(ctx, page, 41.8, 69.8, accuracy=5000)
    check("точка с точностью 5 км ушла, и сервер её отклонил (настоящая проверка точки)",
          wait_until(page, lambda: len(api.position_calls) == 2) and api.positions[DRIVER]["lat"] != 41.8)
    check("водитель видит «не удаётся определить позицию», а не «передаётся»", wait_until(page, lambda: line(page).get_attribute("data-state") == "unavailable"))
    emit(ctx, page, 41.9, 69.9, accuracy=15)
    check("хорошая точка следом — снова «передаётся»", wait_until(page, lambda: line(page).get_attribute("data-state") == "ok") and api.positions[DRIVER]["lat"] == 41.9)
    ctx.close()

    # =============================================== 8. Рейс завершён → слежение прекращается
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.get_by_role("button", name="Груз забрал").wait_for()
    wait_until(page, lambda: len(api.position_calls) >= 1)
    page.get_by_role("button", name="Груз забрал").click()
    page.get_by_role("button", name="Груз доставлен").click()
    page.get_by_role("button", name="Завершить рейс").wait_for()
    page.wait_for_timeout(1000)
    primary(page).click()
    page.locator(".empty").wait_for()
    calls_before = len(api.position_calls)
    check("рейс завершён: строки о позиции больше нет", line(page).count() == 0)
    emit(ctx, page, 41.95, 69.95)
    page.wait_for_timeout(800)
    check("и после завершения рейса позиция больше не отправляется", len(api.position_calls) == calls_before, f"{calls_before} → {len(api.position_calls)}")
    ctx.close()

    # =============================================== 9. «Выйти» → слежение прекращается
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api)
    page.locator(".plate").wait_for()
    wait_until(page, lambda: len(api.position_calls) >= 1)
    page.get_by_role("button", name="Выйти", exact=True).click()
    page.wait_for_selector(".gate")
    n = len(api.position_calls)
    emit(ctx, page, 41.96, 69.96)
    page.wait_for_timeout(800)
    check("после выхода позиция не отправляется (водитель не залогинен — следить нечем и незачем)", len(api.position_calls) == n)
    ctx.close()

    # =============================================== 10. Чужая позиция слать нельзя (проверка прав на стороне сервера)
    api = FakeApi("active")
    ctx, page, errors = boot(browser, api, clock=False)
    page.locator(".plate").wait_for()
    wait_until(page, lambda: len(api.position_calls) >= 1)
    res = page.evaluate("""async () => {
        const s = JSON.parse(localStorage.getItem('%s'));
        const r = await fetch('%s/driver/position', {method: 'POST', headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + s.token},
          body: JSON.stringify({driver_id: '%s', lat: 41.3, lon: 69.2})});
        return r.status;
    }""" % (SESSION_KEY, API, OTHER_DRIVER))
    check("токен водителя не позволяет слать позицию ЗА ДРУГОГО (403)", res == 403 and api.forbidden and api.forbidden[-1][1] == "/driver/position", f"{res} {api.forbidden}")
    ctx.close()

    browser.close()

sys.exit(lib.summary())
