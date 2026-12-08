# NASDAQ Trader

12 Claude skills for day trading NASDAQ stocks from Egypt: real-time charts, a
Stocks in Play scanner, news and SEC filings, insider trades, earnings, an
entry timer with a 5-minute warning, an exit planner, a time machine that
replays 10,000 sessions, a risk check, a position sizer, order tickets you
enter by hand, and alerts on your phone.

**Every time is Cairo time.** The US market runs on New York time; every tool
prints Cairo time first and New York in brackets: `16:35 Cairo (09:35 ET)`.
The tools know both countries' clock changes, so you never do the arithmetic
(see [Your day in Cairo time](#your-day-in-cairo-time)).

**Its own project.** It shares no files, folders or settings with any other
tool. Your files go to `trader-us/` in the folder you run it from.

**Real-time data, free.** TradingView sends US stocks real-time without a
login (the Cboe One feed). Every chart and quote still carries the delay
TradingView reports; if it ever reports one, every tool says "N min late".
The price in your broker app is the one that fills: check it before you act.

**Nothing here places an order.** It never connects to a broker and never
asks for a login, password, PIN, card or account number. Every order is a
ticket you type into your own broker app, after `/nasdaq-risk` passes it and
you say "yes" to that one ticket. Paper trading is the default, and a paper
edge gate keeps it that way until the paper journal shows an edge.

**Every action gets a 5-minute warning.** GET READY at 16:30 Cairo before the
16:35 picks, a warning 5 minutes before the 22:30 cancel and before the 22:50
flat-by, and halfway alerts before the stop and the target. A trigger that
came without a heads-up is LATE: skip it.

## Your day in Cairo time

| | New York (ET) | Cairo, most of the year | Cairo, the 6-hour weeks |
| --- | --- | --- | --- |
| pre-market opens | 04:00 | 11:00 | 10:00 |
| start `day.py` by | 09:25 | 16:25 | 15:25 |
| the open, GET READY | 09:30 | **16:30** | **15:30** |
| the picks: place the buy stop | 09:35 | **16:35** | **15:35** |
| cancel an unfilled buy stop | 15:30 | **22:30** | **21:30** |
| flat by: sell what is still open | 15:50 | **22:50** | **21:50** |
| the close | 16:00 | 23:00 | 22:00 |
| early-close days: the close | 13:00 | 20:00 | (none fall then) |

Cairo is 7 hours ahead of New York, except in two short stretches when one
country has changed its clocks and the other has not: from the US change
(second Sunday of March) to Egypt's (last Friday of April), and from Egypt's
return (last Thursday of October) to the US return (first Sunday of
November). In 2027: March 15 to April 29, and October 29 to November 5.
`python3 nasdaq-data/us_data.py calendar` lists them for this year and next.

When you type a time, New York time is the default (the market's rules are
written in it); add the word Cairo to give Cairo time:

```bash
python3 nasdaq-alerts/alerts.py add --at "22:45 Cairo" --label "check the trade"
python3 nasdaq-scanner/scan.py sip --now "2026-12-07 16:40 Cairo"
```

## Install

As a plugin, in Claude Code:

```
/plugin marketplace add omarahmedhassan444-netizen/nasdaq-trader
/plugin install nasdaq-trader@nasdaq-trader
```

Or clone it and run it from its folder:

```bash
git clone https://github.com/omarahmedhassan444-netizen/nasdaq-trader.git
cd nasdaq-trader
pip install websocket-client
```

Then once, from the folder you will run it in (your files go to `trader-us/`
there; set `NASDAQ_TRADER_DIR` to put them elsewhere):

```bash
python3 nasdaq-data/us_data.py setup
```

It makes `trader-us/config.json` from `nasdaq-budget/config.example.json`
(paper, $25,000 budget, $100 max loss a trade, $300 a day) and never
overwrites yours. Set the budget and the max loss to your own.

Python 3.8 or newer. The network must reach `data.tradingview.com`,
`scanner.tradingview.com`, `news-headlines.tradingview.com`, `www.sec.gov`
and `data.sec.gov` (and `ntfy.sh` for phone alerts).

## The whole day in one command

```bash
python3 nasdaq-data/day.py
```

Start it before 16:30 Cairo (15:30 in the 6-hour weeks) and leave the window
open. Before the open it reads the pool (the 300 most traded NASDAQ stocks
over $5), the pre-market movers, every next earnings date and 16 sessions of
5-minute bars. At 16:30 Cairo it says GET READY. At 16:35 Cairo it ranks the
pool by the first 5-minute bar's volume against each stock's own 14-session
average, keeps the green ranges with $20M+ a day traded, an ATR over $0.50
and no earnings today, and takes the top 20. Then, highest relative volume
first, it skips any stock already through its buy stop or within 0.3% of it
(no chasing) and builds the ticket for the next: stop and target, the odds,
the size, the risk check, the ticket. Then the alerts every minute until
22:50 Cairo, and after the close the paper journal.

What it prints:

```
NASDAQ day.py  Mon 2026-12-07  16:20 Cairo (09:20 ET)  PAPER
Session 16:30 Cairo (09:30 ET) to 23:00 Cairo (16:00 ET) (Cairo is 7 hours ahead of New York today);
picks at 16:35 Cairo (09:35 ET), no new entries after 22:30 Cairo (15:30 ET), flat by 22:50 Cairo (15:50 ET).
16:30 Cairo  GET READY  At 16:35 Cairo (09:35 ET) the stocks in play are picked and your ticket follows.
TICKET  BUY STOP 92 MGNI at 30.66, stop 29.61, target 33.81, good until 22:30 Cairo (15:30 ET),
flat by 22:50 Cairo (15:50 ET). At the stop you lose about $99.53.
```

Its live run on 2026-12-08: 20 stocks in play at 16:35 Cairo (OLLI first at
18.4x), ten skipped as too close to chase, and a PASSed paper ticket for CHTR:
BUY STOP 16 at $173.69, stop $167.79, target $191.39, max loss $97.30.

## Does the rule work? The backtest

```bash
python3 nasdaq-data/backtest.py
```

Day.py's exact rule (`nasdaq-data/rule.py`) on the 300 most traded NASDAQ
stocks, 64 sessions from 2026-09-08 to 2026-12-07, with fees (0.003% a side)
and slippage (0.05% a side):

| version | filled trades | worst-case fill | on bar closes |
| --- | --- | --- | --- |
| **the rule: top 20, RVOL >= 1x, 5-minute range, 3R target** | 887 | **-0.063R** (win 41.9%) | -0.054R (win 42.2%) |
| top 5, RVOL >= 2x | 228 | -0.124R | -0.106R |
| no target, hold to 22:50 Cairo | 887 | -0.053R | -0.053R |
| 15-minute range | 819 | -0.113R | -0.108R |

**It lost money after costs.** No version tried made money: on 15-minute bars
the answer flipped with the fill assumption (+0.19R to -0.85R a trade), so the
rule was tested on 5-minute bars; daily bars of the same pool lost on average
both overnight and open-to-close. These are months of 5-minute bars, one
market regime, and today's most traded stocks (survivorship). That is why
paper is the default and why the gate exists:

```bash
python3 nasdaq-data/paper.py score     # the paper record against the backtest
python3 nasdaq-data/paper.py gate      # LOCKED until 30+ trades over 10+ sessions, positive after one standard error
```

## The twelve

| skill | what it does |
| --- | --- |
| `/nasdaq-data` | US data, the calendar in Cairo time, `day.py`, the backtest and the paper gate |
| `/nasdaq-scanner` | pre-market movers, the Stocks in Play at 16:35 Cairo, daily setups |
| `/nasdaq-news` | headlines and SEC filings that are new since you last looked |
| `/nasdaq-entry` | the buy stop: in play or not, PLACE THE BUY STOP, TRIGGERED, LATE |
| `/nasdaq-exit` | the stop, the 3R target and the 22:50 Cairo flat-by |
| `/nasdaq-timemachine` | 10,000 replays of the rest of the session from the stock's own bars |
| `/nasdaq-budget` | shares from your max loss, capped by position, order and cash |
| `/nasdaq-risk` | PASS or BLOCK: stop, losses, time window, T+1, PDT, earnings |
| `/nasdaq-broker` | the ticket you type into your broker app, and your yes |
| `/nasdaq-alerts` | the market clock in Cairo time, price and time alerts, Mac and phone |
| `/nasdaq-analyst` | the quarters, the estimates, the surprises, the next report |
| `/nasdaq-insiders` | Form 4, Form 144 and 13D/13G: who bought, who sold, who plans to |

## How to use it

- "Start my trading day": run `day.py` in your own terminal before 16:30 Cairo.
- "Is the US market open?": `/nasdaq-alerts clock`.
- "What's in play?" after 16:35 Cairo: `/nasdaq-scanner sip`.
- One stock by hand: `/nasdaq-entry MGNI`, then `/nasdaq-exit`,
  `/nasdaq-timemachine`, `/nasdaq-budget`, `/nasdaq-risk`, `/nasdaq-broker`.
- "Any news on my stocks?": `/nasdaq-news`. "Are insiders buying?":
  `/nasdaq-insiders`. "How were the earnings?": `/nasdaq-analyst`.
- Phone alerts: `python3 nasdaq-alerts/alerts.py notify-setup`, then
  subscribe to the topic in the free ntfy app.

## Keeping it up to date

```bash
python3 nasdaq-data/update.py
```

It downloads this repository and copies its own files only (the `nasdaq-*`
skills, `tests/`, `.claude-plugin/`, this README, the license): never
`trader-us/`, and nothing outside this folder.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Offline, on real files from 2026-12-07 and 2026-12-08: five stocks' bars
(MGNI was the top stock in play that day), MGNI's SEC filings and Form 4/144
documents, headlines and CareDx's fundamentals. The Cairo and New York clock
rules are checked against the time zone database for every half hour from
2015 to 2030.

## Fine print

- This is not financial advice. It is software that reads public data and does
  arithmetic. Most people who day trade lose money, and the rule day.py
  trades lost money after costs in its backtest.
- Paper trading by default. Going live is your decision, in your own config,
  and the edge gate has to be open too (`require_paper_edge`).
- No options, margin borrowing, short selling or leverage.
- US rules the risk check keeps: a cash account buys only with settled cash
  (T+1); the $25,000 pattern-day-trader rule ended on June 4, 2026, but
  brokers may keep it until October 20, 2027 (`broker_enforces_pdt`); no day
  trade on an earnings day.
- A buy stop becomes a market order when it triggers and can fill above its
  price; a stop-loss can fill below. A gap or a halt can skip both.
- Egypt's clock rule built in: summer time (UTC+3) from the last Friday of
  April to the last Thursday of October, as since 2023. If Egypt changes it,
  `update.py` brings the fix.
- The SEC asks programs to name a contact: a generic name is sent unless you
  set `sec_user_agent`. Your email is never sent anywhere.

## Files

```
nasdaq-trader/
  .claude-plugin/              plugin.json and marketplace.json: the nasdaq-trader plugin
  nasdaq-data/                 us_data.py, rule.py, pool.py, day.py, backtest.py, paper.py, update.py, calendar.json
  nasdaq-*/                    one folder per skill: SKILL.md and its tool
  tests/                       unittest suite + offline fixtures
  trader-us/                   your config, plans, orders, journals, state (git-ignored)
```
