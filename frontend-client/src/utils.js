// localInputToIso/isoToLocalInput — те же функции, что и в
// frontend-dispatcher/src/utils.js (см. комментарий там): <input
// type="datetime-local"> отдаёт время без часового пояса, а backend
// трактует его как UTC. Здесь только эти две — остальной utils.js
// диспетчера (diffPayload, форматирование статусов машин/заказов и т.д.)
// этому приложению не нужен.
export function localInputToIso(value) {
  if (!value) return value;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? value : d.toISOString();
}

export function isoToLocalInput(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
    + `T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function formatDateTime(iso, locale = 'ru-RU') {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString(locale, {
    day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
  });
}

// Разумные умолчания для окон времени, чтобы форма не была пустой:
// забор — через час на 3 часа, доставка — через 3 часа на сутки. Клиент
// может поправить; главное — по умолчанию проходят проверку backend
// (конец окна позже начала, доставка не раньше начала забора, окно забора не в прошлом).
//
// Значения — МЕСТНОЕ время устройства: <input type="datetime-local"> показывает и отдаёт местное
// время, а localInputToIso потом переводит его в UTC. Раньше здесь стояло
// `toISOString().slice(0, 16)` — это время по UTC, выданное за местное: в Ташкенте (UTC+5) окна по
// умолчанию оказывались на 5 часов раньше задуманного, и клиент, не тронувший их, заказывал
// «забрать» то, что уже в прошлом (backend этого не проверял и принимал молча).
export function defaultWindows() {
  const now = Date.now();
  const local = (ms) => isoToLocalInput(new Date(ms).toISOString());
  const h = 3600 * 1000;
  return {
    pickup_window_start: local(now + h),
    pickup_window_end: local(now + 4 * h),
    delivery_window_start: local(now + 3 * h),
    delivery_window_end: local(now + 24 * h),
  };
}
