"""v4 empirical research lab: Capital Behavior x 09:25 Official Auction x Policy/Anomaly Catalysts.

Strict causal (Point-in-Time) discipline:
- For execution session ``T``, strategies may ONLY read:
  1) Post-close data from ``T-1`` (and ``T-2`` for hot-stock streak detection):
     Dragon-Tiger institutional & hot-money boards, Hithink Top-30 hot stocks,
     official limit-up statistics, bullish A-share anomaly catalyst clusters,
     full-market sentiment, and ``T-1`` daily bar liquidity/trend fields.
  2) Pre-open ``09:25`` official call-auction opportunities on day ``T`` strictly
     filtered by ``warn_hhmmss <= "09:25:59"`` (excluding any continuous-session
     intraday alerts).
  3) ``T`` unadjusted opening price (09:25 call auction match) + 25 bps slippage,
     with strict ``UNFILLED_ONE_WORD`` / ``UNFILLED_FAST_BOARD`` rejection.
- Day ``T`` post-close LHB, hot stocks, limit-up stats, and anomaly analysis are
  NEVER visible when deciding whether to buy on day ``T``.

Strict sample split (zero OOS peeking):
- Discovery / IS (``IS_H1``): ``2025-12-18`` ~ ``2026-06-30``
- Blind Holdout / OOS (``OOS_H2``): ``2026-07-01`` ~ ``2026-12-17``
- Full 1-Year (``FULL_1Y``): ``2025-12-18`` ~ ``2026-12-17``
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict
import json
import math
from pathlib import Path
import sqlite3
from statistics import mean
from typing import Any

from cn_capital_v4_store import DEFAULT_DB_PATH, summarize_store
from cn_etf_actions import event_calendar
import cn_etf_rotation as etf_rot
import cn_etf_slow_trend as etf_slow
from cn_hithink_data import CACHE_DIR, _import_duckdb, round_cents
from cn_real_fill_sim import RetailAccountProfile
from cn_stock_v3_lab import (
    _fee_breakeven_price,
    _raw_ma,
    apply_ex_date_to_position,
    compute_metrics,
    make_profile,
    reject_one_word_or_fast_board,
    simulate_etf_only,
)

IS_H1_WINDOW = ("2025-12-18", "2026-06-30")
OOS_H2_WINDOW = ("2026-07-01", "2026-12-17")
FULL_1Y_WINDOW = ("2025-12-18", "2026-12-17")

S_INST_CATALYST = "V4_INSTITUTION_CATALYST_FOLLOW"
S_HOT_AUCTION = "V4_HOT_MONEY_AUCTION_RESONANCE"
S_CATALYST_LEADER = "V4_CATALYST_CLUSTER_LEADER"
S_AUCTION_ANTI_CROWD = "V4_AUCTION_OPP_ANTI_CROWD"
S_DUAL_V4 = "V4_ETF_PLUS_CAPITAL_DUAL_TRACK"

V4_STRATEGIES = (
    S_INST_CATALYST,
    S_HOT_AUCTION,
    S_CATALYST_LEADER,
    S_AUCTION_ANTI_CROWD,
)

STRATEGY_LABELS = {
    S_INST_CATALYST: "机构真金白银净买 + 催化共振跟随",
    S_HOT_AUCTION: "游资合力 + 09:25 官方竞价抢筹共振",
    S_CATALYST_LEADER: "政策/产业异动大催化共振核心",
    S_AUCTION_ANTI_CROWD: "官方 09:25 竞价抢筹 × 情绪门控 × 反拥挤",
    S_DUAL_V4: "2026 双轨组合（ETF双舱 + V4 资金狙击）",
    etf_slow.NAME: "ETF 双舱慢趋势（同期底仓对照）",
}

STRATEGY_DESCRIPTIONS = {
    S_INST_CATALYST: "T-1 官方龙虎榜机构席位净买入≥2,000万（且总榜净买>0、排除热股前5连霸拥挤区）+ 具备板块/催化共振或≥5,000万机构重仓，非极端退潮日 T 日开盘 -2%~+5% 温和承接介入；-6%硬止损/+8%保本/10日线波段跟踪。",
    S_HOT_AUCTION: "T-1 龙虎榜真实游资（严格剔除同花顺「T王」等东财拉萨散户席位，优先1日榜）净买>0（机构+游资双榜共振加权），避开热股榜前5拥挤兑现区；次日 T 09:25 获官方竞价机会池正向确认且开盘 +1.5%~+6.0%（拒收一字/秒板），-5%硬止损/+6%保本/短线走弱与红灯退出。",
    S_CATALYST_LEADER: "基于 T-1 官方 A 股正向异动归因关键词，识别当日同关键词共振 ≥4 只 A 股的政策/硬产业主线（剔除单票小作文与通用涨跌幅套话），筛成交≥2亿、站上20日线、未霸榜热股前5的核心票，T 日 +1.0%~+6.0% 转强介入（09:25 竞价/龙虎榜确认加权）。",
    S_AUCTION_ANTI_CROWD: "直接检验 T 日 09:25 官方集合竞价正向抢筹机会池：叠加 T-1 官方封板率≥60% 情绪门控 + 排除热股前5拥挤与前10连霸 + 成交≥2亿 + 开盘 +1.0%~+6.0%（严拒一字/高开秒板），验证普通散户真实可买性。",
    S_DUAL_V4: "单账户 ¥13,751.15 统一实盘模拟（2025-12-18~2026-12-17）：平时 100% 运行 ETF 双舱慢趋势；仅当 T-1 全市场情绪绿灯、未处3日回撤冷静期，且前半段 IS 选定的最优 V4 资金行为策略在 T 日 09:25 触发可执行买点（开盘<涨停*96%）时，卖出进攻舱 ETF（保留防守舱）切换≤45%仓位（连亏≥2笔减半）狙击，退出后次日归位 ETF。",
}

BULLISH_ANOMALY_TAGS = frozenset({"LIMIT_UP", "SHARP_RISE"})
BEARISH_AUCTION_NAMES = frozenset({"竞价砸盘", "大幅低开", "急速下跌", "卖一剩余大", "竞价跌停"})
BULLISH_AUCTION_NAMES = frozenset({
    "竞价抢筹",
    "大幅高开",
    "急速上涨",
    "买一剩余大",
    "竞价大单买入",
    "竞价高开",
    "竞价涨停",
    "竞价异动",
    "竞价爆量",
    "抢筹",
})

# Generic price-action or non-thematic descriptions excluded from thematic catalyst clusters.
GENERIC_CATALYST_KEYWORDS = frozenset({
    "此前涨幅较大",
    "此前跌幅较大",
    "股价异动",
    "连续涨停",
    "连续跌停",
    "换手率较高",
    "市盈率显著高于行业",
    "龙虎榜",
    "跌停",
    "涨停",
    "大涨",
    "大跌",
    "高位回调",
    "获利回吐",
    "资金流入",
    "资金流出",
    "主力资金",
    "板块上涨",
    "板块下跌",
    "短期涨幅较大",
    "股票交易异常波动",
    "异常波动",
    "游资炒作",
    "跟风上涨",
    "超跌反弹",
    "技术反弹",
    "前期强势股",
    "连板",
})


RETAIL_LHASA_SEAT_ALIASES = frozenset({
    "t王",
    "拉萨天团",
    "拉萨军团",
    "东方财富拉萨",
    "东财拉萨",
})


def is_retail_lhasa_seat(seat_name: str | None) -> bool:
    """Return True for pure retail Lhasa / Eastmoney retail seats (including Hithink alias 'T王')."""
    name = (seat_name or "").strip()
    if not name:
        return False
    low = name.lower()
    if low in RETAIL_LHASA_SEAT_ALIASES:
        return True
    return ("拉萨" in name) or ("散户" in name)


def is_valid_catalyst_keyword(kw: str) -> bool:
    """Filter out generic price-action descriptions so clusters reflect real policy/industry catalysts."""
    text = (kw or "").strip()
    if len(text) < 2:
        return False
    if text in GENERIC_CATALYST_KEYWORDS:
        return False
    if any(bad in text for bad in ("板块下跌", "退市风险", "此前涨幅", "异常波动", "市盈率", "换手率", "连续涨停", "连续跌停")):
        return False
    return True


def compute_catalyst_clusters(
    anomaly_rows: list[dict[str, Any]],
) -> tuple[dict[str, int], dict[str, tuple[int, str, list[str]]]]:
    """Compute per-keyword distinct bullish A-share stock counts for a single trading day.

    Returns:
        keyword_counts: ``keyword -> distinct stock count``
        stock_best: ``thscode -> (max_cluster_size, top_keyword, matched_keywords)``
    """
    kw_to_stocks: dict[str, set[str]] = defaultdict(set)
    stock_to_kws: dict[str, set[str]] = defaultdict(set)

    for row in anomaly_rows:
        tag = str(row.get("tag_code") or "")
        if tag not in BULLISH_ANOMALY_TAGS:
            continue
        code = str(row.get("thscode") or "")
        if not code:
            continue
        kws = row.get("keywords")
        if kws is None and row.get("keywords_json"):
            try:
                kws = json.loads(row["keywords_json"])
            except Exception:
                kws = []
        for raw_kw in (kws or []):
            kw = str(raw_kw).strip()
            if is_valid_catalyst_keyword(kw):
                kw_to_stocks[kw].add(code)
                stock_to_kws[code].add(kw)

    keyword_counts = {kw: len(codes) for kw, codes in kw_to_stocks.items()}
    stock_best: dict[str, tuple[int, str, list[str]]] = {}
    for code, kws in stock_to_kws.items():
        ranked = sorted(kws, key=lambda k: (-keyword_counts[k], k))
        best_kw = ranked[0]
        stock_best[code] = (keyword_counts[best_kw], best_kw, ranked)
    return keyword_counts, stock_best


def compute_crowded_sets(
    hot_t1: dict[str, int],
    hot_t2: dict[str, int],
) -> dict[str, set[str]]:
    """Compute retail crowd-congestion contrarian sets strictly from ``T-1`` and ``T-2`` hot lists."""
    top3_t1 = {c for c, rk in hot_t1.items() if rk <= 3}
    top5_t1 = {c for c, rk in hot_t1.items() if rk <= 5}
    top5_streak = {c for c, rk in hot_t1.items() if rk <= 5 and hot_t2.get(c, 999) <= 5}
    top10_streak = {c for c, rk in hot_t1.items() if rk <= 10 and hot_t2.get(c, 999) <= 10}
    return {
        "top3_t1": top3_t1,
        "top5_t1": top5_t1,
        "top5_streak": top5_streak,
        "top10_streak": top10_streak,
    }


def filter_preopen_bullish_auctions(
    auction_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Strictly retain ``09:25`` pre-open bullish auction opportunities (zero intraday leakage).

    Any alert with ``warn_hhmmss > "09:25:59"`` is unconditionally rejected.
    When a stock has multiple qualifying 09:25 alerts, keeps the strongest one.
    """
    best_by_code: dict[str, dict[str, Any]] = {}
    for row in auction_rows:
        hhmmss = str(row.get("warn_hhmmss") or "").strip()
        if not hhmmss or hhmmss > "09:25:59":
            continue
        warn_name = str(row.get("warn_name") or "").strip()
        if warn_name in BEARISH_AUCTION_NAMES:
            continue
        bid_chg = row.get("bid_change_ratio")
        bid_chg_val = float(bid_chg) if bid_chg is not None else 0.0
        # Require positive auction change OR explicit bullish warn_name with non-negative bid change.
        if bid_chg_val <= 0.0:
            continue
        if warn_name and warn_name not in BULLISH_AUCTION_NAMES and "涨" not in warn_name and "抢" not in warn_name and "买" not in warn_name and "高开" not in warn_name:
            continue
        code = str(row.get("thscode") or "")
        if not code:
            continue
        bid_amt = float(row.get("bid_amount") or 0.0)
        prev_amt = max(float(row.get("previous_amount") or 0.0), 1e7)
        bid_ratio = bid_amt / prev_amt
        grade_bonus = 3.0 if str(row.get("grade") or "") in ("4", "5") else 0.0
        grab_bonus = 5.0 if warn_name == "竞价抢筹" else 0.0
        strength = bid_ratio * 100.0 + grab_bonus + grade_bonus + min(bid_amt / 1e7, 5.0)
        enriched = {
            **row,
            "bid_ratio": bid_ratio,
            "strength": strength,
        }
        prev = best_by_code.get(code)
        if prev is None or strength > prev["strength"]:
            best_by_code[code] = enriched
    return best_by_code


def _is_market_retreat(
    v3_sent_t1: dict[str, Any] | None,
    official_lu_t1: dict[str, Any] | None,
    *,
    min_seal_rate: float = 0.50,
) -> bool:
    """True when ``T-1`` closing stats show extreme retreat (official seal rate or v3 red light)."""
    light = (v3_sent_t1 or {}).get("light")
    if light == "red":
        return True
    ld = int((v3_sent_t1 or {}).get("limit_down_count") or 0)
    if ld >= 40:
        return True
    seal = (official_lu_t1 or {}).get("seal_rate")
    if seal is not None and float(seal) < min_seal_rate:
        return True
    return False


def build_signals_for_day(
    *,
    exec_day: str,
    prior_bars: dict[str, dict[str, Any]],
    v3_sent_t1: dict[str, Any] | None,
    official_lu_t1: dict[str, Any] | None,
    lhb_org_t1: dict[str, dict[str, Any]],
    lhb_hot_t1: dict[str, dict[str, Any]],
    hot_t1: dict[str, int],
    hot_t2: dict[str, int],
    anomaly_t1: list[dict[str, Any]],
    auction_t: list[dict[str, Any]],
    top_k: int = 8,
) -> dict[str, list[dict[str, Any]]]:
    """Generate Point-in-Time candidate lists for execution day ``T`` across all 4 V4 strategies.

    Inputs strictly enforce causality:
    - All LHB, hot-stock, limit-up, anomaly, sentiment, and bar fields are from ``T-1`` (and ``T-2``).
    - Only ``auction_t`` is from ``T``, and ``filter_preopen_bullish_auctions`` strictly rejects
      any record with ``warn_hhmmss > "09:25:59"``.
    """
    out: dict[str, list[dict[str, Any]]] = {s: [] for s in V4_STRATEGIES}
    if not prior_bars:
        return out

    crowded = compute_crowded_sets(hot_t1, hot_t2)
    kw_counts, stock_clusters = compute_catalyst_clusters(anomaly_t1)
    bullish_auc_t = filter_preopen_bullish_auctions(auction_t)

    # Concept cluster sizes across T-1 LHB org stocks (secondary thematic resonance check).
    concept_counts: Counter[str] = Counter()
    for rec in lhb_org_t1.values():
        for c in rec.get("concepts") or []:
            concept_counts[c] += 1

    # ------------------------------------------------------------------
    # 1) V4_INSTITUTION_CATALYST_FOLLOW
    # ------------------------------------------------------------------
    if not _is_market_retreat(v3_sent_t1, official_lu_t1, min_seal_rate=0.50):
        cands_inst: list[dict[str, Any]] = []
        for code, rec in lhb_org_t1.items():
            bar = prior_bars.get(code)
            if not bar:
                continue
            if bar.get("age", 0) <= 20 or bar["c"] > 43.0 or bar["turnover"] < 2e8:
                continue
            org_net = float(rec.get("org_net_value") or 0.0)
            tot_net = float(rec.get("net_value") or 0.0)
            org_rate = float(rec.get("org_net_rate") or 0.0)
            if org_net < 2e7 or tot_net <= 0.0:
                continue
            # Contrarian crowding guard: skip Top-5 streak and Top-3 hype climax.
            if code in crowded["top5_streak"] or code in crowded["top3_t1"]:
                continue
            cluster_sz, top_kw, _ = stock_clusters.get(code, (0, "", []))
            concept_res = max((concept_counts[c] for c in (rec.get("concepts") or [])), default=0)
            if not (cluster_sz >= 2 or concept_res >= 2 or org_net >= 5e7):
                continue
            score = (
                org_rate * 100.0
                + min(org_net / 1e8, 5.0) * 2.0
                + min(cluster_sz, 6) * 0.8
                + (3.0 if code in bullish_auc_t else 0.0)
            )
            cands_inst.append(
                {
                    "thscode": code,
                    "exec_day": exec_day,
                    "score": round(score, 4),
                    "kind": "auction_band",
                    "min_open_pct": -2.0,
                    "max_open_pct": 5.0,
                    "meta": {
                        "org_net_value": round(org_net, 2),
                        "cluster_size": cluster_sz,
                        "catalyst": top_kw or None,
                    },
                }
            )
        cands_inst.sort(key=lambda x: (-x["score"], x["thscode"]))
        out[S_INST_CATALYST] = cands_inst[:top_k]

    # ------------------------------------------------------------------
    # 2) V4_HOT_MONEY_AUCTION_RESONANCE
    # ------------------------------------------------------------------
    if not _is_market_retreat(v3_sent_t1, official_lu_t1, min_seal_rate=0.52):
        cands_hot: list[dict[str, Any]] = []
        for code, rec in lhb_hot_t1.items():
            if code not in bullish_auc_t:
                continue
            bar = prior_bars.get(code)
            if not bar:
                continue
            if bar.get("age", 0) <= 20 or bar["c"] > 43.0 or bar["turnover"] < 2e8:
                continue
            if code in crowded["top5_t1"]:
                continue
            hm_net = float(rec.get("hot_money_net_value") or 0.0)
            tot_net = float(rec.get("net_value") or 0.0)
            hm_rate = float(rec.get("hot_money_net_rate") or 0.0)
            seat_cnt = int(rec.get("seat_count") or 0)
            if seat_cnt <= 0 or hm_net <= 0.0 or tot_net <= 0.0:
                continue
            org_rec = lhb_org_t1.get(code)
            dual_board = bool(org_rec and float(org_rec.get("org_net_value") or 0.0) > 0.0)
            auc = bullish_auc_t[code]
            score = (
                (15.0 if dual_board else 0.0)
                + hm_rate * 100.0
                + min(seat_cnt, 5) * 2.5
                + min(auc["strength"], 20.0) * 0.5
            )
            cands_hot.append(
                {
                    "thscode": code,
                    "exec_day": exec_day,
                    "score": round(score, 4),
                    "kind": "auction_band",
                    "min_open_pct": 1.5,
                    "max_open_pct": 6.0,
                    "meta": {
                        "hot_money_net_value": round(hm_net, 2),
                        "seat_count": seat_cnt,
                        "dual_board": dual_board,
                        "warn_name": auc.get("warn_name"),
                    },
                }
            )
        cands_hot.sort(key=lambda x: (-x["score"], x["thscode"]))
        out[S_HOT_AUCTION] = cands_hot[:top_k]

    # ------------------------------------------------------------------
    # 3) V4_CATALYST_CLUSTER_LEADER
    # ------------------------------------------------------------------
    if not _is_market_retreat(v3_sent_t1, official_lu_t1, min_seal_rate=0.50):
        cands_cat: list[dict[str, Any]] = []
        for code, (cluster_sz, top_kw, _) in stock_clusters.items():
            if cluster_sz < 4:
                continue
            bar = prior_bars.get(code)
            if not bar:
                continue
            if bar.get("age", 0) <= 20 or bar["c"] > 43.0 or bar["turnover"] < 2e8:
                continue
            if code in crowded["top5_t1"]:
                continue
            idx_val = bar.get("idx") or 0.0
            ma20_val = bar.get("ma20") or 0.0
            if ma20_val > 0 and idx_val <= ma20_val:
                continue
            has_auc = code in bullish_auc_t
            org_pos = bool(lhb_org_t1.get(code) and float(lhb_org_t1[code].get("org_net_value") or 0.0) > 0.0)
            hm_pos = bool(lhb_hot_t1.get(code) and float(lhb_hot_t1[code].get("hot_money_net_value") or 0.0) > 0.0)
            score = (
                min(cluster_sz, 15) * 3.0
                + (10.0 if has_auc else 0.0)
                + (8.0 if org_pos else 0.0)
                + (5.0 if hm_pos else 0.0)
                + min(bar["turnover"] / 5e8, 5.0)
            )
            cands_cat.append(
                {
                    "thscode": code,
                    "exec_day": exec_day,
                    "score": round(score, 4),
                    "kind": "auction_band",
                    "min_open_pct": 1.0,
                    "max_open_pct": 6.0,
                    "meta": {
                        "cluster_size": cluster_sz,
                        "catalyst": top_kw,
                        "has_auction_opp": has_auc,
                        "org_pos": org_pos,
                    },
                }
            )
        cands_cat.sort(key=lambda x: (-x["score"], x["thscode"]))
        out[S_CATALYST_LEADER] = cands_cat[:top_k]

    # ------------------------------------------------------------------
    # 4) V4_AUCTION_OPP_ANTI_CROWD
    # ------------------------------------------------------------------
    # Require healthy official seal rate >= 0.60 (or non-red when official stats missing).
    seal_ok = True
    if official_lu_t1 and official_lu_t1.get("seal_rate") is not None:
        seal_ok = float(official_lu_t1["seal_rate"]) >= 0.60
    if seal_ok and not _is_market_retreat(v3_sent_t1, official_lu_t1, min_seal_rate=0.60):
        cands_auc: list[dict[str, Any]] = []
        for code, auc in bullish_auc_t.items():
            bar = prior_bars.get(code)
            if not bar:
                continue
            if bar.get("age", 0) <= 20 or bar["c"] > 43.0 or bar["turnover"] < 2e8:
                continue
            if code in crowded["top5_t1"] or code in crowded["top10_streak"]:
                continue
            cluster_sz = stock_clusters.get(code, (0, "", []))[0]
            score = auc["strength"] + min(cluster_sz, 5) * 0.5
            cands_auc.append(
                {
                    "thscode": code,
                    "exec_day": exec_day,
                    "score": round(score, 4),
                    "kind": "auction_band",
                    "min_open_pct": 1.0,
                    "max_open_pct": 6.0,
                    "meta": {
                        "warn_name": auc.get("warn_name"),
                        "bid_ratio": round(auc["bid_ratio"], 5),
                        "grade": auc.get("grade"),
                    },
                }
            )
        cands_auc.sort(key=lambda x: (-x["score"], x["thscode"]))
        out[S_AUCTION_ANTI_CROWD] = cands_auc[:top_k]

    return out


def _strategy_risk_params(strategy: str) -> dict[str, Any]:
    """Return fixed domain-logic stop/trailing parameters per V4 strategy."""
    if strategy == S_INST_CATALYST:
        return {"stop_pct": 0.94, "be_trigger": 1.08, "trail_trigger": 1.08, "trail_mult": 0.92, "ma_exit_age": 3, "time_stop_age": None}
    if strategy == S_HOT_AUCTION:
        return {"stop_pct": 0.95, "be_trigger": 1.06, "trail_trigger": 1.10, "trail_mult": 0.93, "ma_exit_age": 2, "time_stop_age": 4}
    if strategy == S_CATALYST_LEADER:
        return {"stop_pct": 0.94, "be_trigger": 1.08, "trail_trigger": 1.08, "trail_mult": 0.92, "ma_exit_age": 3, "time_stop_age": None}
    return {"stop_pct": 0.95, "be_trigger": 1.06, "trail_trigger": 1.10, "trail_mult": 0.93, "ma_exit_age": 3, "time_stop_age": 4}


def simulate_v4_strategy(
    days: list[str],
    bars_by_day: dict[str, dict[str, dict[str, Any]]],
    signals_by_exec_day: dict[str, list[dict[str, Any]]],
    sentiment_by_day: dict[str, dict[str, Any]],
    period: tuple[str, str],
    strategy: str,
    mode: str,
    *,
    return_curve: bool = False,
) -> dict[str, Any]:
    """Run strict daily-bar retail simulation for a single V4 capital strategy over ``period``."""
    profile = make_profile(mode)
    frictionless = mode == "theory"
    rp = _strategy_risk_params(strategy)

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

        # 1) Point-in-Time ex-date corporate actions BEFORE trading.
        held_codes = list(positions.keys())
        for code in held_codes:
            if code in today_bars:
                cash = round_cents(cash + apply_ex_date_to_position(positions[code], today_bars[code]))

        # 2) Opening auction entries (signals ready at 09:25 strictly from T-1 + T 09:25 auction).
        reserved = set(held_codes)
        start_equity = current_equity()
        loss_factor = 0.5 if consec_losses >= 2 else 1.0
        max_exposure = 0.90

        for sig in signals_by_exec_day.get(day, []):
            if cooldown > 0 or len(reserved) >= profile.max_positions:
                break
            code = sig["thscode"]
            if code in reserved or code not in today_bars or code not in prior_bars:
                continue
            bar = today_bars[code]
            ref = bar.get("ref_exact") or bar.get("prev_close") or 0.0
            up = bar.get("up") or 0.0
            if ref <= 0 or up <= 0:
                continue
            candidate_count += 1

            if not frictionless:
                blocked = reject_one_word_or_fast_board(bar)
                if blocked:
                    unfilled_queue += 1
                    continue

            open_pct = (bar["o"] / ref - 1.0) * 100.0
            if not (sig["min_open_pct"] <= open_pct <= sig["max_open_pct"]):
                continue
            raw_entry = bar["o"]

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

            positions[code] = {
                "entry_day": day,
                "shares": shares,
                "entry_price": fill_px,
                "mark": fill_px,
                "peak": fill_px,
                "cost": round_cents(amount + fee),
                "stop": round_cents(fill_px * rp["stop_pct"]),
                "take_profit": None,
                "exit_pending": False,
                "age": 0,
            }

        # 3) Intraday exits (strict T+1 lock, stop-before-target, locked limit-down carry-over).
        for code in held_codes:
            if code not in positions or code not in today_bars:
                continue
            pos = positions[code]
            if day <= pos["entry_day"]:
                continue
            bar = today_bars[code]
            dn = bar.get("dn") or 0.01

            trigger_raw: float | None = None
            if pos["exit_pending"]:
                trigger_raw = bar["o"]
            elif bar["l"] <= pos["stop"]:
                trigger_raw = min(bar["o"], pos["stop"])
            elif pos.get("take_profit") and bar["h"] >= pos["take_profit"]:
                trigger_raw = max(bar["o"], pos["take_profit"])

            if trigger_raw is None:
                continue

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

        # 4) End-of-day marking & next-session stop ratcheting.
        day_light = (sentiment_by_day.get(day) or {}).get("light", "yellow")
        for code, pos in positions.items():
            if code not in today_bars:
                continue
            bar = today_bars[code]
            pos["mark"] = bar["c"]
            pos["age"] += 1
            day_peak = bar["c"] if day == pos["entry_day"] else bar["h"]
            if day_peak > pos["peak"]:
                pos["peak"] = day_peak

            raw_ma10 = _raw_ma(bar, "ma10")
            if pos["peak"] >= pos["entry_price"] * rp["be_trigger"]:
                be_px = _fee_breakeven_price(pos, profile)
                pos["stop"] = max(pos["stop"], be_px)
            if pos["peak"] >= pos["entry_price"] * rp["trail_trigger"]:
                trail = max(raw_ma10, round_cents(pos["peak"] * rp["trail_mult"]))
                pos["stop"] = max(pos["stop"], trail)

            if pos["age"] >= rp["ma_exit_age"] and raw_ma10 > 0 and bar["c"] < raw_ma10:
                pos["exit_pending"] = True
            elif rp["time_stop_age"] is not None and pos["age"] >= rp["time_stop_age"] and bar["c"] < pos["entry_price"] * 1.02:
                pos["exit_pending"] = True
            elif strategy == S_HOT_AUCTION and pos["age"] >= 2 and day_light == "red" and bar["c"] <= pos["entry_price"] * 1.01:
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


def simulate_v4_dual_track(
    etf_days: list[str],
    etf_frames: dict[str, dict[str, Any]],
    stock_bars_by_day: dict[str, dict[str, dict[str, Any]]],
    signals_by_exec_day: dict[str, list[dict[str, Any]]],
    sentiment_by_day: dict[str, dict[str, Any]],
    period: tuple[str, str],
    sniper_strategy: str,
    mode: str,
) -> dict[str, Any]:
    """Unified ¥13,751.15 dual-track portfolio: ETF two-sleeve base + V4 capital sniper."""
    stock_profile = make_profile(mode, max_positions=1)
    etf_fee = RetailAccountProfile(
        min_commission=5.0 if mode == "retail" else 0.0,
        commission_rate=0.0 if mode == "theory" else 0.00025,
        stamp_duty_sell=0.0,
    ).fee
    etf_slip = 0.0 if mode == "theory" else 0.001
    frictionless = mode == "theory"
    rp = _strategy_risk_params(sniper_strategy)

    etf_events = {c: event_calendar(etf_days, etf_frames[c]) for c in (*etf_slow.ATTACK, etf_slow.BOND)}

    cash = stock_profile.initial_capital
    etf_held: dict[str, list[float]] = {}
    etf_prev: tuple[str | None, str | None] = (None, None)
    full_etf_desired: tuple[str | None, str | None] = (None, None)
    attack_basis: float | None = None
    stock_pos: dict[str, Any] | None = None

    equity_history = [cash]
    idle_cash: list[float] = []
    closed_pnls: list[float] = []
    fees = 0.0
    cooldown = 0
    consec_losses = 0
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

        for c, pos in etf_held.items():
            split, dividend = etf_events[c].get(day, (1, 0))
            cash += pos[0] * dividend
            pos[1] -= pos[0] * dividend
            pos[0] *= split
        if stock_pos and stock_pos["code"] in today_stk:
            cash += apply_ex_date_to_position(stock_pos, today_stk[stock_pos["code"]])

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

        sniper_candidate = None
        prior_light = (sentiment_by_day.get(prior_day) or {}).get("light") if prior_day else None
        if stock_pos is None and cooldown == 0 and prior_light == "green" and prior_day:
            for sig in signals_by_exec_day.get(day, []):
                code = sig["thscode"]
                if code not in today_stk or code not in prior_stk:
                    continue
                bar = today_stk[code]
                ref = bar.get("ref_exact") or bar.get("prev_close") or 0.0
                up = bar.get("up") or 0.0
                if ref <= 0 or up <= 0:
                    continue
                candidate_count += 1
                # Pre-open 09:25 check strictly before selling attack ETF sleeve (zero lookahead).
                if not frictionless and bar["o"] >= up * 0.96:
                    unfilled_queue += 1
                    continue
                open_pct = (bar["o"] / ref - 1.0) * 100.0
                if not (sig["min_open_pct"] <= open_pct <= sig["max_open_pct"]):
                    continue
                fill_px = min(up, round_cents(bar["o"] * (1.0 + stock_profile.slippage_bps / 10000.0)))
                if fill_px <= stock_profile.max_price_per_share:
                    sniper_candidate = (code, bar, fill_px)
                    break

        if stock_pos is not None:
            target_etf = (full_etf_desired[0], None)
            if target_etf != etf_prev:
                rebalance_etfs(day, target_etf)
        elif sniper_candidate is not None:
            target_etf = (full_etf_desired[0], None)
            if target_etf != etf_prev:
                rebalance_etfs(day, target_etf)
            code, bar, fill_px = sniper_candidate
            acct_eq = mark_equity(day, use_open=True)
            loss_factor = 0.5 if consec_losses >= 2 else 1.0
            budget = min(cash, acct_eq * stock_profile.max_single_weight * loss_factor)
            shares = int(budget / fill_px / stock_profile.lot_size) * stock_profile.lot_size
            while shares > 0 and (shares * fill_px + stock_profile.fee(shares * fill_px) > budget + 1e-6):
                shares -= stock_profile.lot_size
            if shares > 0:
                amount = round_cents(shares * fill_px)
                fee = stock_profile.fee(amount, sell=False)
                cash -= amount + fee
                fees += fee
                filled_count += 1
                stock_pos = {
                    "code": code,
                    "entry_day": day,
                    "shares": shares,
                    "entry_price": fill_px,
                    "mark": fill_px,
                    "peak": fill_px,
                    "cost": round_cents(amount + fee),
                    "stop": round_cents(fill_px * rp["stop_pct"]),
                    "exit_pending": False,
                    "age": 0,
                }
            else:
                need_attack_redeploy = True
        else:
            if full_etf_desired != (None, None) and (full_etf_desired != etf_prev or need_attack_redeploy):
                rebalance_etfs(day, full_etf_desired)
                need_attack_redeploy = False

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
                    consec_losses = consec_losses + 1 if pnl < 0 else 0
                    sniper_trades += 1
                    stock_pos = None
                    need_attack_redeploy = True

        day_light = (sentiment_by_day.get(day) or {}).get("light", "yellow")
        if stock_pos and stock_pos["code"] in today_stk:
            bar = today_stk[stock_pos["code"]]
            stock_pos["mark"] = bar["c"]
            stock_pos["age"] += 1
            day_peak = bar["c"] if day == stock_pos["entry_day"] else bar["h"]
            if day_peak > stock_pos["peak"]:
                stock_pos["peak"] = day_peak
            raw_ma10 = _raw_ma(bar, "ma10")
            if stock_pos["peak"] >= stock_pos["entry_price"] * rp["be_trigger"]:
                be_px = _fee_breakeven_price(stock_pos, stock_profile)
                stock_pos["stop"] = max(stock_pos["stop"], be_px)
            if stock_pos["peak"] >= stock_pos["entry_price"] * rp["trail_trigger"]:
                stock_pos["stop"] = max(stock_pos["stop"], raw_ma10, round_cents(stock_pos["peak"] * rp["trail_mult"]))
            if stock_pos["age"] >= rp["ma_exit_age"] and raw_ma10 > 0 and bar["c"] < raw_ma10:
                stock_pos["exit_pending"] = True
            elif rp["time_stop_age"] is not None and stock_pos["age"] >= rp["time_stop_age"] and bar["c"] < stock_pos["entry_price"] * 1.02:
                stock_pos["exit_pending"] = True
            elif sniper_strategy == S_HOT_AUCTION and stock_pos["age"] >= 2 and day_light == "red" and bar["c"] <= stock_pos["entry_price"] * 1.01:
                stock_pos["exit_pending"] = True

        eq = mark_equity(day, use_open=False)
        equity_history.append(eq)
        idle_cash.append(cash)

        if cooldown > 0:
            cooldown -= 1
        elif any(
            eq <= max(equity_history[-win:]) * (1.0 - cut)
            for win, cut in ((5, 0.04), (20, 0.06))
        ):
            cooldown = stock_profile.cooldown_days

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


def evaluate_v4_promotion_gate(strategy_report: dict[str, Any]) -> dict[str, Any]:
    """Strict Item 49 promotion gate (both halves positive + OOS quality bars; paper-only, never live)."""
    h1 = strategy_report["IS_H1"]["retail"]
    h2 = strategy_report["OOS_H2"]["retail"]
    checks = {
        "is_h1_positive": h1["total_return"] > 0.0,
        "oos_h2_positive": h2["total_return"] > 0.0,
        "oos_h2_annualized_ge_12pct": h2["annualized"] >= 0.12,
        "oos_h2_max_dd_le_12pct": h2["max_drawdown"] <= 0.12,
        "oos_h2_payoff_ge_1_5": (h2["payoff"] or 0.0) >= 1.5,
        "oos_h2_trades_ge_10": h2["trades"] >= 10,
    }
    passed = all(checks.values())
    return {
        "rating": "CANDIDATE_READY" if passed else "RESEARCH_ONLY",
        "paper_eligible": passed,
        "live_eligible": False,
        "checks": checks,
    }


def _aggregate_lhb_hot_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    """Aggregate ``lhb_hot`` rows per ``(trade_date, thscode)`` excluding retail Lhasa seats.

    Mirrors ``lhb_org`` priority: strictly prefers ``range_days == 1`` over 3-day boards so
    3-day records never overwrite 1-day net sells or inflate 1-day seat counts. Uses summed
    non-retail ``seat_net_value`` / ``seat_net_rate`` when available so excluded ``T王`` flows
    do not contaminate genuine hot-money net buying.
    """
    grouped: dict[tuple[str, str], dict[int, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if is_retail_lhasa_seat(r.get("seat_name")):
            continue
        day = str(r.get("trade_date") or "")
        code = str(r.get("thscode") or "")
        if not day or not code:
            continue
        rd = int(r.get("range_days") or 1)
        grouped[(day, code)][rd].append(r)

    lhb_hot_by_day: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for (day, code), by_rd in grouped.items():
        chosen_rd = 1 if 1 in by_rd else min(by_rd.keys())
        bucket = by_rd[chosen_rd]
        seat_names: set[str] = set()
        seat_net_vals: list[float] = []
        seat_net_rates: list[float] = []
        concepts: list[str] = []
        for r in bucket:
            sname = str(r.get("seat_name") or "").strip()
            if sname:
                seat_names.add(sname)
            if r.get("seat_net_value") is not None:
                seat_net_vals.append(float(r["seat_net_value"]))
            if r.get("seat_net_rate") is not None:
                seat_net_rates.append(float(r["seat_net_rate"]))
            if not concepts:
                raw_c = r.get("concepts")
                if isinstance(raw_c, list):
                    concepts = raw_c
                else:
                    try:
                        concepts = json.loads(r.get("concepts_json") or "[]")
                    except Exception:
                        concepts = []
        first = bucket[0]
        hm_net = sum(seat_net_vals) if seat_net_vals else float(first.get("hot_money_net_value") or 0.0)
        hm_rate = sum(seat_net_rates) if seat_net_rates else float(first.get("hot_money_net_rate") or 0.0)
        lhb_hot_by_day[day][code] = {
            "thscode": code,
            "range_days": chosen_rd,
            "net_value": float(first.get("net_value") or 0.0),
            "hot_money_net_value": hm_net,
            "hot_money_net_rate": hm_rate,
            "seat_names": seat_names,
            "seat_count": len(seat_names),
            "concepts": concepts,
        }
    return lhb_hot_by_day


def _load_v4_sqlite_tables(
    db_path: Path,
) -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[str, dict[str, dict[str, Any]]],
    dict[str, dict[str, dict[str, Any]]],
    dict[str, dict[str, int]],
    dict[str, dict[str, Any]],
    dict[str, list[dict[str, Any]]],
]:
    """Load all 6 tables from ``capital_v4.sqlite`` into memory indexed by ``trade_date``."""
    con = sqlite3.connect(str(db_path), timeout=20.0)
    con.row_factory = sqlite3.Row
    try:
        auction_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in con.execute("SELECT * FROM auction_opps ORDER BY trade_date, page, seq"):
            auction_by_day[r["trade_date"]].append(dict(r))

        lhb_org_by_day: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for r in con.execute("SELECT * FROM lhb_org ORDER BY trade_date, range_days ASC"):
            d = dict(r)
            try:
                d["concepts"] = json.loads(d.get("concepts_json") or "[]")
            except Exception:
                d["concepts"] = []
            prev = lhb_org_by_day[r["trade_date"]].get(r["thscode"])
            # Prefer 1-day board over 3-day board if both exist, otherwise higher org_net_value.
            if prev is None or (d["range_days"] == 1 and prev["range_days"] != 1) or (
                d["range_days"] == prev["range_days"]
                and float(d.get("org_net_value") or 0.0) > float(prev.get("org_net_value") or 0.0)
            ):
                lhb_org_by_day[r["trade_date"]][r["thscode"]] = d

        hot_rows = [dict(r) for r in con.execute("SELECT * FROM lhb_hot ORDER BY trade_date, range_days ASC")]
        lhb_hot_by_day = _aggregate_lhb_hot_rows(hot_rows)

        hot_by_day: dict[str, dict[str, int]] = defaultdict(dict)
        for r in con.execute("SELECT trade_date, rank, thscode FROM hot_stocks"):
            hot_by_day[r["trade_date"]][r["thscode"]] = int(r["rank"])

        lu_by_day: dict[str, dict[str, Any]] = {}
        for r in con.execute("SELECT * FROM limit_up_stats"):
            lu_by_day[r["trade_date"]] = dict(r)

        anomaly_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in con.execute("SELECT * FROM anomaly_events"):
            d = dict(r)
            try:
                d["keywords"] = json.loads(d.get("keywords_json") or "[]")
            except Exception:
                d["keywords"] = []
            anomaly_by_day[r["trade_date"]].append(d)

        return auction_by_day, lhb_org_by_day, lhb_hot_by_day, hot_by_day, lu_by_day, anomaly_by_day
    finally:
        con.close()


def _load_duckdb_bars_and_sentiment(
    start_date: str,
    end_date: str,
    active_codes: set[str],
    v3_db_path: Path | None = None,
) -> tuple[list[str], dict[str, dict[str, dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Load trading calendar, sentiment, and daily bars for candidate stocks from ``v3_panel.duckdb``."""
    duckdb = _import_duckdb()
    path = v3_db_path or (CACHE_DIR / "v3_panel.duckdb")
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
            WHERE day >= DATE '2025-12-01' AND day <= CAST(? AS DATE)
            ORDER BY day
            """,
            [end_date],
        ).fetchall()
        cols = [d[0] for d in con.description]
        sentiment_by_day = {r[0]: dict(zip(cols, r)) for r in sent_rows}
        days = [r[0] for r in sent_rows]

        bars_by_day: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        if active_codes:
            con.execute("CREATE TEMP TABLE v4_codes (thscode VARCHAR);")
            con.executemany("INSERT INTO v4_codes VALUES (?)", [(c,) for c in sorted(active_codes)])
            bar_rows = con.execute(
                """
                SELECT p.day::VARCHAR AS day, p.thscode, p.o, p.h, p.l, p.c, p.turnover,
                       p.age, p.prev_close, p.div_cash, p.bonus, p.rights, p.ref_exact,
                       p.up, p.dn, p.idx, p.ma10, p.ma20
                FROM panel p
                JOIN v4_codes v ON p.thscode = v.thscode
                WHERE p.day >= DATE '2025-12-01' AND p.day <= CAST(? AS DATE)
                """,
                [end_date],
            ).fetchall()
            for r in bar_rows:
                bars_by_day[r[0]][r[1]] = {
                    "o": r[2],
                    "h": r[3],
                    "l": r[4],
                    "c": r[5],
                    "turnover": r[6],
                    "age": r[7],
                    "prev_close": r[8],
                    "div_cash": r[9],
                    "bonus": r[10],
                    "rights": r[11],
                    "ref_exact": r[12],
                    "up": r[13],
                    "dn": r[14],
                    "idx": r[15],
                    "ma10": r[16],
                    "ma20": r[17],
                }
        return days, bars_by_day, sentiment_by_day
    finally:
        con.close()


def _summarize_capital_environment(
    days: list[str],
    lu_by_day: dict[str, dict[str, Any]],
    lhb_org_by_day: dict[str, dict[str, dict[str, Any]]],
    lhb_hot_by_day: dict[str, dict[str, dict[str, Any]]],
    auction_by_day: dict[str, list[dict[str, Any]]],
    anomaly_by_day: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Summarize real official capital/auction/catalyst activity across H1, H2, and FULL_1Y."""
    windows = {
        "IS_H1": IS_H1_WINDOW,
        "OOS_H2": OOS_H2_WINDOW,
        "FULL_1Y": FULL_1Y_WINDOW,
    }
    summary: dict[str, Any] = {}
    overall_kw_days: Counter[str] = Counter()

    for label, (w_start, w_end) in windows.items():
        w_days = [d for d in days if w_start <= d <= w_end]
        seal_rates = [float(lu_by_day[d]["seal_rate"]) for d in w_days if d in lu_by_day and lu_by_day[d].get("seal_rate") is not None]
        lu_counts = [int(lu_by_day[d]["limit_up_stock_count"] or 0) for d in w_days if d in lu_by_day]
        open_counts = [int(lu_by_day[d]["open_stock_count"] or 0) for d in w_days if d in lu_by_day]
        org_pos_counts = [
            sum(1 for rec in lhb_org_by_day.get(d, {}).values() if float(rec.get("org_net_value") or 0.0) >= 2e7)
            for d in w_days
            if d in lhb_org_by_day
        ]
        hot_pos_counts = [
            sum(1 for rec in lhb_hot_by_day.get(d, {}).values() if float(rec.get("hot_money_net_value") or 0.0) > 0.0)
            for d in w_days
            if d in lhb_hot_by_day
        ]
        auc_bull_counts = [
            len(filter_preopen_bullish_auctions(auction_by_day[d]))
            for d in w_days
            if d in auction_by_day
        ]
        cluster4_days = 0
        for d in w_days:
            if d not in anomaly_by_day:
                continue
            kw_cnts, _ = compute_catalyst_clusters(anomaly_by_day[d])
            big_kws = [kw for kw, cnt in kw_cnts.items() if cnt >= 4]
            if big_kws:
                cluster4_days += 1
            if label == "FULL_1Y":
                for kw in big_kws:
                    overall_kw_days[kw] += 1

        summary[label] = {
            "trading_days": len(w_days),
            "official_lu_days": len(seal_rates),
            "avg_official_seal_rate": round(mean(seal_rates), 4) if seal_rates else None,
            "avg_official_limit_up": round(mean(lu_counts), 1) if lu_counts else None,
            "avg_official_broken": round(mean(open_counts), 1) if open_counts else None,
            "avg_org_net_ge20m_stocks": round(mean(org_pos_counts), 1) if org_pos_counts else None,
            "avg_hot_net_pos_stocks": round(mean(hot_pos_counts), 1) if hot_pos_counts else None,
            "avg_0925_bullish_auction_opps": round(mean(auc_bull_counts), 1) if auc_bull_counts else None,
            "days_with_cluster_ge4": cluster4_days,
        }

    summary["top_catalyst_themes_1y"] = [
        {"keyword": kw, "cluster_ge4_days": cnt}
        for kw, cnt in overall_kw_days.most_common(12)
    ]
    return summary


def run_v4_research(
    *,
    v4_db_path: Path | None = None,
    v3_db_path: Path | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Run full 1-year v4 empirical backtest (IS_H1 vs OOS_H2 + dual-track comparison)."""
    sqlite_path = v4_db_path or DEFAULT_DB_PATH
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"v4 SQLite store not found at {sqlite_path}; run cn_capital_v4_store.py first.")

    store_meta = summarize_store(sqlite_path)
    auction_by_day, lhb_org_by_day, lhb_hot_by_day, hot_by_day, lu_by_day, anomaly_by_day = _load_v4_sqlite_tables(sqlite_path)

    # Collect union of all candidate thscodes appearing in any v4 dataset so DuckDB bar extraction is fast & exact.
    active_codes: set[str] = set()
    for rows in auction_by_day.values():
        for r in rows:
            active_codes.add(r["thscode"])
    for mp in lhb_org_by_day.values():
        active_codes.update(mp.keys())
    for mp in lhb_hot_by_day.values():
        active_codes.update(mp.keys())
    for rows in anomaly_by_day.values():
        for r in rows:
            active_codes.add(r["thscode"])

    days, bars_by_day, sentiment_by_day = _load_duckdb_bars_and_sentiment(
        FULL_1Y_WINDOW[0],
        FULL_1Y_WINDOW[1],
        active_codes,
        v3_db_path=v3_db_path,
    )

    # Build strict Point-in-Time daily signals for each execution session T.
    signals_by_strategy: dict[str, dict[str, list[dict[str, Any]]]] = {
        s: {} for s in V4_STRATEGIES
    }
    for i, day in enumerate(days):
        if day < FULL_1Y_WINDOW[0] or day > FULL_1Y_WINDOW[1]:
            continue
        if i == 0:
            continue
        prior_day = days[i - 1]
        prior2_day = days[i - 2] if i >= 2 else None
        day_sigs = build_signals_for_day(
            exec_day=day,
            prior_bars=bars_by_day.get(prior_day, {}),
            v3_sent_t1=sentiment_by_day.get(prior_day),
            official_lu_t1=lu_by_day.get(prior_day),
            lhb_org_t1=lhb_org_by_day.get(prior_day, {}),
            lhb_hot_t1=lhb_hot_by_day.get(prior_day, {}),
            hot_t1=hot_by_day.get(prior_day, {}),
            hot_t2=hot_by_day.get(prior2_day, {}) if prior2_day else {},
            anomaly_t1=anomaly_by_day.get(prior_day, []),
            auction_t=auction_by_day.get(day, []),
        )
        for strat in V4_STRATEGIES:
            if day_sigs[strat]:
                signals_by_strategy[strat][day] = day_sigs[strat]

    windows = {
        "IS_H1": IS_H1_WINDOW,
        "OOS_H2": OOS_H2_WINDOW,
        "FULL_1Y": FULL_1Y_WINDOW,
    }

    strategies_out: dict[str, Any] = {}
    for strat in V4_STRATEGIES:
        s_res: dict[str, Any] = {
            "name": STRATEGY_LABELS[strat],
            "description": STRATEGY_DESCRIPTIONS[strat],
            "signal_days": len(signals_by_strategy[strat]),
        }
        for label, period in windows.items():
            s_res[label] = {
                mode: simulate_v4_strategy(
                    days,
                    bars_by_day,
                    signals_by_strategy[strat],
                    sentiment_by_day,
                    period,
                    strat,
                    mode,
                )
                for mode in ("retail", "no_minimum", "theory")
            }
        gate = evaluate_v4_promotion_gate(s_res)
        s_res["rating"] = gate["rating"]
        s_res["promotion_gate"] = gate
        strategies_out[strat] = s_res

    # Strictly select best V4 capital strategy using IS_H1 (first half) retail return ONLY (zero OOS peeking!).
    def is_h1_rank(s: str) -> tuple[float, float]:
        m = strategies_out[s]["IS_H1"]["retail"]
        return (m["total_return"], -m["max_drawdown"])

    best_is_v4 = max(V4_STRATEGIES, key=is_h1_rank)

    # Dual-track comparison on the exact same 1-year period (IS_H1, OOS_H2, FULL_1Y).
    etf_days, etf_frames = etf_rot.load()
    etf_frames = dict(etf_frames)
    etf_frames[etf_slow.BOND] = etf_rot.history(etf_slow.BOND)

    dual_comparison: dict[str, Any] = {
        "common_period": list(FULL_1Y_WINDOW),
        "selected_sniper_by_is_h1": best_is_v4,
        "selected_sniper_label": STRATEGY_LABELS[best_is_v4],
        "selection_rule": "Strictly selected by IS_H1 (2025-12-18 ~ 2026-06-30) retail total_return (zero OOS_H2 peeking).",
        "tracks": {
            "ETF_ONLY": {"name": STRATEGY_LABELS[etf_slow.NAME]},
            "BEST_V4_CAPITAL_ONLY": {"name": f"纯 V4 资金策略对照（{STRATEGY_LABELS[best_is_v4]}）"},
            S_DUAL_V4: {"name": STRATEGY_LABELS[S_DUAL_V4], "description": STRATEGY_DESCRIPTIONS[S_DUAL_V4]},
        },
    }
    for label, period in windows.items():
        dual_comparison["tracks"]["ETF_ONLY"][label] = {
            mode: simulate_etf_only(etf_days, etf_frames, period, mode)
            for mode in ("retail", "no_minimum", "theory")
        }
        dual_comparison["tracks"]["BEST_V4_CAPITAL_ONLY"][label] = {
            mode: simulate_v4_strategy(
                days,
                bars_by_day,
                signals_by_strategy[best_is_v4],
                sentiment_by_day,
                period,
                best_is_v4,
                mode,
            )
            for mode in ("retail", "no_minimum", "theory")
        }
        dual_comparison["tracks"][S_DUAL_V4][label] = {
            mode: simulate_v4_dual_track(
                etf_days,
                etf_frames,
                bars_by_day,
                signals_by_strategy[best_is_v4],
                sentiment_by_day,
                period,
                best_is_v4,
                mode,
            )
            for mode in ("retail", "no_minimum", "theory")
        }

    etf_1y = dual_comparison["tracks"]["ETF_ONLY"]["FULL_1Y"]["retail"]
    dual_1y = dual_comparison["tracks"][S_DUAL_V4]["FULL_1Y"]["retail"]
    etf_h2 = dual_comparison["tracks"]["ETF_ONLY"]["OOS_H2"]["retail"]
    dual_h2 = dual_comparison["tracks"][S_DUAL_V4]["OOS_H2"]["retail"]
    dual_comparison["verdict"] = {
        "full_1y_return_delta": round(dual_1y["total_return"] - etf_1y["total_return"], 6),
        "full_1y_dd_delta": round(dual_1y["max_drawdown"] - etf_1y["max_drawdown"], 6),
        "full_1y_sharpe_delta": round(dual_1y["sharpe"] - etf_1y["sharpe"], 4),
        "oos_h2_return_delta": round(dual_h2["total_return"] - etf_h2["total_return"], 6),
        "oos_h2_dd_delta": round(dual_h2["max_drawdown"] - etf_h2["max_drawdown"], 6),
        "oos_h2_sharpe_delta": round(dual_h2["sharpe"] - etf_h2["sharpe"], 4),
        "improves_full_1y_sharpe": dual_1y["sharpe"] > etf_1y["sharpe"],
        "improves_oos_h2_sharpe": dual_h2["sharpe"] > etf_h2["sharpe"],
    }

    # Latest day paper-only candidates (strictly ONLY if rated CANDIDATE_READY, never live).
    latest_day = FULL_1Y_WINDOW[1]
    paper_candidates: list[dict[str, Any]] = []
    for strat in V4_STRATEGIES:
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
                            "score": sig["score"],
                            "close": bar["c"],
                            "signal": sig,
                        }
                    )

    env_summary = _summarize_capital_environment(
        days, lu_by_day, lhb_org_by_day, lhb_hot_by_day, auction_by_day, anomaly_by_day
    )
    study_days = [d for d in days if FULL_1Y_WINDOW[0] <= d <= FULL_1Y_WINDOW[1]]

    report = {
        "schema_version": 4,
        "generated_as_of": latest_day,
        "data_meta": {
            "source": "同花顺官方数据 API（09:25 竞价机会 + 龙虎榜机构/游资 + 历史热股榜 + 官方涨停统计 + A股异动归因）× 全市场日K DuckDB 面板",
            "study_trading_days": len(study_days),
            "study_window": list(FULL_1Y_WINDOW),
            "datasets": store_meta.get("datasets", {}),
            "fetch_status": store_meta.get("fetch_status", {}),
            "last_fetch_summary": store_meta.get("last_fetch_summary"),
            "active_candidate_universe": len(active_codes),
        },
        "windows": {
            "IS_H1": list(IS_H1_WINDOW),
            "OOS_H2": list(OOS_H2_WINDOW),
            "FULL_1Y": list(FULL_1Y_WINDOW),
        },
        "account_profile": asdict(make_profile("retail")),
        "promotion_gate_rules": {
            "is_h1_positive": "前半段发现期 IS_H1 (2025-12-18~2026-06-30) retail 累计收益 > 0",
            "oos_h2_positive": "后半段留出盲测期 OOS_H2 (2026-07-01~2026-12-17) retail 累计收益 > 0",
            "oos_h2_annualized_ge_12pct": "后半段留出期 retail 年化 >= 12%",
            "oos_h2_max_dd_le_12pct": "后半段留出期 retail 最大回撤 <= 12%",
            "oos_h2_payoff_ge_1_5": "后半段留出期 retail 盈亏比 >= 1.5",
            "oos_h2_trades_ge_10": "后半段留出期 retail 平仓 >= 10 笔",
            "note": "仅全部 6 项硬指标达标时评为 CANDIDATE_READY（仅限 mode=paper 前瞻观察，绝不越权进 live）；否则全部诚实标为 RESEARCH_ONLY。",
        },
        "caveats": {
            "api_lookback_window": "同花顺官方历史龙虎榜/热股榜/涨停统计/竞价机会接口严格限定滚动近 1 自然年（截至 2026-12-20 最早覆盖至 2025-12-22）；2025-12-18 与 2025-12-19 两日接口返回超出 1 年窗口，策略在该两日自然空仓，不向后回填也不偷看未来。",
            "hot_stocks_upstream_gap": "历史热股榜在 2026-07-17 上游接口返回 5003 Data source unavailable，实际覆盖 239/240 个交易日（缺失当日拥挤度过滤退化为空集，不做向前/向后插值）。",
            "retail_lhasa_seat_filter": "同花顺游资龙虎榜（hot_money）将东财拉萨散户席位命名为「T王」（占原始记录 6,430/14,811 = 43.4%）；聚合阶段已显式剔除「T王」及拉萨/散户别名，并优先采用 range_days=1 日榜汇总真实非拉萨游资席位净买额。",
            "point_in_time_causality": "严格零未来函数：T 日开盘决策仅可使用 T-1 盘后已披露的龙虎榜、热股榜、涨停统计与异动归因，以及 T 日 09:25:59 前形成的集合竞价机会；绝不读取 T 日收盘后的龙虎榜/热股/异动信息。",
            "auction_page_coverage": "官方集合竞价机会按日拉取默认排序前 2 页（每页 20 条，共最多 40 条高优机会）并剔除 ST 与看空砸盘信号，代表盘前核心抢筹机会而非全市场 5,000+ 股完整逐笔竞价委托簿。",
            "execution_assumptions": "沿用严苛 1.37 万普通散户撮合裁判：100 股整数倍、最多 2 只、单票 ≤45%、股价 ≤45 元、最低 5 元佣金+万2.5+卖出千0.5印花税+双边 25 bps 滑点；严拒一字板与高开秒板（UNFILLED_ONE_WORD/FAST_BOARD）、严格 T+1 锁仓、一字跌停顺延卖出、盘中先止损后止盈（最悲观顺序）；双轨组合统一接入全市场情绪绿灯门控、3 日回撤冷静期与连亏≥2笔 0.5× 减半风控。",
            "sample_length_warning": "近 1 年样本（约 240 个交易日，半年度留出约 117 个交易日）仍属单一年度行情周期（2026 震荡分化市），统计检验力有限，即便有策略达标也仅可进模拟盘（paper）长期前瞻观察，绝不可直接用于实盘重仓。",
        },
        "capital_environment_summary": env_summary,
        "strategies": strategies_out,
        "dual_track": dual_comparison,
        "paper_candidates": paper_candidates,
    }

    dest = output_path or (Path(__file__).resolve().parent / "docs" / "cn-backtest-v4-capital.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return report


def _print_summary(report: dict[str, Any]) -> None:
    dm = report["data_meta"]
    print(f"=== V4 Capital Behavior Lab ({dm['study_trading_days']} trading days, {dm['study_window'][0]}..{dm['study_window'][1]}) ===")
    for ds, info in dm.get("datasets", {}).items():
        print(f"  dataset {ds:16s}: {info['rows']:7d} rows across {info['days']:3d} days ({info['min_date']}..{info['max_date']})")
    for strat in V4_STRATEGIES:
        s = report["strategies"][strat]
        print(f"\n[{strat}] {s['name']} -> {s['rating']} (sig_days={s['signal_days']})")
        print("  Gate checks:", s["promotion_gate"]["checks"])
        for label in ("IS_H1", "OOS_H2", "FULL_1Y"):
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
    print(f"\n=== V4 Dual-Track Comparison (IS_H1 selected sniper: {dt['selected_sniper_by_is_h1']}) ===")
    for tid in ("ETF_ONLY", "BEST_V4_CAPITAL_ONLY", S_DUAL_V4):
        print(f"\n  Track: {tid} ({dt['tracks'][tid]['name']})")
        for label in ("IS_H1", "OOS_H2", "FULL_1Y"):
            r = dt["tracks"][tid][label]["retail"]
            nm = dt["tracks"][tid][label]["no_minimum"]
            print(
                f"    {label:7s} | retail: ret={r['total_return']*100:+6.2f}% (repo {r['with_cash_repo']*100:+6.2f}%) "
                f"cagr={r['annualized']*100:+6.2f}% dd={r['max_drawdown']*100:5.2f}% sh={r['sharpe']:+5.2f} "
                f"tr={r['trades']:3d} fee=¥{r['fees']:5.1f} | noMin={nm['total_return']*100:+6.2f}%"
            )
    print("\n  Verdict:", dt["verdict"])


if __name__ == "__main__":
    rep = run_v4_research()
    _print_summary(rep)
