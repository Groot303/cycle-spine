"""Rules operate on a completed session. Signal orders expire next session."""
from statistics import mean

MOM = "V2_MOMENTUM_LEADER_SWING"
REV = "V2_OVERSOLD_MEAN_REVERT"
AUC = "V2_AUCTION_WEAK_TO_STRONG"
RET = "V2_FIRST_BOARD_RETEST"
PORT = "V2_ADAPTIVE_PORTFOLIO"
FAMILIES = (MOM, REV, AUC, RET)


def regime(breadth, index_votes):
    if index_votes >= 2 and breadth >= .55:
        return "green"
    if index_votes == 0 or breadth < .30:
        return "red"
    return "yellow"


def signals(row, light, rank):
    if row.st or row.close > 40 or row.amount < 50_000_000 or light == "red":
        return
    if light == "green" and rank >= .8 and row.adj >= row.high20 and row.volume > row.vol5:
        yield MOM, rank, dict(kind="auction_band", min_open_pct=-2, max_open_pct=3)
    if light == "yellow" and row.deviation < -.06 and row.close > row.open and row.turn >= 1:
        yield REV, -row.deviation, dict(kind="intraday_pullback", target_price=row.close*.99)
    if light == "green" and rank >= .92 and 2 <= row.turn <= 12 and row.daily < 0:
        yield AUC, rank, dict(kind="auction_band", min_open_pct=1.5, max_open_pct=6)
    if light == "green" and row.first_recent and row.daily < 0 and row.turn < row.turn5 and row.adj > row.ma10:
        yield RET, rank, dict(kind="auction_band", min_open_pct=-2, max_open_pct=3)
