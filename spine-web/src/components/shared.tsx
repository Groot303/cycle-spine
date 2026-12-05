import type { ReactNode } from 'react';

export const colors = ['#38bdf8', '#c084fc', '#2dd4bf', '#fbbf24', '#f87171', '#94a3b8'];
export const number = (value: number | null | undefined, unit = '', digits = 2) =>
  value == null ? '—' : Number(value.toFixed(digits)) + unit;
export const amount = (value: number | null, unit = ' 亿') => number(value == null ? null : value / 1e8, unit);
export const tone = (value: number | null) => value == null || value === 0 ? '' : value > 0 ? 'cn-up' : 'cn-down';
export const clockMinutes = (time: string) => {
  const [h, m, s = 0] = time.split(':').map(Number);
  return h * 60 + m + s / 60;
};

export function Panel({ index, title, children }: { index: number; title: string; children: ReactNode }) {
  return <section className="cockpit-module" id={'cockpit-module-' + index} aria-labelledby={'section-' + index}>
    <h2 id={'section-' + index}>{title}</h2>
    {children}
  </section>;
}
export function Empty({ children }: { children: ReactNode }) {
  return <p className="cn-empty">{children}</p>;
}
export function DataTable({ headings, rows }: { headings: string[]; rows: ReactNode[][] }) {
  return <div className="cockpit-scroll" tabIndex={0} role="region" aria-label={headings.join('、')}>
    <table>
      <thead><tr>{headings.map(heading => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
      <tbody>{rows.map((row, index) => <tr key={index}>{row.map((value, cell) => <td key={cell}>{value ?? '—'}</td>)}</tr>)}</tbody>
    </table>
  </div>;
}
export function Legend({ labels }: { labels: string[] }) {
  return <ul className="cockpit-legend">{labels.map((label, i) => <li key={label}>
    <i style={{ backgroundColor: colors[i % colors.length] }} />{label}
  </li>)}</ul>;
}
