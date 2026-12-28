"""
Позиция водителя: что принимать от телефона и как показывать диспетчеру. Чистые функции без БД и fastapi
(tests/test_positions.py); роутер app/routers/positions.py только достаёт и пишет строки.

Принципы (они сознательные — слежение за людьми надо делать как можно меньше):
  * хранится ТОЛЬКО ПОСЛЕДНЯЯ позиция водителя (одна строка на водителя), истории передвижений нет;
  * принимается только пока у водителя есть идущий рейс (проверяет роутер): вне рейса позиция не пишется,
    даже если приложение её шлёт;
  * позиция скоропортящаяся, в отличие от событий РТО: старая точка бесполезна, поэтому она не копится в очереди
    на телефоне (src/positionReporter.js не ретраит), а сервер не принимает точку старше MAX_FIX_AGE.

Свежесть показывается диспетчеру словами, а не только временем: «на связи» (live), «давно не обновлялась» (stale),
«связи нет» (lost) — чтобы старая точка не принималась за текущее местоположение машины.
"""
import math
from datetime import timedelta
from typing import Optional

LIVE_MAX_AGE = timedelta(minutes=2)       # свежее этого — машина «на связи»
STALE_MAX_AGE = timedelta(minutes=15)     # до этого — «давно не обновлялась», дальше — «связи нет»
MAX_FIX_AGE = timedelta(minutes=10)       # старше — сервер точку не принимает (она не нужна)
MAX_ACCURACY_M = 2000.0                   # хуже — это «где-то в районе», диспетчеру такая точка вредна
MAX_SPEED_MPS = 70.0                      # 252 км/ч: быстрее грузовик не едет, значит, показание GPS ошибочно

ERROR_MESSAGES = {
    "invalid_coordinates": "Некорректные координаты",
    "null_island": "Координаты (0, 0): это признак неудавшегося определения позиции",
    "accuracy_too_low": "Слишком неточное определение позиции",
    "invalid_speed": "Некорректная скорость",
    "invalid_heading": "Некорректное направление",
    "fix_too_old": "Точка слишком старая",
}


def _finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def validate_fix(lat, lon, accuracy_m, speed_mps, heading_deg, recorded_at, now):
    """
    Проверяет присланную точку. Возвращает (точка, None) или (None, код_ошибки).
    Точка — словарь lat, lon, accuracy_m, speed_mps, heading_deg, recorded_at (время уже приведено: не из будущего).
    Необязательные поля (accuracy_m, speed_mps, heading_deg) могут быть None — телефон их не всегда знает.
    """
    if not (_finite(lat) and _finite(lon)) or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return None, "invalid_coordinates"
    if lat == 0 and lon == 0:
        return None, "null_island"
    if accuracy_m is not None and (not _finite(accuracy_m) or accuracy_m < 0):
        return None, "invalid_coordinates"
    if accuracy_m is not None and accuracy_m > MAX_ACCURACY_M:
        return None, "accuracy_too_low"
    if speed_mps is not None and (not _finite(speed_mps) or speed_mps < 0 or speed_mps > MAX_SPEED_MPS):
        return None, "invalid_speed"
    if heading_deg is not None and (not _finite(heading_deg) or not (0 <= heading_deg < 360)):
        return None, "invalid_heading"

    taken = recorded_at if recorded_at is not None else now
    if taken.tzinfo is None:
        taken = taken.replace(tzinfo=now.tzinfo)
    if taken > now:
        # Часы телефона спешат (или время подставили). Точка из будущего ЗАЛИПЛА бы: сохранённая «будущая» отметка
        # считалась бы новее любой настоящей, и все следующие точки игнорировались бы. Поэтому время приводим к «сейчас».
        taken = now
    if now - taken > MAX_FIX_AGE:
        return None, "fix_too_old"
    return {
        "lat": float(lat), "lon": float(lon),
        "accuracy_m": None if accuracy_m is None else float(accuracy_m),
        "speed_mps": None if speed_mps is None else float(speed_mps),
        "heading_deg": None if heading_deg is None else float(heading_deg),
        "recorded_at": taken,
    }, None


def is_newer(new_time, stored_time) -> bool:
    """Точка заменяет сохранённую, только если она СТРОГО новее: запоздавшая отправка не должна «откатить» машину назад."""
    return stored_time is None or new_time > stored_time


def freshness(recorded_at, now) -> str:
    """live — не старше LIVE_MAX_AGE (включительно); stale — не старше STALE_MAX_AGE (включительно); иначе lost."""
    age = now - recorded_at
    if age <= LIVE_MAX_AGE:
        return "live"
    if age <= STALE_MAX_AGE:
        return "stale"
    return "lost"


def speed_kmh(speed_mps: Optional[float]) -> Optional[int]:
    return None if speed_mps is None else int(round(speed_mps * 3.6))


def map_url(lat: float, lon: float) -> str:
    """Ссылка на карту OpenStreetMap с отметкой точки (открывается в браузере; ничего не скачивается и не ключей не требует)."""
    return f"https://www.openstreetmap.org/?mlat={lat:.6f}&mlon={lon:.6f}#map=15/{lat:.6f}/{lon:.6f}"


def present_position(row, now) -> Optional[dict]:
    """Позиция из строки БД в виде для диспетчера; None — позиции у водителя ещё нет."""
    if row is None or row.get("lat") is None:
        return None
    recorded_at = row["recorded_at"]
    age = max(0, int((now - recorded_at).total_seconds()))
    return {
        "lat": row["lat"],
        "lon": row["lon"],
        "accuracy_m": row.get("accuracy_m"),
        "speed_kmh": speed_kmh(row.get("speed_mps")),
        "heading_deg": row.get("heading_deg"),
        "recorded_at": recorded_at,
        "age_s": age,
        "freshness": freshness(recorded_at, now),
        "map_url": map_url(row["lat"], row["lon"]),
    }
