import { useLanguage } from '../i18n/LanguageContext.jsx';

const FILTERS = ['all', 'active', 'completed'];

// Статусы рейса, которые интерфейс знает; незнакомый (сервер новее) — «статус неизвестен», а не голый ключ словаря.
const KNOWN_STATUSES = ['active', 'completed', 'planned', 'draft', 'cancelled'];

export function statusLabel(t, status) {
  return t(`reports.status.${KNOWN_STATUSES.includes(status) ? status : 'unknown'}`);
}

/**
 * Список рейсов для отчётов. Чисто показывающий компонент: данные и обработчики приходят снаружи (ReportsView),
 * поэтому его состояния — загрузка, ошибка, пусто, список — можно проверять без сети.
 */
export default function ReportList({ rows, selectedId, onSelect, filter, onFilterChange, loading, error, onRetry }) {
  const { t } = useLanguage();

  return (
    <div className="panel report-list">
      <div className="panel-head">
        <h2>{t('reports.title')}</h2>
        <div className="seg" role="radiogroup" aria-label={t('reports.filterAria')}>
          {FILTERS.map((f) => (
            <button
              key={f}
              type="button"
              role="radio"
              aria-checked={filter === f}
              className={`seg-btn${filter === f ? ' active' : ''}`}
              onClick={() => onFilterChange(f)}
            >
              {t(`reports.filter.${f}`)}
            </button>
          ))}
        </div>
      </div>

      {loading && <div className="panel-loading">{t('reports.loading')}</div>}

      {!loading && error && (
        <div className="panel-error" role="alert">
          {error}{' '}
          <button type="button" className="retry-link" onClick={onRetry}>{t('reports.retry')}</button>
        </div>
      )}

      {!loading && !error && rows && rows.length === 0 && <div className="alerts-empty">{t('reports.listEmpty')}</div>}

      {!loading && !error && rows && rows.map((r) => {
        const selected = r.route_id === selectedId;
        return (
          <button
            key={r.route_id}
            type="button"
            className={`report-row${selected ? ' selected' : ''}`}
            aria-pressed={selected}
            onClick={() => onSelect(r.route_id)}
          >
            <span className="report-row-top">
              <b>{r.plate_number || '—'}</b>
              <span className={`report-status ${r.status}`}>{statusLabel(t, r.status)}</span>
            </span>
            <span className="report-row-driver">{r.driver_name || '—'}</span>
            <span className="report-row-stats">
              <span>{t('reports.row.marked', { marked: r.marked, total: r.service_stops })}</span>
              {r.on_time_pct !== null && r.on_time_pct !== undefined && (
                <span>{t('reports.row.onTime', { pct: r.on_time_pct })}</span>
              )}
              {r.after_window > 0 && <span className="bad">{t('reports.row.afterWindow', { n: r.after_window })}</span>}
              {r.failed > 0 && <span className="bad">{t('reports.row.failed', { n: r.failed })}</span>}
            </span>
          </button>
        );
      })}
    </div>
  );
}
