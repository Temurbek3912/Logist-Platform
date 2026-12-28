import { useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import { isPlausibleAccessCode } from '../utils.js';

/**
 * Экран входа: код доступа, который выдал диспетчер (10 символов, например `K7QM4-TXD9P`), либо
 * ссылка от диспетчера (`?code=…`) — тогда вводить ничего не нужно.
 *
 * Код — НАСТОЯЩИЙ секрет, а не идентификатор: он выдаётся диспетчером отдельному водителю, на
 * сервере хранится только его хеш, перебор ограничен. Поэтому прежняя оговорка «вход — это
 * идентификация, а не защита» больше не верна — но и теперь токен нельзя отозвать до конца срока
 * (см. README).
 *
 * Формат проверяется до запроса (подсказка «не похоже на код»), но ответы сервера на «неверный код»
 * и «не код» одинаковы — по ним нельзя подбирать формат. Ввод прощает регистр, пробелы, дефисы и
 * путаницу O/0, I/L/1: код вводят с бумажки на телефоне.
 */
export default function DriverGate({ onSubmit, error, checking }) {
  const { t } = useLanguage();
  const [value, setValue] = useState('');
  const [touched, setTouched] = useState(false);

  const invalid = touched && !isPlausibleAccessCode(value);

  function submit(e) {
    e.preventDefault();
    setTouched(true);
    if (isPlausibleAccessCode(value)) onSubmit(value.trim());
  }

  return (
    <form className="card gate" onSubmit={submit}>
      <h1 className="card-title">{t('gate.title')}</h1>
      <p className="muted">{t('gate.hint')}</p>
      <label className="field">
        {t('gate.label')}
        <input
          value={value}
          onChange={(e) => setValue(e.target.value)}
          autoCapitalize="characters"
          autoCorrect="off"
          autoComplete="off"
          spellCheck={false}
          inputMode="text"
          placeholder="XXXXX-XXXXX"
          className="code-input"
        />
      </label>
      {invalid && <div className="message error">{t('gate.invalid')}</div>}
      {error && <div className="message error" role="alert">{error}</div>}
      <button type="submit" className="btn-primary" disabled={checking}>
        {checking ? t('gate.checking') : t('gate.button')}
      </button>
    </form>
  );
}
