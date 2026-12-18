"""Live paper-trading runner (Alpaca). Run once per trading day, ~15-45 min
before the close. It sells exits first, then buys new signals, then saves
state.json and trades.csv.

    python bot.py             # normal run (only acts in the pre-close window)
    python bot.py --dry-run   # show what it would do, place no orders
    python bot.py --force     # ignore the time window (testing only)
    python bot.py --report    # print performance summary and exit

Needs env vars APCA_API_KEY_ID and APCA_API_SECRET_KEY (PAPER keys).
"""
import csv, json, os, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from alpaca.trading.client import TradingClient
from alpaca.trading.requests import MarketOrderRequest
from alpaca.trading.enums import OrderSide, TimeInForce, OrderStatus
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockLatestTradeRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.data.enums import DataFeed

from strategy import Config, Engine, new_state, summary

HERE = os.path.dirname(os.path.abspath(__file__))
STATE, TRADES, CONFIG = (os.path.join(HERE, f) for f in ("state.json", "trades.csv", "config.json"))
ET = ZoneInfo("America/New_York")
WINDOW_MIN, WINDOW_MAX = 5, 75   # act only when 5-75 minutes remain before the close

DRY = "--dry-run" in sys.argv
FORCE = "--force" in sys.argv


def log(msg):
    print(f"[{datetime.now(ET):%Y-%m-%d %H:%M:%S} ET] {msg}", flush=True)


def load_state(cfg):
    if os.path.exists(STATE):
        with open(STATE) as f:
            return json.load(f)
    return new_state(cfg)


def save(state):
    with open(STATE, "w") as f:
        json.dump(state, f, indent=2)
    with open(TRADES, "w", newline="") as f:
        if state["trades"]:
            w = csv.DictWriter(f, fieldnames=list(state["trades"][0]))
            w.writeheader()
            w.writerows(state["trades"])


def daily_closes(data, symbols, today):
    """Completed daily closes before today, oldest first. Tries SIP, falls back to IEX."""
    start = today - timedelta(days=90)
    for feed in (DataFeed.SIP, DataFeed.IEX):
        try:
            bars = data.get_stock_bars(StockBarsRequest(
                symbol_or_symbols=symbols, timeframe=TimeFrame.Day,
                start=datetime.combine(start, datetime.min.time(), ET),
                end=datetime.combine(today, datetime.min.time(), ET),
                feed=feed, adjustment="split")).data
            out = {s: [b.close for b in bars.get(s, []) if b.timestamp.astimezone(ET).date() < today]
                   for s in symbols}
            if all(len(v) >= 25 for v in out.values()):
                return out
        except Exception as e:
            log(f"bars via {feed.value} failed: {e}")
    raise RuntimeError("Could not load enough daily history")


def latest_prices(data, symbols):
    t = data.get_stock_latest_trade(StockLatestTradeRequest(symbol_or_symbols=symbols, feed=DataFeed.IEX))
    return {s: float(t[s].price) for s in symbols if s in t}


def wait_fill(trading, order_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        o = trading.get_order_by_id(order_id)
        if o.status == OrderStatus.FILLED:
            return float(o.filled_qty), float(o.filled_avg_price)
        if o.status in (OrderStatus.CANCELED, OrderStatus.REJECTED, OrderStatus.EXPIRED):
            return None
        time.sleep(2)
    trading.cancel_order_by_id(order_id)
    return None


def main():
    cfg = Config.load(CONFIG) if os.path.exists(CONFIG) else Config()
    key, secret = os.environ.get("APCA_API_KEY_ID"), os.environ.get("APCA_API_SECRET_KEY")
    if not key or not secret:
        sys.exit("Set APCA_API_KEY_ID and APCA_API_SECRET_KEY (paper keys).")
    trading = TradingClient(key, secret, paper=True)          # paper=True: never touches real money
    data = StockHistoricalDataClient(key, secret)
    state = load_state(cfg)
    syms = list(dict.fromkeys(cfg.universe + [cfg.benchmark]))

    if "--report" in sys.argv:
        px = latest_prices(data, syms)
        print(summary(state, cfg, px, px.get(cfg.benchmark)))
        return

    clock = trading.get_clock()
    now = clock.timestamp.astimezone(ET)
    today = now.date()
    mins_left = (clock.next_close.astimezone(ET) - now).total_seconds() / 60
    if not FORCE:
        if not clock.is_open:
            log("Market closed - nothing to do."); return
        if not (WINDOW_MIN <= mins_left <= WINDOW_MAX):
            log(f"{mins_left:.0f} min to close - outside the run window, exiting."); return
    if state["last_run"] == str(today) and not DRY:
        log("Already ran today."); return

    hist = daily_closes(data, cfg.universe, today)
    px = latest_prices(data, syms)
    if state["benchmark_start"] is None and cfg.benchmark in px:
        state["benchmark_start"] = {"date": str(today), "price": px[cfg.benchmark]}

    eng = Engine(cfg, state)

    # ---- 1) exits
    sold = set()
    for sym, why in eng.exits(px):
        pos = state["positions"][sym]
        log(f"SELL {sym} ({why}) entry {pos['entry_price']:.2f} now {px[sym]:.2f}, day {pos['days_held']}")
        if DRY:
            continue
        o = trading.submit_order(MarketOrderRequest(symbol=sym, qty=pos["qty"],
                                 side=OrderSide.SELL, time_in_force=TimeInForce.DAY))
        fill = wait_fill(trading, o.id)
        if fill:
            pnl = eng.on_sell(sym, fill[0], fill[1], str(today), why)
            sold.add(sym)
            log(f"  filled {fill[0]} @ {fill[1]:.2f}  P&L ${pnl:,.2f}  next size ${state['trade_size']:,.2f}")
        else:
            log(f"  NOT filled - will retry next run")
            pos["days_held"] -= 1   # don't count today so the exit triggers again

    # ---- 2) entries
    closes = {s: hist[s] + [px[s]] for s in cfg.universe if s in px}
    buys, info = eng.entries(closes, sold)
    log(f"Market filter {'ON (trend up)' if info['market_ok'] else 'OFF (trend down) - no new buys'}; "
        f"signals: {info['signals'] or 'none'}")
    for sym, dollars in buys:
        log(f"BUY {sym} ${dollars:,.2f} @ ~{px[sym]:.2f}")
        if DRY:
            continue
        o = trading.submit_order(MarketOrderRequest(symbol=sym, notional=dollars,
                                 side=OrderSide.BUY, time_in_force=TimeInForce.DAY))
        fill = wait_fill(trading, o.id)
        if fill:
            eng.on_buy(sym, fill[0], fill[1], str(today))
            log(f"  filled {fill[0]:.4f} sh @ {fill[1]:.2f}")
        else:
            log("  NOT filled - skipped")

    if DRY:
        log("Dry run - nothing saved."); return
    state["last_run"] = str(today)
    state["equity_log"].append({"date": str(today), "equity": round(eng.equity(px), 2),
                                "benchmark_price": px.get(cfg.benchmark)})
    save(state)
    print(summary(state, cfg, px, px.get(cfg.benchmark)))


if __name__ == "__main__":
    main()
