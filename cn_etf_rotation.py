"""Weekly ETF rotation. Execute yesterday's targets at today's raw opening price."""
import json
import math
import subprocess
from pathlib import Path
from statistics import mean
from concurrent.futures import ThreadPoolExecutor
from cn_history_store import CACHE
from cn_real_fill_sim import RetailAccountProfile

ETF = "V2_ETF_MULTI_ASSET_ROTATION"
ASSETS = ("sh510300","sz159915","sh512100","sh510880","sh518880","sh513100","sh512480")


def history(symbol):
    prices = {}
    for year in range(2022,2027):
        start = "2022-10-01" if year==2022 else f"{year}-01-01"
        end = "2026-12-17" if year==2026 else f"{year}-12-31"
        for flag in ("", "qfq"):
            dest = CACHE/f"{symbol}-{year}-{flag or 'raw'}.json"
            if not dest.exists():
                url = f"https://ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,{start},{end},320,{flag}"
                blob = subprocess.check_output(["curl","-fsSL","--max-time","20",url])
                data=json.loads(blob)["data"][symbol]
                records=data.get(flag+"day", data.get("day"))
                if not records:
                    raise ValueError(f"Missing ETF prices for {symbol} {year}")
                dest.write_text(json.dumps(records))
            for day,opening,close,*_ in json.loads(dest.read_text()):
                if start<=day<=end:
                    prices.setdefault(day,{})[flag]=(float(opening),float(close))
    return prices


def load():
    with ThreadPoolExecutor(4) as pool:
        frames=dict(zip(ASSETS,pool.map(history,ASSETS)))
    days=sorted(frames[ASSETS[0]])
    for code,frame in frames.items():
        if set(frame)!=set(days) or any(set(r)!={"","qfq"} for r in frame.values()):
            raise ValueError(f"Incomplete raw/adjusted ETF calendar for {code}")
    if days[-1]!="2026-12-17":
        raise ValueError("Truncated ETF history")
    return days,frames


def simulate(data,period,mode,sleeve=False):
    from cn_walkforward_lab import metrics
    days,frames=data
    p=RetailAccountProfile(min_commission=5 if mode=="retail" else 0,
         commission_rate=0 if mode=="theory" else .00025,stamp_duty_sell=0)
    slip=0 if mode=="theory" else .001
    cash=p.initial_capital*(.8 if sleeve else 1)
    held={}
    results=[]
    fees=0
    curve=[]
    idle=[]
    equity=[cash]
    from cn_etf_actions import event_calendar
    events={c:event_calendar(days,frame) for c,frame in frames.items()}
    for i,day in enumerate(days):
        if not period[0]<=day<=period[1]:
            continue
        prior=days[i-1]
        def price(c):
            return frames[c][day][""][0]
        for c,pos in held.items():
            split,dividend=events[c].get(day,(1,0))
            cash+=pos[0]*dividend
            pos[1]-=pos[0]*dividend
            pos[0]*=split
        if i%5==0:
            scores={}
            for c,frame in frames.items():
                closes=[frame[d]["qfq"][1] for d in days[i-21:i]]
                if closes[-1]>mean(closes[-20:]):
                    scores[c]=math.log(closes[-1]/closes[0])
            targets=sorted(scores,key=lambda c:(-scores[c],c))[:1 if sleeve else 2]
            for c in list(held):
                if c not in targets:
                    qty,cost=held.pop(c)
                    proceeds=qty*round(price(c)*(1-slip),3)
                    fee=p.fee(proceeds,True)
                    cash+=proceeds-fee
                    fees+=fee
                    results.append(proceeds-fee-cost)
            budget=(.5625 if sleeve else .45)*(cash+sum(price(c)*pos[0] for c,pos in held.items()))
            for c in targets:
                if c in held:
                    continue
                px=round(price(c)*(1+slip),3)
                available=min(cash,budget)
                qty=int((available-p.fee(available))/(100*px))*100
                if qty<=0:
                    continue
                fee=p.fee(qty*px)
                cost=qty*px+fee
                held[c]=[qty,cost]
                cash-=cost
                fees+=fee
        idle.append(cash)
        equity.append(cash+sum(pos[0]*frames[c][day][""][1] for c,pos in held.items()))
        curve.append([day,round(equity[-1],2)])
    if sleeve:
        return equity,idle,results,fees,curve
    return dict(**metrics(equity,results,idle),fees=round(fees,2),curve=curve)


def publish():
    from cn_walkforward_lab import IS,HOLDOUT
    data=load()
    windows={"Untouched 2023":("2023-01-03","2023-12-29"),"IS":IS,"Holdout · V1-Informed":HOLDOUT}
    windows.update({str(y):(f"{y}-01-01",min(f"{y}-12-31",HOLDOUT[1])) for y in range(2024,2027)})
    out={k:{m:simulate(data,v,m) for m in ("retail","no_minimum","theory")} for k,v in windows.items()}
    out["rating"]="RESEARCH_ONLY"
    path=Path("docs/cn-backtest-v2-walkforward.json")
    report=json.loads(path.read_text())
    report["strategies"][ETF]=out
    import cn_etf_slow_trend as slow
    days,frames=data
    frames=dict(frames)
    frames[slow.BOND]=history(slow.BOND)
    if set(frames[slow.BOND])!=set(days):
        raise ValueError("Incomplete bond calendar")
    trial={label:{m:slow.simulate(days,frames,period,m) for m in ("retail","no_minimum","theory","stress_25bps")}
           for label,period in windows.items()}
    passed=all(v["retail"]["max_drawdown"]<.12 for v in trial.values()) and all(
        trial[label]["retail"]["total_return"]>(0 if label in ("Untouched 2023","IS","Holdout · V1-Informed") else -.05)
        for label in windows)
    trial["rating"]="CANDIDATE_READY" if passed else "RESEARCH_ONLY"
    report["strategies"][slow.NAME]=trial
    report["slow_rotation_notes"]="Prior close 40-day log return / 20-day daily volatility, MA20/60, every 15 sessions. Distinct non-bond targets; only sh511220 can occupy both sleeves. Unaffordable 100-unit lots remain cash. ETF ex-distributions approximated from changes in additive price offsets with split normalization."

    from cn_walkforward_lab import dataset,simulate as stock_sim,metrics
    from cn_strategies_v2 import AUC
    stocks=dataset(2023,HOLDOUT[1])
    older=dataset(2022,"2023-12-29")
    combo={}
    for label,period in windows.items():
        combo[label]={}
        for mode in ("retail","no_minimum","theory"):
            a=simulate(data,period,mode,True)
            b=stock_sim(older if label=="Untouched 2023" else stocks,period,[AUC],mode,sleeve=True)
            if [v[0] for v in a[4]]!=[v[0] for v in b[4]]:
                raise ValueError("Sleeve trading calendars differ")
            equity=[x+y for x,y in zip(a[0],b[0])]
            idle=[x+y for x,y in zip(a[1],b[1])]
            combo[label][mode]=dict(**metrics(equity,a[2]+b[2],idle),fees=round(a[3]+b[3],2),
                curve=[[v[0],round(e,2)] for v,e in zip(a[4],equity[1:])])
    combo["rating"]="RESEARCH_ONLY"
    report["strategies"]["V2_CORE_SATELLITE_PORTFOLIO"]=combo
    report["core_satellite_status"]="Diagnostic only. Fixed starting sleeves 80/20, one ETF and one stock maximum, initial ETF weight capped at 45% of account. No sleeve transfers."
    report["etf_source"]="Tencent raw and forward-adjusted daily bars, seven equity/gold ETFs. Residual cash earns zero in base results. Repo sensitivity credits 1.5%/252 per trading session on whole RMB 1000 amounts."
    report["stock_revision_status"]="2024-2026 沿用 2023 年末事前 300 股池。2023 与留出期曾用于前版审查。"
    path.write_text(json.dumps(report,ensure_ascii=False,separators=(",",":"))+"\n")
    path=Path("docs/cn-backtest-baseline.json")
    baseline=json.loads(path.read_text())
    summary=baseline["walkforward"]["summary"]
    for name,record in report["strategies"].items():
        def compact(k,m):
            return {key:v for key,v in record[k][m].items() if key!="curve"}
        summary.setdefault(name,dict(rating=record["rating"],sample=compact("IS","retail"),
            holdout=compact("Holdout · V1-Informed","retail"),waived=compact("Holdout · V1-Informed","no_minimum")))
        summary[name]["periods"]={k:compact(k,"retail") for k in windows}
    path.write_text(json.dumps(baseline,ensure_ascii=False,indent=2)+"\n")


if __name__=="__main__":
    publish()
