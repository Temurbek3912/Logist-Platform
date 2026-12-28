// Проверка приложения водителя без браузера: чистые функции (utils.js),
// словарь (3 языка) и компоненты через react-dom/server на подставных данных.
//
// SSR не умеет кликать и не делает fetch — поэтому здесь проверяется
// ВНЕШНИЙ ВИД в заданном состоянии и логика; реальный сценарий (вход →
// выехать → отметить остановки → завершить, с живым счётчиком, ошибками
// и «Срочной АЗС») проверяет scripts/e2e-driver.py в настоящем Chromium.
// App.jsx здесь не рендерится: он импортирует api.js, а тот читает
// import.meta.env (есть только в Vite/esbuild-сборке, не в Node).
//
// Запуск: npx tsx scripts/ssr-check.mjs
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import TopBar from '../src/components/TopBar.jsx';
import DriverGate from '../src/components/DriverGate.jsx';
import RtoCard from '../src/components/RtoCard.jsx';
import RtoAlert from '../src/components/RtoAlert.jsx';
import FailSheet from '../src/components/FailSheet.jsx';
import NextStopCard from '../src/components/NextStopCard.jsx';
import StopList from '../src/components/StopList.jsx';
import RefuelButton from '../src/components/RefuelButton.jsx';
import SyncBar from '../src/components/SyncBar.jsx';
import SignOutConfirm from '../src/components/SignOutConfirm.jsx';
import PositionStatus from '../src/components/PositionStatus.jsx';
import { LanguageContext, createLanguageValue } from '../src/i18n/LanguageContext.jsx';
import { STRINGS, LANGS } from '../src/i18n/translations.js';
import {
  FAIL_REASONS_BY_STOP, SKIPPED_DELIVERY_REASON, canFailStop, describeError, describeQueueItem, failReasonLabel, failedCount,
  formatDuration, isPlausibleAccessCode, liveRto, mapLinks, meterTone, nextStopOf, normalizeAccessCode,
  progressOf, readAccessCodeFromUrl, rtoControlsFor, stopKind, stopLabel, willSkipDelivery,
} from '../src/utils.js';

let passed = 0;
let failed = 0;

function check(name, cond, extra = '') {
  if (cond) {
    passed += 1;
    console.log(`OK   ${name}`);
  } else {
    failed += 1;
    console.log(`FAIL ${name} ${extra}`);
  }
}

const h = React.createElement;
const render = (lang, el) => renderToStaticMarkup(h(LanguageContext.Provider, { value: createLanguageValue(lang) }, el));

// ------------------------------------------------------------ подставные данные
const DRIVER = '3f2b8c1e-7a4d-4e9b-9c55-0a1b2c3d4e5f';

function stop(seq, type, extra = {}) {
  return {
    sequence_no: seq, stop_type: type, order_id: null, address: null, lat: 41.3, lon: 69.2,
    planned_arrival: '2026-10-03T09:30:00Z', window_start: null, window_end: null,
    client_name: null, client_phone: null, weight_kg: null, volume_m3: null, is_fragile: null,
    station_name: null, markable: type !== 'depot', done: false, actual_departure: null, ...extra,
  };
}

const PICKUP = stop(1, 'pickup', {
  address: 'ул. Навои, 1', client_name: 'Иванов И.', client_phone: '+998901234567',
  weight_kg: 120.4, volume_m3: 1.46, is_fragile: true,
  window_start: '2026-10-03T08:00:00Z', window_end: '2026-10-03T12:00:00Z',
});
const DELIVERY = stop(2, 'delivery', { address: 'пр. Амира Темура, 9', weight_kg: 120.4, volume_m3: 1.46, is_fragile: false });
const ROUTE = {
  route_id: 'r1', status: 'active', vehicle_id: 'v1', plate_number: '01 A 123 BC',
  total_distance_km: 183.4, total_duration_min: 245,
  stops: [stop(0, 'depot'), { ...PICKUP, done: true, actual_departure: '2026-10-03T09:40:00Z' }, DELIVERY, stop(3, 'depot')],
  next_sequence_no: 2, all_done: false, last_passed_sequence_no: 1,
};

const RTO_RAW = {
  driver_id: DRIVER, is_currently_driving: true, continuous_driving_min: 120, daily_driving_min: 300,
  continuous_driving_limit_min: 270, daily_driving_limit_min: 540, needs_break_now: false, last_event_type: 'drive_start',
};

// ------------------------------------------------------------ utils
// --- код доступа (правила ДОЛЖНЫ совпадать с backend: app/services/auth.py::normalize_access_code;
// сверку на одних и тех же строках делает e2e-driver.py)
check('normalizeAccessCode прощает регистр, пробелы и дефисы',
  ['ABCDE-FGHJK', 'abcde-fghjk', ' abcde fghjk ', 'ABCDEFGHJK', 'A-B-C-D-E-F-G-H-J-K'].every((v) => normalizeAccessCode(v) === 'ABCDEFGHJK'));
check('normalizeAccessCode прощает путаницу O/0 и I/L/1', normalizeAccessCode('OIl0O1lI0O') === '0110011100');
check('normalizeAccessCode отвергает то, что не может быть кодом',
  ['', 'ABCDE-FGHJ', 'ABCDE-FGHJKM', 'ABCDE-FGHJU', 'ABCDE-FGHJK!', 'ПРИВЕТ-ПРИВЕ', null, undefined, 5, {}].every((v) => normalizeAccessCode(v) === null));
check('isPlausibleAccessCode — то же решение, булевым', isPlausibleAccessCode('abcde fghjk') && !isPlausibleAccessCode('abc'));
check('readAccessCodeFromUrl берёт ?code= и нормализует', readAccessCodeFromUrl('?code=abcde-fghjk') === 'ABCDEFGHJK'
  && readAccessCodeFromUrl('?x=1&code=ABCDEFGHJK') === 'ABCDEFGHJK');
check('readAccessCodeFromUrl игнорирует мусор и прежнюю ссылку ?driver=<uuid>',
  readAccessCodeFromUrl('?code=hello') === null && readAccessCodeFromUrl('') === null && readAccessCodeFromUrl(`?driver=${DRIVER}`) === null);

const tRu = createLanguageValue('ru').t;
const tEn = createLanguageValue('en').t;
check('formatDuration: часы и минуты', formatDuration(130, tRu) === '2 ч 10 мин' && formatDuration(130, tEn) === '2 h 10 min');
check('formatDuration: только минуты / только часы', formatDuration(45, tRu) === '45 мин' && formatDuration(120, tRu) === '2 ч');
check('formatDuration: отрицательное → 0', formatDuration(-5, tRu) === '0 мин');

const links = mapLinks(41.3, 69.2);
check('mapLinks содержат координаты', links.google.includes('41.3,69.2') && links.yandex.includes('41.3,69.2'));

check('stopKind: старт и финиш по положению', stopKind(ROUTE.stops[0], ROUTE.stops) === 'depot_start' && stopKind(ROUTE.stops[3], ROUTE.stops) === 'depot_end');
check('stopKind: pickup остаётся pickup', stopKind(PICKUP, ROUTE.stops) === 'pickup');
check('progressOf считает только отмечаемые', JSON.stringify(progressOf(ROUTE)) === '{"done":1,"total":2}');
check('nextStopOf берёт остановку из backend', nextStopOf(ROUTE).sequence_no === 2);
check('nextStopOf: всё пройдено → null', nextStopOf({ ...ROUTE, next_sequence_no: null }) === null);

const T0 = 1_000_000_000_000;
const live0 = liveRto(RTO_RAW, T0, T0);
check('liveRto: без прошедшего времени = данные backend', live0.continuousMin === 120 && live0.dailyMin === 300 && live0.state === 'driving');
const live10 = liveRto(RTO_RAW, T0, T0 + 10 * 60000);
check('liveRto: едет → счёт растёт на прошедшее время', live10.continuousMin === 130 && live10.dailyMin === 310);
const standing = liveRto({ ...RTO_RAW, is_currently_driving: false, last_event_type: 'drive_pause' }, T0, T0 + 10 * 60000);
check('liveRto: стоит → счёт НЕ растёт', standing.continuousMin === 120 && standing.state === 'idle');
check('liveRto: состояния перерыв/отдых', liveRto({ ...RTO_RAW, is_currently_driving: false, last_event_type: 'break_start' }, T0, T0).state === 'break'
  && liveRto({ ...RTO_RAW, is_currently_driving: false, last_event_type: 'rest_start' }, T0, T0).state === 'rest');
check('liveRto: перерыв нужен, когда живой счёт пересёк лимит (backend ещё говорил «нет»)',
  !liveRto(RTO_RAW, T0, T0 + 100 * 60000).needsBreak && liveRto(RTO_RAW, T0, T0 + 160 * 60000).needsBreak);
check('liveRto: проценты не выше 100', liveRto(RTO_RAW, T0, T0 + 9999 * 60000).continuousPct === 100);
check('liveRto: null → null', liveRto(null, T0, T0) === null);
check('meterTone пороги', meterTone(0) === 'ok' && meterTone(79) === 'ok' && meterTone(80) === 'warn' && meterTone(100) === 'over');

check('rtoControlsFor: до выезда кнопок нет', rtoControlsFor('idle', 'planned').length === 0);
check('rtoControlsFor: едет → пауза/перерыв/отдых', rtoControlsFor('driving', 'active').join() === 'drive_pause,break_start,rest_start');
check('rtoControlsFor: на перерыве → только «закончить»', rtoControlsFor('break', 'active').join() === 'break_end');
check('rtoControlsFor: на отдыхе → только «закончить»', rtoControlsFor('rest', 'active').join() === 'rest_end');
check('rtoControlsFor: стоит → продолжить', rtoControlsFor('idle', 'active').join() === 'drive_start');

check('describeError: сеть', describeError({ network: true }, tRu).includes('Нет связи'));
check('describeError: известный код', describeError({ code: 'out_of_order', extra: { expected_sequence_no: 4 } }, tRu).includes('№4'));
check('describeError: неверный код / сессия / права',
  describeError({ code: 'invalid_code' }, tRu).includes('Неверный код доступа')
  && describeError({ code: 'token_expired' }, tRu).includes('Сессия истекла')
  && describeError({ code: 'token_invalid' }, tRu) === describeError({ code: 'not_authenticated' }, tRu)
  && describeError({ code: 'forbidden_driver' }, tRu).includes('Нет доступа'));
check('describeError: блокировка — минуты считаются ВВЕРХ и не бывает «0 мин»',
  describeError({ code: 'too_many_attempts', extra: { retry_after_s: 100 } }, tRu).includes('2 мин')
  && describeError({ code: 'too_many_attempts', extra: { retry_after_s: 31 } }, tRu).includes('1 мин')
  && describeError({ code: 'too_many_attempts', extra: { retry_after_s: 900 } }, tEn).includes('15 min')
  && describeError({ code: 'too_many_attempts' }, tRu).includes('1 мин'));
check('describeError: неизвестный код → общая ошибка', describeError({ code: 'weird' }, tRu) === tRu('error.generic'));

// --- «не получилось»
check('причины: у забора и у доставки свой набор, «другая» есть везде',
  FAIL_REASONS_BY_STOP.pickup.includes('cargo_not_ready') && !FAIL_REASONS_BY_STOP.delivery.includes('cargo_not_ready')
  && FAIL_REASONS_BY_STOP.delivery.includes('client_refused') && !FAIL_REASONS_BY_STOP.pickup.includes('client_refused')
  && FAIL_REASONS_BY_STOP.pickup.includes('other') && FAIL_REASONS_BY_STOP.delivery.includes('other'));
check('служебная причина пропуска нельзя выбрать вручную',
  ![...FAIL_REASONS_BY_STOP.pickup, ...FAIL_REASONS_BY_STOP.delivery].includes(SKIPPED_DELIVERY_REASON));
check('canFailStop: только забор и доставка',
  canFailStop(PICKUP) && canFailStop(DELIVERY) && !canFailStop(stop(0, 'depot')) && !canFailStop(stop(2, 'refuel')) && !canFailStop(null));
check('failReasonLabel: известная причина — её перевод', failReasonLabel(tRu, 'client_unavailable') === 'Клиента нет на месте');
check('failReasonLabel: НЕИЗВЕСТНЫЙ код → «Другая причина», а не голый ключ словаря',
  failReasonLabel(tRu, 'причина-из-будущего') === 'Другая причина' && !failReasonLabel(tRu, 'xyz').includes('fail.reason'));
const ROUTE_FAILED = {
  ...ROUTE,
  stops: [stop(0, 'depot'),
    { ...PICKUP, done: true, failed: true, failure_reason: 'cargo_not_ready', actual_departure: '2026-10-03T09:40:00Z' },
    { ...DELIVERY, done: true, failed: true, failure_reason: SKIPPED_DELIVERY_REASON, actual_departure: '2026-10-03T09:40:00Z' },
    stop(3, 'depot')],
  next_sequence_no: null, all_done: true,
};
check('failedCount: автопропуск доставки — не вторая неудача того же заказа', failedCount(ROUTE_FAILED) === 1);
check('failedCount: ничего не провалено → 0', failedCount(ROUTE) === 0);
check('describeError: новые коды ошибок переводятся',
  describeError({ code: 'stop_failed' }, tRu).includes('неудачная') && describeError({ code: 'invalid_reason' }, tRu).includes('причина')
  && describeError({ code: 'stop_already_done' }, tEn).includes('already marked as done'));

// ------------------------------------------------------------ словарь
const keysOf = (l) => Object.keys(STRINGS[l]).sort();
for (const lang of LANGS) {
  const missing = keysOf('ru').filter((k) => !(k in STRINGS[lang]));
  const extra = keysOf(lang).filter((k) => !(k in STRINGS.ru));
  check(`словарь ${lang}: ключи совпадают с ru`, missing.length === 0 && extra.length === 0, `нет: ${missing} лишние: ${extra}`);
  check(`словарь ${lang}: нет пустых строк`, Object.values(STRINGS[lang]).every((v) => typeof v === 'string' && v.trim() !== ''));
}
const placeholders = (s) => (s.match(/\{(\w+)\}/g) || []).sort().join();
const badPh = Object.keys(STRINGS.ru).filter((k) => LANGS.some((l) => placeholders(STRINGS[l][k] || '') !== placeholders(STRINGS.ru[k])));
check('словарь: {параметры} одинаковы во всех языках', badPh.length === 0, badPh.join(', '));

// Каждый ключ, на который ссылается код, существует (опечатка в ключе иначе показалась бы как «голый» ключ).
const usedKeys = [
  ...['pickup', 'delivery', 'refuel', 'rest', 'depot_start', 'depot_end'].map((k) => `stopType.${k}`),
  ...['pickup', 'delivery', 'refuel', 'rest'].map((k) => `action.done.${k}`),
  ...['drive_start', 'drive_pause', 'break_start', 'rest_start', 'break_end', 'rest_end'].map((k) => `rto.btn.${k}`),
  ...['driving', 'break', 'rest', 'idle'].map((k) => `rto.state.${k}`),
  ...['planned', 'active'].map((k) => `trip.status.${k}`),
  ...['driver_not_found', 'route_not_found', 'not_your_route', 'route_not_started', 'route_closed', 'out_of_order', 'stop_not_found', 'stop_not_markable',
    'stop_not_failable', 'stop_failed', 'stop_already_done', 'invalid_reason'].map((k) => `error.${k}`),
  ...[...new Set([...FAIL_REASONS_BY_STOP.pickup, ...FAIL_REASONS_BY_STOP.delivery])].map((k) => `fail.reason.${k}`),
  ...['pickup', 'delivery'].flatMap((k) => [`action.fail.${k}`, `fail.title.${k}`]),
  'notice.pickupFailed', 'notice.pickupFailedSkipped', 'notice.deliveryFailed', 'fail.skipped', 'fail.noteLabel', 'action.completeHintFailed',
  'error.invalid_code', 'error.too_many_attempts', 'error.session_expired', 'error.forbidden',
  // офлайн-очередь
  'sync.pending', 'sync.sendNow', 'sync.notPersistent', 'sync.full', 'sync.rejected', 'sync.what.stop_done',
  'sync.what.stop_fail', 'sync.what.rto_event', 'sync.blocked.complete', 'sync.blocked.refuel', 'sync.signOut.title',
  'sync.signOut.text', 'sync.signOut.stay', 'sync.signOut.leave', 'common.close',
  // передача позиции диспетчеру
  'position.waiting', 'position.ok', 'position.error', 'position.unavailable', 'position.denied', 'position.unsupported',
];
check('все используемые ключи есть в словаре', usedKeys.every((k) => k in STRINGS.ru), usedKeys.filter((k) => !(k in STRINGS.ru)).join(', '));

// ------------------------------------------------------------ компоненты
// React экранирует спецсимволы в HTML (в узбекском апостроф — `'` → `&#x27;`),
// поэтому ищем текст в том виде, в каком он реально попадает в разметку.
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#x27;');
const has = (html, ...parts) => parts.every((p) => html.includes(esc(p)) || html.includes(p));

for (const lang of LANGS) {
  const t = createLanguageValue(lang).t;

  const top = render(lang, h(TopBar, { onSignOut: () => {} }));
  check(`TopBar [${lang}]: заголовок и «выйти»`, has(top, t('app.title'), t('topbar.signOut')));

  const gate = render(lang, h(DriverGate, { onSubmit: () => {}, error: null, checking: false }));
  check(`DriverGate [${lang}]`, has(gate, t('gate.title'), t('gate.label'), t('gate.button')));
  check(`DriverGate [${lang}]: поле кода — моноширинное, заглавные, без автоисправления, с образцом формата`,
    has(gate, 'code-input', 'autoCapitalize="characters"', 'autoCorrect="off"', 'autoComplete="off"', 'placeholder="XXXXX-XXXXX"'));
  check(`DriverGate [${lang}]: без попытки нет ни ошибки формата, ни ошибки сервера`, !gate.includes('message error') && !gate.includes('role="alert"'));
  check(`DriverGate [${lang}]: подсказка про формат кода содержит образец`, STRINGS[lang]['gate.invalid'].includes('K7QM4-TXD9P'));
  const gateBusy = render(lang, h(DriverGate, { onSubmit: () => {}, error: 'ERR-TEXT', checking: true }));
  check(`DriverGate [${lang}]: ошибка и «проверяем»`, has(gateBusy, 'ERR-TEXT', t('gate.checking'), 'disabled'));

  const live = liveRto(RTO_RAW, T0, T0);
  const rtoDriving = render(lang, h(RtoCard, { rto: live, routeStatus: 'active', busy: false, onEvent: () => {} }));
  check(`RtoCard [${lang}]: едет → три кнопки`, has(rtoDriving, t('rto.state.driving'), t('rto.btn.drive_pause'), t('rto.btn.break_start'), t('rto.btn.rest_start')));
  check(`RtoCard [${lang}]: две шкалы с процентами`, (rtoDriving.match(/role="progressbar"/g) || []).length === 2 && has(rtoDriving, 'aria-valuenow="44"', 'aria-valuenow="56"'));
  const rtoPlanned = render(lang, h(RtoCard, { rto: live, routeStatus: 'planned', busy: false, onEvent: () => {} }));
  check(`RtoCard [${lang}]: до выезда кнопок РТО нет`, !rtoPlanned.includes('rto-controls'));
  const rtoOver = render(lang, h(RtoCard, { rto: liveRto(RTO_RAW, T0, T0 + 200 * 60000), routeStatus: 'active', busy: false, onEvent: () => {} }));
  check(`RtoCard [${lang}]: пора на перерыв → шкала красная, а само предупреждение вынесено из карточки`,
    has(rtoOver, 'tone-over') && !rtoOver.includes(esc(t('rto.needBreak'))));
  const alertBreak = render(lang, h(RtoAlert, { rto: liveRto({ ...RTO_RAW, continuous_driving_min: 200 }, T0, T0 + 100 * 60000) }));
  check(`RtoAlert [${lang}]: лимит без перерыва → предупреждение (role=alert)`, has(alertBreak, t('rto.needBreak'), 'role="alert"'));
  const alertDaily = render(lang, h(RtoAlert, { rto: liveRto(RTO_RAW, T0, T0 + 300 * 60000) }));
  check(`RtoAlert [${lang}]: суточный лимит важнее — показывается он один`, has(alertDaily, t('rto.dailyExceeded')) && !alertDaily.includes(esc(t('rto.needBreak'))));
  check(`RtoAlert [${lang}]: всё в норме → пусто`, render(lang, h(RtoAlert, { rto: live })) === '');
  check(`RtoAlert [${lang}]: на перерыве предупреждать не о чем`,
    render(lang, h(RtoAlert, { rto: liveRto({ ...RTO_RAW, is_currently_driving: false, last_event_type: 'break_start', continuous_driving_min: 0 }, T0, T0) })) === '');
  check(`RtoAlert [${lang}]: нет данных → пусто`, render(lang, h(RtoAlert, { rto: null })) === '');
  const rtoBreak = render(lang, h(RtoCard, { rto: liveRto({ ...RTO_RAW, is_currently_driving: false, last_event_type: 'break_start' }, T0, T0), routeStatus: 'active', busy: false, onEvent: () => {} }));
  check(`RtoCard [${lang}]: на перерыве → «закончить перерыв»`, has(rtoBreak, t('rto.btn.break_end')) && !rtoBreak.includes(esc(t('rto.btn.rest_start'))));
  const rtoBusy = render(lang, h(RtoCard, { rto: live, routeStatus: 'active', busy: true, onEvent: () => {} }));
  check(`RtoCard [${lang}]: во время запроса кнопки отключены`, (rtoBusy.match(/disabled/g) || []).length === 3);
  check(`RtoCard [${lang}]: без данных — пусто`, render(lang, h(RtoCard, { rto: null, routeStatus: 'active', busy: false, onEvent: () => {} })) === '');

  const nextPickup = render(lang, h(NextStopCard, { stop: PICKUP, stops: ROUTE.stops, routeStatus: 'planned' }));
  check(`NextStopCard [${lang}]: забор — адрес, клиент, звонок, груз, хрупкое`,
    has(nextPickup, 'ул. Навои, 1', 'Иванов И.', 'href="tel:+998901234567"', '120', '1.5', t('next.fragile'), t('next.titlePlanned'), t('stopType.pickup')));
  check(`NextStopCard [${lang}]: две ссылки на карты`, has(nextPickup, 'google.com/maps', 'yandex.com/maps'));
  const nextDelivery = render(lang, h(NextStopCard, { stop: DELIVERY, stops: ROUTE.stops, routeStatus: 'active' }));
  check(`NextStopCard [${lang}]: доставка в пути — «следующая», не «хрупкое»`, has(nextDelivery, t('next.titleActive'), 'пр. Амира Темура, 9') && !nextDelivery.includes(esc(t('next.fragile'))));
  const nextRefuel = render(lang, h(NextStopCard, { stop: stop(2, 'refuel', { station_name: 'АЗС Орбита' }), stops: ROUTE.stops, routeStatus: 'active' }));
  check(`NextStopCard [${lang}]: заправка — название АЗС`, has(nextRefuel, 'АЗС Орбита'));
  const nextRefuelNoName = render(lang, h(NextStopCard, { stop: stop(2, 'refuel'), stops: ROUTE.stops, routeStatus: 'active' }));
  check(`NextStopCard [${lang}]: заправка без названия — «ближайшая АЗС»`, has(nextRefuelNoName, t('next.station')));
  check(`NextStopCard [${lang}]: без остановки — пусто`, render(lang, h(NextStopCard, { stop: null, stops: [], routeStatus: 'active' })) === '');

  const list = render(lang, h(StopList, { route: ROUTE }));
  check(`StopList [${lang}]: 4 остановки, одна пройдена, одна текущая`,
    (list.match(/class="stop-row/g) || []).length === 4 && (list.match(/stop-row done/g) || []).length === 1 && (list.match(/aria-current="step"/g) || []).length === 1);
  check(`StopList [${lang}]: у старта/финиша нет дублирующей подписи`,
    !list.includes('stop-label">' + esc(t('stopType.depot_start'))) && !list.includes('stop-label">' + esc(t('stopType.depot_end'))));
  check(`StopList [${lang}]: прогресс и «старт/финиш»`, has(list, t('trip.progress', { done: 1, total: 2 }), t('stopType.depot_start'), t('stopType.depot_end')));

  const listFailed = render(lang, h(StopList, { route: ROUTE_FAILED }));
  check(`StopList [${lang}]: неудачные остановки — красные, с ✕ и причиной`,
    (listFailed.match(/stop-row done failed/g) || []).length === 2 && (listFailed.match(/✕/g) || []).length === 2
    && has(listFailed, t('fail.reason.cargo_not_ready'), t('fail.skipped')));
  check(`StopList [${lang}]: у успешно пройденной ✕ нет`, !list.includes('✕') && list.includes('✓'));

  const nextFailable = render(lang, h(NextStopCard, { stop: DELIVERY, stops: ROUTE.stops, routeStatus: 'active', onFail: () => {}, busy: false }));
  check(`NextStopCard [${lang}]: у доставки в пути есть «не удалось доставить»`, has(nextFailable, t('action.fail.delivery'), 'btn-fail-link'));
  const nextFailPickup = render(lang, h(NextStopCard, { stop: PICKUP, stops: ROUTE.stops, routeStatus: 'active', onFail: () => {}, busy: false }));
  check(`NextStopCard [${lang}]: у забора — «не удалось забрать»`, has(nextFailPickup, t('action.fail.pickup')) && !nextFailPickup.includes(esc(t('action.fail.delivery'))));
  check(`NextStopCard [${lang}]: до выезда «не получилось» нет`,
    !render(lang, h(NextStopCard, { stop: PICKUP, stops: ROUTE.stops, routeStatus: 'planned', onFail: () => {}, busy: false })).includes('btn-fail-link'));
  check(`NextStopCard [${lang}]: у заправки «не получилось» нет`,
    !render(lang, h(NextStopCard, { stop: stop(2, 'refuel'), stops: ROUTE.stops, routeStatus: 'active', onFail: () => {}, busy: false })).includes('btn-fail-link'));
  const withoutHandler = render(lang, h(NextStopCard, { stop: DELIVERY, stops: ROUTE.stops, routeStatus: 'active' }));
  check(`NextStopCard [${lang}]: без обработчика кнопки нет (а с обработчиком — есть)`,
    nextFailable.includes('btn-fail-link') && !withoutHandler.includes('btn-fail-link'));
  check(`NextStopCard [${lang}]: пока идёт запрос, кнопка отключена`,
    render(lang, h(NextStopCard, { stop: DELIVERY, stops: ROUTE.stops, routeStatus: 'active', onFail: () => {}, busy: true })).includes('btn-fail-link" disabled'));

  for (const type of ['pickup', 'delivery']) {
    const sheet = render(lang, h(FailSheet, { stopType: type, busy: false, onConfirm: () => {}, onCancel: () => {} }));
    check(`FailSheet [${lang}/${type}]: диалог, заголовок, подсказка`, has(sheet, 'role="dialog"', 'aria-modal="true"', t(`fail.title.${type}`), t('fail.hint')));
    check(`FailSheet [${lang}/${type}]: ровно причины своего типа (по data-reason)`,
      JSON.stringify([...sheet.matchAll(/data-reason="([a-z_]+)"/g)].map((m) => m[1])) === JSON.stringify(FAIL_REASONS_BY_STOP[type]));
    check(`FailSheet [${lang}/${type}]: подтверждение неактивно, пока причина не выбрана`, /btn-danger"[^>]*disabled/.test(sheet));
    check(`FailSheet [${lang}/${type}]: ни одна причина не выбрана заранее`, !sheet.includes('aria-checked="true"'));
    const sheetBusy = render(lang, h(FailSheet, { stopType: type, busy: true, onConfirm: () => {}, onCancel: () => {} }));
    check(`FailSheet [${lang}/${type}]: во время запроса всё отключено`, (sheetBusy.match(/disabled/g) || []).length === FAIL_REASONS_BY_STOP[type].length + 2);
  }

  const refuel = render(lang, h(RefuelButton, { busy: false, working: null, onConfirm: () => {} }));
  check(`RefuelButton [${lang}]`, has(refuel, t('refuel.button')));
  const refuelWorking = render(lang, h(RefuelButton, { busy: true, working: 'locating', onConfirm: () => {} }));
  check(`RefuelButton [${lang}]: идёт определение позиции`, has(refuelWorking, t('refuel.locating'), 'disabled'));

  // ---- офлайн-очередь: баннер, отказы, выход, заблокированная «Срочная АЗС»

  // ---- передача позиции диспетчеру: что водитель видит и почему
  const posHtml = (state) => render(lang, h(PositionStatus, { state }));
  for (const state of ['waiting', 'ok', 'error', 'unavailable', 'denied', 'unsupported']) {
    const html = posHtml(state);
    check(`PositionStatus [${lang}/${state}]: текст из словаря, role=status, data-state`, has(html, t(`position.${state}`)) && html.includes('role="status"') && html.includes(`data-state="${state}"`));
  }
  check(`PositionStatus [${lang}]: «передаётся» окрашено как норма (ok), ожидание — нейтрально, проблемы — предупреждением`,
    posHtml('ok').includes('position-status ok') && posHtml('waiting').includes('position-status wait')
    && ['error', 'unavailable', 'denied', 'unsupported'].every((st) => posHtml(st).includes('position-status warn')));
  check(`PositionStatus [${lang}]: когда передачи нет (idle) или рейса нет (no_route) — не показывается вовсе`, posHtml('idle') === '' && posHtml('no_route') === '');
  check(`PositionStatus [${lang}]: незнакомое/пустое состояние не рисует голый ключ словаря`, posHtml('whatever') === '' && posHtml(undefined) === '' && posHtml(null) === '');
  check(`PositionStatus [${lang}]: «запрещена» говорит, что делать (разрешить в настройках), а не только констатирует`, t('position.denied').length > 60 && !t('position.denied').includes('position.'));
  check(`PositionStatus [${lang}]: «передаётся» прямо говорит, кому (диспетчеру) — слежение не бывает тихим`, /диспетчер|dispatcher|dispetcher/i.test(t('position.ok')));

  const syncOn = render(lang, h(SyncBar, { pending: 3, persistent: true, rejected: [], onSendNow: () => {}, onDismiss: () => {} }));
  check(`SyncBar [${lang}]: «Не отправлено: 3» и кнопка «Отправить сейчас»`,
    has(syncOn, t('sync.pending', { n: 3 }), t('sync.sendNow')) && syncOn.includes('role="status"'));
  const syncOff = render(lang, h(SyncBar, { pending: 0, persistent: true, rejected: [], onSendNow: () => {}, onDismiss: () => {} }));
  check(`SyncBar [${lang}]: очередь пуста → ничего не показывает`, syncOff === '');
  const syncMem = render(lang, h(SyncBar, { pending: 1, persistent: false, rejected: [], onSendNow: () => {}, onDismiss: () => {} }));
  check(`SyncBar [${lang}]: память телефона недоступна → предупреждение`, has(syncMem, t('sync.notPersistent')) && syncMem.includes('role="alert"'));
  const syncMemEmpty = render(lang, h(SyncBar, { pending: 0, persistent: false, rejected: [], onSendNow: () => {}, onDismiss: () => {} }));
  check(`SyncBar [${lang}]: предупреждение про память не пугает, пока очередь пуста`, syncMemEmpty === '');
  const syncRej = render(lang, h(SyncBar, {
    pending: 0, persistent: true, rejected: [{ id: 'a', text: 'Не принято: X' }, { id: 'b', text: 'Не принято: Y' }],
    onSendNow: () => {}, onDismiss: () => {},
  }));
  check(`SyncBar [${lang}]: отказы показаны по одному с кнопкой закрытия`,
    has(syncRej, 'Не принято: X', 'Не принято: Y') && (syncRej.match(/sync-rejected/g) || []).length === 2
    && (syncRej.match(new RegExp(`aria-label="${esc(t('common.close'))}"`, 'g')) || []).length === 2);

  const signOut = render(lang, h(SignOutConfirm, { pending: 2, onStay: () => {}, onLeave: () => {} }));
  check(`SignOutConfirm [${lang}]: вопрос, число действий, обе кнопки`,
    has(signOut, t('sync.signOut.title'), t('sync.signOut.text', { n: 2 }), t('sync.signOut.stay'), t('sync.signOut.leave'))
    && signOut.includes('role="alertdialog"'));
  check(`SignOutConfirm [${lang}]: «Остаться» — главная кнопка, «Выйти» — второстепенная`,
    /btn-primary[^>]*>[^<]*<\/button>/.test(signOut) && signOut.indexOf(esc(t('sync.signOut.stay'))) < signOut.indexOf(esc(t('sync.signOut.leave')))
    && signOut.indexOf('btn-primary') < signOut.indexOf('btn-secondary'));

  const refuelBlocked = render(lang, h(RefuelButton, { busy: false, blocked: true, working: null, onConfirm: () => {} }));
  check(`RefuelButton [${lang}]: очередь не пуста → кнопка отключена, подпись объясняет почему`,
    /btn-refuel"[^>]*disabled/.test(refuelBlocked) && has(refuelBlocked, t('sync.blocked.refuel')));
  check(`RefuelButton [${lang}]: очередь пуста → кнопка активна, подписи нет`,
    !/btn-refuel"[^>]*disabled/.test(refuel) && !refuel.includes('blocked-hint'));

  // Подписи для «не принято сервером»: язык берётся при показе, подпись остановки — снятая в момент отказа.
  const stopItem = { type: 'stop_done', sequenceNo: 1, driverId: DRIVER, routeId: 'r1' };
  const rtoItem = { type: 'rto_event', eventType: 'break_start', driverId: DRIVER, routeId: 'r1' };
  check(`describeQueueItem [${lang}]: остановка называется своей подписью`,
    describeQueueItem(stopItem, '«ул. Навои, 1»', t).includes('«ул. Навои, 1»') && !describeQueueItem(stopItem, 'X', t).includes('{'));
  check(`describeQueueItem [${lang}]: событие РТО называется как кнопка`, describeQueueItem(rtoItem, '', t).includes(t('rto.btn.break_start')));
  check(`describeQueueItem [${lang}]: отметка «не получилось» отличается от «выполнено»`,
    describeQueueItem({ ...stopItem, type: 'stop_fail' }, 'X', t) !== describeQueueItem(stopItem, 'X', t));
}

// ------------------------------------------------------------ подписи и правила очереди (без языка)
check('stopLabel: адрес остановки, если он есть', stopLabel(ROUTE, 1) === '«ул. Навои, 1»');
check('stopLabel: нет адреса (склад) → номер', stopLabel(ROUTE, 0) === '№0');
check('stopLabel: рейса уже нет → номер', stopLabel(null, 5) === '№5' && stopLabel(undefined, 5) === '№5');
check('stopLabel: такой остановки нет → номер', stopLabel(ROUTE, 99) === '№99');

const TWO = {
  ...ROUTE,
  stops: [
    stop(0, 'depot'), stop(1, 'pickup', { order_id: 'A' }), stop(2, 'pickup', { order_id: 'B' }),
    stop(3, 'delivery', { order_id: 'A' }), stop(4, 'delivery', { order_id: 'B' }), stop(5, 'depot'),
  ],
};
check('willSkipDelivery: «не получилось» на заборе, доставка того же заказа впереди → пропустится', willSkipDelivery(TWO, TWO.stops[1]) === true);
check('willSkipDelivery: доставка уже отмечена → пропускать нечего',
  willSkipDelivery({ ...TWO, stops: TWO.stops.map((x) => (x.sequence_no === 3 ? { ...x, done: true } : x)) }, TWO.stops[1]) === false);
check('willSkipDelivery: у доставки и у заправки пропуска нет',
  willSkipDelivery(TWO, TWO.stops[3]) === false && willSkipDelivery(TWO, stop(6, 'refuel')) === false);
check('willSkipDelivery: у забора без заказа или без рейса пропуска нет',
  willSkipDelivery(TWO, stop(1, 'pickup')) === false && willSkipDelivery(null, TWO.stops[1]) === false);

console.log(`\n${passed} успешно, ${failed} с ошибкой`);
process.exit(failed ? 1 : 0);
