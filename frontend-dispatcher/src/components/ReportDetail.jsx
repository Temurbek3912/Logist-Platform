import { useLanguage } from '../i18n/LanguageContext.jsx';
import {
  failReasonLabel, formatDateTime, formatDeviation, formatDuration, verdictLabel, verdictTone,
} from '../utils.js';
import { statusLabel } from './ReportList.jsx';

const STOP_KINDS = ['pickup', 'delivery', 'depot', 'refuel', 'rest'];

function Tile({ label, value, tone }) {
  return (
    <div className={`report-tile ${tone || ''}`}>
      <div className="report-tile-value">{value}</div>
      <div className="report-tile-label">{label}</div>
    </div>
  );
}

function Row({ label, children }) {
  return (
    <div className="report-kv">
      <span>{label}</span>
      <b>{children}</b>
    </div>
  );
}

function RtoBlock({ rto, t, locale }) {
  const lim = rto.limits;
  const dur = (m) => formatDuration(m, t);
  const when = (iso) => formatDateTime(iso, locale);
  const limits = lim && t('reports.rto.limits', {
    cont: dur(lim.max_continuous_driving_min), brk: dur(lim.min_short_break_min),
    daily: dur(lim.max_daily_driving_min), rest: dur(lim.min_daily_rest_min),
  });

  if (!rto.available) {
    return (
      <>
        <p className="muted">{t('reports.rto.noEvents')}</p>
        {limits && <p className="muted small">{limits}</p>}
      </>
    );
  }

  const violationText = (v) => {
    const key = v.type === 'continuous_driving' ? 'reports.rto.continuous'
      : v.type === 'daily_driving' ? 'reports.rto.daily' : 'reports.rto.unknownViolation';
    return t(key, {
      peak: dur(v.peak_min), limit: dur(v.limit_min), over: dur(v.exceeded_by_min),
      from: when(v.started_at), to: v.ongoing ? t('reports.rto.ongoing') : when(v.ended_at),
    });
  };
  const findingText = (f) => {
    const key = f.type === 'short_break' ? 'reports.rto.shortBreak'
      : f.type === 'short_rest' ? 'reports.rto.shortRest' : 'reports.rto.unknownFinding';
    return t(key, { from: when(f.started_at), dur: dur(f.duration_min), required: dur(f.required_min) });
  };

  // «Превышений нормы не найдено» — про превышения (violations): короткий перерыв без превышения — замечание,
  // а не нарушение, и говорить «нарушений нет» при нём верно; замечания показываются ниже отдельным списком.
  return (
    <>
      <Row label={t('reports.rto.driving')}>{dur(rto.driving_min)}</Row>
      {rto.violations.length === 0 && <p className="report-ok">{t('reports.rto.clean')}</p>}
      {rto.violations.length > 0 && (
        <>
          <h4>{t('reports.rto.violations')}</h4>
          <ul className="report-issues">
            {rto.violations.map((v, i) => <li key={`v${i}`} className="bad">{violationText(v)}</li>)}
          </ul>
        </>
      )}
      {rto.findings.length > 0 && (
        <>
          <h4>{t('reports.rto.findings')}</h4>
          <ul className="report-issues">
            {rto.findings.map((f, i) => <li key={`f${i}`} className="warn">{findingText(f)}</li>)}
          </ul>
        </>
      )}
      {limits && <p className="muted small">{limits}</p>}
    </>
  );
}

/**
 * Подробный отчёт по одному рейсу: итог и сроки, таблица остановок (план против факта, окна заказов),
 * РТО. Показывающий компонент — данные приходят готовыми с backend (app/services/reports.py), ничего
 * не пересчитывается: ни одного правила «опоздал / не опоздал» здесь нет, только перевод кодов в слова.
 */
export default function ReportDetail({ report, loading, error, onRetry }) {
  const { t, locale } = useLanguage();

  // Индикатор загрузки — только когда показывать ещё нечего. При «Обновить» прежний отчёт остаётся на экране, пока
  // подгружается свежий (иначе он мигал бы пустотой); при выборе другого рейса контейнер сам обнуляет отчёт (ReportsView).
  if (loading && !report) return <div className="panel report-detail"><div className="panel-loading">{t('reports.loading')}</div></div>;
  if (error) {
    return (
      <div className="panel report-detail">
        <div className="panel-error" role="alert">
          {error}{' '}
          <button type="button" className="retry-link" onClick={onRetry}>{t('reports.retry')}</button>
        </div>
      </div>
    );
  }
  if (!report) return <div className="panel report-detail"><div className="alerts-empty">{t('reports.pickRoute')}</div></div>;

  const s = report.summary;
  const sc = report.schedule;
  const dt = (iso) => formatDateTime(iso, locale);
  const none = '—';

  return (
    <div className="panel report-detail">
      <div className="panel-head">
        <h2>
          {report.plate_number || none} · {report.driver_name || none}
        </h2>
        <span className={`report-status ${report.status}`}>{statusLabel(t, report.status)}</span>
      </div>

      <div className="report-section">
        <h3>{t('reports.sum.title')}</h3>
        <div className="report-tiles">
          <Tile label={t('reports.sum.inWindow')} value={s.in_window} tone="good" />
          {s.before_window > 0 && <Tile label={t('reports.sum.early')} value={s.before_window} tone="warn" />}
          <Tile label={t('reports.sum.late')} value={s.after_window} tone={s.after_window > 0 ? 'bad' : ''} />
          {s.overdue > 0 && <Tile label={t('reports.sum.overdue')} value={s.overdue} tone="bad" />}
          <Tile label={t('reports.sum.failed')} value={s.failed} tone={s.failed > 0 ? 'bad' : ''} />
          {s.skipped > 0 && <Tile label={t('reports.sum.skipped')} value={s.skipped} tone="warn" />}
          {s.pending > 0 && <Tile label={t('reports.sum.pending')} value={s.pending} />}
          {s.not_done > 0 && <Tile label={t('reports.sum.notDone')} value={s.not_done} tone="bad" />}
        </div>
        <Row label={t('reports.sum.onTime')}>
          {s.on_time_pct === null || s.on_time_pct === undefined
            ? t('reports.sum.none')
            : t('reports.sum.onTimeOf', { pct: s.on_time_pct, ok: s.in_window + s.before_window, marked: s.marked })}
        </Row>
        {s.avg_deviation_min !== null && s.avg_deviation_min !== undefined && (
          <Row label={t('reports.sum.deviation')}>
            {t('reports.sum.deviationValue', { avg: formatDeviation(s.avg_deviation_min, t), max: formatDeviation(s.max_deviation_min, t) })}
          </Row>
        )}
      </div>

      <div className="report-section">
        <h3>{t('reports.sch.title')}</h3>
        <Row label={t('reports.sch.plannedStart')}>{dt(sc.planned_start)}</Row>
        <Row label={t('reports.sch.plannedEnd')}>{dt(sc.planned_end)}</Row>
        <Row label={t('reports.sch.startedAt')}>{dt(sc.started_at)}</Row>
        <Row label={t('reports.sch.lastMark')}>{dt(sc.last_mark_at)}</Row>
        {sc.finish_deviation_min !== null && sc.finish_deviation_min !== undefined && (
          <Row label={t('reports.sch.finishDeviation')}>{formatDeviation(sc.finish_deviation_min, t)}</Row>
        )}
        {sc.actual_duration_min !== null && sc.actual_duration_min !== undefined && (
          <Row label={t('reports.sch.duration')}>
            {t('reports.sch.durationValue', { plan: formatDuration(sc.planned_duration_min, t), fact: formatDuration(sc.actual_duration_min, t) })}
          </Row>
        )}
      </div>

      <div className="report-section">
        <h3>{t('reports.detail.stops')}</h3>
        <div className="report-table-wrap">
          <table className="report-table">
            <thead>
              <tr>
                <th>{t('reports.col.n')}</th>
                <th>{t('reports.col.stop')}</th>
                <th>{t('reports.col.window')}</th>
                <th>{t('reports.col.plan')}</th>
                <th>{t('reports.col.fact')}</th>
                <th>{t('reports.col.dev')}</th>
                <th>{t('reports.col.result')}</th>
              </tr>
            </thead>
            <tbody>
              {report.stops.map((st) => (
                <tr key={st.sequence_no} className={`verdict-${verdictTone(st.verdict)}`}>
                  <td>{st.sequence_no}</td>
                  <td>
                    <b>{t(`reports.stop.${STOP_KINDS.includes(st.stop_type) ? st.stop_type : 'unknown'}`)}</b>
                    {st.address && <div className="muted small">{st.address}</div>}
                  </td>
                  <td>{st.window_start || st.window_end ? `${dt(st.window_start)} – ${dt(st.window_end)}` : none}</td>
                  <td>{dt(st.planned_arrival)}</td>
                  <td>{dt(st.marked_at)}</td>
                  <td>{formatDeviation(st.deviation_min, t)}</td>
                  <td>
                    <span className={`report-verdict ${verdictTone(st.verdict)}`}>{verdictLabel(t, st.verdict)}</span>
                    {st.verdict === 'failed' && st.failure_reason && (
                      <div className="muted small">{failReasonLabel(t, st.failure_reason)}</div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="report-section">
        <h3>{t('reports.detail.rto')}</h3>
        <RtoBlock rto={report.rto} t={t} locale={locale} />
      </div>

      <details className="report-notes">
        <summary>{t('reports.note.title')}</summary>
        <p>{t('reports.note.mark')}</p>
        <p>{t('reports.note.deviation')}</p>
        <p>{t('reports.note.rto')}</p>
      </details>
    </div>
  );
}
