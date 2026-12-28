import { useState } from 'react';
import { useLanguage } from '../i18n/LanguageContext.jsx';
import { orderStatusLabel, formatWeight } from '../utils.js';
import OrderForm from './OrderForm.jsx';
import RowActions from './RowActions.jsx';
import FailedOrderNote from './FailedOrderNote.jsx';

const STATUS_EDGE_CLASS = {
  new: 'new',
  planned: 'planned',
  in_transit: 'transit',
  delivered: 'done',
  cancelled: 'done',
  failed: 'failed',
};

function OrderRow({ order, selected, onToggle, t, forceSelectable }) {
  const selectable = order.status === 'new' || forceSelectable;
  const edgeStatus = STATUS_EDGE_CLASS[order.status] || 'done';

  const handleKeyDown = (e) => {
    if (!selectable) return;
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      onToggle(order.id);
    }
  };

  return (
    <div
      className={`order-row${selected ? ' selected' : ''}`}
      data-status={edgeStatus}
      role={selectable ? 'checkbox' : undefined}
      aria-checked={selectable ? selected : undefined}
      tabIndex={selectable ? 0 : undefined}
      onClick={selectable ? () => onToggle(order.id) : undefined}
      onKeyDown={handleKeyDown}
    >
      <span className="edge" />
      {selectable && (
        <span className="order-check">
          <svg viewBox="0 0 10 10" fill="none">
            <path d="M1 5l2.5 2.5L9 2" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </span>
      )}
      <span className="order-main">
        <div className="order-route">{order.pickup_address} → {order.delivery_address}</div>
        <div className="order-meta">
          {formatWeight(order.weight_kg, t)} · {order.volume_m3} {t('unit.m3')}
        </div>
      </span>
      <span className="order-status">
        {orderStatusLabel(t, order.status)}
        {forceSelectable && order.status !== 'new' && (
          <span className="order-editing-tag">{t('route.editBarOrderTag')}</span>
        )}
      </span>
    </div>
  );
}

export default function OrdersPanel({
  orders, loading, error, onRetry, selectedIds, onToggle, onCreateOrder, onUpdateOrder, onDeleteOrder,
  editableOrderIds, onRequeueOrder,
}) {
  const { t } = useLanguage();
  const [editingId, setEditingId] = useState(null);
  // Редактировать и удалять можно только новые заказы: заказ, уже вошедший
  // в маршрут, заложен в расписание и упаковку (backend отвечает 409).
  const canManage = Boolean(onUpdateOrder && onDeleteOrder);
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>{t('orders.title')}</h2>
        <span className="count">{t('common.selectedCount', { n: selectedIds.size })}</span>
      </div>

      <OrderForm onCreate={onCreateOrder} t={t} />

      {loading && <div className="panel-loading">{t('orders.loading')}</div>}
      {error && (
        <div className="panel-error">
          {t('orders.loadError')}
          <button className="retry-link" onClick={onRetry}>{t('common.retry')}</button>
        </div>
      )}
      {!loading && !error && orders.map((o) => {
        if (editingId === o.id) {
          return (
            <div key={o.id} className="order-item editing">
              <OrderForm t={t} editing={o} onUpdate={onUpdateOrder} onClose={() => setEditingId(null)} />
            </div>
          );
        }
        const manageable = canManage && o.status === 'new';
        const forceSelectable = editableOrderIds?.has(o.id) || false;
        return (
          <div key={o.id} className={`order-item${o.status === 'failed' ? ' has-note' : ''}`}>
            <OrderRow order={o} selected={selectedIds.has(o.id)} onToggle={onToggle} t={t} forceSelectable={forceSelectable} />
            {manageable && (
              <RowActions
                t={t}
                label={`${o.pickup_address} → ${o.delivery_address}`}
                onEdit={() => setEditingId(o.id)}
                onDelete={() => onDeleteOrder(o.id)}
              />
            )}
            {o.status === 'failed' && (
              <FailedOrderNote order={o} t={t} onRequeue={onRequeueOrder || null} />
            )}
          </div>
        );
      })}

      <div className="panel-foot">
        <span className="hint">{t('orders.hint')}</span>
      </div>
    </section>
  );
}
