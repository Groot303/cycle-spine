interface Props {
  date: string;
  dates: string[];
  status: string;
  unlocked: boolean;
  selectDate(date: string): void;
  retry(): void;
  changeAuth(): void;
}

export function HeaderBar({ date, dates, status, unlocked, selectDate, retry, changeAuth }: Props) {
  return <header className="cockpit-header">
    <div className="cockpit-brand"><h1>龙脊 <span>Cycle Spine</span></h1></div>
    <div className="cockpit-toolbar">
      <label htmlFor="cockpit-date">复盘日</label>
      <select id="cockpit-date" value={date} onChange={e => selectDate(e.target.value)}>
        <option value="">最新交易日</option>
        {dates.map(item => <option key={item}>{item}</option>)}
      </select>
      <button type="button" data-retry onClick={retry}>重试</button>
      <p className="cockpit-status" role="status">{status}</p>
    </div>
    <div className="cockpit-actions">
      <button type="button" data-auth onClick={changeAuth}>{unlocked ? '✎ 人工标定已解锁' : '🔒 只读模式 / 解锁人工标定'}</button>
      <a href="/">← 返回美股</a>
    </div>
  </header>;
}
