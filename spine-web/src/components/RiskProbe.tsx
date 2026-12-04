import type { RiskProbeData } from '../types/cockpit';
import { DataTable, Empty, number, Panel, tone } from './shared';

export function RiskProbe({ data }: { data: RiskProbeData }) {
  return <Panel index={2} title="亏钱效应探针"><div className="cockpit-split">
    <div>
      <h3>近 3 日断板高标反馈</h3>
      <p className={data.conclusion === '核按钮A杀' ? 'cn-down' : 'muted'}>{data.conclusion}</p>
      {data.recent_broken_feedback.length ? <DataTable headings={['标的', '断板日', '昨高', '今日', '反馈']}
        rows={data.recent_broken_feedback.map(row => [
          row.name, row.broken_date, row.prev_board + 'B',
          <span className={tone(row.today_pct)}>{number(row.today_pct, '%')}</span>, row.feedback_tag,
        ])} /> : <Empty>暂无已核验的断板高标</Empty>}
    </div>
    <div>
      <h3>监管异动 · 10日 +100% / 30日 +200%</h3>
      {data.regulatory_watch.length ? data.regulatory_watch.map(row => <article className="cockpit-card" key={row.symbol}>
        <strong>{row.name} <span className="gold">{number(row.board, 'B')}</span></strong>
        <p className="muted">{row.basis_note}</p>
        {([[10, 100, row.dev_10d_pct], [30, 200, row.dev_30d_pct]] as const).map(([days, max, value]) =>
          <div className="reg-meter" key={days} data-level={row.alert_level}>
            <span>{days}日</span><strong>{number(value, '%')}</strong>
            {value != null && <progress aria-label={days + '日偏离'} max={max} value={Math.max(0, value)} />}
          </div>)}
      </article>) : <Empty>暂无符合监控条件的高标</Empty>}
    </div>
  </div></Panel>;
}
