import { useLanguage } from '../i18n/LanguageContext.jsx';
import { formatDuration, meterTone, rtoControlsFor } from '../utils.js';

function Meter({ label, value, limit, pct, t }) {
  return (
    <div className="meter">
      <div className="meter-head">
        <span>{label}</span>
        <span className="meter-value">
          {t('rto.of', { value: formatDuration(value, t), limit: formatDuration(limit, t) })}
        </span>
      </div>
      <div
        className={`meter-bar tone-${meterTone(pct)}`}
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        aria-label={label}
      >
        <div className="meter-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

/**
 * Счётчик времени за рулём. `rto` — результат liveRto() (счёт уже
 * доплюсован до текущей секунды), `routeStatus` решает, какие кнопки
 * показывать: до выезда их нет (счётчик запускает «Выехать»), в пути —
 * по состоянию «едет / перерыв / отдых».
 */
export default function RtoCard({ rto, routeStatus, busy, onEvent }) {
  const { t } = useLanguage();
  if (!rto) return null;
  const controls = rtoControlsFor(rto.state, routeStatus);

  return (
    <section className="card" aria-label={t('rto.title')}>
      <div className="card-head">
        <h2 className="card-title">{t('rto.title')}</h2>
        <span className={`state-pill state-${rto.state}`}>{t(`rto.state.${rto.state}`)}</span>
      </div>

      <Meter
        label={t('rto.continuous')}
        value={rto.continuousMin}
        limit={rto.continuousLimit}
        pct={rto.continuousPct}
        t={t}
      />
      <Meter
        label={t('rto.daily')}
        value={rto.dailyMin}
        limit={rto.dailyLimit}
        pct={rto.dailyPct}
        t={t}
      />

      {controls.length > 0 && (
        <div className="rto-controls">
          {controls.map((eventType) => (
            <button
              key={eventType}
              type="button"
              className={eventType === 'drive_start' ? 'btn-secondary strong' : 'btn-secondary'}
              disabled={busy}
              onClick={() => onEvent(eventType)}
            >
              {t(`rto.btn.${eventType}`)}
            </button>
          ))}
        </div>
      )}
    </section>
  );
}
