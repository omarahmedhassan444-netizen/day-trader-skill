---
name: nasdaq-scanner
description: >-
  Chart Scanner for NASDAQ stocks. Before the open: the pre-market movers in
  the pool (the 300 most traded NASDAQ stocks over $5) with their gap,
  pre-market volume and the earnings dates. At 16:35 Cairo (09:35 New York): the
  Stocks in Play, the exact list day.py trades (opening-range relative
  volume, a green range, liquidity, ATR, no earnings), each with its buy stop,
  stop and 3R target. Also daily setups (20-day breakouts, bull flags,
  reclaims, oversold) and close-confirmed opening-range breakouts. Real-time
  TradingView data; failed tickers listed by name; writes
  trader-us/watchlist.json. Use when the user says "scan the market", "what's
  in play", "pre-market movers", "what's gapping", "find setups", "what's
  breaking out", or "run the scanner".
argument-hint: "[premarket | sip | universe | daily | orb] [--symbols A,B] [--now \"YYYY-MM-DD HH:MM\"]"
---

# nasdaq-scanner

A scan narrows the market to a short list worth looking at. It is a list of
charts that match a rule, not a list of stocks to buy.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
Run from the nasdaq-trader folder; files go to `trader-us/`. Output is in
Cairo time, New York in brackets; pass the times to the user the same way.

```bash
python3 "${CLAUDE_SKILL_DIR}/scan.py" premarket            # 15:00 to 16:25 Cairo: movers + earnings dates
python3 "${CLAUDE_SKILL_DIR}/scan.py" sip                  # after 16:35 Cairo: the stocks in play, with levels
python3 "${CLAUDE_SKILL_DIR}/scan.py" universe             # the pool -> trader-us/universe.txt
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily                # setups from daily closes
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --at "17:00 Cairo"   # close-confirmed opening-range breakouts so far
```

Flags: `--limit N` (the pool size, 300), `--symbols A,B`, `--offline PATH`,
`--now "2026-12-07 09:36"` (New York) or `--now "2026-12-07 16:36 Cairo"` to
replay a day, `--json`,
`--show N`, `--no-write`.

## The modes

- **premarket**: one screener request. The pool, then the stocks gapping 2%+
  either way on 50,000+ pre-market shares, most pre-market dollars first.
  Writes `trader-us/watchlist.json` and every next earnings date to
  `trader-us/earnings.json` (nasdaq-risk blocks a day trade on report days).
  These are candidates, not picks: the opening range decides.
- **sip** (Stocks in Play), after the first bar (16:30 to 16:35 Cairo) closes: the rule in
  `nasdaq-data/rule.py`, shared with day.py and the backtest. RVOL = the
  first 5-minute bar's volume over the stock's own 14-session average for that
  bar; it must be 1.0x or more, the bar green, $20M+ a day traded, the 14-day
  ATR over $0.50, the price over $5, no earnings today. Top 20 by RVOL. Each
  has a BUY STOP one cent over the range high, a stop one cent under its low,
  a 3R target, good until 22:30 Cairo (15:30 ET), flat by 22:50 Cairo (15:50 ET).
- **daily**: complete daily bars only (today's is dropped until the close):
  breakout_20d, bull_flag, reclaim_ma20, oversold (RSI 14 under 30),
  oversold_bounce. $5+ and 500,000+ shares a day.
- **orb**: the first bar to CLOSE over the opening-range high. The backtest
  found this version lost money after costs; sip is what day.py trades.

## Steps

1. Before 16:25 Cairo: `scan.py premarket`. Give the movers and the earnings
   names; say they are candidates, not picks.
2. After 16:35 Cairo: `scan.py sip`. Give the in-play list, highest RVOL first,
   with each buy stop, stop and target. Then `/nasdaq-entry TICKER` for one,
   or day.py does the whole day.
3. Any time: `/nasdaq-news TICKER` before acting on a name.

## Example: 2026-12-07, 16:36 Cairo, the 300-stock pool (replayed)

```
Stocks in play, 16:36 Cairo (09:36 ET): 5-minute range, RVOL >= 1x its 14-session average, green, top 20.
299 of 300 charts had a complete range; 54 qualified (left out: 182 RVOL too low, 53 red range, 7 moves too little, 1 no daily bars, 1 under the price floor, 1 thin).
In play, highest RVOL first: BUY STOP / stop / target (3R), good until 22:30 Cairo (15:30 ET), flat by 22:50 Cairo (15:50 ET).
  MGNI   RVOL  24.84x  gap  +2.72%  buy stop     $30.66  stop     $29.61  target     $33.81  risk 3.42%
  CDNA   RVOL   9.57x  gap  +1.00%  buy stop     $86.47  stop     $84.06  target     $93.70  risk 2.79%
  TLN    RVOL   9.43x  gap  -2.17%  buy stop    $374.39  stop    $372.49  target    $380.09  risk 0.51%
  MMSI   RVOL   8.00x  gap  -0.14%  buy stop     $86.80  stop     $82.46  target     $99.82  risk 5.00%
```

MGNI and CDNA were that day's S&P SmallCap 600 additions (nasdaq-news shows
the headlines): a scan finds the volume, the news says why.

## What it never does

It never places or prepares an order, never calls a scan hit a buy, and never
drops a ticker that failed without naming it.

## Safety

- Not financial advice. This is software that reads public data and does arithmetic. A PASS is a
  rules check, not a recommendation. Most people who day trade lose money, and the rule day.py
  trades lost money after costs in its backtest (-0.06R a trade).
- Paper trading by default (`"paper": true`), and the edge gate (`"require_paper_edge": true`) keeps
  every ticket paper until the paper journal shows an edge. Going live is the user's own decision,
  in their own config.
- Nothing in this pack places an order or connects to a broker. Every order is a ticket the user
  enters by hand, and only after nasdaq-risk passed that exact order today and the user said an
  explicit yes to that one ticket in the chat. Never ask for logins, passwords, PINs, card or
  account details.
- Prices are TradingView's real-time US feed (Cboe One); if TradingView reports a delay, the tools
  say "N min late". Tell the user to check the live quote in their broker app before acting: a buy
  stop becomes a market order and can fill above its price in a fast move.
- The 5-minute rule: every action gets a warning at least 5 minutes before the user has to act. A
  trigger that came without one is LATE: skip it. Never shorten the warning.
- No options, margin borrowing, short selling or leverage. US rules the risk check keeps: T+1
  settlement (a cash account buys only with settled cash), the PDT rule while the user's broker
  still applies it, and no day trade on an earnings day.
