"""Offline evaluation. Freeze rules and the IS selection before evaluating holdouts."""
import json
import math
from collections import defaultdict
from pathlib import Path
from dataclasses import asdict
from statistics import mean
import pandas as pd
from cn_history_store import CACHE, FIELDS, load_job
from cn_real_fill_sim import RetailAccount, RetailAccountProfile, price_limits
from cn_strategies_v2 import FAMILIES, PORT, REV, regime, signals

INDICES = ("sh.000001","sz.399006","sh.000852")
IS = ("2024-01-02","2025-09-30")
HOLDOUT = ("2025-10-01","2026-12-17")


def frame(code, year, end):
    def read(fields, flag):
        _, rows = load_job((code,f"{year}-10-01",end,fields,flag),offline=True)
        df = pd.DataFrame(rows, columns=fields.split(",")).set_index("date")
        return df.apply(pd.to_numeric, errors="coerce")
    df = read(FIELDS,"3")
    df = df.loc[df.tradestatus.eq(1) & df.volume.gt(0)].copy()
    adj = read("date,close","2").close.reindex(df.index)
    if adj.isna().any():
        raise ValueError(f"Missing adjusted close {code}")
    df["adj"] = adj
    df["ma10"] = adj.rolling(10).mean()
    df["ma20"] = adj.rolling(20).mean()
    df["high20"] = (df.high*adj/df.close).shift().rolling(20).max()
    df["vol5"] = df.volume.shift().rolling(5).mean()
    df["turn5"] = df.turn.shift().rolling(5).mean()
    df["strength"] = adj.pct_change(20)
    df["deviation"] = adj/df.ma10-1
    df["daily"] = df.close/df.preclose-1
    df["st"] = df.isST.eq(1)
    if code not in INDICES:
        if df[["turn","isST","preclose"]].isna().any().any():
            raise ValueError(f"Incomplete trading fields {code}")
        board = pd.Series([c >= price_limits(code[3:],p,s)[1] for c,p,s in zip(df.close,df.preclose,df.st)],index=df.index)
        first = board & board.shift().rolling(5).max().eq(0)
        df["first_recent"] = first.shift().rolling(4).max().eq(1)
    return df


def dataset(year,end):
    codes = json.loads((CACHE/f"pool-{year}.json").read_text())
    indices = [frame(c,year,end) for c in INDICES]
    days = list(indices[0].index)
    all_rows = defaultdict(dict)
    orders = defaultdict(lambda: defaultdict(list))
    for c in codes:
        for row in frame(c,year,end).itertuples():
            all_rows[row.Index][c[3:]] = row
    lights = {}
    for day in days:
        ranked = sorted((r.strength,c,r) for c,r in all_rows[day].items() if math.isfinite(r.strength))
        if not ranked:
            continue
        votes = sum(day in f.index and f.at[day,"adj"] > f.at[day,"ma20"] for f in indices)
        light = regime(mean(r.adj>r.ma20 for _,_,r in ranked),votes)
        lights[day]=light
        for i,(_,c,r) in enumerate(ranked,1):
            for family,score,sig in signals(r,light,i/len(ranked)):
                orders[day][family].append((score,c,sig))
    return days,all_rows,orders,lights


def metrics(history,results,cash=None):
    peak = history[0]
    dd = 0
    for value in history:
        peak = max(value,peak)
        dd = max(dd,1-value/peak)
    wins = [x for x in results if x>0]
    losses = [-x for x in results if x<0]
    total = history[-1]/history[0]
    repo=sum(int(v//1000)*1000*.015/252 for v in (cash or []))
    return dict(win_rate=len(wins)/len(results) if results else None,
                avg_idle_cash_pct=mean(v/e for v,e in zip(cash,history[1:])) if cash else None,
                with_cash_repo=(history[-1]+repo)/history[0]-1, total_return=total-1,annualized=total**(252/(len(history)-1))-1,
                max_drawdown=dd,trades=len(results),payoff=mean(wins)/mean(losses) if wins and losses else None)


def simulate(data,period,families,mode,adaptive=False,sleeve=False):
    days,rows,orders,lights = data
    delisted=json.loads((CACHE/"delist-dates.json").read_text())
    if any("." not in key for key in delisted):
        raise ValueError("Rebuild delist-dates.json with qualified stock keys")
    profile = RetailAccountProfile(initial_capital=13751.15*(.2 if sleeve else 1),max_positions=1 if sleeve else 2,max_single_weight=1 if sleeve else .45,min_commission=5 if mode=="retail" else 0,
        slippage_bps=0 if mode=="theory" else 25,commission_rate=0 if mode=="theory" else .00025,
        stamp_duty_sell=0 if mode=="theory" else .0005)
    account = RetailAccount(profile,frictionless=mode=="theory")
    marks = []
    cash = []
    for i,day in enumerate(days):
        if not period[0]<=day<=period[1]:
            continue
        today = rows[day]
        prior = days[i-1]
        # Reserve start-of-session slots and cash. Intraday exits never fund opening orders.
        pending = [(score,c,sig,f) for f in families for score,c,sig in orders[prior][f]]
        held = list(account.positions)
        for c in held:
            pos = account.positions[c]
            key=("sh." if c.startswith("6") else "sz.")+c
            if key in delisted and delisted[key]<=day and c not in today:
                account.results.append(-pos["cost"])
                account.losses+=1
                del account.positions[c]
                continue
            if adaptive and lights.get(prior)=="red":
                pos["locked"]=True
            if c in today:
                ratio = today[c].preclose/pos["mark"]
                if abs(ratio-1)>1e-8:
                    # Total-return equivalent corporate action, explicitly reported as approximate.
                    for key in ("price","mark","stop"):
                        pos[key] *= ratio
                    pos["shares"] /= ratio
        def bar(r):
            return dict(open=r.open,high=r.high,low=r.low,close=r.close,prev_close=r.preclose,st=r.st,turnover_pct=r.turn)
        ranked = sorted(pending,key=lambda x:(-x[0],x[1],x[3]))
        reserved = set(held)
        for _,c,sig,f in ranked:
            if c in reserved or len(reserved)>=profile.max_positions:
                continue
            if c not in today or c not in rows[prior]:
                continue
            r=today[c]
            if r.open>45 or r.st:
                continue
            if sig["kind"]=="intraday_pullback":
                sig=dict(sig,target_price=sig["target_price"]*r.preclose/rows[prior][c].close)
            # Bound opening fills in advance. Reject potential fast boards conservatively.
            if r.open>=price_limits(c,r.preclose,r.st)[1]*.96 and mode!="theory":
                continue
            if sig["kind"]=="auction_band" and not sig["min_open_pct"]<=round((r.open/r.preclose-1)*100,6)<=sig["max_open_pct"]:
                continue
            reserved.add(c)
            if account.buy(c,day,bar(r),sig)=="FILLED":
                pos=account.positions[c]
                pos.update(stop=pos["price"]*(.96 if f==REV else .935),family=f,age=0)
        for c in held:
            if c in today:
                account.exit_on_bar(c,day,bar(today[c]))
        for c,pos in account.positions.items():
            if c not in today:
                continue
            r=today[c]
            pos["mark"]=r.close
            pos["age"]+=1
            if pos["family"]==REV:
                if pos["age"]>=5 or r.adj>=r.ma10:
                    pos["locked"]=True
            elif r.close>=pos["price"]*1.08 or pos["stop"]>=pos["price"]:
                pos["stop"]=max(pos["stop"],pos["price"]*1.007,r.ma10*r.close/r.adj)
        account.close_session({})
        cash.append(account.cash)
        marks.append([day,round(account.equity(),2)])
    if sleeve:
        return account.equity_history, cash, account.results, account.fees, marks
    return dict(**metrics(account.equity_history,account.results,cash),fees=round(account.fees,2),curve=marks)


def confirmed_delist(last_bar, delist_day, end):
    return last_bar < delist_day <= end


def repair_cached_delists(datasets):
    path=CACHE/"delist-dates.json"
    raw=json.loads(path.read_text())
    latest={}
    coverage={}
    for days,rows,_,_ in datasets:
        for day in days:
            for code in rows[day]:
                coverage[code]=max(coverage.get(code,""),days[-1])
                latest[code]=max(latest.get(code,""),day)
    cleaned={}
    for original,day in raw.items():
        code=original.split(".")[-1]
        key=("sh." if code.startswith("6") else "sz.")+code
        if "." in original and original!=key:
            continue
        if code in latest and confirmed_delist(latest[code],day,coverage[code]):
            cleaned[key]=day
    path.write_text(json.dumps(cleaned))


def main():
    data=dataset(2023,HOLDOUT[1])
    independent=dataset(2022,"2023-12-29")
    repair_cached_delists([independent,data])
    strategies={}
    selected=[]
    for f in FAMILIES:
        result=simulate(data,IS,[f],"retail")
        if result["total_return"]>0 and result["trades"]>=12 and (result["payoff"] or 0)>=1.5 and result["max_drawdown"]<=.12:
            selected.append(f)
    for f in (*FAMILIES,PORT):
        fs=selected if f==PORT else [f]
        out={}
        for label,period,ds in [("IS",IS,data),("Holdout · V1-Informed",HOLDOUT,data),("Untouched 2023",("2023-01-03","2023-12-29"),independent)]+[(str(y),(f"{y}-01-01",min(HOLDOUT[1],f"{y}-12-31")),data) for y in (2024,2025,2026)]:
            out[label]={m:simulate(ds,period,fs,m,adaptive=f==PORT) for m in ("retail","no_minimum","theory")}
        h=out["Holdout · V1-Informed"]["retail"]
        passed=h["annualized"]>=.12 and h["max_drawdown"]<=.12 and (h["payoff"] or 0)>=1.5 and h["trades"]>=12 and all(out[str(y)]["retail"]["max_drawdown"]<=.10 for y in (2023,2024,2025,2026) if str(y) in out)
        out["rating"]="CANDIDATE_READY" if passed and out["Untouched 2023"]["retail"]["max_drawdown"]<=.10 else "RESEARCH_ONLY"
        strategies[f]=out
    report=dict(source="BaoStock",universe="300 stocks ranked by prior December mean traded amount, last close <=45, at least 15 active days",selected=selected,strategies=strategies,
        limitations=["Ex-date holdings use total-return-equivalent shares. Daily bars approximate auction and queue fills.","Annual segments restart at initial capital.","Historical holdout informed by v1. ACTIVE_VERIFIED requires prospective validation."])
    report.update(profile=asdict(RetailAccountProfile()),windows={"IS":IS,"Holdout · V1-Informed":HOLDOUT},
                  pools={str(y):json.loads((CACHE/f"pool-{y}.json").read_text()) for y in (2022,2023)},
                  price_source="BaoStock daily flag 3 OHLC/preclose for fills, flag 2 close for relative signals",
                  ranking="IS positive return, >=12 closes, payoff >=1.5, max drawdown <=12%; ranked orders limited to free slots before next session")
    summary={}
    candidates=[]
    for f,out in strategies.items():
        def compact(label, mode="retail"):
            return {k:v for k,v in out[label][mode].items() if k!="curve"}
        summary[f]=dict(rating=out["rating"],sample=compact("IS"),holdout=compact("Holdout · V1-Informed"),
                        waived=compact("Holdout · V1-Informed","no_minimum"))
        if out["rating"]=="CANDIDATE_READY":
            for family in (selected if f==PORT else [f]):
                for score,code,signal in data[2][HOLDOUT[1]][family]:
                    close=data[1][HOLDOUT[1]][code].close
                    candidates.append(dict(code=code,strategy=f,family=family,signal=signal,close=close,score=score))
    baseline=Path("docs/cn-backtest-baseline.json")
    existing=json.loads(baseline.read_text())
    existing["walkforward"]=dict(as_of=HOLDOUT[1],summary=summary,candidates=candidates)
    existing["caveats"]["v2_universe"]="2024-2026 沿用 2023 年末事前 300 股池"
    report["limitations"].append(existing["caveats"]["v2_universe"])
    baseline.write_text(json.dumps(existing,ensure_ascii=False,indent=2)+"\n")
    Path("docs/cn-backtest-v2-walkforward.json").write_text(json.dumps(report,ensure_ascii=False,separators=(",",":"),allow_nan=False)+"\n")


if __name__=="__main__":
    main()
    from cn_etf_rotation import publish
    publish()
