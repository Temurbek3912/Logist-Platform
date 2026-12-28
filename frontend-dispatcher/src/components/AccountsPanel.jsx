import { useState } from 'react';
import { LOCALE_TAG } from '../i18n/translations.js';
import { accountErrorText, auditActionText, auditDetailText } from '../accountErrors.js';

function formatWhen(iso, lang) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleString(LOCALE_TAG[lang] || 'ru-RU', { dateStyle: 'short', timeStyle: 'short' });
}

const EMPTY_FORM = { login: '', full_name: '', password: '', is_admin: false };

/**
 * Учётные записи диспетчеров и журнал действий — только отображение и локальное состояние форм (загрузка и
 * запросы — в AccountsView). Права на самом деле проверяет сервер (require_admin, защита от самоблокировки и от
 * потери последнего администратора); здесь лишь не предлагаем заведомо недопустимое: у СВОЕЙ строки нет кнопок
 * «отключить» и «снять роль».
 */
export default function AccountsPanel({
  accounts, audit, meLogin, lang, t,
  onCreate, onUpdate, onResetPassword, onRefresh, busy, notice,
}) {
  const [form, setForm] = useState(EMPTY_FORM);
  const [formError, setFormError] = useState(null);
  const [resetFor, setResetFor] = useState(null); // id записи, у которой открыто поле нового пароля
  const [resetValue, setResetValue] = useState('');
  const [resetError, setResetError] = useState(null);

  async function create(e) {
    e.preventDefault();
    setFormError(null);
    try {
      await onCreate({ login: form.login.trim(), full_name: form.full_name.trim(), password: form.password, is_admin: form.is_admin });
      setForm(EMPTY_FORM);
    } catch (err) {
      setFormError(accountErrorText(t, err));
    }
  }

  async function reset(e, id) {
    e.preventDefault();
    setResetError(null);
    try {
      await onResetPassword(id, resetValue);
      setResetFor(null);
      setResetValue('');
    } catch (err) {
      setResetError(accountErrorText(t, err));
    }
  }

  return (
    <div className="accounts-board">
      <section className="panel">
        <div className="panel-head">
          <h2>{t('account.title')}</h2>
          <span className="count">{accounts.length}</span>
          <button type="button" className="btn-secondary small" onClick={onRefresh}>{t('account.refresh')}</button>
        </div>
        {notice && <div className={notice.type === 'error' ? 'login-error' : 'login-notice'} role={notice.type === 'error' ? 'alert' : 'status'}>{notice.text}</div>}
        <table className="acc-table">
          <thead>
            <tr>
              <th>{t('account.colName')}</th>
              <th>{t('account.colLogin')}</th>
              <th>{t('account.colRole')}</th>
              <th>{t('account.colStatus')}</th>
              <th>{t('account.colActions')}</th>
            </tr>
          </thead>
          <tbody>
            {accounts.map((a) => {
              const mine = a.login === meLogin;
              return (
                <tr key={a.id} className={a.is_active ? '' : 'acc-off'} data-login={a.login}>
                  <td>{a.full_name}{mine && <span className="acc-me"> {t('account.you')}</span>}</td>
                  <td><code>{a.login}</code></td>
                  <td>{a.is_admin ? t('account.roleAdmin') : t('account.roleDispatcher')}</td>
                  <td><span className={`report-status ${a.is_active ? 'active' : 'cancelled'}`}>{a.is_active ? t('account.active') : t('account.disabled')}</span></td>
                  <td>
                    <div className="acc-actions">
                      {!mine && (
                        <>
                          <button type="button" className="btn-secondary small" disabled={busy}
                            onClick={() => onUpdate(a.id, { is_active: !a.is_active })}>
                            {a.is_active ? t('account.disable') : t('account.enable')}
                          </button>
                          <button type="button" className="btn-secondary small" disabled={busy}
                            onClick={() => onUpdate(a.id, { is_admin: !a.is_admin })}>
                            {a.is_admin ? t('account.makeDispatcher') : t('account.makeAdmin')}
                          </button>
                        </>
                      )}
                      <button type="button" className="btn-secondary small" disabled={busy}
                        onClick={() => { setResetFor(resetFor === a.id ? null : a.id); setResetValue(''); setResetError(null); }}>
                        {t('account.resetPassword')}
                      </button>
                    </div>
                    {resetFor === a.id && (
                      <form className="acc-reset" onSubmit={(e) => reset(e, a.id)}>
                        <input type="password" value={resetValue} onChange={(e) => setResetValue(e.target.value)}
                          autoComplete="new-password" placeholder={t('account.newPassword')} aria-label={t('account.newPassword')} autoFocus />
                        <button type="submit" className="btn-primary small" disabled={busy || !resetValue}>{t('account.resetConfirm')}</button>
                        <div className="acc-note">{t('account.resetNote')}</div>
                        {resetError && <div className="login-error" role="alert">{resetError}</div>}
                      </form>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>

        <form className="acc-create" onSubmit={create}>
          <h3>{t('account.create')}</h3>
          <div className="acc-create-grid">
            <label className="login-field"><span>{t('account.colName')}</span>
              <input type="text" value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} disabled={busy} />
            </label>
            <label className="login-field"><span>{t('account.colLogin')}</span>
              <input type="text" value={form.login} onChange={(e) => setForm({ ...form, login: e.target.value })}
                autoCapitalize="none" spellCheck={false} disabled={busy} />
            </label>
            <label className="login-field"><span>{t('account.password')}</span>
              <input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })}
                autoComplete="new-password" disabled={busy} />
            </label>
            <label className="acc-check">
              <input type="checkbox" checked={form.is_admin} onChange={(e) => setForm({ ...form, is_admin: e.target.checked })} disabled={busy} />
              {t('account.roleAdmin')}
            </label>
          </div>
          <div className="acc-note">{t('account.loginRule')}</div>
          {formError && <div className="login-error" role="alert">{formError}</div>}
          <button type="submit" className="btn-primary small" disabled={busy || !form.login.trim() || !form.full_name.trim() || !form.password}>
            {t('account.createSubmit')}
          </button>
        </form>
      </section>

      <section className="panel">
        <div className="panel-head">
          <h2>{t('audit.title')}</h2>
          <span className="count">{audit.length}</span>
        </div>
        <p className="acc-note acc-note-pad">{t('audit.note')}</p>
        {audit.length === 0 ? (
          <div className="panel-loading">{t('audit.empty')}</div>
        ) : (
          <table className="acc-table">
            <thead>
              <tr><th>{t('audit.colWhen')}</th><th>{t('audit.colWho')}</th><th>{t('audit.colAction')}</th><th>{t('audit.colDetail')}</th></tr>
            </thead>
            <tbody>
              {audit.map((e) => (
                <tr key={e.id}>
                  <td>{formatWhen(e.at, lang)}</td>
                  <td>{e.actor_name || e.actor_login || t('audit.unknownActor')}</td>
                  <td>{auditActionText(t, e.action)}</td>
                  <td>{auditDetailText(t, e)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
