---
name: nasdaq-news
description: >-
  News Monitor for US stocks. Watches headlines and SEC filings for the stocks
  you watch or hold and prints only what is new since the last check, newest
  first: TradingView's headlines (Reuters, Dow Jones, Seeking Alpha, MT
  Newswires, press releases) and the company's own SEC EDGAR filings (8-K
  results, deals, CEO changes, delisting notices, offerings that add shares,
  10-Q, 13D activist stakes). Shows each stock's move against yesterday's
  close, the pre-market price and the next earnings date, and flags with "!"
  what can move a stock today. Use when the user says "any news on MGNI",
  "why is it moving", "check the news", "anything new on my stocks", "did
  they file anything", or before acting on a scan hit.
argument-hint: "[--tickers A B] [--hours N] [--all] [--no-sec]"
---

# nasdaq-news

Headlines are leads, not facts. This shows the user what is new, why it may
matter, and where to read it; the user opens the story or the filing.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/news.py"                               # watchlist + plan + portfolio tickers
python3 "${CLAUDE_SKILL_DIR}/news.py" --tickers MGNI CDNA AAPL
python3 "${CLAUDE_SKILL_DIR}/news.py" --tickers MGNI --all --hours 72  # everything in 3 days, seen or not
python3 "${CLAUDE_SKILL_DIR}/news.py" --no-sec                      # headlines only
python3 "${CLAUDE_SKILL_DIR}/news.py" --all-forms                   # Form 4 and 144 too
```

Other flags: `--move-pct X` (flag a move this big, 3), `--no-moves`,
`--json`, `--dry-run` (do not mark items seen), `--offline DIR`,
`--now "2026-12-08 09:00"` (New York) or `--now "2026-12-08 16:00 Cairo"`.
Times print in Cairo time with New York in brackets.

## What it reads

- Your tickers: every hit in `trader-us/watchlist.json` (nasdaq-scanner), the
  symbol in `trader-us/plan.json` (nasdaq-exit) and the positions in
  `trader-us/portfolio.json`, unless `--tickers` is given.
- TradingView headlines, one request a ticker. A roundup tagged with many
  tickers (an index change, a sector wrap) counts only for the tickers it
  names.
- SEC EDGAR: the ticker list (once a week, kept in
  `trader-us/state/sec_tickers.json`) and each company's recent filings.
- TradingView quotes: the last price, yesterday's close, the pre-market or
  after-hours price, the next earnings date.

## The "!" flag

Results, guidance, an offering (S-1, S-3, 424B: new shares, often a drop),
an FDA decision, an upgrade or downgrade, a deal or a tender offer, an S&P or
Nasdaq-100 index change, a halt, a bankruptcy or delisting notice, a
restatement, and the 8-K items that move stocks (1.03, 1.05, 2.01, 2.02,
2.04, 2.06, 3.01, 4.02, 5.01).

## Steps

1. Run it for the user's tickers (or the ones named). Give the moves first,
   then the "!" items, each with its time as printed (Cairo first) and its link.
2. Say what the item is, not what the stock will do. A headline is a lead.
3. Earnings today or before tomorrow's open: say so; nasdaq-risk blocks a day
   trade in that stock while `earnings_blackout` is on.

## Example: 2026-12-08 15:50 Cairo (replayed)

```
CDNA   $85.56 +2.79% vs yesterday's close $83.24 at 02:58 Cairo next day (19:58 ET); pre-market $86.00 +0.51% at 14:22 Cairo (07:22 ET); next earnings 2027-03-03
MGNI   $30.25 +4.82% vs yesterday's close $28.86 at 02:57 Cairo next day (19:57 ET); next earnings 2027-02-24  MOVING

! 2026-12-08 12:48 Cairo (05:48 ET)  MGNI        reuters       Magnite To Acquire Yospace, Adding Leading Dynamic Ad Insertion Technology To Its Full Stack Ctv Platform
      tags: deal  https://www.tradingview.com/news/reuters.com,2026:newsml_TUA82HQXV:0-magnite-to-acquire-yospace-...
! 2026-12-08 11:40 Cairo (04:40 ET)  MGNI        seekingalpha  Magnite to buy Yospace to expand streaming ad technology
      tags: deal  https://seekingalpha.com/news/4680238-magnite-to-buy-yospace-to-expand-streaming-ad-technology...
! 2026-12-05 00:49 Cairo (17:49 ET)  MGNI        dow-jones     Americold Realty Trust, Garrett Motion, Magnite to Join S&P SmallCap 600
      tags: index  https://www.tradingview.com/news/DJN_DN20261204007944_20261204008055:0-americold-realty-trust-...
! 2026-12-05 00:49 Cairo (17:49 ET)  CDNA        dow-jones     CareDX, Figure Technnology Solutions to Join S&P SmallCap 600
      tags: index  https://www.tradingview.com/news/DJN_DN20261204007944_20261204008056:0-caredx-figure-...
  2026-12-03 17:29 Cairo (10:29 ET)  CDNA        zacks         CDNA Jumps 10.2% in a Week as Strong Growth Tests the Runway Ahead
Checked 2026-12-08 15:50 Cairo (08:50 ET). Headlines are leads, not facts; open the story or the filing before acting. Not financial advice.
```

State: `trader-us/state/news.json` remembers what was shown (30 days), so an
item shows once.

## What it never does

It never turns a headline into a trade, never calls a stock a buy, and never
sends the user's email anywhere (the SEC gets a generic name unless the user
sets `sec_user_agent`).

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
