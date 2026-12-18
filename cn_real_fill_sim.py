"""Daily-bar execution model. Stops ratchet after the close for the next session."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP


def cents(value):
    return float(Decimal(str(round(value, 10))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def price_limits(code, previous_close, st=False):
    rate = 30 if code.startswith(("8", "4", "92")) else 20 if code.startswith(("300", "301", "688", "689")) else 5 if st else 10
    prev = Decimal(str(previous_close))
    return tuple(cents(prev * (100 + sign * rate) / 100) for sign in (-1, 1))


def queue_block(bar, up, board):
    opening, low = bar["open"], bar["low"]
    turnover = bar.get("turnover_pct")
    if opening >= up*.998 and (low >= up*.998 or turnover is None or turnover < 1.5):
        return "UNFILLED_ONE_WORD"
    if board and opening >= up*.96 and low >= opening*.995:
        return "UNFILLED_FAST_BOARD"
    return None


@dataclass(frozen=True)
class RetailAccountProfile:
    initial_capital: float = 13751.15
    lot_size: int = 100
    max_positions: int = 2
    max_single_weight: float = .45
    max_price_per_share: float = 45.
    min_commission: float = 5.
    commission_rate: float = .00025
    stamp_duty_sell: float = .0005
    slippage_bps: float = 25.
    cooldown_days: int = 3

    def fee(self, amount, sell=False):
        return cents(max(self.min_commission, amount * self.commission_rate)
                     + (amount * self.stamp_duty_sell if sell else 0))


class RetailAccount:
    def __init__(self, profile=None, frictionless=False):
        self.frictionless = frictionless
        self.profile = profile or RetailAccountProfile()
        self.cash = self.profile.initial_capital
        self.positions = {}
        self.cooldown = self.losses = 0
        self.equity_history = [self.cash]
        self.fees = 0.
        self.results = []

    def equity(self):
        return self.cash + sum(p["mark"] * p["shares"] for p in self.positions.values())

    def buy(self, code, day, bar, signal, exposure=.8):
        p = self.profile
        if self.cooldown or code in self.positions or len(self.positions) >= p.max_positions:
            return "UNFILLED_ACCOUNT"
        down, up = price_limits(code, bar["prev_close"], bar.get("st", False))
        opening, low, high = bar["open"], bar["low"], bar["high"]
        kind = signal["kind"]
        if kind == "auction_band":
            pct = round((opening / bar["prev_close"] - 1) * 100, 6)
            if not signal["min_open_pct"] <= pct <= signal["max_open_pct"]:
                return "UNFILLED_OUT_OF_BAND"
            raw = opening
        elif kind == "intraday_pullback":
            if low > signal["target_price"] or (not self.frictionless and high <= down * 1.002):
                return "UNFILLED_NO_TRIGGER"
            raw = min(opening, signal["target_price"])
        elif kind in ("turnover_board", "overnight_board"):
            if high < up:
                return "UNFILLED_NO_TRIGGER"
            raw = up
        else:
            raise ValueError(kind)
        if not self.frictionless:
            blocked = queue_block(bar, up, kind in ("turnover_board","overnight_board"))
            if blocked:
                return blocked
        price = min(high, up, cents(raw * (1 + p.slippage_bps / 10000)))
        equity = self.equity()
        factor = .5 if self.losses >= 2 else 1.
        budget = min(equity * p.max_single_weight * factor, self.cash,
                     equity * exposure * factor - (equity - self.cash))
        shares = int(budget / price / p.lot_size) * p.lot_size
        if shares * price + p.fee(shares * price) > budget:
            shares -= p.lot_size
        if shares <= 0 or price > p.max_price_per_share:
            return "UNFILLED_SIZE"
        amount = shares * price
        fee = p.fee(amount)
        self.cash = cents(self.cash - amount - fee)
        self.fees += fee
        self.positions[code] = dict(day=day, shares=shares, price=price, mark=price,
                                    cost=amount + fee, stop=max(cents(price * .95), signal.get("support", 0)),
                                    locked=False)
        return "FILLED"

    def exit_on_bar(self, code, day, bar):
        pos = self.positions[code]
        if day <= pos["day"]:
            return "HELD_T_PLUS_ONE"
        if not pos["locked"] and bar["low"] > pos["stop"]:
            return "HELD"
        down, _ = price_limits(code, bar["prev_close"], bar.get("st", False))
        if not self.frictionless and bar["open"] <= down * 1.002 and bar["high"] <= down * 1.002:
            pos["locked"] = True
            return "HELD_LOCKED_LIMIT_DOWN"
        raw = bar["open"] if pos["locked"] else min(bar["open"], pos["stop"])
        price = max(0 if self.frictionless else down, bar["low"], cents(raw * (1 - self.profile.slippage_bps / 10000)))
        amount = price * pos["shares"]
        fee = self.profile.fee(amount, sell=True)
        pnl = cents(amount - fee - pos["cost"])
        self.results.append(pnl)
        self.losses = self.losses + 1 if pnl < 0 else 0
        self.cash = cents(self.cash + amount - fee)
        self.fees += fee
        del self.positions[code]
        return "SOLD"

    def close_session(self, bars):
        for code, pos in self.positions.items():
            if code not in bars:
                continue
            bar = bars[code]
            pos["mark"] = bar["close"]
            # A buy-day high can precede an intraday fill. Use that day's close.
            peak = bar["close"] if bar.get("date",pos["day"]) == pos["day"] else bar["high"]
            if peak >= pos["price"] * 1.05:
                size = pos["shares"]
                exit_fee = self.profile.fee(pos["cost"] * 1.01, sell=True)
                floor = (pos["cost"] + exit_fee) / size / (1 - self.profile.slippage_bps / 10000)
                pos["stop"] = max(pos["stop"], cents(max(pos["price"] * 1.006, floor) + .005))
            if peak >= pos["price"] * 1.10:
                pos["stop"] = max(pos["stop"], cents(peak * .95))
        equity = self.equity()
        self.equity_history.append(equity)
        if self.cooldown:
            self.cooldown -= 1
        elif any(equity <= max(self.equity_history[-window:]) * (1 - threshold)
                 for window, threshold in ((5, .03), (20, .05))):
            self.cooldown = self.profile.cooldown_days
