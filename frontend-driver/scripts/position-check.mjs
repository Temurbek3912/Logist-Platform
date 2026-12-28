// Проверка передатчика позиции (src/positionReporter.js) без браузера: подставные геолокация, часы и отправка.
// Браузерную проверку целиком (настоящий Chromium, эмуляция геолокации, сервер с настоящими правилами) делает
// scripts/e2e-position.py. Здесь — все ветки логики: троттлинг, сбои, запрет геолокации, остановка, гонки.
//
// Запуск: npx tsx scripts/position-check.mjs
import { SEND_INTERVAL_MS, buildPayload, createPositionReporter } from '../src/positionReporter.js';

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

const flush = () => new Promise((r) => setTimeout(r, 0));

function fakeGeo() {
  const g = {
    watches: new Map(), nextId: 1, cleared: [], throwOnWatch: false, watchCalls: 0, lastOpts: null,
    watchPosition(ok, err, opts) {
      g.watchCalls += 1;
      if (g.throwOnWatch) throw new Error('нет геолокации');
      const id = g.nextId++;
      g.watches.set(id, { ok, err });
      g.lastOpts = opts;
      return id;
    },
    clearWatch(id) {
      g.cleared.push(id);
      g.watches.delete(id);
    },
    fix(p) {
      for (const w of [...g.watches.values()]) w.ok(p);
    },
    fail(code) {
      for (const w of [...g.watches.values()]) w.err({ code });
    },
  };
  return g;
}

const T0 = 1_700_000_000_000;
const pos = (coords = {}, timestamp = T0) => ({ coords: { latitude: 41.3, longitude: 69.2, accuracy: 10, speed: 5, heading: 90, ...coords }, timestamp });

function rig(over = {}) {
  const geo = fakeGeo();
  const sent = [];
  const states = [];
  let t = T0;
  let impl = over.send || (async () => ({ stored: true }));
  const reporter = createPositionReporter({
    geolocation: 'geolocation' in over ? over.geolocation : geo,
    send: (p) => {
      sent.push(p);
      return impl(p);
    },
    now: () => t,
    onState: (s) => states.push(s),
    ...(over.intervalMs ? { intervalMs: over.intervalMs } : {}),
  });
  return { geo, sent, states, reporter, setTime: (x) => { t = x; }, setSend: (f) => { impl = f; } };
}

// ----------------------------------------------------------------------------------------------- buildPayload
{
  const p = buildPayload(pos({ accuracy: 12.5, speed: 8, heading: 270 }, T0), T0 + 99999);
  check('buildPayload: поля точки и время ЗАМЕРА (а не отправки) в ISO', p.lat === 41.3 && p.lon === 69.2 && p.accuracy_m === 12.5 && p.speed_mps === 8 && p.heading_deg === 270 && p.recorded_at === new Date(T0).toISOString(), JSON.stringify(p));
  const unk = buildPayload(pos({ speed: null, heading: NaN, accuracy: NaN }), T0);
  check('buildPayload: неизвестные скорость, направление и точность (null/NaN) не посылаются как число', unk.speed_mps === null && unk.heading_deg === null && unk.accuracy_m === null);
  check('buildPayload: направление ровно 360 приводится к 0 (сервер принимает [0, 360) и отверг бы всю точку)', buildPayload(pos({ heading: 360 }), T0).heading_deg === 0);
  check('buildPayload: 359.9 остаётся, 725 → 5', buildPayload(pos({ heading: 359.9 }), T0).heading_deg === 359.9 && buildPayload(pos({ heading: 725 }), T0).heading_deg === 5);
  check('buildPayload: отрицательные направление и скорость отбрасываются', buildPayload(pos({ heading: -1 }), T0).heading_deg === null && buildPayload(pos({ speed: -2 }), T0).speed_mps === null);
  check('buildPayload: отрицательная точность отбрасывается, нулевая остаётся', buildPayload(pos({ accuracy: -5 }), T0).accuracy_m === null && buildPayload(pos({ accuracy: 0 }), T0).accuracy_m === 0);
  check('buildPayload: нет времени замера — берётся текущее', buildPayload({ coords: pos().coords }, T0 + 5000).recorded_at === new Date(T0 + 5000).toISOString());
  check('buildPayload: после JSON не остаётся undefined (поля либо число, либо null)', Object.values(JSON.parse(JSON.stringify(buildPayload(pos({ speed: undefined, heading: undefined }), T0)))).every((v) => v !== undefined));
  check('buildPayload: нулевая скорость — это скорость, а не «неизвестно»', buildPayload(pos({ speed: 0 }), T0).speed_mps === 0);
}

// ----------------------------------------------------------------------------------------------- запуск
{
  const r = rig();
  check('до запуска состояние idle и геолокация не опрашивается', r.reporter.state() === 'idle' && r.geo.watchCalls === 0);
  r.reporter.start();
  check('start → состояние waiting, один watchPosition', r.reporter.state() === 'waiting' && r.geo.watchCalls === 1);
  check('режим высокой точности (грузовик на трассе), свежая не старше 10 с', r.geo.lastOpts.enableHighAccuracy === true && r.geo.lastOpts.maximumAge === 10000);
  r.reporter.start();
  check('повторный start не заводит второй watchPosition', r.geo.watchCalls === 1);
}
{
  const r = rig({ geolocation: null });
  r.reporter.start();
  check('нет navigator.geolocation → unsupported, без исключения', r.reporter.state() === 'unsupported');
  const r2 = rig();
  r2.geo.throwOnWatch = true;
  r2.reporter.start();
  check('watchPosition бросил исключение → unsupported', r2.reporter.state() === 'unsupported');
}

// ----------------------------------------------------------------------------------------------- отправка и троттлинг
{
  const r = rig();
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  check('первая точка уходит сразу', r.sent.length === 1 && r.reporter.state() === 'ok');
  check('отправлено ровно то, что в точке', r.sent[0].lat === 41.3 && r.sent[0].recorded_at === new Date(T0).toISOString());
  r.setTime(T0 + SEND_INTERVAL_MS - 1);
  r.geo.fix(pos({ latitude: 41.4 }));
  await flush();
  check('точка за 1 мс до конца интервала не отправляется', r.sent.length === 1);
  r.setTime(T0 + SEND_INTERVAL_MS);
  r.geo.fix(pos({ latitude: 41.5 }));
  await flush();
  check('ровно через интервал — отправляется, и это СВЕЖАЯ точка', r.sent.length === 2 && r.sent[1].lat === 41.5);
  check('интервал по умолчанию — 30 секунд', SEND_INTERVAL_MS === 30000);
}
{
  let release;
  const r = rig({ send: () => new Promise((res) => { release = res; }) });
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  r.setTime(T0 + SEND_INTERVAL_MS * 3);
  r.geo.fix(pos({ latitude: 41.9 }));
  await flush();
  check('пока отправка в пути, следующие запросы не накладываются (даже через несколько интервалов)', r.sent.length === 1);
  release({ stored: true });
  await flush();
  check('после ответа состояние ok', r.reporter.state() === 'ok');
  r.geo.fix(pos({ latitude: 42 }));
  await flush();
  check('и следующая точка уже уходит', r.sent.length === 2);
}
{
  const r = rig({ intervalMs: 1000 });
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  r.setTime(T0 + 999);
  r.geo.fix(pos());
  await flush();
  r.setTime(T0 + 1000);
  r.geo.fix(pos());
  await flush();
  check('интервал настраивается (1 с): отправки в 0 и 1000 мс, а не в 999', r.sent.length === 2);
}

// ----------------------------------------------------------------------------------------------- сбои
{
  const r = rig({ send: async () => { throw Object.assign(new Error('network'), { network: true }); } });
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  check('сеть не работает → состояние error', r.reporter.state() === 'error');
  r.setTime(T0 + 5000);
  r.geo.fix(pos());
  await flush();
  check('после сбоя повтор НЕ чаще интервала (отсчёт от ПОПЫТКИ, а не успеха: нет «молотилки»)', r.sent.length === 1);
  r.setSend(async () => ({ stored: true }));
  r.setTime(T0 + SEND_INTERVAL_MS);
  r.geo.fix(pos({ latitude: 41.7 }));
  await flush();
  check('связь вернулась → со следующей точкой снова ok, и отправляется НОВАЯ точка, а не старая', r.reporter.state() === 'ok' && r.sent.length === 2 && r.sent[1].lat === 41.7);
}
{
  const r = rig({ send: async () => { throw Object.assign(new Error('x'), { status: 500 }); } });
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  check('ошибка сервера (500) → error, слежение продолжается', r.reporter.state() === 'error' && r.geo.watches.size === 1);
}
{
  const r = rig({ send: async () => { throw Object.assign(new Error('x'), { status: 409, code: 'no_active_route' }); } });
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  check('«нет идущего рейса» → no_route (молчим), но слежение НЕ останавливается: выезд мог ещё не дойти до сервера', r.reporter.state() === 'no_route' && r.geo.watches.size === 1 && r.geo.cleared.length === 0);
  r.setSend(async () => ({ stored: true }));
  r.setTime(T0 + SEND_INTERVAL_MS);
  r.geo.fix(pos());
  await flush();
  check('когда выезд дошёл до сервера — позиция пошла сама, без перезапуска', r.reporter.state() === 'ok');
}
{
  const r = rig({ send: async () => { throw Object.assign(new Error('x'), { status: 422, code: 'accuracy_too_low' }); } });
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  check('сервер счёл точку негодной (422) → unavailable, слежение продолжается', r.reporter.state() === 'unavailable' && r.geo.watches.size === 1);
}
{
  const r = rig({ send: async () => { throw Object.assign(new Error('x'), { status: 401, code: 'token_expired' }); } });
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  check('401 (сессия истекла) → слежение остановлено тихо (приложение само уведёт на вход)', r.reporter.state() === 'idle' && r.geo.watches.size === 0);
}

// ----------------------------------------------------------------------------------------------- ошибки геолокации
{
  const r = rig();
  r.reporter.start();
  r.geo.fail(1);
  check('геолокация запрещена (код 1) → denied и слежение остановлено (не настаиваем)', r.reporter.state() === 'denied' && r.geo.watches.size === 0 && r.sent.length === 0);
  r.geo.fix(pos());
  await flush();
  check('после denied поздние точки не отправляются', r.sent.length === 0);
}
{
  const r = rig();
  r.reporter.start();
  r.geo.fail(2);
  check('позиция недоступна (код 2) → unavailable, браузер продолжает попытки', r.reporter.state() === 'unavailable' && r.geo.watches.size === 1);
  r.geo.fail(3);
  check('таймаут (код 3) → то же', r.reporter.state() === 'unavailable');
  r.geo.fix(pos());
  await flush();
  check('как только точка появилась — ok', r.reporter.state() === 'ok' && r.sent.length === 1);
}

// ----------------------------------------------------------------------------------------------- остановка и гонки
{
  const r = rig();
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  r.reporter.stop();
  check('stop → watch снят, состояние idle', r.reporter.state() === 'idle' && r.geo.cleared.length === 1 && r.geo.watches.size === 0);
  r.geo.fix(pos());
  await flush();
  check('после stop позиция не уходит', r.sent.length === 1);
}
{
  let release;
  const r = rig({ send: () => new Promise((res) => { release = res; }) });
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  r.reporter.stop();
  release({ stored: true });
  await flush();
  check('ответ, пришедший ПОСЛЕ stop, не воскрешает состояние ok', r.reporter.state() === 'idle');
}
{
  let fail;
  const r = rig({ send: () => new Promise((_, rej) => { fail = rej; }) });
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  r.reporter.stop();
  fail(Object.assign(new Error('x'), { status: 500 }));
  await flush();
  check('ошибка, пришедшая ПОСЛЕ stop, не меняет состояние', r.reporter.state() === 'idle');
}
{
  // Вызов, уже поставленный в очередь браузера до clearWatch, может прийти ПОСЛЕ stop: обработчик ещё жив в замыкании.
  const r = rig();
  r.reporter.start();
  const w = [...r.geo.watches.values()][0];
  r.reporter.stop();
  w.ok(pos());
  await flush();
  check('запоздавшая точка снятого наблюдения (после stop) не отправляется', r.sent.length === 0 && r.reporter.state() === 'idle');
  w.err({ code: 1 });
  check('запоздавшая ошибка снятого наблюдения (после stop) не меняет состояние', r.reporter.state() === 'idle');
  const r2 = rig();
  r2.reporter.start();
  const w2 = [...r2.geo.watches.values()][0];
  r2.geo.fail(1);
  w2.ok(pos());
  await flush();
  check('после denied запоздавшая точка не отправляется и состояние остаётся denied', r2.sent.length === 0 && r2.reporter.state() === 'denied');
}
{
  const r = rig();
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  r.reporter.stop();
  r.reporter.start();
  r.geo.fix(pos({ latitude: 41.8 }));
  await flush();
  check('после stop → start первая точка снова уходит сразу (отсчёт интервала обнулён)', r.sent.length === 2 && r.sent[1].lat === 41.8 && r.geo.watchCalls === 2);
}
{
  const r = rig();
  r.reporter.start();
  r.geo.fix(pos());
  await flush();
  r.setTime(T0 + SEND_INTERVAL_MS);
  r.geo.fix(pos());
  await flush();
  check('onState вызывается только при изменении (waiting → ok, без повторов)', JSON.stringify(r.states) === JSON.stringify(['waiting', 'ok']), JSON.stringify(r.states));
}
{
  const r = rig();
  r.reporter.stop();
  check('stop без start безопасен', r.reporter.state() === 'idle' && r.geo.cleared.length === 0);
}

console.log(`\n${passed} успешно, ${failed} с ошибкой`);
process.exit(failed ? 1 : 0);
