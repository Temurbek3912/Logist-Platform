import { useLanguage } from '../i18n/LanguageContext.jsx';
import { canFailStop, formatDateTime, formatTime, mapLinks, stopKind } from '../utils.js';

/**
 * Главная карточка экрана: что делать СЕЙЧАС. Адрес и время крупно,
 * остальное (клиент, груз, навигатор) — мелко под ним. Для 'refuel'
 * адреса нет — показываем название АЗС, если backend его знает.
 */
export default function NextStopCard({ stop, stops, routeStatus, onFail, busy }) {
  const { t, locale } = useLanguage();
  if (!stop) return null;

  const kind = stopKind(stop, stops);
  const title = routeStatus === 'planned' ? t('next.titlePlanned') : t('next.titleActive');
  const heading = stop.address || stop.station_name || (stop.stop_type === 'refuel' ? t('next.station') : t(`stopType.${kind}`));
  const links = mapLinks(stop.lat, stop.lon);
  const hasWindow = stop.window_start && stop.window_end;
  const hasClient = stop.client_name || stop.client_phone;

  return (
    <section className="card next-stop" aria-label={title}>
      <div className="card-head">
        <h2 className="card-title">{title}</h2>
        <span className={`type-pill type-${stop.stop_type}`}>{t(`stopType.${kind}`)}</span>
      </div>

      <p className="next-address">{heading}</p>

      <dl className="facts">
        <div>
          <dt>{t('next.arrive')}</dt>
          <dd>{formatDateTime(stop.planned_arrival, locale)}</dd>
        </div>
        {hasWindow && (
          <div>
            <dt>{t('next.window')}</dt>
            <dd>
              {t('next.windowRange', {
                from: formatTime(stop.window_start, locale),
                to: formatTime(stop.window_end, locale),
              })}
            </dd>
          </div>
        )}
        {stop.weight_kg != null && (
          <div>
            <dt>{t('next.cargo')}</dt>
            <dd>
              {t('next.cargoValue', { kg: Math.round(stop.weight_kg), m3: Number(stop.volume_m3).toFixed(1) })}
              {stop.is_fragile && <span className="badge-fragile">{t('next.fragile')}</span>}
            </dd>
          </div>
        )}
        {hasClient && (
          <div>
            <dt>{t('next.client')}</dt>
            <dd>
              {stop.client_name}
              {stop.client_phone && (
                <a className="call-link" href={`tel:${stop.client_phone}`}>
                  {t('next.call')} {stop.client_phone}
                </a>
              )}
            </dd>
          </div>
        )}
      </dl>

      <div className="map-links">
        <span className="muted">{t('next.openMap')}:</span>
        <a href={links.google} target="_blank" rel="noopener noreferrer">{t('next.mapGoogle')}</a>
        <a href={links.yandex} target="_blank" rel="noopener noreferrer">{t('next.mapYandex')}</a>
      </div>

      {/* «Не получилось» — в карточке, а не в нижней панели рядом с главной кнопкой:
          действие необратимо, и промахнуться по нему большим пальцем не должно быть можно. */}
      {onFail && routeStatus === 'active' && canFailStop(stop) && (
        <button type="button" className="btn-fail-link" disabled={busy} onClick={onFail}>
          {t(`action.fail.${stop.stop_type}`)}
        </button>
      )}
    </section>
  );
}
