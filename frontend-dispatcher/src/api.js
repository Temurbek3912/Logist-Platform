// Клиент к backend (см. /mnt/user-data/outputs/tms_backend.zip — Фазы 0-3).
// Адрес API берётся из переменной окружения VITE_API_URL (см. .env.example),
// по умолчанию — локальный backend из docker-compose (Фаза 0).
const BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000';

// --- Вход. Токен диспетчера живёт в sessionStorage: он стирается, когда закрывают
// окно/приложение (диспетчерская — рабочее место, а не телефон водителя, и «запомнить
// навсегда» здесь было бы небезопасной привычкой). В localStorage его нарочно нет.
const TOKEN_KEY = 'logist-dispatcher-token';

function readStoredToken() {
  try {
    return sessionStorage.getItem(TOKEN_KEY) || null;
  } catch (e) {
    return null; // нет sessionStorage (SSR/приватный режим) — токен живёт только в памяти
  }
}

let authToken = readStoredToken();
let onUnauthorized = null;

export function getAuthToken() {
  return authToken;
}

export function setAuthToken(token) {
  authToken = token || null;
  try {
    if (authToken) sessionStorage.setItem(TOKEN_KEY, authToken);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch (e) {
    /* не критично: токен останется в памяти до перезагрузки */
  }
}

// Вызывается, когда backend отвечает 401 на запрос, отправленный С токеном (истёк или
// отозван). На неудачный ВХОД это не срабатывает — там 401 означает «неверный пароль».
export function setUnauthorizedHandler(fn) {
  onUnauthorized = fn;
}

async function request(path, options = {}, { auth = true } = {}) {
  const headers = { 'Content-Type': 'application/json' };
  // Каким токеном ушёл ЭТОТ запрос: ответ 401 значит «сессия кончилась» только для него (см. ниже).
  const tokenSent = auth ? authToken : null;
  if (tokenSent) headers.Authorization = `Bearer ${tokenSent}`;
  let response;
  try {
    response = await fetch(BASE_URL + path, { ...options, headers });
  } catch (e) {
    const error = new Error('network');
    error.network = true; // не достучались до сервера вообще
    throw error;
  }
  if (!response.ok) {
    let detail = response.statusText;
    let code = null;
    let reason = null;
    let retryAfter = null;
    try {
      const body = await response.json();
      const d = body.detail;
      if (d && typeof d === 'object' && !Array.isArray(d)) {
        // Новые эндпоинты (вход, водитель) отвечают {code, message}, а не строкой.
        code = d.code || null;
        reason = d.reason || null;
        retryAfter = d.retry_after_s ?? null;
        detail = d.message || detail;
      } else {
        detail = d || detail;
      }
    } catch (e) {
      /* тело ответа не JSON — оставляем statusText */
    }
    // status нужен интерфейсу, чтобы показать понятное сообщение на языке
    // диспетчера для 404/409 (detail от backend — только по-русски).
    const error = new Error(`${response.status}: ${detail}`);
    error.status = response.status;
    error.code = code;
    error.reason = reason;
    error.retryAfter = retryAfter;
    // Выход на экран входа — только если отвергнут ТЕКУЩИЙ токен. Запрос, ушедший со старым токеном до смены
    // пароля (опрос заказов или позиций «в полёте»), после смены получает 401 session_revoked, но человек
    // уже работает с новым токеном — выбрасывать его на вход за собственную смену пароля нельзя.
    if (response.status === 401 && tokenSent && tokenSent === authToken && onUnauthorized) onUnauthorized(error);
    throw error;
  }
  if (response.status === 204) return null;
  return response.json();
}

export const api = {
  // --- Заказы (Фаза 0) ---
  getOrders(status) {
    const q = status ? `?status=${encodeURIComponent(status)}` : '';
    return request(`/orders${q}`);
  },
  createOrder(data) {
    return request('/orders', { method: 'POST', body: JSON.stringify(data) });
  },
  updateOrder(id, changes) {
    return request(`/orders/${id}`, { method: 'PATCH', body: JSON.stringify(changes) });
  },
  deleteOrder(id) {
    return request(`/orders/${id}`, { method: 'DELETE' });
  },
  // Вход диспетчера: логин и пароль его учётной записи. Токен сохраняется здесь же, чтобы дальше все запросы
  // шли с ним. Ошибки: 401 invalid_credentials / account_disabled, 429 too_many_attempts (retryAfter, секунд),
  // error.network — сервер недоступен. Ответ: {token, login, full_name, is_admin, …}.
  async login(login, password) {
    const res = await request('/auth/dispatcher-login', { method: 'POST', body: JSON.stringify({ login, password }) }, { auth: false });
    setAuthToken(res.token);
    return res;
  },
  // Кто я: {user_id, login, full_name, is_admin}. Нужен после перезагрузки страницы — токен уже есть, а имени нет.
  getMe() {
    return request('/auth/me');
  },
  // Смена СВОЕГО пароля. Ответ — новый токен (старые сессии этой записи завершены), он сохраняется здесь же.
  // Неверный прежний пароль — 403 wrong_current_password (НЕ 401: иначе приложение решило бы, что сессия кончилась).
  async changePassword(currentPassword, newPassword) {
    const res = await request('/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    });
    setAuthToken(res.token);
    return res;
  },
  // --- Учётные записи и журнал (только администратор) ---
  listAccounts() {
    return request('/dispatchers');
  },
  createAccount(data) {
    return request('/dispatchers', { method: 'POST', body: JSON.stringify(data) });
  },
  updateAccount(id, changes) {
    return request(`/dispatchers/${id}`, { method: 'PATCH', body: JSON.stringify(changes) });
  },
  resetAccountPassword(id, newPassword) {
    return request(`/dispatchers/${id}/password`, { method: 'POST', body: JSON.stringify({ new_password: newPassword }) });
  },
  listAudit(limit = 100) {
    return request(`/audit?limit=${limit}`);
  },
  // Выдать водителю НОВЫЙ код доступа (старый перестаёт работать). Код приходит один раз.
  issueDriverAccessCode(id) {
    return request(`/drivers/${id}/access-code`, { method: 'POST' });
  },
  revokeDriverAccessCode(id) {
    return request(`/drivers/${id}/access-code`, { method: 'DELETE' });
  },
  // Недоставленный заказ ('failed') → обратно в очередь ('new'): диспетчер решил
  // попробовать снова. 409 — статус заказа уже другой, 404 — заказа больше нет.
  requeueOrder(id) {
    return request(`/orders/${id}/requeue`, { method: 'POST' });
  },

  // --- Машины (Фаза 0 + локация для Фазы 1) ---
  getVehicles() {
    return request('/vehicles');
  },
  createVehicle(data) {
    return request('/vehicles', { method: 'POST', body: JSON.stringify(data) });
  },
  updateVehicle(id, changes) {
    return request(`/vehicles/${id}`, { method: 'PATCH', body: JSON.stringify(changes) });
  },
  deleteVehicle(id) {
    return request(`/vehicles/${id}`, { method: 'DELETE' });
  },
  updateVehicleLocation(id, lat, lon) {
    return request(`/vehicles/${id}/location`, {
      method: 'PATCH',
      body: JSON.stringify({ lat, lon }),
    });
  },

  // --- Водители (Фаза 0) ---
  getDrivers() {
    return request('/drivers');
  },
  createDriver(data) {
    return request('/drivers', { method: 'POST', body: JSON.stringify(data) });
  },
  updateDriver(id, changes) {
    return request(`/drivers/${id}`, { method: 'PATCH', body: JSON.stringify(changes) });
  },
  deleteDriver(id) {
    return request(`/drivers/${id}`, { method: 'DELETE' });
  },

  // --- Построение маршрутов (Фаза 1, с РТО из Фазы 2 и топливом из Фазы 3) ---
  planRoutes(payload) {
    return request('/routes/plan', { method: 'POST', body: JSON.stringify(payload) });
  },
  getRoute(routeId) {
    return request(`/routes/${routeId}`);
  },
  // Построенные, но не начатые маршруты — чтобы после перезагрузки страницы
  // они не пропадали из виду (и их можно было отменить).
  listRoutes(status = 'planned') {
    return request(`/routes?status=${encodeURIComponent(status)}`);
  },
  // Отмена маршрута: заказы возвращаются в очередь (см. DELETE /routes/{id}).
  cancelRoute(routeId) {
    return request(`/routes/${routeId}`, { method: 'DELETE' });
  },

  // --- РТО (Фаза 2) ---
  getRtoStatus(driverId) {
    return request(`/rto/status/${driverId}`);
  },
  logRtoEvent(data) {
    return request('/rto/events', { method: 'POST', body: JSON.stringify(data) });
  },

  // --- Отчёты: «план против факта» и РТО по рейсу (app/routers/reports.py) ---
  // Список идущих и завершённых рейсов со сводкой по остановкам; status: all | active | completed.
  listRouteReports(status = 'all') {
    return request(`/reports/routes?status=${encodeURIComponent(status)}`);
  },
  getRouteReport(routeId) {
    return request(`/reports/routes/${encodeURIComponent(routeId)}`);
  },

  // --- Позиции водителей на идущих рейсах (app/routers/positions.py): только последняя точка, истории нет ---
  listPositions() {
    return request('/positions');
  },

  // --- Топливо/АЗС (Фаза 3) ---
  getNearbyFuelStations(lat, lon, limit = 5) {
    return request(`/fuel-stations/nearby?lat=${lat}&lon=${lon}&limit=${limit}`);
  },
  emergencyRefuel(routeId, data) {
    return request(`/routes/${routeId}/emergency-refuel`, {
      method: 'POST',
      body: JSON.stringify(data),
    });
  },
};

export const API_BASE_URL = BASE_URL;
