// Проверка офлайн-очереди без браузера (scripts/e2e-driver.py проверяет её же в настоящем Chromium).
//
//  1. СВЕРКА С СЕРВЕРОМ. Запускает scripts/gen_offline_fixtures.py: тот строит случайные (воспроизводимые)
//     рейсы и последовательности действий и считает, что должно получиться, НАСТОЯЩИМ серверным кодом
//     (app/services/stops.py, rto.py). Здесь src/overlay.js должен дать то же самое. Нужен python3.
//  2. ДВИЖОК ОЧЕРЕДИ (src/queue.js) с подставными хранилищем, отправкой и таймерами: порядок, повторы с
//     нарастающей паузой, потерянные ответы, отказы сервера, 401, перезапуск, сломанное хранилище.
//
// Запуск: npx tsx scripts/offline-check.mjs
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { QUEUE_KEY, MAX_ITEMS, createQueue, isTransient, newUuid, retryDelayMs, sanitizeItem } from '../src/queue.js';
import { applyPendingToRoute, applyPendingToRto, allStopsDone, lastPassedSeq, nextPendingSeq } from '../src/overlay.js';
import { liveRto } from '../src/utils.js';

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

const here = path.dirname(fileURLToPath(import.meta.url));

// ============================================================ 1. сверка с настоящим сервером
let fx;
try {
  fx = JSON.parse(execFileSync('python3', [path.join(here, 'gen_offline_fixtures.py')], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }));
} catch (e) {
  console.log(`FAIL не удалось получить сценарии от серверного кода (нужен python3): ${String(e.message).slice(0, 200)}`);
  process.exit(1);
}

const routeMismatches = [];
for (let i = 0; i < fx.routes.length; i += 1) {
  const sc = fx.routes[i];
  const got = applyPendingToRoute(sc.route, sc.items);
  const want = sc.expected;
  const stopsGot = got.stops.map((s) => ({ sequence_no: s.sequence_no, done: s.done, failed: s.failed, failure_reason: s.failure_reason }));
  const ok = got.status === want.status
    && JSON.stringify(stopsGot) === JSON.stringify(want.stops)
    && (got.next_sequence_no ?? null) === (want.next_sequence_no ?? null)
    && got.all_done === want.all_done
    && got.last_passed_sequence_no === want.last_passed_sequence_no;
  if (!ok) routeMismatches.push({ i, want, got: { status: got.status, next: got.next_sequence_no, all: got.all_done, last: got.last_passed_sequence_no, stops: stopsGot } });
}
check(`наложение на рейс = настоящие правила сервера на ${fx.routes.length} случайных рейсах`, routeMismatches.length === 0,
  JSON.stringify(routeMismatches[0] || '').slice(0, 600));
check('в сценариях есть пропуск доставки при неудачном заборе (иначе сверка ничего не проверяла бы)',
  fx.routes.some((s) => s.expected.stops.some((x) => x.failure_reason === 'pickup_failed')));
check('в сценариях есть «выезд» в очереди (рейс planned → active)', fx.routes.some((s) => s.route.status === 'planned' && s.expected.status === 'active'));
check('в сценариях есть заправки и полностью пройденные рейсы',
  fx.routes.some((s) => s.route.stops.some((x) => x.stop_type === 'refuel')) && fx.routes.some((s) => s.expected.all_done));

const rtoMismatches = [];
for (let i = 0; i < fx.rto.length; i += 1) {
  const sc = fx.rto[i];
  const { rto, fetchedAt } = applyPendingToRto(sc.raw, Date.parse(sc.fetched_at), sc.items);
  const live = liveRto(rto, fetchedAt, Date.parse(sc.now));
  const w = sc.expected;
  const ok = rto.is_currently_driving === w.is_currently_driving
    && rto.last_event_type === w.last_event_type
    && Math.abs(live.continuousMin - w.continuous_driving_min) < 0.2
    && Math.abs(live.dailyMin - w.daily_driving_min) < 0.2;
  if (!ok) rtoMismatches.push({ i, w, got: { driving: rto.is_currently_driving, last: rto.last_event_type, cont: live.continuousMin, daily: live.dailyMin } });
}
check(`наложение на счётчик РТО = настоящая свёртка сервера на ${fx.rto.length} случайных сценариях`, rtoMismatches.length === 0,
  JSON.stringify(rtoMismatches[0] || '').slice(0, 600));
check('в сценариях РТО есть случай «опрос прошёл ПОСЛЕ неотправленного события» (отрицательная поправка)',
  fx.rto.some((s) => s.items.some((i) => i.occurredAt < s.fetched_at)));

// ---- руками: граничные случаи наложения
const R = (over = {}) => ({
  route_id: 'r1', status: 'active', next_sequence_no: 1, all_done: false, last_passed_sequence_no: 0,
  stops: [
    { sequence_no: 0, stop_type: 'depot', order_id: null, markable: false, done: false, failed: false, failure_reason: null },
    { sequence_no: 1, stop_type: 'pickup', order_id: 'A', markable: true, done: false, failed: false, failure_reason: null },
    { sequence_no: 2, stop_type: 'delivery', order_id: 'A', markable: true, done: false, failed: false, failure_reason: null },
    { sequence_no: 3, stop_type: 'depot', order_id: null, markable: false, done: false, failed: false, failure_reason: null },
  ],
  ...over,
});
const it = (o) => ({ id: 'x', driverId: 'd', routeId: 'r1', occurredAt: '2026-10-08T07:00:00Z', ...o });

{
  const r = R();
  check('нет действий этого рейса → возвращается исходный объект', applyPendingToRoute(r, []) === r);
  check('действия ЧУЖОГО рейса игнорируются', applyPendingToRoute(r, [it({ type: 'stop_done', routeId: 'other', sequenceNo: 1 })]) === r);
  const o = applyPendingToRoute(r, [it({ type: 'stop_done', sequenceNo: 1 })]);
  check('отметка забора: следующая — доставка, исходный объект не изменён',
    o.next_sequence_no === 2 && o.stops[1].done === true && r.stops[1].done === false && r.next_sequence_no === 1);
  const twice = applyPendingToRoute(r, [it({ type: 'stop_done', sequenceNo: 1 }), it({ type: 'stop_done', sequenceNo: 1 })]);
  check('повторная отметка той же остановки ничего не ломает', twice.next_sequence_no === 2);
  const alreadyOnServer = R();
  alreadyOnServer.stops[1].done = true;
  alreadyOnServer.stops[1].actual_departure = 'SERVER-TIME';
  const o2 = applyPendingToRoute(alreadyOnServer, [it({ type: 'stop_done', sequenceNo: 1 })]);
  check('остановка, которую сервер уже считает пройденной, не перезаписывается (время остаётся серверным)', o2.stops[1].actual_departure === 'SERVER-TIME');
  const fail = applyPendingToRoute(r, [it({ type: 'stop_fail', sequenceNo: 1, reason: 'cargo_not_ready' })]);
  check('неудачный забор → доставка того же заказа пропущена, все остановки пройдены',
    fail.stops[2].failure_reason === 'pickup_failed' && fail.all_done === true && fail.next_sequence_no === null);
  check('пропущенная доставка не считается посещённой: «последняя пройденная» — забор', fail.last_passed_sequence_no === 1);
  const dep = applyPendingToRoute(R({ status: 'planned' }), [it({ type: 'rto_event', eventType: 'drive_start', clientEventId: 'c' })]);
  check('«выезд» в очереди переводит планируемый рейс в активный', dep.status === 'active');
  const depOther = applyPendingToRoute(R({ status: 'planned' }), [it({ type: 'rto_event', routeId: 'other', eventType: 'drive_start', clientEventId: 'c' })]);
  check('«выезд» чужого рейса статус не меняет', depOther.status === 'planned');
  check('пустые остановки не ломают вычисления', nextPendingSeq([]) === null && allStopsDone([]) === true && lastPassedSeq([]) === null);
}
{
  const raw = { is_currently_driving: true, continuous_driving_min: 100, daily_driving_min: 200, continuous_driving_limit_min: 270, daily_driving_limit_min: 540, needs_break_now: false, last_event_type: 'drive_start' };
  const t0 = Date.parse('2026-10-08T10:00:00Z');
  check('нет событий РТО → тот же объект', applyPendingToRto(raw, t0, []).rto === raw);
  const r1 = applyPendingToRto(raw, t0, [{ type: 'rto_event', eventType: 'break_start', occurredAt: '2026-10-08T10:20:00Z' }]);
  check('перерыв через 20 мин после опроса: набежало +20, дальше счёт стоит',
    Math.abs(r1.rto.continuous_driving_min - 120) < 1e-6 && r1.rto.is_currently_driving === false && r1.rto.last_event_type === 'break_start');
  const r2 = applyPendingToRto(raw, t0, [{ type: 'rto_event', eventType: 'break_start', occurredAt: '2026-10-08T09:50:00Z' }]);
  check('перерыв РАНЬШЕ опроса (опрос прошёл, а событие не ушло): лишние 10 мин вычитаются',
    Math.abs(r2.rto.continuous_driving_min - 90) < 1e-6);
  const r3 = applyPendingToRto(raw, t0, [{ type: 'rto_event', eventType: 'drive_start', occurredAt: '2026-10-08T10:05:00Z' }]);
  check('«выезд» поверх уже идущего вождения — приближение: игнорируется, не падает и не удваивает',
    r3.rto.is_currently_driving === true && r3.rto.continuous_driving_min === 100);
  const r4 = applyPendingToRto(raw, t0, [{ type: 'rto_event', eventType: 'rest_start', occurredAt: '2026-10-08T10:10:00Z' }, { type: 'rto_event', eventType: 'rest_end', occurredAt: '2026-10-08T18:00:00Z' }]);
  check('суточный отдых сбрасывает оба счётчика', r4.rto.continuous_driving_min === 0 && r4.rto.daily_driving_min === 0);
  const neg = applyPendingToRto({ ...raw, continuous_driving_min: 3 }, t0, [{ type: 'rto_event', eventType: 'break_start', occurredAt: '2026-10-08T09:00:00Z' }]);
  check('счётчик не уходит в минус', neg.rto.continuous_driving_min === 0);
  check('необходимость перерыва пересчитывается по новым цифрам',
    applyPendingToRto({ ...raw, continuous_driving_min: 260 }, t0, [{ type: 'rto_event', eventType: 'drive_pause', occurredAt: '2026-10-08T10:30:00Z' }]).rto.needs_break_now === true);
  check('нет данных РТО → без падения', applyPendingToRto(null, t0, [{ type: 'rto_event', eventType: 'drive_start', occurredAt: '2026-10-08T10:30:00Z' }]).rto === null);
}

// ============================================================ 2. движок очереди
function fakeStorage(initial = {}) {
  const data = { ...initial };
  return {
    data,
    fail: false,
    getItem(k) { return k in data ? data[k] : null; },
    setItem(k, v) { if (this.fail) throw new Error('quota'); data[k] = v; },
  };
}
function harness(opts = {}) {
  const storage = opts.storage || fakeStorage();
  const sent = [];
  const rejected = [];
  const timers = [];
  let clock = Date.parse('2026-10-08T10:00:00Z');
  let seq = 0;
  const behaviour = { handler: opts.handler || (async () => ({ ok: true })) };
  const q = createQueue({
    storage,
    send: async (item) => {
      sent.push(item.id);
      return behaviour.handler(item);
    },
    now: () => clock,
    newId: () => `id${(seq += 1)}`,
    setTimer: (fn, ms) => { const t = { fn, ms, cancelled: false }; timers.push(t); return t; },
    clearTimer: (t) => { t.cancelled = true; },
    onRejected: (item, err) => rejected.push({ id: item.id, err }),
  });
  return { q, storage, sent, rejected, timers, behaviour, tick: (ms) => { clock += ms; }, live: () => timers.filter((t) => !t.cancelled) };
}
const done = (over = {}) => ({ type: 'stop_done', driverId: 'd1', routeId: 'r1', sequenceNo: 1, ...over });
const flush = () => new Promise((r) => setTimeout(r, 0));
const netErr = () => Object.assign(new Error('network'), { network: true });
const httpErr = (status, code) => Object.assign(new Error(String(status)), { status, code });

{
  const h = harness({ handler: async () => { throw netErr(); } });
  h.q.enqueue(done({ occurredAt: '2020-01-01T00:00:00.000Z', id: 'подмена' }));
  const item = h.q.items()[0];
  check('время и id действия ставит очередь: переданные снаружи occurredAt и id игнорируются',
    item.occurredAt === '2026-10-08T10:00:00.000Z' && item.id === 'id1');
}
check('isTransient: сеть, 408, 429 и 5xx — временные; 400/403/404/409/422 — нет',
  [netErr(), httpErr(408), httpErr(429), httpErr(500), httpErr(503)].every(isTransient)
  && [httpErr(400), httpErr(403), httpErr(404), httpErr(409), httpErr(422), httpErr(401), null].every((e) => !isTransient(e)));
check('пауза повтора нарастает 5→10→20→40→60 с и дальше не растёт',
  [1, 2, 3, 4, 5, 6, 20].map(retryDelayMs).join() === '5000,10000,20000,40000,60000,60000,60000');

{
  const h = harness();
  h.q.enqueue(done({ sequenceNo: 1 }));
  h.q.enqueue(done({ sequenceNo: 2 }));
  h.q.enqueue({ type: 'rto_event', driverId: 'd1', routeId: 'r1', eventType: 'drive_pause', clientEventId: 'c1' });
  await flush();
  check('очередь уходит строго по порядку, пустеет', h.sent.join() === 'id1,id2,id3' && h.q.size() === 0);
  check('после отправки хранилище очищено', h.storage.data[QUEUE_KEY] === '[]');
}
{
  // Время действия — момент, когда водитель нажал, а не момент, когда сеть вернулась: на этом держится
  // правильный счётчик РТО и время доставки у диспетчера.
  const seenTimes = [];
  const h = harness({ handler: async (item) => { seenTimes.push(item.occurredAt); if (seenTimes.length === 1) throw netErr(); return { ok: true }; } });
  h.q.enqueue(done({ sequenceNo: 1 }));            // 10:00:00 — нажал без связи
  await flush();
  h.tick(3 * 3600 * 1000);                         // связь вернулась через 3 часа
  h.live()[0].fn();
  await flush();
  check('при отправке через 3 часа уходит время НАЖАТИЯ (10:00), а не время отправки (13:00)',
    seenTimes.length === 2 && seenTimes[0] === seenTimes[1] && seenTimes[1] === '2026-10-08T10:00:00.000Z', seenTimes.join(' | '));
}
{
  const h = harness({ handler: async () => { throw netErr(); } });
  h.q.enqueue(done({ sequenceNo: 1 }));
  h.q.enqueue(done({ sequenceNo: 2 }));
  await flush();
  check('нет связи: действия остаются, вторая отправка НЕ обгоняет первую (строго по порядку)',
    h.q.size() === 2 && h.sent.join() === 'id1');
  check('автоповтор запланирован через 5 с', h.live().length === 1 && h.live()[0].ms === 5000 && h.q.hasRetryScheduled());
  h.live()[0].fn();
  await flush();
  check('второй повтор — через 10 с (пауза нарастает)', h.live().slice(-1)[0].ms === 10000 && h.sent.length === 2);
  h.behaviour.handler = async () => ({ ok: true });
  h.live().slice(-1)[0].fn();
  await flush();
  check('связь вернулась: ушло всё, по порядку, очередь пуста', h.q.size() === 0 && h.sent.join() === 'id1,id1,id1,id2');
  check('после успеха автоповтор не висит', h.q.hasRetryScheduled() === false);
}
{
  const h = harness({ handler: async () => { throw netErr(); } });
  h.q.enqueue(done());
  await flush();
  const before = h.live().length;
  h.q.kick();
  await flush();
  check('ручной «отправить сейчас» отменяет ожидание и начинает с короткой паузы (5 с)',
    h.live().length === 1 && h.live()[0].ms === 5000 && h.timers.filter((t) => t.cancelled).length >= before);
}
{
  const same = [];
  const h = harness({ handler: async (item) => { same.push(JSON.stringify(item)); throw httpErr(503); } });
  h.q.enqueue({ type: 'rto_event', driverId: 'd1', routeId: 'r1', eventType: 'drive_start', clientEventId: 'cid-1' });
  await flush();
  h.live()[0].fn();
  await flush();
  check('повтор шлёт ТОТ ЖЕ clientEventId и то же время действия — на этом держится дедупликация на сервере',
    same.length === 2 && same[0] === same[1] && same[0].includes('cid-1'));
}
for (const status of [404, 409, 422, 403, 400]) {
  const h = harness({ handler: async (item) => { if (item.sequenceNo === 1) throw httpErr(status, 'route_closed'); return { ok: true }; } });
  h.q.enqueue(done({ sequenceNo: 1 }));
  h.q.enqueue(done({ sequenceNo: 2 }));
  await flush();
  check(`${status}: действие навсегда не принято → убрано и водителю сообщено; следующее НЕ заблокировано`,
    h.q.size() === 0 && h.rejected.length === 1 && h.rejected[0].err.code === 'route_closed' && h.sent.join() === 'id1,id2');
}
for (const status of [500, 502, 408, 429]) {
  const h = harness({ handler: async () => { throw httpErr(status); } });
  h.q.enqueue(done());
  await flush();
  check(`${status}: временная ошибка — действие остаётся, повтор запланирован`, h.q.size() === 1 && h.rejected.length === 0 && h.q.hasRetryScheduled());
}
{
  const h = harness({ handler: async () => { throw httpErr(401, 'token_expired'); } });
  h.q.enqueue(done({ sequenceNo: 1 }));
  h.q.enqueue(done({ sequenceNo: 2 }));
  await flush();
  check('401: очередь НЕ теряется и не молотит сервер (ждёт нового входа)', h.q.size() === 2 && h.q.isBlocked() === 'auth' && h.sent.length === 1 && !h.q.hasRetryScheduled());
  h.q.kick();
  await flush();
  check('пока вход не восстановлен, kick() ничего не отправляет', h.sent.length === 1);
  h.behaviour.handler = async () => ({ ok: true });
  h.q.resume();
  await flush();
  check('после нового входа очередь доходит до конца', h.q.size() === 0 && h.q.isBlocked() === null && h.rejected.length === 0);
}
{
  // перезапуск приложения: очередь переживает
  const storage = fakeStorage();
  const a = harness({ storage, handler: async () => { throw netErr(); } });
  a.q.enqueue(done({ sequenceNo: 1 }));
  a.q.enqueue({ type: 'stop_fail', driverId: 'd1', routeId: 'r1', sequenceNo: 2, reason: 'client_unavailable' });
  await flush();
  const b = harness({ storage });
  check('после «перезапуска» очередь восстановлена в том же порядке и с теми же полями',
    b.q.size() === 2 && b.q.items()[0].sequenceNo === 1 && b.q.items()[1].reason === 'client_unavailable' && b.q.items()[1].occurredAt === a.q.items()[1].occurredAt);
  b.q.kick();
  await flush();
  check('восстановленная очередь отправляется', b.q.size() === 0 && b.sent.length === 2);
}
{
  const bad = ['{не json', 'null', '123', '"строка"', '{"a":1}', '[1,2,"x",null,{"type":"unknown"}]'];
  check('испорченное хранилище не роняет приложение и даёт пустую очередь',
    bad.every((raw) => harness({ storage: fakeStorage({ [QUEUE_KEY]: raw }) }).q.size() === 0));
  const mixed = JSON.stringify([
    { id: 'a', type: 'stop_done', driverId: 'd', routeId: 'r', sequenceNo: 1, occurredAt: '2026-10-08T10:00:00Z' },
    { id: 'b', type: 'stop_done', driverId: 'd', routeId: 'r', sequenceNo: 'один', occurredAt: '2026-10-08T10:00:00Z' },
    { id: 'c', type: 'stop_fail', driverId: 'd', routeId: 'r', sequenceNo: 2, occurredAt: '2026-10-08T10:00:00Z' },
    { id: 'd', type: 'rto_event', driverId: 'd', eventType: 'drive_start', clientEventId: 'z', occurredAt: 'вчера' },
  ]);
  check('из смеси остаются только корректные записи (без причины у «не получилось», с битым временем — отброшены)',
    harness({ storage: fakeStorage({ [QUEUE_KEY]: mixed }) }).q.size() === 1);
  check('sanitizeItem отвергает не-объекты и записи без обязательных полей', [null, undefined, 5, 'x', {}, { type: 'stop_done' }].every((v) => sanitizeItem(v) === null));
}
{
  const storage = fakeStorage();
  storage.fail = true;
  const h = harness({ storage, handler: async () => { throw netErr(); } });
  h.q.enqueue(done());
  await flush();
  check('хранилище недоступно: очередь работает из памяти, но честно сообщает, что не сохраняется', h.q.size() === 1 && h.q.isPersistent() === false);
  storage.fail = false;
  h.q.enqueue(done({ sequenceNo: 2 }));
  await flush();
  check('хранилище снова доступно — сохранение возобновилось', h.q.isPersistent() === true && JSON.parse(storage.data[QUEUE_KEY]).length === 2);
}
{
  const h = harness({ handler: async () => { throw netErr(); } });
  let accepted = 0;
  for (let i = 0; i < MAX_ITEMS + 5; i += 1) if (h.q.enqueue(done({ sequenceNo: i }))) accepted += 1;
  check(`очередь ограничена (${MAX_ITEMS}): лишнее не принимается и это видно вызывающему`, accepted === MAX_ITEMS && h.q.size() === MAX_ITEMS);
}
{
  const h = harness({ handler: async () => { throw netErr(); } });
  h.q.enqueue(done({ driverId: 'd1' }));
  h.q.enqueue(done({ driverId: 'd2', sequenceNo: 2 }));
  h.q.enqueue(done({ driverId: 'd1', sequenceNo: 3 }));
  await flush();
  check('вошёл другой водитель: чужие действия удаляются, свои остаются', h.q.discardForeign('d2') === 2 && h.q.size() === 1 && h.q.items()[0].driverId === 'd2');
  h.q.clear();
  check('clear() пустит очередь, снимет блокировку и отменит автоповтор', h.q.size() === 0 && !h.q.hasRetryScheduled() && h.q.isBlocked() === null);
}
{
  let release;
  const gate = new Promise((r) => { release = r; });
  const h = harness({ handler: async () => { await gate; return { ok: true }; } });
  h.q.enqueue(done({ sequenceNo: 1 }));
  h.q.kick();
  h.q.kick();
  await flush();
  release();
  await flush();
  check('несколько kick() подряд не дублируют отправку (одна отправка за раз)', h.sent.length === 1 && h.q.size() === 0);
}
{
  let release;
  const gate = new Promise((r) => { release = r; });
  const h = harness({ handler: async (item) => { if (item.id === 'id1') await gate; return { ok: true }; } });
  h.q.enqueue(done({ sequenceNo: 1 }));
  await flush();
  h.q.enqueue(done({ sequenceNo: 2 }));
  release();
  await flush();
  check('действие, добавленное пока идёт отправка, подхватывается в том же проходе', h.sent.join() === 'id1,id2' && h.q.size() === 0);
}
{
  let release;
  const gate = new Promise((r) => { release = r; });
  const h = harness({ handler: async (item) => { if (item.id === 'id1') await gate; return { ok: true }; } });
  h.q.enqueue(done({ sequenceNo: 1 }));
  await flush();
  h.q.clear();                       // водитель вышел с очисткой, пока запрос ещё летит
  h.q.enqueue(done({ sequenceNo: 9 }));
  release();
  await flush();
  // Если бы после ответа на id1 из очереди сдвигалась «первая запись» вслепую, она унесла бы действие id2,
  // не отправив его. Правильно: id1 ничего не удаляет (его уже нет), id2 отправляется как положено.
  check('ответ на УЖЕ убранное действие не удаляет чужое, добавленное после очистки: id2 отправлен ровно один раз и очередь пуста',
    h.sent.filter((x) => x === 'id2').length === 1 && h.sent[0] === 'id1' && h.q.size() === 0, h.sent.join());
}
{
  const h = harness();
  let threw = false;
  try { h.q.enqueue({ type: 'stop_done', routeId: 'r', sequenceNo: 1 }); } catch (e) { threw = true; }
  check('некорректное действие (без driverId) — ошибка программиста, а не тихая запись в очередь', threw && h.q.size() === 0);
  h.q.kick();
  await flush();
  check('пустая очередь: kick() безвреден', h.sent.length === 0);
}
{
  const sentEvents = [];
  const q = createQueue({ storage: fakeStorage(), send: async () => ({ answer: 42 }), onSent: (item, res) => sentEvents.push([item.type, res.answer]) });
  q.enqueue(done());
  await flush();
  check('onSent получает действие и ответ сервера', sentEvents.length === 1 && sentEvents[0][1] === 42);
}

// ============================================================ 3. идентификатор события РТО
// Сервер принимает client_event_id только в формате UUID (иначе 422 → «навсегда не принято» → событие РТО
// пропало бы). Поэтому очередь сама выдаёт настоящий UUID v4, а не произвольную строку.
{
  const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
  const many = Array.from({ length: 2000 }, () => newUuid());
  check('newUuid: формат UUID v4 (версия 4, вариант RFC 4122)', many.every((u) => UUID_V4.test(u)));
  check('newUuid: 2000 значений подряд — все разные', new Set(many).size === many.length);

  // без crypto.randomUUID (страница открыта по http в локальной сети — «небезопасный контекст») — запасной путь
  const realCrypto = Object.getOwnPropertyDescriptor(globalThis, 'crypto');
  try {
    Object.defineProperty(globalThis, 'crypto', { value: { getRandomValues: (a) => { for (let i = 0; i < a.length; i += 1) a[i] = (i * 37 + 11) % 256; return a; } }, configurable: true });
    check('newUuid: без randomUUID, но с getRandomValues — всё равно корректный UUID v4', UUID_V4.test(newUuid()));
    Object.defineProperty(globalThis, 'crypto', { value: undefined, configurable: true });
    check('newUuid: совсем без crypto — всё равно корректный UUID v4', UUID_V4.test(newUuid()));
  } finally {
    if (realCrypto) Object.defineProperty(globalThis, 'crypto', realCrypto);
  }

  const sentItems = [];
  const q = createQueue({ storage: fakeStorage(), send: async (item) => { sentItems.push(item); throw Object.assign(new Error('x'), { status: 503 }); } });
  q.enqueue({ type: 'rto_event', driverId: 'd', routeId: 'r1', eventType: 'drive_pause' });
  q.enqueue({ type: 'stop_done', driverId: 'd', routeId: 'r1', sequenceNo: 1 });
  q.enqueue({ type: 'rto_event', driverId: 'd', routeId: 'r1', eventType: 'drive_start', clientEventId: 'своё-значение' });
  const [e1, s1, e2] = q.items();
  check('enqueue: событию РТО без идентификатора очередь выдаёт UUID', UUID_V4.test(e1.clientEventId));
  check('enqueue: отметке остановки идентификатор события не нужен и не выдаётся', s1.clientEventId === undefined);
  check('enqueue: явно заданный идентификатор не перезаписывается', e2.clientEventId === 'своё-значение');
  await flush();
  check('идентификатор события сохраняется между попытками (повтор = то же событие для сервера)',
    sentItems.filter((i) => i.id === e1.id).every((i) => i.clientEventId === e1.clientEventId));
  const q2 = createQueue({ storage: (() => { const st = fakeStorage(); st.setItem(QUEUE_KEY, JSON.stringify(q.items())); return st; })(), send: async () => ({}) });
  check('после перезапуска приложения идентификатор события тот же', q2.items()[0].clientEventId === e1.clientEventId);
}

console.log(`\n${passed} успешно, ${failed} с ошибкой`);
process.exit(failed ? 1 : 0);
