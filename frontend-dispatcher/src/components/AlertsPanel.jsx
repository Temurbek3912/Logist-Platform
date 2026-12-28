import { useLanguage } from '../i18n/LanguageContext.jsx';
import { formatTime } from '../utils.js';

export default function AlertsPanel({ planResult }) {
  const { t, plural, locale } = useLanguage();

  const rtoWarnings = planResult?.rto_warnings || [];
  const fuelStops = (planResult?.fuel_stops_inserted || []).filter((f) => !f.error);
  const packingWarnings = planResult?.packing_warnings || [];
  const weatherWarnings = planResult?.weather_warnings || [];
  const hasAlerts = rtoWarnings.length > 0 || fuelStops.length > 0
    || packingWarnings.length > 0 || weatherWarnings.length > 0;

  return (
    <div className="panel alerts-panel">
      <div className="panel-head">
        <h2>{t('alerts.title')}</h2>
      </div>

      {!hasAlerts && <div className="alerts-empty">{t('alerts.empty')}</div>}

      {rtoWarnings.map((w, i) => (
        <div className="alert-item rto" key={`rto-${i}`}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <circle cx="12" cy="12" r="9" />
            <path d="M12 7v5l3 3" />
          </svg>
          <span>
            <div className="alert-title">{t('alerts.rtoTitle')}</div>
            <div className="alert-sub">{t('alerts.rtoBody', { value: w.value_min, limit: w.limit_min })}</div>
          </span>
        </div>
      ))}

      {fuelStops.map((f, i) => (
        <div className="alert-item fuel" key={`fuel-${i}`}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M4 21V8a2 2 0 012-2h6a2 2 0 012 2v13M4 21h10M4 11h10M17 6l3 3v8a1.5 1.5 0 01-3 0v-2" />
          </svg>
          <span>
            <div className="alert-title">{t('route.fuelStopTitle')}</div>
            <div className="alert-sub">{t('alerts.fuelBody', { station: f.station_name, detour: f.detour_min })}</div>
          </span>
        </div>
      ))}

      {packingWarnings.map((w, i) => {
        const n = w.unplaced_order_ids?.length;
        return (
          <div className="alert-item packing" key={`packing-${i}`}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <rect x="4" y="8" width="16" height="12" rx="1" />
              <path d="M4 8l8-4 8 4M12 4v4" />
            </svg>
            <span>
              <div className="alert-title">{t('route.packingWarningTitle')}</div>
              <div className="alert-sub">
                {n ? t('alerts.packingBody', { n, noun: plural('position', n) }) : t('alerts.packingFallback')}
              </div>
            </span>
          </div>
        );
      })}

      {weatherWarnings.map((w, i) => (
        <div className="alert-item weather" key={`weather-${i}`}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M7 16a4 4 0 010-8 5 5 0 019.5-1.5A4 4 0 0117 16H7z" />
            <path d="M9 20l1-2M13 20l1-2M17 20l1-2" />
          </svg>
          <span>
            <div className="alert-title">{t('alerts.weatherTitle')}</div>
            <div className="alert-sub">
              {t('alerts.weatherBody', { delay: w.delay_min, eta: formatTime(w.new_eta, locale), window: formatTime(w.window_end, locale) })}
            </div>
          </span>
        </div>
      ))}
    </div>
  );
}
