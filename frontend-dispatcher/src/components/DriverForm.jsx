import { useState } from 'react';
import { diffPayload } from '../utils.js';

const EMPTY = { full_name: '', phone: '', license_number: '', license_expiry: '' };

function driverToForm(d) {
  return {
    full_name: d.full_name ?? '', phone: d.phone ?? '',
    license_number: d.license_number ?? '', license_expiry: d.license_expiry ?? '',
  };
}

function formToPayload(form) {
  return {
    full_name: form.full_name,
    phone: form.phone || null,
    license_number: form.license_number,
    license_expiry: form.license_expiry || null,
  };
}

/**
 * Форма водителя — и создание (POST /drivers), и редактирование
 * (PATCH /drivers/{id}, режим `editing`). Поля 1:1 повторяют DriverCreate
 * / DriverUpdate (app/schemas.py); license_expiry — YYYY-MM-DD, ровно то,
 * что отдаёт и принимает <input type="date">.
 */
export default function DriverForm({ onCreate, t, editing = null, onUpdate = null, onClose = null }) {
  const isEdit = Boolean(editing);
  const [open, setOpen] = useState(isEdit);
  const [form, setForm] = useState(isEdit ? driverToForm(editing) : EMPTY);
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
        const changes = diffPayload(formToPayload(driverToForm(editing)), payload);
        if (Object.keys(changes).length > 0) await onUpdate(editing.id, changes);
        onClose?.();
        return;
      }
      await onCreate(payload);
      setMessage({ type: 'success', text: t('newDriver.success') });
      setForm(EMPTY);
      setOpen(false);
    } catch (err) {
      setMessage({ type: 'error', text: err.status === 409 ? t('common.conflict') : (err.message || t('newDriver.error')) });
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
          {t('newDriver.toggle')}
        </button>
      )}
      {open && (
        <form className="new-entity-form" onSubmit={handleSubmit}>
          {isEdit && <div className="new-entity-title">{t('common.editing')}</div>}
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newDriver.fullName')}
              <input required value={form.full_name} onChange={(e) => update('full_name', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newDriver.phone')}
              <input value={form.phone} onChange={(e) => update('phone', e.target.value)} />
            </label>
          </div>
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newDriver.licenseNumber')}
              <input required value={form.license_number} onChange={(e) => update('license_number', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newDriver.licenseExpiry')}
              <input type="date" value={form.license_expiry} onChange={(e) => update('license_expiry', e.target.value)} />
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
