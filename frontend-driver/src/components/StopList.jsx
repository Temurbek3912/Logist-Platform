import { useLanguage } from '../i18n/LanguageContext.jsx';
import { SKIPPED_DELIVERY_REASON, failReasonLabel, formatTime, progressOf, stopKind } from '../utils.js';

/**
 * Все остановки рейса «линией метро» — тот же визуальный язык, что и
 * схема маршрута у диспетчера: пройденные залиты, текущая выделена
 * кольцом, будущие пустые.
 */
export default function StopList({ route }) {
  const { t, locale } = useLanguage();
  const { done, total } = progressOf(route);

  return (
    <section className="card" aria-label={t('trip.stopsTitle')}>
      <div className="card-head">
        <h2 className="card-title">{t('trip.stopsTitle')}</h2>
        <span className="muted">{t('trip.progress', { done, total })}</span>
      </div>
      <ol className="stop-line">
        {route.stops.map((stop) => {
          const current = stop.sequence_no === route.next_sequence_no;
          const kind = stopKind(stop, route.stops);
          const label = stop.address || stop.station_name || null; // у старта/финиша адреса нет — достаточно типа
          return (
            <li
              key={stop.sequence_no}
              className={`stop-row${stop.done ? ' done' : ''}${stop.failed ? ' failed' : ''}${current ? ' current' : ''}`}
              aria-current={current ? 'step' : undefined}
            >
              <span className="stop-dot" aria-hidden="true">{stop.failed ? '✕' : stop.done ? '✓' : ''}</span>
              <span className="stop-body">
                <span className="stop-kind">{t(`stopType.${kind}`)}</span>
                {label && <span className="stop-label">{label}</span>}
                {stop.failed && (
                  <span className="stop-note">
                    {stop.failure_reason === SKIPPED_DELIVERY_REASON
                      ? t('fail.skipped')
                      : `${t('fail.noteLabel')}: ${failReasonLabel(t, stop.failure_reason)}`}
                  </span>
                )}
              </span>
              <span className="stop-time">{formatTime(stop.actual_departure || stop.planned_arrival, locale)}</span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
