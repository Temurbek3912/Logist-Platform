// «Наложение» неотправленных действий на последние данные сервера: водитель нажал «Груз забрал» без
// связи — экран должен сразу показать следующую остановку, не дожидаясь сети. Это чистые функции
// (тесты — scripts/offline-check.mjs); они НЕ решают, можно ли действие — это решает сервер при
// отправке (app/services/stops.py); они лишь показывают, как выглядело бы состояние, если сервер
// примет очередь как есть.
//
// ДУБЛИРОВАНИЕ ПРАВИЛ — осознанная цена офлайн-режима, и поэтому оно проверяется: те же правила, что в
// backend (порядок остановок, автопропуск доставки при неудачном заборе, «последняя посещённая точка»,
// свёртка событий РТО), здесь повторены на JS. scripts/offline-check.mjs запускает настоящий Python-код
// сервера на сгенерированных сценариях и сверяет результат с этим файлом: если правила разойдутся, тест
// упадёт. Где повторение приблизительное — сказано прямо (см. applyPendingToRto).
import { SKIPPED_DELIVERY_REASON } from './utils.js';

const bySeq = (stops) => [...stops].sort((a, b) => a.sequence_no - b.sequence_no);

// То же, что stops.py::next_pending_stop / all_stops_done / last_passed_sequence_no.
export function nextPendingSeq(stops) {
  const s = bySeq(stops).find((x) => x.markable && !x.done);
  return s ? s.sequence_no : null;
}

export function allStopsDone(stops) {
  return nextPendingSeq(stops) === null;
}

export function lastPassedSeq(stops) {
  const ordered = bySeq(stops);
  if (ordered.length === 0) return null;
  // «Посещена» — пройдена И не автоматический пропуск доставки: водитель туда не ездил.
  const visited = ordered.filter((x) => x.markable && x.done && x.failure_reason !== SKIPPED_DELIVERY_REASON);
  return visited.length ? Math.max(...visited.map((x) => x.sequence_no)) : ordered[0].sequence_no;
}

// Действия с остановками этого рейса, поверх server-версии. Остановка, которую сервер уже считает
// пройденной, не трогается (идемпотентность: действие могло дойти, а очередь ещё не успела очиститься).
export function applyPendingToRoute(route, items) {
  if (!route) return route;
  const stopItems = items.filter(
    (i) => (i.type === 'stop_done' || i.type === 'stop_fail') && i.routeId === route.route_id,
  );
  const departs = items.some(
    (i) => i.type === 'rto_event' && i.eventType === 'drive_start' && (!i.routeId || i.routeId === route.route_id),
  );
  if (stopItems.length === 0 && !departs) return route;

  const stops = route.stops.map((s) => ({ ...s }));
  for (const item of stopItems) {
    const target = stops.find((s) => s.sequence_no === item.sequenceNo);
    if (!target || target.done) continue;
    target.done = true;
    target.actual_departure = item.occurredAt;
    if (item.type === 'stop_fail') {
      target.failed = true;
      target.failure_reason = item.reason;
      if (target.stop_type === 'pickup' && target.order_id) {
        // Не удалось ЗАБРАТЬ → доставка того же заказа пропускается (везти нечего).
        const skip = bySeq(stops).find((s) => s.stop_type === 'delivery' && s.order_id === target.order_id && !s.done);
        if (skip) {
          skip.done = true;
          skip.failed = true;
          skip.failure_reason = SKIPPED_DELIVERY_REASON;
          skip.actual_departure = item.occurredAt;
        }
      }
    }
  }
  return {
    ...route,
    status: departs && route.status === 'planned' ? 'active' : route.status,
    stops,
    next_sequence_no: nextPendingSeq(stops),
    all_done: allStopsDone(stops),
    last_passed_sequence_no: lastPassedSeq(stops),
  };
}

// События РТО из очереди поверх последнего ответа /rto/status. Возвращает {rto, fetchedAt}: счётчики
// «на момент fetchedAt» и признак «едет», чтобы liveRto() (utils.js) дальше сам «тикал» от этого момента.
//
// Это копия свёртки compute_rto_status_from_events (app/services/rto.py) — НО приблизительная в одном
// случае: «выезд» поверх уже идущего вождения здесь игнорируется. Сервер в этом случае ПЕРЕЗАПИСЫВАЕТ
// начало отрезка (`driving_since`) и теряет уже набежавшее, а восстановить его из одного ответа
// /rto/status нельзя (там нет момента начала отрезка). Приложение такую последовательность не создаёт
// (кнопка «выезд» показывается только когда водитель не едет), так что на практике различия нет.
export function applyPendingToRto(rto, fetchedAtMs, items) {
  const events = items.filter((i) => i.type === 'rto_event');
  if (!rto || events.length === 0) return { rto, fetchedAt: fetchedAtMs };

  let driving = Boolean(rto.is_currently_driving);
  let continuous = rto.continuous_driving_min;
  let daily = rto.daily_driving_min;
  let cursor = fetchedAtMs;
  let last = rto.last_event_type;

  for (const ev of events) {
    const t = Date.parse(ev.occurredAt);
    const minutesSinceCursor = (t - cursor) / 60000; // может быть отрицательным: событие раньше последнего опроса
    switch (ev.eventType) {
      case 'drive_start':
        if (!driving) {
          driving = true;
          // Если событие раньше момента опроса, между ним и опросом водитель уже ехал — счётчики на момент опроса это пока не знают.
          if (minutesSinceCursor < 0) {
            continuous -= minutesSinceCursor;
            daily -= minutesSinceCursor;
          }
        }
        break;
      case 'drive_pause':
      case 'break_start':
      case 'rest_start':
        if (driving) {
          continuous += minutesSinceCursor;
          daily += minutesSinceCursor;
          driving = false;
        }
        break;
      case 'break_end':
        continuous = 0;
        break;
      case 'rest_end':
        continuous = 0;
        daily = 0;
        break;
      default:
        break;
    }
    cursor = Math.max(cursor, t);
    last = ev.eventType;
  }

  continuous = Math.max(0, continuous);
  daily = Math.max(0, daily);
  return {
    rto: {
      ...rto,
      is_currently_driving: driving,
      continuous_driving_min: continuous,
      daily_driving_min: daily,
      last_event_type: last,
      needs_break_now: continuous >= rto.continuous_driving_limit_min,
    },
    fetchedAt: cursor,
  };
}
