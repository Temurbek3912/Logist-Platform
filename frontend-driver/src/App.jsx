import { useCallback, useEffect, useRef, useState } from 'react';
import TopBar from './components/TopBar.jsx';
import DriverGate from './components/DriverGate.jsx';
import RtoAlert from './components/RtoAlert.jsx';
import RtoCard from './components/RtoCard.jsx';
import NextStopCard from './components/NextStopCard.jsx';
import StopList from './components/StopList.jsx';
import RefuelButton from './components/RefuelButton.jsx';
import FailSheet from './components/FailSheet.jsx';
import SyncBar from './components/SyncBar.jsx';
import SignOutConfirm from './components/SignOutConfirm.jsx';
import PositionStatus from './components/PositionStatus.jsx';
import { createPositionReporter } from './positionReporter.js';
import { api, clearSession, getSession, sessionExpiredOnLoad, setUnauthorizedHandler } from './api.js';
import { useLanguage } from './i18n/LanguageContext.jsx';
import { applyPendingToRoute, applyPendingToRto } from './overlay.js';
import { browserStorage, handlers, queue } from './sync.js';
import { clearSnapshot, loadSnapshot, pruneSnapshot, saveSnapshot } from './snapshot.js';
import {
  describeError, describeQueueItem, failedCount, formatDuration, liveRto, nextStopOf, readAccessCodeFromUrl,
  stopLabel, stripAccessCodeFromUrl, willSkipDelivery,
} from './utils.js';

const POLL_MS = 30000; // как часто перечитываем рейс и счётчик РТО
const TICK_MS = 5000; // как часто доплюсовываем время к живому счётчику между опросами
// После любого действия следующее нажатие игнорируется на это время. Экран реагирует МГНОВЕННО (наложение
// очереди), и второй тап по тому же месту пришёлся бы уже на СЛЕДУЮЩУЮ остановку или на другую кнопку
// РТО (после «Перерыв» на том же месте появляется «Закончить перерыв»). Кнопки на это время серые.
const TAP_GUARD_MS = 800;

// Состав очереди одной строкой — чтобы отличить настоящее изменение (добавили/отправили/убрали действие)
// от простого учёта неудачной попытки: во втором случае onChange тоже вызывается, а состав тот же.
const queueSignature = (items) => items.map((i) => i.id).join(',');

// Одноразовое определение геопозиции — для «Срочной АЗС». Любой отказ
// (нет API, пользователь не разрешил, таймаут) сводится к одной ошибке:
// водителю важно «позиция не определилась», а не причина.
function getPosition() {
  return new Promise((resolve, reject) => {
    const fail = () => reject(Object.assign(new Error('geolocation'), { geo: true }));
    if (typeof navigator === 'undefined' || !navigator.geolocation) return fail();
    navigator.geolocation.getCurrentPosition(
      (pos) => resolve({ lat: pos.coords.latitude, lon: pos.coords.longitude }),
      fail,
      { enableHighAccuracy: true, timeout: 10000, maximumAge: 30000 },
    );
    return undefined;
  });
}

function useNow(intervalMs, enabled) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!enabled) return undefined;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs, enabled]);
  return now;
}

export default function App() {
  const { t, lang } = useLanguage();
  // Вошедший водитель: из сохранённой сессии (api.js) или null — тогда экран входа.
  const [driverId, setDriverId] = useState(() => (getSession() ? getSession().driverId : null));
  // Последний рейс с сервера, сохранённый на телефоне (snapshot.js): приложение, открытое без связи, показывает
  // его сразу, а не пустой экран. Читается один раз при открытии; дальше состояние ведёт refresh().
  const [snapshot] = useState(() => {
    const s = getSession();
    return s ? loadSnapshot(browserStorage, s.driverId) : null;
  });
  // undefined — ещё грузим; null — у водителя нет рейса; объект — есть.
  const [route, setRoute] = useState(snapshot ? snapshot.route : undefined);
  const [rtoRaw, setRtoRaw] = useState(snapshot ? snapshot.rto : null);
  const [fetchedAt, setFetchedAt] = useState(snapshot ? snapshot.fetchedAt : () => Date.now());
  // Ошибки хранятся как объекты, а не как готовый текст: перевод делается
  // при показе, поэтому смена языка меняет и уже показанное сообщение.
  const [loadError, setLoadError] = useState(null);
  const [notice, setNotice] = useState(null); // {kind:'success'|'error', key,params | error}
  // Если сессия была, но истекла, пока приложение было закрыто, экран входа скажет об этом.
  const [gateError, setGateError] = useState(() => (sessionExpiredOnLoad() ? { code: 'token_expired' } : null));
  const [checking, setChecking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [working, setWorking] = useState(null); // 'locating' | 'searching' | null
  // Остановка, для которой открыто окно «Не получилось» (null — закрыто).
  const [failing, setFailing] = useState(null);
  const busyRef = useRef(false); // защита от двойного тапа: state обновляется позже, чем приходит второй клик
  // Очередь неотправленных действий (офлайн-режим). Источник истины — queue (sync.js), здесь копия для показа.
  const [pending, setPending] = useState(() => queue.items());
  const [posState, setPosState] = useState('idle'); // состояние передачи позиции (positionReporter.js)
  const [rejected, setRejected] = useState([]); // действия, которые сервер не принял: {id, item, err, label}
  const [cooling, setCooling] = useState(false); // «остывание» после действия (TAP_GUARD_MS)
  const [signingOut, setSigningOut] = useState(false); // открыт вопрос «выйти и потерять N действий?»
  const lastActionRef = useRef(0);
  const coolTimerRef = useRef(null);
  const routeRef = useRef(undefined); // последний рейс — для подписи отказанных действий
  const refreshRef = useRef(() => {}); // свежий refresh для колбэков очереди (они подставляются один раз)
  // Счётчик изменений состава очереди. Сравнивать состав «до и после» запроса НЕЛЬЗЯ: действие могло и
  // появиться, и уйти за время запроса — состав снова пуст, а ответ сервера при этом УСТАРЕЛ (он пришёл
  // о состоянии до отметки) и откатил бы экран назад. Счётчик растёт при любом изменении состава.
  const queueVersionRef = useRef(0);
  // Действия, которые УЖЕ дошли до сервера, но ещё не видны в снимке сервера на экране. Когда очередь
  // опустела, `route` в состоянии — по-прежнему СТАРЫЙ снимок (до отметки), новый приходит через
  // refresh(). Без этого списка на этот промежуток экран «мигнул бы» назад к состоянию до нажатия.
  // Они остаются в наложении, пока не придёт снимок, снятый ПОСЛЕ их отправки (см. refresh).
  // Истина — в ref (колбэки очереди читают её синхронно), в state — копия для показа.
  const sentRef = useRef([]);
  const [sentItems, setSentItems] = useState([]);
  const queueSigRef = useRef(queueSignature(queue.items()));

  const now = useNow(TICK_MS, Boolean(driverId));

  useEffect(() => {
    if (typeof document !== 'undefined') document.documentElement.lang = lang;
  }, [lang]);

  const signOut = useCallback((error = null) => {
    clearSession();
    // Ручной выход (без ошибки) стирает и снимок рейса: на телефоне не остаётся адресов и клиентов. «Сессия
    // истекла» (с ошибкой) его оставляет: тот же водитель войдёт снова, а чужому он не покажется (loadSnapshot).
    if (error === null) clearSnapshot(browserStorage);
    setDriverId(null);
    setRoute(undefined);
    setRtoRaw(null);
    setNotice(null);
    setLoadError(null);
    setFailing(null);
    setSigningOut(false);
    sentRef.current = [];
    setSentItems([]);
    setGateError(error);
    // Очередь здесь НЕ трогаем: сюда попадает и «сессия истекла» (401), а терять из-за этого отметки нельзя —
    // после нового входа очередь продолжит отправку. Ручной «Выйти» очищает её отдельно (leaveAnyway).
  }, []);

  const refresh = useCallback(async () => {
    if (!driverId) return;
    const version = queueVersionRef.current;
    const sentAtStart = new Set(sentRef.current.map((i) => i.id)); // эти действия уже на сервере: снимок их содержит
    try {
      const [r, s] = await Promise.all([api.getRoute(driverId), api.getRtoStatus(driverId)]);
      // Пока шёл запрос, в очереди что-то поменялось (нажали кнопку или отправилось действие) — ответ
      // сервера устарел и «мигнул» бы экран назад. Выбрасываем: после отправки очереди refresh вызовется сам.
      if (queueVersionRef.current !== version) return;
      if (sentAtStart.size > 0) {
        sentRef.current = sentRef.current.filter((i) => !sentAtStart.has(i.id));
        setSentItems(sentRef.current);
      }
      const fetched = Date.now();
      setRoute(r);
      setRtoRaw(s);
      setFetchedAt(fetched);
      setLoadError(null);
      saveSnapshot(browserStorage, { driverId, route: r, rto: s, fetchedAt: fetched });
      // Сообщение «нет связи» от упавшего действия не должно пережить
      // восстановление связи: раз запрос прошёл, оно уже неправда. Прочие
      // сообщения (результат действия, «остановка уже отмечена») остаются —
      // они о том, что произошло, а не о состоянии сети.
      setNotice((n) => (n && n.error && n.error.network ? null : n));
    } catch (err) {
      if (err.code === 'driver_not_found') {
        signOut(err);
        return;
      }
      setLoadError(err); // старые данные остаются на экране — на трассе связь пропадает постоянно
    }
  }, [driverId, signOut]);

  refreshRef.current = refresh;
  routeRef.current = route;

  useEffect(() => {
    if (!driverId) return undefined;
    refresh();
    const id = setInterval(refresh, POLL_MS);
    const onVisible = () => {
      if (document.visibilityState === 'visible') refresh();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      clearInterval(id);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [driverId, refresh]);

  // Колбэки очереди. Сам движок (queue.js) о React не знает — он зовёт handlers, а мы тут подставляем
  // обработчики, меняющие состояние экрана.
  useEffect(() => {
    handlers.onChange = (items) => {
      const sig = queueSignature(items);
      if (sig !== queueSigRef.current) {
        queueSigRef.current = sig;
        queueVersionRef.current += 1;
      }
      setPending(items);
    };
    handlers.onSent = (item, response) => {
      sentRef.current = [...sentRef.current, item];
      setSentItems(sentRef.current);
      // Запрос уже доходил (ответ потерялся, и очередь повторила): сервер отвечает «уже отмечено».
      if (response && response.already_done) setNotice({ kind: 'success', key: 'notice.alreadyDone' });
      // Очередь опустела — сверяемся с сервером (а пока она не пуста, экран держится на наложении).
      if (queue.size() === 0) refreshRef.current();
    };
    handlers.onRejected = (item, err) => {
      const label = item.type === 'rto_event' ? '' : stopLabel(routeRef.current, item.sequenceNo);
      setRejected((list) => [...list, { id: item.id, item, err, label }]);
      if (queue.size() === 0) refreshRef.current();
    };
    return () => {
      handlers.onChange = () => {};
      handlers.onSent = () => {};
      handlers.onRejected = () => {};
    };
  }, []);

  // Вошёл водитель (в том числе из сохранённой сессии при открытии приложения): чужие действия на этом
  // телефоне не отправляем никогда, свои — отправляем сразу (после 401 очередь ждала нового входа).
  // Дальше очередь просыпается, когда вернулась сеть, и когда приложение снова на экране: на трассе
  // телефон часто лежит с погашенным экраном, а события «сеть вернулась» в фоне браузер может не дать.
  useEffect(() => {
    if (!driverId) return undefined;
    queue.discardForeign(driverId);
    pruneSnapshot(browserStorage, driverId);
    queue.resume();
    const kick = () => queue.kick();
    const onVisible = () => {
      if (document.visibilityState === 'visible') queue.kick();
    };
    window.addEventListener('online', kick);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.removeEventListener('online', kick);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [driverId]);

  useEffect(() => () => clearTimeout(coolTimerRef.current), []);

  // 401 на запрос с токеном (истёк срок, сменили секрет) — на экран входа с понятным сообщением.
  useEffect(() => {
    setUnauthorizedHandler((err) => signOut(err));
    return () => setUnauthorizedHandler(null);
  }, [signOut]);

  async function signIn(code) {
    setChecking(true);
    setGateError(null);
    try {
      const res = await api.login(code); // сессия сохраняется внутри; рейс подтянет refresh()
      setRoute(undefined);
      setDriverId(res.driver_id);
    } catch (err) {
      setGateError(err);
    } finally {
      setChecking(false);
    }
  }

  // Ссылка от диспетчера: https://…/?code=<код>. Код стирается из адресной строки СРАЗУ — он секрет.
  // Если водитель уже вошёл, ссылка игнорируется (чтобы сменить водителя на телефоне, нужно
  // «Выйти» и открыть ссылку снова) — иначе чужая ссылка молча перезаписала бы текущий вход.
  useEffect(() => {
    const code = readAccessCodeFromUrl(window.location.search);
    if (!code) return;
    stripAccessCodeFromUrl();
    if (!getSession()) signIn(code);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Любое действие водителя: один запрос за раз, ошибка — в баннер, и
  // после действия рейс всегда перечитывается (состояние могло разойтись:
  // диспетчер отменил рейс, соседний тап уже отметил остановку).
  async function run(action) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setNotice(null);
    try {
      await action();
    } catch (err) {
      setNotice({ kind: 'error', error: err });
    } finally {
      busyRef.current = false;
      setBusy(false);
      setWorking(null);
    }
    await refresh();
  }

  // ---- Что видит водитель: данные сервера + действия, ещё не дошедшие до сервера (overlay.js). Без
  // связи экран реагирует так же быстро, как с ней; после отправки очередь пустеет и остаётся чистый ответ.
  const mine = pending.filter((i) => i.driverId === driverId);
  // Что накладывать на снимок сервера: сначала уже отправленное (оно раньше), затем ещё не отправленное.
  const shown = [...sentItems.filter((i) => i.driverId === driverId), ...mine];
  const view = applyPendingToRoute(route, shown);
  const rtoView = applyPendingToRto(rtoRaw, fetchedAt, shown);
  const hasPending = mine.length > 0;
  const locked = busy || cooling; // кнопки серые: идёт запрос или «остывание» после действия

  const routeId = view ? view.route_id : null;

  // Позиция уходит диспетчеру, пока рейс идёт. Следим за двумя вещами — кто водитель и идёт ли рейс; от остального
  // (отметки, счётчик) эффект не перезапускается. Сервер, в свою очередь, принимает позицию только при идущем рейсе.
  const routeActive = Boolean(view && view.status === 'active');
  useEffect(() => {
    if (!driverId || !routeActive) {
      setPosState('idle');
      return undefined;
    }
    const reporter = createPositionReporter({
      geolocation: typeof navigator !== 'undefined' ? navigator.geolocation : null,
      send: (fix) => api.sendPosition(driverId, fix),
      onState: setPosState,
    });
    reporter.start();
    return () => reporter.stop();
  }, [driverId, routeActive]);

  // Любое действие остановки/РТО кладётся в очередь, а не уходит сразу: так оно не пропадёт без связи.
  // Время действия ставит сама очередь — момент нажатия, а не отправки.
  function act(action) {
    const t0 = Date.now();
    if (t0 - lastActionRef.current < TAP_GUARD_MS) return false; // двойной тап
    if (!queue.enqueue({ ...action, driverId })) {
      setNotice({ kind: 'error', key: 'sync.full' });
      return false;
    }
    lastActionRef.current = t0;
    setNotice(null);
    setCooling(true);
    clearTimeout(coolTimerRef.current);
    coolTimerRef.current = setTimeout(() => setCooling(false), TAP_GUARD_MS);
    return true;
  }

  const sendRto = (eventType) => act({ type: 'rto_event', routeId, eventType });

  const depart = () => sendRto('drive_start');

  const markDone = (stop) => act({ type: 'stop_done', routeId, sequenceNo: stop.sequence_no });

  // «Не получилось». Окно закрываем сразу при подтверждении — дальше результат виден в
  // сообщении и в списке остановок, а не в застрявшем окне. Сообщение показываем СРАЗУ (по тем же правилам,
  // что у сервера): ответа без связи может не быть часами.
  const failStop = (stop, reason) => {
    setFailing(null);
    const skipped = willSkipDelivery(view, stop);
    if (!act({ type: 'stop_fail', routeId, sequenceNo: stop.sequence_no, reason })) return;
    if (stop.stop_type === 'pickup') {
      setNotice({ kind: 'success', key: skipped ? 'notice.pickupFailedSkipped' : 'notice.pickupFailed' });
    } else {
      setNotice({ kind: 'success', key: 'notice.deliveryFailed' });
    }
  };

  // «Завершить» и «Срочная АЗС» — только при пустой очереди (кнопки в интерфейсе тоже серые; здесь страховка).
  // Иначе сервер закрыл бы рейс, не зная об отметках, и перевёл бы недоставленный заказ в «доставлен», а
  // заправка встала бы после остановки, которую сервер считает последней пройденной.
  const complete = () => queue.size() > 0 || run(async () => {
    await api.completeRoute(routeId, driverId);
    setNotice({ kind: 'success', key: 'notice.completed' });
  });

  const emergencyRefuel = () => queue.size() > 0 || run(async () => {
    try {
      setWorking('locating');
      const pos = await getPosition();
      setWorking('searching');
      const res = await api.emergencyRefuel(routeId, {
        afterSequenceNo: view.last_passed_sequence_no,
        lat: pos.lat,
        lon: pos.lon,
      });
      setNotice({
        kind: 'success', key: 'refuel.done', params: { station: res.station_name, min: res.detour_min },
      });
    } catch (err) {
      if (err.geo) setNotice({ kind: 'error', key: 'refuel.noGeo' });
      else if (err.network) setNotice({ kind: 'error', error: err });
      else setNotice({ kind: 'error', key: 'refuel.failed' }); // 422: на маршруте не нашлось подходящей АЗС
    }
  });

  const rto = liveRto(rtoView.rto, rtoView.fetchedAt, now);

  // Выход. С неотправленными действиями — сначала вопрос: выход очищает очередь, и они пропадут насовсем.
  const requestSignOut = () => {
    if (queue.size() > 0) setSigningOut(true);
    else signOut();
  };
  const leaveAnyway = () => {
    queue.clear();
    setRejected([]);
    signOut();
  };
  const dismissRejected = (id) => setRejected((list) => list.filter((r) => r.id !== id));
  const rejectedLines = rejected
    .filter((r) => r.item.driverId === driverId)
    .map((r) => ({
      id: r.id,
      text: t('sync.rejected', { what: describeQueueItem(r.item, r.label, t), reason: describeError(r.err, t) }),
    }));

  function noticeText(n) {
    if (n.error) return describeError(n.error, t);
    return t(n.key, n.params);
  }

  // ---------------------------------------------------------------- экран входа
  if (!driverId) {
    return (
      <div className="app-shell">
        <TopBar />
        <DriverGate
          onSubmit={signIn}
          checking={checking}
          error={gateError ? describeError(gateError, t) : null}
        />
      </div>
    );
  }

  // ---------------------------------------------------------------- основной экран
  const next = view ? nextStopOf(view) : null;
  const active = view && view.status === 'active';
  const planned = view && view.status === 'planned';

  let primary = null;
  if (planned) {
    primary = { label: t('action.depart'), onClick: depart };
  } else if (active && next) {
    primary = { label: t(`action.done.${next.stop_type}`), onClick: () => markDone(next) };
  } else if (active && view.all_done) {
    const failed = failedCount(view);
    primary = {
      label: t('action.complete'),
      onClick: complete,
      // Пока очередь не ушла, рейс закрывать нельзя (см. complete) — и кнопка говорит почему.
      blocked: hasPending,
      hint: hasPending
        ? t('sync.blocked.complete')
        : (failed > 0 ? t('action.completeHintFailed', { n: failed }) : t('action.completeHint')),
    };
  }

  return (
    <div className={`app-shell${primary ? ' has-action-bar' : ''}`}>
      <TopBar onSignOut={requestSignOut} />

      {signingOut && hasPending && (
        <SignOutConfirm pending={mine.length} onStay={() => setSigningOut(false)} onLeave={leaveAnyway} />
      )}

      <SyncBar
        pending={mine.length}
        persistent={queue.isPersistent()}
        rejected={rejectedLines}
        onSendNow={() => queue.kick()}
        onDismiss={dismissRejected}
      />

      {/* При потере связи падают и действие (notice), и следующее за ним
          обновление (loadError) — два одинаковых красных сообщения подряд.
          Оставляем одно, то, что с кнопкой «Обновить». */}
      {notice && !(notice.error && notice.error.network && loadError && loadError.network) && (
        <div className={`message ${notice.kind}`} role={notice.kind === 'error' ? 'alert' : 'status'}>
          <span>{noticeText(notice)}</span>
          <button type="button" className="link-btn" onClick={() => setNotice(null)} aria-label={t('common.close')}>
            ×
          </button>
        </div>
      )}
      {loadError && (
        <div className="message error" role="alert">
          <span>{describeError(loadError, t)}</span>
          <button type="button" className="link-btn" onClick={refresh}>{t('common.refresh')}</button>
        </div>
      )}

      {view && <RtoAlert rto={rto} />}

      {view === undefined && !loadError && <div className="card muted">{t('common.loading')}</div>}

      {view === null && (
        <section className="card empty">
          <h1 className="card-title">{t('trip.noRoute')}</h1>
          <p className="muted">{t('trip.noRouteHint')}</p>
          <button type="button" className="btn-secondary" onClick={refresh}>{t('common.refresh')}</button>
        </section>
      )}

      {view && (
        <>
          <section className="card trip-head">
            <div className="card-head">
              <h1 className="plate">{view.plate_number}</h1>
              <span className={`state-pill route-${view.status}`}>{t(`trip.status.${view.status}`)}</span>
            </div>
            <p className="muted">
              {t('trip.summary', {
                km: Math.round(view.total_distance_km),
                dur: formatDuration(view.total_duration_min, t),
              })}
            </p>
          </section>

          {/* Порядок — по важности «прямо сейчас»: куда ехать, потом счётчик. */}
          <NextStopCard
            stop={next}
            stops={view.stops}
            routeStatus={view.status}
            busy={locked}
            onFail={next ? () => setFailing(next) : null}
          />

          <RtoCard rto={rto} routeStatus={view.status} busy={locked} onEvent={sendRto} />

          <PositionStatus state={posState} />

          {active && (
            <RefuelButton busy={busy} blocked={hasPending} working={working} onConfirm={emergencyRefuel} />
          )}

          <StopList route={view} />
        </>
      )}

      {failing && (
        <FailSheet
          stopType={failing.stop_type}
          busy={locked}
          onCancel={() => setFailing(null)}
          onConfirm={(reason) => failStop(failing, reason)}
        />
      )}

      {primary && (
        <div className="action-bar">
          {primary.hint && <p className="action-hint">{primary.hint}</p>}
          <button type="button" className="btn-primary big" disabled={locked || primary.blocked} onClick={primary.onClick}>
            {busy && !working ? t('action.busy') : primary.label}
          </button>
        </div>
      )}
    </div>
  );
}
