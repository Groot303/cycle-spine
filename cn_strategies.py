"""Signals consume completed sessions only."""
from statistics import mean
from cn_real_fill_sim import price_limits

STRATEGIES = ("S1_TREND_CORE_PULLBACK", "S2_FIRST_BOARD_RETEST",
              "S3_AUCTION_WEAK_TO_STRONG", "S4_TURNOVER_BOARD")


def candidate(code, bars, strategy, light):
    if len(bars) < 20 or light == "red" or (light == "yellow" and strategy in STRATEGIES[2:]):
        return
    b = bars[-1]
    close = b["close"]
    ma5 = mean(row["close"] for row in bars[-5:])
    ma10 = mean(row["close"] for row in bars[-10:])
    vol = mean(row["volume"] for row in bars[-10:-1])
    if strategy == STRATEGIES[0]:
        if ma5 > ma10 and ma5 * .98 <= close <= ma5 * 1.02 and b["volume"] < vol and max(row["volume"] for row in bars[-10:-1]) > 1.5 * vol:
            return dict(kind="intraday_pullback", target_price=round(ma5, 2))
    if strategy == STRATEGIES[1]:
        boards = [i for i in range(-8, 0) if bars[i]["close"] >= price_limits(code, bars[i]["prev_close"])[1]]
        if len(boards) == 1 and boards[0] in (-4, -3, -2) and b["volume"] < vol and close >= .98 * ma5 and b["high"] <= close * 1.03:
            return dict(kind="intraday_pullback", target_price=round(min(ma5, bars[boards[0]]["close"]), 2))
    if strategy in STRATEGIES[2:] and close >= max(row["close"] for row in bars[-10:]) and b["volume"] > vol * 1.3:
        if strategy == STRATEGIES[2]:
            return dict(kind="auction_band", min_open_pct=1.5, max_open_pct=6.)
        return dict(kind="turnover_board")
