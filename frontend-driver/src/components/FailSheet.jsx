import { useEffect, useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import { FAIL_REASONS_BY_STOP } from '../utils.js';

/**
 * «Не получилось»: окно выбора причины. Нарочно в два шага (выбрать причину →
 * подтвердить), потому что отметку нельзя отменить: заказ становится
 * «не доставлен», и случайный тап по кнопке в кабине не должен этого
 * делать. Подтверждение неактивно, пока причина не выбрана.
 *
 * Причины — коды из utils.js::FAIL_REASONS_BY_STOP (тот же набор, что и
 * на backend), свой список у забора и у доставки. Показываются только
 * переведённые подписи; код уходит на сервер.
 */
export default function FailSheet({ stopType, busy, onConfirm, onCancel }) {
  const { t } = useLanguage();
  const [reason, setReason] = useState(null);
  const reasons = FAIL_REASONS_BY_STOP[stopType] || [];

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === 'Escape' && !busy) onCancel();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [busy, onCancel]);

  return (
    <div className="fail-overlay" onClick={() => !busy && onCancel()}>
      <div
        className="fail-sheet"
        role="dialog"
        aria-modal="true"
        aria-label={t(`fail.title.${stopType}`)}
        onClick={(e) => e.stopPropagation()}
      >
        <h2 className="card-title">{t(`fail.title.${stopType}`)}</h2>
        <p className="muted">{t('fail.hint')}</p>

        <div className="fail-reasons" role="radiogroup" aria-label={t('fail.reasonLabel')}>
          {reasons.map((code) => (
            <button
              key={code}
              type="button"
              role="radio"
              aria-checked={reason === code}
              data-reason={code}
              className={`fail-reason${reason === code ? ' selected' : ''}`}
              disabled={busy}
              onClick={() => setReason(code)}
            >
              {t(`fail.reason.${code}`)}
            </button>
          ))}
        </div>

        <div className="confirm-actions">
          <button type="button" className="btn-secondary" disabled={busy} onClick={onCancel}>
            {t('fail.cancel')}
          </button>
          <button
            type="button"
            className="btn-danger"
            disabled={busy || !reason}
            onClick={() => onConfirm(reason)}
          >
            {t('fail.confirm')}
          </button>
        </div>
      </div>
    </div>
  );
}
