import { useState } from 'react';
import { diffPayload, isoToLocalInput, localInputToIso } from '../utils.js';

const EMPTY = {
  client_name: '', client_phone: '', pickup_address_text: '', delivery_address_text: '',
  weight_kg: '', volume_m3: '', length_cm: '', width_cm: '', height_cm: '', cargo_value: '',
  is_fragile: false, is_stackable: true,
  pickup_window_start: '', pickup_window_end: '', delivery_window_start: '', delivery_window_end: '',
};

// Заказ из API (OrderOut) → значения полей формы.
function orderToForm(o) {
  return {
    client_name: o.client_name ?? '', client_phone: o.client_phone ?? '',
    pickup_address_text: o.pickup_address ?? '', delivery_address_text: o.delivery_address ?? '',
    weight_kg: String(o.weight_kg ?? ''), volume_m3: String(o.volume_m3 ?? ''),
    length_cm: String(o.length_cm ?? ''), width_cm: String(o.width_cm ?? ''), height_cm: String(o.height_cm ?? ''),
    cargo_value: o.cargo_value != null ? String(o.cargo_value) : '',
    is_fragile: Boolean(o.is_fragile), is_stackable: o.is_stackable ?? true,
    pickup_window_start: isoToLocalInput(o.pickup_window_start),
    pickup_window_end: isoToLocalInput(o.pickup_window_end),
    delivery_window_start: isoToLocalInput(o.delivery_window_start),
    delivery_window_end: isoToLocalInput(o.delivery_window_end),
  };
}

// Значения полей формы → тело запроса (OrderCreate / OrderUpdate).
// Время отправляем в UTC-ISO — см. комментарий в utils.js::localInputToIso.
function formToPayload(form) {
  return {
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
}

/**
 * Форма заказа — и создание (POST /orders), и редактирование
 * (PATCH /orders/{id}, режим `editing`). Поля 1:1 повторяют OrderCreate /
 * OrderUpdate (app/schemas.py). Геокодирование адресов (текст →
 * координаты) делает backend при сохранении; при редактировании уходят
 * только реально изменённые поля, так что неизменённый адрес заново не
 * геокодируется.
 */
export default function OrderForm({ onCreate, t, editing = null, onUpdate = null, onClose = null }) {
  const isEdit = Boolean(editing);
  const [open, setOpen] = useState(isEdit);
  const [form, setForm] = useState(isEdit ? orderToForm(editing) : EMPTY);
  const [submitting, setSubmitting] = useState(false);
  const [message, setMessage] = useState(null);

  if (!onCreate && !isEdit) {
    return (
      <div className="new-entity">
        <span className="new-entity-note">{t('common.demoUnavailable')}</span>
      </div>
    );
  }

  function update(field, value) {
    setForm((prev) => ({ ...prev, [field]: value }));
  }

  async function handleSubmit(e) {
    e.preventDefault();
    setSubmitting(true);
    setMessage(null);
    try {
      const payload = formToPayload(form);
      if (isEdit) {
        const changes = diffPayload(formToPayload(orderToForm(editing)), payload);
        if (Object.keys(changes).length > 0) await onUpdate(editing.id, changes);
        onClose?.();
        return;
      }
      await onCreate(payload);
      setMessage({ type: 'success', text: t('newOrder.success') });
      setForm(EMPTY);
      setOpen(false);
    } catch (err) {
      setMessage({ type: 'error', text: err.status === 409 ? t('common.conflict') : (err.message || t('newOrder.error')) });
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="new-entity">
      {!open && (
        <button type="button" className="new-entity-toggle" onClick={() => { setOpen(true); setMessage(null); }}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M12 5v14M5 12h14" />
          </svg>
          {t('newOrder.toggle')}
        </button>
      )}
      {open && (
        <form className="new-entity-form" onSubmit={handleSubmit}>
          {isEdit && <div className="new-entity-title">{t('common.editing')}</div>}
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newOrder.clientName')}
              <input value={form.client_name} onChange={(e) => update('client_name', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newOrder.clientPhone')}
              <input value={form.client_phone} onChange={(e) => update('client_phone', e.target.value)} />
            </label>
          </div>
          <label className="new-entity-field">
            {t('newOrder.pickupAddress')}
            <input required value={form.pickup_address_text} onChange={(e) => update('pickup_address_text', e.target.value)} />
          </label>
          <label className="new-entity-field">
            {t('newOrder.deliveryAddress')}
            <input required value={form.delivery_address_text} onChange={(e) => update('delivery_address_text', e.target.value)} />
          </label>
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newOrder.weight')}
              <input type="number" step="any" min="0" required value={form.weight_kg} onChange={(e) => update('weight_kg', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newOrder.volume')}
              <input type="number" step="any" min="0" required value={form.volume_m3} onChange={(e) => update('volume_m3', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newOrder.cargoValue')}
              <input type="number" step="any" min="0" value={form.cargo_value} onChange={(e) => update('cargo_value', e.target.value)} />
            </label>
          </div>
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newOrder.length')}
              <input type="number" min="1" required value={form.length_cm} onChange={(e) => update('length_cm', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newOrder.width')}
              <input type="number" min="1" required value={form.width_cm} onChange={(e) => update('width_cm', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newOrder.height')}
              <input type="number" min="1" required value={form.height_cm} onChange={(e) => update('height_cm', e.target.value)} />
            </label>
          </div>
          <div className="new-entity-row">
            <label className="new-entity-checkbox">
              <input type="checkbox" checked={form.is_fragile} onChange={(e) => update('is_fragile', e.target.checked)} />
              {t('newOrder.fragile')}
            </label>
            <label className="new-entity-checkbox">
              <input type="checkbox" checked={form.is_stackable} onChange={(e) => update('is_stackable', e.target.checked)} />
              {t('newOrder.stackable')}
            </label>
          </div>
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newOrder.pickupWindowStart')}
              <input type="datetime-local" required value={form.pickup_window_start} onChange={(e) => update('pickup_window_start', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newOrder.pickupWindowEnd')}
              <input type="datetime-local" required value={form.pickup_window_end} onChange={(e) => update('pickup_window_end', e.target.value)} />
            </label>
          </div>
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newOrder.deliveryWindowStart')}
              <input type="datetime-local" required value={form.delivery_window_start} onChange={(e) => update('delivery_window_start', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newOrder.deliveryWindowEnd')}
              <input type="datetime-local" required value={form.delivery_window_end} onChange={(e) => update('delivery_window_end', e.target.value)} />
            </label>
          </div>
          <div className="new-entity-actions">
            <button type="submit" className="btn-primary" disabled={submitting}>
              <span className="spinner" />
              <span>{submitting ? t('common.saving') : t('common.save')}</span>
            </button>
            <button type="button" className="retry-link" onClick={() => (isEdit ? onClose?.() : setOpen(false))} disabled={submitting}>
              {t('common.cancel')}
            </button>
          </div>
        </form>
      )}
      {message && <div className={`new-entity-message ${message.type}`}>{message.text}</div>}
    </div>
  );
}
