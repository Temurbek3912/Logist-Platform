// Клиент к backend-stack: только то, что нужно водителю. Адрес — VITE_API_URL.
//
// Ошибки backend бывают двух видов, и оба разбираются здесь, чтобы
// компоненты видели одну форму:
//   * `detail` — объект {code, message[, expected_sequence_no]} — так
//     отвечают эндпоинты водителя (app/routers/driver_app.py);
//   * `detail` — обычная строка (старые эндпоинты) или список ошибок
//     валидации FastAPI (422).
// В `error.code` попадает машинный код (если он был), в `error.message` —
// запасной текст, а `error.network = true` — если до сервера вообще не
// достучались (нет связи): это отдельный случай, водителю на трассе он
// встречается чаще всего.
const BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000';

// --- Сессия водителя. Хранится в localStorage телефона: водитель не должен вводить код при каждом
// открытии приложения на трассе. Срок токена ограничен сервером (по умолчанию 24 ч); здесь он
// запоминается только затем, чтобы не отправлять заведомо просроченный токен. Это НЕ защита:
// настоящая проверка срока — на сервере. Токен нельзя отозвать до истечения срока (см.
// backend-stack/backend/app/services/auth.py) — потерянный телефон «в игре» до конца срока.
const SESSION_KEY = 'logist-driver-session';

function loadSession() {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return { session: null, expired: false };
    const s = JSON.parse(raw);
    if (!s || typeof s.token !== 'string' || typeof s.driverId !== 'string') return { session: null, expired: false };
    if (typeof s.expiresAt === 'number' && s.expiresAt <= Date.now()) {
      localStorage.removeItem(SESSION_KEY); // просроченный токен незачем хранить на телефоне
      return { session: null, expired: true };
    }
    return { session: s, expired: false };
  } catch (e) {
    return { session: null, expired: false }; // нет localStorage/испорченная запись — как будто сессии нет
  }
}

const loaded = loadSession();
let session = loaded.session;
const expiredOnLoad = loaded.expired;
let onUnauthorized = null;

export function getSession() {
  return session;
}

// Сессия была, но к моменту открытия приложения уже истекла — экран входа скажет об этом, а не
// промолчит, будто водитель никогда не входил.
export function sessionExpiredOnLoad() {
  return expiredOnLoad;
}

function saveSession(next) {
  session = next;
  try {
    if (next) localStorage.setItem(SESSION_KEY, JSON.stringify(next));
    else localStorage.removeItem(SESSION_KEY);
  } catch (e) {
    /* не критично: после перезапуска код придётся ввести заново */
  }
}

export function clearSession() {
  saveSession(null);
}

// Вызывается, когда сервер ответил 401 на запрос, отправленный С токеном (истёк или отозван
// сменой секрета). На неудачный ВХОД это не срабатывает — там 401 означает «неверный код».
export function setUnauthorizedHandler(fn) {
  onUnauthorized = fn;
}

async function request(path, options = {}, { auth = true } = {}) {
  const headers = { 'Content-Type': 'application/json' };
  if (auth && session) headers.Authorization = `Bearer ${session.token}`;
  const sentWithToken = Boolean(auth && session);
  let response;
  try {
    response = await fetch(BASE_URL + path, { ...options, headers });
  } catch (e) {
    const error = new Error('network');
    error.network = true;
    throw error;
  }
  if (!response.ok) {
    let detail = response.statusText;
    let code = null;
    let extra = {};
    try {
      const body = await response.json();
      if (body && typeof body.detail === 'object' && !Array.isArray(body.detail) && body.detail) {
        code = body.detail.code || null;
        detail = body.detail.message || detail;
        extra = body.detail;
      } else if (typeof body.detail === 'string') {
        detail = body.detail;
      }
    } catch (e) {
      /* тело ответа не JSON — оставляем statusText */
    }
    const error = new Error(detail);
    error.status = response.status;
    error.code = code;
    error.extra = extra;
    if (response.status === 401 && sentWithToken && onUnauthorized) onUnauthorized(error);
    throw error;
  }
  return response.json();
}

const enc = encodeURIComponent;

export const api = {
  // Вход по коду доступа, который выдал диспетчер. Сессия сохраняется здесь же. Ошибки: 401
  // invalid_code (неверный или отозванный код), 429 too_many_attempts (extra.retry_after_s),
  // error.network — сервера не видно.
  async login(code) {
    const res = await request('/auth/driver-login', { method: 'POST', body: JSON.stringify({ code }) }, { auth: false });
    saveSession({ token: res.token, driverId: res.driver_id, expiresAt: Date.parse(res.expires_at) || null });
    return res;
  },
  // null — у водителя нет рейса (не ошибка); 404 — такого водителя нет.
  getRoute(driverId) {
    return request(`/drivers/${enc(driverId)}/route`);
  },
  getRtoStatus(driverId) {
    return request(`/rto/status/${enc(driverId)}`);
  },
  // occurredAt / clientEventId — из офлайн-очереди (queue.js): МОМЕНТ действия (а не отправки) и
  // идентификатор, по которому сервер отличает повторную отправку от нового события. Без них (старый
  // вызов) сервер берёт своё время. clientEventId обязан быть UUID — иначе 422 (см. queue.js::newUuid).
  sendRtoEvent({ driverId, routeId, eventType, occurredAt, clientEventId }) {
    const body = { driver_id: driverId, route_id: routeId || null, event_type: eventType };
    if (occurredAt) body.event_time = occurredAt;
    if (clientEventId) body.client_event_id = clientEventId;
    return request('/rto/events', { method: 'POST', body: JSON.stringify(body) });
  },
  // Позиция водителя (не через очередь: скоропортящаяся, см. positionReporter.js). 409 no_active_route — рейса нет.
  sendPosition(driverId, fix) {
    return request('/driver/position', { method: 'POST', body: JSON.stringify({ driver_id: driverId, ...fix }) });
  },
  markStopDone(routeId, sequenceNo, driverId, occurredAt) {
    const body = { driver_id: driverId };
    if (occurredAt) body.occurred_at = occurredAt;
    return request(`/routes/${enc(routeId)}/stops/${enc(sequenceNo)}/done`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
  },
  markStopFailed(routeId, sequenceNo, driverId, reason, occurredAt) {
    const body = { driver_id: driverId, reason };
    if (occurredAt) body.occurred_at = occurredAt;
    return request(`/routes/${enc(routeId)}/stops/${enc(sequenceNo)}/fail`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
  },
  completeRoute(routeId, driverId) {
    return request(`/routes/${enc(routeId)}/complete`, {
      method: 'POST',
      body: JSON.stringify({ driver_id: driverId }),
    });
  },
  emergencyRefuel(routeId, { afterSequenceNo, lat, lon }) {
    return request(`/routes/${enc(routeId)}/emergency-refuel`, {
      method: 'POST',
      body: JSON.stringify({
        after_sequence_no: afterSequenceNo,
        current_lat: lat,
        current_lon: lon,
      }),
    });
  },
};
