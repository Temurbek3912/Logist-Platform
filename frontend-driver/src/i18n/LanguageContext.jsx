import { createContext, useContext, useMemo, useState } from 'react';
import { LANGS, LOCALE_TAG, PLURALS, STRINGS } from './translations.js';

const STORAGE_KEY = 'logist-driver-lang';

/**
 * Первый заход без сохранённого выбора — пробуем угадать по языку
 * браузера (то же самое разумное умолчание, что и определение
 * светлой/тёмной темы по prefers-color-scheme в App.jsx::useTheme).
 * После первого явного выбора пользователя угадывание больше не
 * применяется — используется только сохранённое значение (см.
 * setLang ниже и требование пользователя "запомнила выбор").
 */
function detectDefaultLang() {
  try {
    const nav = (navigator.language || navigator.userLanguage || '').toLowerCase();
    if (nav.startsWith('uz')) return 'uz';
    if (nav.startsWith('en')) return 'en';
  } catch (e) {
    /* нет navigator (SSR) — используем умолчание ниже */
  }
  return 'ru';
}

function readStoredLang() {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored && LANGS.includes(stored)) return stored;
  } catch (e) {
    /* приватный режим/квота — не критично, просто не запомним выбор */
  }
  return null;
}

function pluralize(lang, n, forms) {
  if (!forms) return '';
  const abs = Math.abs(n);
  if (lang === 'ru') {
    const mod10 = abs % 10;
    const mod100 = abs % 100;
    if (mod100 >= 11 && mod100 <= 14) return forms.many;
    if (mod10 === 1) return forms.one;
    if (mod10 >= 2 && mod10 <= 4) return forms.few;
    return forms.many;
  }
  if (lang === 'uz') {
    // В узбекском существительное после числительного не меняется —
    // это грамматическое правило языка, не пропущенный случай.
    return forms.other;
  }
  // Английский и всё остальное — обычное singular/plural.
  return abs === 1 ? (forms.one || forms.other) : forms.other;
}

function translate(lang, key, params) {
  const dict = STRINGS[lang] || STRINGS.ru;
  let str = dict[key];
  if (str == null) str = STRINGS.ru[key]; // честный откат на русский, а не падение
  if (str == null) return key; // ключа нет нигде — показываем сам ключ, это видно и чинится
  if (params) {
    Object.keys(params).forEach((p) => {
      str = str.split(`{${p}}`).join(params[p]);
    });
  }
  return str;
}

/**
 * Собирает объект контекста для конкретного языка — используется и
 * провайдером (ниже), и запасным вариантом useLanguage() без обёртки, и
 * тестами (scripts/ssr-check.mjs), которым нужно явно проверить конкретный
 * язык без localStorage/navigator (которых в Node просто нет).
 */
export function createLanguageValue(lang, setLang = () => {}) {
  return {
    lang,
    setLang,
    locale: LOCALE_TAG[lang] || LOCALE_TAG.ru,
    t: (key, params) => translate(lang, key, params),
    plural: (nounKey, n) => pluralize(lang, n, PLURALS[nounKey]?.[lang] || PLURALS[nounKey]?.ru),
    // n + переведённое существительное одной строкой — самый частый вызов
    // (см. FleetPanel/RoutePanel: "{n} машины" / "{n} mashina" / "{n} vehicles").
    nCount: (nounKey, n) => `${n} ${pluralize(lang, n, PLURALS[nounKey]?.[lang] || PLURALS[nounKey]?.ru)}`,
  };
}

export const LanguageContext = createContext(null);

export function LanguageProvider({ children }) {
  const [lang, setLangState] = useState(() => readStoredLang() || detectDefaultLang());

  function setLang(next) {
    if (!LANGS.includes(next)) return;
    setLangState(next);
    try {
      localStorage.setItem(STORAGE_KEY, next);
    } catch (e) {
      /* приватный режим/квота — выбор просто не переживёт перезагрузку */
    }
  }

  const value = useMemo(() => createLanguageValue(lang, setLang), [lang]);

  return <LanguageContext.Provider value={value}>{children}</LanguageContext.Provider>;
}

export function useLanguage() {
  const ctx = useContext(LanguageContext);
  if (!ctx) {
    // Честный запасной вариант для компонента, отрисованного без
    // <LanguageProvider> (например, в отдельном юнит-тесте) — не падаем,
    // просто работаем на русском по умолчанию.
    return createLanguageValue('ru');
  }
  return ctx;
}
