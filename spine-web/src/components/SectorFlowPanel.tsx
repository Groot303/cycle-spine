import type { IntradayTracks, SectorSummary } from '../types/cockpit';
import { amount, clockMinutes, colors, Empty, Legend, Panel } from './shared';

export function IntradayPlot({ tracks }: IntradayTracks) {
  const x = (time: string) => 50 + (clockMinutes(time) - 570) * 2.55;
  const max = Math.max(1, ...tracks.flatMap(series => series.points.map(p => Math.abs(p.value))));
  const y = (value: number) => 91 - 60 * value / max;
  const ranges: { start: string; end: string }[] = [];
  const times = [...new Set(tracks.flatMap(series => series.points.map(p => p.time)))].sort();
  for (const time of times) {
    const last = ranges.at(-1);
    if (last && clockMinutes(time) - clockMinutes(last.end) <= 3) last.end = time;
    else ranges.push({ start: time, end: time });
  }
  return <>
    <div className="cockpit-scroll" tabIndex={0} role="region" aria-label="各题材净封板数">
      <svg className="cockpit-wide" viewBox="0 0 940 170" aria-label="各题材净封板数">
        {ranges.map(({ start, end }) => <rect key={start} className="cockpit-track-window" x={x(start)} y={24}
          width={Math.max(2, x(end) - x(start))} height={121}><title>已采集 {start}–{end}</title></rect>)}
        {['09:30', '10:30', '11:30', '13:00', '14:00', '15:00'].map(t =>
          <text key={t} x={x(t)} y={161} textAnchor="middle">{t}</text>)}
        <line x1={50} x2={892} y1={91} y2={91} className="plot-rule" />
        <text x={32} y={95}>0</text>
        {tracks.map((series, i) => <g key={series.theme} stroke={colors[i % colors.length]} fill={colors[i % colors.length]}>
          {series.points.map((point, j) => {
            const last = series.points[j - 1];
            return <g key={point.time + '-' + j}>
              {last && clockMinutes(point.time) - clockMinutes(last.time) <= 3 &&
                <line x1={x(last.time)} y1={y(last.value)} x2={x(point.time)} y2={y(point.value)} strokeWidth={2} />}
              <circle cx={x(point.time)} cy={y(point.value)} r={point.inflection ? 4 : 2}>
                <title>{series.theme} {point.time} · {point.value}</title>
              </circle>
            </g>;
          })}
        </g>)}
      </svg>
    </div>
    <Legend labels={tracks.map(series => series.theme)} />
    <p className="cockpit-track-note muted">底色为已采集时段 · 最新采样 {times.at(-1) || '—'}</p>
  </>;
}

export function SectorFlowPanel({ sectors, tracks, selected, onSelect }: {
  sectors: SectorSummary[]; tracks: IntradayTracks; selected: string; onSelect(theme: string): void;
}) {
  return <Panel index={3} title="活跃板块与分时强弱">
    <div className="cockpit-grid">{sectors.map(sector => <button key={sector.theme} type="button"
      className="cockpit-sector" data-sector={sector.theme} aria-pressed={selected === sector.theme}
      onClick={() => onSelect(sector.theme)}>
      <strong>{sector.theme}</strong>
      <span>{sector.state_label} · {sector.flow_summary}</span>
      <small>观察池成交额 {amount(sector.total_amount)}</small>
    </button>)}</div>
    <h3>分时净封板强弱</h3>
    {tracks.available ? <IntradayPlot {...tracks} /> : <Empty>{tracks.reason}</Empty>}
  </Panel>;
}
