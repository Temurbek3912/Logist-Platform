// Тексты ошибок входа, смены пароля и учётных записей на языке диспетчера. Чистые функции (без React и без
// сети), чтобы их можно было проверить для всех трёх языков (scripts/ssr-check.mjs).
//
// Откуда поля ошибки — api.js::request: `network`, `status`, `code`, `reason`, `retryAfter`. Коды — те, что
// отдаёт backend (app/routers/auth.py, app/routers/dispatchers.py). Русский `message` сервера НЕ показывается:
// на узбекском и английском интерфейсе он выглядел бы чужим.

const REASON_KEYS = {
  too_short: 'account.err.pw.tooShort',
  too_long: 'account.err.pw.tooLong',
  placeholder: 'account.err.pw.placeholder',
  same_as_login: 'account.err.pw.sameAsLogin',
  unchanged: 'account.err.pw.unchanged',
};

// Минуты округляем ВВЕРХ: «через 0 минут» человека бы запутало, а меньше сказанного сервером называть нельзя.
export function waitMinutes(seconds) {
  return Math.max(1, Math.ceil((Number(seconds) || 60) / 60));
}

export function accountErrorText(t, err) {
  if (!err) return t('account.err.generic');
  if (err.network) return t('account.err.network');
  if (err.status === 429) return t('account.err.tooMany', { n: waitMinutes(err.retryAfter) });
  switch (err.code) {
    case 'login_taken': return t('account.err.loginTaken');
    case 'invalid_login': return t('account.err.invalidLogin');
    case 'invalid_name': return t('account.err.invalidName');
    case 'weak_password': return t(REASON_KEYS[err.reason] || 'account.err.pw.weak');
    case 'wrong_current_password': return t('account.err.wrongCurrent');
    case 'cannot_modify_self': return t('account.err.self');
    case 'last_admin': return t('account.err.lastAdmin');
    case 'not_found': return t('account.err.notFound');
    case 'forbidden_admin': return t('account.err.forbidden');
    default: return t('account.err.generic');
  }
}

// Подпись действия в журнале; неизвестное действие показываем как есть, а не пустым.
const ACTION_KEYS = {
  login: 'audit.action.login',
  password_changed: 'audit.action.passwordChanged',
  password_reset: 'audit.action.passwordReset',
  account_created: 'audit.action.accountCreated',
  account_updated: 'audit.action.accountUpdated',
  driver_code_issued: 'audit.action.driverCodeIssued',
  driver_code_revoked: 'audit.action.driverCodeRevoked',
  driver_deleted: 'audit.action.driverDeleted',
};
export const AUDIT_ACTIONS = Object.keys(ACTION_KEYS);

export function auditActionText(t, action) {
  return ACTION_KEYS[action] ? t(ACTION_KEYS[action]) : String(action ?? '');
}

// Что именно изменили у записи (для строки журнала): «отключена», «роль: администратор», «имя изменено».
export function auditDetailText(t, entry) {
  const d = (entry && entry.detail) || {};
  const parts = [];
  if (entry.target_type === 'user' && d.login) parts.push(d.login);
  if (entry.action === 'account_created') parts.push(d.is_admin ? t('audit.role.admin') : t('audit.role.dispatcher'));
  if (entry.action === 'account_updated') {
    if (d.is_active === false) parts.push(t('audit.detail.disabled'));
    if (d.is_active === true) parts.push(t('audit.detail.enabled'));
    if (d.is_admin === true) parts.push(t('audit.detail.nowAdmin'));
    if (d.is_admin === false) parts.push(t('audit.detail.nowDispatcher'));
    if (d.full_name) parts.push(t('audit.detail.renamed'));
  }
  return parts.join(' · ');
}

// Что сказать человеку, которого сервер вернул на вход (ответ 401): запись отключена, пароль сменили (сессию
// завершили), либо просто истёк срок / токен недействителен.
export function noticeForUnauthorized(error) {
  if (error && error.code === 'account_disabled') return 'disabled';
  if (error && error.code === 'session_revoked') return 'revoked';
  return 'expired';
}
