# stocks-app: US Stocks & ETFs Trade Edge

Every trade is a game: one setup (ticker, Buy or Sell = short, entry, stop, target), scored by each method, graded
**W** when the target is hit before the stop. Two tabs: **Trade Edge** (open trades) and **Trade History** (graded).
Real and Simulated trades keep separate records. Not financial advice.

Site: GitHub Pages from the `data` branch (Settings > Pages > Deploy from a branch > `data` / root). Until Pages is on,
`index.html` reads the data from raw.githubusercontent.com.

## Pipeline (`.github/workflows/update_stocks.yml`, hourly 13:45-21:45 UTC Mon-Fri, plus manual runs)
1. `scripts/universe.py` (weekly): Nasdaq Trader symbol directories (nasdaqlisted.txt, otherlisted.txt) ->
   US-listed common stocks and ETFs (no test issues, warrants, rights, units, preferreds, notes) -> liquidity screen on
   Yahoo daily bars: last close >= $5 and 20-session average dollar volume >= $25M. The 500 most traded (plus SPY and the
   11 SPDR sector funds) replay on hourly bars; the rest on daily bars.
2. `scripts/fetch_stocks.py`: incremental Yahoo (yfinance) candles kept in `out/cache/*.json.gz` on the `data` branch
   (about 2 years; regular hours only; split-adjusted, re-downloaded in full when a split shows up), SEC industry codes ->
   sector fund (data.sec.gov), Yahoo earnings dates (a slice per run). Each step stops starting downloads after
   TIME_BUDGET and resumes on the next run.
3. `scripts/trade_history.py`: no-lookahead replay. Methods: BoS Retest, Trend Pullback, RSI Fade. Context: relative
   strength vs SPY, sector trend, market trend (SPY), earnings risk. Stop 1.5x ATR, target 3x ATR, spread + slippage
   0.02% per side (hourly set) / 0.05% (daily set), $0 commission, gaps through the stop fill at the open, one open
   trade per ticker per method. Writes `trades.json` and `trades_history.json`.
4. The workflow copies `index.html` and `data/*.json` into `out/` and force-pushes it as the `data` branch.

## Real trades
`data/trades_real.json`, maintained by Hark: ticker, side, entry, stop, target, open time (Chicago) and result only.
Never sizes, balances or account numbers.
