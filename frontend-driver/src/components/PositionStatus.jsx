import { useLanguage } from '../i18n/LanguageContext.jsx';

// Состояния, о которых водителю надо сказать. idle и no_route — молчим: передачи нет и говорить не о чем.
const SHOWN = ['waiting', 'ok', 'error', 'unavailable', 'denied', 'unsupported'];

/**
 * Одна строка: передаётся ли позиция диспетчеру и, если нет, почему. Водитель должен ВСЕГДА видеть, что его позиция
 * уходит диспетчеру (слежение за человеком не бывает «тихим»), а проблема (запрещена геолокация) — не оставаться
 * незамеченной.
 */
export default function PositionStatus({ state }) {
  const { t } = useLanguage();
  if (!SHOWN.includes(state)) return null;
  const tone = state === 'ok' ? 'ok' : state === 'waiting' ? 'wait' : 'warn';
  return (
    <p className={`position-status ${tone}`} role="status" data-state={state}>
      <span className="position-dot" aria-hidden="true" />
      {t(`position.${state}`)}
    </p>
  );
}
