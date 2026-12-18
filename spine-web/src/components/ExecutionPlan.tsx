import {useEffect,useState} from 'react';

type Holding={id:number;code:string;name:string;shares:number;available_shares:number;cost_price:number;entry_date:string;current?:number;auction_line?:number;hard_stop_price?:number;trim_price?:number;trail_or_breakeven_price?:number;breakout_hold_price?:number;action:string;warning?:string};
type Plan={equity:number|null;light:string;exposure_limit:number;reason:string;exposure?:number;cooldown?:number;candidates:{code:string;kind:string;shares:number;trigger:number[];hard_stop_price:number;abandon:string;buyability:string;target_reward_risk:number}[];positions:Holding[]};
type Metrics={total_return:number;fills:number;unfilled:number;fees_to_capital:number;statuses:Record<string,number>};
type Result={naive_metrics:Metrics;real_fill_metrics:Metrics;rating:string};
const pct=(v:number)=>(100*v).toFixed(2)+'%';
const empty={code:'',name:'',shares:100,available_shares:100,cost_price:1,entry_date:''};

export function ExecutionPlan({date,token}:{date:string;token:string|null}){
  const [mode,setMode]=useState('paper'),[plan,setPlan]=useState<Plan>(),[results,setResults]=useState<Record<string,Result>>({}),
    [error,setError]=useState(''),[revision,refresh]=useState(0),[form,setForm]=useState(empty);
  useEffect(()=>{
    const controller=new AbortController();
    async function load(){
      const get=async(path:string)=>{const r=await fetch('/api/cn/'+path,{signal:controller.signal});if(!r.ok)throw Error('读取失败 '+r.status);return r.json()};
      const [p,l]=await Promise.all([get('execution-plan?mode='+mode+(date?'&date='+date:'')),get('strategy-lab')]);
      setPlan(p);setResults(l.baseline.strategies);
    }
    setPlan(undefined);setError('');void load().catch(e=>{if(!controller.signal.aborted)setError(String(e))});
    return ()=>controller.abort();
  },[date,mode,revision]);
  async function write(id?:number){
    try{
      const response=await fetch('/api/cn/positions'+(id?'/'+id+'?mode='+mode:''),{method:id?'DELETE':'POST',headers:{'content-type':'application/json','x-api-token':token||''},body:id?undefined:JSON.stringify({...form,account_mode:mode})});
      if(!response.ok)throw Error('写入失败 '+response.status);
      setForm(empty);refresh(n=>n+1);
    }catch(e){setError(String(e))}
  }
  return <article className="execution-sheet">
    <header><h2>明日交易执行单</h2><select aria-label="账户模式" value={mode} onChange={e=>{setMode(e.target.value);setForm(empty)}}><option value="paper">模拟账户</option><option value="live">实盘账户</option></select></header>
    {error&&<p role="alert">{error}</p>}
    {plan&&<><p>总资产 ¥{plan.equity??'—'}　当前仓位 {pct(plan.exposure||0)}　冷静期 {plan.cooldown||0} 天　允许仓位 {pct(plan.exposure_limit)}　单票上限 45%　周期 {plan.light}</p>
    <section><h3>持仓止盈止损矩阵</h3>{!plan.positions.length&&<p>暂无持仓</p>}{plan.positions.map(p=><div key={p.id}><strong>{p.name} · {p.code}　{p.shares} 股</strong><p>竞价底线 {p.auction_line}　硬止损 {p.hard_stop_price}　现价 {p.current} / 成本 {p.cost_price}　减仓 {p.trim_price}　保本或跟踪 {p.trail_or_breakeven_price}　突破 {p.breakout_hold_price}</p><p>{p.warning} {p.action}</p>{token&&<><button onClick={()=>setForm(p)}>编辑</button><button onClick={()=>void write(p.id)}>清仓</button></>}</div>)}
    {token&&<form onSubmit={e=>{e.preventDefault();void write()}}>{Object.entries(empty).map(([key,v],i)=><label key={key}>{['代码','名称','持股数','可卖股数','成本价','建仓日'][i]}<input required type={key==='entry_date'?'date':typeof v==='number'?'number':'text'} step={key==='cost_price'?'.01':'1'} value={form[key as keyof typeof empty]} onChange={e=>setForm({...form,[key]:typeof v==='number'?Number(e.target.value):e.target.value})}/></label>)}<button>保存持仓</button></form>}</section>
    <section><h3>明日可执行候选池</h3><p>{plan.reason}</p>{plan.candidates.map(c=><div key={c.code}><strong>{c.code} · {({'auction_band':'09:25 竞价条件单','intraday_pullback':'盘中低吸承接','turnover_board':'换手回封'} as Record<string,string>)[c.kind]}</strong><p>{c.buyability}　{c.trigger.join('–')} 元　{c.shares} 股　止损 {c.hard_stop_price}　目标盈亏比 {c.target_reward_risk}</p><p>{c.abandon}</p></div>)}</section></>}
    <section><h3>真实撮合策略实验室</h3><div className="strategy-grid">{Object.entries(results).map(([id,r])=><div key={id}><strong>{id.replaceAll('_',' ')}</strong><p>理论 {pct(r.naive_metrics.total_return)}　真实 {pct(r.real_fill_metrics.total_return)}</p><small>成交率 {pct(r.real_fill_metrics.fills/Math.max(1,r.real_fill_metrics.fills+r.real_fill_metrics.unfilled))} · 成交 {r.real_fill_metrics.fills} 笔 · 一字未成交 {r.real_fill_metrics.statuses.UNFILLED_ONE_WORD||0} 笔 · 税费 {pct(r.real_fill_metrics.fees_to_capital)}</small><p>{r.rating}</p></div>)}</div></section>
  </article>
}
