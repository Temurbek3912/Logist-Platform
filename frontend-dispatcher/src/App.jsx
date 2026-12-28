import { useEffect, useMemo, useRef, useState } from 'react';
import TopBar from './components/TopBar.jsx';
import StatsStrip from './components/StatsStrip.jsx';
import OrdersPanel from './components/OrdersPanel.jsx';
import RoutePanel from './components/RoutePanel.jsx';
import FleetPanel from './components/FleetPanel.jsx';
import AlertsPanel from './components/AlertsPanel.jsx';
import LoginGate from './components/LoginGate.jsx';
import ChangePasswordDialog from './components/ChangePasswordDialog.jsx';
import AccountsView from './components/AccountsView.jsx';
import { noticeForUnauthorized } from './accountErrors.js';
import PositionsView from './components/PositionsView.jsx';
import ReportsView from './components/ReportsView.jsx';
import { api, getAuthToken, setAuthToken, setUnauthorizedHandler } from './api.js';
import { mergePlanResults } from './utils.js';
import { useLanguage } from './i18n/LanguageContext.jsx';
import { DEMO_VEHICLES, DEMO_DRIVERS, getDemoOrders, getDemoPlanResult } from './demoData.js';

// Как часто перечитываем заказы, пока вкладка видна (см. эффект рядом с loadData).
const ORDERS_POLL_MS = 30000;

// Сообщение для экрана входа, переживающее перезагрузку страницы («сессия истекла» и т.п.).
const AUTH_NOTICE_KEY = 'logist-auth-notice';

function takeAuthNotice() {
  try {
    const value = sessionStorage.getItem(AUTH_NOTICE_KEY);
    sessionStorage.removeItem(AUTH_NOTICE_KEY);
    return value;
  } catch (e) {
    return null;
  }
}

function useTheme() {
  const [theme, setTheme] = useState(() => {
    try {
      return localStorage.getItem('logist-theme') || null;
    } catch (e) {
      return null;
    }
  });

  useEffect(() => {
    if (theme) document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  const toggle = () => {
    const isDark = theme === 'dark' || (!theme && window.matchMedia('(prefers-color-scheme: dark)').matches);
    const next = isDark ? 'light' : 'dark';
    setTheme(next);
    try { localStorage.setItem('logist-theme', next); } catch (e) { /* приватный режим/квота — не критично */ }
  };

  return [theme || (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'), toggle];
}

function useEffort() {
  const [effort, setEffortState] = useState(() => {
    try {
      return localStorage.getItem('logist-effort') || 'balanced';
    } catch (e) {
      return 'balanced';
    }
  });

  function setEffort(next) {
    setEffortState(next);
    try { localStorage.setItem('logist-effort', next); } catch (e) { /* приватный режим/квота — не критично */ }
  }

  return [effort, setEffort];
}

export default function App() {
  const [theme, toggleTheme] = useTheme();
  const [effort, setEffort] = useEffort();
  const { t, lang } = useLanguage();

  const [orders, setOrders] = useState([]);
  const [vehicles, setVehicles] = useState([]);
  const [drivers, setDrivers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [usingDemoData, setUsingDemoData] = useState(false);
  // Раздел интерфейса: 'plan' — планирование (доска из трёх панелей), 'reports' — отчёты по рейсам, 'positions' — где
  // водители сейчас (последняя позиция, без истории). Состояние доски
  // (выбранные заказы и машины, построенные маршруты) живёт здесь, в App, поэтому при переключении не теряется.
  const [view, setView] = useState('plan');

  const [selectedOrderIds, setSelectedOrderIds] = useState(() => new Set());
  // Несколько машин сразу — backend реально решает VRP на весь этот набор
  // одним вызовом (см. app/routers/optimization.py: vehicle_driver_pairs —
  // список, а не одна пара), поэтому ограничивать интерфейс одной машиной
  // было упущенной возможностью, а не соответствием backend.
  const [selectedVehicleIds, setSelectedVehicleIds] = useState(() => new Set());
  // { [vehicleId]: driverId } — у каждой выбранной машины свой водитель.
  const [driverAssignments, setDriverAssignments] = useState({});

  const [planning, setPlanning] = useState(false);
  const [planResult, setPlanResult] = useState(null);
  const [planError, setPlanError] = useState(null);

  // «Изменить состав» маршрута (перестроение на месте — см. handleRebuildRoute).
  const [editingRoute, setEditingRoute] = useState(null);
  const [rebuilding, setRebuilding] = useState(false);
  const [rebuildError, setRebuildError] = useState(null);
  // Если демо-план уже построен, а пользователь переключил язык — знак,
  // что planResult нужно пересобрать на новом языке (см. useEffect ниже).
  const [demoRouteBuilt, setDemoRouteBuilt] = useState(false);

  // Вход. authed — «экран входа пройден»: есть токен ЛИБО открыт демо-режим без сервера.
  // Токен хранится в sessionStorage (см. api.js) — закрыли окно, вышли.
  const [authed, setAuthed] = useState(() => Boolean(getAuthToken()));
  const [authNotice] = useState(takeAuthNotice);
  // Кто вошёл ({login, full_name, is_admin}) — от него зависят вкладка «Учётные записи» и имя в шапке.
  const [account, setAccount] = useState(null);
  const [pwOpen, setPwOpen] = useState(false);
  const demoEntered = useRef(false);

  async function loadData() {
    setLoading(true);
    setLoadError(null);
    try {
      const [ordersRes, vehiclesRes, driversRes] = await Promise.all([
        api.getOrders(),
        api.getVehicles(),
        api.getDrivers(),
      ]);
      setOrders(ordersRes);
      setVehicles(vehiclesRes);
      setDrivers(driversRes);
      setUsingDemoData(false);
      restorePlannedRoutes(); // не ждём: ошибка здесь не должна включать демо-режим
    } catch (e) {
      // 401 — не «backend недоступен», а «вход истёк»: api.js уже запустил выход на экран
      // входа. Подменять настоящие данные демо-данными здесь нельзя — пользователь принял бы
      // выдуманные заказы за свои.
      if (e.status === 401) return;
      // Backend недоступен (не запущен docker compose, нет сети и т.п.) —
      // показываем интерфейс на демо-данных, а не пустой экран с ошибкой.
      setOrders(getDemoOrders(t));
      setVehicles(DEMO_VEHICLES);
      setDrivers(DEMO_DRIVERS);
      setUsingDemoData(true);
    } finally {
      setLoading(false);
    }
  }

  // Построенные, но не начатые маршруты хранятся на backend и переживают
  // перезагрузку страницы — без этого заказы со статусом «запланирован»
  // оставались бы без видимого маршрута и без способа его отменить. Уже
  // показанный результат (со всеми предупреждениями свежего плана) не
  // затираем.
  // Построенные маршруты хранятся на backend и переживают перезагрузку
  // страницы — без этого заказы со статусом «запланирован»/«в пути»
  // оставались бы без видимого маршрута. Читаем и 'planned', и 'active':
  // маршрут, который водитель уже начал (см. drive_start в
  // app/routers/rto.py на backend — в этом интерфейсе кнопки для этого
  // нет, событие пишет будущее приложение водителя), пропал бы из виду
  // после перезагрузки, если бы мы спрашивали только 'planned'. Уже
  // показанный результат (со всеми предупреждениями свежего плана) не
  // затираем. Учтите: это разовое чтение при загрузке страницы — если
  // маршрут станет активным уже ПОСЛЕ того как диспетчер открыл страницу,
  // кнопки «Отменить»/«Изменить состав» для него погаснут только при
  // следующей перезагрузке, не мгновенно (в интерфейсе нет live-обновлений
  // ни для чего другого тоже).
  async function restorePlannedRoutes() {
    try {
      const [planned, active] = await Promise.all([
        api.listRoutes('planned'),
        api.listRoutes('active'),
      ]);
      const routes = [...active, ...planned];
      if (routes.length > 0) {
        setPlanResult((prev) => prev ?? { routes, dropped_order_ids: [] });
      }
    } catch (e) {
      // Старый backend без GET /routes — просто не показываем.
    }
  }

  // Перечитывает заказы: после построения/отмены маршрута их статусы
  // меняются на backend, а локальный список без этого оставался бы
  // устаревшим («новый» у заказа, который уже в маршруте, — и кнопки
  // «изменить/удалить», на которые backend ответил бы 409).
  async function refreshOrders() {
    try {
      const fresh = await api.getOrders();
      setOrders(fresh);
      const stillNew = new Set(fresh.filter((o) => o.status === 'new').map((o) => o.id));
      setSelectedOrderIds((prev) => new Set([...prev].filter((id) => stillNew.has(id))));
    } catch (e) {
      // Список останется прежним; следующая загрузка покажет ошибку, если она настоящая.
    }
  }

  // 401 на запрос с токеном (истёк срок) — возвращаем на экран входа. Перезагрузка страницы, а не
  // «сбросить состояние вручную»: так из памяти гарантированно уходят заказы и маршруты
  // прежнего сеанса, и ничего не остаётся показанным человеку, который войдёт следующим.
  useEffect(() => {
    setUnauthorizedHandler((error) => {
      try { sessionStorage.setItem(AUTH_NOTICE_KEY, noticeForUnauthorized(error)); } catch (e) { /* не критично */ }
      setAuthToken(null);
      window.location.reload();
    });
    return () => setUnauthorizedHandler(null);
  }, []);

  // Данные грузим только после входа (и не в демо-режиме, где грузить нечего).
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (authed && !demoEntered.current) loadData(); }, [authed]);

  // Заказы меняются без участия диспетчера: водитель отмечает доставку и «не удалось
  // доставить» (заказ становится 'failed'), и без обновления диспетчер узнал бы об этом
  // только после перезагрузки страницы. Поэтому перечитываем список раз в ORDERS_POLL_MS,
  // пока вкладка видна. НЕ делаем этого: на демо-данных (читать нечего), во время
  // редактирования состава маршрута (refreshOrders снимает выбор с не-новых заказов, а в
  // этом режиме выбранные заказы как раз 'planned' — опрос стёр бы набор посреди правки),
  // и пока идёт первая загрузка. Машины и водители по-прежнему обновляются только при
  // загрузке страницы — live-обновлений для них нет.
  useEffect(() => {
    if (!authed || usingDemoData || loading || editingRoute) return undefined;
    const id = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState !== 'visible') return;
      refreshOrders();
    }, ORDERS_POLL_MS);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authed, usingDemoData, loading, editingRoute]);

  // Демо-данные (в отличие от реальных, полученных от backend) — часть
  // показа интерфейса, а не чужой ввод (см. src/demoData.js), поэтому при
  // смене языка на демо-данных пересобираем подписи на лету — иначе
  // человек переключил язык, а заказы/маршрут остались на старом.
  useEffect(() => {
    if (!usingDemoData) return;
    setOrders(getDemoOrders(t));
    if (demoRouteBuilt) setPlanResult(getDemoPlanResult(t, Array.from(selectedVehicleIds)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lang, usingDemoData]);

  const ordersById = useMemo(() => {
    const map = {};
    orders.forEach((o) => { map[o.id] = o; });
    return map;
  }, [orders]);

  const stats = useMemo(() => ({
    activeOrders: orders.filter((o) => o.status === 'new').length,
    plannedOrders: orders.filter((o) => o.status === 'planned').length,
    vehiclesOnRoute: vehicles.filter((v) => v.status === 'on_route').length,
    vehiclesTotal: vehicles.length,
    warnings: (planResult?.rto_warnings?.length || 0)
      + (planResult?.dropped_order_ids?.length || 0)
      + (planResult?.packing_warnings?.length || 0)
      + (planResult?.weather_warnings?.length || 0),
    fuelStopsToday: planResult?.fuel_stops_inserted?.filter((f) => !f.error).length || 0,
  }), [orders, vehicles, planResult]);

  // Машины/водители, уже занятые каким-то другим текущим маршрутом
  // (`planResult` содержит только незавершённые маршруты — см.
  // restorePlannedRoutes/handleBuild/handleRebuildRoute) — backend всё
  // равно отклонит повторный выбор с 409 (см. plan_routes на backend), но
  // без этого дispatcher вообще не видел бы, что машина занята, до самого
  // клика «Построить маршруты».
  const committedVehicleIds = useMemo(
    () => new Set((planResult?.routes || []).map((r) => r.vehicle_id)),
    [planResult],
  );
  const committedDriverIds = useMemo(
    () => new Set((planResult?.routes || []).map((r) => r.driver_id)),
    [planResult],
  );

  function toggleOrder(id) {
    setSelectedOrderIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }

  function toggleVehicle(id) {
    setSelectedVehicleIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }

  function assignDriver(vehicleId, driverId) {
    setDriverAssignments((prev) => ({ ...prev, [vehicleId]: driverId }));
  }

  // CRUD (создание) — POST /orders, /vehicles, /drivers в backend
  // существовали с самого начала и уже вызывались из api.js, только не
  // было экрана (см. OrderForm.jsx/VehicleForm.jsx/DriverForm.jsx).
  // Backend возвращает созданный объект целиком — добавляем его в
  // начало локального списка сразу, без полной перезагрузки orders/
  // vehicles/drivers.
  async function handleCreateOrder(payload) {
    const created = await api.createOrder(payload);
    setOrders((prev) => [created, ...prev]);
  }

  async function handleCreateVehicle(payload) {
    const created = await api.createVehicle(payload);
    setVehicles((prev) => [created, ...prev]);
  }

  async function handleCreateDriver(payload) {
    const created = await api.createDriver(payload);
    setDrivers((prev) => [created, ...prev]);
  }

  // Редактирование и удаление. PATCH возвращает обновлённый объект целиком
  // — подменяем им запись в списке. При удалении убираем запись и все
  // ссылки на неё в выборе/назначениях. 404 при удалении значит «уже
  // удалено кем-то ещё» — для диспетчера результат тот же, поэтому тоже
  // убираем запись из списка, а не показываем ошибку.
  const swapById = (list, updated) => list.map((x) => (x.id === updated.id ? updated : x));

  function forgetSelection(setter, id) {
    setter((prev) => {
      if (!prev.has(id)) return prev;
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
  }

  async function deleteQuietly(call) {
    try {
      await call();
    } catch (e) {
      if (e.status !== 404) throw e;
    }
  }

  async function handleUpdateOrder(id, changes) {
    const updated = await api.updateOrder(id, changes);
    setOrders((prev) => swapById(prev, updated));
  }

  // Недоставленный заказ → обратно в очередь. Ответ backend — заказ целиком (уже 'new'),
  // подменяем им запись. 404 — заказа больше нет (убрали из списка); 409 — его статус уже
  // изменился (например, вернул другой диспетчер): перечитываем список — строка тут же
  // перерисуется с актуальным статусом, и это лучше текста ошибки (блок «недоставлен» с
  // сообщением к тому моменту уже размонтирован, показывать его было бы некому).
  async function handleRequeueOrder(id) {
    try {
      const updated = await api.requeueOrder(id);
      setOrders((prev) => swapById(prev, updated));
    } catch (e) {
      if (e.status === 404) {
        setOrders((prev) => prev.filter((o) => o.id !== id));
        return;
      }
      if (e.status === 409) {
        await refreshOrders();
        return;
      }
      throw e;
    }
  }

  async function handleDeleteOrder(id) {
    await deleteQuietly(() => api.deleteOrder(id));
    setOrders((prev) => prev.filter((o) => o.id !== id));
    forgetSelection(setSelectedOrderIds, id);
  }

  async function handleUpdateVehicle(id, changes) {
    const updated = await api.updateVehicle(id, changes);
    setVehicles((prev) => swapById(prev, updated));
    // Машина в ремонте не участвует в планировании — снимаем выбор.
    if (updated.status === 'maintenance') forgetSelection(setSelectedVehicleIds, id);
  }

  async function handleDeleteVehicle(id) {
    await deleteQuietly(() => api.deleteVehicle(id));
    setVehicles((prev) => prev.filter((v) => v.id !== id));
    forgetSelection(setSelectedVehicleIds, id);
    setDriverAssignments((prev) => {
      const { [id]: _removed, ...rest } = prev;
      return rest;
    });
  }

  async function handleLogin(login, password) {
    const res = await api.login(login, password); // токен сохраняется внутри; ошибки разбирает экран входа
    setAccount({ login: res.login, full_name: res.full_name, is_admin: Boolean(res.is_admin) });
    setAuthed(true);
  }

  // После перезагрузки страницы токен в sessionStorage уже есть, а кто это — нет: спрашиваем сервер. Ошибку не
  // показываем: без ответа нет только имени и вкладки администратора, а 401 обработает общий обработчик.
  useEffect(() => {
    if (!authed || demoEntered.current || account) return;
    let cancelled = false;
    api.getMe().then((me) => { if (!cancelled) setAccount(me); }).catch(() => {});
    return () => { cancelled = true; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authed]);

  // Демо без сервера — только с экрана входа и только когда сервер НЕДОСТУПЕН (не при неверном
  // пароле): так без backend, как и раньше, можно посмотреть интерфейс на выдуманных данных.
  function enterDemo() {
    demoEntered.current = true;
    setOrders(getDemoOrders(t));
    setVehicles(DEMO_VEHICLES);
    setDrivers(DEMO_DRIVERS);
    setUsingDemoData(true);
    setLoading(false);
    setAuthed(true);
  }

  function logout() {
    setAuthToken(null);
    window.location.reload(); // см. комментарий у обработчика 401: чистая память вместо ручного сброса
  }

  async function handleIssueDriverCode(id) {
    const res = await api.issueDriverAccessCode(id);
    setDrivers((prev) => prev.map((d) => (d.id === id ? { ...d, access_code_issued_at: res.issued_at } : d)));
    return res;
  }

  async function handleRevokeDriverCode(id) {
    await api.revokeDriverAccessCode(id);
    setDrivers((prev) => prev.map((d) => (d.id === id ? { ...d, access_code_issued_at: null } : d)));
  }

  async function handleUpdateDriver(id, changes) {
    const updated = await api.updateDriver(id, changes);
    setDrivers((prev) => swapById(prev, updated));
  }

  async function handleDeleteDriver(id) {
    await deleteQuietly(() => api.deleteDriver(id));
    setDrivers((prev) => prev.filter((d) => d.id !== id));
    setDriverAssignments((prev) => Object.fromEntries(
      Object.entries(prev).filter(([, driverId]) => driverId !== id),
    ));
  }

  // Кнопка «Срочная АЗС» (RoutePanel.jsx::EmergencyFuelForm) — backend
  // возвращает только новую точку и объезд в минутах, не весь маршрут
  // (см. app/routers/fuel.py), поэтому следом перечитываем маршрут
  // целиком через GET /routes/{id} и подменяем его в planResult, чтобы
  // таймлайн сразу отразил вставленную остановку.
  async function handleEmergencyRefuel(routeId, payload) {
    const result = await api.emergencyRefuel(routeId, payload);
    const updatedRoute = await api.getRoute(routeId);
    setPlanResult((prev) => ({
      ...prev,
      routes: prev.routes.map((r) => (r.route_id === routeId ? updatedRoute : r)),
    }));
    return result;
  }

  // Убирает маршрут (и его предупреждения) из показанного результата —
  // общая часть отмены и перестроения (см. ниже): в обоих случаях маршрут
  // на backend уже удалён, разница только в том, что происходит дальше.
  function removeRouteFromPlanResult(routeId) {
    setPlanResult((prev) => {
      if (!prev) return prev;
      const routes = prev.routes.filter((r) => r.route_id !== routeId);
      if (routes.length === 0) return null;
      const keep = (w) => w.route_id !== routeId;
      return {
        ...prev,
        routes,
        rto_warnings: prev.rto_warnings?.filter(keep),
        fuel_stops_inserted: prev.fuel_stops_inserted?.filter(keep),
        packing_warnings: prev.packing_warnings?.filter(keep),
        weather_warnings: prev.weather_warnings?.filter(keep),
      };
    });
  }

  function markOrdersNew(ids) {
    if (ids.length === 0) return;
    const back = new Set(ids);
    setOrders((prev) => prev.map((o) => (back.has(o.id) ? { ...o, status: 'new' } : o)));
  }

  // Отмена маршрута: убираем его из показанного результата, заказы
  // возвращаем в «новые». 404 значит «уже отменён кем-то ещё» — для
  // диспетчера результат тот же, поэтому вместо ошибки просто перечитываем
  // заказы (а не пытаемся их пометить вручную — неизвестно, в каком именно
  // статусе они оказались).
  async function handleCancelRoute(routeId) {
    let released = [];
    try {
      ({ released_order_ids: released } = await api.cancelRoute(routeId));
    } catch (e) {
      if (e.status !== 404) throw e;
      await refreshOrders();
    }
    removeRouteFromPlanResult(routeId);
    markOrdersNew(released);
  }

  // «Изменить состав» — предвыбирает заказы, уже едущие в этом маршруте
  // (плюс диспетчер может добавить к ним ещё и обычные «новые»), и
  // запоминает пару машина+водитель, для которой будет пересчитан маршрут.
  function handleEditRoute(route) {
    const orderIds = [...new Set(
      route.stops.map((s) => s.order_id).filter(Boolean),
    )];
    setSelectedOrderIds(new Set(orderIds));
    setEditingRoute({ routeId: route.route_id, vehicleId: route.vehicle_id, driverId: route.driver_id });
    setRebuildError(null);
  }

  function handleExitEditRoute() {
    setEditingRoute(null);
    setSelectedOrderIds(new Set());
    setRebuildError(null);
  }

  // «Перестроение на месте» — ОДИН запрос: POST /routes/plan с
  // replace_route_id. Backend строит новый маршрут и удаляет старый в одной
  // транзакции, поэтому при любом отказе (маршрут уже начат, заказ забрали,
  // ни один не поместился) прежний маршрут остаётся нетронутым — здесь
  // ничего откатывать не нужно, и полоса редактирования остаётся на
  // экране с причиной. Раньше это были два запроса (отмена, потом
  // построение) и между ними маршрут можно было потерять.
  async function handleRebuildRoute() {
    if (!editingRoute) return;
    if (selectedOrderIds.size === 0) {
      setRebuildError(t('route.rebuildErrorEmpty'));
      return;
    }
    setRebuilding(true);
    setRebuildError(null);

    try {
      const result = await api.planRoutes({
        order_ids: Array.from(selectedOrderIds),
        vehicle_driver_pairs: [{ vehicle_id: editingRoute.vehicleId, driver_id: editingRoute.driverId }],
        replace_route_id: editingRoute.routeId,
        optimization_effort: effort,
        enforce_rto: true,
        check_fuel: true,
        check_packing: true,
        check_weather: true,
      });
      removeRouteFromPlanResult(editingRoute.routeId);
      setPlanResult((prev) => mergePlanResults(prev, result));
      refreshOrders(); // заказы старого маршрута вернулись в очередь или вошли в новый
      setEditingRoute(null);
      setSelectedOrderIds(new Set());
    } catch (e) {
      setRebuildError(t('route.rebuildFailedKept', { message: e.message || '' }));
    } finally {
      setRebuilding(false);
    }
  }

  async function handleBuild() {
    setPlanError(null);

    if (selectedOrderIds.size === 0 || selectedVehicleIds.size === 0) {
      setPlanError(t('app.errorSelectOrderVehicle'));
      return;
    }

    setPlanning(true);

    if (usingDemoData) {
      // Нет реального backend — показываем заранее посчитанный демо-маршрут,
      // чтобы можно было оценить интерфейс целиком без docker compose.
      // Демо-план всегда один и тот же вне зависимости от того, сколько
      // машин фактически отмечено — это иллюстрация интерфейса, а не
      // настоящий VRP-решатель (которого в демо-режиме просто нет).
      setTimeout(() => {
        setPlanResult(getDemoPlanResult(t, Array.from(selectedVehicleIds)));
        setDemoRouteBuilt(true);
        setPlanning(false);
      }, 900);
      return;
    }

    const vehicleDriverPairs = Array.from(selectedVehicleIds).map((vehicleId) => ({
      vehicle_id: vehicleId,
      driver_id: driverAssignments[vehicleId],
    }));

    if (vehicleDriverPairs.some((p) => !p.driver_id)) {
      setPlanError(t('app.errorAssignDrivers'));
      setPlanning(false);
      return;
    }

    try {
      const result = await api.planRoutes({
        order_ids: Array.from(selectedOrderIds),
        vehicle_driver_pairs: vehicleDriverPairs,
        optimization_effort: effort,
        enforce_rto: true,
        check_fuel: true,
        check_packing: true,
        check_weather: true,
      });
      setPlanResult((prev) => mergePlanResults(prev, result));
      refreshOrders(); // заказы маршрута стали «запланированы» — обновляем список
    } catch (e) {
      setPlanError(e.message || t('app.errorBuildFailed'));
    } finally {
      setPlanning(false);
    }
  }

  if (!authed) {
    return (
      <div className="app">
        <TopBar theme={theme} onToggleTheme={toggleTheme} hideStatus />
        <LoginGate onSubmit={handleLogin} onDemo={enterDemo} notice={authNotice} t={t} />
      </div>
    );
  }

  return (
    <div className="app">
      <TopBar
        theme={theme}
        onToggleTheme={toggleTheme}
        apiOnline={!usingDemoData}
        onLogout={logout}
        account={usingDemoData ? null : account}
        onChangePassword={usingDemoData ? undefined : () => setPwOpen(true)}
        view={view}
        // В демо-режиме backend нет — читать отчёты не из чего, раздел не показываем.
        onViewChange={usingDemoData ? undefined : setView}
      />

      {usingDemoData && !loading && (
        <div className="offline-banner">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M12 9v4M12 17h.01M10.3 3.9L2.7 17a2 2 0 001.7 3h15.2a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" />
          </svg>
          {t('app.offlineBanner', { url: import.meta.env.VITE_API_URL || 'http://localhost:8000' })}
          <button className="retry-link" onClick={loadData}>{t('app.retryCheck')}</button>
        </div>
      )}

      {pwOpen && (
        <ChangePasswordDialog t={t} onClose={() => setPwOpen(false)} onSubmit={(current, next) => api.changePassword(current, next)} />
      )}

      {view === 'accounts' && account && account.is_admin && !usingDemoData ? (
        <AccountsView api={api} meLogin={account.login} />
      ) : view === 'reports' && !usingDemoData ? (
        <ReportsView listReports={api.listRouteReports} getReport={api.getRouteReport} />
      ) : view === 'positions' && !usingDemoData ? (
        <PositionsView listPositions={api.listPositions} />
      ) : (
      <>
      <StatsStrip stats={stats} />

      <main className="board">
        <OrdersPanel
          orders={orders}
          loading={loading}
          error={null}
          onRetry={loadData}
          selectedIds={selectedOrderIds}
          onToggle={toggleOrder}
          onCreateOrder={usingDemoData ? null : handleCreateOrder}
          onUpdateOrder={usingDemoData ? null : handleUpdateOrder}
          onDeleteOrder={usingDemoData ? null : handleDeleteOrder}
          onRequeueOrder={usingDemoData ? null : handleRequeueOrder}
          editableOrderIds={editingRoute ? selectedOrderIds : null}
        />

        <RoutePanel
          vehicles={vehicles}
          selectedVehicleCount={selectedVehicleIds.size}
          onBuild={handleBuild}
          planning={planning}
          planResult={planResult}
          planError={planError}
          ordersById={ordersById}
          onEmergencyRefuel={usingDemoData ? null : handleEmergencyRefuel}
          onCancelRoute={usingDemoData ? null : handleCancelRoute}
          onEditRoute={usingDemoData ? null : handleEditRoute}
          onExitEditRoute={handleExitEditRoute}
          onRebuildRoute={handleRebuildRoute}
          editingRoute={editingRoute}
          rebuilding={rebuilding}
          rebuildError={rebuildError}
          selectedOrderCount={selectedOrderIds.size}
          effort={effort}
          onEffortChange={setEffort}
        />

        <section>
          <FleetPanel
            vehicles={vehicles}
            loading={loading}
            error={null}
            onRetry={loadData}
            selectedIds={selectedVehicleIds}
            onToggle={toggleVehicle}
            drivers={drivers}
            driverAssignments={driverAssignments}
            onDriverChange={assignDriver}
            committedVehicleIds={committedVehicleIds}
            committedDriverIds={committedDriverIds}
            onCreateVehicle={usingDemoData ? null : handleCreateVehicle}
            onCreateDriver={usingDemoData ? null : handleCreateDriver}
            onUpdateVehicle={usingDemoData ? null : handleUpdateVehicle}
            onDeleteVehicle={usingDemoData ? null : handleDeleteVehicle}
            onUpdateDriver={usingDemoData ? null : handleUpdateDriver}
            onDeleteDriver={usingDemoData ? null : handleDeleteDriver}
            onIssueDriverCode={usingDemoData ? null : handleIssueDriverCode}
            onRevokeDriverCode={usingDemoData ? null : handleRevokeDriverCode}
            driverAppUrl={import.meta.env.VITE_DRIVER_APP_URL || ''}
          />
          <AlertsPanel planResult={planResult} />
        </section>
      </main>
      </>
      )}
    </div>
  );
}
