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
                url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,{start},{end},320,{flag}"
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


def simulate(data,period,mode):
    from cn_walkforward_lab import metrics
    days,frames=data
    p=RetailAccountProfile(min_commission=5 if mode=="retail" else 0,
         commission_rate=0 if mode=="theory" else .00025,stamp_duty_sell=0)
    slip=0 if mode=="theory" else .001
    cash=p.initial_capital
    held={}
    results=[]
    fees=0
    curve=[]
    idle=[]
    equity=[cash]
    for i,day in enumerate(days):
        if not period[0]<=day<=period[1]:
            continue
        prior=days[i-1]
        def price(c):
            return frames[c][day][""][0]
        for c,pos in held.items():
            raw=frames[c][day][""][0]/frames[c][prior][""][1]
            adj=frames[c][day]["qfq"][0]/frames[c][prior]["qfq"][1]
            if abs(adj/raw-1)>.001:
                pos[0]*=adj/raw
        if i%5==0:
            scores={}
            for c,frame in frames.items():
                closes=[frame[d]["qfq"][1] for d in days[i-21:i]]
                if closes[-1]>mean(closes[-20:]):
                    scores[c]=math.log(closes[-1]/closes[0])
            targets=sorted(scores,key=lambda c:(-scores[c],c))[:2]
            for c in list(held):
                if c not in targets:
                    qty,cost=held.pop(c)
                    proceeds=qty*round(price(c)*(1-slip),3)
                    fee=p.fee(proceeds,True)
                    cash+=proceeds-fee
                    fees+=fee
                    results.append(proceeds-fee-cost)
            budget=.45*(cash+sum(price(c)*pos[0] for c,pos in held.items()))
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
    report["core_satellite_status"]="IS ETF maximum drawdown exceeded 12%; prerequisite failed, no core-satellite allocation tested."
    report["etf_source"]="Tencent raw and forward-adjusted daily bars, seven equity/gold ETFs. Residual cash earns zero in base results. Repo sensitivity credits 1.5%/252 per trading session on whole RMB 1000 amounts."
    report["stock_revision_status"]="Stock figures from previous static universe protocol. Updated annual pools await source access."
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
