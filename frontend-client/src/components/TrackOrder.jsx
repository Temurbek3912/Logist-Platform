import { useEffect, useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import { formatDateTime } from '../utils.js';

const STAGES = ['new', 'planned', 'in_transit', 'delivered'];

/**
 * Статус отслеживания — GET /orders/{id}/track (публичный, без
 * аутентификации: код и есть допуск, см. README.md). 404 и сетевые ошибки
 * различаются явно — «не найдено» не то же самое, что «сервер недоступен».
 *
 * `onTrack` (App.jsx → api.trackOrder) приходит пропом, а не импортом
 * api.js напрямую — так же, как формы диспетчерского приложения получают
 * onCreate/onUpdate: api.js читает import.meta.env, которого нет при
 * SSR-проверке (scripts/ssr-check.mjs) вне сборки Vite.
 */
export default function TrackOrder({ onTrack, initialCode = '', onInitialCodeUsed }) {
  const { t, locale } = useLanguage();
  const [code, setCode] = useState(initialCode);
  const [loading, setLoading] = useState(false);
  const [order, setOrder] = useState(null);
  const [error, setError] = useState(null);

  async function track(e) {
    e?.preventDefault();
    const trimmed = code.trim();
    if (!trimmed) return;
    setLoading(true);
    setError(null);
    setOrder(null);
    try {
      const result = await onTrack(trimmed);
      setOrder(result);
    } catch (err) {
      setError(err.status === 404 ? t('track.notFound') : t('track.error'));
    } finally {
      setLoading(false);
      onInitialCodeUsed?.();
    }
  }

  // Пришли сюда сразу после успешной отправки заявки (App.jsx::goTrack) —
  // код уже есть, ищем сразу, не заставляя нажимать «Отследить» второй раз.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (initialCode) track(); }, []);


  const stageIndex = order ? STAGES.indexOf(order.status) : -1;
  const cancelled = order?.status === 'cancelled';
  // Недоставленный заказ (водитель не смог забрать или отдать груз). Без отдельной
  // ветки клиент увидел бы пустую временную шкалу (ни один шаг не пройден) и «ожидаемую
  // доставку: пока не определено» — как будто с заказом всё в порядке. Причину
  // (клиента не было, отказ, адрес) клиенту нарочно не показываем: backend её в публичный
  // ответ не отдаёт.
  const failed = order?.status === 'failed';

  return (
    <div className="track-screen">
      <form className="track-form" onSubmit={track}>
        <label className="field">
          {t('track.inputLabel')}
          <input
            type="text"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            placeholder={t('track.inputPlaceholder')}
            autoComplete="off"
          />
        </label>
        <button type="submit" className="btn-primary" disabled={loading || !code.trim()}>
          {loading ? t('track.searching') : t('track.button')}
        </button>
      </form>

      {error && <p className="message error">{error}</p>}

      {order && (
        <div className="track-result">
          {!cancelled && !failed && (
            <ol className="timeline" aria-label={t('app.tabTrack')}>
              {STAGES.map((stage, i) => (
                <li
                  key={stage}
                  className={`timeline-step${i <= stageIndex ? ' done' : ''}${i === stageIndex ? ' current' : ''}`}
                >
                  <span className="timeline-dot" aria-hidden="true" />
                  <span className="timeline-label">{t(`orderStatus.${stage}`)}</span>
                </li>
              ))}
            </ol>
          )}
          {cancelled && (
            <p className="message error">{t('orderStatus.cancelled')}</p>
          )}
          {failed && (
            <div className="message error" role="status">
              <strong>{t('orderStatus.failed')}</strong>
              <p>{t('track.failedNote')}</p>
            </div>
          )}

          <dl className="track-details">
            <div><dt>{t('track.pickupLabel')}</dt><dd>{order.pickup_address}</dd></div>
            <div><dt>{t('track.deliveryLabel')}</dt><dd>{order.delivery_address}</dd></div>
            <div><dt>{t('track.weightLabel')}</dt><dd>{order.weight_kg} кг</dd></div>
            <div><dt>{t('track.volumeLabel')}</dt><dd>{order.volume_m3} м³</dd></div>
            <div>
              <dt>{t('track.pickupWindowLabel')}</dt>
              <dd>{formatDateTime(order.pickup_window_start, locale)} – {formatDateTime(order.pickup_window_end, locale)}</dd>
            </div>
            <div>
              <dt>{t('track.deliveryWindowLabel')}</dt>
              <dd>{formatDateTime(order.delivery_window_start, locale)} – {formatDateTime(order.delivery_window_end, locale)}</dd>
            </div>
            {!failed && (
              <div>
                <dt>{t('track.etaLabel')}</dt>
                <dd>{order.estimated_delivery ? formatDateTime(order.estimated_delivery, locale) : t('track.etaUnknown')}</dd>
              </div>
            )}
          </dl>
        </div>
      )}
    </div>
  );
}
