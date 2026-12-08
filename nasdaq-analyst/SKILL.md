---
name: nasdaq-analyst
description: >-
  Earnings reader for US stocks. Turns a company's last six quarters into a
  short table (revenue, net income, margins, diluted EPS, each against a year
  earlier), the trailing twelve months, P/E, float, market cap and beta, then
  the analysts' estimates: adjusted EPS and revenue against what was expected
  for the last four quarters, the beat count, and the next quarter's estimate
  and report date. Numbers only, never a verdict. Can save a metrics row per
  ticker for later comparison. Use when the user says "how are MGNI's
  earnings", "did they beat", "read the numbers", "when do they report",
  "what's the float", or "compare these companies".
argument-hint: "TICKER [TICKER ...] [--quarters N] [--metrics FILE] [--json]"
---

# nasdaq-analyst

A day trade does not need fundamentals, but a stock in play often moves
because of them. This reads the numbers so the user knows what the company
reported and when it reports next.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/facts.py" CDNA
python3 "${CLAUDE_SKILL_DIR}/facts.py" MGNI AAPL NVDA --quarters 4
python3 "${CLAUDE_SKILL_DIR}/facts.py" NYSE:IBM                    # another exchange
python3 "${CLAUDE_SKILL_DIR}/facts.py" CDNA --metrics trader-us/metrics.json
python3 "${CLAUDE_SKILL_DIR}/facts.py" CDNA --json
```

`metrics.example.json` shows a saved row. Flags: `--offline DIR`, `--now
YYYY-MM-DD` (the as-of date of a metrics row).

## What it reads

TradingView's fundamentals for the ticker (quarterly revenue, net income,
operating income, diluted EPS, the estimate history, float, shares, beta,
the last and next report dates). One request a ticker; a failure names the
ticker and the reason.

## Two kinds of EPS

- The main table's EPS is diluted GAAP EPS, as in the 10-Q.
- The surprise table's EPS is the adjusted (non-GAAP) EPS the analysts
  estimate. They often differ (CDNA's 2026-Q3: diluted 0.35, adjusted 0.70).
  Compare an estimate only with the adjusted figure.

## Example: CDNA (2026-12-07)

```
CDNA  CareDx, Inc.  (Health Technology, Medical Specialties; amounts in US dollars)
  quarter  ended           revenue      yoy   net income      yoy  net mgn   op mgn      EPS   EPS yoy
  2026-Q3  2026-09-30       139.4m   +39.3%        19.3m +1051.8%    13.8%     5.8%     0.35  +1024.7%
  2026-Q2  2026-06-30       131.9m   +52.2%       110.6m +1391.3%    83.8%     0.2%     2.07  +1412.4%
  TTM: revenue 497.4m (+38.9%), net income 128.6m (+82.6%), EPS 2.39; P/E 34.8; dividend yield 0.0%.
  Last report 2026-10-29; next 2027-03-03. Float 47.8m shares of 52.5m; market cap 4.50bn; 1-year beta 1.09.
  quarter     adj EPS   estimate surprise      revenue     estimate surprise
  2026-Q3        0.70       0.25  +174.7%       139.4m       122.0m   +14.3%
  2026-Q4                   0.36                             135.8m           (expected, 7 analysts)
  Beat the EPS estimate in 4 of the last 4 quarters.
```

Q2's net income includes a one-off (an 83.8% net margin on a 0.2% operating
margin): say so when a jump like that shows, and point the user to the 10-Q.

## Steps

1. Run it for the tickers named. Give the trend in plain words: revenue
   growth, margins, the last surprise, the next report date.
2. A report today or before tomorrow's open: nasdaq-risk blocks a day trade
   in it while `earnings_blackout` is on.
3. Point to the 10-Q or 10-K on SEC EDGAR for anything the user will rely on.

## What it never does

It never says a stock is cheap, expensive, a buy or a sell, and never
forecasts the next quarter beyond quoting the analysts' estimate.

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
