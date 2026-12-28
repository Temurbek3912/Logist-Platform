// Прогоняет компоненты клиентского приложения через react-dom/server на
// подставных данных — по тому же образцу, что и
// frontend-dispatcher/scripts/ssr-check.mjs, но пропорционально меньше:
// здесь всего 3 компонента и 3 языка, а не десяток панелей.
//
// TrackOrder/SubmitOrder сами делают fetch (api.trackOrder/createOrder) —
// SSR этого не вызывает (fetch происходит только по клику, не при
// рендере), поэтому здесь проверяется НАЧАЛЬНОЕ состояние форм и переводы;
// реальный сценарий «отправили → увидели статус» проверяет браузерный
// scripts/e2e-client.py (Chromium, backend подменён в памяти).
//
// Запуск: npx tsx scripts/ssr-check.mjs
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import TopBar from '../src/components/TopBar.jsx';
import TrackOrder from '../src/components/TrackOrder.jsx';
import SubmitOrder, { computeVolume } from '../src/components/SubmitOrder.jsx';
import { LanguageContext, createLanguageValue } from '../src/i18n/LanguageContext.jsx';
import { STRINGS, LANGS } from '../src/i18n/translations.js';
import { localInputToIso, isoToLocalInput, defaultWindows } from '../src/utils.js';
import { submitErrorText, formatWait, FIELD_LABEL_KEYS } from '../src/errors.js';

let passed = 0;
let failed = 0;

function check(name, fn) {
  try {
    const html = fn();
    if (typeof html !== 'string' || html.length === 0) throw new Error('Пустой вывод рендера');
    console.log(`OK   ${name} (${html.length} байт HTML)`);
    passed++;
    return html;
  } catch (e) {
    console.log(`FAIL ${name}: ${e.message}`);
    failed++;
    return null;
  }
}

function checkContains(name, html, substrings) {
  if (html == null) return;
  const normalized = html.split('&#x27;').join("'").split('&quot;').join('"').split('&amp;').join('&');
  const missing = substrings.filter((s) => !normalized.includes(s));
  if (missing.length > 0) {
    console.log(`FAIL ${name}: в HTML не найдено: ${missing.map((s) => `"${s}"`).join(', ')}`);
    failed++;
  } else {
    console.log(`OK   ${name} (содержит все ожидаемые строки)`);
    passed++;
  }
}

function checkNotContains(name, html, substrings) {
  if (html == null) return;
  const normalized = html.split('&#x27;').join("'").split('&quot;').join('"').split('&amp;').join('&');
  const present = substrings.filter((s) => normalized.includes(s));
  if (present.length > 0) {
    console.log(`FAIL ${name}: в HTML не должно было быть: ${present.map((s) => `"${s}"`).join(', ')}`);
    failed++;
  } else {
    console.log(`OK   ${name} (ничего лишнего не найдено)`);
    passed++;
  }
}

function check_(name, cond, extra = '') {
  if (cond) { console.log(`OK   ${name}`); passed++; } else { console.log(`FAIL ${name} ${extra}`); failed++; }
}

function withLang(langValue, element) {
  return React.createElement(LanguageContext.Provider, { value: langValue }, element);
}

const LANG_VALUES = Object.fromEntries(LANGS.map((l) => [l, createLanguageValue(l, () => {})]));
const RU = LANG_VALUES.ru;

// ===== TopBar =====
for (const lang of LANGS) {
  const html = check(`TopBar [${lang}]`, () => renderToStaticMarkup(withLang(LANG_VALUES[lang], React.createElement(TopBar))));
  checkContains(`TopBar [${lang}] показывает заголовок и 3 языковые кнопки`, html, ['Logist', 'RU', "O'Z", 'EN']);
}
{
  const html = renderToStaticMarkup(withLang(RU, React.createElement(TopBar)));
  checkContains('TopBar: активный язык помечен aria-checked="true"', html, ['aria-checked="true"']);
}

// ===== TrackOrder (начальное состояние — fetch по клику не вызывается) =====
for (const lang of LANGS) {
  const html = check(`TrackOrder (пусто) [${lang}]`, () =>
    renderToStaticMarkup(withLang(LANG_VALUES[lang], React.createElement(TrackOrder, { onTrack: async () => ({}) }))));
  checkContains(`TrackOrder [${lang}] показывает поле кода и кнопку`, html, [
    STRINGS[lang]['track.inputLabel'], STRINGS[lang]['track.inputPlaceholder'], STRINGS[lang]['track.button'],
  ]);
  checkNotContains(`TrackOrder [${lang}] без кода не показывает результат/ошибку`, html, [
    STRINGS[lang]['track.notFound'], STRINGS[lang]['track.pickupLabel'],
  ]);
}
{
  const html = renderToStaticMarkup(withLang(RU, React.createElement(TrackOrder, { onTrack: async () => ({}) })));
  checkContains('TrackOrder: кнопка отключена, пока код пуст', html, ['disabled']);
}
{
  const html = renderToStaticMarkup(withLang(RU, React.createElement(TrackOrder, { onTrack: async () => ({}), initialCode: 'abc-123' })));
  checkContains('TrackOrder с initialCode: поле предзаполнено', html, ['value="abc-123"']);
}

// ===== SubmitOrder (начальное состояние формы) =====
for (const lang of LANGS) {
  const html = check(`SubmitOrder (пусто) [${lang}]`, () =>
    renderToStaticMarkup(withLang(LANG_VALUES[lang], React.createElement(SubmitOrder, { onSubmit: async () => ({}), onSubmitted: () => {} }))));
  checkContains(`SubmitOrder [${lang}] показывает все поля формы`, html, [
    STRINGS[lang]['submit.pickupAddress'], STRINGS[lang]['submit.deliveryAddress'],
    STRINGS[lang]['submit.weight'], STRINGS[lang]['submit.volume'],
    STRINGS[lang]['submit.length'], STRINGS[lang]['submit.width'], STRINGS[lang]['submit.height'],
    STRINGS[lang]['submit.fragile'], STRINGS[lang]['submit.stackable'], STRINGS[lang]['submit.button'],
  ]);
  checkNotContains(`SubmitOrder [${lang}] до отправки не показывает экран успеха`, html, [
    STRINGS[lang]['submit.successTitle'], STRINGS[lang]['submit.trackingCodeLabel'],
  ]);
}
{
  const html = renderToStaticMarkup(withLang(RU, React.createElement(SubmitOrder, { onSubmit: async () => ({}), onSubmitted: () => {} })));
  checkContains('SubmitOrder: обязательные поля адресов и размеров отмечены required', html, ['required']);
  const win = defaultWindows();
  checkContains('SubmitOrder: окна времени по умолчанию не пустые', html, [`value="${win.pickup_window_start.slice(0, 10)}`]);
}


// ===== Тексты ошибок отправки заявки (src/errors.js) =====
// Все коды, которые отдаёт backend (app/routers/orders.py + app/services/order_intake.py), на всех языках:
// ни «[object Object]», ни «undefined», ни неподставленных «{field}»/«{wait}», ни ключа вместо текста.
{
  const FIELDS = Object.keys(FIELD_LABEL_KEYS);
  const cases = [
    { network: true },
    { status: 429, code: 'too_many_requests', retryAfter: 600 },
    { status: 429, code: 'rate_limited', retryAfter: 1 },
    { status: 429, code: 'rate_limited', retryAfter: 43200 },
    { status: 429, code: 'rate_limited' },
    { status: 429 },
    { status: 503, code: 'intake_limited', retryAfter: 3000 },
    { status: 503, code: 'intake_busy', retryAfter: 5 },
    { status: 503, code: 'geocoder_unavailable', retryAfter: 30 },
    { status: 422, code: 'address_not_found', field: 'pickup_address_text' },
    { status: 422, code: 'address_not_found', field: 'delivery_address_text' },
    { status: 422, code: 'address_not_found' },
    { status: 422, code: 'validation' },
    { status: 500 },
    { status: 422, code: 'invalid_order', field: null, reason: 'database' },
    ...['inconsistent', 'out_of_range', 'in_past', 'too_far', 'required', 'bad_type', 'zzz']
      .map((reason) => ({ status: 422, code: 'invalid_order', field: 'windows', reason })),
    ...['pickup_window_start', 'delivery_window_end'].map((field) => ({ status: 422, code: 'invalid_order', field, reason: 'required' })),
    ...FIELDS.flatMap((field) => ['too_long', 'too_short', 'required', 'bad_phone', 'too_small', 'too_large',
      'not_number', 'not_integer', 'bad_chars', 'bad_type', 'zzz'].map((reason) => ({ status: 422, code: 'invalid_order', field, reason }))),
  ];
  for (const lang of LANGS) {
    const t = LANG_VALUES[lang].t;
    const bad = [];
    const texts = new Set();
    for (const c of cases) {
      const text = submitErrorText(t, c);
      texts.add(text);
      if (typeof text !== 'string' || !text.trim() || /\[object|undefined|NaN|\{[a-z]+\}|^submit\.|^time\./.test(text)) bad.push([c, text]);
    }
    check_(`ошибки отправки [${lang}]: ${cases.length} вариантов, ни одного пустого/сырого/неподставленного текста`, bad.length === 0, JSON.stringify(bad.slice(0, 3)));
    check_(`ошибки отправки [${lang}]: у разных причин разные тексты (не одна общая отписка)`, texts.size >= 20);
  }
  const t = LANG_VALUES.ru.t;
  check_('ошибка поля называет поле тем же словом, что стоит в форме',
    submitErrorText(t, { code: 'invalid_order', field: 'weight_kg', reason: 'too_large' }).includes(STRINGS.ru['submit.weight'])
    && submitErrorText(t, { code: 'address_not_found', field: 'delivery_address_text' }).includes(STRINGS.ru['submit.deliveryAddress']));
  check_('отказ с временем ожидания называет его, без времени — не выдумывает',
    submitErrorText(t, { status: 429, code: 'rate_limited', retryAfter: 600 }).includes('10 мин')
    && !/через/.test(submitErrorText(t, { status: 429, code: 'rate_limited' })));
  check_('сетевой сбой и ошибка сервера различаются', submitErrorText(t, { network: true }) !== submitErrorText(t, { status: 500 }));
  check_('нет ошибки → общая фраза, не падение', submitErrorText(t, null) === STRINGS.ru['submit.error']);
  check_('текст сервера (по-русски) не просачивается в интерфейс на другом языке',
    !/Слишком|Сервер сейчас/.test(submitErrorText(LANG_VALUES.en.t, { status: 429, code: 'rate_limited', retryAfter: 60, message: 'Слишком много запросов' })));
  // formatWait: округляем ВВЕРХ — называть меньше, чем сказал сервер, нельзя
  const w = (sec) => formatWait(t, sec);
  check_('formatWait: 1 → «1 с», 89 → «89 с», 90 → «2 мин»', w(1) === '1 с' && w(89) === '89 с' && w(90) === '2 мин');
  check_('formatWait: 599.2 с → «10 мин» (вверх)', w(599.2) === '10 мин' && w(601) === '11 мин');
  check_('formatWait: суточное ожидание → часы, вверх', w(86400) === '24 ч' && w(86401) === '25 ч');
  check_('formatWait: дробные секунды — вверх (59.2 → «60 с», 30.4 → «31 с»)', w(59.2) === '60 с' && w(30.4) === '31 с');
  // у каждой причины — свой текст с названием поля, а не общая фраза «Проверьте введённые данные»
  {
    const generic = t('submit.err.invalid');
    const problems = [];
    for (const field of FIELDS) {
      for (const reason of ['too_long', 'too_short', 'required', 'too_small', 'too_large', 'not_number', 'not_integer', 'bad_chars', 'bad_type']) {
        const text = submitErrorText(t, { code: 'invalid_order', field, reason });
        if (text === generic || !text.includes(t(FIELD_LABEL_KEYS[field]))) problems.push([field, reason, text]);
      }
    }
    check_('ошибка поля: у каждой причины свой текст и в нём названо поле', problems.length === 0, JSON.stringify(problems.slice(0, 3)));
    const phone = submitErrorText(t, { code: 'invalid_order', field: 'client_phone', reason: 'bad_phone' });
    check_('неверный телефон → объяснено, что допустимо (цифры), а не общая фраза', phone !== generic && phone.includes('цифр'));
    check_('ошибка конкретного поля окна → «Проверьте окна времени», а не общая фраза',
      submitErrorText(t, { code: 'invalid_order', field: 'pickup_window_start', reason: 'required' }) === t('submit.err.windows.generic')
      && submitErrorText(t, { code: 'invalid_order', field: 'windows', reason: 'zzz' }) === t('submit.err.windows.generic'));
  }
  check_('formatWait: мусор → не меньше секунды', w(0) === '1 с' && w(-5) === '1 с' && w('abc') === '1 с' && w(undefined) === '1 с');
  // все ключи, на которые ссылается errors.js, есть во всех языках
  const keys = new Set(Object.values(FIELD_LABEL_KEYS));
  const src = (await import('node:fs')).readFileSync(new URL('../src/errors.js', import.meta.url), 'utf8');
  for (const m of src.matchAll(/'((?:submit\.err|time)\.[\w.]+)'/g)) keys.add(m[1]);
  for (const r of ['inconsistent', 'out_of_range', 'in_past', 'too_far']) keys.add(`submit.err.windows.${r}`);
  for (const lang of LANGS) {
    const missing = [...keys].filter((k) => !STRINGS[lang][k]);
    check_(`errors.js: все ${keys.size} ключей есть в словаре [${lang}]`, missing.length === 0, JSON.stringify(missing));
  }
}

// ===== computeVolume — чистая логика (auto-объём из размеров) =====
check_('computeVolume: 100×100×100 см = 1 м³', computeVolume('100', '100', '100') === '1');
check_('computeVolume: 200×150×100 см = 3 м³', computeVolume('200', '150', '100') === '3');
check_('computeVolume: неполные размеры → пустая строка (не NaN, не 0)', computeVolume('100', '', '100') === '');
check_('computeVolume: округление до 3 знаков', computeVolume('33', '33', '33') === String(Math.round(33 ** 3 / 1e6 * 1000) / 1000));

// ===== Даты: тот же контракт, что и в frontend-dispatcher (round-trip, UTC-ISO) =====
check_('localInputToIso ∘ isoToLocalInput — тождество (round-trip)', (() => {
  const local = '2026-10-01T08:30';
  return isoToLocalInput(localInputToIso(local)) === local;
})());
check_('localInputToIso даёт UTC-ISO с «Z»', /Z$/.test(localInputToIso('2026-10-01T08:30')));
check_('isoToLocalInput не падает на мусоре', isoToLocalInput('мусор') === '' && isoToLocalInput(null) === '');
// Окна по умолчанию — МЕСТНОЕ время устройства (так их читает datetime-local): после перевода в UTC
// окно забора начинается примерно через час, в любом часовом поясе. Раньше стояло UTC-время, выданное
// за местное, — в Ташкенте окно оказывалось на 5 часов раньше и целиком в прошлом.
{
  const savedTz = process.env.TZ;
  const bad = [];
  for (const tz of ['UTC', 'Asia/Tashkent', 'America/Los_Angeles', 'Pacific/Kiritimati', 'Asia/Kolkata']) {
    process.env.TZ = tz;
    const now = Date.now();
    const w = defaultWindows();
    const minutes = (local) => (new Date(localInputToIso(local)).getTime() - now) / 60000;
    const got = [w.pickup_window_start, w.pickup_window_end, w.delivery_window_start, w.delivery_window_end].map(minutes);
    const want = [60, 240, 180, 1440];
    got.forEach((m, i) => { if (m < want[i] - 2 || m > want[i] + 0.5) bad.push([tz, i, Math.round(m)]); });
  }
  if (savedTz === undefined) delete process.env.TZ; else process.env.TZ = savedTz;
  check_('defaultWindows: во всех часовых поясах забор — через ~1 ч, а не на несколько часов раньше/позже', bad.length === 0, JSON.stringify(bad));
}
check_('defaultWindows: порядок окон соответствует правилам backend (pickup_end>start, delivery⊇pickup)', (() => {
  const w = defaultWindows();
  return new Date(w.pickup_window_end) > new Date(w.pickup_window_start)
    && new Date(w.delivery_window_end) > new Date(w.delivery_window_start)
    && new Date(w.delivery_window_start) >= new Date(w.pickup_window_start);
})());

console.log(`\n${passed} успешно, ${failed} с ошибками`);
process.exit(failed > 0 ? 1 : 0);
