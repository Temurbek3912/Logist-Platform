// Клиент к тому же backend, что и диспетчерское приложение
// (backend-stack/backend/app/routers/orders.py) — только два публичных
// эндпоинта, без какой-либо аутентификации (см. README.md, «Известные
// ограничения»): создание заказа и отслеживание ОДНОГО заказа по его id.
const BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000';

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(BASE_URL + path, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
    });
  } catch (e) {
    const error = new Error('network');
    error.network = true; // до сервера не достучались вообще (нет связи, сервер лежит)
    throw error;
  }
  if (!response.ok) {
    let detail = response.statusText;
    let code = null;
    let field = null;
    let reason = null;
    let retryAfter = null;
    try {
      const body = await response.json();
      const d = body.detail;
      if (d && typeof d === 'object' && !Array.isArray(d)) {
        // Отказы защиты заявок (429/503), «адрес не найден» и «заявка не прошла проверку»
        // приходят как {code, message, field?, reason?, retry_after_s?}, а не строкой.
        code = d.code || null;
        field = d.field || null;
        reason = d.reason || null;
        retryAfter = d.retry_after_s ?? null;
        detail = d.message || detail;
      } else if (Array.isArray(d)) {
        // Собственная проверка типов FastAPI/pydantic — список; без этой ветки сообщение
        // превращалось бы в «[object Object]».
        code = 'validation';
        detail = 'validation';
      } else {
        detail = d || detail;
      }
    } catch (e) {
      /* тело ответа не JSON (например, страница прокси) — оставляем statusText */
    }
    if (retryAfter == null) {
      const header = parseInt(response.headers?.get?.('Retry-After') ?? '', 10);
      if (Number.isFinite(header) && header > 0) retryAfter = header;
    }
    const error = new Error(`${response.status}: ${detail}`);
    error.status = response.status;
    error.code = code;
    error.field = field;
    error.reason = reason;
    error.retryAfter = retryAfter;
    throw error;
  }
  return response.json();
}

export const api = {
  createOrder(data) {
    return request('/orders', { method: 'POST', body: JSON.stringify(data) });
  },
  trackOrder(id) {
    return request(`/orders/${encodeURIComponent(id)}/track`);
  },
};
