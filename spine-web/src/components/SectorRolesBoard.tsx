import type { Environment, SectorDetail, Stock } from '../types/cockpit';
import { amount, DataTable, Empty, number, Panel, tone } from './shared';

const sessions = { early: '早盘前排', midday: '盘中发酵', late: '午后尾盘偷袭 · 次日防核', unknown: '封板时间待核验' } as const;
const promotions = { '1_to_2': '1进2', '2_to_3': '2进3', '3_to_4_plus': '3进4+' } as const;

export function SectorRolesBoard({ theme, detail, environment, editStock }: {
  theme: string; detail?: SectorDetail; environment: Environment; editStock(stock: Stock, promote: boolean): void;
}) {
  return <Panel index={4} title="板块角色与梯队">
    {detail ? <>
      <h3>{theme}</h3>
      <div className="cockpit-grid stock-grid">{detail.skeleton.map(stock => <article className="cockpit-card stock-card" key={stock.symbol}>
        <div className="stock-role"><strong>{stock.role}</strong>
          <small className={stock.role_source === 'human' ? 'gold' : 'muted'}>{stock.role_source === 'human' ? '✎ 人工' : '算法'}</small>
        </div>
        <h4>{stock.name} <small>{stock.symbol}</small></h4>
        <p><span className="chip">{stock.chip_quality}</span>{stock.reg_badge && <span className="gold"> {stock.reg_badge}</span>}</p>
        <p><strong className={tone(stock.pct_chg)}>{number(stock.pct_chg, '%')}</strong> · {amount(stock.amount)} · 换手 {number(stock.turnover_rate, '%')}</p>
        <p className="muted">首封 {stock.first_limit_time || '—'}</p>
        {stock.note && <p>{stock.note}</p>}
        <button type="button" data-edit-stock={stock.symbol} onClick={() => editStock(stock, false)}>改标</button>
        <details data-persist={'life-' + stock.symbol}><summary>轨迹</summary>
          <DataTable headings={['日期', '身位', '涨跌', '封板', '换手', '成交额（亿）', '备注']}
            rows={stock.lifecycle.map(p => [p.date, p.board_tag, number(p.pct_chg, '%'), p.seal_time, number(p.turnover_rate, '%'), amount(p.amount, ''), p.note])} />
        </details>
      </article>)}</div>
      <div className="cockpit-ladder">{detail.ladder.map(row => <span key={row.board} className={row.is_gap ? 'cockpit-gap' : ''}>
        {row.board}B · {row.is_gap ? '断层' : row.count + ' 封'} · {row.broken_count} 炸
      </span>)}</div>
      <p className="promotion-rates">全市场晋级率 {Object.entries(promotions).map(([key, label]) => {
        const rate = environment.tier_promotion_rates[key as keyof typeof promotions];
        return <span key={key}>{label} <strong>{number(rate.rate_pct, '%')}</strong> ({number(rate.numerator)}/{number(rate.denominator)})</span>;
      })}</p>
      {Object.keys(sessions).map(key => {
        const session = key as keyof typeof sessions;
        const list = detail.crowd_sessions[session];
        if (session === 'unknown' && !list.length) return null;
        return <details key={session} className="crowd-group" data-persist={'crowd-' + session}>
          <summary>{sessions[session]} · {list.length} 只</summary>
          {list.length ? list.map(stock => <div className="crowd-row" key={stock.symbol}>
            <span>{stock.name} · {stock.first_seal || '—'} · <strong className={tone(stock.change_pct)}>{number(stock.change_pct, '%')}</strong></span>
            <button type="button" data-promote={stock.symbol} onClick={() => editStock(stock, true)}>提拔</button>
          </div>) : <Empty>暂无标的</Empty>}
        </details>;
      })}
    </> : <Empty>暂无可核对板块</Empty>}
  </Panel>;
}
