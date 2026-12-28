import { useCallback, useEffect, useRef, useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import PositionsPanel from './PositionsPanel.jsx';

// Как часто перечитываем позиции, пока вкладка открыта: положение машины устаревает за минуты, и ждать кнопки
// «Обновить» тут нельзя (в отличие от отчётов). Водитель шлёт точку раз в 30 с, так что чаще 15 с смысла нет.
export const POSITIONS_POLL_MS = 15000;

/**
 * Раздел «На рейсе»: загрузка и автообновление. Ответ с устаревшим номером запроса выбрасывается (медленный ответ не
 * должен затирать более свежий), а опрос идёт только пока раздел открыт (эффект снимается при уходе на другую вкладку).
 */
export default function PositionsView({ listPositions }) {
  const { t } = useLanguage();
  const [rows, setRows] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [updatedAt, setUpdatedAt] = useState(null);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const data = await listPositions();
      if (mine !== seq.current) return;
      setRows(data);
      setError(null);
      setUpdatedAt(new Date().toISOString());
    } catch (e) {
      if (mine !== seq.current) return;
      // Прежний список не показываем «как есть» при ошибке: позиции быстро стареют, и устаревшая таблица без пометки
      // вводила бы в заблуждение сильнее, чем честное «нет связи».
      setRows(null);
      setError(e && e.network ? t('positions.networkFailed') : t('positions.loadFailed'));
    } finally {
      if (mine === seq.current) setLoading(false);
    }
  }, [listPositions, t]);

  useEffect(() => {
    load();
    const id = setInterval(load, POSITIONS_POLL_MS);
    return () => clearInterval(id);
  }, [load]);

  return (
    <div className="positions-board">
      <PositionsPanel
        rows={rows}
        loading={loading && !rows}
        error={error}
        updatedAt={updatedAt}
        onRetry={load}
        onRefresh={load}
      />
    </div>
  );
}
