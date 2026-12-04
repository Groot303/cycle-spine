import type { Environment } from '../types/cockpit';
import { number, Panel, tone } from './shared';

export function EnvironmentBanner({ data: e }: { data: Environment }) {
  const kpis = [
    ['全市场成交额', number(e.market_volume_trillion, ' 万亿', 3), ''],
    ['较昨增减', number(e.market_volume_delta, ' 万亿', 3), tone(e.market_volume_delta)],
    ['指数共振', e.index_resonance.label, ''],
    ['最高板', number(e.max_board, 'B'), 'gold'],
    ['涨停', number(e.limit_up_count), 'cn-up'],
    ['炸板率', number(e.broken_rate, '%'), ''],
    ['跌停 / 核按钮', number(e.limit_down_count) + ' / ' + number(e.nuke_count), 'cn-down'],
    ['昨涨停溢价', number(e.prev_limit_up_premium, '%'), tone(e.prev_limit_up_premium)],
  ];
  return <Panel index={0} title="出手环境">
    <div className="cockpit-light" data-phase={e.traffic_light}>
      <strong>{e.phase}</strong><span>{e.discipline_rule}</span><small>{e.phase_source === 'human' ? '✎ 人工' : '算法'}</small>
    </div>
    <dl className="cockpit-kpis">{kpis.map(([label, value, color]) => <div key={label}>
      <dt>{label}</dt><dd className={color}>{value}</dd>
    </div>)}</dl>
    {Object.keys(e.index_resonance.indices).length > 0 && <ul className="index-list">
      {Object.entries(e.index_resonance.indices).map(([label, value]) => <li key={label}>
        {label} <strong className={tone(value)}>{number(value, '%')}</strong>
      </li>)}
    </ul>}
  </Panel>;
}
