import { useState } from 'react';
import type { FormEvent } from 'react';
import { errorMessage } from '../api/cockpitClient';
import { phases } from '../types/cockpit';
import type { Anchors, Decision, Environment, JournalWrite, Phase } from '../types/cockpit';
import { Panel } from './shared';

const anchorLabels = { emotion: '情绪锚', entry: '核心进场锚', exclusion: '补涨与禁区' } as const;

export function DecisionPlaybook({ data, environment, unlocked, save }: {
  data: Decision; environment: Environment; unlocked: boolean; save(body: JournalWrite): Promise<boolean>;
}) {
  const [draft, setDraft] = useState<JournalWrite>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const values: JournalWrite = draft ?? {
    trade_date: environment.date,
    phase_override: environment.phase_source === 'human' ? environment.phase : null,
    memo_text: data.daily_memo,
    tomorrow_anchors: data.tomorrow_anchors,
  };
  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      if (await save(values)) setDraft(undefined);
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  return <Panel index={6} title="六项共振与次日复盘计划">
    <ul className="cockpit-checklist">{data.resonance_checklist.map(check => <li key={check.title}>
      <strong data-result={check.status}>{{ pass: '通过', fail: '未通过', wait: '待验' }[check.status]}</strong>
      <h3>{check.title}</h3><p className="muted">{check.evidence}</p>
    </li>)}</ul>
    <form id="cockpit-journal" onSubmit={submit}>
      <h3>明日 09:25 竞价剧本</h3>
      <fieldset disabled={busy}>
        <div className="journal-anchors">
          {Object.keys(anchorLabels).map(key => {
            const name = key as keyof Anchors;
            return <label key={name}>{anchorLabels[name]}
              <textarea name={name} maxLength={2000} value={values.tomorrow_anchors[name]} readOnly={!unlocked}
                onChange={e => setDraft({ ...values, tomorrow_anchors: { ...values.tomorrow_anchors, [name]: e.target.value } })} />
            </label>;
          })}
        </div>
        <label className="journal-phase">周期阶段
          <select name="phase_override" value={values.phase_override || ''} disabled={!unlocked}
            onChange={e => setDraft({ ...values, phase_override: (e.target.value || null) as Phase | null })}>
            <option value="">随算法</option>{phases.map(phase => <option key={phase}>{phase}</option>)}
          </select>
        </label>
        <label>复盘手记<textarea name="memo_text" maxLength={10000} value={values.memo_text} readOnly={!unlocked}
          onChange={e => setDraft({ ...values, memo_text: e.target.value })} /></label>
        {error && <p role="alert">{error}</p>}
        <button type="submit" disabled={!unlocked}>保存复盘</button>
      </fieldset>
    </form>
  </Panel>;
}
