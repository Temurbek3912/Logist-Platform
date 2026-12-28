import { useLanguage } from '../i18n/LanguageContext.jsx';
import { formatAge, formatDateTime, freshnessLabel, safeMapUrl } from '../utils.js';

/**
 * Таблица «водители на рейсе». Показывающий компонент: данные (свежесть, возраст, ссылка на карту) приходят готовыми
 * с backend, здесь ничего не вычисляется — только слова, цвета и форматирование.
 *
 * Свежесть — главное, что здесь важно: старая точка не должна выглядеть как текущее местоположение, поэтому у каждой
 * позиции есть цветной ярлык «на связи / давно не обновлялась / связи нет» и возраст, а у водителя без позиции —
 * явное «позиции пока нет», а не пустая ячейка.
 */
export default function PositionsPanel({ rows, loading, error, onRetry, updatedAt, onRefresh }) {
  const { t, locale } = useLanguage();

  return (
    <div className="panel positions-panel">
      <div className="panel-head">
        <h2>{t('positions.title')}</h2>
        <div className="positions-tools">
          {updatedAt && <span className="muted small">{t('positions.updatedAt', { time: formatDateTime(updatedAt, locale) })}</span>}
          <button type="button" className="btn-secondary small" onClick={onRefresh}>{t('positions.refresh')}</button>
        </div>
      </div>

      {loading && <div className="panel-loading">{t('positions.loading')}</div>}

      {!loading && error && (
        <div className="panel-error" role="alert">
          {error}{' '}
          <button type="button" className="retry-link" onClick={onRetry}>{t('positions.retry')}</button>
        </div>
      )}

      {!loading && !error && rows && rows.length === 0 && <div className="alerts-empty">{t('positions.empty')}</div>}

      {!loading && !error && rows && rows.length > 0 && (
        <div className="report-table-wrap">
          <table className="report-table positions-table">
            <thead>
              <tr>
                <th>{t('positions.col.vehicle')}</th>
                <th>{t('positions.col.driver')}</th>
                <th>{t('positions.col.state')}</th>
                <th>{t('positions.col.speed')}</th>
                <th>{t('positions.col.coords')}</th>
                <th>{t('positions.col.map')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const p = r.position;
                const link = p ? safeMapUrl(p.map_url) : null;
                return (
                  <tr key={r.route_id} data-freshness={p ? p.freshness : 'none'}>
                    <td><b>{r.plate_number || '—'}</b></td>
                    <td>{r.driver_name || '—'}</td>
                    <td>
                      {p ? (
                        <>
                          <span className={`fresh-badge ${['live', 'stale', 'lost'].includes(p.freshness) ? p.freshness : 'unknown'}`}>{freshnessLabel(t, p.freshness)}</span>
                          <div className="muted small">{formatAge(p.age_s, t)}</div>
                        </>
                      ) : (
                        <span className="fresh-badge none">{t('positions.noData')}</span>
                      )}
                    </td>
                    <td>
                      {p && p.speed_kmh !== null && p.speed_kmh !== undefined ? t('positions.speed', { kmh: p.speed_kmh }) : '—'}
                    </td>
                    <td>
                      {p ? (
                        <>
                          {p.lat.toFixed(5)}, {p.lon.toFixed(5)}
                          {p.accuracy_m !== null && p.accuracy_m !== undefined && (
                            <div className="muted small">{t('positions.accuracy', { m: Math.round(p.accuracy_m) })}</div>
                          )}
                        </>
                      ) : '—'}
                    </td>
                    <td>
                      {link ? <a href={link} target="_blank" rel="noopener noreferrer">{t('positions.openMap')}</a> : '—'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <p className="muted small positions-note">{t('positions.note')}</p>
    </div>
  );
}
