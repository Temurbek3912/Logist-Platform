import { useLanguage } from '../i18n/LanguageContext.jsx';

export default function StatsStrip({ stats }) {
  const { t } = useLanguage();
  return (
    <section className="stats">
      <div className="stat">
        <div className="num">{stats.activeOrders}</div>
        <div className="lbl">{t('stats.activeOrders')}</div>
      </div>
      <div className="stat">
        <div className="num">{stats.vehiclesOnRoute}<small>/{stats.vehiclesTotal}</small></div>
        <div className="lbl">{t('stats.vehiclesOnRoute')}</div>
      </div>
      <div className="stat">
        <div className="num">{stats.plannedOrders}</div>
        <div className="lbl">{t('stats.plannedOrders')}</div>
      </div>
      <div className={`stat${stats.warnings > 0 ? ' warn' : ''}`}>
        <div className="num">{stats.warnings}</div>
        <div className="lbl">{t('stats.openWarnings')}</div>
      </div>
      <div className="stat">
        <div className="num">{stats.fuelStopsToday}</div>
        <div className="lbl">{t('stats.fuelStopsToday')}</div>
      </div>
    </section>
  );
}
