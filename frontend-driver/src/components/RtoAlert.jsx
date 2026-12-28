import { useLanguage } from '../i18n/LanguageContext.jsx';

/**
 * Предупреждение о лимитах вождения — САМЫЙ ВЕРХ экрана, над всем остальным.
 * Это единственное, что относится к безопасности, и прятать его внутри
 * карточки счётчика (куда водитель смотрит, только если уже тревожится)
 * нельзя. Показывается, только пока водитель за рулём или лимит исчерпан:
 * на перерыве/отдыхе предупреждать уже не о чем.
 */
export default function RtoAlert({ rto }) {
  const { t } = useLanguage();
  if (!rto) return null;
  const messages = [];
  if (rto.dailyExceeded) messages.push(t('rto.dailyExceeded'));
  else if (rto.needsBreak) messages.push(t('rto.needBreak'));
  if (messages.length === 0) return null;
  return (
    <div className="message error rto-alert" role="alert">
      <strong>{messages[0]}</strong>
    </div>
  );
}
