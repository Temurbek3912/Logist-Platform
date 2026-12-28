import { useLanguage } from '../i18n/LanguageContext.jsx';

const LANG_LABELS = { ru: 'RU', uz: "O'Z", en: 'EN' };

/**
 * Шапка: название, переключатель языка и «Выйти» (только когда водитель
 * вошёл). Без часов и темы — как и в клиентском приложении: экран и так
 * тесный, а тема подхватывается из настроек телефона сама.
 */
export default function TopBar({ onSignOut }) {
  const { t, lang, setLang } = useLanguage();
  return (
    <header className="topbar">
      <span className="topbar-title">{t('app.title')}</span>
      <div className="topbar-right">
        <div className="lang-switch" role="radiogroup" aria-label="Language">
          {['ru', 'uz', 'en'].map((code) => (
            <button
              key={code}
              type="button"
              className={`lang-btn${lang === code ? ' active' : ''}`}
              role="radio"
              aria-checked={lang === code}
              onClick={() => setLang(code)}
            >
              {LANG_LABELS[code]}
            </button>
          ))}
        </div>
        {onSignOut && (
          <button type="button" className="link-btn" onClick={onSignOut}>
            {t('topbar.signOut')}
          </button>
        )}
      </div>
    </header>
  );
}
