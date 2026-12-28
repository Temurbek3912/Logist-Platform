import { useState } from 'react';

/**
 * Кнопки «изменить» и «удалить» для строки списка. Удаление — в два
 * шага прямо в строке («Удалить?» → «Да / Нет»), без window.confirm:
 * так одинаково выглядит в браузере и в Electron/Tauri и не выбивает
 * диспетчера из интерфейса.
 *
 * Если backend отказал (409 — запись уже используется в маршрутах),
 * показываем понятное сообщение на языке интерфейса — текст `detail` от
 * backend только русский.
 *
 * Кнопки лежат РЯДОМ со строкой, а не внутри неё, но на всякий случай
 * гасим всплытие клика/клавиш: в строках заказов и машин Enter/Space
 * переключают выбор, и без этого нажатие на «изменить» ещё и меняло бы
 * выбор.
 */
export default function RowActions({ onEdit, onDelete, t, label }) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const stop = (e) => e.stopPropagation();

  async function confirmDelete() {
    setBusy(true);
    setError(null);
    try {
      await onDelete();
    } catch (err) {
      setError(err.status === 409 ? t('common.deleteBlocked') : (err.message || t('common.deleteError')));
      setConfirming(false);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="row-actions" onClick={stop} onKeyDown={stop}>
      {confirming ? (
        <span className="row-confirm" role="group" aria-label={`${t('common.delete')}: ${label}`}>
          <span className="row-confirm-text">{t('common.confirmDelete')}</span>
          <button type="button" className="row-action-btn danger" onClick={confirmDelete} disabled={busy}>
            {busy ? t('common.deleting') : t('common.yes')}
          </button>
          <button type="button" className="row-action-btn" onClick={() => setConfirming(false)} disabled={busy}>
            {t('common.no')}
          </button>
        </span>
      ) : (
        <span className="row-action-icons">
          <button
            type="button"
            className="row-action-btn icon"
            aria-label={`${t('common.edit')}: ${label}`}
            title={t('common.edit')}
            onClick={onEdit}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M12 20h9M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4 12.5-12.5z" />
            </svg>
          </button>
          <button
            type="button"
            className="row-action-btn icon danger"
            aria-label={`${t('common.delete')}: ${label}`}
            title={t('common.delete')}
            onClick={() => { setError(null); setConfirming(true); }}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v6M14 11v6" />
            </svg>
          </button>
        </span>
      )}
      {error && <div className="row-action-error" role="alert">{error}</div>}
    </div>
  );
}
