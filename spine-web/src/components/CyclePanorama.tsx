import { useLayoutEffect, useRef } from 'react';
import type { Cycle, Panorama, Phase } from '../types/cockpit';
import { colors, Legend, number, Panel } from './shared';

const phaseColors: Record<Phase, string> = {
  冰点: '#38bdf8', 启动: '#2dd4bf', 发酵: '#fca5a5', 主升: '#f87171',
  高潮: '#fb923c', 分歧切换: '#fbbf24', 退潮: '#34d399', 混沌: '#94a3b8',
};
const step = 58;
const left = 58;
const phaseLabels = ['梯队高度', '题材潮汐', '市场量能', '情绪'];

// The SVG takes an immutable view model so the viewport and date selection can
// stay in place when the rendering layer changes.
function PanoramaPlot({ days, cycles, selected, selectDate }: Panorama & {
  selected: string; selectDate(date: string): void;
}) {
  const width = Math.max(960, left + step * days.length);
  const x = (i: number) => left + i * step;
  const boardMax = Math.max(7, ...days.map(d => d.max_board || 0));
  const boardY = (board: number) => 184 - 119 * board / boardMax;
  const dates = days.map(d => d.date);
  const themes = [...new Set(days.flatMap(d => Object.keys(d.top_themes_counts)))];
  const volumeMax = Math.max(1, ...days.map(d => d.market_volume_trillion || 0));
  const tideMax = Math.max(1, ...days.map(d => Object.values(d.top_themes_counts).reduce((a, b) => a + b, 0)));
  const byId = new Map(cycles.map(cycle => [cycle.cycle_id, cycle]));

  return <svg className="cockpit-panorama" style={{ width }} viewBox={`0 0 ${width} 357`} aria-label="22日周期、题材潮汐与成交额">
    {days.map((day, i) => <g key={day.date} className="cockpit-date-column" role="button" tabIndex={0}
      data-cockpit-date={day.date} aria-label={day.date} aria-current={day.date === selected ? 'date' : undefined}
      onClick={() => selectDate(day.date)} onKeyDown={e => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          selectDate(day.date);
        }
      }}>
      <title>{day.date} · {day.phase} · {number(day.max_board, 'B')}</title>
      <rect x={x(i) - 27} y={5} width={54} height={346} fill="transparent" />
    </g>)}
    <g pointerEvents="none">
      {[188, 263, 313].map(y => <line key={y} x1={16} x2={width - 12} y1={y} y2={y} className="plot-rule" />)}
      {phaseLabels.map((label, i) => <text key={label} x={8} y={[180, 257, 307, 327][i]} className="plot-label">{label}</text>)}
      <line x1={16} x2={width - 12} y1={boardY(7)} y2={boardY(7)} stroke="#fbbf24" strokeDasharray="3 5" />
      <text x={width - 35} y={boardY(7) - 6} fill="#fbbf24">7B</text>
      {cycles.map((cycle, i) => {
        if (!cycle.start_date || !cycle.end_date) return null;
        const start = days.findIndex(d => d.date >= cycle.start_date!);
        const end = days.filter(d => d.date <= cycle.end_date!).length;
        if (start < 0 || start >= end) return null;
        const visited = new Set([cycle.cycle_id]);
        let parent = cycle.parent_cycle_id;
        while (parent && !visited.has(parent)) {
          visited.add(parent);
          parent = byId.get(parent)?.parent_cycle_id;
        }
        const y = 7 + Math.min(5, visited.size - 1) * 22;
        const color = colors[i % colors.length];
        const label = cycle.name || cycle.theme || cycle.cycle_id;
        const clipped = [...label].slice(0, 18).join('');
        const labelWidth = 12 * [...clipped].length + 12;
        const labelX = Math.min(x(start) - 20, width - labelWidth - 6);
        return <g key={cycle.cycle_id}>
          <rect x={x(start) - 23} y={y} width={(end - start) * step - 8} height={181 - y}
            fill="none" stroke={color} strokeOpacity=".68" strokeDasharray="5 4" rx={5} />
          <polyline fill="none" stroke={color} strokeWidth={2}
            points={cycle.points.filter(point => dates.includes(point.date))
              .map(point => `${x(dates.indexOf(point.date))},${boardY(point.board)}`).join(' ')} />
          <g className="cockpit-chart-label" data-chart-date={dates[start]} pointerEvents="all"
            onClick={() => selectDate(dates[start])}>
            <title>{label}</title>
            <rect x={labelX} y={y + 2} width={labelWidth} height={18} rx={4} />
            <text x={labelX + 6} y={y + 15}>{clipped}</text>
          </g>
        </g>;
      })}
    </g>
    {days.map((day, i) => {
      let tide = 258;
      const volume = 42 * (day.market_volume_trillion || 0) / volumeMax;
      const nodes = cycles.flatMap(cycle => cycle.node_stocks).filter(node => node.date === day.date);
      return <g key={day.date} data-chart-date={day.date} onClick={() => selectDate(day.date)}>
        {Object.entries(day.top_themes_counts).map(([theme, count]) => {
          const height = 56 * count / tideMax;
          tide -= height;
          return <rect key={theme} x={x(i) - 14} y={tide} width={28} height={height}
            fill={colors[themes.indexOf(theme) % colors.length]}>
            <title>{theme} · {count} 只封板</title>
          </rect>;
        })}
        <rect x={x(i) - 14} y={309 - volume} width={28} height={volume} fill="#627e9c">
          <title>{number(day.market_volume_trillion, ' 万亿', 3)}</title>
        </rect>
        <rect x={x(i) - 22} y={319} width={44} height={6} rx={3} fill={phaseColors[day.phase]}>
          <title>{day.phase}</title>
        </rect>
        <text textAnchor="middle" x={x(i)} y={345}>{day.date.slice(5)}</text>
        {!!nodes.length && <text textAnchor="middle" x={x(i)} y={boardY(3) - 12} fill="#fbbf24" fontSize={15}>
          <title>{nodes.map(node => '★ ' + (node.name || node.symbol || node.label)).join(' · ')}</title>★
        </text>}
      </g>;
    })}
  </svg>;
}

interface Props {
  data: Panorama;
  selected: string;
  selectDate(date: string): void;
  editCycle?: (cycle?: Cycle) => void;
}

export function CyclePanorama({ data, selected, selectDate, editCycle }: Props) {
  const frame = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const viewport = frame.current;
    const column = viewport?.querySelector('[aria-current="date"]');
    if (!viewport || !column) return;
    const outer = viewport.getBoundingClientRect();
    const inner = column.getBoundingClientRect();
    if (inner.left < outer.left || inner.right > outer.left + viewport.clientWidth) {
      viewport.scrollLeft += inner.left - outer.left - (viewport.clientWidth - inner.width) / 2;
    }
  }, [selected]);
  return <Panel index={1} title="周期全景 · 题材潮汐 · 量能">
    <div className="cockpit-scroll cockpit-panorama-scroll" ref={frame}>
      <PanoramaPlot {...data} selected={selected} selectDate={selectDate} />
    </div>
    <Legend labels={[...new Set(data.days.flatMap(d => Object.keys(d.top_themes_counts)))]} />
    {editCycle && <details data-persist="cycle-editor">
      <summary>周期标定</summary>
      <button type="button" data-cycle="new" onClick={() => editCycle()}>新增周期</button>
      {data.cycles.map(cycle => <p key={cycle.cycle_id}>{cycle.name || cycle.cycle_id} · {cycle.cycle_id}{' '}
        <button type="button" data-cycle={cycle.cycle_id} onClick={() => editCycle(cycle)}>修正</button>
      </p>)}
    </details>}
  </Panel>;
}
