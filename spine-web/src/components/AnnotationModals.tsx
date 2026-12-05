import { useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { checkAuth, errorMessage, saveCycle, saveRole } from '../api/cockpitClient';
import { roles } from '../types/cockpit';
import type { Cycle, CycleWrite, Role, Stock } from '../types/cockpit';

export type Annotation = { kind: 'auth' } | { kind: 'cycle'; cycle?: Cycle } |
  { kind: 'role'; stock: Stock; promote: boolean; date: string };

const cycleFields = {
  cycle_id: '周期 ID', name: '周期名称', theme: '主驱动题材', parent_cycle_id: '父周期 ID',
  start_date: '起始日', end_date: '结束日', anchor_symbol: '锚定标的代码',
  node_date: '节点日', node_type: '节点类型', note: '备注',
} as const;

export function AnnotationModals({ modal, token, unlock, close, saved }: {
  modal: Annotation; token: string | null; unlock(token: string): void; close(): void; saved(): Promise<void>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useLayoutEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const get = (key: string) => String(fields.get(key) ?? '');
    setError('');
    setBusy(true);
    try {
      if (modal.kind === 'auth') {
        const key = get('token');
        const result = await checkAuth(key);
        if (!result.authorized) throw new Error(result.enabled ? '口令无效' : '服务端未开放写权限');
        unlock(key);
        close();
        return;
      }
      if (token === null) throw new Error('请先解锁人工标定');
      if (modal.kind === 'cycle') {
        const id = get('cycle_id');
        const body: CycleWrite = { cycle_id: id };
        if (fields.has('delete')) body.delete = true;
        else Object.keys(cycleFields).forEach(key => {
          if (key !== 'cycle_id') body[key as Exclude<keyof typeof cycleFields, 'cycle_id'>] = get(key) || null;
        });
        await saveCycle(token, body);
      } else {
        await saveRole(token, {
          trade_date: modal.date, symbol: modal.stock.symbol, role: (get('role') || null) as Role | null,
          theme_override: get('theme_override'), cycle_parent_id: get('cycle_parent_id'), note: get('note'),
          is_promoted: fields.has('is_promoted'), delete: fields.has('delete'),
        });
      }
      close();
      await saved();
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  const title = modal.kind === 'auth' ? '解锁人工标定' : modal.kind === 'cycle' ? '周期标定' :
    (modal.promote ? '提拔 ' : '改标 ') + modal.stock.name;
  const mark = modal.kind === 'role' ? modal.stock.mark : undefined;
  return <dialog ref={dialog} aria-labelledby="annotation-title" onCancel={e => {
    e.preventDefault();
    if (!busy) close();
  }}>
    <form onSubmit={submit}>
      <h2 id="annotation-title">{title}</h2>
      <fieldset disabled={busy}>
        {modal.kind === 'auth' && <label>写权限口令<input name="token" type="password" autoComplete="off" /></label>}
        {modal.kind === 'cycle' && <>
          {Object.keys(cycleFields).map(name => {
            const key = name as keyof typeof cycleFields;
            const existing = modal.cycle?.[key] ?? '';
            return <label key={name}>{cycleFields[key]}
              <input name={name} type={name.endsWith('_date') ? 'date' : 'text'} defaultValue={existing}
                required={name === 'cycle_id'} readOnly={name === 'cycle_id' && !!existing} />
            </label>;
          })}
          {modal.cycle?.updated_at && <label className="checkbox"><input type="checkbox" name="delete" />删除周期标定</label>}
        </>}
        {modal.kind === 'role' && <>
          <label>主驱动题材<input name="theme_override" defaultValue={mark?.theme_override ?? ''} /></label>
          <label>角色<select name="role" defaultValue={mark?.role || ''}>
            <option value="">随算法</option>{roles.map(role => <option key={role}>{role}</option>)}
          </select></label>
          <label>周期 ID<input name="cycle_parent_id" defaultValue={mark?.cycle_parent_id ?? ''} /></label>
          <label>备注<textarea name="note" defaultValue={mark?.note ?? ''} /></label>
          <label className="checkbox"><input type="checkbox" name="is_promoted" defaultChecked={modal.promote || !!mark?.is_promoted} />提拔到骨架</label>
          <label className="checkbox"><input type="checkbox" name="delete" />清除人工标定</label>
        </>}
        {error && <p role="alert">{error}</p>}
        <div className="dialog-actions"><button type="submit">确认</button><button type="button" onClick={close}>取消</button></div>
      </fieldset>
    </form>
  </dialog>;
}
