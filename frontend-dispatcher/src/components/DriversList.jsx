import { useState } from 'react';
import RowActions from './RowActions.jsx';
import DriverForm from './DriverForm.jsx';
import DriverAccessCode from './DriverAccessCode.jsx';

/**
 * Список водителей с редактированием и удалением. Раньше водители были
 * видны только как пункты выпадающего списка при назначении на машину —
 * то есть отредактировать или удалить водителя было негде. Свёрнут по
 * умолчанию, чтобы не удлинять панель флота.
 */
export default function DriversList({ drivers, onUpdate, onDelete, onIssueCode, onRevokeCode, driverAppUrl, t, nCount }) {
  const [open, setOpen] = useState(false);
  const [editingId, setEditingId] = useState(null);

  // В демо-режиме (нет backend) редактировать нечего — список не нужен.
  if (!onUpdate || !onDelete) return null;

  return (
    <div className="drivers-list">
      <button
        type="button"
        className="drivers-toggle"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        {t('drivers.title')} · {nCount('driver', drivers.length)}
        <span className="drivers-caret" aria-hidden="true">{open ? '▾' : '▸'}</span>
      </button>

      {open && drivers.length === 0 && <div className="drivers-empty">{t('drivers.empty')}</div>}

      {open && drivers.map((d) => (
        editingId === d.id ? (
          <div key={d.id} className="drivers-row editing">
            <DriverForm
              t={t}
              editing={d}
              onUpdate={onUpdate}
              onClose={() => setEditingId(null)}
            />
          </div>
        ) : (
          <div key={d.id} className="drivers-row">
            <div className="drivers-main">
              <div className="drivers-name">{d.full_name}</div>
              <div className="drivers-meta">
                {d.license_number}
                {d.license_expiry ? ` · ${t('drivers.until')} ${d.license_expiry}` : ''}
              </div>
              {onIssueCode && onRevokeCode && (
                <DriverAccessCode
                  driver={d}
                  appUrl={driverAppUrl}
                  onIssue={onIssueCode}
                  onRevoke={onRevokeCode}
                  t={t}
                />
              )}
            </div>
            <RowActions
              t={t}
              label={d.full_name}
              onEdit={() => setEditingId(d.id)}
              onDelete={() => onDelete(d.id)}
            />
          </div>
        )
      ))}
    </div>
  );
}
