---
name: nasdaq-data
description: >-
  NASDAQ Data and the whole US trading day. The one place every nasdaq tool
  gets its US market data from: TradingView real-time prices (1-minute to
  weekly bars), quotes and fundamentals, the US session calendar printed in
  Cairo time (New York in brackets, both daylight-saving rules built in, NYSE
  holidays, early closes), the screener and SEC EDGAR. Also runs the whole day
  in one command (day.py: pre-market pool, GET READY at 16:30 Cairo, the Stocks
  in Play picks at 16:35 Cairo, buy-stop tickets, alerts, the paper journal),
  the backtest and the paper edge gate. Use when the user asks "is the market
  open", "what time does NASDAQ open in Egypt", "start my trading day", "run
  day.py", "does the rule work", "backtest it", "how is paper doing", "is
  real money unlocked", "get me AAPL's price", or when another nasdaq skill
  needs data and something looks wrong.
argument-hint: "[setup | status | chart TICKER | quote TICKER | universe | calendar] or day.py / backtest.py / paper.py"
---

# nasdaq-data

Every other nasdaq skill imports `us_data.py` from this folder. All price
fetching goes through it, so there is one place that knows the US calendar,
New York time, Cairo time, both countries' daylight saving and the data's delay.

**Cairo time.** The user lives in Egypt. Every tool prints Cairo time first and
New York time in brackets: `16:35 Cairo (09:35 ET)`. Say times to the user the
same way, Cairo first. Cairo is 7 hours ahead of New York, but only 6 from the
second Sunday of March to Egypt's last Friday of April and from Egypt's last
Thursday of October to the first Sunday of November: never add 7 in your head,
copy the time the tool printed. `us_data.py calendar` lists the 6-hour weeks.
Typed times (`--now`, `--at`, `--until`) are New York time unless they end in
"Cairo": `--now "2026-12-07 16:36 Cairo"`. The JSON files keep New York times.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
Run everything from the nasdaq-trader folder: the user's own files (config,
plans, logs, journals) live in `trader-us/` there (set `NASDAQ_TRADER_DIR` to
put them elsewhere). This pack is its own project and touches nothing else.

```bash
python3 "${CLAUDE_SKILL_DIR}/us_data.py" setup                     # first time: trader-us/config.json (paper, safe limits)
python3 "${CLAUDE_SKILL_DIR}/us_data.py" status                    # open or closed in Cairo time, minutes left, the delay
python3 "${CLAUDE_SKILL_DIR}/us_data.py" chart MGNI --interval 5m --bars 60
python3 "${CLAUDE_SKILL_DIR}/us_data.py" chart AAPL NYSE:IBM --interval 1d --bars 30
python3 "${CLAUDE_SKILL_DIR}/us_data.py" quote MGNI                # last price, pre-market, next earnings date
python3 "${CLAUDE_SKILL_DIR}/us_data.py" universe --top 40         # NASDAQ stocks, most traded (in dollars) first
python3 "${CLAUDE_SKILL_DIR}/us_data.py" calendar                  # holidays, early closes, the 6-hour weeks (open 15:30 Cairo)
```

Needs one package: `pip install websocket-client`. Everything else is the
standard library. Python 3.8 or newer.

## The whole day in one command (day.py)

```bash
python3 "${CLAUDE_SKILL_DIR}/day.py"               # start before 16:30 Cairo (15:30 in the 6-hour weeks), leave it open
python3 "${CLAUDE_SKILL_DIR}/day.py" --trades 2    # up to 2 tickets (budget split in two)
```

1. Before the open: the pool (the 300 most traded NASDAQ stocks over $5),
   the pre-market movers, every next earnings date (`trader-us/earnings.json`)
   and 16 sessions of 5-minute bars, so nothing is slow at 16:35 Cairo.
2. 16:30 Cairo (09:30 ET): GET READY, 5 minutes before the picks. A late start
   moves the tickets later; the warning is never shortened.
3. 16:35 Cairo (09:35 ET): the rule (`rule.py`, the same code as the backtest) ranks the pool:
   the first 5-minute bar's volume against the stock's own 14-session
   average (RVOL), a green bar, $20M+ a day traded, ATR over $0.50, no
   earnings today. The top 20 are in play.
4. In RVOL order: a stock already through its buy stop, or within 0.3% of
   it, is skipped (no chasing). The next one gets nasdaq-exit,
   nasdaq-timemachine, nasdaq-budget, nasdaq-risk and the nasdaq-broker ticket:
   a BUY STOP bracket, good until 22:30 Cairo (15:30 ET), flat by 22:50 Cairo
   (15:50 ET); 19:50 Cairo on an early-close day.
5. The alerts every minute until flat-by; after the close the paper journal
   and the day's summary on the phone.

It never places an order. Every line is in Cairo time with New York in
brackets:

```
NASDAQ day.py  Mon 2026-12-07  16:20 Cairo (09:20 ET)  PAPER
Session 16:30 Cairo (09:30 ET) to 23:00 Cairo (16:00 ET) (Cairo is 7 hours ahead of New York today); picks at
16:35 Cairo (09:35 ET), no new entries after 22:30 Cairo (15:30 ET), flat by 22:50 Cairo (15:50 ET).
16:30 Cairo  GET READY  At 16:35 Cairo (09:35 ET) the stocks in play are picked and your ticket follows.
TICKET  BUY STOP 92 MGNI at 30.66, stop 29.61, target 33.81, good until 22:30 Cairo (15:30 ET), flat by 22:50 Cairo (15:50 ET).
```

## The backtest and the edge gate

```bash
python3 "${CLAUDE_SKILL_DIR}/backtest.py"           # day.py's exact rule on ~64 past sessions, 300 stocks
python3 "${CLAUDE_SKILL_DIR}/paper.py" score        # the live paper record against the backtest
python3 "${CLAUDE_SKILL_DIR}/paper.py" gate         # LOCKED or EDGE SHOWN (exit 0 = real money allowed)
python3 "${CLAUDE_SKILL_DIR}/paper.py" record --date 2026-12-07   # journal a day by hand
```

day.py journals the stocks it picked at 16:35 Cairo, at the levels it gave.
`paper.py record` (a day day.py did not run) ranks the day's final bars
instead: the first bar's volume is sometimes revised later, so its list can
differ a little.

The backtest (64 sessions, 2026-09-08 to 2026-12-07, 887 filled trades) LOST
money after costs: -0.063R a trade with the worst-case fill, -0.054R on bar
closes. Say so plainly. With `require_paper_edge` on (the default) every
ticket stays PAPER until the paper journal has 30+ filled trades over 10+
sessions with an average still positive after one standard error off it.

## Where the data comes from

| what | host |
| --- | --- |
| bars, quotes, fundamentals, session hours | `data.tradingview.com` (websocket) |
| the screener: the pool, pre-market gaps, earnings dates | `scanner.tradingview.com` |
| headlines per stock | `news-headlines.tradingview.com` |
| filings, Form 4, the ticker list | `www.sec.gov`, `data.sec.gov` |
| phone notifications (optional) | `ntfy.sh` |

TradingView sends US stocks real-time for free (Cboe One). Intraday volume is
Cboe's share only, so relative volume always compares intraday bars with
intraday bars. Every chart and quote carries the delay TradingView reports;
if it ever reports one, every tool says "N min late".

## Rules this module keeps

- A bare ticker is looked up on NASDAQ first, then on its US listing, and
  never accepted when TradingView's answer is a foreign stock (SAIL alone is
  India's NSE:SAIL; here it is SailPoint). Give `NYSE:IBM` for another exchange.
- One attempt per request, with a time limit. A failure names the host and
  the reason. A ticker that fails is listed by name, never dropped silently.
- Price steps: $0.01, and $0.0001 under $1.
- The SEC asks automated clients to name themselves: a generic name is sent
  unless `sec_user_agent` is set in the config. The user's email is never sent.

## Steps

1. "Is the market open" / "when does it open": run `status`, say it in one
   line in Cairo time with the minutes left and the delay.
2. "Start my day": tell the user to run `day.py` in their own terminal before
   the open (16:30 Cairo, or 15:30 in the 6-hour weeks: `status` says which)
   and leave it open; explain that tickets are PAPER until the gate opens.
3. "Does it work": run `backtest.py` (or read `trader-us/backtest.json`) and
   `paper.py score`; report the totals plainly, including the losses.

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
- If a website is blocked, name the exact host and stop. Do not retry in a loop.
