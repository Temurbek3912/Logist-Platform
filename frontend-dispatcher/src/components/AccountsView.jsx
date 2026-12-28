import { useCallback, useEffect, useRef, useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import { accountErrorText } from '../accountErrors.js';
import AccountsPanel from './AccountsPanel.jsx';

/**
 * Раздел «Учётные записи» (только администратор): загрузка списка записей и журнала, действия над записями.
 * Ответ с устаревшим номером запроса выбрасывается — медленный ответ не должен затереть более свежий.
 * Любое действие заканчивается перечитыванием обоих списков: журнал дописывается самим сервером, и показывать
 * надо то, что там на самом деле, а не то, что мы ожидаем.
 */
export default function AccountsView({ api, meLogin }) {
  const { t, lang } = useLanguage();
  const [accounts, setAccounts] = useState(null);
  const [audit, setAudit] = useState([]);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const [acc, log] = await Promise.all([api.listAccounts(), api.listAudit(100)]);
      if (mine !== seq.current) return;
      setAccounts(acc);
      setAudit(log);
      setError(null);
    } catch (e) {
      if (mine !== seq.current) return;
      setError(accountErrorText(t, e));
    }
  }, [api, t]);

  useEffect(() => { load(); }, [load]);

  async function act(fn, successKey) {
    setBusy(true);
    setNotice(null);
    try {
      await fn();
      if (successKey) setNotice({ type: 'success', text: t(successKey) });
    } catch (err) {
      setNotice({ type: 'error', text: accountErrorText(t, err) });
      throw err;
    } finally {
      setBusy(false);
      load();
    }
  }

  // Создание и сброс пароля сами показывают ошибку у своей формы (поэтому пробрасываем её выше), остальное — в общей полосе.
  const create = (data) => act(() => api.createAccount(data), 'account.created').catch((e) => { setNotice(null); throw e; });
  const update = (id, changes) => act(() => api.updateAccount(id, changes), 'account.updated').catch(() => {});
  const resetPassword = (id, value) => act(() => api.resetAccountPassword(id, value), 'account.resetDone').catch((e) => { setNotice(null); throw e; });

  if (error && !accounts) {
    return <div className="accounts-board"><div className="panel panel-error" role="alert">{error} <button className="retry-link" onClick={load}>{t('account.refresh')}</button></div></div>;
  }
  if (!accounts) return <div className="accounts-board"><div className="panel panel-loading">{t('account.loading')}</div></div>;

  return (
    <AccountsPanel
      accounts={accounts} audit={audit} meLogin={meLogin} lang={lang} t={t}
      onCreate={create} onUpdate={update} onResetPassword={resetPassword} onRefresh={load}
      busy={busy} notice={notice}
    />
  );
}
