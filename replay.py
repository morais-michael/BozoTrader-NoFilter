"""Replay the bot's exact logic on historical daily closes (fills at the close).
Usage: python replay.py data/  [--uncapped]
data/ holds one file per ticker named TICKER.csv with columns date,close (oldest first).
"""
import csv, os, sys
from strategy import Config, Engine, new_state, summary


def load(folder, universe):
    out, dates = {}, None
    for sym in universe:
        with open(os.path.join(folder, f"{sym}.csv")) as f:
            rows = list(csv.DictReader(f))
        out[sym] = [float(r["close"]) for r in rows]
        dates = [r["date"] for r in rows]
    return out, dates


def replay(folder, cfg, start_index=25, uncapped=False):
    closes, dates = load(folder, cfg.universe)
    st = new_state(cfg)
    if uncapped:                      # reproduce the research backtest exactly
        cfg.max_positions, st["cash"] = 10**6, 1e12
    eng = Engine(cfg, st)
    for i in range(start_index, len(dates)):
        today = dates[i]
        px = {s: closes[s][i] for s in cfg.universe}
        sold = set()
        for sym, why in eng.exits(px):
            eng.on_sell(sym, st["positions"][sym]["qty"], px[sym], today, why)
            sold.add(sym)
        buys, _ = eng.entries({s: closes[s][:i + 1] for s in cfg.universe}, sold)
        for sym, dollars in buys:
            eng.on_buy(sym, dollars / px[sym], px[sym], today)   # fractional shares
    return st, eng, {s: closes[s][-1] for s in cfg.universe}


if __name__ == "__main__":
    cfg = Config()
    st, eng, last = replay(sys.argv[1] if len(sys.argv) > 1 else "data", cfg, uncapped="--uncapped" in sys.argv)
    print(summary(st, cfg, last))
