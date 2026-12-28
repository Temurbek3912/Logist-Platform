import { useEffect, useState } from 'react';
import RouteDiagram from './RouteDiagram.jsx';
import CancelRoute from './CancelRoute.jsx';
import RouteEditBar from './RouteEditBar.jsx';
import PackingLayout from './PackingLayout.jsx';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import { formatTime, resolveStopLabel, resolveStopSub } from '../utils.js';

// Держим в шаге с EFFORT_TIME_LIMITS_SEC в
// backend-stack/backend/app/services/vrp.py — если поменяется лимит там,
// поправить и здесь (это только текст подсказки, на сам расчёт не влияет).
const EFFORT_SECONDS = { instant: 2, fast: 10, balanced: 60, thorough: 180 };
const EFFORT_ORDER = ['instant', 'fast', 'balanced', 'thorough'];

function EffortSwitch({ effort, onChange, t, disabled = false }) {
  return (
    <div className="effort-switch" role="radiogroup" aria-label={t('route.effortLabel')}>
      {EFFORT_ORDER.map((key) => (
        <button
          key={key}
          type="button"
          className={`effort-btn${effort === key ? ' active' : ''}`}
          role="radio"
          aria-checked={effort === key}
          disabled={disabled}
          title={key === 'instant' ? t('route.effortInstantHint') : t('route.effortHint', { sec: EFFORT_SECONDS[key] })}
          onClick={() => onChange(key)}
        >
          {t(`route.effort${key.charAt(0).toUpperCase()}${key.slice(1)}`)}
        </button>
      ))}
    </div>
  );
}

function EmptyState({ t }) {
  return (
    <div className="route-empty">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" style={{ margin: '0 auto', display: 'block' }}>
        <circle cx="12" cy="9" r="3" />
        <path d="M12 21c-4-4.5-7-8.2-7-11.5A7 7 0 0112 2a7 7 0 017 7.5c0 3.3-3 7-7 11.5z" />
      </svg>
      {t('route.empty')}
    </div>
  );
}

/**
 * Кнопка «Срочная АЗС» — фронтенд для уже существующего backend-эндпоинта
 * POST /routes/{route_id}/emergency-refuel (см. app/routers/fuel.py:
 * "это и есть кнопка «Срочная АЗС / забыл заправиться» из ТЗ"), у
 * которого раньше не было экрана. Требует `after_sequence_no` — индекс
 * последней пройденной точки; т.к. backend нумерует sequence_no с нуля
 * подряд (см. optimization.py, enumerate(...) при вставке route_stops),
 * индекс точки В МАССИВЕ route.stops всегда совпадает с её sequence_no,
 * даже после более ранних вставок топлива/погоды — отдельно узнавать
 * sequence_no не нужно.
 *
 * После успешной вставки backend возвращает только новую точку и объезд
 * в минутах, не весь маршрут — поэтому здесь же дергаем новый
 * GET /routes/{route_id} (см. app/routers/optimization.py::get_route)
 * и подменяем маршрут в planResult целиком, чтобы таймлайн сразу
 * отразил вставленную остановку, а не показывал устаревшие данные до
 * следующей полной пересборки.
 */
function EmergencyFuelForm({ route, ordersById, t, onSubmit }) {
  const [open, setOpen] = useState(false);
  const [afterSeq, setAfterSeq] = useState(0);
  const [lat, setLat] = useState('');
  const [lon, setLon] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [message, setMessage] = useState(null);

  if (!onSubmit) {
    return (
      <div className="emergency-fuel">
        <span className="emergency-fuel-note">{t('route.emergencyFuelDemoNote')}</span>
      </div>
    );
  }

  async function handleSubmit(e) {
    e.preventDefault();
    setSubmitting(true);
    setMessage(null);
    try {
      const result = await onSubmit(route.route_id, {
        after_sequence_no: Number(afterSeq),
        current_lat: parseFloat(lat),
        current_lon: parseFloat(lon),
      });
      setMessage({ type: 'success', text: t('route.emergencyFuelSuccess', { station: result.station_name, detour: result.detour_min }) });
      setOpen(false);
    } catch (err) {
      setMessage({ type: 'error', text: err.message || t('route.emergencyFuelError') });
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="emergency-fuel">
      {!open && (
        <button type="button" className="emergency-fuel-toggle" onClick={() => { setOpen(true); setMessage(null); }}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M4 21V8a2 2 0 012-2h6a2 2 0 012 2v13M4 21h10M4 11h10M17 6l3 3v8a1.5 1.5 0 01-3 0v-2" />
          </svg>
          {t('route.emergencyFuelButton')}
        </button>
      )}
      {open && (
        <form className="emergency-fuel-form" onSubmit={handleSubmit}>
          <div className="emergency-fuel-title">{t('route.emergencyFuelTitle')}</div>
          <label className="emergency-fuel-field">
            {t('route.emergencyFuelAfterStop')}
            <select value={afterSeq} onChange={(e) => setAfterSeq(e.target.value)}>
              {route.stops.map((s, i) => (
                <option key={i} value={i}>{i + 1}. {resolveStopLabel(s, ordersById, t)}</option>
              ))}
            </select>
          </label>
          <div className="emergency-fuel-coords">
            <label className="emergency-fuel-field">
              {t('route.emergencyFuelLat')}
              <input type="number" step="any" required value={lat} onChange={(e) => setLat(e.target.value)} />
            </label>
            <label className="emergency-fuel-field">
              {t('route.emergencyFuelLon')}
              <input type="number" step="any" required value={lon} onChange={(e) => setLon(e.target.value)} />
            </label>
          </div>
          <div className="emergency-fuel-actions">
            <button type="submit" className="btn-primary" disabled={submitting}>
              <span className="spinner" />
              <span>{submitting ? t('route.emergencyFuelSubmitting') : t('route.emergencyFuelSubmit')}</span>
            </button>
            <button type="button" className="retry-link" onClick={() => setOpen(false)} disabled={submitting}>
              {t('route.emergencyFuelCancel')}
            </button>
          </div>
        </form>
      )}
      {message && <div className={`emergency-fuel-message ${message.type}`}>{message.text}</div>}
    </div>
  );
}

export default function RoutePanel({
  vehicles,
  selectedVehicleCount,
  onBuild,
  planning,
  planResult,
  planError,
  ordersById,
  onEmergencyRefuel,
  onCancelRoute,
  effort,
  onEffortChange,
  editingRoute,
  onEditRoute,
  onExitEditRoute,
  onRebuildRoute,
  rebuilding,
  rebuildError,
  selectedOrderCount,
}) {
  const { t, plural, nCount, locale } = useLanguage();

  const routes = planResult?.routes || [];
  const [activeIndex, setActiveIndex] = useState(0);

  // Каждый новый результат планирования — новый набор маршрутов (Фаза 6.1:
  // теперь их может быть несколько, по одной на выбранную машину, а не
  // всегда один) — начинаем показ с первого, а не с индекса, оставшегося
  // от предыдущего построения.
  useEffect(() => { setActiveIndex(0); }, [planResult]);

  const route = routes[Math.min(activeIndex, routes.length - 1)];

  const warnings = planResult?.rto_warnings?.filter((w) => w.route_id === route?.route_id) || [];
  const fuelStops = planResult?.fuel_stops_inserted?.filter((f) => f.route_id === route?.route_id) || [];
  const packingWarnings = planResult?.packing_warnings?.filter((w) => w.route_id === route?.route_id) || [];
  const weatherWarnings = planResult?.weather_warnings?.filter((w) => w.route_id === route?.route_id) || [];
  const dropped = planResult?.dropped_order_ids || []; // общие на весь план, не привязаны к route_id

  const diagramStops = route
    ? route.stops.map((s) => ({
      type: s.stop_type,
      label: resolveStopLabel(s, ordersById, t),
      time: formatTime(s.planned_arrival, locale),
    }))
    : [];

  const routeVehicle = route ? vehicles.find((v) => v.id === route.vehicle_id) : null;
  // Сколько ЗАКАЗОВ реально едет в ЭТОМ конкретном маршруте — не общее
  // число выбранных заказов (при нескольких машинах VRP раскидывает их
  // по разным маршрутам, и общее число было бы не только неточным, а
  // прямо вводящим в заблуждение, если показывать его одинаковым на
  // каждой вкладке). У каждого заказа ровно одна точка доставки —
  // считаем по ним.
  const routeOrderCount = route ? route.stops.filter((s) => s.stop_type === 'delivery').length : 0;

  return (
    <section className="panel route-panel">
      <div className="panel-head">
        <h2>{t('route.title')}</h2>
        <span className="count">{selectedVehicleCount > 0 ? nCount('vehicle', selectedVehicleCount) : t('route.noVehicleSelected')}</span>
      </div>

      <div className="build-row">
        <button
          className={`btn-primary${planning ? ' loading' : ''}`}
          onClick={onBuild}
          disabled={planning || Boolean(editingRoute)}
          title={editingRoute ? t('route.buildDisabledWhileEditing') : undefined}
        >
          <span className="spinner" />
          <span>{planning ? t('route.building') : t('route.buildButton')}</span>
        </button>

        <EffortSwitch effort={effort} onChange={onEffortChange} t={t} disabled={Boolean(editingRoute)} />

        {planError && <span className="build-note" style={{ color: 'var(--red)' }}>{planError}</span>}
        {!planError && routes.length === 1 && (
          <span className="build-note" style={{ color: 'var(--teal)' }}>{t('route.ready', { plate: vehicles.find((v) => v.id === routes[0].vehicle_id)?.plate_number })}</span>
        )}
        {!planError && routes.length > 1 && (
          <span className="build-note" style={{ color: 'var(--teal)' }}>{t('route.readyMultiple', { n: routes.length, noun: plural('route', routes.length) })}</span>
        )}
      </div>

      {routes.length === 0 && <EmptyState t={t} />}

      {dropped.length > 0 && (
        <div className="warn-banner">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M12 9v4M12 17h.01M10.3 3.9L2.7 17a2 2 0 001.7 3h15.2a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" />
          </svg>
          <span>
            <b>{t('route.droppedTitle', { n: dropped.length, noun: plural('order', dropped.length) })}</b>
            {t('route.droppedBody')}
          </span>
        </div>
      )}

      {routes.length > 0 && (
        <>
          {routes.length > 1 && (
            <div className="route-tabs" role="tablist" aria-label={t('route.tabsAria')}>
              {routes.map((r, i) => {
                const v = vehicles.find((veh) => veh.id === r.vehicle_id);
                return (
                  <button
                    key={r.route_id}
                    role="tab"
                    aria-selected={i === activeIndex}
                    className={`route-tab${i === activeIndex ? ' active' : ''}`}
                    onClick={() => setActiveIndex(i)}
                  >
                    {v?.plate_number || '—'}
                  </button>
                );
              })}
            </div>
          )}

          {route && route.status === 'active' && (
            <div className="route-tab-actions">
              <span className="route-status-badge" title={t('route.statusActiveHint')}>
                {t('route.statusActive')}
              </span>
            </div>
          )}
          {route && route.status !== 'active' && editingRoute?.routeId === route.route_id && (
            <RouteEditBar
              plate={routeVehicle?.plate_number || '—'}
              selectedOrderCount={selectedOrderCount}
              rebuilding={rebuilding}
              rebuildError={rebuildError}
              onRebuild={onRebuildRoute}
              onExit={onExitEditRoute}
              t={t}
            />
          )}
          {route && route.status !== 'active' && editingRoute?.routeId !== route.route_id
            && (onCancelRoute || onEditRoute) && (
            <div className="route-tab-actions">
              {onCancelRoute && (
                <CancelRoute key={route.route_id} onCancel={() => onCancelRoute(route.route_id)} t={t} />
              )}
              {onEditRoute && (
                <button
                  type="button"
                  className="row-action-btn"
                  onClick={() => onEditRoute(route)}
                  disabled={Boolean(editingRoute)}
                >
                  {t('route.editComposition')}
                </button>
              )}
            </div>
          )}

          <div className="route-diagram">
            <RouteDiagram stops={diagramStops} />
          </div>

          <EmergencyFuelForm route={route} ordersById={ordersById} t={t} onSubmit={onEmergencyRefuel} />

          {warnings.map((w, i) => (
            <div className="warn-banner" key={i}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M12 9v4M12 17h.01M10.3 3.9L2.7 17a2 2 0 001.7 3h15.2a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" />
              </svg>
              <span>
                <b>{t('route.rtoWarningTitle')}</b>
                {t('route.rtoWarningBody', { value: w.value_min, limit: w.limit_min, stop: w.segment_index + 1 })}
              </span>
            </div>
          ))}

          {fuelStops.filter((f) => !f.error).map((f, i) => (
            <div className="warn-banner" key={`fuel-${i}`} style={{ background: 'var(--teal-bg)', color: 'var(--teal)' }}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M4 21V8a2 2 0 012-2h6a2 2 0 012 2v13M4 21h10M4 11h10M17 6l3 3v8a1.5 1.5 0 01-3 0v-2" />
              </svg>
              <span>
                <b>{t('route.fuelStopTitle')}</b>
                {t('route.fuelStopBody', { station: f.station_name, detour: f.detour_min })}
              </span>
            </div>
          ))}

          {packingWarnings.map((w, i) => {
            const n = w.unplaced_order_ids?.length || 0;
            return (
              <div className="warn-banner" key={`packing-${i}`} style={{ background: 'var(--red-bg)', color: 'var(--red)' }}>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <rect x="4" y="8" width="16" height="12" rx="1" />
                  <path d="M4 8l8-4 8 4M12 4v4" />
                </svg>
                <span>
                  <b>{t('route.packingWarningTitle')}</b>
                  {t('route.packingWarningBody', { n, noun: plural('position', n) })}
                </span>
              </div>
            );
          })}

          {weatherWarnings.map((w, i) => (
            <div className="warn-banner" key={`weather-${i}`} style={{ background: 'var(--red-bg)', color: 'var(--red)' }}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M7 16a4 4 0 010-8 5 5 0 019.5-1.5A4 4 0 0117 16H7z" />
                <path d="M9 20l1-2M13 20l1-2M17 20l1-2" />
              </svg>
              <span>
                <b>{t('route.weatherWarningTitle')}</b>
                {t('route.weatherWarningBody', { delay: w.delay_min, eta: formatTime(w.new_eta, locale), window: formatTime(w.window_end, locale) })}
              </span>
            </div>
          ))}

          <div className="timeline">
            {route.stops.map((s, i) => (
              <div className="tl-row" data-type={s.stop_type} key={i}>
                <span className="tl-time">{formatTime(s.planned_arrival, locale)}</span>
                <span className="tl-dot" />
                <span className="tl-main">
                  <div className="tl-title">{resolveStopLabel(s, ordersById, t)}</div>
                  <div className="tl-sub">{resolveStopSub(s, ordersById, t)}</div>
                </span>
              </div>
            ))}
          </div>

          <div className="route-summary">
            <span><b>≈{Math.round(route.total_distance_km)} {t('route.summary.kmUnit')}</b> {t('route.summary.distanceSuffix')}</span>
            <span><b>{t('route.summary.durationValue', { h: Math.floor(route.total_duration_min / 60), m: route.total_duration_min % 60 })}</b> {t('route.summary.durationSuffix')}</span>
            <span><b>{routeOrderCount}</b> {t('route.summary.ordersChosen', { noun: plural('order', routeOrderCount) })}</span>
            {route.packing_utilization_pct != null && (
              <span><b>{Math.round(route.packing_utilization_pct)}%</b> {t('route.summary.utilization')}</span>
            )}
          </div>

          <PackingLayout
            vehicle={routeVehicle}
            layout={route.packing_layout}
            ordersById={ordersById}
            preloadedDepthCm={route.packing_preloaded_depth_cm}
          />
        </>
      )}
    </section>
  );
}
