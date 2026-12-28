import { useLanguage } from '../i18n/LanguageContext.jsx';

const LANG_LABELS = { ru: 'RU', uz: "O'Z", en: 'EN' };

/**
 * Нарочно минимальная шапка: заголовок и переключатель языка. Без часов и
 * переключателя темы, как в диспетчерском TopBar.jsx, — клиенту, заходящему
 * на страницу раз в несколько дней, чтобы отследить одну посылку, это не
 * нужно, а лишние элементы делают страницу тяжелее.
 */
export default function TopBar() {
  const { t, lang, setLang } = useLanguage();
  return (
    <header className="topbar">
      <span className="topbar-title">{t('app.title')}</span>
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
    </header>
  );
}
