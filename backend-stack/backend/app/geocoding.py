"""
Клиент геокодирования.

По умолчанию использует публичный Nominatim API
(https://nominatim.openstreetmap.org) — этого достаточно для
разработки и небольшого объёма запросов. Когда объём вырастет —
поднимите свою инсталляцию Nominatim (см. README.md, раздел "Своя
инсталляция Nominatim") и просто поменяйте переменную окружения
GEOCODER_URL: код ниже трогать не придётся, self-hosted Nominatim
отдаёт тот же формат ответа, что и публичный сервис — этот сервис
специально спрятан за интерфейсом, чтобы провайдера можно было менять
не трогая остальную систему.

ВАЖНО: публичный Nominatim ограничивает использование ~1 запросом в
секунду и требует указывать реальный контакт в User-Agent (usage
policy проекта OSM: https://operations.osmfoundation.org/policies/nominatim/).
Для продакшена с сколько-нибудь заметным потоком заказов —
переходите на self-hosted инсталляцию.
"""
import os
import threading
import time

import httpx

GEOCODER_URL = os.environ.get("GEOCODER_URL", "https://nominatim.openstreetmap.org")
GEOCODER_USER_AGENT = os.environ.get(
    "GEOCODER_USER_AGENT", "tms-dispatch-mvp/0.1 (укажите реальный контакт)"
)

_last_call_ts = 0.0
_MIN_INTERVAL_SEC = 1.0  # уважаем usage policy публичного Nominatim
# Эндпоинты FastAPI выполняются в пуле потоков, и без замка несколько потоков
# одновременно видели «прошло достаточно времени» и все разом шли в Nominatim —
# ровно то, что его политика запрещает (и за что банят). Замок держится на время
# ожидания: следующий поток встаёт в очередь, а не проскакивает.
_throttle_lock = threading.Lock()


class GeocodingError(Exception):
    """Адрес геокодер не нашёл — ошибка ввода (в роутере → 422)."""


class GeocodingUnavailable(Exception):
    """
    Геокодер не ответил или ответил непонятно (таймаут, 5xx, не JSON, нет полей).
    Это не вина того, кто ввёл адрес — в роутере → 503, а не 422 и не голый 500.
    Намеренно НЕ наследует GeocodingError: `except GeocodingError` не должен ловить сбой сервиса.
    """


def _wait_for_turn() -> None:
    """Выдерживает паузу между ОБРАЩЕНИЯМИ (считая от начала предыдущего), потокобезопасно."""
    global _last_call_ts
    with _throttle_lock:
        elapsed = time.monotonic() - _last_call_ts
        if elapsed < _MIN_INTERVAL_SEC:
            time.sleep(_MIN_INTERVAL_SEC - elapsed)
        _last_call_ts = time.monotonic()


def geocode_address(raw_text: str) -> dict:
    """Возвращает {'lat': float, 'lon': float, 'display_name': str}."""
    _wait_for_turn()
    try:
        response = httpx.get(
            f"{GEOCODER_URL}/search",
            params={"q": raw_text, "format": "json", "limit": 1},
            headers={"User-Agent": GEOCODER_USER_AGENT},
            timeout=10.0,
        )
        response.raise_for_status()
        results = response.json()
    except (httpx.HTTPError, ValueError) as exc:  # ValueError — не JSON
        raise GeocodingUnavailable(f"Геокодер недоступен: {exc.__class__.__name__}") from exc

    if not isinstance(results, list):
        raise GeocodingUnavailable("Геокодер ответил в неожиданном формате")
    if not results:
        raise GeocodingError(f"Адрес не найден: {raw_text!r}")

    top = results[0]
    try:
        return {
            "lat": float(top["lat"]),
            "lon": float(top["lon"]),
            "display_name": top.get("display_name", raw_text),
        }
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise GeocodingUnavailable("Геокодер ответил в неожиданном формате") from exc
