"""Reproduce the baseline with python -m cn_backtest_runner."""
import json
import os
from datetime import datetime
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean
from collections import Counter
from cn_real_fill_sim import RetailAccount, RetailAccountProfile, price_limits, queue_block
from cn_strategies import STRATEGIES, candidate

CACHE = Path(tempfile.gettempdir()) / "cycle-spine-raw-300"
INDICES = ["sh000001", "sz399006", "sh000852"]


def eastmoney_history(symbol):
    secid = ("1." if symbol.startswith("sh") else "0.") + symbol[2:]
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=" + secid
           + "&klt=101&fqt=0&end=20500101&lmt=300&fields1=f1,f2&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61")
    raw = subprocess.check_output(["curl","-fsS","--max-time","4",url],stderr=subprocess.DEVNULL)
    rows = [r.split(",") for r in json.loads(raw)["data"]["klines"]]
    return [dict(source="东财",date=b[0],open=float(b[1]),close=float(b[2]),high=float(b[3]),low=float(b[4]),
                 volume=float(b[5]),prev_close=float(a[2]),turnover_pct=float(b[10]))
            for a,b in zip(rows,rows[1:])]


def read_cache(path):
    rows=json.loads(path.read_text())
    legacy_tencent=rows and all("source" not in b and b.get("turnover_pct")==0 for b in rows)
    for bar in rows:
        if legacy_tencent:
            bar["turnover_pct"]=None
        bar.setdefault("source","腾讯" if bar.get("turnover_pct") is None else "东财")
    return rows


def history(symbol):
    CACHE.mkdir(exist_ok=True)
    path = CACHE / (symbol + ".json")
    if path.exists() and datetime.fromtimestamp(path.stat().st_mtime).date()==datetime.now().date():
        return read_cache(path)
    try:
        bars = eastmoney_history(symbol)
    except (ValueError, KeyError, TypeError, subprocess.CalledProcessError):
        bars = []
    if bars:
        save_cache(path,bars)
        return bars
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=" + symbol + ",day,,,300,"
    try:
        payload = subprocess.check_output(["curl", "-fsS", "--retry", "2", "--max-time", "15", url],stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        return read_cache(path) if path.exists() else []
    data = json.loads(payload)["data"]
    rows = data.get(symbol, {}).get("day", []) if isinstance(data, dict) else []
    bars = []
    for previous, row in zip(rows, rows[1:]):
        opening, close, high, low, volume = map(float, row[1:6])
        bars.append(dict(source="腾讯",date=row[0], open=opening, close=close, high=high, low=low,
                         volume=volume, prev_close=float(previous[2]), turnover_pct=None))
    if bars:
        save_cache(path,bars)
    return bars


def save_cache(path,bars):
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as f:
        json.dump(bars,f)
    os.replace(f.name,path)


def abnormal(code,bar):
    from cn_real_fill_sim import price_limits
    down,_=price_limits(code,bar["prev_close"],bar.get("st",False))
    return bar["open"] < down - .02*bar["prev_close"]


def simulate(data, dates, lights, strategy, naive):
    profile = RetailAccountProfile(min_commission=0, commission_rate=0, stamp_duty_sell=0,
                                   slippage_bps=0) if naive else RetailAccountProfile()
    account = RetailAccount(profile, frictionless=naive)
    market_touches = market_misses = 0
    guards = 0
    counts = {}
    index = {code: {b["date"]: i for i, b in enumerate(rows)} for code, rows in data.items()}
    for day in dates:
        signals = []
        bars = {}
        held = set(account.positions)
        for code in held:
            i = index[code].get(day)
            if i is None:
                continue
            bar = data[code][i]
            if abnormal(code,bar):
                guards += 1
                continue
            account.exit_on_bar(code, day, bar)
        # Allocate the day’s buying power before its intraday exits.
        sold_today = bool(held.difference(account.positions))
        for code, rows in data.items():
            i = index[code].get(day)
            if i is None:
                continue
            bars[code] = rows[i]
            sig = candidate(code, rows[max(0,i-20):i], strategy, lights[day])
            if not sig:
                continue
            bar = rows[i]
            if sig["kind"] in ("turnover_board","overnight_board") and not abnormal(code,bar):
                up=price_limits(code,bar["prev_close"],bar.get("st", False))[1]
                if bar["high"]>=up:
                    market_touches+=1
                    market_misses+=int(queue_block(bar,up,True) is not None)
            if code in held or sold_today:
                counts["UNFILLED_ACCOUNT"]=counts.get("UNFILLED_ACCOUNT",0)+1
                continue
            bar = rows[i]
            if abnormal(code,bar):
                guards += 1
                continue
            prior = rows[i-1]
            signals.append((prior["close"]/prior["prev_close"],code,bar,sig))
        for _,code,bar,sig in sorted(signals,reverse=True):
            status = account.buy(code, day, bar, sig, .4 if lights[day]=="yellow" else .8)
            counts[status] = counts.get(status, 0) + 1
        account.close_session(bars)
        if naive:
            account.cooldown = account.losses = 0
    hist = account.equity_history
    ret = hist[-1] / hist[0]
    wins = [x for x in account.results if x>0]
    losses = [-x for x in account.results if x<0]
    missed=sum(counts.get(k,0) for k in ("UNFILLED_ONE_WORD","UNFILLED_FAST_BOARD"))
    filled=counts.get("FILLED",0)
    skipped=counts.get("UNFILLED_ACCOUNT",0)
    eligible=sum(counts.values())-skipped
    return dict(market_board_touches=market_touches, market_queue_misses=market_misses,
                market_one_word_rate=market_misses/market_touches if market_touches else None,ex_dividend_guard=guards,account_skipped=skipped,
                trigger_rate=(eligible-counts.get("UNFILLED_NO_TRIGGER",0)-counts.get("UNFILLED_OUT_OF_BAND",0))/eligible if eligible else None,
                executable_fill_rate=filled/(filled+missed) if filled+missed else None,
                one_word_miss_rate=missed/(filled+missed) if filled+missed else None,total_return=ret-1, annualized=ret**(240/len(dates))-1,
                win_rate=len(wins)/len(account.results) if account.results else None,
                payoff_ratio=mean(wins)/mean(losses) if wins and losses else None,
                max_drawdown=max(1-v/max(hist[:i+1]) for i,v in enumerate(hist)),
                fills=counts.get("FILLED",0), closed=len(account.results),
                unfilled=sum(counts.values())-counts.get("FILLED",0), statuses=counts,
                fees_to_capital=account.fees/hist[0])


def main():
    symbols = [prefix + str(i).zfill(3) for prefix in ("sh600","sz000","sz300") for i in range(1,81)]
    with ThreadPoolExecutor(5) as pool:
        histories = dict(zip(INDICES+symbols, pool.map(history, INDICES+symbols)))
    indices = [histories.pop(code) for code in INDICES]
    today = datetime.now().date().isoformat()
    dates = [bar["date"] for bar in indices[0] if bar["date"] < today][-245:]
    lights = {}
    for day in dates:
        votes = 0
        for rows in indices:
            prior = [b["close"] for b in rows if b["date"] < day][-20:]
            votes += prior[-1] >= mean(prior)
        lights[day] = ("red","yellow","yellow","green")[votes]
    data = {s[2:]:rows for s,rows in histories.items() if len(rows)>=265}
    def prior_liquidity(code):
        rows = [b for b in data[code] if b["date"] < dates[0]][-20:]
        return mean(b["close"]*b["volume"] for b in rows) if len(rows)==20 and data[code][-1]["date"]>=dates[0] and (datetime.fromisoformat(dates[0])-datetime.fromisoformat(rows[-1]["date"])).days<=15 else 0
    ranked = sorted(data,key=prior_liquidity,reverse=True)
    data = {s:data[s] for s in sorted(ranked[:180]) if prior_liquidity(s)>0}
    if len(data)<150 or len(dates)<240:
        raise RuntimeError("Insufficient history")
    sources=Counter(b["source"] for rows in data.values() for b in rows if dates[0]<=b["date"]<=dates[-1])
    report = dict(start=dates[0], end=dates[-1], sessions=len(dates), symbols=len(data), universe=list(data),
                  methodology="未复权日线。沪600、深000、创业300各取编号001至080，保留265根以上K线，按回测开始前20日均成交额选前180只。按上一日涨幅降序分配资金。三指数昨日收盘与20日均线投票。缺换手率保留为空。存在存续偏差，未取得历史ST标识；疑似除权日跳过撮合，未计股息或调整持股数；结果仅为研究估计。",
                  caveats=dict(source="、".join(sorted(sources))+"未复权日线", source_bars=dict(sources),turnover_missing_rate=mean(b.get("turnover_pct") is None for rows in data.values() for b in rows if dates[0]<=b["date"]<=dates[-1]), board="无盘口，打板最高观察级"),strategies={})
    if report["caveats"]["turnover_missing_rate"]>.5:
        report["caveats"]["board"]="无盘口且换手数据缺失过半，打板最高仅观察级；排队受阻率为日线估计。"
    for strategy in STRATEGIES:
        naive, real = [simulate(data, dates, lights, strategy, flag) for flag in (True, False)]
        rating = "DISABLED_NEGATIVE_EV" if real["total_return"] < 0 else ("ACTIVE" if real["closed"] >= 30 and real["max_drawdown"] <= .15 else "WATCH")
        if strategy==STRATEGIES[3] and rating=="ACTIVE":
            rating="WATCH"
        if strategy=="S3_AUCTION_WEAK_TO_STRONG":
            rating="LEGACY_WATCH"
        report["strategies"][strategy] = dict(naive_metrics=naive, real_fill_metrics=real, rating=rating)
    Path("docs/cn-backtest-baseline.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")


if __name__ == "__main__":
    main()
