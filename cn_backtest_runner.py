"""Reproduce the baseline with python -m cn_backtest_runner."""
import json
import os
from datetime import datetime
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean
from cn_real_fill_sim import RetailAccount, RetailAccountProfile
from cn_strategies import STRATEGIES, candidate

CACHE = Path(tempfile.gettempdir()) / "cycle-spine-raw-300"
INDICES = ["sh000001", "sz399006", "sh000852"]


def eastmoney_history(symbol):
    secid = ("1." if symbol.startswith("sh") else "0.") + symbol[2:]
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=" + secid
           + "&klt=101&fqt=0&end=20500101&lmt=300&fields1=f1,f2&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61")
    raw = subprocess.check_output(["curl","-fsS","--max-time","4",url],stderr=subprocess.DEVNULL)
    rows = [r.split(",") for r in json.loads(raw)["data"]["klines"]]
    return [dict(date=b[0],open=float(b[1]),close=float(b[2]),high=float(b[3]),low=float(b[4]),
                 volume=float(b[5]),prev_close=float(a[2]),turnover_pct=float(b[10]))
            for a,b in zip(rows,rows[1:])]


def history(symbol):
    CACHE.mkdir(exist_ok=True)
    path = CACHE / (symbol + ".json")
    if path.exists() and datetime.fromtimestamp(path.stat().st_mtime).date()==datetime.now().date():
        return json.loads(path.read_text())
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
        return json.loads(path.read_text()) if path.exists() else []
    data = json.loads(payload)["data"]
    rows = data.get(symbol, {}).get("day", []) if isinstance(data, dict) else []
    bars = []
    for previous, row in zip(rows, rows[1:]):
        opening, close, high, low, volume = map(float, row[1:6])
        bars.append(dict(date=row[0], open=opening, close=close, high=high, low=low,
                         volume=volume, prev_close=float(previous[2]), turnover_pct=0))
    if bars:
        save_cache(path,bars)
    return bars


def save_cache(path,bars):
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as f:
        json.dump(bars,f)
    os.replace(f.name,path)


def simulate(data, dates, lights, strategy, naive):
    profile = RetailAccountProfile(min_commission=0, commission_rate=0, stamp_duty_sell=0,
                                   slippage_bps=0) if naive else RetailAccountProfile()
    account = RetailAccount(profile)
    counts = {}
    index = {code: {b["date"]: i for i, b in enumerate(rows)} for code, rows in data.items()}
    for day in dates:
        bars = {}
        held = set(account.positions)
        for code in held:
            i = index[code].get(day)
            if i is None:
                continue
            bar = data[code][i]
            if naive and bar["low"] <= account.positions[code]["stop"]:
                bar = dict(bar, high=float("inf"), low=0, open=account.positions[code]["stop"])
            account.exit_on_bar(code, day, bar)
        # Allocate the day’s buying power before its intraday exits.
        sold_today = bool(held.difference(account.positions))
        for code, rows in data.items():
            i = index[code].get(day)
            if i is None:
                continue
            bars[code] = rows[i]
            if code in held or sold_today:
                continue
            sig = candidate(code, rows[max(0,i-20):i], strategy, lights[day])
            if not sig:
                continue
            bar = rows[i]
            if naive:
                from cn_real_fill_sim import price_limits
                up = price_limits(code, bar["prev_close"])[1]
                # Conditional entry still requires a price touch in the frictionless arm.
                if ((sig["kind"] == "turnover_board" and bar["high"] < up)
                    or (sig["kind"] == "intraday_pullback" and bar["low"] > sig["target_price"])):
                    counts["UNFILLED_NO_TRIGGER"] = counts.get("UNFILLED_NO_TRIGGER",0)+1
                    continue
                price = sig.get("target_price", up if sig["kind"] == "turnover_board" else bar["open"])
                bar = dict(bar, open=price, low=0, high=max(price, bar["high"]), turnover_pct=100)
                sig = dict(kind="intraday_pullback", target_price=price)
            status = account.buy(code, day, bar, sig, .4 if lights[day]=="yellow" else .8)
            counts[status] = counts.get(status, 0) + 1
        account.close_session(bars)
        if naive:
            account.cooldown = account.losses = 0
    hist = account.equity_history
    ret = hist[-1] / hist[0]
    wins = [x for x in account.results if x>0]
    losses = [-x for x in account.results if x<0]
    return dict(total_return=ret-1, annualized=ret**(240/len(dates))-1,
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
        return mean(b["close"]*b["volume"] for b in rows) if len(rows)==20 else 0
    ranked = sorted(data,key=prior_liquidity,reverse=True)
    data = {s:data[s] for s in sorted(ranked[:180]) if prior_liquidity(s)>0}
    if len(data)<150 or len(dates)<240:
        raise RuntimeError("Insufficient history")
    report = dict(start=dates[0], end=dates[-1], sessions=len(dates), symbols=len(data), universe=list(data),
                  methodology="腾讯未复权日线。沪600、深000、创业300各取编号001至080，保留265根以上K线，按回测开始前20日均成交额选前180只。按代码顺序分配资金。三指数昨日收盘与20日均线投票。缺换手率按零处理。存续样本偏差、除权及历史ST状态未校正；结果仅为研究估计。",
                  strategies={})
    for strategy in STRATEGIES:
        naive, real = [simulate(data, dates, lights, strategy, flag) for flag in (True, False)]
        rating = "DISABLED_NEGATIVE_EV" if real["total_return"] < 0 else ("ACTIVE" if real["closed"] >= 30 and real["max_drawdown"] <= .15 else "WATCH")
        report["strategies"][strategy] = dict(naive_metrics=naive, real_fill_metrics=real, rating=rating)
    Path("docs/cn-backtest-baseline.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")


if __name__ == "__main__":
    main()
