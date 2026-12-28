// Единственная очередь действий водителя на телефоне — «одиночка» на весь модуль, а не часть
// компонента. Причина: в режиме разработки React.StrictMode рисует компонент дважды, и очередь,
// созданная внутри компонента, могла бы появиться в двух экземплярах над одним и тем же хранилищем.
//
// Колбэки движка (onChange/onSent/onRejected) приложение подставляет в `handlers` при монтировании
// и убирает при размонтировании: сам движок о React ничего не знает (см. queue.js).
import { api } from './api.js';
import { createQueue } from './queue.js';

export const handlers = {
  onChange: () => {},
  onSent: () => {},
  onRejected: () => {},
};

// Обёртка нужна ради ленивого обращения к window.localStorage: в некоторых режимах браузера уже
// само обращение бросает исключение. Движок ловит его и сам решает, что делать: при чтении — начать
// с пустой очереди, при записи — пометить очередь «не сохраняется» (isPersistent() === false).
// Поэтому здесь НЕТ собственного try/catch: проглотив ошибку записи, мы бы скрыли от водителя, что
// очередь не переживёт закрытие приложения.
export const browserStorage = {
  getItem: (key) => window.localStorage.getItem(key),
  setItem: (key, value) => window.localStorage.setItem(key, value),
  removeItem: (key) => window.localStorage.removeItem(key), // нужно снимку рейса (snapshot.js); очередь не стирает записи, а перезаписывает
};

// Что и как отправлять по типу действия. Время — момент нажатия (occurredAt), не момент отправки.
export function sendQueued(item) {
  if (item.type === 'stop_done') {
    return api.markStopDone(item.routeId, item.sequenceNo, item.driverId, item.occurredAt);
  }
  if (item.type === 'stop_fail') {
    return api.markStopFailed(item.routeId, item.sequenceNo, item.driverId, item.reason, item.occurredAt);
  }
  return api.sendRtoEvent({
    driverId: item.driverId,
    routeId: item.routeId,
    eventType: item.eventType,
    occurredAt: item.occurredAt,
    clientEventId: item.clientEventId,
  });
}

export const queue = createQueue({
  storage: browserStorage,
  send: sendQueued,
  onChange: (items) => handlers.onChange(items),
  onSent: (item, response) => handlers.onSent(item, response),
  onRejected: (item, err) => handlers.onRejected(item, err),
});
