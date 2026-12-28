export default function RouteDiagram({ stops }) {
  const w = 640;
  const h = 120;
  const pad = 40;
  const step = stops.length > 1 ? (w - pad * 2) / (stops.length - 1) : 0;

  const points = stops.map((s, i) => ({
    x: pad + step * i,
    y: i % 2 === 0 ? h / 2 - 8 : h / 2 + 8,
    type: s.type,
    label: s.label,
    time: s.time,
  }));

  const path = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x},${p.y}`).join(' ');

  return (
    <svg viewBox={`0 0 ${w} ${h}`} width="100%">
      <path d={path} fill="none" stroke="var(--border)" strokeWidth="2" />
      <path d={path} fill="none" stroke="var(--teal)" strokeWidth="2" />
      {points.map((p, i) => {
        const color = p.type === 'refuel' ? 'var(--amber)'
          : (p.type === 'depot' ? 'var(--ink)' : 'var(--teal)');
        const labelY = p.y < h / 2 ? p.y - 12 : p.y + 20;
        const timeY = p.y < h / 2 ? p.y - 24 : p.y + 32;
        return (
          <g key={i}>
            <circle cx={p.x} cy={p.y} r="4.5" fill={color} stroke="var(--surface)" strokeWidth="2" />
            <text x={p.x} y={labelY} textAnchor="middle" className="stop-label">{p.label}</text>
            <text x={p.x} y={timeY} textAnchor="middle" className="stop-time">{p.time}</text>
          </g>
        );
      })}
    </svg>
  );
}
