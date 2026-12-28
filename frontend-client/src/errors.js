// Текст ошибки отправки заявки на языке клиента. Чистая функция (без React и без сети), чтобы её
// можно было проверить для всех трёх языков (scripts/ssr-check.mjs).
//
// Откуда берутся поля ошибки — api.js::request: `network` (не достучались), `status`, `code`,
// `field`, `reason`, `retryAfter` (секунды). Коды — те, что отдаёт backend:
// backend-stack/backend/app/routers/orders.py::create_order и app/services/order_intake.py.
// Текст `message` от сервера (по-русски) НЕ показывается: на узбекском и английском интерфейсе
// он выглядел бы чужим, поэтому каждому коду есть свой перевод, а неизвестное — общая фраза.

// Поле запроса → подпись этого поля в форме (чтобы в сообщении было то же слово, что на экране).
export const FIELD_LABEL_KEYS = {
  pickup_address_text: 'submit.pickupAddress',
  delivery_address_text: 'submit.deliveryAddress',
  client_name: 'submit.clientName',
  client_phone: 'submit.clientPhone',
  weight_kg: 'submit.weight',
  volume_m3: 'submit.volume',
  length_cm: 'submit.length',
  width_cm: 'submit.width',
  height_cm: 'submit.height',
  cargo_value: 'submit.cargoValue',
};

const WINDOW_REASONS = ['inconsistent', 'out_of_range', 'in_past', 'too_far'];

// «Через сколько повторить»: секунды → «N с» / «N мин» / «N ч», всегда ВВЕРХ (меньше, чем сказано
// сервером, называть нельзя — человек пришёл бы раньше времени и снова получил отказ).
export function formatWait(t, seconds) {
  const s = Math.max(1, Math.ceil(Number(seconds) || 0));
  if (s < 90) return t('time.sec', { n: s });
  const minutes = Math.ceil(s / 60);
  if (minutes < 90) return t('time.min', { n: minutes });
  return t('time.hour', { n: Math.ceil(minutes / 60) });
}

function withWait(t, base, err) {
  const wait = Number(err.retryAfter);
  if (!Number.isFinite(wait) || wait <= 0) return t(base);
  return `${t(base)} ${t('submit.err.retryIn', { wait: formatWait(t, wait) })}`;
}

function invalidOrderText(t, err, label) {
  if (err.field === 'windows' || /_window_(start|end)$/.test(err.field || '')) {
    return WINDOW_REASONS.includes(err.reason)
      ? t(`submit.err.windows.${err.reason}`)
      : t('submit.err.windows.generic');
  }
  switch (err.reason) {
    case 'too_long': return label ? t('submit.err.tooLong', { field: label }) : t('submit.err.invalid');
    case 'too_short': return label ? t('submit.err.tooShort', { field: label }) : t('submit.err.invalid');
    case 'required': return label ? t('submit.err.required', { field: label }) : t('submit.err.invalid');
    case 'bad_phone': return t('submit.err.badPhone');
    case 'too_small':
    case 'too_large':
    case 'not_number':
    case 'not_integer':
      return label ? t('submit.err.outOfRange', { field: label }) : t('submit.err.invalid');
    case 'bad_chars':
    case 'bad_type':
      return label ? t('submit.err.badChars', { field: label }) : t('submit.err.invalid');
    default: return t('submit.err.invalid');
  }
}

export function submitErrorText(t, err) {
  if (!err) return t('submit.error');
  if (err.network) return t('submit.err.network');
  const label = FIELD_LABEL_KEYS[err.field] ? t(FIELD_LABEL_KEYS[err.field]) : null;
  switch (err.code) {
    case 'too_many_requests':
    case 'rate_limited':
      return withWait(t, 'submit.err.rateLimited', err);
    case 'intake_limited':
      return withWait(t, 'submit.err.intakeLimited', err);
    case 'intake_busy':
      return withWait(t, 'submit.err.busy', err);
    case 'geocoder_unavailable':
      return withWait(t, 'submit.err.geocoderDown', err);
    case 'address_not_found':
      return label ? t('submit.err.addressNotFound', { field: label }) : t('submit.err.addressNotFoundAny');
    case 'invalid_order':
      return invalidOrderText(t, err, label);
    case 'validation':
      return t('submit.err.invalid');
    default:
      // 429 без нашего кода — например, ограничитель обратного прокси: смысл тот же.
      if (err.status === 429) return withWait(t, 'submit.err.rateLimited', err);
      return t('submit.error');
  }
}
