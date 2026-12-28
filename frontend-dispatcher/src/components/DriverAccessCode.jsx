import { useState } from 'react';

// navigator.clipboard есть только в безопасном контексте (https или localhost). Если диспетчерскую
// открыли по обычному http в локальной сети, он undefined, и кнопка «Скопировать» молча не
// работала бы. Запасной путь — устаревший, но работающий везде execCommand('copy').
async function copyToClipboard(value) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch (e) {
    /* падаем в запасной путь */
  }
  try {
    const area = document.createElement('textarea');
    area.value = value;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(area);
    return ok;
  } catch (e) {
    return false;
  }
}

function formatIssued(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}`;
}

/**
 * Код доступа водителя (для входа в приложение водителя): выдать, перевыдать, отозвать.
 *
 * Код показывается ОДИН раз — на сервере хранится только его хеш, поэтому потерянный код не
 * «посмотреть», а только выдать заново. Поэтому: (1) рядом с кодом — прямая ссылка для
 * водителя и кнопки копирования; (2) выдача нового кода поверх существующего требует
 * подтверждения, ведь старый код перестанет работать для входа; (3) честная подсказка,
 * что УЖЕ выданные входы это не прерывает (токены живут до конца срока).
 * Ссылка строится из VITE_DRIVER_APP_URL; если адрес приложения водителя не задан, показывается
 * только код.
 */
export default function DriverAccessCode({ driver, appUrl, onIssue, onRevoke, t }) {
  const [step, setStep] = useState('idle'); // idle | confirmIssue | confirmRevoke
  const [busy, setBusy] = useState(false);
  const [issued, setIssued] = useState(null); // { code } — только что выданный, показывается один раз
  const [copied, setCopied] = useState(null);
  const [error, setError] = useState(false);

  const hasCode = Boolean(driver.access_code_issued_at);

  async function run(fn, after) {
    setBusy(true);
    setError(false);
    try {
      await fn();
      after();
    } catch (e) {
      setError(true);
    } finally {
      setBusy(false);
    }
  }

  const issue = () => run(async () => setIssued(await onIssue(driver.id)), () => setStep('idle'));
  const revoke = () => run(() => onRevoke(driver.id), () => { setStep('idle'); setIssued(null); });

  async function copy(kind, value) {
    if (await copyToClipboard(value)) {
      setCopied(kind);
      setTimeout(() => setCopied((c) => (c === kind ? null : c)), 2000);
    }
    // Не вышло ни так, ни так — «Скопировано» НЕ показываем (это была бы неправда); код при этом
    // виден на экране и выделяется одним щелчком (user-select: all), его можно взять вручную.
  }

  const link = issued && appUrl ? `${appUrl.replace(/\/$/, '')}/?code=${encodeURIComponent(issued.code)}` : null;

  return (
    <div className="access-code">
      <div className="access-code-line">
        <span className="access-code-state">
          {hasCode ? t('drivers.codeIssued', { date: formatIssued(driver.access_code_issued_at) }) : t('drivers.codeNone')}
        </span>
        {step === 'idle' && (
          <span className="access-code-actions">
            <button type="button" className="row-action-btn" disabled={busy}
              onClick={() => (hasCode ? setStep('confirmIssue') : issue())}>
              {hasCode ? t('drivers.codeReissue') : t('drivers.codeIssue')}
            </button>
            {hasCode && (
              <button type="button" className="row-action-btn" disabled={busy} onClick={() => setStep('confirmRevoke')}>
                {t('drivers.codeRevoke')}
              </button>
            )}
          </span>
        )}
      </div>

      {step === 'confirmIssue' && (
        <div className="access-code-confirm" role="alertdialog">
          <span>{t('drivers.codeReissueConfirm')}</span>
          <button type="button" className="row-action-btn" disabled={busy} onClick={issue}>{t('drivers.codeReissue')}</button>
          <button type="button" className="row-action-btn" disabled={busy} onClick={() => setStep('idle')}>{t('common.cancel')}</button>
        </div>
      )}
      {step === 'confirmRevoke' && (
        <div className="access-code-confirm" role="alertdialog">
          <span>{t('drivers.codeRevokeConfirm')}</span>
          <button type="button" className="row-action-btn" disabled={busy} onClick={revoke}>{t('drivers.codeRevoke')}</button>
          <button type="button" className="row-action-btn" disabled={busy} onClick={() => setStep('idle')}>{t('common.cancel')}</button>
        </div>
      )}

      {issued && (
        <div className="access-code-result" role="status">
          <div className="access-code-value" data-testid="access-code-value">{issued.code}</div>
          <div className="access-code-hint">{t('drivers.codeShownOnce')}</div>
          <div className="access-code-actions">
            <button type="button" className="row-action-btn" onClick={() => copy('code', issued.code)}>
              {copied === 'code' ? t('drivers.codeCopied') : t('drivers.codeCopy')}
            </button>
            {link && (
              <button type="button" className="row-action-btn" onClick={() => copy('link', link)}>
                {copied === 'link' ? t('drivers.codeCopied') : t('drivers.codeCopyLink')}
              </button>
            )}
            <button type="button" className="row-action-btn" onClick={() => setIssued(null)}>{t('common.close')}</button>
          </div>
          <div className="access-code-hint">{t('drivers.codeSessionsNote')}</div>
        </div>
      )}
      {error && <div className="row-action-error" role="alert">{t('drivers.codeError')}</div>}
    </div>
  );
}
