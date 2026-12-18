"""Strategy logic for the dip-buy rule. No broker code here, so it can be
replayed on historical data and reused by the live bot.

Rule (from the backtest):
  * Market filter: equal-weight basket of the universe; its 20-day moving
    average must be higher than it was 5 trading days ago.
  * Signal: stock closed down 2 days in a row, total drop <= -5%.
  * Entry: buy near the close of the 2nd down day.
  * Exit (checked once a day, near the close), first that applies:
      1. -10% or more below entry         -> stop-loss (set stop_loss to null to turn off)
      2. +3% or more above entry          -> with ride_winners on, start "riding":
           keep holding while it keeps closing higher; sell at the first
           close below the previous close, if it falls back below the entry
           price, or after ride_max_days. (ride_winners off -> sell at +3%.)
      3. day 3 or later and in any profit -> early profit exit
      4. day 5                            -> time exit (not while riding)
  * Sizing: first trade = 20% of starting capital; after each closed trade
    the trade size changes by 50% of that trade's profit or loss.
"""
from __future__ import annotations
import json
from dataclasses import dataclass, field, asdict


@dataclass
class Config:
    universe: list = field(default_factory=lambda: [
        "NVDA", "INTC", "BE", "PLTR", "MRVL", "HOOD", "COIN", "SHOP", "IONQ", "UBER"])
    start_capital: float = 10_000.0
    base_size_pct: float = 0.20
    reinvest_frac: float = 0.50
    drop: float = -0.05
    take_profit: float = 0.03
    max_hold_days: int = 5
    early_profit_day: int | None = 3     # sell any profitable trade from this day on (null = off)
    stop_loss: float | None = 0.10       # sell if down this much (null = off)
    ride_winners: bool = True            # after +take_profit, hold until the first down close
    ride_max_days: int = 10              # longest a riding trade is held
    max_positions: int = 5
    use_market_filter: bool = True
    market_ma: int = 20
    market_lookback: int = 5
    benchmark: str = "SPY"

    @classmethod
    def load(cls, path):
        with open(path) as f:
            return cls(**json.load(f))


def basket_series(closes: dict) -> list:
    """Equal-weight index of the universe, each stock normalised to its first close."""
    n = min(len(v) for v in closes.values())
    cols = [v[-n:] for v in closes.values()]
    return [sum(c[i] / c[0] for c in cols) / len(cols) for i in range(n)]


def market_ok(basket: list, ma: int = 20, lookback: int = 5) -> bool:
    if len(basket) < ma + lookback:
        return False
    now = sum(basket[-ma:]) / ma
    before = sum(basket[-ma - lookback:-lookback]) / ma
    return now > before


def two_day_drop(c: list) -> float | None:
    """Return the 2-day % change if both days were down, else None."""
    if len(c) < 3:
        return None
    a, b, x = c[-3], c[-2], c[-1]
    if b < a and x < b:
        return x / a - 1
    return None


def new_state(cfg: Config) -> dict:
    return {
        "cash": cfg.start_capital,
        "trade_size": cfg.start_capital * cfg.base_size_pct,
        "realized_pnl": 0.0,
        "positions": {},      # sym -> {entry_date, entry_price, qty, cost, days_held}
        "trades": [],         # closed trades
        "equity_log": [],     # daily snapshots
        "last_run": None,
        "benchmark_start": None,  # {"date":..., "price":...}
    }


class Engine:
    def __init__(self, cfg: Config, state: dict):
        self.cfg, self.s = cfg, state

    # ---------- phase 1: exits ----------
    def exits(self, prices: dict) -> list:
        """Advance holding-day counters and return [(sym, reason)] to sell now."""
        cfg, out = self.cfg, []
        for sym, p in self.s["positions"].items():
            p["days_held"] += 1
            px = prices.get(sym)
            if px is None:
                continue
            r = px / p["entry_price"] - 1
            prev = p.get("last_price", p["entry_price"])
            why = None
            if cfg.stop_loss and r <= -cfg.stop_loss:
                why = "stop_loss"
            elif p.get("riding"):
                if px < prev:
                    why = "ride_end_down_day"
                elif r < 0:
                    why = "ride_end_below_entry"
                elif p["days_held"] >= cfg.ride_max_days:
                    why = "ride_end_max_days"
            elif r >= cfg.take_profit:
                if cfg.ride_winners:
                    p["riding"] = True          # keep holding while it climbs
                else:
                    why = "take_profit"
            elif cfg.early_profit_day and p["days_held"] >= cfg.early_profit_day and r > 0:
                why = "early_profit"
            elif p["days_held"] >= cfg.max_hold_days:
                why = "time_exit"
            p["last_price"] = px
            if why:
                out.append((sym, why))
        return out

    def on_sell(self, sym, qty, price, date, reason):
        p = self.s["positions"].pop(sym)
        proceeds = qty * price
        pnl = proceeds - p["cost"]
        self.s["cash"] += proceeds
        self.s["realized_pnl"] += pnl
        old_size = self.s["trade_size"]
        self.s["trade_size"] = max(old_size + self.cfg.reinvest_frac * pnl, 0.0)
        self.s["trades"].append({
            "symbol": sym, "entry_date": p["entry_date"], "exit_date": date,
            "entry_price": round(p["entry_price"], 4), "exit_price": round(price, 4),
            "qty": qty, "cost": round(p["cost"], 2), "pnl": round(pnl, 2),
            "return_pct": round(100 * (price / p["entry_price"] - 1), 2),
            "days_held": p["days_held"], "reason": reason,
            "next_trade_size": round(self.s["trade_size"], 2)})
        return pnl

    # ---------- phase 2: entries ----------
    def entries(self, closes: dict, sold_today: set) -> tuple:
        """closes: sym -> list of daily closes ENDING WITH TODAY'S PRICE.
        Returns ([(sym, dollars)], info)."""
        cfg = self.cfg
        basket = basket_series({s: closes[s] for s in cfg.universe if s in closes})
        mkt = market_ok(basket, cfg.market_ma, cfg.market_lookback) if cfg.use_market_filter else True
        cands = []
        for sym in cfg.universe:
            if sym in self.s["positions"] or sym in sold_today or sym not in closes:
                continue
            d = two_day_drop(closes[sym])
            if d is not None and d <= cfg.drop:
                cands.append((d, sym))
        cands.sort()  # biggest drop first
        info = {"market_ok": mkt, "signals": [(s, round(100 * d, 2)) for d, s in cands]}
        if not mkt:
            return [], info
        buys, cash = [], self.s["cash"]
        slots = cfg.max_positions - len(self.s["positions"])
        size = self.s["trade_size"]
        for d, sym in cands:
            if slots <= 0 or size < 1 or cash < size:
                break
            buys.append((sym, round(size, 2)))
            cash -= size
            slots -= 1
        return buys, info

    def on_buy(self, sym, qty, price, date):
        cost = qty * price
        self.s["cash"] -= cost
        self.s["positions"][sym] = {"entry_date": date, "entry_price": price,
                                    "qty": qty, "cost": cost, "days_held": 0,
                                    "last_price": price, "riding": False}

    # ---------- reporting ----------
    def equity(self, prices: dict) -> float:
        return self.s["cash"] + sum(p["qty"] * prices.get(s, p["entry_price"])
                                    for s, p in self.s["positions"].items())


def summary(state: dict, cfg: Config, prices: dict | None = None, bench_price=None) -> str:
    t = state["trades"]
    eq = Engine(cfg, state).equity(prices or {})
    lines = [f"Closed trades: {len(t)}"]
    if t:
        rets = [x["return_pct"] for x in t]
        wins = sum(r > 0 for r in rets)
        lines.append(f"Win rate: {100 * wins / len(t):.0f}%   Avg trade: {sum(rets) / len(t):+.2f}%"
                     f"   Worst: {min(rets):+.2f}%   Best: {max(rets):+.2f}%")
    lines.append(f"Realized P&L: ${state['realized_pnl']:,.2f}   Next trade size: ${state['trade_size']:,.2f}")
    lines.append(f"Open positions: {', '.join(state['positions']) or 'none'}")
    lines.append(f"Bot equity: ${eq:,.2f} ({100 * (eq / cfg.start_capital - 1):+.2f}%)")
    b = state.get("benchmark_start")
    if b and bench_price:
        bv = cfg.start_capital * bench_price / b["price"]
        lines.append(f"{cfg.benchmark} buy-and-hold since {b['date']}: ${bv:,.2f} "
                     f"({100 * (bv / cfg.start_capital - 1):+.2f}%)")
    return "\n".join(lines)
