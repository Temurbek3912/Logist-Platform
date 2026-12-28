import { useState } from 'react';
import { failReasonLabel } from '../utils.js';

/**
 * Под строкой недоставленного заказа: причина и «Вернуть в очередь».
 *
 * Возврат — решение диспетчера, автоматически его не принимает никто: клиент,
 * отказавшийся принять груз, и клиент, которого просто не было дома, требуют
 * разного разговора. После возврата заказ снова «новый» — его можно поправить
 * (окна, адрес, телефон) и включить в новый маршрут.
 *
 * Действие необратимо лишь в смысле «заказ вернулся в очередь» — данные не
 * теряются, поэтому подтверждения в два шага (как у удаления) нет. Ошибки —
 * на языке интерфейса: текст `detail` от backend только русский.
 */
export default function FailedOrderNote({ order, onRequeue, t }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function requeue() {
    setBusy(true);
    setError(null);
    try {
      await onRequeue(order.id);
    } catch (err) {
      // 404/409 сюда не доходят: App их разбирает сам (заказа нет / статус уже другой) и
      // перерисовывает список. Здесь — настоящие сбои: нет связи, ошибка сервера.
      setError(t('orders.requeueError'));
      setBusy(false);
    }
    // При успехе строка перерисуется уже как «новый» заказ, и этот блок исчезнет —
    // сбрасывать busy не нужно (и нельзя: компонент к тому моменту размонтирован).
  }

  return (
    <div className="order-failed-note">
      <span className="reason">
        {t('orders.failedReason')}: <strong>{failReasonLabel(t, order.failure_reason)}</strong>
      </span>
      {onRequeue && (
        <button type="button" className="row-action-btn" disabled={busy} onClick={requeue}>
          {busy ? t('orders.requeueing') : t('orders.requeue')}
        </button>
      )}
      {error && <div className="row-action-error" role="alert">{error}</div>}
    </div>
  );
}
