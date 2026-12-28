"""
Аутентификация и права доступа — чистая логика, без FastAPI и Postgres
(тонкая обвязка — app/auth_deps.py и app/routers/auth.py; тесты —
tests/test_auth.py, tests/test_accounts.py и tests/test_auth_policy.py).

Три роли доступа:
  * публичный — только то, что обязано быть открытым по замыслу: форма
    «отправить посылку» и отслеживание заказа клиентом, вход, /health;
  * диспетчер — всё остальное. У каждого диспетчера СВОЯ учётная запись (строка
    `users` с ролью 'dispatcher' или 'admin', логин + пароль). Администратор
    дополнительно управляет записями и читает журнал действий. Общего пароля для
    работы больше нет: DISPATCHER_PASSWORD служит только для создания самого
    первого администратора (см. app/routers/auth.py::dispatcher_login);
  * водитель — только свои данные и действия: свой рейс, отметка своих
    остановок, свой счётчик РТО, завершение своего рейса. Водитель входит
    по КОДУ ДОСТУПА, который выдаёт диспетчер (10 символов, выдаётся один
    раз, в базе хранится только ключевой хеш).
Диспетчер при этом может всё, что может водитель, за любого водителя —
диспетчерское приложение уже само шлёт события РТО и «Срочную АЗС».

Токен — подписанная строка `payload.signature` (HMAC-SHA256 от AUTH_SECRET),
без сторонних библиотек. Решения, о которых стоит знать:
  * токен ВОДИТЕЛЯ нельзя отозвать до истечения срока: потерянный телефон
    остаётся «в игре» до конца срока токена (по умолчанию 24 ч); выдача нового
    кода это НЕ меняет. Немедленно отзывает всё только смена AUTH_SECRET (заодно
    она обнуляет и все коды доступа);
  * токен ДИСПЕТЧЕРА отзывается сразу: он несёт id записи, а каждый запрос с ним
    сверяется с базой (запись есть, не отключена, токен выдан не раньше
    `users.sessions_valid_after` — `session_problem`). Отключение записи, смена и
    сброс пароля обнуляют все её сессии. Цена — один короткий запрос в БД на
    запрос диспетчера;
  * токен диспетчера БЕЗ id записи (выданный до перехода на учётные записи)
    отвергается — человеку придётся войти заново; токены водителей это не трогает;
  * пароли — scrypt (стандартная библиотека), соль у каждого своя; проверка
    всегда выполняет scrypt, даже для несуществующего логина, чтобы время ответа не
    выдавало, есть ли такой логин;
  * ключи для подписи токенов и для хеша кодов получаются из AUTH_SECRET
    РАЗНЫМИ производными (`_derive`), чтобы один и тот же ключ не работал в
    двух разных ролях;
  * подпись проверяется ДО разбора содержимого токена;
  * срок действия проверяется самим сервером (`exp` внутри подписанных
    данных), а не клиентом.

Код доступа — 10 символов алфавита Crockford base32 (без I, L, O, U), то
есть 50 бит. При вводе с телефона путаница O/0 и I/L/1 прощается
(`normalize_access_code`). Перебор онлайн ограничивает `LoginThrottle`
(по IP, в памяти процесса — см. оговорки у класса).
"""
import base64
import binascii
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Deque, Dict, Mapping, Optional

TOKEN_VERSION = 1
ROLE_DISPATCHER = "dispatcher"
ROLE_DRIVER = "driver"

MIN_SECRET_LENGTH = 32
MIN_PASSWORD_LENGTH = 10
# Значения-заготовки из .env.example и типичные «забытые» — запускаться с ними
# нельзя: пароль, который знает каждый, прочитавший репозиторий, не пароль.
_PLACEHOLDER_RE = re.compile(r"change[-_ ]?me|replace[-_ ]?me|example|password123|^password$|^secret$", re.I)

DEFAULT_DISPATCHER_SESSION_HOURS = 12
DEFAULT_DRIVER_SESSION_HOURS = 24
_MAX_SESSION_HOURS = 24 * 30

# Алфавит Crockford base32: без I, L, O, U — их путают с 1, 1, 0 и V.
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 10
_CODE_CONFUSABLES = str.maketrans({"I": "1", "L": "1", "O": "0"})

_MAX_TOKEN_LENGTH = 1024


class AuthConfigError(Exception):
    """Конфигурация аутентификации неверна — приложение не должно запускаться."""


class TokenError(Exception):
    """Токен не принят. `code` — машинный код причины, не для показа пользователю как есть."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class AuthConfig:
    secret: bytes
    dispatcher_password: str
    dispatcher_session_s: int
    driver_session_s: int


@dataclass(frozen=True)
class Principal:
    role: str
    driver_id: Optional[str] = None   # заполнен только у водителя
    user_id: Optional[str] = None     # заполнен только у диспетчера: id его записи в users
    is_admin: bool = False            # только у диспетчера; берётся из БД, а не из токена (смена роли действует сразу)
    issued_at: Optional[int] = None   # когда выдан токен (секунды) — для сверки с sessions_valid_after


def _hours(env: Mapping[str, str], name: str, default: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default * 3600
    try:
        value = int(raw)
    except ValueError:
        raise AuthConfigError(f"{name} должно быть целым числом часов, получено {raw!r}") from None
    if not 1 <= value <= _MAX_SESSION_HOURS:
        raise AuthConfigError(f"{name} должно быть от 1 до {_MAX_SESSION_HOURS} часов, получено {value}")
    return value * 3600


def load_auth_config(env: Mapping[str, str]) -> AuthConfig:
    """
    Разбирает и ПРОВЕРЯЕТ настройки. Сознательно не бывает режима «защита
    выключена»: пропущенная настройка — ошибка запуска с понятным текстом, а
    не молчаливо открытый API. Для локальной пробы достаточно любых
    значений нужной длины.
    """
    secret = (env.get("AUTH_SECRET") or "").strip()
    password = env.get("DISPATCHER_PASSWORD") or ""
    problems = []
    if len(secret) < MIN_SECRET_LENGTH:
        problems.append(
            f"AUTH_SECRET не задан или короче {MIN_SECRET_LENGTH} символов "
            "(например: python3 -c \"import secrets; print(secrets.token_urlsafe(48))\")"
        )
    elif _PLACEHOLDER_RE.search(secret):
        problems.append("AUTH_SECRET содержит значение-заготовку из .env.example — задайте свой")
    if len(password) < MIN_PASSWORD_LENGTH:
        problems.append(f"DISPATCHER_PASSWORD не задан или короче {MIN_PASSWORD_LENGTH} символов")
    elif _PLACEHOLDER_RE.search(password):
        problems.append("DISPATCHER_PASSWORD содержит значение-заготовку из .env.example — задайте свой")
    if problems:
        raise AuthConfigError("; ".join(problems))
    return AuthConfig(
        secret=secret.encode("utf-8"),
        dispatcher_password=password,
        dispatcher_session_s=_hours(env, "DISPATCHER_SESSION_HOURS", DEFAULT_DISPATCHER_SESSION_HOURS),
        driver_session_s=_hours(env, "DRIVER_SESSION_HOURS", DEFAULT_DRIVER_SESSION_HOURS),
    )


def _derive(cfg: AuthConfig, purpose: bytes) -> bytes:
    return hmac.new(cfg.secret, b"logist/" + purpose, hashlib.sha256).digest()


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise ValueError("не base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def check_dispatcher_password(cfg: AuthConfig, candidate: str) -> bool:
    """Сравнение за постоянное время; длину пароля не выдаёт (сравниваются хеши)."""
    a = hashlib.sha256((candidate or "").encode("utf-8")).digest()
    b = hashlib.sha256(cfg.dispatcher_password.encode("utf-8")).digest()
    return hmac.compare_digest(a, b)


# --------------------------------------------------------------- токены

def issue_token(cfg: AuthConfig, role: str, driver_id: Optional[str] = None, now: Optional[float] = None,
                user_id: Optional[str] = None) -> str:
    if role not in (ROLE_DISPATCHER, ROLE_DRIVER):
        raise ValueError(f"неизвестная роль {role!r}")
    if (role == ROLE_DRIVER) != (driver_id is not None):
        raise ValueError("driver_id нужен ровно у роли водителя")
    if (role == ROLE_DISPATCHER) != (user_id is not None):
        raise ValueError("user_id нужен ровно у роли диспетчера")
    if driver_id is not None:
        driver_id = str(uuid.UUID(str(driver_id)))  # ValueError, если это не UUID
    if user_id is not None:
        user_id = str(uuid.UUID(str(user_id)))
    issued = int(time.time() if now is None else now)
    ttl = cfg.driver_session_s if role == ROLE_DRIVER else cfg.dispatcher_session_s
    payload = {"v": TOKEN_VERSION, "r": role, "iat": issued, "exp": issued + ttl}
    if driver_id is not None:
        payload["d"] = driver_id
    if user_id is not None:
        payload["u"] = user_id
    body = _b64e(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _b64e(hmac.new(_derive(cfg, b"token/v1"), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def token_expiry(cfg: AuthConfig, role: str, now: Optional[float] = None) -> int:
    """Момент истечения токена, который будет выдан сейчас, — для ответа на вход."""
    issued = int(time.time() if now is None else now)
    return issued + (cfg.driver_session_s if role == ROLE_DRIVER else cfg.dispatcher_session_s)


def verify_token(cfg: AuthConfig, token: str, now: Optional[float] = None) -> Principal:
    if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_LENGTH:
        raise TokenError("malformed")
    parts = token.split(".")
    if len(parts) != 2 or not all(parts):
        raise TokenError("malformed")
    body, sig = parts
    try:
        got = _b64d(sig)
    except (ValueError, binascii.Error):
        raise TokenError("malformed") from None
    want = hmac.new(_derive(cfg, b"token/v1"), body.encode("ascii", "ignore"), hashlib.sha256).digest()
    # Подпись — ДО разбора содержимого: чужие данные не парсим.
    if not hmac.compare_digest(got, want):
        raise TokenError("bad_signature")
    try:
        payload = json.loads(_b64d(body))
    except (ValueError, binascii.Error):
        raise TokenError("malformed") from None
    if not isinstance(payload, dict) or payload.get("v") != TOKEN_VERSION:
        raise TokenError("unsupported")
    role, exp = payload.get("r"), payload.get("exp")
    if role not in (ROLE_DISPATCHER, ROLE_DRIVER) or isinstance(exp, bool) or not isinstance(exp, int):
        raise TokenError("malformed")
    if (time.time() if now is None else now) >= exp:
        raise TokenError("expired")
    iat = payload.get("iat")
    if isinstance(iat, bool) or not isinstance(iat, int):
        raise TokenError("malformed")
    driver_id, user_id = payload.get("d"), payload.get("u")
    if role == ROLE_DRIVER:
        if user_id is not None:
            raise TokenError("malformed")
        try:
            driver_id = str(uuid.UUID(str(driver_id)))
        except ValueError:
            raise TokenError("malformed") from None
        return Principal(role=role, driver_id=driver_id, issued_at=iat)
    if driver_id is not None:
        raise TokenError("malformed")
    if user_id is None:
        raise TokenError("unsupported")  # токен диспетчера до перехода на учётные записи — войти заново
    try:
        user_id = str(uuid.UUID(str(user_id)))
    except ValueError:
        raise TokenError("malformed") from None
    return Principal(role=role, user_id=user_id, issued_at=iat)


def bearer_token_from_header(value: Optional[str]) -> Optional[str]:
    """`Authorization: Bearer <token>` → токен; всё остальное → None."""
    if not value:
        return None
    parts = value.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        return None
    return parts[1].strip()


# --------------------------------------------------------- коды доступа

def generate_access_code(choice: Callable[[str], str] = secrets.choice) -> str:
    """Новый код в виде `ABCDE-FGHJK` (дефис — только для чтения человеком)."""
    raw = "".join(choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    return f"{raw[:5]}-{raw[5:]}"


def normalize_access_code(raw: Optional[str]) -> Optional[str]:
    """
    То, что ввёл человек → канонические 10 символов, либо None, если это не
    может быть кодом. Прощает регистр, пробелы, дефисы и путаницу O/0, I/L/1.
    """
    if not isinstance(raw, str):
        return None
    cleaned = re.sub(r"[\s\-]", "", raw).upper().translate(_CODE_CONFUSABLES)
    if len(cleaned) != CODE_LENGTH or any(ch not in CODE_ALPHABET for ch in cleaned):
        return None
    return cleaned


def access_code_lookup_hash(cfg: AuthConfig, raw: Optional[str]) -> Optional[str]:
    """
    Ключевой хеш для поиска водителя по коду (хранится в drivers.access_code_hash,
    уникален). Ключевой, а не просто SHA-256: код короткий (50 бит), и утечка
    базы с обычными хешами позволила бы перебрать коды оффлайн; без AUTH_SECRET
    этот хеш перебирать нечем.
    """
    code = normalize_access_code(raw)
    if code is None:
        return None
    return hmac.new(_derive(cfg, b"access-code/v1"), code.encode("ascii"), hashlib.sha256).hexdigest()


# ------------------------------------------------ учётные записи диспетчеров

BOOTSTRAP_LOGIN = "admin"
LOGIN_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,39}")
PASSWORD_MAX_LENGTH = 256
PASSWORD_MESSAGES = {
    "too_short": f"Пароль короче {MIN_PASSWORD_LENGTH} символов",
    "too_long": f"Пароль длиннее {PASSWORD_MAX_LENGTH} символов",
    "placeholder": "Пароль похож на значение-заготовку — придумайте свой",
    "same_as_login": "Пароль не должен совпадать с логином",
}

# Параметры scrypt зафиксированы: хеш с другими параметрами считается испорченным (иначе значение
# из базы могло бы заставить сервер выделить гигабайты памяти). Память — 128·N·r = 16 МиБ.
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P, _SCRYPT_LEN = 2 ** 14, 8, 1, 32
_SCRYPT_PREFIX = "scrypt"


def normalize_login(raw: Optional[str]) -> Optional[str]:
    """Логин в каноническом виде (строчные a-z, цифры, . _ -; 3–40 символов) или None."""
    if not isinstance(raw, str):
        return None
    login = raw.strip().lower()
    return login if LOGIN_RE.fullmatch(login) else None


MAX_FULL_NAME_LENGTH = 120


def normalize_full_name(raw: Optional[str]) -> Optional[str]:
    """Имя для показа: пробельные схлопнуты, 1–120 символов, без управляющих; иначе None."""
    if not isinstance(raw, str) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", raw):
        return None
    name = " ".join(raw.split())
    return name if 1 <= len(name) <= MAX_FULL_NAME_LENGTH else None


def password_problem(password: Optional[str], login: Optional[str] = None) -> Optional[str]:
    """Код причины, по которой пароль не годится (ключ PASSWORD_MESSAGES), или None."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        return "too_short"
    if len(password) > PASSWORD_MAX_LENGTH:
        return "too_long"
    if _PLACEHOLDER_RE.search(password):
        return "placeholder"
    if login and password.strip().lower() == login.strip().lower():
        return "same_as_login"
    return None


def hash_password(password: str, salt: Optional[bytes] = None) -> str:
    """`scrypt$N$r$p$соль$хеш` (соль и хеш — base64url). Соль у каждого пароля своя."""
    salt = os.urandom(16) if salt is None else salt
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_LEN)
    return f"{_SCRYPT_PREFIX}${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64e(salt)}${_b64e(digest)}"


def _parse_password_hash(stored: Optional[str]):
    """(соль, ожидаемый хеш) или None, если запись не нашего формата (заглушка, пустая, чужие параметры)."""
    if not isinstance(stored, str) or len(stored) > 512:
        return None
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != _SCRYPT_PREFIX:
        return None
    try:
        if (int(parts[1]), int(parts[2]), int(parts[3])) != (_SCRYPT_N, _SCRYPT_R, _SCRYPT_P):
            return None
        salt, digest = _b64d(parts[4]), _b64d(parts[5])
    except (ValueError, binascii.Error):
        return None
    if len(salt) < 8 or len(digest) != _SCRYPT_LEN:
        return None
    return salt, digest


_DUMMY_SALT = b"logist-dummy-salt"
_dummy_lock = threading.Lock()
_dummy_digest: Optional[bytes] = None


def _dummy() -> bytes:
    global _dummy_digest
    with _dummy_lock:
        if _dummy_digest is None:
            _dummy_digest = hashlib.scrypt(b"dummy", salt=_DUMMY_SALT, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_LEN)
        return _dummy_digest


def verify_password(stored: Optional[str], candidate: Optional[str]) -> bool:
    """
    Сравнение за постоянное время. scrypt выполняется ВСЕГДА — и для несуществующего логина
    (`stored=None`), и для испорченной записи (в том числе заглушки 'PLACEHOLDER_NOT_FOR_PROD', которой
    заведены записи водителей): по времени ответа нельзя понять, есть ли такой логин. Для записи не нашего
    формата ответ всегда False, даже если пароль случайно совпал бы с «эталоном» заглушки.
    """
    parsed = _parse_password_hash(stored)
    if parsed is None:
        salt, expected = _DUMMY_SALT, _dummy()
    else:
        salt, expected = parsed
    digest = hashlib.scrypt((candidate or "").encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_LEN)
    return hmac.compare_digest(digest, expected) and parsed is not None


SESSION_MESSAGES = {
    "account_missing": "Учётная запись не найдена — войдите заново",
    "account_disabled": "Учётная запись отключена",
    "session_revoked": "Сессия завершена (сменён пароль или вход выполнен на другом устройстве) — войдите заново",
}


def session_problem(account: Optional[Mapping], issued_at: Optional[int]) -> Optional[str]:
    """
    Код причины, по которой токен диспетчера больше не действует (ключ SESSION_MESSAGES), или None.
    `account` — строка users (role, is_active, sessions_valid_after) либо None, если записи нет.
    Токен, выданный РАНЬШЕ `sessions_valid_after` (целые секунды), отозван; выданный в ту же секунду —
    действует: именно так остаётся жив новый токен, выданный сразу после смены пароля.
    """
    if account is None or account.get("role") not in ("admin", "dispatcher"):
        return "account_missing"
    if not account.get("is_active"):
        return "account_disabled"
    valid_after = account.get("sessions_valid_after")
    if valid_after is not None:
        if not isinstance(valid_after, datetime):
            return "session_revoked"
        if issued_at is None or issued_at < math.floor(valid_after.timestamp()):
            return "session_revoked"
    return None


def account_change_problem(target: Mapping, changes: Mapping, actor_id: str, other_active_admins: int) -> Optional[str]:
    """
    Код причины отказа изменить учётную запись (`target` — как есть, `changes` — что просят:
    is_active/is_admin/full_name), или None. Правила: нельзя отключить или разжаловать СЕБЯ (администратор,
    потерявший доступ собственной рукой, ничего не исправит) и нельзя оставить систему без активного
    администратора (`other_active_admins` — сколько их останется, кроме этой записи).
    """
    try:
        is_self = uuid.UUID(str(target.get("id"))) == uuid.UUID(str(actor_id))
    except ValueError:
        is_self = False
    was_admin = target.get("role") == "admin"
    will_be_active = bool(changes.get("is_active", target.get("is_active")))
    will_be_admin = bool(changes.get("is_admin", was_admin))
    if is_self and (not will_be_active or (was_admin and not will_be_admin)):
        return "cannot_modify_self"
    keeps_admin_seat = will_be_admin and will_be_active
    if bool(target.get("is_active")) and was_admin and not keeps_admin_seat and other_active_admins < 1:
        return "last_admin"
    return None


# ------------------------------------------------------------ права

def driver_access_error(principal: Principal, driver_id) -> Optional[str]:
    """
    Текст ошибки (для 403) или None. Диспетчер действует за любого водителя;
    водитель — только за себя.
    """
    if principal.role == ROLE_DISPATCHER:
        return None
    if principal.role == ROLE_DRIVER and principal.driver_id is not None and driver_id is not None:
        try:
            if str(uuid.UUID(str(driver_id))) == principal.driver_id:
                return None
        except ValueError:
            pass
    return "Нет доступа к данным другого водителя"


# --------------------------------------------- ограничение перебора

class LoginThrottle:
    """
    Не более `max_failures` неудачных попыток входа за `window_s` секунд на
    один ключ (обычно — IP клиента); дальше вход закрыт до истечения окна.
    Успешный вход обнуляет счётчик ключа.

    Оговорки (сознательные):
      * счётчик живёт в памяти ОДНОГО процесса — при нескольких воркерах
        uvicorn/gunicorn лимит делится между ними (предел растёт кратно их
        числу); общий счётчик потребовал бы Redis или таблицы в БД;
      * ключ — IP, который видит приложение. За обратным прокси это адрес
        прокси (заблокирует всех сразу), пока uvicorn не запущен с
        `--proxy-headers` и доверенным `--forwarded-allow-ips`;
      * число отслеживаемых ключей ограничено (`max_keys`), иначе поток
        запросов с разных адресов раздул бы память.
    """

    def __init__(self, max_failures: int, window_s: int, clock: Callable[[], float] = time.monotonic,
                 max_keys: int = 10_000):
        if max_failures < 1 or window_s < 1:
            raise ValueError("max_failures и window_s должны быть положительными")
        self.max_failures = max_failures
        self.window_s = window_s
        self._clock = clock
        self._max_keys = max_keys
        self._failures: Dict[str, Deque[float]] = {}

    def _fresh(self, key: str) -> Deque[float]:
        q = self._failures.get(key)
        if q is None:
            return deque()
        cutoff = self._clock() - self.window_s
        while q and q[0] <= cutoff:
            q.popleft()
        if not q:
            self._failures.pop(key, None)
        return q

    def retry_after(self, key: str) -> int:
        """Сколько секунд ждать до следующей попытки; 0 — можно пытаться."""
        q = self._fresh(key)
        if len(q) < self.max_failures:
            return 0
        return max(1, int(q[0] + self.window_s - self._clock()) + 1)

    def record_failure(self, key: str) -> None:
        if key not in self._failures and len(self._failures) >= self._max_keys:
            self._evict()
        q = self._failures.setdefault(key, deque())
        q.append(self._clock())
        while len(q) > self.max_failures:  # старше последних max_failures всё равно не нужно
            q.popleft()

    def record_success(self, key: str) -> None:
        self._failures.pop(key, None)

    def _evict(self) -> None:
        for k in list(self._failures):
            self._fresh(k)
        while len(self._failures) >= self._max_keys:
            self._failures.pop(next(iter(self._failures)))
