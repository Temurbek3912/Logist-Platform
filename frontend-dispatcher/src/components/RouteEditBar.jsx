/**
 * Полоса «редактирование состава маршрута» — появляется вместо кнопки
 * «Отменить маршрут» на вкладке маршрута, когда диспетчер нажал «Изменить
 * состав» (см. App.jsx::handleEditRoute). «Пересчитать» отправляет один
 * запрос POST /routes/plan с replace_route_id (App.jsx::handleRebuildRoute):
 * backend строит новый маршрут и удаляет старый в одной транзакции, поэтому
 * при отказе прежний маршрут остаётся как был, а эта полоса остаётся на
 * экране с причиной в `rebuildError`.
 *
 * Список заказов на пересчёт — это просто текущий выбор в OrdersPanel
 * (`selectedOrderCount`): войдя в редактирование, App.jsx предвыбирает
 * заказы, уже бывшие в этом маршруте, а дальше диспетчер отмечает и
 * снимает заказы как обычно.
 */
export default function RouteEditBar({
  plate, selectedOrderCount, rebuilding, rebuildError, onRebuild, onExit, t,
}) {
  return (
    <div className="route-edit-bar">
      <div className="route-edit-bar-head">
        <b>{t('route.editBarTitle', { plate })}</b>
        <span>{t('route.editBarHint')}</span>
      </div>
      <div className="route-edit-bar-actions">
        <span className="route-edit-bar-count">{t('common.selectedCount', { n: selectedOrderCount })}</span>
        <button
          type="button"
          className={`btn-primary small${rebuilding ? ' loading' : ''}`}
          onClick={onRebuild}
          disabled={rebuilding || selectedOrderCount === 0}
        >
          <span className="spinner" />
          <span>{rebuilding ? t('route.rebuilding') : t('route.rebuildButton')}</span>
        </button>
        <button type="button" className="row-action-btn" onClick={onExit} disabled={rebuilding}>
          {t('common.cancel')}
        </button>
      </div>
      {rebuildError && <div className="row-action-error" role="alert">{rebuildError}</div>}
    </div>
  );
}
