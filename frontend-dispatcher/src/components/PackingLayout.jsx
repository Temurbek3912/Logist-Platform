import { useLanguage } from '../i18n/LanguageContext.jsx';
import { formatWeight } from '../utils.js';

// Небольшая приглушённая палитра, а не случайные яркие цвета — чтобы
// раскладка выглядела спроектированной, а не пёстрой (см.
// /mnt/skills/public/frontend-design в среде, где это писалось).
const PALETTE = [
  '#4F86C6', '#E2A33D', '#5FA8A0', '#D17A7A', '#8C7FC7',
  '#6FB177', '#C77DAE', '#B08B57', '#5B9BD5', '#A0A85C',
];

function colorForOrder(orderId) {
  let hash = 0;
  for (let i = 0; i < orderId.length; i += 1) hash = (hash * 31 + orderId.charCodeAt(i)) >>> 0;
  return PALETTE[hash % PALETTE.length];
}

function ItemRect({ x, y, w, h, color, title }) {
  return (
    <rect
      x={x} y={y} width={Math.max(w, 1)} height={Math.max(h, 1)}
      fill={color} fillOpacity={0.55} stroke={color} strokeWidth={1.5} rx={1.5}
      className="packing-item"
    >
      {title && <title>{title}</title>}
    </rect>
  );
}

/**
 * Вид сверху и вид сбоку на уже посчитанную раскладку кузова
 * (route.packing_layout — координаты каждой коробки, см.
 * app/services/packing.py и app/routers/optimization.py::PackedItem).
 *
 * ЧЕСТНО про ограничение: это плоская проекция 3D-раскладки, поэтому
 * два предмета на одной глубине (вид сверху) или на одной высоте
 * (вид сбоку), но с разным положением по третьей оси, могут визуально
 * перекрываться. Раскраска полупрозрачная и у каждого предмета свой
 * цвет именно поэтому — так границы видно даже под перекрытием, а при
 * наведении курсора рамка выделяется (см. styles.css) и всплывает
 * подсказка с адресом доставки. Не выдаём это за чертёж под резку —
 * см. переведённое пояснение под диаграммами (packing.approxNote).
 */
export default function PackingLayout({ vehicle, layout, ordersById, preloadedDepthCm = 0 }) {
  const { t, nCount } = useLanguage();

  const hasPreloaded = preloadedDepthCm > 0;
  if (!vehicle || (!hasPreloaded && (!layout || layout.length === 0))) return null;
  const items = layout || [];

  const L = vehicle.body_length_cm; // глубина кузова (ось z)
  const W = vehicle.body_width_cm; // ширина кузова (ось x)
  const H = vehicle.body_height_cm; // высота кузова (ось y)
  if (!L || !W || !H) return null;

  const VIEW_W = 320;
  const DOOR_LABEL_H = 16;
  const topH = (VIEW_W / W) * L;
  const sideH = (VIEW_W / L) * H;

  const sx = (cm) => (cm / W) * VIEW_W;
  const sz = (cm) => (cm / L) * VIEW_W;
  const sy = (cm) => (cm / H) * sideH;

  function tooltipFor(item) {
    const order = ordersById[item.order_id];
    if (!order) return undefined;
    return `${order.delivery_address} · ${formatWeight(order.weight_kg, t)}`;
  }

  return (
    <div className="packing-layout">
      <div className="panel-head">
        <h2>{t('packing.title')}</h2>
        <span className="count">{nCount('box', items.length)}</span>
      </div>

      <div className="packing-views">
        <div className="packing-view">
          <div className="packing-view-label">{t('packing.topView')}</div>
          <svg viewBox={`0 0 ${VIEW_W} ${topH + DOOR_LABEL_H}`} width="100%" height={topH + DOOR_LABEL_H} role="img">
            <rect x={0} y={0} width={VIEW_W} height={topH} fill="none" stroke="var(--border)" strokeWidth={2} />
            {hasPreloaded && (
              <rect
                x={0} y={0} width={VIEW_W} height={sz(preloadedDepthCm)}
                fill="var(--ink-faint)" opacity="0.35"
              >
                <title>{t('packing.preloadedTitle')}</title>
              </rect>
            )}
            {items.map((item, i) => (
              <ItemRect
                key={i}
                x={sx(item.x_cm)} y={sz(item.z_cm)}
                w={sx(item.width_cm)} h={sz(item.length_cm)}
                color={colorForOrder(item.order_id)}
                title={tooltipFor(item)}
              />
            ))}
            <text x={VIEW_W / 2} y={topH + 11} fontSize="9" textAnchor="middle" fill="var(--ink-faint)">
              {t('packing.doorLabel')}
            </text>
          </svg>
        </div>

        <div className="packing-view">
          <div className="packing-view-label">{t('packing.sideView')}</div>
          <svg viewBox={`0 0 ${VIEW_W} ${sideH}`} width="100%" height={sideH} role="img">
            <rect x={0} y={0} width={VIEW_W} height={sideH} fill="none" stroke="var(--border)" strokeWidth={2} />
            {hasPreloaded && (
              <rect x={0} y={0} width={sz(preloadedDepthCm)} height={sideH} fill="var(--ink-faint)" opacity="0.35">
                <title>{t('packing.preloadedTitle')}</title>
              </rect>
            )}
            {items.map((item, i) => (
              <ItemRect
                key={i}
                x={sz(item.z_cm)} y={sideH - sy(item.y_cm) - sy(item.height_cm)}
                w={sz(item.length_cm)} h={sy(item.height_cm)}
                color={colorForOrder(item.order_id)}
                title={tooltipFor(item)}
              />
            ))}
          </svg>
        </div>
      </div>

      {hasPreloaded && <p className="packing-layout-note">{t('packing.preloadedNote')}</p>}
      <p className="packing-layout-note">{t('packing.approxNote')}</p>
    </div>
  );
}
