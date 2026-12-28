import { useLanguage } from '../i18n/LanguageContext.jsx';

/**
 * «Выйти» при неотправленных действиях. Выход очищает очередь — отметки пропадут насовсем, а диспетчер
 * так и не узнает, что водитель их сделал. Поэтому не просто выходим, а спрашиваем, и по умолчанию
 * (крупная кнопка) — «Остаться».
 */
export default function SignOutConfirm({ pending, onStay, onLeave }) {
  const { t } = useLanguage();
  return (
    <div className="card confirm" role="alertdialog" aria-label={t('sync.signOut.title')}>
      <h2 className="card-title">{t('sync.signOut.title')}</h2>
      <p className="muted">{t('sync.signOut.text', { n: pending })}</p>
      <div className="confirm-actions">
        <button type="button" className="btn-primary" onClick={onStay}>{t('sync.signOut.stay')}</button>
        <button type="button" className="btn-secondary" onClick={onLeave}>{t('sync.signOut.leave')}</button>
      </div>
    </div>
  );
}
