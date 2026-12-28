import { useState } from 'react';

/**
 * «Отменить маршрут» — в два шага прямо на месте («Отменить? Заказы вернутся
 * в очередь» → «Да, отменить / Нет»), как и удаление в RowActions.jsx: отмена
 * необратима (маршрут удаляется, его придётся строить заново), поэтому одного
 * случайного клика недостаточно.
 *
 * Компонент рисуется с key={route_id}: при переключении вкладки на другой
 * маршрут его состояние (вопрос, ошибка) сбрасывается, а не «переезжает».
 */
export default function CancelRoute({ onCancel, t }) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await onCancel();
    } catch (err) {
      setError(err.status === 409 ? t('route.cancelBlocked') : (err.message || t('route.cancelError')));
      setConfirming(false);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="route-cancel">
      {confirming ? (
        <span className="row-confirm" role="group" aria-label={t('route.cancel')}>
          <span className="row-confirm-text">{t('route.cancelConfirm')}</span>
          <button type="button" className="row-action-btn danger" onClick={confirm} disabled={busy}>
            {busy ? t('route.cancelling') : t('route.cancelYes')}
          </button>
          <button type="button" className="row-action-btn" onClick={() => setConfirming(false)} disabled={busy}>
            {t('common.no')}
          </button>
        </span>
      ) : (
        <button
          type="button"
          className="row-action-btn danger"
          onClick={() => { setError(null); setConfirming(true); }}
        >
          {t('route.cancel')}
        </button>
      )}
      {error && <div className="row-action-error" role="alert">{error}</div>}
    </div>
  );
}
