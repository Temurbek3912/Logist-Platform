import { useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import { defaultWindows, localInputToIso } from '../utils.js';
import { submitErrorText } from '../errors.js';

const EMPTY = {
  client_name: '', client_phone: '', pickup_address_text: '', delivery_address_text: '',
  weight_kg: '', length_cm: '', width_cm: '', height_cm: '', volume_m3: '',
  cargo_value: '', is_fragile: false, is_stackable: true,
  ...defaultWindows(),
};

// Объём из размеров в см → м³. Считается автоматически при вводе
// длины/ширины/высоты (см. handleDim ниже), но поле volume_m3 остаётся
// редактируемым — груз не всегда идеальный параллелепипед.
export function computeVolume(l, w, h) {
  const [L, W, H] = [l, w, h].map((v) => parseFloat(v));
  if (!L || !W || !H) return '';
  return String(Math.round((L * W * H) / 1_000_000 * 1000) / 1000); // 3 знака
}

/**
 * Публичная форма заявки — POST /orders (backend-stack/backend/app/routers/orders.py),
 * тот же эндпоинт, что использует и диспетчер при ручном создании заказа.
 * Полей и их обязательности здесь ровно столько же, сколько требует
 * OrderCreate — форма не может быть проще самого backend-контракта.
 *
 * `onSubmit` (App.jsx → api.createOrder) — пропом, не прямым импортом
 * api.js, по той же причине, что и в TrackOrder.jsx (см. комментарий там).
 */
export default function SubmitOrder({ onSubmit, onSubmitted }) {
  const { t } = useLanguage();
  const [form, setForm] = useState(EMPTY);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);

  function update(key, value) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  function updateDim(key, value) {
    setForm((f) => {
      const next = { ...f, [key]: value };
      const autoVolume = computeVolume(next.length_cm, next.width_cm, next.height_cm);
      return autoVolume ? { ...next, volume_m3: autoVolume } : next;
    });
  }

  async function handleSubmit(e) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const payload = {
        client_name: form.client_name || null,
        client_phone: form.client_phone || null,
        pickup_address_text: form.pickup_address_text,
        delivery_address_text: form.delivery_address_text,
        weight_kg: parseFloat(form.weight_kg),
        volume_m3: parseFloat(form.volume_m3),
        length_cm: parseInt(form.length_cm, 10),
        width_cm: parseInt(form.width_cm, 10),
        height_cm: parseInt(form.height_cm, 10),
        cargo_value: form.cargo_value ? parseFloat(form.cargo_value) : null,
        is_fragile: form.is_fragile,
        is_stackable: form.is_stackable,
        pickup_window_start: localInputToIso(form.pickup_window_start),
        pickup_window_end: localInputToIso(form.pickup_window_end),
        delivery_window_start: localInputToIso(form.delivery_window_start),
        delivery_window_end: localInputToIso(form.delivery_window_end),
      };
      const order = await onSubmit(payload);
      setResult(order);
    } catch (err) {
      setError(submitErrorText(t, err));
    } finally {
      setSubmitting(false);
    }
  }

  if (result) {
    return (
      <div className="submit-success">
        <h2>{t('submit.successTitle')}</h2>
        <p>{t('submit.successHint')}</p>
        <div className="tracking-code">
          <span className="tracking-code-label">{t('submit.trackingCodeLabel')}</span>
          <code>{result.id}</code>
        </div>
        <div className="submit-success-actions">
          <button type="button" className="btn-primary" onClick={() => onSubmitted(result.id)}>
            {t('submit.trackThisButton')}
          </button>
          <button type="button" className="btn-secondary" onClick={() => { setResult(null); setForm(EMPTY); }}>
            {t('submit.newButton')}
          </button>
        </div>
      </div>
    );
  }

  return (
    <form className="submit-form" onSubmit={handleSubmit}>
      <h2>{t('submit.title')}</h2>

      <div className="form-row">
        <label className="field">{t('submit.clientName')}
          <input value={form.client_name} onChange={(e) => update('client_name', e.target.value)} />
        </label>
        <label className="field">{t('submit.clientPhone')}
          <input type="tel" value={form.client_phone} onChange={(e) => update('client_phone', e.target.value)} />
        </label>
      </div>

      <label className="field">{t('submit.pickupAddress')}
        <input required value={form.pickup_address_text} onChange={(e) => update('pickup_address_text', e.target.value)} />
      </label>
      <label className="field">{t('submit.deliveryAddress')}
        <input required value={form.delivery_address_text} onChange={(e) => update('delivery_address_text', e.target.value)} />
      </label>

      <div className="form-row">
        <label className="field">{t('submit.length')}
          <input type="number" min="1" required value={form.length_cm} onChange={(e) => updateDim('length_cm', e.target.value)} />
        </label>
        <label className="field">{t('submit.width')}
          <input type="number" min="1" required value={form.width_cm} onChange={(e) => updateDim('width_cm', e.target.value)} />
        </label>
        <label className="field">{t('submit.height')}
          <input type="number" min="1" required value={form.height_cm} onChange={(e) => updateDim('height_cm', e.target.value)} />
        </label>
      </div>
      <div className="form-row">
        <label className="field">{t('submit.weight')}
          <input type="number" step="any" min="0.1" required value={form.weight_kg} onChange={(e) => update('weight_kg', e.target.value)} />
        </label>
        <label className="field">
          {t('submit.volume')}
          <input type="number" step="any" min="0.001" required value={form.volume_m3} onChange={(e) => update('volume_m3', e.target.value)} />
          <span className="field-hint">{t('submit.volumeHint')}</span>
        </label>
      </div>

      <label className="field">{t('submit.cargoValue')}
        <input type="number" step="any" min="0" value={form.cargo_value} onChange={(e) => update('cargo_value', e.target.value)} />
      </label>

      <div className="form-row checkboxes">
        <label className="checkbox-field">
          <input type="checkbox" checked={form.is_fragile} onChange={(e) => update('is_fragile', e.target.checked)} />
          {t('submit.fragile')}
        </label>
        <label className="checkbox-field">
          <input type="checkbox" checked={form.is_stackable} onChange={(e) => update('is_stackable', e.target.checked)} />
          {t('submit.stackable')}
        </label>
      </div>

      <div className="form-row">
        <label className="field">{t('submit.pickupWindowStart')}
          <input type="datetime-local" required value={form.pickup_window_start} onChange={(e) => update('pickup_window_start', e.target.value)} />
        </label>
        <label className="field">{t('submit.pickupWindowEnd')}
          <input type="datetime-local" required value={form.pickup_window_end} onChange={(e) => update('pickup_window_end', e.target.value)} />
        </label>
      </div>
      <div className="form-row">
        <label className="field">{t('submit.deliveryWindowStart')}
          <input type="datetime-local" required value={form.delivery_window_start} onChange={(e) => update('delivery_window_start', e.target.value)} />
        </label>
        <label className="field">{t('submit.deliveryWindowEnd')}
          <input type="datetime-local" required value={form.delivery_window_end} onChange={(e) => update('delivery_window_end', e.target.value)} />
        </label>
      </div>

      {error && <p className="message error">{error}</p>}
      <button type="submit" className="btn-primary" disabled={submitting}>
        {submitting ? t('submit.sending') : t('submit.button')}
      </button>
    </form>
  );
}
