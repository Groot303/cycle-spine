import { useEffect } from 'react';

const tabs = {
  themes: '题材', ladder: '梯队', broken: '炸板', relay: '接力', previous: '昨日', watch: '关注',
};

export function LegacyResearch() {
  useEffect(() => {
    void import('../legacy/cn-relay').then(() => import('../legacy/cn-research'));
  }, []);
  return <>
    <details className="cockpit-legacy">
      <summary>旧版接力与快照原始观察</summary>
      <nav className="cn-bottom" aria-label="连板研究导航">
        {Object.entries(tabs).map(([id, label]) => <button type="button" key={id} data-cn-tab={id}>{label}</button>)}
      </nav>
      <div id="cn-research-app" aria-live="polite" />
    </details>
    <dialog id="cn-stock-dialog" aria-labelledby="cn-stock-title">
      <button type="button" className="cn-close" id="cn-stock-close" aria-label="关闭标的详情">关闭</button>
      <div id="cn-stock-body" />
    </dialog>
  </>;
}
