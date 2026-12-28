// Демо-данные на случай, если backend недоступен (например, ещё не
// запущен docker compose). Позволяют открыть и показать интерфейс без
// живого API — с явной пометкой "демо-режим" (см. App.jsx).
// Формат ниже совпадает с тем, что реально отдаёт backend
// (GET /orders, GET /vehicles) — см. backend-stack/.
//
// В отличие от реальных данных (адреса, имена водителей), демо-контент
// — не чужой ввод, а часть показа интерфейса, поэтому переводится
// целиком, включая названия городов (см. комментарий в
// src/i18n/translations.js о разнице между "хромом" интерфейса и
// пользовательскими данными). Из-за этого DEMO_ORDERS и
// DEMO_PLAN_RESULT — функции от `t`, а не готовые объекты.

export const DEMO_VEHICLES = [
  { id: 'demo-v1', plate_number: '01 A 123 BC', model: 'MAN TGX', status: 'available', current_fuel_liters: 328, fuel_tank_liters: 400, max_weight_kg: 20000, body_length_cm: 1360, body_width_cm: 245, body_height_cm: 270 },
  { id: 'demo-v2', plate_number: '01 B 456 DE', model: 'Volvo FH', status: 'on_route', current_fuel_liters: 136, fuel_tank_liters: 400, max_weight_kg: 18000, body_length_cm: 1360, body_width_cm: 245, body_height_cm: 270 },
  { id: 'demo-v3', plate_number: '01 C 789 FG', model: 'Scania R', status: 'available', current_fuel_liters: 364, fuel_tank_liters: 400, max_weight_kg: 20000, body_length_cm: 1360, body_width_cm: 245, body_height_cm: 270 },
  { id: 'demo-v4', plate_number: '01 D 012 HK', model: 'КамАЗ 5490', status: 'maintenance', current_fuel_liters: 232, fuel_tank_liters: 400, max_weight_kg: 14000, body_length_cm: 1200, body_width_cm: 240, body_height_cm: 240 },
];

export const DEMO_DRIVERS = [
  { id: 'demo-d1', full_name: 'Азиз Каримов', status: 'available' },
  { id: 'demo-d2', full_name: 'Бахтиёр Юсупов', status: 'available' },
];

export function getDemoOrders(t) {
  const wh = t('demo.warehouseSuffix');
  const c = (key) => t(`city.${key}`);
  const tashkentWh = `${c('tashkent')} ${wh}`;
  return [
    { id: 'demo-o1', pickup_address: tashkentWh, delivery_address: c('samarkand'), weight_kg: 3200, volume_m3: 14, pickup_window_start: '2026-09-18T08:00:00Z', pickup_window_end: '2026-09-18T12:00:00Z', delivery_window_start: '2026-09-18T11:00:00Z', delivery_window_end: '2026-09-18T16:00:00Z', status: 'new' },
    { id: 'demo-o2', pickup_address: tashkentWh, delivery_address: c('bukhara'), weight_kg: 1800, volume_m3: 8, pickup_window_start: '2026-09-18T09:00:00Z', pickup_window_end: '2026-09-18T13:00:00Z', delivery_window_start: '2026-09-18T16:00:00Z', delivery_window_end: '2026-09-18T21:00:00Z', status: 'new' },
    { id: 'demo-o3', pickup_address: c('samarkand'), delivery_address: c('karshi'), weight_kg: 2400, volume_m3: 10, pickup_window_start: '2026-09-18T13:00:00Z', pickup_window_end: '2026-09-18T17:00:00Z', delivery_window_start: '2026-09-18T15:00:00Z', delivery_window_end: '2026-09-18T19:00:00Z', status: 'new' },
    { id: 'demo-o4', pickup_address: tashkentWh, delivery_address: c('namangan'), weight_kg: 4100, volume_m3: 16, pickup_window_start: '2026-09-18T07:30:00Z', pickup_window_end: '2026-09-18T11:00:00Z', delivery_window_start: '2026-09-18T10:00:00Z', delivery_window_end: '2026-09-18T14:00:00Z', status: 'planned' },
    { id: 'demo-o5', pickup_address: c('fergana'), delivery_address: c('andijan'), weight_kg: 900, volume_m3: 4, pickup_window_start: '2026-09-18T10:00:00Z', pickup_window_end: '2026-09-18T14:00:00Z', delivery_window_start: '2026-09-18T12:00:00Z', delivery_window_end: '2026-09-18T16:00:00Z', status: 'in_transit' },
    { id: 'demo-o6', pickup_address: c('nukus'), delivery_address: c('urgench'), weight_kg: 1200, volume_m3: 5, pickup_window_start: '2026-09-17T08:00:00Z', pickup_window_end: '2026-09-17T12:00:00Z', delivery_window_start: '2026-09-17T10:00:00Z', delivery_window_end: '2026-09-17T14:00:00Z', status: 'delivered' },
  ];
}

// Заранее посчитанный демо-маршрут — показывается, когда backend
// недоступен и настоящий /routes/plan вызвать нельзя. `vehicleIds` —
// какие машины отмечены в интерфейсе; для каждой из них, если для неё
// подготовлен канонический демо-маршрут ниже, возвращаем отдельный
// PlannedRoute — так в демо-режиме тоже видно вкладки маршрутов
// (RoutePanel.jsx), а не только при живом backend. Не пытается быть
// настоящим VRP-решателем: не подстраивается под реально выбранные
// заказы, просто показывает готовую иллюстрацию для 1 или 2 машин.
export function getDemoPlanResult(t, vehicleIds = ['demo-v1']) {
  const A = t('demo.letterA');
  const B = t('demo.letterB');
  const C = t('demo.letterC');
  const D = t('demo.letterD');
  const tashkent = t('city.tashkent');

  const routeForV1 = {
    route_id: 'demo-route-1',
    vehicle_id: 'demo-v1',
    driver_id: 'demo-d1',
    stops: [
      { stop_type: 'depot', order_id: null, planned_arrival: '2026-09-18T08:00:00Z', _label: t('demo.stop.depotStart', { city: tashkent }), _sub: t('demo.stop.depotStartSub', { a: A, b: B }) },
      { stop_type: 'delivery', order_id: 'demo-o1', planned_arrival: '2026-09-18T11:40:00Z', _label: t('city.samarkand'), _sub: t('demo.stop.deliveredAndPickedSub', { a: A, b: C }) },
      { stop_type: 'delivery', order_id: 'demo-o3', planned_arrival: '2026-09-18T15:20:00Z', _label: t('city.karshi'), _sub: t('demo.stop.deliveredSub', { x: C }) },
      { stop_type: 'refuel', order_id: null, planned_arrival: '2026-09-18T17:50:00Z', _label: t('demo.stop.refuelLabel', { station: 'Shell' }), _sub: t('demo.stop.refuelSub', { detour: 12 }) },
      { stop_type: 'delivery', order_id: 'demo-o2', planned_arrival: '2026-09-18T20:30:00Z', _label: t('city.bukhara'), _sub: t('demo.stop.deliveredSub', { x: B }) },
      { stop_type: 'depot', order_id: null, planned_arrival: '2026-09-18T23:10:00Z', _label: t('demo.stop.depotStart', { city: tashkent }), _sub: t('demo.stop.depotEndSub') },
    ],
    total_distance_km: 1180,
    total_duration_min: 910,
    packing_utilization_pct: 81,
    // Правдоподобные координаты для демонстрации компонента раскладки
    // кузова (PackingLayout.jsx) в офлайн-режиме — реальные координаты
    // считает backend (app/services/packing.py), в демо-режиме считать
    // их негде и не с чем (нет заказов с length_cm/width_cm/height_cm
    // в demoData.js — см. комментарий в начале файла).
    packing_layout: [
      { order_id: 'demo-o1', x_cm: 0, y_cm: 0, z_cm: 0, length_cm: 180, width_cm: 120, height_cm: 150 },
      { order_id: 'demo-o2', x_cm: 120, y_cm: 0, z_cm: 0, length_cm: 160, width_cm: 110, height_cm: 130 },
      { order_id: 'demo-o3', x_cm: 0, y_cm: 150, z_cm: 0, length_cm: 140, width_cm: 100, height_cm: 110 },
    ],
  };

  const routeForV3 = {
    route_id: 'demo-route-2',
    vehicle_id: 'demo-v3',
    driver_id: 'demo-d2',
    stops: [
      { stop_type: 'depot', order_id: null, planned_arrival: '2026-09-18T07:00:00Z', _label: t('demo.stop.depotStart', { city: tashkent }), _sub: t('demo.stop.depotStartSub', { a: D, b: D }) },
      { stop_type: 'delivery', order_id: 'demo-o4', planned_arrival: '2026-09-18T10:15:00Z', _label: t('city.namangan'), _sub: t('demo.stop.deliveredSub', { x: D }) },
      { stop_type: 'depot', order_id: null, planned_arrival: '2026-09-18T13:40:00Z', _label: t('demo.stop.depotStart', { city: tashkent }), _sub: t('demo.stop.depotEndSub') },
    ],
    total_distance_km: 480,
    total_duration_min: 400,
    packing_utilization_pct: 54,
    packing_layout: [
      { order_id: 'demo-o4', x_cm: 20, y_cm: 0, z_cm: 0, length_cm: 220, width_cm: 200, height_cm: 190 },
    ],
  };

  const byVehicle = { 'demo-v1': routeForV1, 'demo-v3': routeForV3 };
  const routes = vehicleIds.map((vid) => byVehicle[vid]).filter(Boolean);
  if (routes.length === 0) routes.push(routeForV1); // выбраны только машины без канонического демо-маршрута

  return {
    routes,
    dropped_order_ids: [],
    rto_warnings: [
      { route_id: 'demo-route-1', segment_index: 2, type: 'continuous_driving', value_min: 250, limit_min: 270 },
    ],
    fuel_stops_inserted: [
      { route_id: 'demo-route-1', station_name: 'Shell', detour_min: 12, error: null },
    ],
    packing_warnings: [],
    weather_warnings: [
      { route_id: 'demo-route-1', order_id: 'demo-o2', delay_min: 35, new_eta: '2026-09-18T21:05:00Z', window_end: '2026-09-18T21:00:00Z' },
    ],
  };
}
