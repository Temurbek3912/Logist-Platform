import { useLanguage } from '../i18n/LanguageContext.jsx';

/**
 * Состояние офлайн-очереди — над всем остальным, сразу под шапкой.
 *  * «Не отправлено: N» + «Отправить сейчас» — пока в очереди что-то есть. Водитель должен видеть, что
 *    его отметки ещё НЕ у диспетчера, а не думать, что раз экран обновился, всё ушло.
 *  * Предупреждение, если телефон не даёт сохранить очередь (она переживёт только то, пока открыто
 *    приложение).
 *  * Отказы сервера («рейс отменён», «остановка уже отмечена иначе»): действие убрано из очереди, и
 *    молча это пропустить нельзя — водитель закрывает сообщение сам.
 */
export default function SyncBar({ pending, persistent, rejected, onSendNow, onDismiss }) {
  const { t } = useLanguage();
  return (
    <>
      {pending > 0 && (
        <div className="message warn sync-pending" role="status">
          <span>{t('sync.pending', { n: pending })}</span>
          <button type="button" className="link-btn" onClick={onSendNow}>{t('sync.sendNow')}</button>
        </div>
      )}
      {pending > 0 && !persistent && (
        <div className="message error sync-not-persistent" role="alert">
          <span>{t('sync.notPersistent')}</span>
        </div>
      )}
      {rejected.map((r) => (
        <div key={r.id} className="message error sync-rejected" role="alert">
          <span>{r.text}</span>
          <button type="button" className="link-btn" onClick={() => onDismiss(r.id)} aria-label={t('common.close')}>
            ×
          </button>
        </div>
      ))}
    </>
  );
}
