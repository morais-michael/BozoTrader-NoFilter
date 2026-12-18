# Dip-buy paper trading bot

Paper-trades this rule on an Alpaca **paper** account (fake money):

1. **Market filter:** average the 10 stocks into one index. Only buy if that index's 20-day moving average is higher than it was 5 trading days ago.
2. **Signal:** the stock closed down 2 days in a row, totalling −5% or worse.
3. **Entry:** buy about 15–30 minutes before the close on the 2nd down day.
4. **Exit** (checked daily near the close): sell at **−10%** or worse (stop-loss). Once a trade closes **+3%** or more, it **rides**: keep holding while it keeps closing higher, and sell at the first down close, if it falls back below the buy price, or after 10 days. Before reaching +3%: from **day 3** on, sell if it's in **any profit**; otherwise sell on **day 5**. Switches in `config.json`: `ride_winners` (false = sell right at +3%), `ride_max_days`, `stop_loss`, `early_profit_day` (null = off).
5. **Sizing:** first trade is $2,000 (20% of $10,000). After each closed trade, the trade size moves by 50% of that trade's profit or loss. At most 5 positions at once, and never spends more than the bot's $10,000 virtual cash.

Settings live in `config.json`, including the stock list, thresholds and capital.

## 1. Get a free Alpaca paper account
1. Sign up at alpaca.markets. A paper account doesn't need funding.
2. Switch to **Paper Trading** in the dashboard and generate **API keys**. Copy the Key ID and Secret.
3. Optional: reset the paper balance to $10,000 so the account matches the experiment. The bot tracks its own $10,000 either way.

## 2a. Run it automatically with GitHub Actions (free, no computer needed)
1. Create a **private** GitHub repo and upload everything in this folder, including `.github/workflows/paper-bot.yml`.
2. Go to repo **Settings → Secrets and variables → Actions** and add two secrets: `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY`.
3. That's it. Every weekday at about 3:30pm New York time, it runs, trades, and commits `state.json` and `trades.csv` back to the repo, so you can check results from your phone.
4. To test right away, go to the **Actions** tab → paper-bot → **Run workflow**. Outside market hours, it will just log "Market closed".

GitHub sometimes starts scheduled jobs late. The bot acts only if 5–75 minutes remain before the close. If a run is too late, it skips that day, and open positions simply count that day later.

## 2b. Or run it on your own computer
```
pip install -r requirements.txt
export APCA_API_KEY_ID=...  APCA_API_SECRET_KEY=...   # Windows: set VAR=...
python bot.py --dry-run    # shows signals and orders, places nothing
python bot.py              # real paper run (only between ~2:45 and 3:55pm ET)
python bot.py --report     # performance vs SPY
```
Schedule `python bot.py` for 3:30pm ET on weekdays with cron (Mac/Linux) or Task Scheduler (Windows). The computer has to be awake at that time.

## Checking results
- `trades.csv`: every closed trade with entry and exit, % return, P&L and the next trade size.
- `python bot.py --report`: win rate, average trade, equity, and SPY buy-and-hold over the same period.

## Replay on history
`python replay.py data` runs the exact same logic on the included Mar–Dec 2026 closes (fills at the close).
`python replay.py data --uncapped` reproduces the original backtest: 66 trades, 65% wins, +1.47% average.
With the real limits ($10k, 5 positions), the Apr 7–Dec 7 replay ends at **$14,444 (+44%)** from 52 trades (69% wins, best trade +31%, worst drawdown −10.7%). Selling right at +3% instead gave $12,734 (+27%).

## Things to know
- Orders are market orders placed about 30 minutes before the close, not exactly at the close, so live prices will differ slightly from the backtest.
- Paper fills are optimistic. Real trading adds slippage, and taxes apply to short-term gains.
- Don't trade the same paper account by hand. The bot assumes the positions in it are its own.
- Half-day sessions (closing at 1pm) are skipped.
- Run it for at least 2–3 months (roughly 30+ trades) before drawing conclusions.
