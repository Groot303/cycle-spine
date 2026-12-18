"""v3 full-market (5,500+ stocks, 2021-2026) stock strategy & dual-track research lab.

Design discipline:
- Strict IS (2021-01-04 ~ 2024-12-31) vs OOS (2025-01-02 ~ 2026-12-17) separation.
  Strategy rules and dual-track stock selector are frozen strictly from domain logic + IS;
  OOS is evaluated once as a blind holdout.
- Raw unadjusted prices for matching, limit bands, turnover, and 100-share lots;
  Point-in-Time ex-date dividends/splits credited on ex-date with zero lookahead.
- Realistic retail judge: ¥13,751.15 capital, 100-share lots, max 2 stocks, <=45% single weight,
  <=¥45/share, min ¥5 commission + 0.025% + 0.05% sell stamp + 25 bps slippage both sides,
  T+1 lock, limit-down carry-over, one-word/fast-board rejection, stop-before-target ordering.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict
import json
import math
from pathlib import Path
from statistics import mean, stdev
from typing import Any

from cn_etf_actions import event_calendar
import cn_etf_rotation as etf_rot
import cn_etf_slow_trend as etf_slow
from cn_hithink_data import (
    CACHE_DIR,
    _import_duckdb,
    build_fullmarket_db,
    round_cents,
)
from cn_real_fill_sim import RetailAccountProfile

IS_WINDOW = ("2021-01-04", "2024-12-31")
OOS_WINDOW = ("2025-01-02", "2026-12-17")
FULL_WINDOW = ("2021-01-04", "2026-12-17")
ETF_COMMON_WINDOW = ("2023-01-03", "2026-12-17")
YEARS = (2021, 2022, 2023, 2024, 2025, 2026)

S_EMOTION = "V3_EMOTION_CAPACITY_LEADER"
S_ICE = "V3_ICE_POINT_VANGUARD"
S_SWING = "V3_CAPACITY_TREND_SWING"
S_PULLBACK = "V3_PULLBACK_CAPACITY"
S_DUAL = "V3_DUAL_TRACK_PORTFOLIO"

STOCK_STRATEGIES = (S_EMOTION, S_ICE, S_SWING, S_PULLBACK)

STRATEGY_LABELS = {
    S_EMOTION: "全市场情绪共振容量龙头",
    S_ICE: "全市场真实冰点破局先锋",
    S_SWING: "全市场容量趋势中军波段",
    S_PULLBACK: "全市场情绪绿灯缩量低吸",
    S_DUAL: "双轨组合（ETF双舱+绿灯个股狙击）",
    etf_slow.NAME: "ETF 双舱慢趋势（纯底仓对照）",
}

STRATEGY_DESCRIPTIONS = {
    S_EMOTION: "仅全市场情绪绿灯激活；从 5,500+ 股筛非一字、前日成交≥3亿、20日强度前2%、股价≤42元容量核心，次日竞价 +1.5%~+6.0% 介入，-6%硬止损/+8%保本/10日线+回撤跟踪。",
    S_ICE: "捕捉全市场真实冰点后次日修复窗口；筛非一字换手首板/1进2、成交≥1.5亿、站上20日线标的，次日竞价 0%~+5.5% 承接介入，-6%硬止损/+8%保本/5日时间止损。",
    S_SWING: "低频低摩擦容量中军波段；全市场非红灯且广度≥48%、量比≥0.85，筛20日均额≥5亿、20/60日强度前3%、多头排列放量突破或缩量回踩10日线标的，次日 -1.5%~+3.5% 介入，-7%硬止损/20日线趋势跟踪。",
    S_PULLBACK: "全市场情绪绿灯过滤下的放量首板/强势股缩量低吸；20日均额≥2.5亿、近期首板或强度前5%、缩量回踩10日线，次日盘中回踩低吸，-6%硬止损/+8%保本/10日线跟踪。",
    S_DUAL: "单账户 ¥13,751.15 统一实盘模拟：平时 100% 运行 ETF 双舱慢趋势（防守+进攻）；当全市场情绪绿灯且 IS 最优 V3 个股触发可执行信号时，开盘卖出进攻舱 ETF（保留防守舱）抽调≤45%仓位狙击个股，退出后再归位 ETF 进攻舱。",
}


def make_profile(mode: str, *, initial_capital: float = 13751.15, max_positions: int = 2) -> RetailAccountProfile:
    """Create account fee/slippage profile for ``retail``, ``no_minimum``, or ``theory``."""
    return RetailAccountProfile(
        initial_capital=initial_capital,
        lot_size=100,
        max_positions=max_positions,
        max_single_weight=0.45,
        max_price_per_share=45.0,
        min_commission=5.0 if mode == "retail" else 0.0,
        commission_rate=0.0 if mode == "theory" else 0.00025,
        stamp_duty_sell=0.0 if mode == "theory" else 0.0005,
        slippage_bps=0.0 if mode == "theory" else 25.0,
        cooldown_days=3,
    )


def reject_one_word_or_fast_board(bar: dict[str, Any]) -> str | None:
    """Conservative anti-cheating check for unfillable one-word or fast-board opens."""
    up = bar.get("up")
    if not up or up <= 0:
        return None
    o = bar["o"]
    l = bar["l"]
    if o >= up * 0.998 and l >= up * 0.998:
        return "UNFILLED_ONE_WORD"
    if o >= up * 0.96 and l >= o * 0.995:
        return "UNFILLED_FAST_BOARD"
    return None


def apply_ex_date_to_position(pos: dict[str, Any], bar: dict[str, Any]) -> float:
    """Apply Point-in-Time ex-dividend, bonus shares, and rights adjustment to a held position.

    Returns the net cash delta to add to the account's cash balance.
    """
    div_cash = float(bar.get("div_cash") or 0.0)
    bonus = float(bar.get("bonus") or 0.0)
    rights = float(bar.get("rights") or 0.0)
    prev_close = float(bar.get("prev_close") or 0.0)
    ref_exact = float(bar.get("ref_exact") or 0.0)
    if div_cash == 0.0 and bonus == 0.0 and rights == 0.0:
        return 0.0
    if prev_close <= 0 or ref_exact <= 0:
        return 0.0

    shares = pos["shares"]
    cash_delta = 0.0

    # 1) Cash dividend paid into account cash and credited against cost basis.
    if div_cash > 0:
        dividend_total = round_cents(shares * div_cash)
        cash_delta += dividend_total
        pos["cost"] = round_cents(pos["cost"] - dividend_total)

    # 2) Bonus / stock-split shares added Point-in-Time (odd fractional share settled in cash).
    if bonus > 0:
        exact_new = shares * (1.0 + bonus)
        new_shares = int(math.floor(exact_new + 1e-9))
        frac = exact_new - new_shares
        if frac > 1e-6:
            lieu = round_cents(frac * ref_exact)
            cash_delta += lieu
            pos["cost"] = round_cents(pos["cost"] - lieu)
        pos["shares"] = max(1, new_shares)

    # 3) Rare rights issue: credit theoretical ex-rights value in cash so equity stays continuous.
    if rights > 0:
        pre_value = shares * prev_close
        post_value = pos["shares"] * ref_exact + cash_delta
        rights_cash = round_cents(max(0.0, pre_value - post_value))
        if rights_cash > 0:
            cash_delta += rights_cash
            pos["cost"] = round_cents(pos["cost"] - rights_cash)

    # 4) Scale price reference anchors (entry price, peak, stop, take_profit) to ex-date raw space.
    ratio = ref_exact / prev_close
    pos["entry_price"] = round_cents(max(0.01, pos["entry_price"] * ratio))
    pos["peak"] = round_cents(max(0.01, pos["peak"] * ratio))
    pos["stop"] = round_cents(max(0.01, pos["stop"] * ratio))
    if pos.get("take_profit"):
        pos["take_profit"] = round_cents(max(0.01, pos["take_profit"] * ratio))
    pos["mark"] = ref_exact
    return round_cents(cash_delta)


def compute_metrics(
    equity_history: list[float],
    closed_pnls: list[float],
    idle_cash: list[float],
    *,
    fees: float = 0.0,
    unfilled_queue: int = 0,
    filled_count: int = 0,
    candidate_count: int = 0,
) -> dict[str, Any]:
    """Compute standardized strategy metrics including pure equity and +1.5% idle-cash repo."""
    start = equity_history[0]
    end = equity_history[-1]
    n_days = max(1, len(equity_history) - 1)
    peak = start
    max_dd = 0.0
    daily_rets: list[float] = []
    for i, val in enumerate(equity_history):
        if val > peak:
            peak = val
        if peak > 0:
            max_dd = max(max_dd, 1.0 - val / peak)
        if i > 0 and equity_history[i - 1] > 0:
            daily_rets.append(val / equity_history[i - 1] - 1.0)

    total_ratio = end / start if start > 0 else 1.0
    total_return = total_ratio - 1.0
    annualized = (total_ratio ** (252.0 / n_days) - 1.0) if total_ratio > 0 else -1.0

    repo_interest = sum(int(max(0.0, c) // 1000) * 1000.0 * 0.015 / 252.0 for c in idle_cash)
    repo_ratio = (end + repo_interest) / start if start > 0 else 1.0
    with_cash_repo = repo_ratio - 1.0
    with_cash_repo_annualized = (repo_ratio ** (252.0 / n_days) - 1.0) if repo_ratio > 0 else -1.0

    avg_idle_cash_pct = (
        mean(c / e for c, e in zip(idle_cash, equity_history[1:]) if e > 0)
        if idle_cash
        else 0.0
    )

    wins = [x for x in closed_pnls if x > 0]
    losses = [-x for x in closed_pnls if x < 0]
    win_rate = (len(wins) / len(closed_pnls)) if closed_pnls else None
    payoff = (mean(wins) / mean(losses)) if (wins and losses) else None

    if len(daily_rets) >= 2:
        vol = stdev(daily_rets)
        sharpe = (mean(daily_rets) / vol * math.sqrt(252.0)) if vol > 1e-10 else 0.0
    else:
        sharpe = 0.0

    return {
        "total_return": round(total_return, 6),
        "annualized": round(annualized, 6),
        "with_cash_repo": round(with_cash_repo, 6),
        "with_cash_repo_annualized": round(with_cash_repo_annualized, 6),
        "avg_idle_cash_pct": round(avg_idle_cash_pct, 6),
        "max_drawdown": round(max_dd, 6),
        "sharpe": round(sharpe, 4),
        "trades": len(closed_pnls),
        "win_rate": round(win_rate, 6) if win_rate is not None else None,
        "payoff": round(payoff, 4) if payoff is not None else None,
        "fees": round(fees, 2),
        "fees_to_capital": round(fees / start, 6) if start > 0 else 0.0,
        "filled_count": filled_count,
        "candidate_count": candidate_count,
        "unfilled_one_word_fast_board": unfilled_queue,
        "trading_days": n_days,
    }


def evaluate_promotion_gate(strategy_report: dict[str, Any]) -> dict[str, Any]:
    """Strict non-negotiable promotion gate for CANDIDATE_READY (paper-only, never live)."""
    is_m = strategy_report["IS"]["retail"]
    oos_m = strategy_report["OOS"]["retail"]
    yearly = {str(y): strategy_report[str(y)]["retail"] for y in YEARS if str(y) in strategy_report}

    checks = {
        "is_positive": is_m["total_return"] > 0.0,
        "oos_annualized_ge_12pct": oos_m["annualized"] >= 0.12,
        "oos_max_dd_le_12pct": oos_m["max_drawdown"] <= 0.12,
        "oos_payoff_ge_1_6": (oos_m["payoff"] or 0.0) >= 1.6,
        "oos_trades_ge_12": oos_m["trades"] >= 12,
        "no_catastrophic_year_worse_than_neg10pct": all(
            m["total_return"] >= -0.10 for m in yearly.values()
        ),
    }
    passed = all(checks.values())
    return {
        "rating": "CANDIDATE_READY" if passed else "RESEARCH_ONLY",
        "paper_eligible": passed,
        "live_eligible": False,
        "checks": checks,
    }


def _fee_breakeven_price(pos: dict[str, Any], profile: RetailAccountProfile) -> float:
    """Minimum raw exit price needed to cover remaining cost basis, sell fee, and exit slippage."""
    shares = pos["shares"]
    if shares <= 0:
        return pos["entry_price"]
    est_exit_fee = profile.fee(max(0.0, pos["cost"]) * 1.01, sell=True)
    slip_mult = max(0.5, 1.0 - profile.slippage_bps / 10000.0)
    floor = (max(0.0, pos["cost"]) + est_exit_fee) / shares / slip_mult
    return round_cents(max(pos["entry_price"] * 1.006, floor) + 0.01)


def _raw_ma(bar: dict[str, Any], ma_key: str) -> float:
    """Convert Point-in-Time adjusted moving average back to today's raw price space."""
    idx = bar.get("idx") or 0.0
    ma_val = bar.get(ma_key) or 0.0
    if idx <= 0 or ma_val <= 0:
        return 0.0
    return round_cents(ma_val * bar["c"] / idx)


def simulate_stock_strategy(
    days: list[str],
    bars_by_day: dict[str, dict[str, dict[str, Any]]],
    signals_by_day: dict[str, list[dict[str, Any]]],
    sentiment_by_day: dict[str, dict[str, Any]],
    period: tuple[str, str],
    strategy: str,
    mode: str,
    *,
    return_curve: bool = False,
) -> dict[str, Any]:
    """Run strict daily-bar retail simulation for a single stock strategy over ``period``."""
    profile = make_profile(mode)
    frictionless = mode == "theory"
    cash = profile.initial_capital
    positions: dict[str, dict[str, Any]] = {}
    equity_history = [cash]
    idle_cash: list[float] = []
    closed_pnls: list[float] = []
    curve: list[list[Any]] = []
    fees = 0.0
    cooldown = 0
    consec_losses = 0
    unfilled_queue = 0
    filled_count = 0
    candidate_count = 0

    def current_equity() -> float:
        return cash + sum(p["shares"] * p["mark"] for p in positions.values())

    for i, day in enumerate(days):
        if day < period[0] or day > period[1]:
            continue
        prior_day = days[i - 1] if i > 0 else None
        today_bars = bars_by_day.get(day, {})
        prior_bars = bars_by_day.get(prior_day, {}) if prior_day else {}

        # 1) Apply Point-in-Time ex-date corporate actions BEFORE any trading decisions.
        held_codes = list(positions.keys())
        for code in held_codes:
            if code in today_bars:
                cash = round_cents(cash + apply_ex_date_to_position(positions[code], today_bars[code]))

        # 2) Reserve start-of-session slots & cash; intraday exits never fund opening orders.
        reserved = set(held_codes)
        start_equity = current_equity()
        loss_factor = 0.5 if consec_losses >= 2 else 1.0
        max_exposure = 0.90

        pending_signals = signals_by_day.get(prior_day, []) if prior_day else []
        for sig in pending_signals:
            if cooldown > 0 or len(reserved) >= profile.max_positions:
                break
            code = sig["thscode"]
            if code in reserved or code not in today_bars or code not in prior_bars:
                continue
            bar = today_bars[code]
            ref = bar.get("ref_exact") or bar.get("prev_close") or 0.0
            up = bar.get("up") or 0.0
            dn = bar.get("dn") or 0.0
            if ref <= 0 or up <= 0:
                continue
            candidate_count += 1

            # Anti-cheating one-word / fast-board filter (skipped only in frictionless theory mode).
            if not frictionless:
                blocked = reject_one_word_or_fast_board(bar)
                if blocked:
                    unfilled_queue += 1
                    continue

            kind = sig["kind"]
            if kind == "auction_band":
                open_pct = (bar["o"] / ref - 1.0) * 100.0
                if not (sig["min_open_pct"] <= open_pct <= sig["max_open_pct"]):
                    continue
                raw_entry = bar["o"]
            elif kind == "intraday_pullback":
                # Scale prior-day raw target price by ex-date ratio if today is ex-date.
                ex_ratio = ref / prior_bars[code]["c"] if prior_bars[code]["c"] > 0 else 1.0
                target_px = round_cents(sig["target_price"] * ex_ratio)
                if bar["l"] > target_px:
                    continue
                if not frictionless and bar["h"] <= dn * 1.002:
                    continue
                raw_entry = min(bar["o"], target_px)
            else:
                continue

            fill_px = min(up, round_cents(raw_entry * (1.0 + profile.slippage_bps / 10000.0)))
            if fill_px > profile.max_price_per_share or fill_px <= 0:
                continue

            held_val = start_equity - cash
            avail_budget = min(
                start_equity * profile.max_single_weight * loss_factor,
                cash,
                max(0.0, start_equity * max_exposure * loss_factor - held_val),
            )
            shares = int(avail_budget / fill_px / profile.lot_size) * profile.lot_size
            while shares > 0 and (shares * fill_px + profile.fee(shares * fill_px) > avail_budget + 1e-6):
                shares -= profile.lot_size
            if shares <= 0:
                continue

            amount = round_cents(shares * fill_px)
            fee = profile.fee(amount, sell=False)
            cash = round_cents(cash - amount - fee)
            fees += fee
            filled_count += 1
            reserved.add(code)

            stop_pct = 0.93 if strategy == S_SWING else 0.94
            positions[code] = {
                "entry_day": day,
                "shares": shares,
                "entry_price": fill_px,
                "mark": fill_px,
                "peak": fill_px,
                "cost": round_cents(amount + fee),
                "stop": round_cents(fill_px * stop_pct),
                "take_profit": None,
                "exit_pending": False,
                "age": 0,
            }

        # 3) Intraday exits on previously held positions (strict T+1 lock & stop-before-target).
        for code in held_codes:
            if code not in positions or code not in today_bars:
                continue
            pos = positions[code]
            if day <= pos["entry_day"]:
                continue
            bar = today_bars[code]
            dn = bar.get("dn") or 0.01

            # Determine whether an exit triggers today (pessimistic: stop checked BEFORE take_profit).
            trigger_raw: float | None = None
            if pos["exit_pending"]:
                trigger_raw = bar["o"]
            elif bar["l"] <= pos["stop"]:
                trigger_raw = min(bar["o"], pos["stop"])
            elif pos.get("take_profit") and bar["h"] >= pos["take_profit"]:
                trigger_raw = max(bar["o"], pos["take_profit"])

            if trigger_raw is None:
                continue

            # Locked limit-down cannot be sold in real retail execution; carry over to next session.
            if not frictionless and bar["o"] <= dn * 1.002 and bar["h"] <= dn * 1.002:
                pos["exit_pending"] = True
                continue

            exit_px = round_cents(trigger_raw * (1.0 - profile.slippage_bps / 10000.0))
            if not frictionless:
                exit_px = max(dn, exit_px)
            exit_px = max(0.01, exit_px)
            proceeds = round_cents(exit_px * pos["shares"])
            fee = profile.fee(proceeds, sell=True)
            pnl = round_cents(proceeds - fee - pos["cost"])
            cash = round_cents(cash + proceeds - fee)
            fees += fee
            closed_pnls.append(pnl)
            consec_losses = consec_losses + 1 if pnl < 0 else 0
            del positions[code]

        # 4) End-of-session marking and stop ratcheting (strictly for next session).
        day_light = (sentiment_by_day.get(day) or {}).get("light", "yellow")
        for code, pos in positions.items():
            if code not in today_bars:
                continue
            bar = today_bars[code]
            pos["mark"] = bar["c"]
            pos["age"] += 1
            # Never use buy-day intraday high to ratchet stops (could precede fill).
            day_peak = bar["c"] if day == pos["entry_day"] else bar["h"]
            if day_peak > pos["peak"]:
                pos["peak"] = day_peak

            raw_ma10 = _raw_ma(bar, "ma10")
            raw_ma20 = _raw_ma(bar, "ma20")
            be_trigger = 1.10 if strategy == S_SWING else 1.08

            if pos["peak"] >= pos["entry_price"] * be_trigger:
                be_px = _fee_breakeven_price(pos, profile)
                pos["stop"] = max(pos["stop"], be_px)
                if strategy == S_SWING:
                    trail = max(raw_ma20, round_cents(pos["peak"] * 0.90))
                    pos["stop"] = max(pos["stop"], trail)
                elif strategy == S_EMOTION:
                    trail = max(raw_ma10, round_cents(pos["peak"] * 0.92))
                    pos["stop"] = max(pos["stop"], trail)
                elif strategy == S_ICE:
                    if pos["peak"] >= pos["entry_price"] * 1.15:
                        trail = max(raw_ma10, round_cents(pos["peak"] * 0.93))
                        pos["stop"] = max(pos["stop"], trail)
                elif strategy == S_PULLBACK:
                    trail = max(raw_ma10, round_cents(pos["peak"] * 0.93))
                    pos["stop"] = max(pos["stop"], trail)

            # Strategy-specific close-of-day exit triggers for next session open.
            if strategy == S_SWING:
                if pos["age"] >= 3 and raw_ma20 > 0 and bar["c"] < raw_ma20:
                    pos["exit_pending"] = True
            elif strategy == S_ICE:
                if pos["age"] >= 5 and bar["c"] < pos["entry_price"] * 1.03:
                    pos["exit_pending"] = True
            elif strategy == S_PULLBACK:
                if pos["age"] >= 5 and raw_ma10 > 0 and bar["c"] < raw_ma10:
                    pos["exit_pending"] = True
            elif strategy == S_EMOTION:
                if pos["age"] >= 2 and raw_ma10 > 0 and bar["c"] < raw_ma10 and (
                    day_light == "red" or bar["c"] > pos["entry_price"]
                ):
                    pos["exit_pending"] = True

        eq = round_cents(current_equity())
        equity_history.append(eq)
        idle_cash.append(cash)
        if return_curve:
            curve.append([day, eq])

        if cooldown > 0:
            cooldown -= 1
        elif any(
            eq <= max(equity_history[-win:]) * (1.0 - cut)
            for win, cut in ((5, 0.04), (20, 0.06))
        ):
            cooldown = profile.cooldown_days

    res = compute_metrics(
        equity_history,
        closed_pnls,
        idle_cash,
        fees=fees,
        unfilled_queue=unfilled_queue,
        filled_count=filled_count,
        candidate_count=candidate_count,
    )
    if return_curve:
        res["curve"] = curve
    return res


def simulate_etf_only(
    etf_days: list[str],
    etf_frames: dict[str, dict[str, Any]],
    period: tuple[str, str],
    mode: str,
) -> dict[str, Any]:
    """Standalone ETF two-sleeve slow trend simulation matching ``cn_etf_slow_trend.py``."""
    fee_fn = RetailAccountProfile(
        min_commission=5.0 if mode == "retail" else 0.0,
        commission_rate=0.0 if mode == "theory" else 0.00025,
        stamp_duty_sell=0.0,
    ).fee
    slip = 0.0 if mode == "theory" else 0.001
    cash = 13751.15
    equity = [cash]
    idle: list[float] = []
    closed: list[float] = []
    held: dict[str, list[float]] = {}
    prev: tuple[str | None, str | None] = (None, None)
    attack_basis: float | None = None
    fees = 0.0
    events = {c: event_calendar(etf_days, etf_frames[c]) for c in (*etf_slow.ATTACK, etf_slow.BOND)}
    for i, day in enumerate(etf_days):
        if not (period[0] <= day <= period[1]):
            continue
        desired = prev
        if i >= 60 and i % 15 == 0:
            features = {
                c: etf_slow.indicators([etf_frames[c][d]["qfq"][1] for d in etf_days[i - 60 : i]])
                for c in (*etf_slow.ATTACK, etf_slow.BOND)
            }
            desired = etf_slow.targets(features)
        elif attack_basis and prev[1] and prev[1] != etf_slow.BOND:
            series = [etf_frames[prev[1]][d]["qfq"][1] for d in etf_days[i - 60 : i]]
            if series[-1] < mean(series) and series[-1] < attack_basis * 0.94:
                desired = (prev[0], etf_slow.BOND)
        for c, pos in held.items():
            split, dividend = events[c].get(day, (1, 0))
            cash += pos[0] * dividend
            pos[1] -= pos[0] * dividend
            pos[0] *= split
        if desired != prev:
            counts = Counter(desired)
            previous = Counter(prev)
            value = cash + sum(qty * etf_frames[c][day][""][0] for c, (qty, _) in held.items())
            for c in sorted(set(held) | set(desired), key=lambda x: counts[x] - previous[x]):
                if c is None or counts[c] == previous[c]:
                    continue
                opening = etf_frames[c][day][""][0]
                buy = counts[c] > previous[c]
                px = round(opening * (1.0 + slip if buy else 1.0 - slip), 3)
                qty, cost = held.get(c, [0.0, 0.0])
                budget = value * counts[c] / 2.0
                target = max(0, math.floor((budget - fee_fn(budget)) / (px * 100.0)) * 100)
                delta = target - int(qty)
                if buy:
                    delta = min(delta, max(0, math.floor((cash - fee_fn(cash)) / (px * 100.0)) * 100))
                if not delta or (delta > 0) != buy:
                    continue
                charge = fee_fn(abs(delta) * px)
                fees += charge
                cash -= delta * px + charge
                if delta < 0:
                    closed.append(-delta * (px - cost / qty) - charge)
                    cost *= target / qty
                else:
                    cost += delta * px + charge
                if int(qty) + delta:
                    held[c] = [int(qty) + delta, cost]
                else:
                    held.pop(c, None)
            if desired[1] != prev[1]:
                attack_basis = (
                    etf_frames[desired[1]][day]["qfq"][0] * (1.0 + slip)
                    if desired[1] in held
                    else None
                )
            prev = desired
        idle.append(cash)
        equity.append(cash + sum(qty * etf_frames[c][day][""][1] for c, (qty, _) in held.items()))
    return compute_metrics(equity, closed, idle, fees=fees)


def simulate_dual_track_portfolio(
    etf_days: list[str],
    etf_frames: dict[str, dict[str, Any]],
    stock_bars_by_day: dict[str, dict[str, dict[str, Any]]],
    stock_signals_by_day: dict[str, list[dict[str, Any]]],
    sentiment_by_day: dict[str, dict[str, Any]],
    period: tuple[str, str],
    sniper_strategy: str,
    mode: str,
) -> dict[str, Any]:
    """Unified ¥13,751.15 dual-track portfolio: ETF two-sleeve base + green-light stock sniper.

    - Normally 100% deployed in ETF two-sleeve slow trend (defense 50% + attack 50%).
    - When full-market sentiment is green on day T and the IS-selected best V3 stock strategy
      produces an auction-executable candidate at T+1 open (with open < up*0.96, zero lookahead),
      liquidates the attack ETF sleeve at T+1 open (keeping defense sleeve intact) and allocates
      up to 45% of account equity into the sniper stock.
    - When the sniper stock exits, the next session re-deploys cash back into the ETF attack sleeve.
    """
    stock_profile = make_profile(mode, max_positions=1)
    etf_fee = RetailAccountProfile(
        min_commission=5.0 if mode == "retail" else 0.0,
        commission_rate=0.0 if mode == "theory" else 0.00025,
        stamp_duty_sell=0.0,
    ).fee
    etf_slip = 0.0 if mode == "theory" else 0.001
    frictionless = mode == "theory"

    etf_events = {c: event_calendar(etf_days, etf_frames[c]) for c in (*etf_slow.ATTACK, etf_slow.BOND)}

    cash = stock_profile.initial_capital
    etf_held: dict[str, list[float]] = {}  # code -> [qty, cost]
    etf_prev: tuple[str | None, str | None] = (None, None)
    full_etf_desired: tuple[str | None, str | None] = (None, None)
    attack_basis: float | None = None
    stock_pos: dict[str, Any] | None = None

    equity_history = [cash]
    idle_cash: list[float] = []
    closed_pnls: list[float] = []
    fees = 0.0
    sniper_trades = 0
    etf_trades = 0
    unfilled_queue = 0
    filled_count = 0
    candidate_count = 0
    need_attack_redeploy = False

    def mark_equity(day: str, use_open: bool = False) -> float:
        idx_px = 0 if use_open else 1
        etf_val = sum(qty * etf_frames[c][day][""][idx_px] for c, (qty, _) in etf_held.items())
        stk_val = (stock_pos["shares"] * stock_pos["mark"]) if stock_pos else 0.0
        return cash + etf_val + stk_val

    def rebalance_etfs(day: str, desired_slots: tuple[str | None, str | None]) -> None:
        nonlocal cash, fees, etf_trades, etf_prev, attack_basis
        counts = Counter(c for c in desired_slots if c is not None)
        previous = Counter(c for c in etf_prev if c is not None)
        value = mark_equity(day, use_open=True)
        for c in sorted(set(etf_held) | set(counts), key=lambda x: counts[x] - previous[x]):
            if counts[c] == previous[c]:
                continue
            opening = etf_frames[c][day][""][0]
            buy = counts[c] > previous[c]
            px = round(opening * (1.0 + etf_slip if buy else 1.0 - etf_slip), 3)
            qty, cost = etf_held.get(c, [0.0, 0.0])
            budget = value * counts[c] / 2.0
            target = 0 if counts[c] == 0 else max(0, math.floor((budget - etf_fee(budget)) / (px * 100.0)) * 100)
            delta = target - int(qty)
            if buy:
                delta = min(delta, max(0, math.floor((cash - etf_fee(cash)) / (px * 100.0)) * 100))
            if not delta or (delta > 0) != buy:
                continue
            charge = etf_fee(abs(delta) * px)
            fees += charge
            cash -= delta * px + charge
            if delta < 0:
                closed_pnls.append(-delta * (px - cost / qty) - charge)
                etf_trades += 1
                new_qty = int(qty) + delta
                cost = cost * (new_qty / qty) if new_qty > 0 else 0.0
            else:
                cost += delta * px + charge
            new_qty = int(qty) + delta
            if new_qty > 0:
                etf_held[c] = [new_qty, cost]
            else:
                etf_held.pop(c, None)
        if desired_slots[1] != etf_prev[1]:
            attack_basis = (
                etf_frames[desired_slots[1]][day]["qfq"][0] * (1.0 + etf_slip)
                if desired_slots[1] and desired_slots[1] in etf_held
                else None
            )
        etf_prev = desired_slots

    for i, day in enumerate(etf_days):
        if day < period[0] or day > period[1]:
            continue
        prior_day = etf_days[i - 1] if i > 0 else None
        today_stk = stock_bars_by_day.get(day, {})
        prior_stk = stock_bars_by_day.get(prior_day, {}) if prior_day else {}

        # 1) Apply ETF corporate actions & held stock ex-date adjustments.
        for c, pos in etf_held.items():
            split, dividend = etf_events[c].get(day, (1, 0))
            cash += pos[0] * dividend
            pos[1] -= pos[0] * dividend
            pos[0] *= split
        if stock_pos and stock_pos["code"] in today_stk:
            cash += apply_ex_date_to_position(stock_pos, today_stk[stock_pos["code"]])

        # 2) Track full two-sleeve ETF target separately from currently deployed etf_prev.
        if i >= 60 and i % 15 == 0:
            features = {
                c: etf_slow.indicators([etf_frames[c][d]["qfq"][1] for d in etf_days[i - 60 : i]])
                for c in (*etf_slow.ATTACK, etf_slow.BOND)
            }
            full_etf_desired = etf_slow.targets(features)
        elif (
            attack_basis
            and stock_pos is None
            and full_etf_desired[1]
            and etf_prev[1] == full_etf_desired[1]
            and full_etf_desired[1] != etf_slow.BOND
        ):
            series = [etf_frames[full_etf_desired[1]][d]["qfq"][1] for d in etf_days[i - 60 : i]]
            if series[-1] < mean(series) and series[-1] < attack_basis * 0.94:
                full_etf_desired = (full_etf_desired[0], etf_slow.BOND)

        # 3) Check if a green-light stock sniper triggers at T+1 open (strictly using 09:25 open info).
        sniper_candidate = None
        prior_light = (sentiment_by_day.get(prior_day) or {}).get("light") if prior_day else None
        if stock_pos is None and prior_light == "green" and prior_day:
            for sig in stock_signals_by_day.get(prior_day, []):
                code = sig["thscode"]
                if code not in today_stk or code not in prior_stk:
                    continue
                bar = today_stk[code]
                ref = bar.get("ref_exact") or bar.get("prev_close") or 0.0
                up = bar.get("up") or 0.0
                if ref <= 0 or up <= 0:
                    continue
                candidate_count += 1
                # Pre-open 09:25 check (zero lookahead: reject >=96% of limit-up open BEFORE selling ETF).
                if not frictionless and bar["o"] >= up * 0.96:
                    unfilled_queue += 1
                    continue
                if sig["kind"] == "auction_band":
                    open_pct = (bar["o"] / ref - 1.0) * 100.0
                    if not (sig["min_open_pct"] <= open_pct <= sig["max_open_pct"]):
                        continue
                    fill_px = min(up, round_cents(bar["o"] * (1.0 + stock_profile.slippage_bps / 10000.0)))
                    if fill_px <= stock_profile.max_price_per_share:
                        sniper_candidate = (code, bar, fill_px)
                        break

        # 4) Execute ETF sleeve transitions at open.
        if stock_pos is not None:
            # While holding a sniper stock, keep defense ETF sleeve only.
            target_etf = (full_etf_desired[0], None)
            if target_etf != etf_prev:
                rebalance_etfs(day, target_etf)
        elif sniper_candidate is not None:
            # Sell attack sleeve at open to fund sniper stock, keeping defense sleeve intact!
            target_etf = (full_etf_desired[0], None)
            if target_etf != etf_prev:
                rebalance_etfs(day, target_etf)
            code, bar, fill_px = sniper_candidate
            acct_eq = mark_equity(day, use_open=True)
            budget = min(cash, acct_eq * 0.45)
            shares = int(budget / fill_px / stock_profile.lot_size) * stock_profile.lot_size
            while shares > 0 and (shares * fill_px + stock_profile.fee(shares * fill_px) > budget + 1e-6):
                shares -= stock_profile.lot_size
            if shares > 0:
                amount = round_cents(shares * fill_px)
                fee = stock_profile.fee(amount, sell=False)
                cash -= amount + fee
                fees += fee
                filled_count += 1
                stop_pct = 0.93 if sniper_strategy == S_SWING else 0.94
                stock_pos = {
                    "code": code,
                    "entry_day": day,
                    "shares": shares,
                    "entry_price": fill_px,
                    "mark": fill_px,
                    "peak": fill_px,
                    "cost": round_cents(amount + fee),
                    "stop": round_cents(fill_px * stop_pct),
                    "exit_pending": False,
                    "age": 0,
                }
            else:
                need_attack_redeploy = True
        else:
            if full_etf_desired != (None, None) and (full_etf_desired != etf_prev or need_attack_redeploy):
                rebalance_etfs(day, full_etf_desired)
                need_attack_redeploy = False

        # 5) Manage intraday exit of existing sniper stock (strict T+1 lock, stop-first).
        if stock_pos and day > stock_pos["entry_day"] and stock_pos["code"] in today_stk:
            bar = today_stk[stock_pos["code"]]
            dn = bar.get("dn") or 0.01
            trigger_raw = None
            if stock_pos["exit_pending"]:
                trigger_raw = bar["o"]
            elif bar["l"] <= stock_pos["stop"]:
                trigger_raw = min(bar["o"], stock_pos["stop"])
            if trigger_raw is not None:
                if not frictionless and bar["o"] <= dn * 1.002 and bar["h"] <= dn * 1.002:
                    stock_pos["exit_pending"] = True
                else:
                    exit_px = round_cents(trigger_raw * (1.0 - stock_profile.slippage_bps / 10000.0))
                    if not frictionless:
                        exit_px = max(dn, exit_px)
                    exit_px = max(0.01, exit_px)
                    proceeds = round_cents(exit_px * stock_pos["shares"])
                    fee = stock_profile.fee(proceeds, sell=True)
                    pnl = round_cents(proceeds - fee - stock_pos["cost"])
                    cash = round_cents(cash + proceeds - fee)
                    fees += fee
                    closed_pnls.append(pnl)
                    sniper_trades += 1
                    stock_pos = None
                    need_attack_redeploy = True

        # 6) End-of-day mark and stop ratchet for sniper stock.
        if stock_pos and stock_pos["code"] in today_stk:
            bar = today_stk[stock_pos["code"]]
            stock_pos["mark"] = bar["c"]
            stock_pos["age"] += 1
            day_peak = bar["c"] if day == stock_pos["entry_day"] else bar["h"]
            if day_peak > stock_pos["peak"]:
                stock_pos["peak"] = day_peak
            raw_ma10 = _raw_ma(bar, "ma10")
            raw_ma20 = _raw_ma(bar, "ma20")
            be_trigger = 1.10 if sniper_strategy == S_SWING else 1.08
            if stock_pos["peak"] >= stock_pos["entry_price"] * be_trigger:
                be_px = _fee_breakeven_price(stock_pos, stock_profile)
                stock_pos["stop"] = max(stock_pos["stop"], be_px)
                if sniper_strategy == S_SWING:
                    stock_pos["stop"] = max(stock_pos["stop"], raw_ma20, round_cents(stock_pos["peak"] * 0.90))
                else:
                    stock_pos["stop"] = max(stock_pos["stop"], raw_ma10, round_cents(stock_pos["peak"] * 0.92))
            if sniper_strategy == S_SWING and stock_pos["age"] >= 3 and raw_ma20 > 0 and bar["c"] < raw_ma20:
                stock_pos["exit_pending"] = True
            elif sniper_strategy == S_EMOTION and stock_pos["age"] >= 2 and raw_ma10 > 0 and bar["c"] < raw_ma10:
                day_light = (sentiment_by_day.get(day) or {}).get("light", "yellow")
                if day_light == "red" or bar["c"] > stock_pos["entry_price"]:
                    stock_pos["exit_pending"] = True

        eq = mark_equity(day, use_open=False)
        equity_history.append(eq)
        idle_cash.append(cash)

    res = compute_metrics(
        equity_history,
        closed_pnls,
        idle_cash,
        fees=fees,
        unfilled_queue=unfilled_queue,
        filled_count=filled_count,
        candidate_count=candidate_count,
    )
    res["sniper_trades"] = sniper_trades
    res["etf_trades"] = etf_trades
    res["sniper_strategy"] = sniper_strategy
    return res


def extract_dataset_from_duckdb(
    db_path: Path | None = None,
    *,
    top_k_per_day: int = 8,
) -> tuple[list[str], dict[str, dict[str, dict[str, Any]]], dict[str, dict[str, list[dict[str, Any]]]], dict[str, dict[str, Any]]]:
    """Query precomputed DuckDB full-market panel and return compact daily signals + relevant stock bars."""
    duckdb = _import_duckdb()
    path = db_path or (CACHE_DIR / "v3_panel.duckdb")
    con = duckdb.connect(str(path), read_only=True)
    try:
        sent_rows = con.execute(
            """
            SELECT day::VARCHAR AS day, traded_count, limit_up_count, touched_limit_up_count,
                   broken_rate, max_consecutive_boards, limit_down_count, nuke_count,
                   prev_limit_up_open_premium, prev_limit_up_premium,
                   market_turnover_trillion, volume_ratio, breadth_above_ma20,
                   breadth_above_ma60, light, is_ice_point
            FROM sentiment
            WHERE day >= DATE '2020-12-01'
            ORDER BY day
            """
        ).fetchall()
        sent_cols = [d[0] for d in con.description]
        sentiment_by_day = {r[0]: dict(zip(sent_cols, r)) for r in sent_rows}
        days = [r[0] for r in sent_rows]

        queries = {
            S_EMOTION: f"""
                WITH cand AS (
                    SELECT p.day::VARCHAR AS day, p.thscode, p.c, p.idx, p.ma10,
                           (p.rs20 * 100.0 + LEAST(p.turnover / 1e9, 5.0)) AS score,
                           ROW_NUMBER() OVER (PARTITION BY p.day ORDER BY (p.rs20 * 100.0 + LEAST(p.turnover / 1e9, 5.0)) DESC, p.thscode) AS rk
                    FROM panel p
                    JOIN sentiment s ON p.day = s.day
                    WHERE p.day >= DATE '2020-12-15'
                      AND s.light = 'green'
                      AND p.age > 20 AND p.c <= 42.0
                      AND NOT (p.o >= p.up * 0.998 AND p.l >= p.up * 0.998)
                      AND p.turnover >= 3e8
                      AND p.rs20 >= 0.98
                      AND p.idx > p.ma10 AND p.idx > p.ma20
                      AND p.ret1 > 0.02
                )
                SELECT day, thscode, score, c, idx, ma10 FROM cand WHERE rk <= {top_k_per_day}
                ORDER BY day, rk
            """,
            S_ICE: f"""
                WITH s2 AS (
                    SELECT *,
                           LAG(is_ice_point, 1) OVER (ORDER BY day) AS ice1,
                           LAG(is_ice_point, 2) OVER (ORDER BY day) AS ice2,
                           LAG(limit_up_count, 1) OVER (ORDER BY day) AS prev_lu
                    FROM sentiment
                ),
                cand AS (
                    SELECT p.day::VARCHAR AS day, p.thscode, p.c, p.idx, p.ma10,
                           (p.streak * 10.0 + LEAST(p.turnover / 1e8, 20.0) + p.rs20 * 5.0) AS score,
                           ROW_NUMBER() OVER (PARTITION BY p.day ORDER BY (p.streak * 10.0 + LEAST(p.turnover / 1e8, 20.0) + p.rs20 * 5.0) DESC, p.thscode) AS rk
                    FROM panel p
                    JOIN s2 s ON p.day = s.day
                    WHERE p.day >= DATE '2020-12-15'
                      AND (COALESCE(s.ice1, FALSE) OR COALESCE(s.ice2, FALSE))
                      AND s.light != 'red'
                      AND (COALESCE(s.prev_limit_up_premium, 0.0) > 0.0 OR s.limit_up_count >= COALESCE(s.prev_lu, 999) * 1.2)
                      AND p.age > 20 AND p.c <= 42.0
                      AND p.board AND p.streak IN (1, 2)
                      AND p.l < p.up * 0.995
                      AND p.turnover >= 1.5e8
                      AND p.idx > p.ma20
                )
                SELECT day, thscode, score, c, idx, ma10 FROM cand WHERE rk <= {top_k_per_day}
                ORDER BY day, rk
            """,
            S_SWING: f"""
                WITH cand AS (
                    SELECT p.day::VARCHAR AS day, p.thscode, p.c, p.idx, p.ma10,
                           (p.rs60 * 50.0 + p.rs20 * 50.0 + LEAST(p.amt20 / 1e9, 5.0)) AS score,
                           ROW_NUMBER() OVER (PARTITION BY p.day ORDER BY (p.rs60 * 50.0 + p.rs20 * 50.0 + LEAST(p.amt20 / 1e9, 5.0)) DESC, p.thscode) AS rk
                    FROM panel p
                    JOIN sentiment s ON p.day = s.day
                    WHERE p.day >= DATE '2020-12-15'
                      AND s.light != 'red'
                      AND s.breadth_above_ma20 >= 0.48
                      AND s.volume_ratio >= 0.85
                      AND p.age >= 60 AND p.c <= 42.0
                      AND p.amt20 >= 5e8
                      AND p.rs20 >= 0.97 AND p.rs60 >= 0.95
                      AND p.idx > p.ma10 AND p.ma10 > p.ma20 AND p.ma20 > p.ma60
                      AND (
                          (p.idx >= p.high20_prev * 0.995 AND p.turnover >= p.amt20 * 1.15 AND p.ret1 BETWEEN 0.01 AND 0.08)
                          OR
                          (ABS(p.idx / p.ma10 - 1.0) <= 0.025 AND p.ret1 > 0.0 AND p.turnover <= p.amt20 * 0.95)
                      )
                )
                SELECT day, thscode, score, c, idx, ma10 FROM cand WHERE rk <= {top_k_per_day}
                ORDER BY day, rk
            """,
            S_PULLBACK: f"""
                WITH cand AS (
                    SELECT p.day::VARCHAR AS day, p.thscode, p.c, p.idx, p.ma10,
                           ((CASE WHEN p.has_recent_first_board THEN 10.0 ELSE 0.0 END) + p.rs20 * 50.0 + LEAST(p.amt20 / 1e9, 5.0)) AS score,
                           ROW_NUMBER() OVER (PARTITION BY p.day ORDER BY ((CASE WHEN p.has_recent_first_board THEN 10.0 ELSE 0.0 END) + p.rs20 * 50.0 + LEAST(p.amt20 / 1e9, 5.0)) DESC, p.thscode) AS rk
                    FROM panel p
                    JOIN sentiment s ON p.day = s.day
                    WHERE p.day >= DATE '2020-12-15'
                      AND s.light = 'green'
                      AND p.age >= 25 AND p.c <= 42.0
                      AND (p.has_recent_first_board OR p.rs20 >= 0.95)
                      AND p.amt20 >= 2.5e8
                      AND p.idx > p.ma20
                      AND p.idx / p.ma10 BETWEEN 0.985 AND 1.035
                      AND p.ret1 BETWEEN -0.04 AND 0.02
                      AND p.turnover < p.amt5 * 0.85
                )
                SELECT day, thscode, score, c, idx, ma10 FROM cand WHERE rk <= {top_k_per_day}
                ORDER BY day, rk
            """,
        }

        signals_by_strategy: dict[str, dict[str, list[dict[str, Any]]]] = {
            name: defaultdict(list) for name in STOCK_STRATEGIES
        }
        active_codes: set[str] = set()

        for strat, sql in queries.items():
            for day, code, score, c_px, idx_val, ma10_val in con.execute(sql).fetchall():
                active_codes.add(code)
                if strat == S_EMOTION:
                    sig = {"thscode": code, "score": float(score), "kind": "auction_band", "min_open_pct": 1.5, "max_open_pct": 6.0}
                elif strat == S_ICE:
                    sig = {"thscode": code, "score": float(score), "kind": "auction_band", "min_open_pct": 0.0, "max_open_pct": 5.5}
                elif strat == S_SWING:
                    sig = {"thscode": code, "score": float(score), "kind": "auction_band", "min_open_pct": -1.5, "max_open_pct": 3.5}
                else:
                    raw_ma10 = (ma10_val * c_px / idx_val) if (idx_val and ma10_val) else c_px
                    target_px = round_cents(min(c_px * 0.995, raw_ma10 * 1.005))
                    sig = {"thscode": code, "score": float(score), "kind": "intraday_pullback", "target_price": target_px}
                signals_by_strategy[strat][day].append(sig)

        con.execute("CREATE TEMP TABLE active_codes (thscode VARCHAR);")
        con.executemany("INSERT INTO active_codes VALUES (?)", [(c,) for c in sorted(active_codes)])

        bars_by_day: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        bar_rows = con.execute(
            """
            SELECT p.day::VARCHAR AS day, p.thscode, p.o, p.h, p.l, p.c, p.turnover,
                   p.prev_close, p.div_cash, p.bonus, p.rights, p.ref_exact, p.up, p.dn,
                   p.idx, p.ma10, p.ma20
            FROM panel p
            JOIN active_codes a ON p.thscode = a.thscode
            WHERE p.day >= DATE '2020-12-15'
            """
        ).fetchall()
        for r in bar_rows:
            bars_by_day[r[0]][r[1]] = {
                "o": r[2], "h": r[3], "l": r[4], "c": r[5], "turnover": r[6],
                "prev_close": r[7], "div_cash": r[8], "bonus": r[9], "rights": r[10],
                "ref_exact": r[11], "up": r[12], "dn": r[13], "idx": r[14],
                "ma10": r[15], "ma20": r[16],
            }
        return days, bars_by_day, signals_by_strategy, sentiment_by_day
    finally:
        con.close()


def summarize_sentiment_by_year(sentiment_by_day: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Summarize full-market sentiment indicators by calendar year (2021-2026)."""
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for day, row in sentiment_by_day.items():
        if day >= "2021-01-01":
            buckets[day[:4]].append(row)
    summary: dict[str, dict[str, Any]] = {}
    for yr in sorted(buckets):
        rows = buckets[yr]
        prems = [r["prev_limit_up_premium"] for r in rows if r.get("prev_limit_up_premium") is not None]
        open_prems = [r["prev_limit_up_open_premium"] for r in rows if r.get("prev_limit_up_open_premium") is not None]
        summary[yr] = {
            "trading_days": len(rows),
            "avg_traded_stocks": round(mean(r["traded_count"] for r in rows), 1),
            "avg_limit_up": round(mean(r["limit_up_count"] for r in rows), 1),
            "avg_limit_down": round(mean(r["limit_down_count"] for r in rows), 1),
            "avg_nuke": round(mean(r["nuke_count"] for r in rows), 1),
            "avg_max_boards": round(mean(r["max_consecutive_boards"] for r in rows), 1),
            "avg_broken_rate": round(mean(r["broken_rate"] for r in rows), 4),
            "avg_prev_lu_open_premium": round(mean(open_prems), 5) if open_prems else None,
            "avg_prev_lu_premium": round(mean(prems), 5) if prems else None,
            "avg_turnover_trillion": round(mean(r["market_turnover_trillion"] for r in rows), 3),
            "avg_breadth_ma20": round(mean(r["breadth_above_ma20"] for r in rows), 4),
            "green_days": sum(1 for r in rows if r["light"] == "green"),
            "yellow_days": sum(1 for r in rows if r["light"] == "yellow"),
            "red_days": sum(1 for r in rows if r["light"] == "red"),
            "ice_point_days": sum(1 for r in rows if r["is_ice_point"]),
        }
    return summary


def run_v3_research(
    *,
    db_path: Path | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Execute full 6-year (2021-2026) IS/OOS research + 2023-2026 dual-track comparison."""
    meta = build_fullmarket_db(db_path=db_path)
    days, bars_by_day, signals_by_strategy, sentiment_by_day = extract_dataset_from_duckdb(db_path=db_path)

    windows: dict[str, tuple[str, str]] = {
        "IS": IS_WINDOW,
        "OOS": OOS_WINDOW,
        "FULL_6Y": FULL_WINDOW,
    }
    for y in YEARS:
        windows[str(y)] = (f"{y}-01-01", min(f"{y}-12-31", OOS_WINDOW[1]))

    strategies_out: dict[str, Any] = {}
    for strat in STOCK_STRATEGIES:
        strat_res: dict[str, Any] = {
            "name": STRATEGY_LABELS[strat],
            "description": STRATEGY_DESCRIPTIONS[strat],
        }
        for label, period in windows.items():
            strat_res[label] = {
                mode: simulate_stock_strategy(
                    days, bars_by_day, signals_by_strategy[strat], sentiment_by_day, period, strat, mode
                )
                for mode in ("retail", "no_minimum", "theory")
            }
        gate = evaluate_promotion_gate(strat_res)
        strat_res["rating"] = gate["rating"]
        strat_res["promotion_gate"] = gate
        strategies_out[strat] = strat_res

    # Strictly select best V3 stock strategy using IS (2021-2024) retail performance ONLY (zero OOS peeking!).
    def is_rank_key(s: str) -> tuple[float, float]:
        m = strategies_out[s]["IS"]["retail"]
        return (m["total_return"], -m["max_drawdown"])

    best_is_stock = max(STOCK_STRATEGIES, key=is_rank_key)

    # Dual-track portfolio comparison over ETF common 4-year period (2023-2026).
    etf_days, etf_frames = etf_rot.load()
    etf_frames = dict(etf_frames)
    etf_frames[etf_slow.BOND] = etf_rot.history(etf_slow.BOND)

    etf_windows = {
        "ETF_4Y_2023_2026": ETF_COMMON_WINDOW,
        "ETF_IS_2023_2024": ("2023-01-03", "2024-12-31"),
        "OOS_2025_2026": OOS_WINDOW,
        "2023": ("2023-01-03", "2023-12-29"),
        "2024": ("2024-01-02", "2024-12-31"),
        "2025": ("2025-01-02", "2025-12-31"),
        "2026": ("2026-01-05", OOS_WINDOW[1]),
    }

    def etf_only_metrics(period: tuple[str, str], mode: str) -> dict[str, Any]:
        return simulate_etf_only(etf_days, etf_frames, period, mode)

    dual_comparison: dict[str, Any] = {
        "common_period": list(ETF_COMMON_WINDOW),
        "selected_sniper_by_is": best_is_stock,
        "selected_sniper_label": STRATEGY_LABELS[best_is_stock],
        "selection_rule": "Strictly selected by 4Y IS (2021-2024) retail total_return (zero OOS peeking).",
        "tracks": {
            "ETF_ONLY": {"name": STRATEGY_LABELS[etf_slow.NAME]},
            "BEST_V3_STOCK_ONLY": {"name": f"纯个股对照（{STRATEGY_LABELS[best_is_stock]}）"},
            S_DUAL: {"name": STRATEGY_LABELS[S_DUAL], "description": STRATEGY_DESCRIPTIONS[S_DUAL]},
        },
    }
    for label, period in etf_windows.items():
        dual_comparison["tracks"]["ETF_ONLY"][label] = {
            mode: etf_only_metrics(period, mode) for mode in ("retail", "no_minimum", "theory")
        }
        dual_comparison["tracks"]["BEST_V3_STOCK_ONLY"][label] = {
            mode: simulate_stock_strategy(
                days, bars_by_day, signals_by_strategy[best_is_stock], sentiment_by_day, period, best_is_stock, mode
            )
            for mode in ("retail", "no_minimum", "theory")
        }
        dual_comparison["tracks"][S_DUAL][label] = {
            mode: simulate_dual_track_portfolio(
                etf_days, etf_frames, bars_by_day, signals_by_strategy[best_is_stock], sentiment_by_day, period, best_is_stock, mode
            )
            for mode in ("retail", "no_minimum", "theory")
        }

    # Evaluate dual-track uplift honestly on retail mode across 2023-2026 and OOS 2025-2026.
    etf_4y = dual_comparison["tracks"]["ETF_ONLY"]["ETF_4Y_2023_2026"]["retail"]
    dual_4y = dual_comparison["tracks"][S_DUAL]["ETF_4Y_2023_2026"]["retail"]
    etf_oos = dual_comparison["tracks"]["ETF_ONLY"]["OOS_2025_2026"]["retail"]
    dual_oos = dual_comparison["tracks"][S_DUAL]["OOS_2025_2026"]["retail"]
    dual_comparison["verdict"] = {
        "4y_return_delta": round(dual_4y["total_return"] - etf_4y["total_return"], 6),
        "4y_dd_delta": round(dual_4y["max_drawdown"] - etf_4y["max_drawdown"], 6),
        "4y_sharpe_delta": round(dual_4y["sharpe"] - etf_4y["sharpe"], 4),
        "oos_return_delta": round(dual_oos["total_return"] - etf_oos["total_return"], 6),
        "oos_dd_delta": round(dual_oos["max_drawdown"] - etf_oos["max_drawdown"], 6),
        "oos_sharpe_delta": round(dual_oos["sharpe"] - etf_oos["sharpe"], 4),
        "improves_4y_sharpe": dual_4y["sharpe"] > etf_4y["sharpe"],
        "improves_oos_sharpe": dual_oos["sharpe"] > etf_oos["sharpe"],
    }

    # Latest day paper-only candidates if any stock strategy passed the strict promotion gate.
    latest_day = OOS_WINDOW[1]
    latest_sentiment = sentiment_by_day.get(latest_day, {})
    paper_candidates: list[dict[str, Any]] = []
    for strat in STOCK_STRATEGIES:
        if strategies_out[strat]["rating"] == "CANDIDATE_READY":
            for sig in signals_by_strategy[strat].get(latest_day, [])[:4]:
                code = sig["thscode"]
                bar = bars_by_day.get(latest_day, {}).get(code)
                if bar:
                    paper_candidates.append(
                        {
                            "thscode": code,
                            "code": code.split(".")[0],
                            "strategy": strat,
                            "score": round(sig["score"], 3),
                            "close": bar["c"],
                            "signal": sig,
                        }
                    )

    report = {
        "schema_version": 3,
        "generated_as_of": latest_day,
        "data_meta": {
            "source": meta["source"],
            "raw_rows": meta["raw_rows"],
            "unique_stocks": meta["unique_stocks"],
            "raw_min_day": meta["raw_min_day"],
            "raw_max_day": meta["raw_max_day"],
            "min_stock_last_day": meta["min_stock_last_day"],
            "sentiment_days_2021_2026": meta["sentiment_days_2021_2026"],
            "ipo_exclusion_days": meta["ipo_exclusion_days"],
        },
        "windows": {
            "IS": list(IS_WINDOW),
            "OOS": list(OOS_WINDOW),
            "FULL_6Y": list(FULL_WINDOW),
            "ETF_4Y_2023_2026": list(ETF_COMMON_WINDOW),
        },
        "account_profile": asdict(make_profile("retail")),
        "promotion_gate_rules": {
            "is_positive": "4年 IS (2021-2024) retail 累计收益 > 0",
            "oos_annualized_ge_12pct": "2年 OOS (2025-2026) retail 年化 >= 12%",
            "oos_max_dd_le_12pct": "2年 OOS (2025-2026) retail 最大回撤 <= 12%",
            "oos_payoff_ge_1_6": "2年 OOS (2025-2026) retail 盈亏比 >= 1.6",
            "oos_trades_ge_12": "2年 OOS (2025-2026) retail 平仓 >= 12 笔",
            "no_catastrophic_year_worse_than_neg10pct": "2021-2026 六个自然年单年收益均 >= -10%",
            "note": "达标者仅标为 CANDIDATE_READY（允许进 paper 模拟前瞻跟踪，严禁直接进 live）；未达标全部诚实标为 RESEARCH_ONLY。",
        },
        "caveats": {
            **meta["caveats"],
            "execution_assumptions": "日K线撮合：严禁一字板与高开秒板（open>=up*0.96 且 low>=open*0.995 直接拒收 UNFILLED_ONE_WORD/FAST_BOARD）、严格 T+1 锁仓、一字跌停顺延卖出、盘中先止损后止盈（最悲观顺序）；各自然年独立回测均以 ¥13,751.15 重置起点。",
            "repo_yield": "含逆回购收益按每日闲置现金 1,000 元整数倍、年化 1.5%/252 日息单独加回对比，不改变主净值仓位计算。",
        },
        "sentiment_summary_by_year": summarize_sentiment_by_year(sentiment_by_day),
        "latest_sentiment": latest_sentiment,
        "strategies": strategies_out,
        "dual_track": dual_comparison,
        "paper_candidates": paper_candidates,
    }

    dest = output_path or (Path(__file__).resolve().parent / "docs" / "cn-backtest-v3-fullmarket.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return report


def _print_summary(report: dict[str, Any]) -> None:
    print(f"=== V3 Full-Market Lab ({report['data_meta']['unique_stocks']} stocks, 2021-2026) ===")
    for strat in STOCK_STRATEGIES:
        s = report["strategies"][strat]
        print(f"\n[{strat}] {s['name']} -> {s['rating']}")
        print("  Gate checks:", s["promotion_gate"]["checks"])
        for label in ("IS", "OOS", "FULL_6Y", "2021", "2022", "2023", "2024", "2025", "2026"):
            r = s[label]["retail"]
            nm = s[label]["no_minimum"]
            th = s[label]["theory"]
            print(
                f"  {label:7s} | retail: ret={r['total_return']*100:+6.2f}% (repo {r['with_cash_repo']*100:+6.2f}%) "
                f"cagr={r['annualized']*100:+6.2f}% dd={r['max_drawdown']*100:5.2f}% "
                f"wr={(r['win_rate']*100 if r['win_rate'] is not None else 0):4.1f}% "
                f"pf={(r['payoff'] or 0):4.2f} tr={r['trades']:3d} fee=¥{r['fees']:6.1f} q_miss={r['unfilled_one_word_fast_board']:3d} "
                f"| noMin={nm['total_return']*100:+6.2f}% | theory={th['total_return']*100:+6.2f}%"
            )
    dt = report["dual_track"]
    print(f"\n=== Dual-Track Comparison (2023-2026, IS-selected sniper: {dt['selected_sniper_by_is']}) ===")
    for track_id in ("ETF_ONLY", "BEST_V3_STOCK_ONLY", S_DUAL):
        print(f"\n  Track: {track_id} ({dt['tracks'][track_id]['name']})")
        for label in ("ETF_4Y_2023_2026", "ETF_IS_2023_2024", "OOS_2025_2026", "2023", "2024", "2025", "2026"):
            r = dt["tracks"][track_id][label]["retail"]
            nm = dt["tracks"][track_id][label]["no_minimum"]
            print(
                f"    {label:16s} | retail: ret={r['total_return']*100:+6.2f}% (repo {r['with_cash_repo']*100:+6.2f}%) "
                f"cagr={r['annualized']*100:+6.2f}% dd={r['max_drawdown']*100:5.2f}% sh={r['sharpe']:+5.2f} "
                f"tr={r['trades']:3d} fee=¥{r['fees']:5.1f} | noMin={nm['total_return']*100:+6.2f}%"
            )
    print("\n  Verdict:", dt["verdict"])


if __name__ == "__main__":
    res = run_v3_research()
    _print_summary(res)
