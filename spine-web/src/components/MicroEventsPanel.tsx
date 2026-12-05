import type { MicroEvents } from '../types/cockpit';
import { clockMinutes, Empty, Panel } from './shared';

const relation = { cross_surge: '跨板块响应', same_catchup: '同板块补位', negative_follow: '同步走弱' };
type SyncEvent = MicroEvents['shatter_sync_events'][number];

export function MicroAlignment({ data }: { data: SyncEvent }) {
  const series = [data.mini_series[data.symbol] || [], data.mini_series[data.response_symbol] || []];
  const points = series.flat();
  if (!points.length) return null;
  const lo = Math.min(...points.map(p => p.pct));
  const hi = Math.max(...points.map(p => p.pct));
  const x = (delta: number) => 12 + (delta + 60) * 1.08;
  return <svg className="cockpit-mini" viewBox="0 0 284 85" aria-label="真实分钟涨幅，按炸板时刻对齐">
    <line x1={x(0)} x2={x(0)} y1={3} y2={67} stroke="currentColor" strokeDasharray="4 4" />
    <text x={x(0)} y={80} textAnchor="middle">炸板</text>
    {series.map((line, i) => <polyline key={i} fill="none" stroke={i ? '#38bdf8' : '#f87171'} strokeWidth={2}
      points={line.map(p => `${x(clockMinutes(p.time) * 60 - data.anchor_seconds)},${65 - 55 * (p.pct - lo) / Math.max(1, hi - lo)}`).join(' ')} />)}
  </svg>;
}

function EventCard({ event }: { event: SyncEvent }) {
  return <article className="cockpit-card">
    <strong>{event.name} → {event.response_name}</strong>
    <p><span className={event.relation_type === 'negative_follow' ? 'cn-down' : 'cn-up'}>{relation[event.relation_type]}</span>
      {' · '}{event.delta_seconds > 0 ? '+' : ''}{event.delta_seconds}s
      {' · '}{event.timing_basis === 'observed_transition' ? '采样时刻' : '来源时刻'}</p>
    <MicroAlignment data={event} />
  </article>;
}

export function MicroEventsPanel({ data }: { data: MicroEvents }) {
  const events = data.shatter_sync_events;
  const cards = events.map((event, i) => <EventCard key={i} event={event} />);
  return <Panel index={5} title="盘中微观复盘">
    <div className="cockpit-split">
      <div><h3>炸板联动 · 前 1 分钟至后 3 分钟</h3>
        <div className="cockpit-sync-events">
          {cards.length ? cards.slice(0, 4) : <Empty>暂无已核验同步事件</Empty>}
          {cards.length > 4 && <details data-persist="sync-events">
            <summary>展开其余 {cards.length - 4} 条</summary>{cards.slice(4)}
          </details>}
        </div>
      </div>
      <div><h3>封板后 5 分钟带动性</h3>
        {data.drive_rankings.length ? data.drive_rankings.map((row, i) => <article className="cockpit-card" key={i}>
          <strong>{row.name}</strong>
          <p className={row.responses.length ? 'cn-up' : 'muted'}>{row.responses.map(p => p.name + ' +' + p.delta_seconds + 's').join(' · ') ||
            (data.minute_evidence ? '未观察到快速响应' : '分钟证据不足')}</p>
          <small className="muted">15 分钟内其余已观测 {row.agg_more_count} 只</small>
        </article>) : <Empty>暂无可对齐的核心封板</Empty>}
      </div>
    </div>
  </Panel>;
}
