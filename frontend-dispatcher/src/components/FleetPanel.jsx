import { useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import { vehicleStatusLabel } from '../utils.js';
import VehicleForm from './VehicleForm.jsx';
import DriverForm from './DriverForm.jsx';
import DriversList from './DriversList.jsx';
import RowActions from './RowActions.jsx';

function loadPct(vehicle) {
  // Точный % ЗАГРУЖЕННОГО маршрута (сколько сейчас реально везёт) знает
  // только построенный маршрут (сумма веса его заказов / max_weight_kg) —
  // это здесь не показываем. То, что показываем, — доля ГРУЗОПОДЪЁМНОСТИ,
  // занятая грузом, УЖЕ лежащим в кузове (onboard_weight_kg) ещё до
  // планирования: например, кузов заполнен наполовину. 0, если груза на
  // борту нет или вес машины не задан.
  if (!vehicle.max_weight_kg || !vehicle.onboard_weight_kg) return 0;
  return Math.round((vehicle.onboard_weight_kg / vehicle.max_weight_kg) * 100);
}

function FleetRow({
  vehicle, selected, onToggle, availableDrivers, assignedDriverId, onDriverChange, t,
  actions, committed,
}) {
  // «Занята другим маршрутом» дисквалифицирует машину для НОВОГО выбора
  // ровно как «в ремонте» — backend всё равно откажет (см. plan_routes на
  // backend), но лучше не доводить дело до клика «Построить маршруты».
  const disabled = vehicle.status === 'maintenance' || committed;
  const fuelPct = vehicle.fuel_tank_liters
    ? Math.round((vehicle.current_fuel_liters / vehicle.fuel_tank_liters) * 100)
    : 0;
  const load = loadPct(vehicle);

  const handleKeyDown = (e) => {
    if (disabled) return;
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      onToggle(vehicle.id);
    }
  };

  return (
    <div className={`fleet-row${selected ? ' selected' : ''}${disabled ? ' disabled' : ''}`}>
      <div className="fleet-row-line">
      <div
        className="fleet-row-main"
        role={disabled ? undefined : 'checkbox'}
        aria-checked={disabled ? undefined : selected}
        tabIndex={disabled ? undefined : 0}
        onClick={disabled ? undefined : () => onToggle(vehicle.id)}
        onKeyDown={handleKeyDown}
      >
        {!disabled && (
          <span className="fleet-check">
            <svg viewBox="0 0 10 10" fill="none">
              <path d="M1 5l2.5 2.5L9 2" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </span>
        )}
        <div className="fleet-main-text">
          <div className="fleet-top">
            <span className="fleet-plate">{vehicle.plate_number}</span>
            <span className="fleet-status">{vehicleStatusLabel(t, vehicle.status)}</span>
            {/* 'maintenance'/'on_route' уже сами по себе объясняют недоступность —
                не дублируем это соседним тегом; тег нужен только когда машина ещё
                формально 'available', но уже занята чьим-то планом (route ещё не
                стал 'active', см. committedVehicleIds в App.jsx). */}
            {committed && vehicle.status !== 'maintenance' && vehicle.status !== 'on_route' && (
              <span className="fleet-committed-tag">{t('fleet.alreadyCommitted')}</span>
            )}
          </div>
          <div className="fleet-model">{vehicle.model}</div>
          <div className="gauge">
            <div className="gauge-row">
              <span className="gauge-label">{t('fleet.gaugeFuel')}</span>
              <span className="gauge-track">
                <span className={`gauge-fill${fuelPct < 40 ? ' low' : ''}`} style={{ width: `${fuelPct}%` }} />
              </span>
              <span className="gauge-pct">{fuelPct}%</span>
            </div>
            <div className="gauge-row" title={t('fleet.gaugeLoadHint')}>
              <span className="gauge-label">{t('fleet.gaugeLoad')}</span>
              <span className="gauge-track">
                <span className="gauge-fill" style={{ width: `${load}%` }} />
              </span>
              <span className="gauge-pct">{load}%</span>
            </div>
          </div>
        </div>
      </div>
      {actions}
      </div>

      {selected && availableDrivers && (
        <select
          className="fleet-driver-select"
          value={assignedDriverId || ''}
          onChange={(e) => onDriverChange(vehicle.id, e.target.value)}
          aria-label={t('route.driverAria')}
        >
          <option value="" disabled>{t('route.driverPlaceholder')}</option>
          {availableDrivers.map((d) => <option key={d.id} value={d.id}>{d.full_name}</option>)}
        </select>
      )}
    </div>
  );
}

export default function FleetPanel({
  vehicles, loading, error, onRetry, selectedIds, onToggle, drivers, driverAssignments, onDriverChange,
  onCreateVehicle, onCreateDriver, onUpdateVehicle, onDeleteVehicle, onUpdateDriver, onDeleteDriver,
  onIssueDriverCode, onRevokeDriverCode, driverAppUrl,
  committedVehicleIds, committedDriverIds,
}) {
  const { t, nCount } = useLanguage();
  const [editingVehicleId, setEditingVehicleId] = useState(null);
  return (
    <div className="panel">
      <div className="panel-head">
        <h2>{t('fleet.title')}</h2>
        <span className="count">
          {nCount('vehicle', vehicles.length)}
          {selectedIds.size > 0 ? ` · ${t('common.selectedCount', { n: selectedIds.size })}` : ''}
        </span>
      </div>

      <div className="new-entity-group">
        <VehicleForm onCreate={onCreateVehicle} t={t} />
        <DriverForm onCreate={onCreateDriver} t={t} />
        <DriversList
          drivers={drivers}
          onUpdate={onUpdateDriver}
          onDelete={onDeleteDriver}
          onIssueCode={onIssueDriverCode}
          onRevokeCode={onRevokeDriverCode}
          driverAppUrl={driverAppUrl}
          t={t}
          nCount={nCount}
        />
      </div>

      {loading && <div className="panel-loading">{t('fleet.loading')}</div>}
      {error && (
        <div className="panel-error">
          {t('fleet.loadError')}
          <button className="retry-link" onClick={onRetry}>{t('common.retry')}</button>
        </div>
      )}
      {!loading && !error && vehicles.map((v) => {
        // Один водитель не может быть за рулём двух машин одновременно —
        // убираем из списка тех, кто уже назначен на ДРУГУЮ выбранную
        // машину, оставляя собственное текущее назначение этой машины.
        const takenByOthers = new Set(
          Object.entries(driverAssignments || {})
            .filter(([vid, did]) => vid !== v.id && did)
            .map(([, did]) => did),
        );
        // Плюс водители, уже занятые ДРУГИМ текущим маршрутом (см.
        // App.jsx::committedDriverIds) — то же самое соображение, что и
        // для машин выше, backend откажет с 409 всё равно.
        const availableDrivers = drivers.filter(
          (d) => !takenByOthers.has(d.id) && !committedDriverIds?.has(d.id),
        );
        if (editingVehicleId === v.id) {
          return (
            <div key={v.id} className="fleet-row editing">
              <VehicleForm
                t={t}
                editing={v}
                onUpdate={onUpdateVehicle}
                onClose={() => setEditingVehicleId(null)}
              />
            </div>
          );
        }
        // Машину «в рейсе» менять и удалять нельзя (backend ответит 409).
        const manageable = onUpdateVehicle && onDeleteVehicle && v.status !== 'on_route';
        return (
          <FleetRow
            key={v.id}
            vehicle={v}
            selected={selectedIds.has(v.id)}
            onToggle={onToggle}
            availableDrivers={availableDrivers}
            assignedDriverId={driverAssignments?.[v.id]}
            onDriverChange={onDriverChange}
            t={t}
            committed={committedVehicleIds?.has(v.id) || false}
            actions={manageable ? (
              <RowActions
                t={t}
                label={v.plate_number}
                onEdit={() => setEditingVehicleId(v.id)}
                onDelete={() => onDeleteVehicle(v.id)}
              />
            ) : null}
          />
        );
      })}
    </div>
  );
}
