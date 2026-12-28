"""
Ограничение размера тела запроса — чистый ASGI (без зависимостей, поэтому проверяется без FastAPI:
tests/test_body_limit.py гоняет его вручную собранными ASGI-сообщениями).

ЗАЧЕМ. Ни uvicorn, ни FastAPI размер тела не ограничивают: анонимный `POST /orders` (или вход) с телом в гигабайт
читался бы в память целиком ДО того, как сработают проверка полей и лимиты заявок (app/services/order_intake.py).
Лимиты по числу заявок от этого не защищают — одна «заявка» могла весить сколько угодно.

КАК. Два независимых заслона, потому что честный заголовок — не единственный способ прислать много:
  1. `Content-Length` больше предела → сразу 413, приложение даже не вызывается и тело не читается;
  2. иначе тело считается НА ЛЕТУ (chunked-передача без заголовка, заголовок «соврал»): как только набралось больше предела,
     приложению отдаётся «конец тела», остаток выбрасывается, не копясь в памяти, ответ приложения (оно увидело бы обрезанный JSON и
     ответило бы 400/422) глушится, а клиенту уходит 413.
Исключение: если приложение УЖЕ начало отвечать, пока читало тело, ответ не подменяется (иначе вышли бы два ответа подряд).

ПРЕДЕЛЫ. По умолчанию 1 МиБ на всё; у публичных путей — свои, жёсткие: тело заявки — единицы килобайт, тело входа — сотни байт.
Ключ — (метод, путь) целиком; путь без завершающего «/» (как в роутерах). Подробнее — backend-stack/README.md, 2.3.

ОГОВОРКИ: это защита приложения. Обратный прокси всё равно стоит ограничить тоже (`client_max_body_size` в nginx): он режет
запрос раньше, чем тот дойдёт до Python. 413 здесь идёт ВНУТРИ CORS-слоя (см. app/main.py), иначе браузер показал бы не «слишком
большой запрос», а «сбой CORS».
"""
import json
from typing import Dict, Mapping, Optional, Tuple

DEFAULT_LIMIT = 1024 * 1024
PATH_LIMITS: Dict[Tuple[str, str], int] = {
    ("POST", "/orders"): 16 * 1024,                 # публичная форма клиента
    ("POST", "/auth/dispatcher-login"): 4 * 1024,   # публичный вход
    ("POST", "/auth/driver-login"): 4 * 1024,       # публичный вход
}

_DETAIL = {"code": "payload_too_large", "message": "Слишком большой запрос"}


def _declared_length(scope) -> Optional[int]:
    """Значение Content-Length или None (нет заголовка / не число / отрицательное — тогда решает счёт на лету)."""
    for name, value in scope.get("headers") or ():
        if name.lower() == b"content-length":
            try:
                n = int(value)
            except ValueError:
                return None
            return n if n >= 0 else None
    return None


async def _send_413(send, limit: int) -> None:
    body = json.dumps({"detail": {**_DETAIL, "limit_bytes": limit}}, ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": 413,
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("ascii")),
                    (b"connection", b"close")],
    })
    await send({"type": "http.response.body", "body": body})


class BodySizeLimit:
    def __init__(self, app, default_limit: int = DEFAULT_LIMIT, path_limits: Optional[Mapping[Tuple[str, str], int]] = None):
        if default_limit < 1:
            raise ValueError("default_limit должен быть положительным")
        self.app = app
        self.default_limit = default_limit
        self.path_limits = dict(PATH_LIMITS if path_limits is None else path_limits)

    def limit_for(self, method: str, path: str) -> int:
        return self.path_limits.get((method.upper(), path), self.default_limit)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":                  # lifespan, websocket — не наше дело
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope.get("method", ""), scope.get("path", ""))

        declared = _declared_length(scope)
        if declared is not None and declared > limit:
            await _send_413(send, limit)
            return

        state = {"seen": 0, "over": False, "started": False}

        async def limited_receive():
            if state["over"]:
                # «Конец тела» приложение уже получило один раз. Если оно продолжает вызывать receive() (потоковый ответ
                # Starlette так слушает отключение клиента: `while True: await receive()`), мгновенный ответ «конец тела» превратил
                # бы это в цикл без единой паузы и завис бы весь сервер. Поэтому дальше — только ждём настоящего отключения, а остаток
                # тела выбрасываем (в память он не копится и приложению не отдаётся).
                while True:
                    message = await receive()
                    if message["type"] != "http.request":
                        return message
            message = await receive()
            if message["type"] == "http.request":
                state["seen"] += len(message.get("body", b""))
                if state["seen"] > limit:
                    state["over"] = True
                    return {"type": "http.request", "body": b"", "more_body": False}   # приложению — «тело кончилось»
            return message

        async def guarded_send(message):
            if state["over"] and not state["started"]:
                return                                  # ответ приложения на обрезанное тело клиенту не нужен
            if message["type"] == "http.response.start":
                state["started"] = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if state["over"] and not state["started"]:
                await _send_413(send, limit)            # приложение упало на обрезанном теле — виновато тело, а не сервер
                return
            raise
        if state["over"] and not state["started"]:
            await _send_413(send, limit)
