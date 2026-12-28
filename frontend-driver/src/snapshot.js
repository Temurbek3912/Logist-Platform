// Последний рейс и счётчик РТО, полученные от сервера, — на телефоне. Зачем: приложение, открытое без связи
// (service worker даёт саму страницу, см. public/sw.js), иначе показало бы пустой экран «Нет связи», хотя водитель
// ехал по этому рейсу минуту назад. С снимком он видит рейс и остановки и может работать: отметки встают в очередь
// (queue.js), экран строится как «снимок + наложение очереди» (overlay.js).
//
// Что хранится — это данные рейса вместе с адресами и именами клиентов, на телефоне самого водителя (там же уже
// лежит его токен). Поэтому: снимок стирается при ручном «Выйти», не показывается другому водителю и не
// живёт дольше суток (срок сессии водителя). Хранилище передаётся параметром — как у очереди: проверки в Node
// подставляют своё, приложение — localStorage (sync.js::browserStorage).

export const SNAPSHOT_KEY = 'logist-driver-snapshot';
export const SNAPSHOT_MAX_AGE_MS = 24 * 60 * 60 * 1000;
const VERSION = 1;
const CLOCK_SKEW_MS = 60 * 1000; // часы телефона могли подвинуть назад: «из будущего» — недоверие

function isRoute(r) {
  return Boolean(r) && typeof r === 'object' && Array.isArray(r.stops) && typeof r.route_id === 'string';
}

// Сохраняет снимок. Рейса нет (null: завершён или отменён) — старый снимок стирается: показывать его нельзя.
// Возвращает false, если сохранить не удалось (нет места/памяти): приложение от этого не ломается.
export function saveSnapshot(storage, { driverId, route, rto, fetchedAt }) {
  try {
    if (!route) {
      storage.removeItem(SNAPSHOT_KEY);
      return true;
    }
    storage.setItem(SNAPSHOT_KEY, JSON.stringify({ v: VERSION, driverId, route, rto: rto || null, fetchedAt }));
    return true;
  } catch (e) {
    return false;
  }
}

// Снимок для этого водителя или null: нет записи, испорчена, чужая, старше суток, из будущего, без остановок.
export function loadSnapshot(storage, driverId, nowMs = Date.now()) {
  try {
    const raw = storage.getItem(SNAPSHOT_KEY);
    if (!raw) return null;
    const s = JSON.parse(raw);
    if (!s || s.v !== VERSION || typeof driverId !== 'string' || s.driverId !== driverId) return null;
    if (!isRoute(s.route)) return null;
    if (!Number.isFinite(s.fetchedAt) || nowMs - s.fetchedAt > SNAPSHOT_MAX_AGE_MS || s.fetchedAt > nowMs + CLOCK_SKEW_MS) return null;
    return { route: s.route, rto: s.rto && typeof s.rto === 'object' ? s.rto : null, fetchedAt: s.fetchedAt };
  } catch (e) {
    return null;
  }
}

export function clearSnapshot(storage) {
  try {
    storage.removeItem(SNAPSHOT_KEY);
  } catch (e) {
    /* нечего стирать */
  }
}

// Снимок другого водителя на этом телефоне стирается: он не должен лежать там, пока новый водитель не получит свой.
export function pruneSnapshot(storage, driverId) {
  try {
    const raw = storage.getItem(SNAPSHOT_KEY);
    if (!raw) return;
    const s = JSON.parse(raw);
    if (!s || s.driverId !== driverId) storage.removeItem(SNAPSHOT_KEY);
  } catch (e) {
    clearSnapshot(storage); // нечитаемую запись тоже незачем хранить
  }
}
