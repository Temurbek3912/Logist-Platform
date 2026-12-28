import { useCallback, useEffect, useRef, useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import ReportDetail from './ReportDetail.jsx';
import ReportList from './ReportList.jsx';

/**
 * Раздел «Отчёты»: слева список рейсов, справа подробный отчёт выбранного. Загрузку делает этот компонент
 * (listReports/getReport приходят параметрами — в приложении это api.listRouteReports/api.getRouteReport),
 * показывают ReportList и ReportDetail.
 *
 * Ответы на запросы могут приходить не в том порядке, в каком их отправили (быстро щёлкнули по двум рейсам или
 * сменили фильтр): у каждого запроса свой номер, и ответ с устаревшим номером выбрасывается — иначе на экране
 * мог бы остаться отчёт не того рейса, который выбран.
 */
export default function ReportsView({ listReports, getReport }) {
  const { t } = useLanguage();
  const [filter, setFilter] = useState('all');
  const [rows, setRows] = useState(null);
  const [listLoading, setListLoading] = useState(true);
  const [listError, setListError] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [report, setReport] = useState(null);
  const [reportLoading, setReportLoading] = useState(false);
  const [reportError, setReportError] = useState(null);
  const listSeq = useRef(0);
  const reportSeq = useRef(0);
  const selectedRef = useRef(null);
  selectedRef.current = selectedId;

  const errorText = useCallback((e) => (e && e.network ? t('reports.networkFailed') : t('reports.loadFailed')), [t]);

  const loadReport = useCallback(async (id) => {
    const seq = ++reportSeq.current;
    setReportLoading(true);
    setReportError(null);
    try {
      const r = await getReport(id);
      if (seq !== reportSeq.current) return;
      setReport(r);
    } catch (e) {
      if (seq !== reportSeq.current) return;
      setReport(null);
      setReportError(errorText(e));
    } finally {
      if (seq === reportSeq.current) setReportLoading(false);
    }
  }, [getReport, errorText]);

  const loadList = useCallback(async () => {
    const seq = ++listSeq.current;
    setListLoading(true);
    setListError(null);
    try {
      const data = await listReports(filter);
      if (seq !== listSeq.current) return;
      setRows(data);
      // Выбранный рейс пропал из списка (сменили фильтр) — убираем и его отчёт, чтобы не показывать чужое.
      if (selectedRef.current && !data.some((r) => r.route_id === selectedRef.current)) {
        reportSeq.current += 1;
        setSelectedId(null);
        setReport(null);
        setReportError(null);
        setReportLoading(false);
      }
    } catch (e) {
      if (seq !== listSeq.current) return;
      setRows(null);
      setListError(errorText(e));
    } finally {
      if (seq === listSeq.current) setListLoading(false);
    }
  }, [listReports, filter, errorText]);

  useEffect(() => {
    loadList();
  }, [loadList]);

  const select = (id) => {
    setSelectedId(id);
    setReport(null);
    loadReport(id);
  };

  const refresh = () => {
    loadList();
    if (selectedId) loadReport(selectedId);
  };

  return (
    <div className="reports-board">
      <ReportList
        rows={rows}
        selectedId={selectedId}
        onSelect={select}
        filter={filter}
        onFilterChange={setFilter}
        loading={listLoading && !rows}
        error={listError}
        onRetry={loadList}
      />
      <div className="reports-detail-col">
        <div className="reports-toolbar">
          <button type="button" className="btn-secondary small" onClick={refresh}>{t('reports.refresh')}</button>
        </div>
        <ReportDetail
          report={report}
          loading={reportLoading}
          error={reportError}
          onRetry={() => selectedId && loadReport(selectedId)}
        />
      </div>
    </div>
  );
}
