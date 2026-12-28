// Чистые функции приложения водителя — вынесены из компонентов, чтобы их
// можно было реально прогнать в Node без браузера (scripts/ssr-check.mjs).

// Алфавит кода доступа — Crockford base32 (без I, L, O, U), 10 символов. Правила нормализации
// ДОЛЖНЫ совпадать с backend (app/services/auth.py::normalize_access_code): браузерный тест
// прогоняет одни и те же строки через оба и сверяет решения.
const CODE_ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
const CODE_LENGTH = 10;

// То, что ввёл человек → канонические 10 символов, либо null, если это не может быть кодом.
// Прощает регистр, пробелы, дефисы и путаницу O/0 и I/L/1 — код вводят с бумажки на телефоне.
export function normalizeAccessCode(raw) {
  if (typeof raw !== 'string') return null;
  const cleaned = raw.replace(/[\s-]/g, '').toUpperCase().replace(/[IL]/g, '1').replace(/O/g, '0');
  if (cleaned.length !== CODE_LENGTH) return null;
  for (const ch of cleaned) if (!CODE_ALPHABET.includes(ch)) return null;
  return cleaned;
}

export function isPlausibleAccessCode(raw) {
  return normalizeAccessCode(raw) !== null;
}

// Диспетчер может отправить водителю ссылку https://…/?code=<код> — тогда вводить ничего не нужно.
// Ссылка с секретом внутри — это «магическая ссылка»: после использования приложение стирает код из
// адресной строки (stripAccessCodeFromUrl), но в истории мессенджера, где её отправили, он останется.
export function readAccessCodeFromUrl(search) {
  try {
    return normalizeAccessCode(new URLSearchParams(search).get('code') || '');
  } catch (e) {
    return null;
  }
}

export function stripAccessCodeFromUrl() {
  try {
    const url = new URL(window.location.href);
    if (!url.searchParams.has('code')) return;
    url.searchParams.delete('code');
    window.history.replaceState(null, '', url.pathname + url.search + url.hash);
  } catch (e) {
    /* не критично */
  }
}

export function formatTime(iso, locale = 'ru-RU') {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit', hour12: false });
}

export function formatDateTime(iso, locale = 'ru-RU') {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString(locale, {
    day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  });
}

// «2 ч 10 мин» / «2 soat 10 daq» / «2 h 10 min» — единицы из словаря (t).
export function formatDuration(totalMin, t) {
  const m = Math.max(0, Math.round(totalMin || 0));
  const h = Math.floor(m / 60);
  const rest = m % 60;
  if (h === 0) return `${rest} ${t('unit.min')}`;
  if (rest === 0) return `${h} ${t('unit.h')}`;
  return `${h} ${t('unit.h')} ${rest} ${t('unit.min')}`;
}

// Оба навигатора принимают просто координаты точки назначения. Это
// обычные https-ссылки: на телефоне откроются в приложении карт, если оно
// установлено, иначе — в браузере. Ничего не нужно подключать.
export function mapLinks(lat, lon) {
  return {
    google: `https://www.google.com/maps/dir/?api=1&destination=${lat},${lon}`,
    yandex: `https://yandex.com/maps/?rtext=~${lat},${lon}&rtt=auto`,
  };
}

// Подпись типа остановки. У маршрута первая и последняя точки — 'depot'
// (старт и финиш), и водителю нужно видеть «Старт»/«Финиш», а не «депо».
export function stopKind(stop, stops) {
  if (stop.stop_type !== 'depot') return stop.stop_type;
  const seqs = stops.map((s) => s.sequence_no);
  return stop.sequence_no === Math.min(...seqs) ? 'depot_start' : 'depot_end';
}

export function progressOf(route) {
  const markable = route.stops.filter((s) => s.markable);
  return { done: markable.filter((s) => s.done).length, total: markable.length };
}

// Что показывать как «следующую остановку»: у ещё не начатого рейса —
// первую отмечаемую, у начатого — ту, что назвал backend.
export function nextStopOf(route) {
  if (route.next_sequence_no == null) return null;
  return route.stops.find((s) => s.sequence_no === route.next_sequence_no) || null;
}

// Живой счётчик РТО: backend отдаёт значения на момент запроса, а пока
// водитель едет, они растут. Между опросами (раз в 30 с) приложение
// доплюсовывает прошедшее время само — иначе шкала стояла бы на месте.
// Источник истины всё равно backend: каждый опрос перезаписывает счёт.
export function liveRto(rto, fetchedAtMs, nowMs) {
  if (!rto) return null;
  const extra = rto.is_currently_driving ? Math.max(0, (nowMs - fetchedAtMs) / 60000) : 0;
  const continuous = rto.continuous_driving_min + extra;
  const daily = rto.daily_driving_min + extra;
  const contLimit = rto.continuous_driving_limit_min;
  const dayLimit = rto.daily_driving_limit_min;
  const pct = (v, limit) => (limit > 0 ? Math.min(100, Math.round((v / limit) * 100)) : 0);

  let state = 'idle';
  if (rto.is_currently_driving) state = 'driving';
  else if (rto.last_event_type === 'break_start') state = 'break';
  else if (rto.last_event_type === 'rest_start') state = 'rest';

  return {
    state,
    continuousMin: continuous,
    dailyMin: daily,
    continuousLimit: contLimit,
    dailyLimit: dayLimit,
    continuousPct: pct(continuous, contLimit),
    dailyPct: pct(daily, dayLimit),
    // Порог пересчитан по живому счёту, а не по флагу backend: между
    // опросами водитель мог переехать границу.
    needsBreak: state === 'driving' && continuous >= contLimit,
    dailyExceeded: daily >= dayLimit,
  };
}

// Цвет шкалы: спокойно → внимание (с 80%) → превышено (100%).
export function meterTone(pct) {
  if (pct >= 100) return 'over';
  if (pct >= 80) return 'warn';
  return 'ok';
}

// Какие кнопки РТО показывать. Только в начатом рейсе: до выезда счётчик
// запускает сама кнопка «Выехать».
export function rtoControlsFor(state, routeStatus) {
  if (routeStatus !== 'active') return [];
  if (state === 'driving') return ['drive_pause', 'break_start', 'rest_start'];
  if (state === 'break') return ['break_end'];
  if (state === 'rest') return ['rest_end'];
  return ['drive_start'];
}

// Причины «не получилось» — коды, как их ждёт backend (app/services/stops.py::
// FAIL_REASONS_BY_STOP). Свой набор у забора и у доставки. Если списки разойдутся,
// backend ответит 422 invalid_reason — поэтому браузерный тест сверяет эти списки
// с настоящими backend-ными, а не только друг с другом.
export const FAIL_REASONS_BY_STOP = {
  pickup: ['cargo_not_ready', 'client_unavailable', 'address_not_found', 'other'],
  delivery: ['client_unavailable', 'client_refused', 'address_not_found', 'cargo_damaged', 'other'],
};

// Служебная причина автоматически пропущенной доставки (груз не забрали). Приложение
// её не отправляет — только показывает у остановки.
export const SKIPPED_DELIVERY_REASON = 'pickup_failed';

// Подпись причины. Код, которого приложение не знает (backend мог получить новую
// причину раньше, чем обновился телефон), показываем как «другая причина», а не как
// голый ключ словаря.
export function failReasonLabel(t, code) {
  const known = Object.values(FAIL_REASONS_BY_STOP).some((list) => list.includes(code));
  return t(`fail.reason.${known ? code : 'other'}`);
}

export function canFailStop(stop) {
  return Boolean(stop) && Object.prototype.hasOwnProperty.call(FAIL_REASONS_BY_STOP, stop.stop_type);
}

// Сколько заказов не доставлено/не забрано: у каждого заказа неудачей считается ровно одна
// остановка (забор ИЛИ доставка); автоматически пропущенная доставка — не вторая неудача.
export function failedCount(route) {
  return route.stops.filter((s) => s.failed && s.failure_reason !== SKIPPED_DELIVERY_REASON).length;
}

// Код ошибки backend → ключ словаря. Неизвестный код → null, и тогда
// показывается запасной текст/общая ошибка.
const KNOWN_ERROR_CODES = new Set([
  'driver_not_found', 'route_not_found', 'not_your_route', 'route_not_started',
  'route_closed', 'out_of_order', 'stop_not_found', 'stop_not_markable',
  'stop_not_failable', 'stop_failed', 'stop_already_done', 'invalid_reason',
  'invalid_code',
]);

// Эти коды — «вас не пускают» (а не «что-то сломалось»): токен истёк/недействителен либо нет прав.
const SESSION_ERROR_CODES = new Set(['token_expired', 'token_invalid', 'not_authenticated']);
const FORBIDDEN_CODES = new Set(['forbidden_driver', 'forbidden']);

export function describeError(err, t) {
  if (!err) return '';
  if (err.network) return t('error.network');
  if (err.code === 'too_many_attempts') {
    // Секунды → минуты ВВЕРХ: «повторите через 0 минут» человека бы запутало.
    const seconds = err.extra && err.extra.retry_after_s;
    return t('error.too_many_attempts', { n: Math.max(1, Math.ceil((seconds || 60) / 60)) });
  }
  if (SESSION_ERROR_CODES.has(err.code)) return t('error.session_expired');
  if (FORBIDDEN_CODES.has(err.code)) return t('error.forbidden');
  if (err.code && KNOWN_ERROR_CODES.has(err.code)) {
    return t(`error.${err.code}`, { n: err.extra && err.extra.expected_sequence_no });
  }
  return t('error.generic');
}

// Подпись остановки для сообщений об очереди: адрес, если рейс его знает, иначе номер.
export function stopLabel(route, sequenceNo) {
  const stop = route && route.stops ? route.stops.find((s) => s.sequence_no === sequenceNo) : null;
  return stop && stop.address ? `«${stop.address}»` : `№${sequenceNo}`;
}

// Что водитель делал — одной фразой для сообщения «не принято сервером». `label` — подпись остановки,
// снятая В МОМЕНТ отказа (stopLabel): потом рейса может уже не быть, а язык интерфейса водитель мог
// сменить — поэтому хранится подпись остановки, а готовая фраза собирается при показе.
export function describeQueueItem(item, label, t) {
  if (item.type === 'rto_event') return t('sync.what.rto_event', { event: t(`rto.btn.${item.eventType}`) });
  return t(`sync.what.${item.type}`, { label });
}

// Нажатие «не получилось» на заборе: доставка того же заказа пропустится сама (везти нечего) — то же
// правило, что у сервера (stops.py::linked_delivery_to_skip). Нужно, чтобы показать водителю верное
// сообщение СРАЗУ, не дожидаясь ответа сервера: без связи ответа может не быть часами.
export function willSkipDelivery(route, stop) {
  if (!route || !stop || stop.stop_type !== 'pickup' || !stop.order_id) return false;
  return route.stops.some((s) => s.stop_type === 'delivery' && s.order_id === stop.order_id && !s.done);
}
