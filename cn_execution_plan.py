"""Position ledger and nightly execution sheet."""
import argparse
import json
from math import ceil
from datetime import date as Date, timedelta
from dataclasses import asdict
from pathlib import Path
from statistics import mean
from cn_backtest_runner import history, CACHE
from cn_cycle_engine import build_cockpit_payload
from cn_hithink_client import cached_call, fetch_abnormal_monitor_list, fetch_limit_up_statistics
from cn_real_fill_sim import RetailAccountProfile, cents, price_limits
from cn_research import CNResearch
from cn_strategies import candidate

BASE = Path(__file__).resolve().parent


def lab():
    v3_path = BASE / "docs/cn-backtest-v3-fullmarket.json"
    v3_data = json.loads(v3_path.read_text(encoding="utf-8")) if v3_path.is_file() else None
    v4_path = BASE / "docs/cn-backtest-v4-capital.json"
    v4_data = json.loads(v4_path.read_text(encoding="utf-8")) if v4_path.is_file() else None
    return dict(
        profile=asdict(RetailAccountProfile()),
        baseline=json.loads((BASE / "docs/cn-backtest-baseline.json").read_text(encoding="utf-8")),
        v3_fullmarket=v3_data,
        v4_capital=v4_data,
    )


def ledger(store, mode, trades=False):
    table = "cn_trade_journal" if trades else "cn_positions"
    with store.db() as db:
        return [dict(row) for row in db.execute(
            f"SELECT * FROM {table} WHERE account_mode=? ORDER BY id DESC", (mode,))]


def risk(position, bars, equity):
    c = position["cost_price"]
    last = bars[-1]["close"]
    low = min(b["low"] for b in bars[-5:])
    high = max(b["high"] for b in bars[-5:])
    break_even = (c*position["shares"] + RetailAccountProfile().fee(c*position["shares"],sell=True)
                  + RetailAccountProfile().fee(c*position["shares"])) / position["shares"] / .9975
    weight = last * position["shares"] / equity
    peak = max([c]+[(b["close"] if b["date"]==position["entry_date"] else b["high"]) for b in bars if b["date"] >= position["entry_date"]])
    stop = cents(c*.95)
    floor = ceil(max(break_even,c*1.006)*100)/100
    return dict(**position, current=last, ma5=cents(mean(b["close"] for b in bars[-5:])),
                ma10=cents(mean(b["close"] for b in bars[-10:])), five_day_low=low, five_day_high=high,
                limit_up_closes=[b["close"] for b in bars[-10:] if b["close"]==price_limits(position["code"],b["prev_close"])[1]],
                pnl_pct=100*(last/c-1), weight=weight, warning="BREACHED_HARD_STOP" if last<=stop else "OVERWEIGHT" if weight>.45 else "",
                trim_shares_to_limit=min(position["shares"],max(0,100*ceil((position["shares"]-.45*equity/last)/100))),
                auction_line=cents(max(stop,last*.97)), hard_stop_price=stop, trim_price=cents((high+last)/2),
                breakeven_trigger_price=cents(c*1.05),breakeven_price=floor,
                trail_or_breakeven_price=max(floor,cents(peak*.95)) if peak>=1.1*c else floor if peak>=1.05*c else None,
                breakout_hold_price=cents(high+.01), action="已破硬止损，次日竞价或开盘按可卖股数退出" if last<=stop else "反抽减仓至单票上限" if weight>.45 else "跌破硬止损按可卖数量退出")


def cached_history(symbol):
    path=CACHE/(symbol+".json")
    return json.loads(path.read_text()) if path.exists() else []


def _annotate_regulatory_monitor(items, monitor_data, *, is_position=True):
    by_code = (monitor_data or {}).get("by_code") or {}
    monitored = []
    for item in items:
        rec = by_code.get(str(item.get("code") or ""))
        if rec:
            label = rec.get("monitor_label") or "重点监控"
            item["regulatory_monitor"] = dict(
                monitor_label=label,
                monitor_type=rec.get("monitor_type"),
                start_date_ms=rec.get("start_date_ms"),
                end_date_ms=rec.get("end_date_ms"),
            )
            monitored.append(item["code"])
            if is_position:
                if not item.get("warning"):
                    item["warning"] = "REGULATORY_MONITOR"
                item["action"] = f"{item.get('action', '')}【同花顺官方监管提示：{label}期】"
            else:
                item["abandon"] = f"{item.get('abandon', '')}【同花顺官方监管提示：{label}期，严防停牌/核查】"
        else:
            item["regulatory_monitor"] = None
    return monitored


def _fetch_hithink_enrichment(store, day, date_param, monitor_provider=None, stats_provider=None):
    recent_live = date_param is None and day and day >= (Date.today() - timedelta(days=3)).isoformat()
    mon_fn = monitor_provider or getattr(store, "hithink_monitor", None)
    stat_fn = stats_provider or getattr(store, "hithink_stats", None)
    monitor_data = None
    stats_data = None
    try:
        if mon_fn is not None:
            monitor_data = mon_fn()
        elif recent_live:
            monitor_data = cached_call(
                "abnormal_monitor_current",
                lambda: fetch_abnormal_monitor_list(timeout=3.0),
            )
    except Exception:
        monitor_data = None
    try:
        if stat_fn is not None:
            stats_data = stat_fn()
        elif recent_live:
            stats_data = cached_call(
                f"limit_up_stats_{day}",
                lambda: fetch_limit_up_statistics(date=day, timeout=3.0),
            )
    except Exception:
        stats_data = None
    stats_summary = None
    if isinstance(stats_data, dict):
        stats_summary = dict(
            trade_date=stats_data.get("trade_date"),
            seal_rate=stats_data.get("seal_rate"),
            open_stock_count=stats_data.get("open_stock_count"),
            limit_up_stock_count=stats_data.get("limit_up_stock_count"),
            touched_limit_up_stock_count=stats_data.get("touched_limit_up_stock_count"),
            exact_boards=stats_data.get("exact_boards"),
        )
    return monitor_data, stats_summary


def build_execution_plan(store, mode="paper", date=None, loader=cached_history, monitor_provider=None, stats_provider=None):
    if date:
        with store.db() as db:
            saved = db.execute("SELECT payload FROM cn_daily_plans WHERE account_mode=? AND date=?",(mode,date)).fetchone()
        if saved and json.loads(saved[0]).get("schema_version")==4:
            return json.loads(saved[0])
    loader = getattr(store,"execution_history",loader)
    cockpit = build_cockpit_payload(store,date)
    if "environment" not in cockpit:
        return dict(date=date, account_mode=mode, light="red", exposure_limit=0, equity=None, positions=[], candidates=[], reason=cockpit["error"])
    day = cockpit["date"]
    light = cockpit["environment"]["traffic_light"]
    positions = [p for p in ledger(store,mode) if p["entry_date"] <= day]
    rows = []
    equity = RetailAccountProfile().initial_capital
    trades = [t for t in ledger(store,mode,True) if t["trade_date"]<=day]
    equity += sum((t["pnl"] or 0)-(t["fee"] or 0) for t in trades)
    for p in positions:
        code = p["code"]
        bars = [b for b in loader(("bj" if code.startswith(("8","4","92")) else "sh" if code.startswith("6") else "sz")+code) if b["date"]<=day]
        if bars:
            equity += (bars[-1]["close"]-p["cost_price"])*p["shares"]
        rows.append((p,bars))
    exposure = {"green":.8,"yellow_green":.4,"yellow":.4}.get(light,0)
    held_value = sum(p["shares"] * b[-1]["close"] for p,b in rows if b)
    with store.db() as db:
        prior = [json.loads(r[0]) for r in db.execute(
            "SELECT payload FROM cn_daily_plans WHERE account_mode=? AND date<? ORDER BY date DESC LIMIT 20",(mode,day))]
    cooldown = max(0, (prior[0].get("cooldown",0)-1) if prior else 0)
    if not prior or not prior[0].get("cooldown"):
        if any(any(r.get("equity") and equity <= r["equity"]*(1-cut) for r in prior[:n-1])
               for n,cut in ((5,.03),(20,.05))):
            cooldown = 3
    if trades:
        net={}
        for trade in trades:
            d=trade["trade_date"]
            net[d]=net.get(d,0)+(trade["pnl"] or 0)-(trade["fee"] or 0)
        # Use the exchange session calendar for gaps and holiday expiry.
        first=Date.fromisoformat(min(net))
        value=RetailAccountProfile().initial_capital
        marks=[value]
        remaining=0
        while first<=Date.fromisoformat(day):
            d=first.isoformat()
            first+=timedelta(days=1)
            if d not in net and not store.calendar.session(d):
                continue
            value+=net.get(d,0)
            marks.append(value)
            if remaining:
                remaining-=1
            elif any(value<=max(marks[-n:])*(1-cut) for n,cut in ((5,.03),(20,.05))):
                remaining=3
        cooldown=max(cooldown,remaining)
    sales = sorted((t for t in trades if t["side"]=="sell"),key=lambda t:(t["trade_date"],t["id"]),reverse=True)
    factor = .5 if len(sales)>=2 and all((t["pnl"] or 0)-(t["fee"] or 0)<0 for t in sales[:2]) else 1
    profile = RetailAccountProfile()
    funds = min(equity * exposure * factor-held_value,equity*.45*factor)
    picks = []
    baseline = lab()["baseline"]
    active = [k for k,v in baseline["strategies"].items() if v["rating"]=="ACTIVE" or (mode=="paper" and v["rating"]=="WATCH")]
    reason = "未出现满足条件的信号"
    if not exposure or cooldown or not active or len(rows)>=2 or any(not b for p,b in rows):
        reason = ("冷静期只卖不买" if cooldown else "环境禁止开仓" if not exposure else
                  "当前无可启用策略，禁止开仓" if not active else "持仓额度已满或行情缺失")
    else:
        for prefix in ("sh600","sz000","sz300"):
            for number in range(1,81):
                symbol = prefix + str(number).zfill(3)
                code = symbol[2:]
                if code not in baseline["universe"]:
                    continue
                if code in {p["code"] for p,b in rows}:
                    continue
                bars = [b for b in loader(symbol) if b["date"]<=day]
                if not bars or bars[-1]["date"]!=day:
                    continue
                for strategy in active:
                    sig = candidate(code,bars,strategy,"green" if light=="green" else "yellow")
                    if not sig:
                        continue
                    close = bars[-1]["close"]
                    kind = sig["kind"]
                    lo,hi = ((cents(close*1.015),cents(close*1.06)) if kind=="auction_band" else
                             (sig["target_price"],)*2 if kind=="intraday_pullback" else (price_limits(code,close)[1],)*2)
                    price = cents(hi*1.0025)
                    size = int((funds-profile.fee(max(0,funds)))/price/100)*100
                    if size<100 or price>45:
                        continue
                    picks.append(dict(prior_return=close/bars[-1]["prev_close"]-1,watch_only=baseline["strategies"][strategy]["rating"]=="WATCH",code=code,strategy=strategy,kind=kind,trigger=[lo,hi],
                                shares=size,hard_stop_price=cents(price*.95),target_reward_risk=2,
                                buyability="条件成交",abandon="未触发、封死或可用资金不足即放弃"))
                    break
        picks=sorted(picks,key=lambda p:(p["prior_return"],p["code"]),reverse=True)[:4]
    research = baseline.get("walkforward", {})
    if (mode == "paper" and day == research.get("as_of") and exposure and not cooldown
            and len(rows)<2 and all(b for _,b in rows)):
        for item in sorted(research["candidates"],key=lambda x:-x["score"]):
            if research["summary"][item["strategy"]]["rating"]!="CANDIDATE_READY":
                continue
            code, sig = item["code"], item["signal"]
            if code in {p["code"] for p,_ in rows} or any(p["code"]==code for p in picks):
                continue
            close=item["close"]
            trigger=([sig["target_price"]]*2 if sig["kind"]=="intraday_pullback" else
                     [cents(close*(1+sig[k]/100)) for k in ("min_open_pct","max_open_pct")])
            price=cents(max(trigger)*1.0025)
            shares=int((funds-profile.fee(max(0,funds)))/price/100)*100
            if shares>=100 and price<=45:
                picks.append(dict(code=code,strategy=item["strategy"],watch_only=True,kind=sig["kind"],
                    trigger=trigger,shares=shares,hard_stop_price=cents(price*(.96 if item["family"]=="V2_OVERSOLD_MEAN_REVERT" else .935)),
                    target_reward_risk=None,buyability="待冻结后前瞻验证",abandon="跳空超出触发区间或盘口封死即放弃"))
    positions_out = [risk(p,b,equity) if b and equity>0 else dict(**p,action="行情或资产缺失") for p,b in rows]
    candidates_out = picks[:4]
    monitor_data, stats_summary = _fetch_hithink_enrichment(
        store, day, date, monitor_provider=monitor_provider, stats_provider=stats_provider
    )
    monitored_holdings = _annotate_regulatory_monitor(positions_out, monitor_data, is_position=True)
    monitored_candidates = _annotate_regulatory_monitor(candidates_out, monitor_data, is_position=False)
    plan = dict(
        schema_version=4,
        date=day,
        account_mode=mode,
        equity=cents(equity),
        light=light,
        exposure_limit=exposure*factor,
        exposure=held_value/equity if equity>0 else 0,
        cooldown=cooldown,
        positions=positions_out,
        candidates=candidates_out,
        reason="择一执行，按剩余额度复核" if picks else reason,
        hithink_official=dict(
            monitor_available=monitor_data is not None,
            monitor_total=monitor_data.get("total") if isinstance(monitor_data, dict) else None,
            monitored_holdings=monitored_holdings,
            monitored_candidates=monitored_candidates,
            limit_up_statistics=stats_summary,
        ),
    )
    return plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--format",choices=["json","markdown"],default="markdown")
    parser.add_argument("--mode",choices=["live","paper"],default="paper")
    args = parser.parse_args()
    store = CNResearch(BASE/"api_data/research/cn.sqlite3")
    plan = build_execution_plan(store,args.mode,loader=history)
    if plan["date"] and plan["equity"] is not None:
        with store.db() as db:
            db.execute("INSERT OR REPLACE INTO cn_daily_plans VALUES(?,?,?)",(args.mode,plan["date"],json.dumps(plan,ensure_ascii=False)))
    if args.format=="json":
        print(json.dumps(plan,ensure_ascii=False))
    else:
        print("# 明日交易执行单", plan["date"] or "暂无交易日")
        print("\n账户",args.mode,"· 权益",plan["equity"],"· 周期",plan["light"],
              "· 仓位上限",format(plan["exposure_limit"],".0%"),"· 冷静期",plan.get("cooldown",0),"天")
        print("\n## 持仓风控")
        for row in plan["positions"]:
            print("-",row["name"],row["action"],"竞价底线",row.get("auction_line","—"),
                  "硬止损",row.get("hard_stop_price","—"),"减仓",row.get("trim_price","—"),
                  "跟踪止盈",row.get("trail_or_breakeven_price","—"),"突破",row.get("breakout_hold_price","—"))
        print("\n## 条件候选",plan["reason"])
        for pick in plan["candidates"]:
            print("-",pick["code"],pick["kind"],pick["trigger"],pick["shares"],"股，止损",pick["hard_stop_price"],pick["abandon"])
