// Статусы заказов/машин и подписи точек маршрута — раньше были готовыми
// русскими строками-константами, теперь функции от `t` (см.
// src/i18n/LanguageContext.jsx), чтобы работать на всех 3 языках
// интерфейса.

export function orderStatusLabel(t, status) {
  return t(`orderStatus.${status}`) || status;
}

// Причины недоставки — коды, которые присылает backend (app/services/stops.py::FAIL_REASONS).
// Код, которого интерфейс не знает (причину могли добавить на сервере раньше, чем
// обновили диспетчерскую), показываем как «другая причина», а не как голый ключ словаря.
export const FAIL_REASON_CODES = [
  'cargo_not_ready', 'client_unavailable', 'client_refused', 'address_not_found', 'cargo_damaged', 'other',
];

export function failReasonLabel(t, code) {
  return t(`failReason.${FAIL_REASON_CODES.includes(code) ? code : 'other'}`);
}

export function vehicleStatusLabel(t, status) {
  return t(`vehicleStatus.${status}`) || status;
}

export function formatTime(iso, locale = 'ru-RU') {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit', hour12: false });
}

// Дата и время для отчётов: рейс может идти больше суток, одного «чч:мм» (formatTime) мало.
export function formatDateTime(iso, locale = 'ru-RU') {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString(locale, { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
}

// Минуты → «5 ч 05 мин» / «45 мин». Нецелые и отрицательные округляются/берутся по модулю; знак — забота вызывающего.
export function formatDuration(minutes, t) {
  if (minutes === null || minutes === undefined || Number.isNaN(Number(minutes))) return '—';
  const total = Math.round(Math.abs(Number(minutes)));
  const h = Math.floor(total / 60);
  const m = total % 60;
  return h > 0 ? t('reports.dur.hm', { h, m: String(m).padStart(2, '0') }) : t('reports.dur.m', { m });
}

// Отклонение от плана со знаком: «+12 мин», «−5 мин», «0 мин». Поздно — плюс, раньше плана — минус.
export function formatDeviation(minutes, t) {
  if (minutes === null || minutes === undefined) return '—';
  const n = Math.round(Number(minutes));
  if (n === 0) return t('reports.dur.m', { m: 0 });
  return `${n > 0 ? '+' : '−'}${formatDuration(n, t)}`;
}

// Возраст позиции словами: «45 с назад», «3 мин назад», «1 ч 05 мин назад». Секунды у свежих точек важны (на связи
// ли машина), у старых — нет, поэтому с часа секунды не показываются.
export function formatAge(seconds, t) {
  if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return '—';
  const s = Math.max(0, Math.round(Number(seconds)));
  if (s < 60) return t('positions.age.s', { n: s });
  const m = Math.floor(s / 60);
  if (m < 60) return t('positions.age.m', { n: m });
  return t('positions.age.h', { h: Math.floor(m / 60), m: String(m % 60).padStart(2, '0') });
}

// Свежесть позиции — код из backend (app/services/positions.py::freshness). Незнакомый показывается как «неизвестно».
export const POSITION_FRESHNESS = ['live', 'stale', 'lost'];
export function freshnessLabel(t, code) {
  return t(`positions.fresh.${POSITION_FRESHNESS.includes(code) ? code : 'unknown'}`);
}
// Только http(s)-ссылки: адрес приходит с сервера и подставляется в href — `javascript:` и прочее исключаются.
export function safeMapUrl(url) {
  return typeof url === 'string' && /^https?:\/\//i.test(url) ? url : null;
}

// Коды итога по остановке и нарушений РТО — те, что присылает backend (app/services/reports.py). Незнакомый код
// (сервер новее интерфейса) показывается как «неизвестно», а не как голый ключ словаря.
export const REPORT_VERDICTS = ['in_window', 'before_window', 'after_window', 'failed', 'skipped', 'overdue', 'pending', 'not_done', 'other'];
export const RTO_FINDING_TYPES = ['short_break', 'short_rest'];
export const RTO_VIOLATION_TYPES = ['continuous_driving', 'daily_driving'];

export function verdictLabel(t, verdict) {
  return t(`reports.verdict.${REPORT_VERDICTS.includes(verdict) ? verdict : 'unknown'}`);
}

// Чем окрасить итог: тёмным (проблема, сроки нарушены), жёлтым (внимание, ещё не проблема), зелёным (хорошо), серым.
export function verdictTone(verdict) {
  if (verdict === 'in_window') return 'good';
  if (verdict === 'after_window' || verdict === 'failed' || verdict === 'overdue' || verdict === 'not_done') return 'bad';
  if (verdict === 'before_window' || verdict === 'skipped') return 'warn';
  return 'neutral';
}

export function formatWeight(kg, t) {
  if (kg == null) return '—';
  const unit = kg >= 1000 ? t('unit.tonne') : t('unit.kg');
  const value = kg >= 1000 ? (kg / 1000).toFixed(1) : kg;
  return `${value} ${unit}`;
}

/**
 * Backend (см. app/routers/optimization.py::PlannedStop) отдаёт для каждой
 * точки маршрута только stop_type, order_id и planned_arrival — без
 * координат и человекочитаемого названия. Собираем название сами:
 * для pickup/delivery — из адреса связанного заказа (сам адрес — это
 * реальные данные пользователя, они НЕ переводятся, см. комментарий в
 * начале src/i18n/translations.js), для depot/refuel — общая подпись на
 * выбранном языке интерфейса.
 */
export function resolveStopLabel(stop, ordersById, t) {
  if (stop._label) return stop._label; // демо-данные уже несут готовую (переведённую) подпись
  if (stop.stop_type === 'depot') return t('stop.depot');
  if (stop.stop_type === 'refuel') return t('stop.refuelLabel');
  const order = ordersById[stop.order_id];
  if (!order) return stop.stop_type;
  return stop.stop_type === 'pickup' ? order.pickup_address : order.delivery_address;
}

export function resolveStopSub(stop, ordersById, t) {
  if (stop._sub) return stop._sub;
  if (stop.stop_type === 'refuel') return t('stop.refuelSub');
  if (stop.stop_type === 'depot') return '';
  const order = ordersById[stop.order_id];
  if (!order) return '';
  return stop.stop_type === 'pickup' ? t('stop.pickupSub') : t('stop.deliverySub');
}

// ---- Даты для форм заказа ----------------------------------------------
//
// <input type="datetime-local"> отдаёт «наивную» строку без часового пояса
// ("2026-09-18T08:00"). Если отправить её в backend как есть, Postgres
// запишет её как UTC — и диспетчер в Ташкенте (UTC+5), введя 08:00, получил
// бы окно на 13:00 по своим часам (а formatTime показывает время в поясе
// браузера). Поэтому при отправке переводим введённое локальное время в
// UTC-ISO, а при редактировании — обратно из UTC-ISO в локальное время
// для поля ввода. Туда-обратно значение остаётся тем же.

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

/**
 * Оставляет в `next` только те ключи, значения которых отличаются от
 * `initial` — для PATCH: не шлём (и, главное, не перегеокодируем адреса)
 * то, что диспетчер не менял.
 */
export function diffPayload(initial, next) {
  const out = {};
  Object.keys(next).forEach((key) => {
    if (JSON.stringify(initial[key] ?? null) !== JSON.stringify(next[key] ?? null)) {
      out[key] = next[key];
    }
  });
  return out;
}

/**
 * Склеивает свежий результат планирования с уже показанными маршрутами.
 * Построенные раньше маршруты остаются «запланированными» на backend, пока
 * их не отменят, — если бы новый план просто заменял показанный, они
 * исчезали бы с экрана до перезагрузки страницы. Новые маршруты идут
 * первыми; предупреждения привязаны к route_id, поэтому склеиваются
 * списками; `dropped_order_ids` — только из свежего плана (это отказы
 * именно этого построения).
 */
export function mergePlanResults(prev, result) {
  if (!prev?.routes?.length) return result;
  const fresh = new Set(result.routes.map((r) => r.route_id));
  const older = (list) => (list || []).filter((w) => !fresh.has(w.route_id));
  const joined = (key) => [...(result[key] || []), ...older(prev[key])];
  return {
    ...result,
    routes: [...result.routes, ...older(prev.routes)],
    rto_warnings: joined('rto_warnings'),
    fuel_stops_inserted: joined('fuel_stops_inserted'),
    packing_warnings: joined('packing_warnings'),
    weather_warnings: joined('weather_warnings'),
  };
}
