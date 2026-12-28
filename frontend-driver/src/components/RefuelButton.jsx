import { useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';

/**
 * «Срочная АЗС». Нажатие не отправляет запрос сразу — сначала подтверждение:
 * случайный тап в кабине не должен перестраивать маршрут. Позицию
 * определяет родительский компонент (onConfirm), здесь только интерфейс.
 *
 * blocked — в очереди на телефоне есть неотправленные отметки. Сервер вставил бы заправку «после
 * последней остановки, которую знает он», а не водитель, то есть не в то место маршрута. Кнопка
 * недоступна, пока очередь не уйдёт, и подпись говорит почему (а не просто серая кнопка).
 */
export default function RefuelButton({ busy, blocked, working, onConfirm }) {
  const { t } = useLanguage();
  const [asking, setAsking] = useState(false);

  if (asking) {
    return (
      <div className="card confirm" role="alertdialog" aria-label={t('refuel.confirmTitle')}>
        <h2 className="card-title">{t('refuel.confirmTitle')}</h2>
        <p className="muted">{t('refuel.confirmText')}</p>
        <div className="confirm-actions">
          <button type="button" className="btn-secondary" onClick={() => setAsking(false)}>
            {t('refuel.cancel')}
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={busy || blocked}
            onClick={() => {
              setAsking(false);
              onConfirm();
            }}
          >
            {t('refuel.confirm')}
          </button>
        </div>
      </div>
    );
  }

  return (
    <>
      <button type="button" className="btn-refuel" disabled={busy || blocked} onClick={() => setAsking(true)}>
        {working ? t(`refuel.${working}`) : t('refuel.button')}
      </button>
      {blocked && <p className="muted blocked-hint">{t('sync.blocked.refuel')}</p>}
    </>
  );
}
