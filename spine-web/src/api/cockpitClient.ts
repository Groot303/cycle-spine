import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { AuthStatus, CockpitResponse, CockpitSnapshot, CycleWrite, JournalWrite, RoleWrite } from '../types/cockpit';

export async function getJSON<T>(url: string, options: RequestInit & { httpError?: (status: number) => string } = {}): Promise<T> {
  const { httpError, signal, ...init } = options;
  signal?.throwIfAborted();
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout>;
  let cancel: () => void;
  const deadline = new Promise<never>((_, reject) => {
    cancel = () => {
      reject(signal?.reason);
      controller.abort();
    };
    signal?.addEventListener('abort', cancel, { once: true });
    timer = setTimeout(() => {
      reject(new Error('请求超时，请检查网络后重试。'));
      controller.abort();
    }, 15_000);
  });
  const read = async (): Promise<T> => {
    const response = await fetch(url, { ...init, cache: 'no-store', signal: controller.signal });
    if (!response.ok) {
      if (httpError) throw new Error(httpError(response.status));
      const result = await response.json().catch(() => null);
      throw new Error(typeof result?.detail === 'string' ? result.detail : 'HTTP ' + response.status);
    }
    return response.json();
  };
  try {
    return await Promise.race([read(), deadline]);
  } finally {
    clearTimeout(timer!);
    signal?.removeEventListener('abort', cancel!);
  }
}

export const errorMessage = (error: unknown) => error instanceof Error ? error.message : '连接失败，请重试。';
export const checkAuth = (token: string) => getJSON<AuthStatus>('/api/cn/auth/status', {
  headers: { 'x-api-token': token },
});
const write = (path: string, token: string, body: RoleWrite | CycleWrite | JournalWrite) =>
  getJSON<{ ok: true }>('/api/cn/' + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'x-api-token': token },
    body: JSON.stringify(body),
  });
export const saveRole = (token: string, body: RoleWrite) => write('overrides/role', token, body);
export const saveCycle = (token: string, body: CycleWrite) => write('overrides/cycle', token, body);
export const saveJournal = (token: string, body: JournalWrite) => write('journal', token, body);

const statusLabels = {
  stale: '快照滞后', partial: '来源部分缺失', historical: '历史快照', current: '盘中快照', closed: '收盘快照',
};
const sourceLabels = { eastmoney: '东财', kaipanla: '开盘啦' } as const;
const sampleClock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});

export function useCockpit() {
  const [date, setDate] = useState('');
  const [data, setData] = useState<CockpitSnapshot>();
  const [dates, setDates] = useState<string[]>([]);
  const [status, setStatus] = useState('正在读取工作台快照');
  const stored = useRef<CockpitSnapshot>(undefined);
  const request = useRef<AbortController>(undefined);
  const activeDate = useRef(date);
  useLayoutEffect(() => { activeDate.current = date; }, [date]);
  const refresh = useCallback(async (notice?: string, replace = true) => {
    if (activeDate.current !== date || document.hidden || (!replace && request.current)) return false;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    try {
      const search = new URLSearchParams({ days: '22' });
      if (date) search.set('date', date);
      const next = await getJSON<CockpitResponse>('/api/cn/cockpit?' + search, { signal: controller.signal });
      if (controller.signal.aborted || activeDate.current !== date) return false;
      if (Array.isArray(next.available_dates)) setDates(next.available_dates);
      if (next.status === 'unavailable') throw new Error(next.error || '当前没有可用的复盘快照。');
      if (next.schema !== 'cn-cockpit-v1') throw new Error('工作台快照格式暂不可用。');
      stored.current = next;
      setData(next);
      const sampled = new Date(next.observed_at);
      const configuredSources = new Set(Object.values(next.sources).map(meta => meta.source));
      const source = Object.entries(sourceLabels).filter(([id]) => configuredSources.has(id))
        .map(([, label]) => label).join(' / ');
      setStatus([
        next.date, statusLabels[next.status], source, Number.isFinite(+sampled) && '采样 ' + sampleClock.format(sampled),
        next.collection_error,
        ['error', 'stale'].includes(next.sources.market_context?.status) && '量能与指数来源暂不可用',
        next.sources.active_movers?.status === 'error' && '强势股来源暂不可用', notice,
      ].filter(Boolean).join(' · '));
      return true;
    } catch (error) {
      if (!controller.signal.aborted && activeDate.current === date) {
        setStatus([notice, errorMessage(error), stored.current && '保留上次快照 ' + stored.current.date]
          .filter(Boolean).join(' · '));
      }
      return false;
    } finally {
      if (request.current === controller) request.current = undefined;
    }
  }, [date]);

  useEffect(() => {
    const resume = () => {
      if (!document.hidden) void refresh();
    };
    const poll = () => {
      const snapshot = stored.current;
      const time = sampleClock.format(new Date());
      const tradingHours = (time >= '09:25:00' && time <= '11:30:30') || (time >= '13:00:00' && time <= '15:00:30');
      if (!date && (snapshot?.status === 'current' || tradingHours)) {
        void refresh(undefined, false);
      }
    };
    resume();
    const timer = setInterval(poll, 30_000);
    window.addEventListener('online', resume);
    document.addEventListener('visibilitychange', resume);
    return () => {
      clearInterval(timer);
      window.removeEventListener('online', resume);
      document.removeEventListener('visibilitychange', resume);
      request.current?.abort();
      request.current = undefined;
    };
  }, [date, refresh]);
  return { date, setDate, data, dates, status, refresh };
}
