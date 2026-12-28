import { useEffect, useState } from 'react';
import { accountErrorText } from '../accountErrors.js';

const MIN_LENGTH = 10; // как MIN_PASSWORD_LENGTH на backend (app/services/auth.py); окончательно решает сервер

/**
 * Смена СВОЕГО пароля. Прежний пароль обязателен (украденная открытая сессия не должна позволять сменить
 * пароль без него). После успеха все остальные сессии этой записи завершаются, а эта продолжает работать
 * (api.changePassword сохраняет новый токен). Ошибка «прежний пароль неверен» приходит как 403, а не 401 —
 * иначе приложение выбросило бы человека на экран входа.
 */
export default function ChangePasswordDialog({ onSubmit, onClose, t }) {
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [repeat, setRepeat] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [done, setDone] = useState(false);

  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  async function submit(e) {
    e.preventDefault();
    if (busy) return;
    if (next.length < MIN_LENGTH) { setError(t('account.err.pw.tooShort')); return; }
    if (next !== repeat) { setError(t('account.pw.mismatch')); return; }
    setBusy(true);
    setError(null);
    try {
      await onSubmit(current, next);
      setDone(true);
    } catch (err) {
      setError(accountErrorText(t, err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <form className="modal-card" role="dialog" aria-modal="true" aria-label={t('account.pw.title')} onSubmit={submit}>
        <h2 className="login-title">{t('account.pw.title')}</h2>
        {done ? (
          <>
            <div className="login-notice" role="status">{t('account.pw.changed')}</div>
            <button type="button" className="btn-primary" onClick={onClose}>{t('account.close')}</button>
          </>
        ) : (
          <>
            <p className="login-hint">{t('account.pw.hint', { n: MIN_LENGTH })}</p>
            <label className="login-field">
              <span>{t('account.pw.current')}</span>
              <input type="password" value={current} onChange={(e) => setCurrent(e.target.value)} autoComplete="current-password" autoFocus disabled={busy} />
            </label>
            <label className="login-field">
              <span>{t('account.pw.new')}</span>
              <input type="password" value={next} onChange={(e) => setNext(e.target.value)} autoComplete="new-password" disabled={busy} />
            </label>
            <label className="login-field">
              <span>{t('account.pw.repeat')}</span>
              <input type="password" value={repeat} onChange={(e) => setRepeat(e.target.value)} autoComplete="new-password" disabled={busy} />
            </label>
            {error && <div className="login-error" role="alert">{error}</div>}
            <div className="modal-actions">
              <button type="button" className="btn-secondary" onClick={onClose} disabled={busy}>{t('account.cancel')}</button>
              <button type="submit" className="btn-primary" disabled={busy || !current || !next || !repeat}>
                {busy ? t('login.checking') : t('account.pw.submit')}
              </button>
            </div>
          </>
        )}
      </form>
    </div>
  );
}
