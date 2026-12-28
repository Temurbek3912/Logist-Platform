// Офлайн-очередь действий водителя — чистый движок: без React, без fetch, без браузера. Всё внешнее
// (хранилище, часы, отправка, таймеры) передаётся снаружи, поэтому порядок отправки, повторы,
// потерянные ответы и отказы сервера проверяются в Node (scripts/ssr-check.mjs) и в Chromium (e2e).
//
// ЗАЧЕМ. На трассе связь пропадает постоянно. Раньше отметка остановки без связи просто не
// сохранялась — водитель видел «нет связи» и должен был повторить. Теперь действие кладётся в очередь
// на телефоне (она переживает перезапуск приложения), экран обновляется сразу (overlay.js), а очередь
// отправляется, когда сеть вернётся.
//
// ЧТО В ОЧЕРЕДИ: отметка остановки («выполнено» / «не получилось») и события РТО (выезд, перерыв,
// отдых). НЕ в очереди (нужен ответ сервера или решение, зависящее от свежего состояния): вход,
// «Срочная АЗС», «Завершить рейс». Две последние приложение вообще не даёт нажать, пока в очереди что-то
// есть: иначе сервер перестроил бы маршрут / закрыл рейс, не зная об отметках, и перевёл бы
// недоставленный заказ в «доставлен» (см. complete_route).
//
// ПРАВИЛА (каждое — осознанное решение, и каждое проверяется тестом):
//  * СТРОГО по порядку (FIFO). Сервер принимает остановки только по порядку, а «в путь» должно прийти
//    раньше отметок. Поэтому, пока голова очереди не ушла, остальные ждут.
//  * Временная ошибка (нет связи, 5xx, 408, 429) — голова остаётся, повтор позже с нарастающей паузой.
//    Ничего не теряется.
//  * 401 — очередь НЕ трогаем и не отправляем дальше: войдёте заново — продолжится. Терять отметки
//    из-за истёкшей сессии нельзя.
//  * Любой другой отказ сервера (404/409/422… — рейс отменён, остановка уже отмечена иначе) —
//    действие навсегда не принято: убираем из очереди и ГОВОРИМ водителю (onRejected). Молча выбросить
//    нельзя, а вечно повторять бессмысленно — оно никогда не пройдёт и заблокирует всё за ним.
//  * Повторная отправка безопасна: отметки остановок на сервере идемпотентны (`already_done`), события
//    РТО дедуплицируются по `clientEventId`. Это нужно, когда запрос дошёл, а ответ потерялся.
//  * Очередь чужого водителя (на телефоне вошёл другой) не отправляется никогда — `discardForeign`.
export const QUEUE_KEY = 'logist-driver-queue';
export const MAX_ITEMS = 200;
const BASE_DELAY_MS = 5000;
const MAX_DELAY_MS = 60000;

const TYPES = new Set(['stop_done', 'stop_fail', 'rto_event']);

// UUID v4. Сервер принимает `client_event_id` ТОЛЬКО в формате UUID (app/routers/rto.py: uuid.UUID) —
// произвольная строка дала бы 422, а 422 для очереди значит «навсегда не принято»: событие РТО
// пропало бы. `crypto.randomUUID` есть только в «безопасном контексте» (https), а приложение могут
// открыть и по http в локальной сети, поэтому запасной путь — `getRandomValues` (он доступен всегда),
// и лишь в самом крайнем случае — Math.random.
export function newUuid() {
  const c = typeof globalThis !== 'undefined' ? globalThis.crypto : undefined;
  if (c && typeof c.randomUUID === 'function') return c.randomUUID();
  const b = new Uint8Array(16);
  if (c && typeof c.getRandomValues === 'function') c.getRandomValues(b);
  else for (let i = 0; i < 16; i += 1) b[i] = Math.floor(Math.random() * 256);
  b[6] = (b[6] & 0x0f) | 0x40; // версия 4
  b[8] = (b[8] & 0x3f) | 0x80; // вариант RFC 4122
  const h = Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

// Ошибки, после которых повтор имеет смысл: сеть, перегрузка сервера, «подождите».
export function isTransient(err) {
  if (!err) return false;
  if (err.network) return true;
  const s = err.status;
  return s === 408 || s === 429 || (typeof s === 'number' && s >= 500);
}

export function retryDelayMs(attempts) {
  return Math.min(MAX_DELAY_MS, BASE_DELAY_MS * 2 ** Math.max(0, attempts - 1));
}

// Запись из хранилища → корректное действие или null. Испорченное хранилище не должно ронять приложение.
export function sanitizeItem(raw) {
  if (!raw || typeof raw !== 'object' || !TYPES.has(raw.type)) return null;
  if (typeof raw.id !== 'string' || typeof raw.driverId !== 'string' || typeof raw.occurredAt !== 'string') return null;
  if (Number.isNaN(Date.parse(raw.occurredAt))) return null;
  if (raw.type === 'rto_event') {
    if (typeof raw.eventType !== 'string' || typeof raw.clientEventId !== 'string') return null;
  } else if (typeof raw.routeId !== 'string' || !Number.isInteger(raw.sequenceNo)) {
    return null;
  } else if (raw.type === 'stop_fail' && typeof raw.reason !== 'string') {
    return null;
  }
  return raw;
}

export function createQueue({
  storage,
  send,
  now = () => Date.now(),
  newId = () => Math.random().toString(16).slice(2) + now().toString(16),
  newEventId = newUuid,
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (h) => clearTimeout(h),
  onChange = () => {},
  onRejected = () => {},
  onSent = () => {},
}) {
  let items = [];
  let persistent = true;
  let syncing = false;
  let blocked = null; // 'auth' — ждём нового входа
  let attempts = 0;
  let timer = null;

  function persist() {
    try {
      storage.setItem(QUEUE_KEY, JSON.stringify(items));
      persistent = true;
    } catch (e) {
      persistent = false; // нет места/доступа: работаем из памяти, но предупреждаем (isPersistent)
    }
  }

  function load() {
    try {
      const raw = storage.getItem(QUEUE_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      items = Array.isArray(parsed) ? parsed.map(sanitizeItem).filter(Boolean).slice(0, MAX_ITEMS) : [];
    } catch (e) {
      items = [];
    }
  }

  function changed() {
    persist();
    onChange(items.slice());
  }

  function cancelTimer() {
    if (timer !== null) clearTimer(timer);
    timer = null;
  }

  function scheduleRetry() {
    cancelTimer();
    timer = setTimer(() => {
      timer = null;
      kick();
    }, retryDelayMs(attempts));
  }

  async function kick() {
    if (syncing || blocked) return;
    syncing = true;
    cancelTimer();
    try {
      while (items.length > 0) {
        const head = items[0];
        try {
          const response = await send(head);
          // Голова могла быть убрана снаружи (выход с очисткой) — убираем только её саму.
          if (items[0] && items[0].id === head.id) items.shift();
          attempts = 0;
          changed();
          onSent(head, response);
        } catch (err) {
          if (err && err.status === 401) {
            blocked = 'auth';
            changed();
            return;
          }
          if (isTransient(err)) {
            attempts += 1;
            changed();
            scheduleRetry();
            return;
          }
          // Навсегда не принято: убираем и сообщаем водителю.
          if (items[0] && items[0].id === head.id) items.shift();
          attempts = 0;
          changed();
          onRejected(head, err);
        }
      }
    } finally {
      syncing = false;
    }
  }

  load();

  return {
    // Положить действие. false — очередь переполнена (200 неотправленных: что-то глубоко не так).
    enqueue(action) {
      if (items.length >= MAX_ITEMS) return false;
      // Время и id ставит ТОЛЬКО очередь (после ...action): вызывающий код не может подменить момент действия.
      // Событию РТО очередь сама выдаёт UUID, если его не задали (в тестах задают, чтобы сверять повторы).
      const base = action.type === 'rto_event' && !action.clientEventId ? { ...action, clientEventId: newEventId() } : action;
      const item = { ...base, id: newId(), occurredAt: new Date(now()).toISOString() };
      if (!sanitizeItem(item)) throw new Error('некорректное действие очереди');
      items.push(item);
      changed();
      kick();
      return true;
    },
    // Попытаться отправить сейчас (кнопка «Отправить», возврат связи, возврат на вкладку, новый вход).
    kick() {
      attempts = 0; // ручной/событийный запуск — без накопленной паузы
      cancelTimer();
      return kick();
    },
    // Новый вход после 401: снять блокировку и продолжить.
    resume() {
      blocked = null;
      return this.kick();
    },
    items: () => items.slice(),
    size: () => items.length,
    isSyncing: () => syncing,
    isBlocked: () => blocked,
    isPersistent: () => persistent,
    // Вошёл другой водитель: чужие действия не отправляем никогда (и не копим).
    discardForeign(driverId) {
      const before = items.length;
      items = items.filter((i) => i.driverId === driverId);
      if (items.length !== before) changed();
      return before - items.length;
    },
    clear() {
      items = [];
      blocked = null;
      attempts = 0;
      cancelTimer();
      changed();
    },
    // Для тестов: сколько ждать до следующего автоповтора (null — не запланирован).
    hasRetryScheduled: () => timer !== null,
  };
}
