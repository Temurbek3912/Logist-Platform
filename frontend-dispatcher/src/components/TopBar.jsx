import { useEffect, useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import { LANGS, LANG_LABELS, LANG_NAMES } from '../i18n/translations.js';

const DAY_ABBR = {
  ru: ['вс', 'пн', 'вт', 'ср', 'чт', 'пт', 'сб'],
  uz: ['Yak', 'Du', 'Se', 'Chor', 'Pay', 'Ju', 'Sha'],
  en: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'],
};
const MONTH_ABBR = {
  ru: ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'],
  uz: ['Yan', 'Fev', 'Mar', 'Apr', 'May', 'Iyun', 'Iyul', 'Avg', 'Sen', 'Okt', 'Noy', 'Dek'],
  en: ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'],
};

const VIEW_KEYS = { plan: 'topbar.viewPlan', reports: 'topbar.viewReports', positions: 'topbar.viewPositions', accounts: 'topbar.viewAccounts' };

function pad(n) {
  return n < 10 ? `0${n}` : `${n}`;
}

function Clock({ lang }) {
  const [now, setNow] = useState(new Date());
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 15000);
    return () => clearInterval(id);
  }, []);
  const days = DAY_ABBR[lang] || DAY_ABBR.ru;
  const months = MONTH_ABBR[lang] || MONTH_ABBR.ru;
  return (
    <div className="clock">
      <div className="time">{pad(now.getHours())}:{pad(now.getMinutes())}</div>
      <div className="date">{days[now.getDay()]}, {now.getDate()} {months[now.getMonth()]}</div>
    </div>
  );
}

function LanguageSwitcher({ lang, setLang, ariaLabel }) {
  return (
    <div className="lang-switch" role="radiogroup" aria-label={ariaLabel}>
      {LANGS.map((code) => (
        <button
          key={code}
          type="button"
          className={`lang-btn${lang === code ? ' active' : ''}`}
          role="radio"
          aria-checked={lang === code}
          title={LANG_NAMES[code]}
          onClick={() => setLang(code)}
        >
          {LANG_LABELS[code]}
        </button>
      ))}
    </div>
  );
}

export default function TopBar({ theme, onToggleTheme, apiOnline, onLogout, hideStatus, view, onViewChange, account, onChangePassword }) {
  const { t, lang, setLang } = useLanguage();
  const isDark = theme === 'dark';
  return (
    <header className="topbar">
      <div className="brand">
        <svg className="brand-mark" viewBox="0 0 32 32" fill="none">
          <circle cx="5" cy="25" r="2.4" fill="none" stroke="var(--teal)" strokeWidth="2" />
          <path d="M7 24 L15 12 L27 7" stroke="var(--teal)" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
          <circle cx="27" cy="7" r="3" fill="var(--amber)" />
        </svg>
        <div className="brand-text">
          <h1>Logist</h1>
          <p>{t('topbar.tagline')}</p>
        </div>
      </div>
      {onViewChange && (
        <div className="view-switch" role="tablist" aria-label={t('topbar.viewsAria')}>
          {['plan', 'reports', 'positions', ...(account && account.is_admin ? ['accounts'] : [])].map((v) => (
            <button
              key={v}
              type="button"
              role="tab"
              aria-selected={view === v}
              className={`view-btn${view === v ? ' active' : ''}`}
              onClick={() => onViewChange(v)}
            >
              {t(VIEW_KEYS[v])}
            </button>
          ))}
        </div>
      )}
      <div className="topbar-right">
        {!hideStatus && (
          <div className="status-pill">
            <span className="status-dot" style={{ background: apiOnline ? 'var(--teal)' : 'var(--amber)' }} />
            {apiOnline ? t('topbar.allOk') : t('topbar.demoMode')}
          </div>
        )}
        <Clock lang={lang} />
        <LanguageSwitcher lang={lang} setLang={setLang} ariaLabel={t('topbar.languageAria')} />
        <button
          className="theme-btn"
          onClick={onToggleTheme}
          aria-label={t('topbar.toggleThemeAria')}
          title={t('topbar.toggleThemeTitle')}
        >
          {isDark ? (
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <circle cx="12" cy="12" r="4" />
              <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M20 14.5A8.5 8.5 0 019.5 4a8.5 8.5 0 1010.5 10.5z" />
            </svg>
          )}
        </button>
        {account && (
          <span className="topbar-user" title={account.login}>{account.full_name || account.login}</span>
        )}
        {account && onChangePassword && (
          <button type="button" className="logout-btn" onClick={onChangePassword}>{t('topbar.changePassword')}</button>
        )}
        {onLogout && (
          <button type="button" className="logout-btn" onClick={onLogout}>{t('topbar.logout')}</button>
        )}
      </div>
    </header>
  );
}
