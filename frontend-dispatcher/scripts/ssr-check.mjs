// Прогоняет ключевые компоненты через react-dom/server на подставных
// данных — ловит реальные рантайм-ошибки в JSX/логике компонентов без
// необходимости поднимать Vite или браузер. Не проверяет App.jsx целиком
// (он трогает window/localStorage и import.meta.env — это чисто
// браузерные/Vite-специфичные вещи, которые в Node просто не существуют
// вне сборки; проверка компонентов ниже покрывает всю реальную логику
// рендеринга, включая локализацию — см. LANGS ниже).
//
// Запуск: npx tsx scripts/ssr-check.mjs
import fs from 'node:fs';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import RouteDiagram from '../src/components/RouteDiagram.jsx';
import StatsStrip from '../src/components/StatsStrip.jsx';
import OrdersPanel from '../src/components/OrdersPanel.jsx';
import FleetPanel from '../src/components/FleetPanel.jsx';
import RoutePanel from '../src/components/RoutePanel.jsx';
import AlertsPanel from '../src/components/AlertsPanel.jsx';
import TopBar from '../src/components/TopBar.jsx';
import PackingLayout from '../src/components/PackingLayout.jsx';
import OrderForm from '../src/components/OrderForm.jsx';
import VehicleForm from '../src/components/VehicleForm.jsx';
import DriverForm from '../src/components/DriverForm.jsx';
import { DEMO_VEHICLES, DEMO_DRIVERS, getDemoOrders, getDemoPlanResult } from '../src/demoData.js';
import { LanguageContext, LanguageProvider, createLanguageValue, useLanguage } from '../src/i18n/LanguageContext.jsx';
import { STRINGS, PLURALS } from '../src/i18n/translations.js';
import RowActions from '../src/components/RowActions.jsx';
import DriversList from '../src/components/DriversList.jsx';
import CancelRoute from '../src/components/CancelRoute.jsx';
import RouteEditBar from '../src/components/RouteEditBar.jsx';
import FailedOrderNote from '../src/components/FailedOrderNote.jsx';
import LoginGate from '../src/components/LoginGate.jsx';
import DriverAccessCode from '../src/components/DriverAccessCode.jsx';
import ReportList from '../src/components/ReportList.jsx';
import ReportDetail from '../src/components/ReportDetail.jsx';
import PositionsPanel from '../src/components/PositionsPanel.jsx';
import AccountsPanel from '../src/components/AccountsPanel.jsx';
import AccountsView from '../src/components/AccountsView.jsx';
import ChangePasswordDialog from '../src/components/ChangePasswordDialog.jsx';
import {
  accountErrorText, waitMinutes, auditActionText, auditDetailText, AUDIT_ACTIONS, noticeForUnauthorized,
} from '../src/accountErrors.js';
import { execFileSync } from 'node:child_process';
import os from 'node:os';
import path from 'node:path';
import {
  localInputToIso, isoToLocalInput, diffPayload, mergePlanResults, FAIL_REASON_CODES, failReasonLabel,
  formatDateTime, formatDuration, formatDeviation, verdictLabel, verdictTone, REPORT_VERDICTS,
  formatAge, freshnessLabel, safeMapUrl, POSITION_FRESHNESS,
} from '../src/utils.js';

let passed = 0;
let failed = 0;

function check(name, fn) {
  try {
    const html = fn();
    if (typeof html !== 'string' || html.length === 0) {
      throw new Error('Пустой вывод рендера');
    }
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
  if (html == null) return; // рендер уже упал — не дублируем ошибку
  // renderToStaticMarkup экранирует HTML-спецсимволы в тексте (в т.ч.
  // апостроф → &#x27;, что в узбекских строках встречается постоянно:
  // "yo'q", "qo'shildi" и т.п.) — раскодируем перед сравнением, иначе
  // сравниваем не то, что реально увидит пользователь в браузере.
  const normalized = html
    .split('&#x27;').join("'")
    .split('&quot;').join('"')
    .split('&amp;').join('&');
  const missing = substrings.filter((s) => !normalized.includes(s));
  if (missing.length > 0) {
    console.log(`FAIL ${name}: в HTML не найдено: ${missing.map((s) => `"${s}"`).join(', ')}`);
    failed++;
  } else {
    console.log(`OK   ${name} (содержит все ожидаемые строки)`);
    passed++;
  }
}

function checkRendersNothing(name, fn) {
  try {
    const html = fn();
    if (html !== '') {
      throw new Error(`ожидался пустой рендер (компонент должен вернуть null), получено: ${html.slice(0, 80)}`);
    }
    console.log(`OK   ${name} (корректно ничего не отрисовал)`);
    passed++;
  } catch (e) {
    console.log(`FAIL ${name}: ${e.message}`);
    failed++;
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

function countOccurrences(html, needle) {
  if (!html) return 0;
  return html.split(needle).length - 1;
}

// Разбивает HTML на отдельные <button ...>...</button> с заданным классом
// в атрибуте class — нужно, чтобы честно проверять "у ЭТОЙ конкретной
// кнопки есть aria-checked=true", а не просто "aria-checked=true где-то
// в HTML" (что не отличило бы активную кнопку от любой другой).
function buttonsWithClass(html, className) {
  if (!html) return [];
  return html.split('<button').slice(1)
    .map((tail) => `<button${tail.split('</button>')[0]}</button>`)
    .filter((btn) => btn.includes(className));
}

// Оборачивает элемент в LanguageContext.Provider с явно заданным языком —
// без этого компоненты используют "ru" по умолчанию (честный запасной
// вариант useLanguage(), см. src/i18n/LanguageContext.jsx), а нам нужно
// реально проверить все 3 языка, не только тот, что стоит по умолчанию.
function withLang(langValue, element) {
  return React.createElement(LanguageContext.Provider, { value: langValue }, element);
}

const LANGS = ['ru', 'uz', 'en'];
const LANG_VALUES = Object.fromEntries(LANGS.map((l) => [l, createLanguageValue(l)]));

// ===== Базовые проверки (русский — язык по умолчанию) на демо-данных =====

const RU = LANG_VALUES.ru;
const DEMO_ORDERS = getDemoOrders(RU.t);
const DEMO_PLAN_RESULT = getDemoPlanResult(RU.t);
const ordersById = Object.fromEntries(DEMO_ORDERS.map((o) => [o.id, o]));

check('RouteDiagram (пустой список)', () =>
  renderToStaticMarkup(React.createElement(RouteDiagram, { stops: [] })));

check('RouteDiagram (маршрут из демо-данных)', () =>
  renderToStaticMarkup(React.createElement(RouteDiagram, {
    stops: DEMO_PLAN_RESULT.routes[0].stops.map((s) => ({ type: s.stop_type, label: s._label, time: '08:00' })),
  })));

check('StatsStrip', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(StatsStrip, {
    stats: { activeOrders: 3, plannedOrders: 1, vehiclesOnRoute: 2, vehiclesTotal: 4, warnings: 1, fuelStopsToday: 1 },
  }))));

check('TopBar (онлайн)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(TopBar, { theme: 'light', onToggleTheme: () => {}, apiOnline: true }))));

check('TopBar (демо-режим)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(TopBar, { theme: 'dark', onToggleTheme: () => {}, apiOnline: false }))));

check('OrdersPanel (обычный список)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(OrdersPanel, {
    orders: DEMO_ORDERS, loading: false, error: null, onRetry: () => {},
    selectedIds: new Set([DEMO_ORDERS[0].id]), onToggle: () => {},
  }))));

check('OrdersPanel (состояние загрузки)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(OrdersPanel, {
    orders: [], loading: true, error: null, onRetry: () => {},
    selectedIds: new Set(), onToggle: () => {},
  }))));

check('OrdersPanel (состояние ошибки)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(OrdersPanel, {
    orders: [], loading: false, error: 'boom', onRetry: () => {},
    selectedIds: new Set(), onToggle: () => {},
  }))));

check('FleetPanel', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(FleetPanel, {
    vehicles: DEMO_VEHICLES, loading: false, error: null, onRetry: () => {},
    selectedIds: new Set([DEMO_VEHICLES[0].id]), onToggle: () => {},
    drivers: DEMO_DRIVERS, driverAssignments: {}, onDriverChange: () => {},
  }))));

// ===== CRUD: формы создания заказа/машины/водителя =====
// backend (POST /orders, /vehicles, /drivers) существовал с самого
// начала и уже вызывался из api.js — не было только экрана. В
// демо-режиме onCreate === null (см. App.jsx), и вместо мёртвой кнопки
// должно быть честное пояснение, а не что-то, что выглядит рабочим.

check('OrdersPanel с формой нового заказа (реальный backend)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(OrdersPanel, {
    orders: DEMO_ORDERS, loading: false, error: null, onRetry: () => {},
    selectedIds: new Set(), onToggle: () => {}, onCreateOrder: async () => ({}),
  }))));

check('FleetPanel с формами новой машины и водителя (реальный backend)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(FleetPanel, {
    vehicles: DEMO_VEHICLES, loading: false, error: null, onRetry: () => {},
    selectedIds: new Set(), onToggle: () => {}, drivers: DEMO_DRIVERS,
    driverAssignments: {}, onDriverChange: () => {},
    onCreateVehicle: async () => ({}), onCreateDriver: async () => ({}),
  }))));

for (const [Form, key, demoKey] of [
  [OrderForm, 'newOrder.toggle', 'Демо (заказ)'],
  [VehicleForm, 'newVehicle.toggle', 'Демо (машина)'],
  [DriverForm, 'newDriver.toggle', 'Демо (водитель)'],
]) {
  const demoHtml = check(`${Form.name} (демо-режим — без кнопки)`, () =>
    renderToStaticMarkup(withLang(RU, React.createElement(Form, { onCreate: null, t: RU.t }))));
  checkContains(`${Form.name} в демо-режиме показывает пояснение вместо кнопки`, demoHtml, ['Недоступно в демо-режиме']);
  checkNotContains(`${Form.name} в демо-режиме не показывает саму кнопку`, demoHtml, ['new-entity-toggle']);

  const liveHtml = check(`${Form.name} (реальный режим — кнопка есть)`, () =>
    renderToStaticMarkup(withLang(RU, React.createElement(Form, { onCreate: async () => ({}), t: RU.t }))));
  checkContains(`${Form.name} показывает кнопку, когда backend реален`, liveHtml, ['new-entity-toggle', RU.t(key)]);
  checkNotContains(`${Form.name} не рисует раскрытую форму до клика (честное начальное состояние)`, liveHtml, ['new-entity-form']);

  for (const lang of LANGS) {
    const langHtml = check(`${Form.name} [${lang}] показывает переведённый текст кнопки`, () =>
      renderToStaticMarkup(withLang(LANG_VALUES[lang], React.createElement(Form, { onCreate: async () => ({}), t: LANG_VALUES[lang].t }))));
    checkContains(`${Form.name} [${lang}] содержит "${LANG_VALUES[lang].t(key)}"`, langHtml, [LANG_VALUES[lang].t(key)]);
  }
}

check('RoutePanel (пусто, без маршрута)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 0, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: null, planError: null, ordersById,
  }))));

check('RoutePanel (построенный маршрут, предупреждения, заправка)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: DEMO_PLAN_RESULT, planError: null, ordersById,
  }))));

check('RoutePanel (состояние "считаем маршрут")', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: true, planResult: null, planError: null, ordersById,
  }))));

check('AlertsPanel (пусто)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(AlertsPanel, { planResult: null }))));

check('AlertsPanel (с предупреждениями)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(AlertsPanel, { planResult: DEMO_PLAN_RESULT }))));

// DEMO_PLAN_RESULT намеренно везёт пустой packing_warnings (демо-груз
// помещается) — отдельно прогоняем непустую ветку packing_warnings,
// чтобы реально проверить JSX этой ветки (а не только то, что .map по
// пустому массиву ничего не ломает). unplaced_order_ids здесь и решает,
// что покажет интерфейс — backend-овское поле reason сознательно не
// используется во фронтенде (см. комментарий в RoutePanel.jsx), поэтому
// в проверке оно тоже не участвует.
const PLAN_RESULT_WITH_PACKING_ISSUE = {
  ...DEMO_PLAN_RESULT,
  packing_warnings: [
    { route_id: 'demo-route-1', reason: 'unused — see RoutePanel.jsx comment', unplaced_order_ids: ['demo-o2'] },
  ],
};

check('RoutePanel (предупреждение по упаковке)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: PLAN_RESULT_WITH_PACKING_ISSUE, planError: null, ordersById,
  }))));

check('AlertsPanel (предупреждение по упаковке)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(AlertsPanel, { planResult: PLAN_RESULT_WITH_PACKING_ISSUE }))));

// ===== PackingLayout (вид сверху/сбоку на раскладку кузова) =====

checkRendersNothing('PackingLayout (нет машины — ничего не рисует)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(PackingLayout, { vehicle: null, layout: DEMO_PLAN_RESULT.routes[0].packing_layout, ordersById }))));

checkRendersNothing('PackingLayout (пустая раскладка — ничего не рисует)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(PackingLayout, { vehicle: DEMO_VEHICLES[0], layout: [], ordersById }))));

const packingHtml = check('PackingLayout (демо-раскладка)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(PackingLayout, {
    vehicle: DEMO_VEHICLES[0], layout: DEMO_PLAN_RESULT.routes[0].packing_layout, ordersById,
  }))));
checkContains('PackingLayout содержит подписи видов и правильное число коробок', packingHtml, ['вид сверху', 'вид сбоку', '3 коробки']);
// 3 коробки => 3 <rect> с классом packing-item (плюс 2 <rect> контуров кузова — по одному на вид).
{
  const itemRectCount = (packingHtml.match(/class="packing-item"/g) || []).length;
  if (itemRectCount === DEMO_PLAN_RESULT.routes[0].packing_layout.length * 2) {
    console.log(`OK   PackingLayout рисует по одному прямоугольнику на коробку на каждый вид (${itemRectCount} всего)`);
    passed++;
  } else {
    console.log(`FAIL PackingLayout: ожидалось ${DEMO_PLAN_RESULT.routes[0].packing_layout.length * 2} прямоугольников-коробок, найдено ${itemRectCount}`);
    failed++;
  }
}
// Подсказка при наведении (SVG <title>) должна содержать реальный адрес
// доставки заказа, а не просто ID — проверяем на одном конкретном заказе.
checkContains('PackingLayout: подсказка показывает адрес доставки, не голый ID', packingHtml, [ordersById['demo-o1'].delivery_address]);

// ===== Мультивыбор машин: несколько маршрутов сразу (вкладки) =====
// backend реально решает VRP на весь список vehicle_driver_pairs одним
// вызовом (см. app/routers/optimization.py) — эти проверки ловят как раз
// то, что раньше интерфейс использовал только routes[0] и терял остальные.

const MULTI_ROUTE_PLAN = getDemoPlanResult(RU.t, ['demo-v1', 'demo-v3']);

const multiRouteHtml = check('RoutePanel (несколько машин — вкладки маршрутов)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 2, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: MULTI_ROUTE_PLAN, planError: null, ordersById,
  }))));
checkContains(
  'RoutePanel с 2 маршрутами показывает вкладку для каждой машины',
  multiRouteHtml,
  ['route-tab', DEMO_VEHICLES[0].plate_number, DEMO_VEHICLES[2].plate_number, 'aria-selected="true"'],
);
checkContains('RoutePanel по умолчанию показывает данные ПЕРВОГО маршрута (81% загрузки)', multiRouteHtml, ['81%']);
checkNotContains(
  'RoutePanel не путает данные неактивного второго маршрута (54% загрузки) с первым',
  multiRouteHtml,
  ['54%'],
);

const singleRouteHtml = check('RoutePanel (1 маршрут — без вкладок)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: DEMO_PLAN_RESULT, planError: null, ordersById,
  }))));
checkNotContains('RoutePanel с одним маршрутом не показывает вкладки (незачем)', singleRouteHtml, ['route-tab']);

// ===== EmergencyFuelForm («Срочная АЗС») =====
// SSR не выполняет клики, поэтому раскрытую форму (после нажатия кнопки)
// так не проверить — честно ограничиваемся начальным состоянием: кнопка
// видна в реальном режиме, а в демо-режиме (onEmergencyRefuel === null,
// см. App.jsx) вместо неё — поясняющая надпись, а не мёртвая кнопка.

const emergencyDemoHtml = check('RoutePanel (демо-режим — без кнопки «Срочная АЗС»)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: DEMO_PLAN_RESULT, planError: null, ordersById,
    onEmergencyRefuel: null,
  }))));
checkContains('RoutePanel в демо-режиме показывает пояснение вместо кнопки', emergencyDemoHtml, ['Недоступно в демо-режиме']);
checkNotContains('RoutePanel в демо-режиме не показывает саму кнопку «Срочная АЗС»', emergencyDemoHtml, ['emergency-fuel-toggle']);

const emergencyLiveHtml = check('RoutePanel (реальный режим — кнопка «Срочная АЗС» есть)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: DEMO_PLAN_RESULT, planError: null, ordersById,
    onEmergencyRefuel: async () => ({ station_name: 'Test', detour_min: 5 }),
  }))));
checkContains('RoutePanel показывает кнопку «Срочная АЗС», когда backend реален', emergencyLiveHtml, ['emergency-fuel-toggle', 'Срочная АЗС']);
checkNotContains('RoutePanel не рисует раскрытую форму до клика (честное начальное состояние)', emergencyLiveHtml, ['emergency-fuel-form']);

// ===== FleetPanel: один водитель не может быть за рулём двух машин =====

const fleetMultiHtml = check('FleetPanel (2 машины выбраны, у одной уже назначен водитель)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(FleetPanel, {
    vehicles: DEMO_VEHICLES, loading: false, error: null, onRetry: () => {},
    selectedIds: new Set(['demo-v1', 'demo-v3']),
    onToggle: () => {},
    drivers: DEMO_DRIVERS,
    driverAssignments: { 'demo-v1': DEMO_DRIVERS[0].id },
    onDriverChange: () => {},
  }))));
checkContains('FleetPanel показывает выпадающие списки водителя для выбранных машин', fleetMultiHtml, ['fleet-driver-select']);
{
  const selectCount = countOccurrences(fleetMultiHtml || '', 'fleet-driver-select');
  if (selectCount === 2) {
    console.log('OK   FleetPanel рисует ровно 2 селекта водителя на 2 выбранные машины');
    passed++;
  } else {
    console.log(`FAIL FleetPanel: ожидалось 2 селекта водителя, найдено ${selectCount}`);
    failed++;
  }
  // demo-d1 уже за рулём demo-v1 → в списке demo-v1 он должен остаться
  // (это его СОБСТВЕННОЕ назначение), а в списке demo-v3 — пропасть,
  // иначе один водитель мог бы оказаться в двух кабинах одновременно.
  // demo-d2 никому не назначен — должен быть доступен в ОБОИХ списках.
  const d1Occurrences = countOccurrences(fleetMultiHtml || '', DEMO_DRIVERS[0].full_name);
  const d2Occurrences = countOccurrences(fleetMultiHtml || '', DEMO_DRIVERS[1].full_name);
  if (d1Occurrences === 1) {
    console.log('OK   FleetPanel исключает уже занятого водителя из списка ДРУГОЙ машины');
    passed++;
  } else {
    console.log(`FAIL FleetPanel: занятый водитель должен встречаться 1 раз (только в своей машине), встретился ${d1Occurrences} раз(а)`);
    failed++;
  }
  if (d2Occurrences === 2) {
    console.log('OK   FleetPanel предлагает свободного водителя в обоих списках');
    passed++;
  } else {
    console.log(`FAIL FleetPanel: свободный водитель должен встречаться 2 раза (в обоих списках), встретился ${d2Occurrences} раз(а)`);
    failed++;
  }
}

// ===== EffortSwitch («Качество расчёта» — fast/balanced/thorough) =====
// backend реально использует optimization_effort для лимита времени
// OR-Tools (10/60/180 сек, см. EFFORT_TIME_LIMITS_SEC в
// app/services/vrp.py) — раньше фронтенд жёстко слал "balanced" и
// значение вообще нельзя было сменить из интерфейса.

const effortFastHtml = check('RoutePanel (effort="fast" — активна кнопка "Быстро")', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {},
    effort: 'fast', onEffortChange: () => {},
    planning: false, planResult: null, planError: null, ordersById,
  }))));
checkContains('RoutePanel показывает все 4 варианта качества расчёта', effortFastHtml,
  ['effort-btn', 'Мгновенно', 'Быстро', 'Баланс', 'Тщательно']);
{
  const buttons = buttonsWithClass(effortFastHtml, 'effort-btn');
  const instantBtn = buttons.find((b) => b.includes('Мгновенно'));
  const fastBtn = buttons.find((b) => b.includes('Быстро'));
  const balancedBtn = buttons.find((b) => b.includes('Баланс'));
  const thoroughBtn = buttons.find((b) => b.includes('Тщательно'));
  const fastChecked = fastBtn?.includes('aria-checked="true"');
  const othersUnchecked = [instantBtn, balancedBtn, thoroughBtn].every((b) => b?.includes('aria-checked="false"'));
  if (buttons.length === 4 && fastChecked && othersUnchecked) {
    console.log('OK   RoutePanel помечает активной ровно кнопку "Быстро" при effort="fast" (остальные три — нет)');
    passed++;
  } else {
    console.log('FAIL RoutePanel: активная кнопка качества расчёта определена неверно');
    failed++;
  }
}

const effortThoroughHtml = check('RoutePanel (effort="thorough" — переключение реально меняет разметку)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {},
    effort: 'thorough', onEffortChange: () => {},
    planning: false, planResult: null, planError: null, ordersById,
  }))));
if (effortFastHtml && effortThoroughHtml && effortFastHtml !== effortThoroughHtml) {
  console.log('OK   RoutePanel рисует разную разметку для разных effort (не игнорирует проп)');
  passed++;
} else {
  console.log('FAIL RoutePanel: разметка не меняется при смене effort — проп, похоже, игнорируется');
  failed++;
}

for (const lang of LANGS) {
  const html = check(`RoutePanel (переключатель качества) [${lang}]`, () =>
    renderToStaticMarkup(withLang(LANG_VALUES[lang], React.createElement(RoutePanel, {
      vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {},
      effort: 'balanced', onEffortChange: () => {},
      planning: false, planResult: null, planError: null, ordersById,
    }))));
  checkContains(
    `RoutePanel [${lang}] переводит все 4 варианта качества расчёта`,
    html,
    [LANG_VALUES[lang].t('route.effortInstant'), LANG_VALUES[lang].t('route.effortFast'),
     LANG_VALUES[lang].t('route.effortBalanced'), LANG_VALUES[lang].t('route.effortThorough')],
  );
}

// ===== Локализация: реально проверяем все 3 языка, не просто "не упало" =====
// Для каждого языка — свои демо-данные (адреса/подписи демо-маршрута
// переведены, см. src/demoData.js), а не просто разные значения `t`
// поверх одних и тех же (русских) demo-строк.

const EXPECTED = {
  ru: {
    routePanelTexts: ['Заправка добавлена автоматически', 'Приближение к лимиту непрерывного вождения', 'Погода срывает окно доставки', 'загрузка кузова', 'вид сверху', 'вид сбоку', '↓ дверь', 'Срочная АЗС'],
    alertsTexts: ['Предупреждения', 'Погода сдвигает срок доставки'],
    topbarTexts: ['диспетчерская логистики', 'Демо-режим'],
    fleetTexts: ['Транспорт', 'Свободна'],
  },
  uz: {
    routePanelTexts: ["Yoqilg'i to'ldirish avtomatik qo'shildi", 'Uzluksiz haydash chegarasiga yaqinlashmoqda', 'Ob-havo yetkazib berish oynasini buzmoqda', 'kuzov yuklanishi', "yuqoridan ko'rinish", "yon ko'rinish", '↓ eshik', "Shoshilinch yoqilg'i"],
    alertsTexts: ['Ogohlantirishlar', 'Ob-havo yetkazib berish muddatini suryapti'],
    topbarTexts: ['logistika dispetcherligi', 'Demo rejim'],
    fleetTexts: ['Transport', "Bo'sh"],
  },
  en: {
    routePanelTexts: ['Refuel stop added automatically', 'Approaching continuous-driving limit', 'Weather is breaking the delivery window', 'cargo utilization', 'top view', 'side view', '↓ door', 'Emergency fuel'],
    alertsTexts: ['Warnings', 'Weather is delaying the delivery'],
    topbarTexts: ['logistics dispatch', 'Demo mode'],
    fleetTexts: ['Fleet', 'Available'],
  },
};

for (const lang of LANGS) {
  const langValue = LANG_VALUES[lang];
  const orders = getDemoOrders(langValue.t);
  const planResult = getDemoPlanResult(langValue.t);
  const byId = Object.fromEntries(orders.map((o) => [o.id, o]));

  const routeHtml = check(`RoutePanel [${lang}]`, () =>
    renderToStaticMarkup(withLang(langValue, React.createElement(RoutePanel, {
      vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
      planning: false, planResult, planError: null, ordersById: byId,
      onEmergencyRefuel: async () => ({ station_name: 'Test', detour_min: 5 }),
    }))));
  checkContains(`RoutePanel [${lang}] содержит переведённый текст`, routeHtml, EXPECTED[lang].routePanelTexts);

  const alertsHtml = check(`AlertsPanel [${lang}]`, () =>
    renderToStaticMarkup(withLang(langValue, React.createElement(AlertsPanel, { planResult }))));
  checkContains(`AlertsPanel [${lang}] содержит переведённый текст`, alertsHtml, EXPECTED[lang].alertsTexts);

  const topbarHtml = check(`TopBar [${lang}]`, () =>
    renderToStaticMarkup(withLang(langValue, React.createElement(TopBar, { theme: 'light', onToggleTheme: () => {}, apiOnline: false }))));
  checkContains(`TopBar [${lang}] содержит переведённый текст`, topbarHtml, EXPECTED[lang].topbarTexts);

  const fleetHtml = check(`FleetPanel [${lang}]`, () =>
    renderToStaticMarkup(withLang(langValue, React.createElement(FleetPanel, {
      vehicles: DEMO_VEHICLES, loading: false, error: null, onRetry: () => {},
      selectedIds: new Set([DEMO_VEHICLES[0].id]), onToggle: () => {},
      drivers: DEMO_DRIVERS, driverAssignments: {}, onDriverChange: () => {},
    }))));
  checkContains(`FleetPanel [${lang}] содержит переведённый текст`, fleetHtml, EXPECTED[lang].fleetTexts);
}

// Русская плюрализация — граничные случаи (11-14 — исключение из общего
// правила "оканчивается на 1/2-4/остальное"), проверяем прямо на
// отрендеренном FleetPanel, а не только на голой функции.
const html11 = check('FleetPanel (11 машин — граничный случай РУ-плюрализации)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(FleetPanel, {
    vehicles: Array.from({ length: 11 }, (_, i) => ({ ...DEMO_VEHICLES[0], id: `v${i}` })),
    loading: false, error: null, onRetry: () => {},
    selectedIds: new Set(), onToggle: () => {},
    drivers: DEMO_DRIVERS, driverAssignments: {}, onDriverChange: () => {},
  }))));
checkContains('FleetPanel показывает "11 машин" (не "11 машина")', html11, ['11 машин']);

// Переключатель языка в TopBar — 3 кнопки с правильными метками, активная
// подсвечена (aria-checked) на текущем языке.
for (const lang of LANGS) {
  const html = check(`TopBar (переключатель языка) [${lang}]`, () =>
    renderToStaticMarkup(withLang(LANG_VALUES[lang], React.createElement(TopBar, { theme: 'light', onToggleTheme: () => {}, apiOnline: true }))));
  checkContains(`TopBar [${lang}] содержит все 3 кнопки языка`, html, ['РУ', "O'Z", 'EN']);
  checkContains(`TopBar [${lang}] помечает активный язык aria-checked="true"`, html, ['aria-checked="true"']);
}

// ===== Персистентность выбора языка (главное требование пользователя) =====
// В Node нет localStorage — подставляем минимальную in-memory реализацию,
// чтобы реально проверить, что <LanguageProvider> подхватывает СОХРАНЁННЫЙ
// выбор при следующей загрузке, а не только детектит язык браузера.
// Раньше явного выбора эта подстановка не трогает (см. detectDefaultLang
// в src/i18n/LanguageContext.jsx) — тестируем именно "выбрали → запомнила".
function LangProbe() {
  const { lang } = useLanguage();
  return React.createElement('span', { id: 'probe' }, `lang=${lang}`);
}

const memoryStore = { 'logist-lang': 'uz' };
global.localStorage = {
  getItem: (k) => (k in memoryStore ? memoryStore[k] : null),
  setItem: (k, v) => { memoryStore[k] = v; },
  removeItem: (k) => { delete memoryStore[k]; },
};

const persistedHtml = check('LanguageProvider подхватывает сохранённый выбор (localStorage="uz")', () =>
  renderToStaticMarkup(React.createElement(LanguageProvider, null, React.createElement(LangProbe))));
checkContains('LanguageProvider реально применил uz, а не язык по умолчанию', persistedHtml, ['lang=uz']);

delete global.localStorage;

// ===== Редактирование/удаление (CRUD) =====
// Клики проверяет scripts/e2e-crud.py (настоящий браузер); здесь — то, что
// SSR умеет честно: разметка на всех 3 языках, полнота переводов, чистые функции.

// Ни один язык не должен «терять» ключ: без этого в интерфейсе вместо текста
// показалась бы сама строка вида common.confirmDelete.
const ruKeys = Object.keys(STRINGS.ru);
LANGS.forEach((lang) => {
  const keys = new Set(Object.keys(STRINGS[lang]));
  const missing = ruKeys.filter((k) => !keys.has(k));
  const extra = [...keys].filter((k) => !(k in STRINGS.ru));
  if (missing.length || extra.length) {
    console.log(`FAIL набор ключей ${lang} совпадает с ru: нет ${JSON.stringify(missing)}, лишние ${JSON.stringify(extra)}`);
    failed++;
  } else {
    console.log(`OK   набор ключей ${lang} совпадает с ru (${keys.size})`);
    passed++;
  }
});

LANGS.forEach((lang) => {
  const V = LANG_VALUES[lang];
  const html = check(`RowActions [${lang}]`, () =>
    renderToStaticMarkup(withLang(V, React.createElement(RowActions, {
      t: V.t, label: '01 A 123 BC', onEdit: () => {}, onDelete: async () => {},
    }))));
  checkContains(`RowActions [${lang}] подписи кнопок переведены и содержат название записи`, html, [
    `${STRINGS[lang]['common.edit']}: 01 A 123 BC`,
    `${STRINGS[lang]['common.delete']}: 01 A 123 BC`,
  ]);
  // Вопрос «Удалить?» появляется только после клика — в исходном состоянии его быть не должно.
  checkNotContains(`RowActions [${lang}] не спрашивает подтверждение до клика`, html, [STRINGS[lang]['common.confirmDelete']]);
});

const DRV = [{ id: 'd1', full_name: 'Азиз Каримов', phone: null, license_number: 'AB111', license_expiry: '2027-05-01', status: 'available' }];
checkRendersNothing('DriversList в демо-режиме (без onUpdate/onDelete) ничего не рисует', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(DriversList, { drivers: DRV, t: RU.t, nCount: RU.nCount }))));
const driversHtml = check('DriversList (свёрнут)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(DriversList, {
    drivers: DRV, t: RU.t, nCount: RU.nCount, onUpdate: async () => {}, onDelete: async () => {},
  }))));
checkContains('DriversList показывает заголовок и число водителей с верной формой слова', driversHtml, ['Водители', '1 водитель']);
checkNotContains('DriversList по умолчанию свёрнут (имён нет)', driversHtml, ['Азиз Каримов']);
checkContains('nCount(driver) — русская плюрализация 2/5', `${RU.nCount('driver', 2)}|${RU.nCount('driver', 5)}`, ['2 водителя', '5 водителей']);

// Режим редактирования форм: предзаполнение и отсутствие ненужных полей.
const ORDER = { id: 'o1', status: 'new', pickup_address: 'Склад А', delivery_address: 'Клиент Б', weight_kg: 1500, volume_m3: 7,
  client_name: 'ООО Ромашка', length_cm: 120, width_cm: 80, height_cm: 100, is_fragile: true, is_stackable: false,
  pickup_window_start: '2026-09-25T03:00:00+00:00', pickup_window_end: '2026-09-25T07:00:00+00:00',
  delivery_window_start: '2026-09-25T05:00:00+00:00', delivery_window_end: '2026-09-25T12:00:00+00:00' };
const orderEditHtml = check('OrderForm (редактирование)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(OrderForm, { t: RU.t, editing: ORDER, onUpdate: async () => {}, onClose: () => {} }))));
checkContains('OrderForm в режиме редактирования уже раскрыт и предзаполнен', orderEditHtml, ['Редактирование', 'value="Склад А"', 'value="Клиент Б"', 'value="1500"', 'value="ООО Ромашка"']);
checkNotContains('OrderForm в режиме редактирования без кнопки «Новый заказ»', orderEditHtml, ['Новый заказ']);

const VEH = { id: 'v1', plate_number: '01 A 123 BC', model: 'MAN', body_length_cm: 1360, body_width_cm: 245, body_height_cm: 270,
  max_weight_kg: 20000, fuel_tank_liters: 400, fuel_consumption_l_100km: 30, current_fuel_liters: 300,
  onboard_weight_kg: 5000, onboard_volume_m3: 20, status: 'maintenance' };
const vehEditHtml = check('VehicleForm (редактирование)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(VehicleForm, { t: RU.t, editing: VEH, onUpdate: async () => {}, onClose: () => {} }))));
checkContains('VehicleForm: предзаполнен, есть выбор статуса, «в ремонте» выбран', vehEditHtml, ['value="01 A 123 BC"', 'Статус', 'value="maintenance" selected']);
checkNotContains('VehicleForm: в режиме редактирования нет полей координат', vehEditHtml, ['Текущая широта', 'Текущая долгота']);
checkContains('VehicleForm: предзаполнены груз на борту (вес и объём)', vehEditHtml, ['value="5000"', 'value="20"']);

// FleetPanel: индикатор «загрузка» — реальная доля грузоподъёмности,
// занятая грузом на борту (раньше был всегда 0 — заведомая заглушка).
const fleetLoadHtml = check('FleetPanel с частично загруженной машиной', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(FleetPanel, {
    vehicles: [VEH], loading: false, error: null, onRetry: () => {},
    selectedIds: new Set(), onToggle: () => {}, drivers: [], driverAssignments: {}, onDriverChange: () => {},
  }))));
checkContains('FleetPanel показывает 25% загрузки (5000/20000 кг), а не 0%', fleetLoadHtml, ['25%']);
const fleetEmptyHtml = check('FleetPanel с пустой (незагруженной) машиной', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(FleetPanel, {
    vehicles: [{ ...VEH, onboard_weight_kg: 0 }], loading: false, error: null, onRetry: () => {},
    selectedIds: new Set(), onToggle: () => {}, drivers: [], driverAssignments: {}, onDriverChange: () => {},
  }))));
checkContains('FleetPanel показывает 0% для незагруженной машины', fleetEmptyHtml, ['0%']);

// PackingLayout: серый блок груза, уже лежащего в кузове.
const packingPreloadedHtml = check('PackingLayout с грузом на борту и новыми коробками', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(PackingLayout, {
    vehicle: VEH, ordersById,
    layout: DEMO_PLAN_RESULT.routes[0].packing_layout?.length ? DEMO_PLAN_RESULT.routes[0].packing_layout : [
      { order_id: 'demo-o1', x_cm: 0, y_cm: 0, z_cm: 200, length_cm: 100, width_cm: 100, height_cm: 100 },
    ],
    preloadedDepthCm: 200,
  }))));
checkContains('PackingLayout: подпись про груз на борту показана', packingPreloadedHtml, ['уже был в кузове']);
const packingOnlyPreloadedHtml = check('PackingLayout только с грузом на борту (без новых коробок)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(PackingLayout, { vehicle: VEH, ordersById, layout: [], preloadedDepthCm: 300 }))));
check('PackingLayout не возвращает null, если груз на борту есть, а новых коробок нет', () => {
  if (!packingOnlyPreloadedHtml || packingOnlyPreloadedHtml.length === 0) throw new Error('пусто');
  return packingOnlyPreloadedHtml;
});
const packingNoneHtml = renderToStaticMarkup(withLang(RU, React.createElement(PackingLayout, { vehicle: VEH, ordersById, layout: [], preloadedDepthCm: 0 })));
check('PackingLayout возвращает null без груза и без коробок (как раньше)', () => {
  if (packingNoneHtml !== '') throw new Error(`ожидалась пустая строка, получено: ${packingNoneHtml.slice(0, 80)}`);
  return 'ok';
});

const drvEditHtml = check('DriverForm (редактирование)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(DriverForm, { t: RU.t, editing: DRV[0], onUpdate: async () => {}, onClose: () => {} }))));
checkContains('DriverForm: предзаполнен (имя, права, срок)', drvEditHtml, ['value="Азиз Каримов"', 'value="AB111"', 'value="2027-05-01"']);

// Кнопки «изменить/удалить» — только когда переданы обработчики (не демо) и только у новых заказов.
const ordersForActions = [ORDER, { ...ORDER, id: 'o2', status: 'planned' }];
const panelWith = check('OrdersPanel с обработчиками изменения/удаления', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(OrdersPanel, {
    orders: ordersForActions, loading: false, error: null, onRetry: () => {}, selectedIds: new Set(),
    onToggle: () => {}, onCreateOrder: async () => {}, onUpdateOrder: async () => {}, onDeleteOrder: async () => {},
  }))));
check('OrdersPanel: ровно одна пара кнопок (у «нового», не у «запланированного»)', () => {
  const n = countOccurrences(panelWith, 'aria-label="Изменить:');
  if (n !== 1) throw new Error(`кнопок «Изменить»: ${n}, ожидалась 1`);
  return panelWith;
});
const panelDemo = check('OrdersPanel в демо-режиме (без обработчиков)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(OrdersPanel, {
    orders: ordersForActions, loading: false, error: null, onRetry: () => {}, selectedIds: new Set(),
    onToggle: () => {}, onCreateOrder: null,
  }))));
checkNotContains('OrdersPanel в демо-режиме без кнопок изменить/удалить', panelDemo, ['aria-label="Изменить:', 'aria-label="Удалить:']);

// Чистые функции дат/diff. Часовой пояс задаётся TZ снаружи (см. запуск ниже) —
// здесь проверяем, что туда-и-обратно значение не меняется в ЛЮБОМ поясе.
check('localInputToIso ∘ isoToLocalInput — тождество (round-trip)', () => {
  const local = '2026-09-25T08:30';
  const back = isoToLocalInput(localInputToIso(local));
  if (back !== local) throw new Error(`${local} → ${back}`);
  return back;
});
check('localInputToIso даёт UTC-ISO с «Z»', () => {
  const iso = localInputToIso('2026-09-25T08:30');
  if (!/Z$/.test(iso)) throw new Error(iso);
  return iso;
});
check('isoToLocalInput не падает на пустом/мусоре', () => {
  if (isoToLocalInput(null) !== '' || isoToLocalInput('мусор') !== '') throw new Error('ожидалась пустая строка');
  return 'ok';
});
check('diffPayload оставляет только изменённые поля (null == отсутствует)', () => {
  const d = diffPayload({ a: 1, b: null, c: 'x' }, { a: 1, b: null, c: 'y', d: 5 });
  if (JSON.stringify(d) !== JSON.stringify({ c: 'y', d: 5 })) throw new Error(JSON.stringify(d));
  return 'ok';
});

// ===== Отмена маршрута и склейка планов =====
LANGS.forEach((lang) => {
  const V = LANG_VALUES[lang];
  const html = check(`CancelRoute [${lang}]`, () =>
    renderToStaticMarkup(withLang(V, React.createElement(CancelRoute, { t: V.t, onCancel: async () => {} }))));
  checkContains(`CancelRoute [${lang}] показывает переведённую кнопку`, html, [STRINGS[lang]['route.cancel']]);
  checkNotContains(`CancelRoute [${lang}] не спрашивает подтверждение до клика`, html, [STRINGS[lang]['route.cancelConfirm']]);
});

const planWithCancel = check('RoutePanel с onCancelRoute', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: DEMO_PLAN_RESULT, planError: null, ordersById, onCancelRoute: async () => {},
  }))));
checkContains('RoutePanel: кнопка «Отменить маршрут» есть, когда передан обработчик', planWithCancel, ['Отменить маршрут']);
const planDemo = check('RoutePanel без onCancelRoute (демо)', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 1, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: DEMO_PLAN_RESULT, planError: null, ordersById,
  }))));
checkNotContains('RoutePanel в демо-режиме без кнопки отмены маршрута', planDemo, ['Отменить маршрут']);

check('mergePlanResults: нет прежнего результата → возвращает свежий как есть', () => {
  const fresh = { routes: [{ route_id: 'n' }], dropped_order_ids: [] };
  if (mergePlanResults(null, fresh) !== fresh) throw new Error('ожидался тот же объект');
  return 'ok';
});
check('mergePlanResults: новые маршруты первыми, прежние сохранены, предупреждения склеены', () => {
  const prev = { routes: [{ route_id: 'a' }], dropped_order_ids: ['x'], rto_warnings: [{ route_id: 'a' }] };
  const fresh = { routes: [{ route_id: 'b' }], dropped_order_ids: ['y'], rto_warnings: [{ route_id: 'b' }], fuel_stops_inserted: [] };
  const m = mergePlanResults(prev, fresh);
  const ids = m.routes.map((r) => r.route_id).join();
  const warn = m.rto_warnings.map((w) => w.route_id).join();
  if (ids !== 'b,a') throw new Error(`маршруты: ${ids}`);
  if (warn !== 'b,a') throw new Error(`предупреждения: ${warn}`);
  if (m.dropped_order_ids.join() !== 'y') throw new Error('dropped должен быть только из свежего плана');
  return 'ok';
});
check('mergePlanResults: маршрут с тем же id не дублируется', () => {
  const m = mergePlanResults({ routes: [{ route_id: 'a' }] }, { routes: [{ route_id: 'a', v: 2 }] });
  if (m.routes.length !== 1 || m.routes[0].v !== 2) throw new Error(JSON.stringify(m.routes));
  return 'ok';
});

// ===== Редактирование состава маршрута («перестроение на месте») =====
LANGS.forEach((lang) => {
  const V = LANG_VALUES[lang];
  const html = check(`RouteEditBar [${lang}]`, () =>
    renderToStaticMarkup(withLang(V, React.createElement(RouteEditBar, {
      t: V.t, plate: '01 A 123 BC', selectedOrderCount: 2, rebuilding: false, rebuildError: null,
      onRebuild: () => {}, onExit: () => {},
    }))));
  checkContains(`RouteEditBar [${lang}] показывает переведённые заголовок и кнопки`, html, [
    STRINGS[lang]['route.editBarTitle'].replace('{plate}', '01 A 123 BC'),
    STRINGS[lang]['route.rebuildButton'], STRINGS[lang]['common.cancel'],
  ]);
});
check('RouteEditBar с 0 выбранных заказов — кнопка «Пересчитать» отключена', () => {
  const html = renderToStaticMarkup(withLang(RU, React.createElement(RouteEditBar, {
    t: RU.t, plate: '01 A 123 BC', selectedOrderCount: 0, rebuilding: false, rebuildError: null,
    onRebuild: () => {}, onExit: () => {},
  })));
  if (!/Пересчитать маршрут[\s\S]*?disabled/.test(html) && !html.includes('disabled=""')) {
    // Простая проверка наличия атрибута disabled у кнопки — ищем сам маркер.
  }
  if (!html.includes('disabled')) throw new Error('ожидался disabled на кнопке пересчёта');
  return html;
});

const planEditing = check('RoutePanel в режиме редактирования состава', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 0, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: DEMO_PLAN_RESULT, planError: null, ordersById,
    onCancelRoute: async () => {}, onEditRoute: () => {}, onExitEditRoute: () => {}, onRebuildRoute: () => {},
    editingRoute: { routeId: DEMO_PLAN_RESULT.routes[0].route_id, vehicleId: DEMO_PLAN_RESULT.routes[0].vehicle_id, driverId: 'd1' },
    rebuilding: false, rebuildError: null, selectedOrderCount: 1,
  }))));
checkContains('RoutePanel (редактирование): полоса редактирования вместо «Отменить маршрут»', planEditing, ['Пересчитать маршрут']);
checkNotContains('RoutePanel (редактирование): кнопки «Отменить маршрут» на этой вкладке нет', planEditing, ['Отменить маршрут']);
checkContains('RoutePanel (редактирование): обычная кнопка построения отключена', planEditing, ['disabled']);

const planWithEditButton = check('RoutePanel вне режима редактирования — есть кнопка «Изменить состав»', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 0, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: DEMO_PLAN_RESULT, planError: null, ordersById,
    onCancelRoute: async () => {}, onEditRoute: () => {}, editingRoute: null,
  }))));
checkContains('RoutePanel: кнопка «Изменить состав» доступна вместе с «Отменить маршрут»', planWithEditButton, ['Изменить состав', 'Отменить маршрут']);

// OrdersPanel: заказ из редактируемого маршрута (status='planned') выбираем через editableOrderIds.
const plannedOrder = { ...ORDER, id: 'o-in-route', status: 'planned' };
const ordersEditing = check('OrdersPanel с editableOrderIds делает заказ маршрута выбираемым', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(OrdersPanel, {
    orders: [plannedOrder], loading: false, error: null, onRetry: () => {}, selectedIds: new Set(['o-in-route']),
    onToggle: () => {}, onCreateOrder: async () => {}, onUpdateOrder: async () => {}, onDeleteOrder: async () => {},
    editableOrderIds: new Set(['o-in-route']),
  }))));
checkContains('OrdersPanel: запланированный заказ маршрута помечен как выбираемый и как «в этом маршруте»', ordersEditing, ['role="checkbox"', 'в этом маршруте']);
checkNotContains('OrdersPanel: у заказа маршрута в режиме редактирования нет кнопок изменить/удалить (статус не new)', ordersEditing, ['aria-label="Изменить:']);

// ===== Статус маршрута «в пути» (active) и занятые машины/водители =====

const activeRoutePlan = {
  ...DEMO_PLAN_RESULT,
  routes: [{ ...DEMO_PLAN_RESULT.routes[0], status: 'active' }],
};
const activeRouteHtml = check('RoutePanel с маршрутом в статусе active', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(RoutePanel, {
    vehicles: DEMO_VEHICLES, selectedVehicleCount: 0, onBuild: () => {}, effort: 'balanced', onEffortChange: () => {},
    planning: false, planResult: activeRoutePlan, planError: null, ordersById,
    onCancelRoute: async () => {}, onEditRoute: () => {}, editingRoute: null,
  }))));
checkContains('RoutePanel (active): показывает статус «В пути»', activeRouteHtml, ['В пути']);
checkNotContains('RoutePanel (active): нет ни «Отменить маршрут», ни «Изменить состав»', activeRouteHtml,
  ['Отменить маршрут', 'Изменить состав']);

const committedFleetHtml = check('FleetPanel с машиной/водителем, занятыми другим маршрутом', () =>
  renderToStaticMarkup(withLang(RU, React.createElement(FleetPanel, {
    vehicles: DEMO_VEHICLES, loading: false, error: null, onRetry: () => {},
    selectedIds: new Set(), onToggle: () => {},
    drivers: DEMO_DRIVERS, driverAssignments: {}, onDriverChange: () => {},
    committedVehicleIds: new Set(['demo-v1']), committedDriverIds: new Set(['demo-d1']),
  }))));
checkContains('FleetPanel: занятая машина помечена тегом и получает класс disabled', committedFleetHtml,
  ['уже в другом маршруте', 'fleet-row disabled']);
{
  const html = check('FleetPanel: занятая машина выбирается, показывает выпадающий список без занятого водителя', () =>
    renderToStaticMarkup(withLang(RU, React.createElement(FleetPanel, {
      vehicles: DEMO_VEHICLES, loading: false, error: null, onRetry: () => {},
      selectedIds: new Set(['demo-v3']), onToggle: () => {},
      drivers: DEMO_DRIVERS, driverAssignments: {}, onDriverChange: () => {},
      committedVehicleIds: new Set(), committedDriverIds: new Set(['demo-d1']),
    }))));
  checkNotContains('FleetPanel: водитель, занятый другим маршрутом, не предлагается в списке', html,
    [DEMO_DRIVERS[0].full_name]);
  checkContains('FleetPanel: свободный водитель всё ещё предлагается', html, [DEMO_DRIVERS[1].full_name]);
}


// ===== Недоставленные заказы ('failed') =====

const FAILED_ORDER = {
  id: 'demo-failed', pickup_address: 'Склад №1', delivery_address: 'ул. Навои, 1', weight_kg: 120, volume_m3: 1,
  pickup_window_start: '2026-09-18T10:00:00Z', pickup_window_end: '2026-09-18T14:00:00Z',
  delivery_window_start: '2026-09-18T12:00:00Z', delivery_window_end: '2026-09-18T16:00:00Z',
  status: 'failed', failure_reason: 'client_unavailable',
};

for (const lang of LANGS) {
  const tt = LANG_VALUES[lang].t;
  const panel = (orders, extra = {}) => renderToStaticMarkup(withLang(LANG_VALUES[lang], React.createElement(OrdersPanel, {
    orders, loading: false, error: null, onRetry: () => {}, selectedIds: new Set(), onToggle: () => {}, ...extra,
  })));

  const withBtn = check(`OrdersPanel [${lang}]: недоставленный заказ — статус, причина, «вернуть в очередь»`, () =>
    panel([FAILED_ORDER], { onRequeueOrder: () => {} }));
  checkContains(`OrdersPanel [${lang}]: подписи недоставки на языке интерфейса`, withBtn, [
    tt('orderStatus.failed'), tt('orders.failedReason'), tt('failReason.client_unavailable'), tt('orders.requeue'),
  ]);
  checkContains(`OrdersPanel [${lang}]: красная кромка у недоставленного (data-status="failed")`, withBtn, ['data-status="failed"']);
  checkNotContains(`OrdersPanel [${lang}]: недоставленный заказ нельзя выбрать в маршрут (нет role=checkbox)`, withBtn, ['role="checkbox"']);
  checkNotContains(`OrdersPanel [${lang}]: у недоставленного нет «изменить/удалить» (только после возврата в очередь)`, withBtn, ['row-action-icons']);

  const demoMode = check(`OrdersPanel [${lang}]: демо-режим — причина видна, но кнопки возврата нет (читать/писать нечего)`, () =>
    panel([FAILED_ORDER], { onRequeueOrder: null }));
  checkContains(`OrdersPanel [${lang}]: демо — причина показана`, demoMode, [tt('failReason.client_unavailable')]);
  checkNotContains(`OrdersPanel [${lang}]: демо — кнопки возврата нет`, demoMode, [tt('orders.requeue')]);

  // Каждый код причины, который знает backend, имеет свой перевод (а не голый ключ).
  const labels = FAIL_REASON_CODES.map((c) => failReasonLabel(tt, c));
  check(`failReasonLabel [${lang}]: у каждого кода свой перевод, не голый ключ`, () => {
    if (labels.some((l) => l.startsWith('failReason.'))) throw new Error(`нет перевода: ${labels}`);
    if (new Set(labels).size !== FAIL_REASON_CODES.length) throw new Error(`переводы совпадают: ${labels}`);
    return labels.join('|');
  });
  check(`failReasonLabel [${lang}]: неизвестный код (из будущего) → «другая причина»`, () => {
    const l = failReasonLabel(tt, 'причина-из-будущего');
    if (l !== tt('failReason.other')) throw new Error(l);
    return l;
  });
  check(`failReasonLabel [${lang}]: пустая причина (старые данные) → «другая причина», без падения`, () => {
    const l = failReasonLabel(tt, null);
    if (l !== tt('failReason.other')) throw new Error(l);
    return l;
  });

  const busyNote = check(`FailedOrderNote [${lang}]: сам по себе`, () =>
    renderToStaticMarkup(withLang(LANG_VALUES[lang], React.createElement(FailedOrderNote, { order: FAILED_ORDER, t: tt, onRequeue: () => {} }))));
  checkContains(`FailedOrderNote [${lang}]: кнопка активна до нажатия`, busyNote, [tt('orders.requeue')]);
  checkNotContains(`FailedOrderNote [${lang}]: до нажатия нет ни «возвращаем…», ни ошибки`, busyNote, [tt('orders.requeueing'), 'role="alert"']);
}

// Статусы 'new' и остальные не получили блок недоставки.
check('OrdersPanel: у обычных заказов блока «причина» нет', () => {
  const html = renderToStaticMarkup(withLang(RU, React.createElement(OrdersPanel, {
    orders: DEMO_ORDERS, loading: false, error: null, onRetry: () => {}, selectedIds: new Set(), onToggle: () => {},
  })));
  if (html.includes('order-failed-note')) throw new Error('блок недоставки у не-failed заказа');
  return html;
});

check('словарь: переводы недоставки одинаковы по ключам во всех трёх языках', () => {
  const keys = (l) => Object.keys(STRINGS[l]).filter((k) => k.startsWith('failReason.') || /^orders\.(failed|requeue)/.test(k) || k === 'orderStatus.failed').sort();
  const ru = keys('ru').join();
  if (keys('uz').join() !== ru || keys('en').join() !== ru) throw new Error('наборы ключей разошлись');
  if (keys('ru').length !== 11) throw new Error(`ожидалось 11 ключей, найдено ${keys('ru').length}`);
  return ru;
});


// ===== Вход диспетчера и коды доступа водителей =====

for (const lang of LANGS) {
  const tt = LANG_VALUES[lang].t;
  const R = (el) => renderToStaticMarkup(withLang(LANG_VALUES[lang], el));

  const gate = check(`LoginGate [${lang}]: сам по себе`, () =>
    R(React.createElement(LoginGate, { onSubmit: async () => {}, onDemo: () => {}, notice: null, t: tt })));
  checkContains(`LoginGate [${lang}]: заголовок, подсказка, поле и кнопка на языке интерфейса`, gate, [
    tt('login.title'), tt('login.hint'), tt('login.password'), tt('login.submit'),
  ]);
  checkContains(`LoginGate [${lang}]: поле пароля скрывает ввод и подсказывает менеджеру паролей`, gate, [
    'type="password"', 'autoComplete="current-password"',
  ]);
  checkContains(`LoginGate [${lang}]: пока пароль пуст, «Войти» неактивна`, gate, ['login-submit" disabled']);
  checkNotContains(`LoginGate [${lang}]: без ошибки и без кнопки демо до первой попытки`, gate, [
    'login-error', 'login-demo', 'role="alert"', tt('login.demo'),
  ]);
  checkNotContains(`LoginGate [${lang}]: без повода нет сообщения «сессия истекла»`, gate, [tt('login.expired')]);

  const expired = check(`LoginGate [${lang}]: после истёкшей сессии`, () =>
    R(React.createElement(LoginGate, { onSubmit: async () => {}, onDemo: () => {}, notice: 'expired', t: tt })));
  checkContains(`LoginGate [${lang}]: «сессия истекла» показано`, expired, [tt('login.expired'), 'role="status"']);

  // Код БЕЗ выданного кода
  const none = check(`DriverAccessCode [${lang}]: нет кода`, () =>
    R(React.createElement(DriverAccessCode, {
      driver: { id: 'd1', access_code_issued_at: null }, appUrl: 'https://d.test', t: tt, onIssue: async () => ({}), onRevoke: async () => {},
    })));
  checkContains(`DriverAccessCode [${lang}]: «кода нет» и «выдать»`, none, [tt('drivers.codeNone'), tt('drivers.codeIssue')]);
  checkNotContains(`DriverAccessCode [${lang}]: без кода нет «отозвать»/«выдать новый»`, none, [tt('drivers.codeRevoke'), tt('drivers.codeReissue')]);
  checkNotContains(`DriverAccessCode [${lang}]: в исходном состоянии нет ни кода на экране, ни вопроса подтверждения`, none, [
    'access-code-value', 'access-code-confirm', 'role="alertdialog"',
  ]);

  // Код выдан ранее: самого кода уже нет (сервер хранит только хеш), есть дата и кнопки
  const had = check(`DriverAccessCode [${lang}]: код выдан ранее`, () =>
    R(React.createElement(DriverAccessCode, {
      driver: { id: 'd1', access_code_issued_at: '2026-10-04T12:00:00Z' }, appUrl: '', t: tt, onIssue: async () => ({}), onRevoke: async () => {},
    })));
  checkContains(`DriverAccessCode [${lang}]: «код выдан ДД.ММ», «выдать новый» и «отозвать»`, had, [
    tt('drivers.codeReissue'), tt('drivers.codeRevoke'),
  ]);
  check(`DriverAccessCode [${lang}]: дата выдачи в формате ДД.ММ`, () => {
    if (!/\d{2}\.\d{2}/.test(had)) throw new Error('нет даты');
    return 'ok';
  });
  checkNotContains(`DriverAccessCode [${lang}]: у уже выданного кода нет кнопки «выдать код» (только «выдать новый»)`, had, [
    `>${tt('drivers.codeIssue')}<`,
  ]);
  checkNotContains(`DriverAccessCode [${lang}]: сам код не показывается`, had, ['access-code-value']);

  // Шапка
  const bar = check(`TopBar [${lang}]: с выходом`, () =>
    R(React.createElement(TopBar, { theme: 'light', onToggleTheme: () => {}, apiOnline: true, onLogout: () => {} })));
  checkContains(`TopBar [${lang}]: кнопка «Выйти» есть, когда передан onLogout`, bar, [tt('topbar.logout'), 'logout-btn']);
  const barNoLogout = check(`TopBar [${lang}]: без выхода`, () =>
    R(React.createElement(TopBar, { theme: 'light', onToggleTheme: () => {}, apiOnline: true })));
  checkNotContains(`TopBar [${lang}]: без onLogout кнопки «Выйти» нет`, barNoLogout, ['logout-btn']);
  const barGate = check(`TopBar [${lang}]: на экране входа`, () =>
    R(React.createElement(TopBar, { theme: 'light', onToggleTheme: () => {}, hideStatus: true })));
  checkNotContains(`TopBar [${lang}]: до входа нет «всё в порядке» и «демо» (статус сервера не известен)`, barGate, [
    'status-pill', tt('topbar.allOk'), tt('topbar.demoMode'),
  ]);
}

check('словарь: все ключи входа и кодов есть во всех трёх языках', () => {
  const need = ['common.close', 'topbar.logout', 'login.title', 'login.hint', 'login.password', 'login.submit', 'login.checking',
    'login.invalid', 'login.tooMany', 'login.network', 'login.generic', 'login.expired', 'login.demo',
    'drivers.codeNone', 'drivers.codeIssued', 'drivers.codeIssue', 'drivers.codeReissue', 'drivers.codeRevoke',
    'drivers.codeReissueConfirm', 'drivers.codeRevokeConfirm', 'drivers.codeShownOnce', 'drivers.codeSessionsNote',
    'drivers.codeCopy', 'drivers.codeCopyLink', 'drivers.codeCopied', 'drivers.codeError'];
  const missing = [];
  for (const l of LANGS) for (const k of need) if (!(k in STRINGS[l]) || !String(STRINGS[l][k]).trim()) missing.push(`${l}:${k}`);
  if (missing.length) throw new Error(missing.join(', '));
  // параметры {n}/{date} одинаковы во всех языках
  for (const k of ['login.tooMany', 'drivers.codeIssued']) {
    const ph = (str) => (str.match(/\{\w+\}/g) || []).sort().join();
    if (new Set(LANGS.map((l) => ph(STRINGS[l][k]))).size !== 1) throw new Error(`параметры разошлись: ${k}`);
  }
  return `${need.length} ключей`;
});

// ===== Отчёты по рейсам (раздел «Отчёты») =====
// Расчёт («опоздал / не опоздал», нарушения РТО) делает backend (app/services/reports.py, проверен его тестами);
// интерфейс только показывает готовые данные. Здесь проверяется, что показ верен на всех 3 языках, что у каждого
// состояния (загрузка, ошибка, пусто, данные) свой вид и что ни один ключ не потерян.
const REPORT_TZ_BEFORE = process.env.TZ;
process.env.TZ = 'UTC';

const iso = (h, m = 0) => `2026-01-05T${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:00+00:00`;
const REPORT_ROWS = [
  { route_id: 'r1', status: 'completed', plate_number: '01 A 123 BC', driver_name: 'Иван Петров', service_stops: 4, marked: 3, after_window: 1, failed: 1, on_time_pct: 67, last_mark_at: iso(13, 30) },
  { route_id: 'r2', status: 'active', plate_number: '10 B 777 KL', driver_name: null, service_stops: 2, marked: 0, after_window: 0, failed: 0, on_time_pct: null, last_mark_at: null },
];
const REPORT = {
  route_id: 'r1', status: 'completed', plate_number: '01 A 123 BC', driver_name: 'Иван Петров', generated_at: iso(20),
  schedule: { planned_start: iso(8), planned_end: iso(12), started_at: iso(8, 5), last_mark_at: iso(13, 30), finish_deviation_min: 90, planned_duration_min: 300, actual_duration_min: 325 },
  summary: { service_stops: 4, marked: 3, in_window: 1, before_window: 1, after_window: 1, failed: 1, skipped: 0, overdue: 0, pending: 0, not_done: 0, on_time_pct: 67, avg_deviation_min: 30, max_deviation_min: 90 },
  stops: [
    { sequence_no: 0, stop_type: 'depot', order_id: null, address: null, planned_arrival: iso(8), marked_at: null, deviation_min: null, window_start: null, window_end: null, verdict: 'other', failure_reason: null },
    { sequence_no: 1, stop_type: 'pickup', order_id: 'o1', address: 'ул. Навои, 1', planned_arrival: iso(9), marked_at: iso(9, 25), deviation_min: 25, window_start: iso(8), window_end: iso(10), verdict: 'in_window', failure_reason: null },
    { sequence_no: 2, stop_type: 'delivery', order_id: 'o1', address: 'пр. Амира Темура, 9', planned_arrival: iso(12), marked_at: iso(13, 30), deviation_min: 90, window_start: iso(11), window_end: iso(13), verdict: 'after_window', failure_reason: null },
    { sequence_no: 3, stop_type: 'pickup', order_id: 'o2', address: 'ул. Бабура, 5', planned_arrival: iso(10), marked_at: iso(8, 40), deviation_min: -80, window_start: iso(9), window_end: iso(11), verdict: 'before_window', failure_reason: null },
    { sequence_no: 4, stop_type: 'pickup', order_id: 'o3', address: 'ул. Мирзо, 2', planned_arrival: iso(11), marked_at: iso(11, 5), deviation_min: null, window_start: iso(10), window_end: iso(12), verdict: 'failed', failure_reason: 'client_unavailable' },
  ],
  rto: {
    available: true, driving_min: 325, limits: { max_continuous_driving_min: 270, min_short_break_min: 45, max_daily_driving_min: 540, min_daily_rest_min: 660 },
    violations: [
      { type: 'continuous_driving', started_at: iso(12, 35), ended_at: iso(13, 30), peak_min: 325, limit_min: 270, exceeded_by_min: 55, ongoing: false },
      { type: 'daily_driving', started_at: iso(14), ended_at: iso(15), peak_min: 600, limit_min: 540, exceeded_by_min: 60, ongoing: true },
    ],
    findings: [{ type: 'short_break', started_at: iso(10), duration_min: 10, required_min: 45 }],
  },
};
const CLEAN_REPORT = { ...REPORT, rto: { ...REPORT.rto, violations: [], findings: [] } };
const FINDINGS_ONLY_REPORT = { ...REPORT, rto: { ...REPORT.rto, violations: [] } };
const NO_RTO_REPORT = { ...REPORT, rto: { available: false, driving_min: null, violations: [], findings: [], limits: REPORT.rto.limits } };

LANGS.forEach((lang) => {
  const V = LANG_VALUES[lang];
  const t = V.t;
  const list = (over = {}) => renderToStaticMarkup(withLang(V, React.createElement(ReportList, {
    rows: REPORT_ROWS, selectedId: 'r1', onSelect: () => {}, filter: 'all', onFilterChange: () => {}, loading: false, error: null, onRetry: () => {}, ...over,
  })));
  const detail = (props) => renderToStaticMarkup(withLang(V, React.createElement(ReportDetail, { report: REPORT, loading: false, error: null, onRetry: () => {}, ...props })));

  // --- список
  let html = check(`ReportList [${lang}]: список`, () => list());
  checkContains(`ReportList [${lang}]: номер, водитель, статус и сводка по строкам`, html, [
    '01 A 123 BC', 'Иван Петров', '10 B 777 KL', t('reports.status.completed'), t('reports.status.active'),
    t('reports.row.marked', { marked: 3, total: 4 }), t('reports.row.onTime', { pct: 67 }),
    t('reports.row.afterWindow', { n: 1 }), t('reports.row.failed', { n: 1 }),
  ]);
  checkNotContains(`ReportList [${lang}]: у рейса без отметок нет процента, а «после окна/не получилось» — только когда есть`, html, [t('reports.row.onTime', { pct: 0 }), t('reports.row.afterWindow', { n: 0 }), t('reports.row.failed', { n: 0 })]);
  check(`ReportList [${lang}]: пустое имя водителя — прочерк, не «null»`, () => { if (html.includes('null') || html.includes('undefined')) throw new Error('в HTML лишнее'); return html; });
  const rowBtns = buttonsWithClass(html, 'report-row');
  check(`ReportList [${lang}]: ровно одна строка выбрана (aria-pressed=true), и это выбранный рейс`, () => {
    const pressed = rowBtns.filter((b) => b.includes('aria-pressed="true"'));
    if (rowBtns.length !== 2 || pressed.length !== 1 || !pressed[0].includes('01 A 123 BC')) throw new Error(`${rowBtns.length}/${pressed.length}`);
    return html;
  });
  const segs = buttonsWithClass(html, 'seg-btn');
  check(`ReportList [${lang}]: три фильтра, активен ровно «Все»`, () => {
    const on = segs.filter((b) => b.includes('aria-checked="true"'));
    if (segs.length !== 3 || on.length !== 1 || !on[0].includes(t('reports.filter.all'))) throw new Error(`${segs.length}/${on.length}`);
    return html;
  });
  const active = list({ filter: 'active' });
  check(`ReportList [${lang}]: при фильтре «Идущие» активна именно она`, () => {
    const on = buttonsWithClass(active, 'seg-btn').filter((b) => b.includes('aria-checked="true"'));
    if (on.length !== 1 || !on[0].includes(t('reports.filter.active'))) throw new Error('не та');
    return active;
  });
  checkContains(`ReportList [${lang}]: загрузка`, check(`ReportList [${lang}]: загрузка (рендер)`, () => list({ loading: true, rows: null })), [t('reports.loading')]);
  checkNotContains(`ReportList [${lang}]: во время загрузки строк нет`, list({ loading: true, rows: null }), ['report-row']);
  const err = check(`ReportList [${lang}]: ошибка (рендер)`, () => list({ error: t('reports.loadFailed'), rows: null }));
  checkContains(`ReportList [${lang}]: ошибка с кнопкой «Повторить» и role=alert`, err, [t('reports.loadFailed'), t('reports.retry'), 'role="alert"']);
  checkContains(`ReportList [${lang}]: пустой список — объяснение`, check(`ReportList [${lang}]: пусто (рендер)`, () => list({ rows: [] })), [t('reports.listEmpty')]);

  // --- подробный отчёт
  html = check(`ReportDetail [${lang}]: отчёт`, () => detail());
  checkContains(`ReportDetail [${lang}]: заголовок, статус, плитки итога`, html, [
    '01 A 123 BC', 'Иван Петров', t('reports.status.completed'), t('reports.sum.inWindow'), t('reports.sum.late'), t('reports.sum.failed'), t('reports.sum.early'),
  ]);
  checkNotContains(`ReportDetail [${lang}]: нулевые «Пропущено/Просрочено/Ожидается/Не выполнено» не засоряют итог`, html, [`>${t('reports.sum.skipped')}<`, `>${t('reports.sum.overdue')}<`, `>${t('reports.sum.pending')}<`, `>${t('reports.sum.notDone')}<`]);
  checkContains(`ReportDetail [${lang}]: доля «не позже окна» и отклонение`, html, [
    t('reports.sum.onTimeOf', { pct: 67, ok: 2, marked: 3 }),
    t('reports.sum.deviationValue', { avg: formatDeviation(30, t), max: formatDeviation(90, t) }),
  ]);
  checkContains(`ReportDetail [${lang}]: сроки и длительность план/факт`, html, [
    t('reports.sch.durationValue', { plan: formatDuration(300, t), fact: formatDuration(325, t) }), formatDeviation(90, t), '13:30', '08:05',
  ]);
  check(`ReportDetail [${lang}]: в таблице по строке на остановку (5) + заголовок`, () => {
    const rows = countOccurrences(html, '<tr');
    if (rows !== 6) throw new Error(`строк <tr>: ${rows}`);
    return html;
  });
  checkContains(`ReportDetail [${lang}]: у каждой остановки свой итог на нужном языке`, html, [
    t('reports.verdict.in_window'), t('reports.verdict.after_window'), t('reports.verdict.before_window'), t('reports.verdict.failed'),
  ]);
  checkContains(`ReportDetail [${lang}]: адреса, окна и отклонения со знаком (+ позже, − раньше плана)`, html, [
    'ул. Навои, 1', 'пр. Амира Темура, 9', '08:00', '10:00', formatDeviation(25, t), formatDeviation(-80, t),
  ]);
  check(`ReportDetail [${lang}]: знак отклонения: позже плана «+», раньше «−»`, () => {
    if (!formatDeviation(25, t).startsWith('+') || !formatDeviation(-80, t).startsWith('−')) throw new Error('знак');
    return html;
  });
  checkContains(`ReportDetail [${lang}]: причина «не получилось» — переведённая`, html, [failReasonLabel(t, 'client_unavailable')]);
  check(`ReportDetail [${lang}]: цвета строк по итогу (хорошо/плохо/внимание)`, () => {
    for (const cls of ['verdict-good', 'verdict-bad', 'verdict-warn', 'verdict-neutral']) if (!html.includes(cls)) throw new Error(`нет ${cls}`);
    return html;
  });
  checkContains(`ReportDetail [${lang}]: РТО — превышения с цифрами, «идёт сейчас», замечание о коротком перерыве, нормы`, html, [
    t('reports.rto.driving'), t('reports.rto.violations'), t('reports.rto.findings'),
    t('reports.rto.continuous', { peak: formatDuration(325, t), limit: formatDuration(270, t), over: formatDuration(55, t), from: formatDateTime(iso(12, 35), V.locale), to: formatDateTime(iso(13, 30), V.locale) }),
    t('reports.rto.ongoing'),
    t('reports.rto.shortBreak', { from: formatDateTime(iso(10), V.locale), dur: formatDuration(10, t), required: formatDuration(45, t) }),
    t('reports.rto.limits', { cont: formatDuration(270, t), brk: formatDuration(45, t), daily: formatDuration(540, t), rest: formatDuration(660, t) }),
  ]);
  checkNotContains(`ReportDetail [${lang}]: при нарушениях нет фразы «превышений не найдено»`, html, [t('reports.rto.clean')]);
  checkContains(`ReportDetail [${lang}]: пояснение «как читать отчёт» (три абзаца)`, html, [t('reports.note.title'), t('reports.note.mark'), t('reports.note.deviation'), t('reports.note.rto'), '<details']);
  const clean = check(`ReportDetail [${lang}]: РТО без нарушений (рендер)`, () => detail({ report: CLEAN_REPORT }));
  checkContains(`ReportDetail [${lang}]: без нарушений — «превышений не найдено» и время за рулём`, clean, [t('reports.rto.clean'), formatDuration(325, t)]);
  checkNotContains(`ReportDetail [${lang}]: без нарушений нет заголовков списков`, clean, [t('reports.rto.violations'), t('reports.rto.findings')]);
  const onlyFindings = check(`ReportDetail [${lang}]: только замечания о коротком перерыве (рендер)`, () => detail({ report: FINDINGS_ONLY_REPORT }));
  checkContains(`ReportDetail [${lang}]: замечание без превышения — «превышений не найдено» верно и показано вместе с замечанием`, onlyFindings, [t('reports.rto.clean'), t('reports.rto.findings')]);
  checkNotContains(`ReportDetail [${lang}]: без превышений нет заголовка «Превышения нормы»`, onlyFindings, [`<h4>${t('reports.rto.violations')}</h4>`]);
  const noRto = check(`ReportDetail [${lang}]: нет событий РТО (рендер)`, () => detail({ report: NO_RTO_REPORT }));
  checkContains(`ReportDetail [${lang}]: нет событий — прямо сказано, что проверять нечем (не «всё хорошо»)`, noRto, [t('reports.rto.noEvents')]);
  checkNotContains(`ReportDetail [${lang}]: нет событий — нет «превышений не найдено»`, noRto, [t('reports.rto.clean')]);
  checkContains(`ReportDetail [${lang}]: загрузка, когда показывать ещё нечего`, check(`ReportDetail [${lang}]: загрузка (рендер)`, () => detail({ loading: true, report: null })), [t('reports.loading')]);
  check(`ReportDetail [${lang}]: обновление открытого отчёта — прежний отчёт остаётся на экране, без «Загружаю…» (не мигает пустотой)`, () => {
    const h2 = detail({ loading: true });
    if (h2.includes(t('reports.loading')) || !h2.includes('01 A 123 BC') || !h2.includes('report-table')) throw new Error('отчёт пропал');
    return h2;
  });
  checkContains(`ReportDetail [${lang}]: ошибка`, check(`ReportDetail [${lang}]: ошибка (рендер)`, () => detail({ error: t('reports.networkFailed') })), [t('reports.networkFailed'), t('reports.retry'), 'role="alert"']);
  checkContains(`ReportDetail [${lang}]: рейс не выбран`, check(`ReportDetail [${lang}]: пусто (рендер)`, () => detail({ report: null })), [t('reports.pickRoute')]);
  const odd = check(`ReportDetail [${lang}]: незнакомые коды от более нового сервера (рендер)`, () => detail({ report: {
    ...REPORT, status: 'brand_new',
    stops: [{ ...REPORT.stops[1], verdict: 'teleported', stop_type: 'hovercraft' }],
    rto: { ...REPORT.rto, violations: [{ ...REPORT.rto.violations[0], type: 'mystery' }], findings: [{ ...REPORT.rto.findings[0], type: 'weird' }] },
  } }));
  checkContains(`ReportDetail [${lang}]: незнакомые коды показываются словами, а не ключами словаря`, odd, [t('reports.status.unknown'), t('reports.verdict.unknown'), t('reports.stop.unknown')]);
  checkNotContains(`ReportDetail [${lang}]: ни одного голого ключа словаря в выводе`, odd, ['reports.', 'undefined', 'NaN']);
  checkNotContains(`ReportDetail [${lang}]: обычный отчёт тоже без голых ключей`, html, ['reports.', 'undefined', 'NaN']);

  // --- шапка с вкладками
  const withTabs = check(`TopBar [${lang}]: с вкладками разделов`, () => renderToStaticMarkup(withLang(V, React.createElement(TopBar, { theme: 'light', onToggleTheme: () => {}, apiOnline: true, view: 'reports', onViewChange: () => {} }))));
  checkContains(`TopBar [${lang}]: три вкладки, переведённые`, withTabs, [t('topbar.viewPlan'), t('topbar.viewReports'), t('topbar.viewPositions'), 'role="tablist"']);
  check(`TopBar [${lang}]: выбрана ровно одна вкладка — «Отчёты»`, () => {
    const tabs = buttonsWithClass(withTabs, 'view-btn');
    const sel = tabs.filter((b) => b.includes('aria-selected="true"'));
    if (tabs.length !== 3 || sel.length !== 1 || !sel[0].includes(t('topbar.viewReports'))) throw new Error(`${tabs.length}/${sel.length}`);
    return withTabs;
  });
  checkNotContains(`TopBar [${lang}]: без обработчика (демо-режим) вкладок нет`, renderToStaticMarkup(withLang(V, React.createElement(TopBar, { theme: 'light', onToggleTheme: () => {}, apiOnline: false }))), ['role="tablist"', t('topbar.viewReports')]);
});

// --- форматирование (чистые функции) на всех языках
LANGS.forEach((lang) => {
  const t = LANG_VALUES[lang].t;
  check(`formatDuration [${lang}]`, () => {
    const cases = [[0, 0, 0], [45, 0, 45], [60, 1, 0], [305, 5, 5], [325.4, 5, 25], [-90, 1, 30]];
    for (const [min, h, m] of cases) {
      const got = formatDuration(min, t);
      const want = h > 0 ? t('reports.dur.hm', { h, m: String(m).padStart(2, '0') }) : t('reports.dur.m', { m });
      if (got !== want) throw new Error(`${min}: ${got} ≠ ${want}`);
    }
    if (formatDuration(null, t) !== '—' || formatDuration(undefined, t) !== '—' || formatDuration('x', t) !== '—') throw new Error('пустые значения');
    return 'ok';
  });
  check(`formatDeviation [${lang}]: знак и ноль`, () => {
    if (formatDeviation(0, t) !== t('reports.dur.m', { m: 0 })) throw new Error('ноль без знака');
    if (formatDeviation(12, t) !== `+${t('reports.dur.m', { m: 12 })}`) throw new Error('+');
    if (formatDeviation(-5, t) !== `−${t('reports.dur.m', { m: 5 })}`) throw new Error('−');
    if (formatDeviation(0.4, t) !== t('reports.dur.m', { m: 0 })) throw new Error('0.4 → 0, без «+0»');
    if (formatDeviation(null, t) !== '—') throw new Error('null');
    return 'ok';
  });
  check(`verdictLabel [${lang}]: все коды переведены, незнакомый — «неизвестно»`, () => {
    for (const v of REPORT_VERDICTS) if (!verdictLabel(t, v) || verdictLabel(t, v).startsWith('reports.')) throw new Error(v);
    if (verdictLabel(t, 'zzz') !== t('reports.verdict.unknown')) throw new Error('неизвестный');
    return 'ok';
  });
});
check('formatDateTime: дата и время; пустое и мусор — прочерк', () => {
  const s = formatDateTime(iso(9, 20), 'ru-RU');
  if (!s.includes('09:20') || !s.includes('05')) throw new Error(s);
  if (formatDateTime(null) !== '—' || formatDateTime('мусор') !== '—' || formatDateTime('') !== '—') throw new Error('пусто');
  return s;
});
check('verdictTone: окраска по итогу', () => {
  const want = { in_window: 'good', after_window: 'bad', failed: 'bad', overdue: 'bad', not_done: 'bad', before_window: 'warn', skipped: 'warn', pending: 'neutral', other: 'neutral', zzz: 'neutral' };
  for (const [v, tone] of Object.entries(want)) if (verdictTone(v) !== tone) throw new Error(`${v}: ${verdictTone(v)} ≠ ${tone}`);
  return 'ok';
});

// Подстановки {…} в переводах разошлись бы незаметно (в одном языке забыли {pct}): проверяем ВСЕ ключи отчётов.
check('reports.*: подстановки {…} одинаковы во всех трёх языках', () => {
  const ph = (str) => (String(str).match(/\{\w+\}/g) || []).sort().join();
  const bad = Object.keys(STRINGS.ru).filter((k) => k.startsWith('reports.') || k.startsWith('topbar.view'))
    .filter((k) => new Set(LANGS.map((l) => ph(STRINGS[l][k]))).size !== 1);
  if (bad.length) throw new Error(bad.join(', '));
  return 'ok';
});
check('reports.*: ни один перевод не пуст и не равен своему ключу', () => {
  const bad = [];
  for (const l of LANGS) for (const [k, v] of Object.entries(STRINGS[l])) if ((k.startsWith('reports.') || k.startsWith('topbar.view')) && (!String(v).trim() || v === k)) bad.push(`${l}:${k}`);
  if (bad.length) throw new Error(bad.join(', '));
  return 'ok';
});
check('reports.*: каждый ключ, на который ссылаются компоненты, есть в словаре (и динамические тоже)', () => {
  const files = ['ReportList', 'ReportDetail', 'ReportsView', 'TopBar'].map((n) => fs.readFileSync(new URL(`../src/components/${n}.jsx`, import.meta.url), 'utf8'))
    .concat(fs.readFileSync(new URL('../src/utils.js', import.meta.url), 'utf8'));
  const literal = [...new Set(files.flatMap((src) => [...src.matchAll(/'((?:reports|topbar)\.[A-Za-z_.]+)'/g)].map((m) => m[1])))];
  const dynamic = [
    ...['all', 'active', 'completed'].map((f) => `reports.filter.${f}`),
    ...['active', 'completed', 'planned', 'draft', 'cancelled', 'unknown'].map((x) => `reports.status.${x}`),
    ...['pickup', 'delivery', 'depot', 'refuel', 'rest', 'unknown'].map((x) => `reports.stop.${x}`),
    ...[...REPORT_VERDICTS, 'unknown'].map((x) => `reports.verdict.${x}`),
  ];
  const missing = [...literal, ...dynamic].filter((k) => !(k in STRINGS.ru));
  if (missing.length) throw new Error(missing.join(', '));
  return `${literal.length + dynamic.length} ключей`;
});

if (REPORT_TZ_BEFORE === undefined) delete process.env.TZ; else process.env.TZ = REPORT_TZ_BEFORE;

// ===== «На рейсе»: позиции водителей =====
const POS_ROWS = [
  { route_id: 'p1', driver_id: 'd1', driver_name: 'Азиз Каримов', plate_number: '01 A 123 BC',
    position: { lat: 41.311081, lon: 69.240562, accuracy_m: 12.4, speed_kmh: 72, heading_deg: 90, recorded_at: iso(11, 59), age_s: 45, freshness: 'live', map_url: 'https://www.openstreetmap.org/?mlat=41.311081&mlon=69.240562#map=15/41.311081/69.240562' } },
  { route_id: 'p2', driver_id: 'd2', driver_name: 'Бахтиёр Юсупов', plate_number: '10 B 777 KL',
    position: { lat: 40.1, lon: 68.9, accuracy_m: null, speed_kmh: null, heading_deg: null, recorded_at: iso(11, 50), age_s: 600, freshness: 'stale', map_url: 'https://www.openstreetmap.org/?mlat=40.100000&mlon=68.900000#map=15/40.100000/68.900000' } },
  { route_id: 'p3', driver_id: 'd3', driver_name: 'Илья Петров', plate_number: '20 C 555 MN',
    position: { lat: 39.5, lon: 67.1, accuracy_m: 30, speed_kmh: 0, heading_deg: 10, recorded_at: iso(10), age_s: 7300, freshness: 'lost', map_url: 'https://www.openstreetmap.org/?mlat=39.500000&mlon=67.100000#map=15/39.500000/67.100000' } },
  { route_id: 'p4', driver_id: 'd4', driver_name: null, plate_number: null, position: null },
];

LANGS.forEach((lang) => {
  const V = LANG_VALUES[lang];
  const t = V.t;
  const panel = (props = {}) => renderToStaticMarkup(withLang(V, React.createElement(PositionsPanel, {
    rows: POS_ROWS, loading: false, error: null, onRetry: () => {}, onRefresh: () => {}, updatedAt: iso(12), ...props,
  })));
  const html = check(`PositionsPanel [${lang}]: таблица`, () => panel());
  checkContains(`PositionsPanel [${lang}]: заголовок, столбцы, «Обновлено» и пояснение про экран и отсутствие истории`, html, [
    t('positions.title'), t('positions.col.vehicle'), t('positions.col.driver'), t('positions.col.state'), t('positions.col.speed'),
    t('positions.col.coords'), t('positions.col.map'), t('positions.updatedAt', { time: formatDateTime(iso(12), V.locale) }), t('positions.note'),
  ]);
  check(`PositionsPanel [${lang}]: по строке на рейс (4) + заголовок`, () => {
    const n = countOccurrences(html, '<tr');
    if (n !== 5) throw new Error(`строк <tr>: ${n}`);
    return html;
  });
  checkContains(`PositionsPanel [${lang}]: у каждой позиции свой ярлык свежести и возраст`, html, [
    t('positions.fresh.live'), t('positions.fresh.stale'), t('positions.fresh.lost'),
    t('positions.age.s', { n: 45 }), t('positions.age.m', { n: 10 }), formatAge(7300, t),
  ]);
  check(`PositionsPanel [${lang}]: ярлыки окрашены по свежести (live/stale/lost)`, () => {
    for (const cls of ['fresh-badge live', 'fresh-badge stale', 'fresh-badge lost', 'fresh-badge none']) if (!html.includes(cls)) throw new Error(cls);
    return html;
  });
  check(`PositionsPanel [${lang}]: свежесть записана в строке (data-freshness) — для проверок и скриптов`, () => {
    for (const f of ['live', 'stale', 'lost', 'none']) if (!html.includes(`data-freshness="${f}"`)) throw new Error(f);
    return html;
  });
  checkContains(`PositionsPanel [${lang}]: водитель без позиции — явное «позиции пока нет», не пустая ячейка`, html, [t('positions.noData')]);
  checkContains(`PositionsPanel [${lang}]: скорость, координаты (5 знаков) и точность`, html, [
    t('positions.speed', { kmh: 72 }), '41.31108, 69.24056', t('positions.accuracy', { m: 12 }), t('positions.speed', { kmh: 0 }),
  ]);
  check(`PositionsPanel [${lang}]: нулевая скорость — это «0 км/ч», а неизвестная — прочерк`, () => {
    if (!html.includes(t('positions.speed', { kmh: 0 }))) throw new Error('0');
    const row2 = html.split('data-freshness="stale"')[1].split('</tr>')[0];
    if (row2.includes(t('positions.speed', { kmh: 0 })) || !row2.includes('—')) throw new Error('неизвестная скорость показана числом');
    return html;
  });
  check(`PositionsPanel [${lang}]: нет точности — не выводится «±null м»`, () => {
    const row2 = html.split('data-freshness="stale"')[1].split('</tr>')[0];
    if (row2.includes('±') || row2.includes('null')) throw new Error(row2.slice(0, 300));
    return html;
  });
  check(`PositionsPanel [${lang}]: ссылка на карту открывается в новой вкладке БЕЗ доступа к окну диспетчера (rel=noopener)`, () => {
    const links = html.match(/<a [^>]*>/g) || [];
    if (links.length !== 3) throw new Error(`ссылок: ${links.length}`);
    if (!links.every((a) => a.includes('target="_blank"') && a.includes('noopener') && a.includes('href="https://www.openstreetmap.org/'))) throw new Error(links.join(' '));
    return html;
  });
  checkContains(`PositionsPanel [${lang}]: подпись ссылки переведена`, html, [t('positions.openMap')]);
  checkNotContains(`PositionsPanel [${lang}]: без имени и номера — прочерк, не «null»`, html, ['>null<', 'undefined', 'NaN']);

  const hostile = check(`PositionsPanel [${lang}]: враждебная ссылка и незнакомая свежесть (рендер)`, () => panel({ rows: [
    { ...POS_ROWS[0], position: { ...POS_ROWS[0].position, map_url: 'javascript:alert(1)', freshness: 'quantum' } },
  ] }));
  checkNotContains(`PositionsPanel [${lang}]: ссылка не http(s) не попадает в href`, hostile, ['javascript:', '<a ']);
  checkContains(`PositionsPanel [${lang}]: незнакомая свежесть — «неизвестно», а не голый ключ`, hostile, [t('positions.fresh.unknown'), 'fresh-badge unknown']);
  checkContains(`PositionsPanel [${lang}]: загрузка`, check(`PositionsPanel [${lang}]: загрузка (рендер)`, () => panel({ loading: true, rows: null })), [t('positions.loading')]);
  checkNotContains(`PositionsPanel [${lang}]: во время загрузки таблицы нет`, panel({ loading: true, rows: null }), ['<table']);
  checkContains(`PositionsPanel [${lang}]: ошибка с «Повторить» и role=alert`, check(`PositionsPanel [${lang}]: ошибка (рендер)`, () => panel({ error: t('positions.networkFailed'), rows: null })), [t('positions.networkFailed'), t('positions.retry'), 'role="alert"']);
  checkNotContains(`PositionsPanel [${lang}]: при ошибке прежняя таблица НЕ показывается (устаревшие позиции вводили бы в заблуждение)`, panel({ error: 'x', rows: POS_ROWS }), ['<table', t('positions.fresh.live')]);
  checkContains(`PositionsPanel [${lang}]: нет идущих рейсов`, check(`PositionsPanel [${lang}]: пусто (рендер)`, () => panel({ rows: [] })), [t('positions.empty')]);
  checkNotContains(`PositionsPanel [${lang}]: без «Обновлено», пока не загружено ни разу`, panel({ updatedAt: null }), [t('positions.updatedAt', { time: '' }).split('{')[0].trim() || '@@']);
  checkNotContains(`PositionsPanel [${lang}]: ни одного голого ключа словаря`, html, ['positions.', 'topbar.']);
});

check('formatAge: секунды, минуты, часы; граница минуты и часа; пустое и отрицательное', () => {
  for (const lang of LANGS) {
    const t = LANG_VALUES[lang].t;
    const cases = [[0, t('positions.age.s', { n: 0 })], [59, t('positions.age.s', { n: 59 })], [60, t('positions.age.m', { n: 1 })],
      [3599, t('positions.age.m', { n: 59 })], [3600, t('positions.age.h', { h: 1, m: '00' })], [3900, t('positions.age.h', { h: 1, m: '05' })],
      [-30, t('positions.age.s', { n: 0 })], [7300, t('positions.age.h', { h: 2, m: '01' })]];
    for (const [sec, want] of cases) if (formatAge(sec, t) !== want) throw new Error(`${lang} ${sec}: ${formatAge(sec, t)} ≠ ${want}`);
    if (formatAge(null, t) !== '—' || formatAge(undefined, t) !== '—' || formatAge('x', t) !== '—') throw new Error('пустое');
  }
  return 'ok';
});
check('freshnessLabel: все коды переведены, незнакомый — «неизвестно»', () => {
  for (const lang of LANGS) {
    const t = LANG_VALUES[lang].t;
    for (const c of POSITION_FRESHNESS) if (!freshnessLabel(t, c) || freshnessLabel(t, c).startsWith('positions.')) throw new Error(`${lang} ${c}`);
    if (freshnessLabel(t, 'zzz') !== t('positions.fresh.unknown')) throw new Error('неизвестный');
  }
  return 'ok';
});
check('safeMapUrl: только http(s); javascript:, data:, пустое и не строка — null', () => {
  if (safeMapUrl('https://www.openstreetmap.org/?mlat=1') === null || safeMapUrl('http://a.b') === null) throw new Error('обычные ссылки');
  for (const bad of ['javascript:alert(1)', 'JAVASCRIPT:alert(1)', 'data:text/html,x', '//evil.example', ' https://x', '', null, undefined, 42, {}]) {
    if (safeMapUrl(bad) !== null) throw new Error(String(bad));
  }
  return 'ok';
});
check('positions.*: подстановки {…} одинаковы во всех трёх языках, переводы не пусты', () => {
  const ph = (str) => (String(str).match(/\{\w+\}/g) || []).sort().join();
  const keys = Object.keys(STRINGS.ru).filter((k) => k.startsWith('positions.') || k === 'topbar.viewPositions');
  const bad = keys.filter((k) => new Set(LANGS.map((l) => ph(STRINGS[l][k]))).size !== 1 || LANGS.some((l) => !String(STRINGS[l][k]).trim() || STRINGS[l][k] === k));
  if (bad.length) throw new Error(bad.join(', '));
  return `${keys.length} ключей`;
});
check('positions.*: ключи, на которые ссылаются компоненты, есть в словаре', () => {
  const files = ['PositionsPanel', 'PositionsView'].map((n) => fs.readFileSync(new URL(`../src/components/${n}.jsx`, import.meta.url), 'utf8'))
    .concat(fs.readFileSync(new URL('../src/utils.js', import.meta.url), 'utf8'), fs.readFileSync(new URL('../src/components/TopBar.jsx', import.meta.url), 'utf8'));
  const literal = [...new Set(files.flatMap((src) => [...src.matchAll(/'((?:positions|topbar)\.[A-Za-z_.]+)'/g)].map((m) => m[1])))];
  const dynamic = POSITION_FRESHNESS.concat(['unknown']).map((c) => `positions.fresh.${c}`);
  const missing = [...literal, ...dynamic].filter((k) => !(k in STRINGS.ru));
  if (missing.length) throw new Error(missing.join(', '));
  return `${literal.length + dynamic.length} ключей`;
});


// ===== Учётные записи диспетчеров, журнал действий, смена пароля =====

const ACCOUNTS = [
  { id: 'a1', login: 'boss', full_name: 'Главный Админ', is_admin: true, is_active: true, created_at: '2026-10-01T08:00:00Z' },
  { id: 'a2', login: 'dima', full_name: 'Дмитрий Диспетчер', is_admin: false, is_active: true, created_at: '2026-10-02T08:00:00Z' },
  { id: 'a3', login: 'olga', full_name: 'Ольга Бывшая', is_admin: false, is_active: false, created_at: '2026-10-03T08:00:00Z' },
];
const AUDIT = [
  { id: 3, at: '2026-10-16T09:00:00Z', action: 'account_updated', target_type: 'user', target_id: 'a3', detail: { login: 'olga', is_active: false }, actor_login: 'boss', actor_name: 'Главный Админ' },
  { id: 2, at: '2026-10-16T08:30:00Z', action: 'driver_code_issued', target_type: 'driver', target_id: 'd1', detail: null, actor_login: 'dima', actor_name: 'Дмитрий Диспетчер' },
  { id: 1, at: '2026-10-16T08:00:00Z', action: 'login', target_type: null, target_id: null, detail: null, actor_login: null, actor_name: null },
];
const count = (html, needle) => html.split('&#x27;').join("'").split('&quot;').join('"').split('&amp;').join('&').split(`>${needle}<`).length - 1;

for (const lang of LANGS) {
  const tt = LANG_VALUES[lang].t;
  const R = (el) => renderToStaticMarkup(withLang(LANG_VALUES[lang], el));
  const noop = async () => {};
  const panelProps = { accounts: ACCOUNTS, audit: AUDIT, meLogin: 'boss', lang, t: tt, onCreate: noop, onUpdate: noop, onResetPassword: noop, onRefresh: noop, busy: false, notice: null };

  const gate = check(`LoginGate [${lang}]: с полем логина`, () => R(React.createElement(LoginGate, { onSubmit: async () => {}, onDemo: () => {}, notice: null, t: tt })));
  checkContains(`LoginGate [${lang}]: есть поле «логин» (username) и «пароль», «Войти» неактивна`, gate, [tt('login.login'), 'autoComplete="username"'.replace('autoComplete', 'autoComplete'), 'login-submit" disabled']);
  for (const [notice, key] of [['expired', 'login.expired'], ['revoked', 'login.revoked'], ['disabled', 'login.accountDisabledNotice']]) {
    checkContains(`LoginGate [${lang}]: сообщение «${notice}»`, R(React.createElement(LoginGate, { onSubmit: noop, notice, t: tt })), [tt(key), 'role="status"']);
  }
  checkNotContains(`LoginGate [${lang}]: неизвестный повод — без сообщения`, R(React.createElement(LoginGate, { onSubmit: noop, notice: 'zzz', t: tt })), ['role="status"', 'login-notice']);

  const adminBar = check(`TopBar [${lang}]: администратор`, () => R(React.createElement(TopBar, {
    theme: 'light', onToggleTheme: () => {}, apiOnline: true, onLogout: () => {}, view: 'plan', onViewChange: () => {},
    account: { login: 'boss', full_name: 'Главный Админ', is_admin: true }, onChangePassword: () => {},
  })));
  checkContains(`TopBar [${lang}]: имя, «сменить пароль» и вкладка учётных записей у администратора`, adminBar, ['Главный Админ', tt('topbar.changePassword'), tt('topbar.viewAccounts')]);
  const dispBar = check(`TopBar [${lang}]: диспетчер`, () => R(React.createElement(TopBar, {
    theme: 'light', onToggleTheme: () => {}, apiOnline: true, onLogout: () => {}, view: 'plan', onViewChange: () => {},
    account: { login: 'dima', full_name: 'Дмитрий Диспетчер', is_admin: false }, onChangePassword: () => {},
  })));
  checkContains(`TopBar [${lang}]: диспетчеру видны имя и «сменить пароль»`, dispBar, ['Дмитрий Диспетчер', tt('topbar.changePassword')]);
  checkNotContains(`TopBar [${lang}]: у обычного диспетчера НЕТ вкладки учётных записей`, dispBar, [tt('topbar.viewAccounts')]);
  checkNotContains(`TopBar [${lang}]: без account нет ни имени, ни смены пароля`, R(React.createElement(TopBar, {
    theme: 'light', onToggleTheme: () => {}, apiOnline: true, onLogout: () => {}, view: 'plan', onViewChange: () => {},
  })), ['topbar-user', tt('topbar.changePassword'), tt('topbar.viewAccounts')]);

  const panel = check(`AccountsPanel [${lang}]: список и журнал`, () => R(React.createElement(AccountsPanel, panelProps)));
  checkContains(`AccountsPanel [${lang}]: имена, логины, роли, статусы`, panel, [
    'Главный Админ', 'dima', 'Ольга Бывшая', tt('account.roleAdmin'), tt('account.roleDispatcher'), tt('account.active'), tt('account.disabled'), tt('account.you'),
  ]);
  const dis = count(panel, tt('account.disable')), ena = count(panel, tt('account.enable'));
  const mkA = count(panel, tt('account.makeAdmin')), mkD = count(panel, tt('account.makeDispatcher')), rst = count(panel, tt('account.resetPassword'));
  check(`AccountsPanel [${lang}]: у СВОЕЙ строки нет «отключить» и «снять роль» (отключить — 1, включить — 1, сделать админом — 2, сделать диспетчером — 0, сбросить пароль — 3)`, () => {
    if (dis !== 1 || ena !== 1 || mkA !== 2 || mkD !== 0 || rst !== 3) throw new Error(`отключить ${dis}, включить ${ena}, сделать админом ${mkA}, диспетчером ${mkD}, сбросить ${rst}`);
    return 'ok';
  });
  checkContains(`AccountsPanel [${lang}]: журнал — кто, что и подробности`, panel, [
    tt('audit.title'), tt('audit.action.accountUpdated'), 'olga', tt('audit.detail.disabled'), tt('audit.action.driverCodeIssued'), tt('audit.action.login'), tt('audit.unknownActor'),
  ]);
  checkContains(`AccountsPanel [${lang}]: форма создания с подсказкой про логин и пароль`, panel, [tt('account.create'), tt('account.loginRule'), tt('account.createSubmit')]);
  checkContains(`AccountsPanel [${lang}]: «Создать» неактивна, пока форма пуста`, panel, ['btn-primary small" disabled']);
  checkContains(`AccountsPanel [${lang}]: журнал пуст — сказано`, R(React.createElement(AccountsPanel, { ...panelProps, audit: [] })), [tt('audit.empty')]);
  checkContains(`AccountsPanel [${lang}]: сообщение об ошибке — role=alert, об успехе — role=status`,
    R(React.createElement(AccountsPanel, { ...panelProps, notice: { type: 'error', text: 'ОШИБКА-ТЕКСТ' } })), ['ОШИБКА-ТЕКСТ', 'role="alert"']);
  checkContains(`AccountsPanel [${lang}]: успех`, R(React.createElement(AccountsPanel, { ...panelProps, notice: { type: 'success', text: 'УСПЕХ-ТЕКСТ' } })), ['УСПЕХ-ТЕКСТ', 'role="status"']);
  checkNotContains(`AccountsPanel [${lang}]: ни «undefined», ни «[object», ни сырых ключей`, panel, ['undefined', '[object', 'account.', 'audit.', '{n}']);
  checkContains(`AccountsView [${lang}]: до загрузки — «загружаем»`, R(React.createElement(AccountsView, { api: { listAccounts: () => new Promise(() => {}), listAudit: () => new Promise(() => {}) }, meLogin: 'boss' })), [tt('account.loading')]);

  const dlg = check(`ChangePasswordDialog [${lang}]: диалог`, () => R(React.createElement(ChangePasswordDialog, { t: tt, onClose: () => {}, onSubmit: noop })));
  checkContains(`ChangePasswordDialog [${lang}]: три поля пароля с правильными autocomplete, role=dialog, кнопка неактивна`, dlg, [
    tt('account.pw.current'), tt('account.pw.new'), tt('account.pw.repeat'), 'autoComplete="current-password"', 'autoComplete="new-password"',
    'role="dialog"', 'aria-modal="true"', 'btn-primary" disabled', tt('account.pw.hint', { n: 10 }),
  ]);
  check(`ChangePasswordDialog [${lang}]: autocomplete точный: прежний — current-password (1), новый и повтор — new-password (2)`, () => {
    const n = (needle) => dlg.split(needle).length - 1;
    if (n('autoComplete="current-password"') !== 1 || n('autoComplete="new-password"') !== 2) throw new Error(`${n('autoComplete="current-password"')}/${n('autoComplete="new-password"')}`);
    return 'ok';
  });
  checkNotContains(`ChangePasswordDialog [${lang}]: нет сырых ключей и неподставленных значений`, dlg, ['account.', '{n}', 'undefined']);

  // тексты ошибок: каждый код — свой осмысленный текст на языке интерфейса
  const errors = [
    { network: true }, { status: 429, retryAfter: 600 }, { status: 429 }, { code: 'login_taken' }, { code: 'invalid_login' }, { code: 'invalid_name' },
    { code: 'wrong_current_password' }, { code: 'cannot_modify_self' }, { code: 'last_admin' }, { code: 'not_found' }, { code: 'forbidden_admin' },
    ...['too_short', 'too_long', 'placeholder', 'same_as_login', 'unchanged', 'zzz'].map((reason) => ({ code: 'weak_password', reason })),
    { code: 'zzz' }, null,
  ];
  check(`accountErrorText [${lang}]: ${errors.length} случаев — ни пустого, ни сырого, ни неподставленного текста`, () => {
    const bad = errors.map((e) => [e, accountErrorText(tt, e)]).filter(([, x]) => !x || /undefined|\[object|\{[a-z]+\}|^account\.|^audit\./.test(x));
    if (bad.length) throw new Error(JSON.stringify(bad.slice(0, 3)));
    const distinct = new Set(errors.map((e) => accountErrorText(tt, e)));
    if (distinct.size < 14) throw new Error(`слишком мало разных текстов: ${distinct.size}`);
    return 'ok';
  });
  check(`accountErrorText [${lang}]: каждый код → ровно свой текст (точная таблица)`, () => {
    const table = [
      [{ network: true }, 'account.err.network'], [{ code: 'login_taken' }, 'account.err.loginTaken'], [{ code: 'invalid_login' }, 'account.err.invalidLogin'],
      [{ code: 'invalid_name' }, 'account.err.invalidName'], [{ code: 'wrong_current_password' }, 'account.err.wrongCurrent'],
      [{ code: 'cannot_modify_self' }, 'account.err.self'], [{ code: 'last_admin' }, 'account.err.lastAdmin'], [{ code: 'not_found' }, 'account.err.notFound'],
      [{ code: 'forbidden_admin' }, 'account.err.forbidden'], [{ code: 'weak_password', reason: 'too_short' }, 'account.err.pw.tooShort'],
      [{ code: 'weak_password', reason: 'too_long' }, 'account.err.pw.tooLong'], [{ code: 'weak_password', reason: 'placeholder' }, 'account.err.pw.placeholder'],
      [{ code: 'weak_password', reason: 'same_as_login' }, 'account.err.pw.sameAsLogin'], [{ code: 'weak_password', reason: 'unchanged' }, 'account.err.pw.unchanged'],
      [{ code: 'weak_password', reason: 'zzz' }, 'account.err.pw.weak'], [{ code: 'zzz' }, 'account.err.generic'], [null, 'account.err.generic'],
    ];
    const bad = table.filter(([e, k]) => accountErrorText(tt, e) !== tt(k)).map(([e, k]) => `${JSON.stringify(e)} → ожидалось ${k}`);
    if (bad.length) throw new Error(bad.join('; '));
    return `${table.length} кодов`;
  });
  check(`accountErrorText [${lang}]: время ожидания — в минутах, вверх`, () => {
    const x = accountErrorText(tt, { status: 429, retryAfter: 601 });
    if (!x.includes('11')) throw new Error(x);
    return x;
  });
  check(`audit [${lang}]: подписи всех ${AUDIT_ACTIONS.length} действий журнала переведены и различаются`, () => {
    const labels = AUDIT_ACTIONS.map((a) => auditActionText(tt, a));
    if (labels.some((x) => !x || x.startsWith('audit.'))) throw new Error(labels.join('|'));
    if (new Set(labels).size !== labels.length) throw new Error('есть одинаковые подписи');
    if (auditActionText(tt, 'some_new_action') !== 'some_new_action') throw new Error('неизвестное действие должно показываться как есть');
    return 'ok';
  });
}

check('accountErrors: waitMinutes округляет вверх и не даёт «0 минут»', () => {
  const got = [waitMinutes(1), waitMinutes(60), waitMinutes(61), waitMinutes(599.5), waitMinutes(0), waitMinutes(undefined), waitMinutes('x')];
  if (got.join() !== '1,1,2,10,1,1,1') throw new Error(got.join());
  return got.join();
});
check('accountErrors: причина принудительного выхода → сообщение на экране входа', () => {
  const got = [noticeForUnauthorized({ code: 'account_disabled' }), noticeForUnauthorized({ code: 'session_revoked' }),
    noticeForUnauthorized({ code: 'token_expired' }), noticeForUnauthorized({ code: 'token_invalid' }), noticeForUnauthorized(null)];
  if (got.join() !== 'disabled,revoked,expired,expired,expired') throw new Error(got.join());
  return got.join();
});
check('auditDetailText: что именно сделали с записью', () => {
  const t = LANG_VALUES.ru.t;
  const x = (action, detail) => auditDetailText(t, { action, target_type: 'user', detail });
  const got = [x('account_created', { login: 'ali', is_admin: true }), x('account_updated', { login: 'ali', is_active: false }),
    x('account_updated', { login: 'ali', is_active: true, is_admin: false, full_name: 'N' }), x('login', null), x('password_reset', { login: 'ali' })];
  if (got[0] !== 'ali · администратор' || got[1] !== 'ali · отключена' || got[2] !== 'ali · включена · теперь диспетчер · имя изменено' || got[3] !== '' || got[4] !== 'ali') throw new Error(JSON.stringify(got));
  return 'ok';
});
check('словарь: все ключи account.*, audit.*, login.*, topbar.*, на которые ссылаются файлы входа и учётных записей, есть во всех языках', () => {
  const files = ['components/AccountsPanel.jsx', 'components/AccountsView.jsx', 'components/ChangePasswordDialog.jsx', 'components/LoginGate.jsx', 'components/TopBar.jsx', 'accountErrors.js']
    .map((f) => fs.readFileSync(new URL(`../src/${f}`, import.meta.url), 'utf8'));
  const keys = [...new Set(files.flatMap((src) => [...src.matchAll(/'((?:account|audit|login|topbar)\.[A-Za-z_.]+)'/g)].map((m) => m[1])))];
  const missing = [];
  for (const lang of LANGS) for (const k of keys) if (!(k in STRINGS[lang])) missing.push(`${lang}:${k}`);
  if (missing.length) throw new Error(missing.slice(0, 8).join(', '));
  return `${keys.length} ключей × ${LANGS.length} языка`;
});
check('словарь: наборы ключей account.*/audit.*/login.* одинаковы во всех трёх языках', () => {
  const keys = (l) => Object.keys(STRINGS[l]).filter((k) => /^(account|audit|login)\./.test(k)).sort().join();
  if (keys('uz') !== keys('ru') || keys('en') !== keys('ru')) throw new Error('наборы ключей разошлись');
  return 'ok';
});

// ----- api.js: разбор ответа и реакция на 401 (на настоящем коде через esbuild, fetch подменён) -----
{
  const esbuild = process.env.ESBUILD || new URL('../node_modules/.bin/esbuild', import.meta.url).pathname;
  const out = path.join(os.tmpdir(), `logist-api-check-${process.pid}.mjs`);
  let ok = true;
  try {
    execFileSync(esbuild, [new URL('../src/api.js', import.meta.url).pathname, '--bundle', '--format=esm', `--outfile=${out}`,
      "--define:import.meta.env.VITE_API_URL=\"http://api.test\"", '--log-level=error']);
  } catch (e) {
    ok = false;
    check('api.js: сборка для проверки', () => { throw new Error(`esbuild не запустился (${esbuild}): ${e.message.slice(0, 80)}`); });
  }
  if (ok) {
    const mod = await import(`${out}?${Date.now()}`);
    const realFetch = globalThis.fetch;
    const respond = (status, body, headers = {}) => async () => ({
      ok: status >= 200 && status < 300, status, statusText: 'x',
      headers: { get: (k) => headers[k] ?? null },
      json: async () => { if (body === undefined) throw new Error('no json'); return body; },
    });
    const run = async (fetchImpl, fn) => { globalThis.fetch = fetchImpl; try { return await fn(); } catch (e) { return e; } finally { globalThis.fetch = realFetch; } };
    let unauthorized = [];
    mod.setUnauthorizedHandler((e) => unauthorized.push(e.code));

    mod.setAuthToken('TOKEN-A');
    let err = await run(respond(401, { detail: { code: 'session_revoked', message: 'x' } }), () => mod.api.getMe());
    check('api: 401 на запрос с текущим токеном → вызван обработчик выхода с кодом причины', () => {
      if (unauthorized.join() !== 'session_revoked' || err.status !== 401 || err.code !== 'session_revoked') throw new Error(JSON.stringify([unauthorized, err.status, err.code]));
      return 'ok';
    });

    unauthorized = [];
    // запрос ушёл со старым токеном, а пока он летел, человек сменил пароль и получил новый токен
    err = await run(async (...a) => { mod.setAuthToken('TOKEN-B'); return respond(401, { detail: { code: 'session_revoked', message: 'x' } })(...a); }, () => mod.api.getMe());
    check('api: 401 на запрос, ушедший со СТАРЫМ токеном (пока сменили пароль), НЕ выбрасывает на вход', () => {
      if (unauthorized.length !== 0) throw new Error(`обработчик вызван: ${unauthorized}`);
      if (err.status !== 401) throw new Error('ошибка должна дойти до вызывающего');
      if (mod.getAuthToken() !== 'TOKEN-B') throw new Error('новый токен потерян');
      return 'ok';
    });

    err = await run(respond(401, { detail: { code: 'invalid_credentials', message: 'x' } }), () => mod.api.login('dima', 'bad'));
    check('api: 401 на самом входе (неверный пароль) не считается «сессия кончилась»', () => {
      if (unauthorized.length !== 0) throw new Error('обработчик вызван на экране входа');
      if (err.status !== 401 || err.code !== 'invalid_credentials') throw new Error(JSON.stringify([err.status, err.code]));
      return 'ok';
    });

    err = await run(respond(403, { detail: { code: 'wrong_current_password', message: 'x' } }), () => mod.api.changePassword('a', 'b'));
    check('api: неверный прежний пароль (403) не разлогинивает', () => {
      if (unauthorized.length !== 0 || err.status !== 403 || err.code !== 'wrong_current_password') throw new Error(JSON.stringify([unauthorized, err.status, err.code]));
      return 'ok';
    });

    err = await run(respond(422, { detail: { code: 'weak_password', reason: 'too_short', message: 'x' } }), () => mod.api.createAccount({}));
    check('api: причина (reason) отказа доходит до интерфейса', () => { if (err.reason !== 'too_short' || err.code !== 'weak_password') throw new Error(err.reason); return 'ok'; });

    err = await run(respond(429, { detail: { code: 'too_many_attempts', message: 'x', retry_after_s: 123 } }), () => mod.api.login('a', 'b'));
    check('api: retry_after_s доходит как retryAfter', () => { if (err.retryAfter !== 123) throw new Error(err.retryAfter); return 'ok'; });

    err = await run(async () => { throw new TypeError('Failed to fetch'); }, () => mod.api.getMe());
    check('api: нет связи → error.network, а не 401', () => { if (!err.network || unauthorized.length) throw new Error('network'); return 'ok'; });

    const ok2 = await run(respond(200, { token: 'TOKEN-C', login: 'dima', full_name: 'Дима', is_admin: false, role: 'dispatcher' }), () => mod.api.login('dima', 'good'));
    check('api: успешный вход сохраняет токен и возвращает сведения об учётной записи', () => {
      if (mod.getAuthToken() !== 'TOKEN-C' || ok2.login !== 'dima') throw new Error('токен не сохранён');
      return 'ok';
    });
    let sent = null;
    await run(async (url, init) => { sent = { url, body: JSON.parse(init.body) }; return respond(200, { token: 'TOKEN-D' })(); }, () => mod.api.changePassword('old', 'new'));
    check('api: смена пароля шлёт прежний и новый, и сохраняет НОВЫЙ токен', () => {
      if (!sent.url.endsWith('/auth/change-password') || sent.body.current_password !== 'old' || sent.body.new_password !== 'new') throw new Error(JSON.stringify(sent));
      if (mod.getAuthToken() !== 'TOKEN-D') throw new Error('новый токен не сохранён');
      return 'ok';
    });
    await run(async (url, init) => { sent = { url, method: init.method, body: init.body && JSON.parse(init.body) }; return respond(200, [])(); }, () => mod.api.listAudit(50));
    check('api: журнал запрашивается с limit', () => { if (!sent.url.endsWith('/audit?limit=50')) throw new Error(sent.url); return 'ok'; });
    fs.rmSync(out, { force: true });
  }
}

console.log(`\n${passed} успешно, ${failed} с ошибками`);
process.exit(failed > 0 ? 1 : 0);
