import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { saveJournal, useCockpit } from './api/cockpitClient';
import { AnnotationModals } from './components/AnnotationModals';
import type { Annotation } from './components/AnnotationModals';
import { HeaderBar } from './components/HeaderBar';
import { EnvironmentBanner } from './components/EnvironmentBanner';
import { CyclePanorama } from './components/CyclePanorama';
import { RiskProbe } from './components/RiskProbe';
import { SectorFlowPanel } from './components/SectorFlowPanel';
import { SectorRolesBoard } from './components/SectorRolesBoard';
import { MicroEventsPanel } from './components/MicroEventsPanel';
import { DecisionPlaybook } from './components/DecisionPlaybook';
import { LegacyResearch } from './components/LegacyResearch';
import './style.css';

import { ExecutionPlan } from './components/ExecutionPlan';
function App() {
  const { date, setDate, data, dates, status, refresh } = useCockpit();
  const [selected, setSelected] = useState('');
  const [token, setToken] = useState<string | null>(null);
  const [modal, setModal] = useState<Annotation>();
  const [execution,setExecution]=useState(false);
  const unlocked = token !== null;
  const theme = data?.sector_details[selected] ? selected : data?.sectors_overview[0]?.theme || '';
  function selectDate(next: string) {
    if (date === next) void refresh();
    else setDate(next);
  }
  return <main id="cn-cockpit">
    <HeaderBar date={date} dates={dates} status={status} unlocked={unlocked} selectDate={selectDate}
      retry={() => void refresh()} changeAuth={() => unlocked ? setToken(null) : setModal({ kind: 'auth' })} />
    <nav className="view-switch"><button aria-pressed={!execution} onClick={()=>setExecution(false)}>周期驾驶舱</button><button aria-pressed={execution} onClick={()=>setExecution(true)}>执行单 &amp; 持仓风控</button></nav>
    {execution && <ExecutionPlan unlocked={unlocked} date={date} token={token}/>}
    {!execution && data && <div className="cockpit-content">
      <EnvironmentBanner data={data.environment} />
      <CyclePanorama data={data.month_panorama} selected={data.date} selectDate={selectDate}
        editCycle={unlocked ? cycle => setModal({ kind: 'cycle', cycle }) : undefined} />
      <RiskProbe data={data.risk_probe} />
      <SectorFlowPanel sectors={data.sectors_overview} tracks={data.intraday_sector_tracks}
        selected={theme} onSelect={setSelected} />
      <SectorRolesBoard key={theme} theme={theme} detail={data.sector_details[theme]} environment={data.environment}
        editStock={(stock, promote) => setModal(unlocked ? { kind: 'role', stock, promote, date: data.date } : { kind: 'auth' })} />
      <MicroEventsPanel data={data.micro_events} />
      <DecisionPlaybook key={data.date} data={data.decision_cockpit} environment={data.environment} unlocked={unlocked}
        save={async body => {
          if (token === null) throw new Error('请先解锁人工标定');
          await saveJournal(token, body);
          return refresh('已保存');
        }} />
    </div>}
    {!execution && <LegacyResearch />}
    {modal && <AnnotationModals modal={modal} token={token} unlock={setToken}
      close={() => setModal(undefined)} saved={async () => { await refresh('已保存'); }} />}
  </main>;
}

createRoot(document.getElementById('root')!).render(<App />);
