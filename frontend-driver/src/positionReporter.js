// Передача позиции водителя диспетчеру, пока идёт рейс (app/routers/positions.py принимает её только при идущем рейсе).
//
// Принципы:
//  * Позиция скоропортящаяся: старая точка бесполезна, поэтому здесь НЕТ очереди и повторов (в отличие от отметок
//    остановок и событий РТО, queue.js). Не дошла — следующая точка заменит её. Сервер, в свою очередь, не принимает
//    точку старше 10 минут и хранит только последнюю.
//  * Не чаще раза в SEND_INTERVAL_MS, и не накладывая запросы друг на друга.
//  * Водитель всегда видит, что позиция передаётся (PositionStatus) и почему не передаётся.
//
// ЧЕСТНО О ПРЕДЕЛАХ: это работа веб-страницы. Пока страница на экране — позиция идёт; свернули браузер или погас экран —
// система остановит геолокацию страницы. Передача при погашенном экране возможна только в нативной обёртке (Android:
// Capacitor + служба переднего плана, см. frontend-driver/README.md).

export const SEND_INTERVAL_MS = 30000;
const GEO_OPTIONS = { enableHighAccuracy: true, maximumAge: 10000, timeout: 30000 };

const finite = (v) => typeof v === 'number' && Number.isFinite(v);

// Из объекта браузера (GeolocationPosition) — тело запроса. Скорость и направление браузер часто не знает (null/NaN):
// такие поля не посылаются. Направление приводится к диапазону сервера [0, 360): у браузера бывает ровно 360 → сервер
// отверг бы ВСЮ точку из-за одного поля. Время — момент замера у системы, а не момент отправки.
export function buildPayload(pos, nowMs) {
  const c = pos.coords || {};
  const heading = finite(c.heading) && c.heading >= 0 ? c.heading % 360 : null;
  return {
    lat: c.latitude,
    lon: c.longitude,
    accuracy_m: finite(c.accuracy) && c.accuracy >= 0 ? c.accuracy : null,
    speed_mps: finite(c.speed) && c.speed >= 0 ? c.speed : null,
    heading_deg: heading,
    recorded_at: new Date(finite(pos.timestamp) ? pos.timestamp : nowMs).toISOString(),
  };
}

/**
 * Состояния (onState): idle — не запущено; waiting — ждём первую точку; ok — последняя отправка удалась;
 * error — отправить не удалось (нет связи/сбой сервера), попробуем со следующей точкой; unavailable — телефон не
 * может определить позицию; denied — геолокация запрещена (дальше не пытаемся); unsupported — устройство не умеет;
 * no_route — сервер пока не видит идущего рейса. Это НЕ повод останавливаться: чаще всего выезд водителя ещё не дошёл
 * до сервера (очередь без связи, queue.js), и после её отправки рейс станет идущим. Молчим и пробуем со следующей точкой;
 * если рейс завершили или отменили, приложение само перечитает рейс, и слежение прекратится (App.jsx).
 */
export function createPositionReporter({ geolocation, send, now = () => Date.now(), intervalMs = SEND_INTERVAL_MS, onState = () => {} }) {
  let watchId = null;
  let state = 'idle';
  let running = false;
  let inFlight = false;
  let lastAttemptAt = null;

  const set = (next) => {
    if (next !== state) {
      state = next;
      onState(next);
    }
  };

  function clear() {
    if (watchId !== null && geolocation) geolocation.clearWatch(watchId);
    watchId = null;
    running = false;
  }

  function halt(finalState) {
    clear();
    set(finalState);
  }

  async function onFix(pos) {
    if (!running) return;
    const t = now();
    if (inFlight || (lastAttemptAt !== null && t - lastAttemptAt < intervalMs)) return;
    lastAttemptAt = t; // на момент ПОПЫТКИ, а не успеха: сбои не должны превращаться в частые повторы
    inFlight = true;
    try {
      await send(buildPayload(pos, t));
      if (running) set('ok');
    } catch (e) {
      if (!running) return;
      if (e && e.code === 'no_active_route') set('no_route');
      else if (e && e.status === 401) halt('idle'); // приложение само уведёт на экран входа; не мешаем
      else if (e && e.status === 422) set('unavailable'); // сервер счёл точку негодной (неточная, 0/0…); ждём следующую
      else set('error');
    } finally {
      inFlight = false;
    }
  }

  function onError(err) {
    if (!running) return;
    if (err && err.code === 1) halt('denied'); // PERMISSION_DENIED: настаивать бессмысленно и навязчиво
    else set('unavailable'); // POSITION_UNAVAILABLE / TIMEOUT: браузер сам продолжит попытки
  }

  return {
    start() {
      if (running) return;
      if (!geolocation) {
        set('unsupported');
        return;
      }
      running = true;
      lastAttemptAt = null;
      set('waiting');
      try {
        watchId = geolocation.watchPosition(onFix, onError, GEO_OPTIONS);
      } catch (e) {
        halt('unsupported');
      }
    },
    stop() {
      clear();
      set('idle');
    },
    state: () => state,
  };
}
