import { useState } from 'react';
import { diffPayload, vehicleStatusLabel } from '../utils.js';

const EMPTY = {
  plate_number: '', model: '', body_length_cm: '', body_width_cm: '', body_height_cm: '',
  max_weight_kg: '', fuel_tank_liters: '', fuel_consumption_l_100km: '',
  onboard_weight_kg: '0', onboard_volume_m3: '0', current_lat: '', current_lon: '',
};

// Машина из API (VehicleOut) → значения полей формы. Координаты в
// VehicleOut не приходят (позиция обновляется отдельным PATCH
// /vehicles/{id}/location), поэтому в режиме редактирования этих
// полей нет.
function vehicleToForm(v) {
  return {
    plate_number: v.plate_number ?? '', model: v.model ?? '',
    body_length_cm: String(v.body_length_cm ?? ''), body_width_cm: String(v.body_width_cm ?? ''),
    body_height_cm: String(v.body_height_cm ?? ''), max_weight_kg: String(v.max_weight_kg ?? ''),
    fuel_tank_liters: String(v.fuel_tank_liters ?? ''),
    fuel_consumption_l_100km: String(v.fuel_consumption_l_100km ?? ''),
    onboard_weight_kg: String(v.onboard_weight_kg ?? '0'),
    onboard_volume_m3: String(v.onboard_volume_m3 ?? '0'),
    current_lat: '', current_lon: '',
    status: v.status === 'maintenance' ? 'maintenance' : 'available',
  };
}

function formToPayload(form, isEdit) {
  const payload = {
    plate_number: form.plate_number,
    model: form.model || null,
    body_length_cm: parseInt(form.body_length_cm, 10),
    body_width_cm: parseInt(form.body_width_cm, 10),
    body_height_cm: parseInt(form.body_height_cm, 10),
    max_weight_kg: parseFloat(form.max_weight_kg),
    fuel_tank_liters: parseFloat(form.fuel_tank_liters),
    fuel_consumption_l_100km: parseFloat(form.fuel_consumption_l_100km),
    // Груз, уже лежащий в кузове к моменту создания/редактирования машины
    // (например, кузов заполнен наполовину) — backend отклонит (422), если
    // это больше вместимости.
    onboard_weight_kg: form.onboard_weight_kg ? parseFloat(form.onboard_weight_kg) : 0,
    onboard_volume_m3: form.onboard_volume_m3 ? parseFloat(form.onboard_volume_m3) : 0,
  };
  if (isEdit) {
    payload.status = form.status;
  } else {
    payload.current_lat = form.current_lat ? parseFloat(form.current_lat) : null;
    payload.current_lon = form.current_lon ? parseFloat(form.current_lon) : null;
  }
  return payload;
}

/**
 * Форма машины — и создание (POST /vehicles), и редактирование
 * (PATCH /vehicles/{id}, режим `editing`). В режиме редактирования
 * дополнительно можно вывести машину в ремонт / вернуть в работу
 * (`status`); статус «в рейсе» выставляет только система.
 */
export default function VehicleForm({ onCreate, t, editing = null, onUpdate = null, onClose = null }) {
  const isEdit = Boolean(editing);
  const [open, setOpen] = useState(isEdit);
  const [form, setForm] = useState(isEdit ? vehicleToForm(editing) : EMPTY);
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
      const payload = formToPayload(form, isEdit);
      if (isEdit) {
        const changes = diffPayload(formToPayload(vehicleToForm(editing), true), payload);
        if (Object.keys(changes).length > 0) await onUpdate(editing.id, changes);
        onClose?.();
        return;
      }
      await onCreate(payload);
      setMessage({ type: 'success', text: t('newVehicle.success') });
      setForm(EMPTY);
      setOpen(false);
    } catch (err) {
      setMessage({ type: 'error', text: err.status === 409 ? t('common.conflict') : (err.message || t('newVehicle.error')) });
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
          {t('newVehicle.toggle')}
        </button>
      )}
      {open && (
        <form className="new-entity-form" onSubmit={handleSubmit}>
          {isEdit && <div className="new-entity-title">{t('common.editing')}</div>}
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newVehicle.plate')}
              <input required value={form.plate_number} onChange={(e) => update('plate_number', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newVehicle.model')}
              <input value={form.model} onChange={(e) => update('model', e.target.value)} />
            </label>
          </div>
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newVehicle.bodyLength')}
              <input type="number" min="1" required value={form.body_length_cm} onChange={(e) => update('body_length_cm', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newVehicle.bodyWidth')}
              <input type="number" min="1" required value={form.body_width_cm} onChange={(e) => update('body_width_cm', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newVehicle.bodyHeight')}
              <input type="number" min="1" required value={form.body_height_cm} onChange={(e) => update('body_height_cm', e.target.value)} />
            </label>
          </div>
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newVehicle.maxWeight')}
              <input type="number" step="any" min="0" required value={form.max_weight_kg} onChange={(e) => update('max_weight_kg', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newVehicle.fuelTank')}
              <input type="number" step="any" min="0" required value={form.fuel_tank_liters} onChange={(e) => update('fuel_tank_liters', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newVehicle.fuelConsumption')}
              <input type="number" step="any" min="0" required value={form.fuel_consumption_l_100km} onChange={(e) => update('fuel_consumption_l_100km', e.target.value)} />
            </label>
          </div>
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newVehicle.onboardWeight')}
              <input type="number" step="any" min="0" value={form.onboard_weight_kg} onChange={(e) => update('onboard_weight_kg', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newVehicle.onboardVolume')}
              <input type="number" step="any" min="0" value={form.onboard_volume_m3} onChange={(e) => update('onboard_volume_m3', e.target.value)} />
            </label>
            <span className="new-entity-note">{t('newVehicle.onboardHint')}</span>
          </div>
          {isEdit ? (
            <div className="new-entity-row">
              <label className="new-entity-field">
                {t('newVehicle.status')}
                <select value={form.status} onChange={(e) => update('status', e.target.value)}>
                  <option value="available">{vehicleStatusLabel(t, 'available')}</option>
                  <option value="maintenance">{vehicleStatusLabel(t, 'maintenance')}</option>
                </select>
              </label>
            </div>
          ) : (
          <div className="new-entity-row">
            <label className="new-entity-field">
              {t('newVehicle.currentLat')}
              <input type="number" step="any" value={form.current_lat} onChange={(e) => update('current_lat', e.target.value)} />
            </label>
            <label className="new-entity-field">
              {t('newVehicle.currentLon')}
              <input type="number" step="any" value={form.current_lon} onChange={(e) => update('current_lon', e.target.value)} />
            </label>
          </div>
          )}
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
