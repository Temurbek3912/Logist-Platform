"""
Тесты ограничения размера тела запроса (app/body_limit.py). Чистый ASGI: сообщения собираются вручную, ни FastAPI, ни сети.
Порядок слоёв в main.py (внутри CORS) проверяется разбором исходника — запуск настоящего приложения здесь невозможен.

Запуск: cd backend && python3 tests/test_body_limit.py
"""
import asyncio
import ast
import json
import sys
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.body_limit import DEFAULT_LIMIT, PATH_LIMITS, BodySizeLimit  # noqa: E402


async def drive(app, *, method="POST", path="/x", declared=None, chunks=(b"",), extra_headers=(), scope_type="http"):
    """Прогоняет один запрос; возвращает (ответы клиенту, сколько кусков тела остались непрочитанными)."""
    sent = []
    pending = deque(chunks)
    headers = list(extra_headers)
    if declared is not None:
        headers.append((b"content-length", str(declared).encode()))
    scope = {"type": scope_type, "method": method, "path": path, "headers": headers}

    async def receive():
        if pending:
            body = pending.popleft()
            return {"type": "http.request", "body": body, "more_body": bool(pending)}
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent, len(pending)


def status(sent):
    return next((m["status"] for m in sent if m["type"] == "http.response.start"), None)


def body_of(sent):
    return b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


def make_app(calls):
    """Приложение, читающее тело целиком и отвечающее 200 с длиной; на «обрезанный JSON» отвечает 400, как FastAPI."""
    async def app(scope, receive, send):
        calls.append("called")
        if scope["type"] != "http":
            return
        data = b""
        while True:
            m = await receive()
            if m["type"] != "http.request":
                break
            data += m.get("body", b"")
            if not m.get("more_body"):
                break
        calls.append(len(data))
        if data and not data.rstrip().endswith(b"}"):
            await send({"type": "http.response.start", "status": 400, "headers": []})
            await send({"type": "http.response.body", "body": b"bad json"})
            return
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": json.dumps({"len": len(data)}).encode()})
    return app


def run(coro):
    return asyncio.run(coro)


def mw(calls=None, limit=100, paths=None):
    calls = [] if calls is None else calls
    return BodySizeLimit(make_app(calls), default_limit=limit, path_limits=paths or {}), calls


def json_body(n):
    return b"{" + b"x" * (n - 2) + b"}"


# ------------------------------------------------------------------ заголовок Content-Length

def test_a_declared_length_over_the_limit_is_413_without_calling_the_app_or_reading_the_body():
    app, calls = mw(limit=100)
    sent, left = run(drive(app, declared=101, chunks=[json_body(101)]))
    assert status(sent) == 413 and calls == [], (status(sent), calls)
    assert left == 1, "тело не должно было читаться"


def test_413_is_json_with_a_machine_code_and_correct_headers():
    app, _ = mw(limit=100)
    sent, _ = run(drive(app, declared=10_000_000_000, chunks=[b"{}"]))
    start = next(m for m in sent if m["type"] == "http.response.start")
    headers = {k.lower(): v for k, v in start["headers"]}
    body = body_of(sent)
    d = json.loads(body)["detail"]
    assert start["status"] == 413 and headers[b"content-type"] == b"application/json"
    assert int(headers[b"content-length"]) == len(body) and headers[b"connection"] == b"close"
    assert d["code"] == "payload_too_large" and d["limit_bytes"] == 100 and d["message"]


def test_exactly_at_the_limit_passes_and_one_byte_more_does_not():
    app, calls = mw(limit=100)
    sent, _ = run(drive(app, declared=100, chunks=[json_body(100)]))
    assert status(sent) == 200 and json.loads(body_of(sent)) == {"len": 100}
    sent, _ = run(drive(mw(limit=100)[0], declared=101, chunks=[json_body(101)]))
    assert status(sent) == 413


def test_a_normal_small_request_goes_through_unchanged_in_many_chunks():
    app, calls = mw(limit=100)
    chunks = [b'{"a":', b'"1234567890"', b',"b":', b'"x"}']
    sent, _ = run(drive(app, chunks=chunks))
    assert status(sent) == 200 and json.loads(body_of(sent))["len"] == sum(map(len, chunks))


def test_garbage_or_negative_content_length_does_not_crash_and_falls_back_to_counting():
    for bad in (b"abc", b"-5", b""):
        app, calls = mw(limit=100)
        sent, _ = run(drive(app, extra_headers=[(b"content-length", bad)], chunks=[json_body(50)]))
        assert status(sent) == 200, bad
        sent, _ = run(drive(mw(limit=100)[0], extra_headers=[(b"content-length", bad)], chunks=[json_body(60), json_body(60)]))
        assert status(sent) == 413, bad


# ------------------------------------------------------------------ счёт на лету

def test_a_streamed_body_without_content_length_is_stopped_and_the_client_gets_413_only():
    app, calls = mw(limit=100)
    chunks = [json_body(60)] * 10                           # 600 байт без заголовка (chunked)
    sent, left = run(drive(app, chunks=chunks))
    assert status(sent) == 413
    assert [m["type"] for m in sent].count("http.response.start") == 1, "клиент получил два ответа"
    assert b"bad json" not in body_of(sent), "ответ приложения на обрезанное тело должен быть заглушён"
    assert left >= 7, f"послушное приложение после «конца тела» из сокета больше не читает (осталось {left} из 10)"


def test_a_lying_content_length_does_not_help():
    app, calls = mw(limit=100)
    sent, left = run(drive(app, declared=50, chunks=[json_body(60), json_body(60), json_body(60)]))
    assert status(sent) == 413 and left >= 1


def test_the_app_sees_an_end_of_body_not_the_rest_after_the_limit():
    seen = []

    async def reading_app(scope, receive, send):
        while True:
            m = await receive()
            seen.append((m["type"], len(m.get("body", b"")), m.get("more_body")))
            if not m.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    app = BodySizeLimit(reading_app, default_limit=100, path_limits={})
    sent, left = run(drive(app, chunks=[b"a" * 60, b"b" * 60, b"c" * 60]))
    assert seen[-1] == ("http.request", 0, False), seen
    assert status(sent) == 413 and left == 1


def test_an_app_that_keeps_listening_after_the_limit_waits_for_the_disconnect_instead_of_spinning():
    # потоковый ответ Starlette после чтения тела делает `while True: await receive()` до http.disconnect. Мгновенный «конец тела» вместо
    # паузы превратил бы это в бесконечный цикл без передачи управления — завис бы весь сервер. Таймаут не даёт тесту повиснуть вместе с ним.
    seen = []

    async def listener(scope, receive, send):
        while True:
            m = await receive()
            seen.append((m["type"], len(m.get("body", b"")), m.get("more_body")))
            if m["type"] == "http.disconnect":
                break
            if m["type"] == "http.request" and not m.get("more_body") and len(seen) > 50:
                raise AssertionError("приложение крутится в цикле на повторяющемся «конце тела»")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"late"})

    app = BodySizeLimit(listener, default_limit=100, path_limits={})
    sent, left = run(asyncio.wait_for(drive(app, chunks=[b"a" * 60, b"b" * 60, b"c" * 60, b"d" * 60]), timeout=3))
    assert status(sent) == 413 and b"late" not in body_of(sent)
    ends = [x for x in seen if x[0] == "http.request" and x[2] is False]
    assert ends == [("http.request", 0, False)], seen            # «конец тела» — ровно один раз, пустой
    after_end = seen[seen.index(("http.request", 0, False)) + 1:]
    assert after_end == [("http.disconnect", 0, None)], f"после «конца тела» приложение должно увидеть только отключение: {after_end}"
    assert left == 0, "остаток выброшен (вычитан до отключения), а не накоплен"


def test_an_app_that_crashes_on_the_truncated_body_still_yields_413_not_a_500():
    async def crashing(scope, receive, send):
        while True:
            m = await receive()
            if not m.get("more_body"):
                break
        raise ValueError("truncated json")

    app = BodySizeLimit(crashing, default_limit=100, path_limits={})
    sent, _ = run(drive(app, chunks=[b"a" * 150]))
    assert status(sent) == 413


def test_a_genuine_app_error_with_a_small_body_is_not_swallowed():
    async def crashing(scope, receive, send):
        raise ValueError("real bug")

    app = BodySizeLimit(crashing, default_limit=100, path_limits={})
    try:
        run(drive(app, chunks=[b"{}"]))
    except ValueError as exc:
        assert "real bug" in str(exc)
    else:
        raise AssertionError("настоящая ошибка приложения проглочена")


def test_if_the_app_already_started_answering_the_response_is_not_replaced():
    async def early(scope, receive, send):
        await send({"type": "http.response.start", "status": 202, "headers": []})
        await send({"type": "http.response.body", "body": b"accepted"})
        while True:
            m = await receive()
            if not m.get("more_body"):
                break

    app = BodySizeLimit(early, default_limit=100, path_limits={})
    sent, _ = run(drive(app, chunks=[b"a" * 60, b"b" * 60]))
    assert status(sent) == 202 and [m["type"] for m in sent].count("http.response.start") == 1


def test_an_app_that_never_reads_the_body_is_fine_when_the_declared_size_is_small():
    async def deaf(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    sent, _ = run(drive(BodySizeLimit(deaf, default_limit=100, path_limits={}), declared=10, chunks=[b"x" * 10]))
    assert status(sent) == 204


def test_a_disconnect_message_passes_through():
    async def waiting(scope, receive, send):
        m = await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": m["type"].encode()})

    sent, _ = run(drive(BodySizeLimit(waiting, default_limit=100, path_limits={}), chunks=[]))
    assert body_of(sent) == b"http.disconnect"


# ------------------------------------------------------------------ пределы по путям

def test_public_paths_have_tight_limits_everything_else_the_default():
    assert PATH_LIMITS[("POST", "/orders")] <= 32 * 1024
    assert PATH_LIMITS[("POST", "/auth/dispatcher-login")] <= 8 * 1024 and PATH_LIMITS[("POST", "/auth/driver-login")] <= 8 * 1024
    assert DEFAULT_LIMIT == 1024 * 1024
    app = BodySizeLimit(make_app([]))
    assert app.limit_for("POST", "/orders") == 16 * 1024 and app.limit_for("post", "/orders") == 16 * 1024
    assert app.limit_for("PATCH", "/orders") == DEFAULT_LIMIT and app.limit_for("POST", "/routes/plan") == DEFAULT_LIMIT
    assert app.limit_for("POST", "/orders/") == DEFAULT_LIMIT, "ключ — путь целиком, как в роутерах"


def test_per_path_limit_applies_to_that_path_only():
    app, calls = mw(limit=1000, paths={("POST", "/orders"): 100})
    sent, _ = run(drive(app, path="/orders", declared=500, chunks=[json_body(500)]))
    assert status(sent) == 413
    sent, _ = run(drive(app, path="/vehicles", declared=500, chunks=[json_body(500)]))
    assert status(sent) == 200
    sent, _ = run(drive(app, method="GET", path="/orders", declared=500, chunks=[json_body(500)]))
    assert status(sent) == 200, "лимит заявки — только для POST /orders"


def test_a_real_order_sized_body_fits_the_orders_limit_with_a_wide_margin():
    # самое большое допустимое тело заявки: адреса по 300 символов (до 4 байт в UTF-8 каждый) и прочие поля
    biggest = json.dumps({
        "client_name": "я" * 120, "client_phone": "1" * 32, "pickup_address_text": "я" * 300, "delivery_address_text": "я" * 300,
        "weight_kg": 99999.99, "volume_m3": 999.999, "length_cm": 2000, "width_cm": 2000, "height_cm": 2000, "cargo_value": 1e11,
        "is_fragile": True, "is_stackable": False, "pickup_window_start": "2026-10-16T12:00:00.000Z", "pickup_window_end": "2026-10-16T12:00:00.000Z",
        "delivery_window_start": "2026-10-16T12:00:00.000Z", "delivery_window_end": "2026-10-16T12:00:00.000Z",
    }, ensure_ascii=True).encode()      # ensure_ascii=True: JSON.stringify браузера кириллицу не экранирует, но это худший случай
    assert len(biggest) < PATH_LIMITS[("POST", "/orders")], len(biggest)
    biggest_raw = json.dumps(json.loads(biggest), ensure_ascii=False).encode("utf-8")
    assert len(biggest_raw) < PATH_LIMITS[("POST", "/orders")] // 2, len(biggest_raw)


# ------------------------------------------------------------------ прочее

def test_non_http_scopes_pass_through_untouched():
    calls = []
    app = BodySizeLimit(make_app(calls), default_limit=10, path_limits={})
    run(drive(app, scope_type="lifespan", declared=10**9))
    run(drive(app, scope_type="websocket", declared=10**9))
    assert calls == ["called", "called"]


def test_the_limit_must_be_positive():
    for bad in (0, -1):
        try:
            BodySizeLimit(make_app([]), default_limit=bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_main_adds_the_limit_inside_cors_so_a_413_reaches_the_browser_as_a_413():
    src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    adds = [n for n in tree.body if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
            and getattr(n.value.func, "attr", None) == "add_middleware"]
    names = [ast.get_source_segment(src, c.value.args[0]) for c in adds]
    assert names == ["BodySizeLimit", "CORSMiddleware"], names   # последний добавленный — внешний: CORS снаружи
    assert "from .body_limit import BodySizeLimit" in src


def test_documentation_names_the_limits():
    readme = (ROOT.parent / "README.md").read_text(encoding="utf-8")
    assert "413" in readme and "payload_too_large" in readme


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {e!r}")
    print(f"\n{len(tests) - failed} успешно" + (f", {failed} с ошибкой" if failed else ""))
    sys.exit(1 if failed else 0)
