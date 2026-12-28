import { useState } from 'react';

/**
 * Экран входа диспетчера: логин и пароль его учётной записи (у каждого диспетчера своя; первого
 * администратора создаёт вход admin + DISPATCHER_PASSWORD из .env — см. backend-stack/README.md, 2.2).
 *
 * Тексты ошибок — на языке интерфейса и по КОДУ ответа, а не по тексту backend (тот только
 * по-русски). Принципиально разные случаи, и каждому — своё сообщение:
 *   * неверный логин или пароль (401 invalid_credentials) — одно сообщение на оба случая (по ответу
 *     нельзя понять, существует ли логин);
 *   * запись отключена (401 account_disabled) — приходит только после верного пароля;
 *   * слишком много попыток (429) — сколько ждать (в минутах, округляя ВВЕРХ: «через 0 минут»
 *     человека бы запутало);
 *   * сервер недоступен — отдельное сообщение И кнопка «Демо-режим»: раньше без backend
 *     приложение само показывало демо-данные, и терять это из-за экрана входа незачем.
 *
 * Последний введённый логин запоминается в localStorage (не секрет) — пароль нет. Поля — username и
 * current-password: менеджер паролей браузера должен уметь их запомнить.
 */
const LOGIN_KEY = 'logist-dispatcher-login';

function readLogin() {
  try {
    return localStorage.getItem(LOGIN_KEY) || '';
  } catch (e) {
    return '';
  }
}

// Сообщение над формой после принудительного выхода (App.jsx кладёт его в sessionStorage перед перезагрузкой).
const NOTICE_KEYS = { expired: 'login.expired', revoked: 'login.revoked', disabled: 'login.accountDisabledNotice' };

export default function LoginGate({ onSubmit, onDemo, notice, t }) {
  const [login, setLogin] = useState(readLogin);
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null); // { kind, minutes? }

  async function submit(e) {
    e.preventDefault();
    if (busy || !password || !login.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await onSubmit(login.trim(), password);
      try { localStorage.setItem(LOGIN_KEY, login.trim()); } catch (e) { /* не критично */ }
      // Успех: App сам уберёт экран входа — компонент к этому моменту размонтируется.
    } catch (err) {
      if (err.network) setError({ kind: 'network' });
      else if (err.status === 429) setError({ kind: 'tooMany', minutes: Math.max(1, Math.ceil((err.retryAfter || 60) / 60)) });
      else if (err.status === 401 && err.code === 'account_disabled') setError({ kind: 'disabled' });
      else if (err.status === 401) setError({ kind: 'invalid' });
      else setError({ kind: 'generic' });
      setBusy(false);
    }
  }

  const message = error
    ? error.kind === 'tooMany'
      ? t('login.tooMany', { n: error.minutes })
      : t(`login.${error.kind}`)
    : null;

  return (
    <main className="login-wrap">
      <form className="login-card" onSubmit={submit}>
        <h2 className="login-title">{t('login.title')}</h2>
        <p className="login-hint">{t('login.hint')}</p>

        {notice && NOTICE_KEYS[notice] && <div className="login-notice" role="status">{t(NOTICE_KEYS[notice])}</div>}

        <label className="login-field">
          <span>{t('login.login')}</span>
          <input
            type="text"
            value={login}
            onChange={(e) => setLogin(e.target.value)}
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            autoFocus={!login}
            disabled={busy}
          />
        </label>

        <label className="login-field">
          <span>{t('login.password')}</span>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            autoFocus={Boolean(login)}
            disabled={busy}
          />
        </label>

        {message && <div className="login-error" role="alert">{message}</div>}

        <button type="submit" className="login-submit" disabled={busy || !password || !login.trim()}>
          {busy ? t('login.checking') : t('login.submit')}
        </button>

        {error && error.kind === 'network' && onDemo && (
          <button type="button" className="login-demo" onClick={onDemo}>{t('login.demo')}</button>
        )}
      </form>
    </main>
  );
}
