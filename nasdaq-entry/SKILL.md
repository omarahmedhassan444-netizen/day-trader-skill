---
name: nasdaq-entry
description: >-
  Entry Timer for US stocks. For the Stocks in Play rule (the default) it
  turns the opening range (16:30 Cairo, 09:30 New York) into one order you
  place before the move: a BUY STOP one cent over the range high, with its
  stop, 3R target, good-until 22:30 Cairo and flat-by 22:50 Cairo (15:30 and
  15:50 New York; an hour earlier in the 6-hour weeks), after checking the stock is in play
  (RVOL, green range, liquidity, ATR). Also times close-confirmed opening-range
  breakouts and breaks of a level you give. Real-time TradingView bars. Says
  GET READY before the range closes, PLACE THE BUY STOP, TRIGGERED, LATE,
  EXPIRED or SKIP, and writes trader-us/entry.json for /nasdaq-exit. Long only;
  never places an order. Use when the user says "time my entry", "watch MGNI",
  "where do I put the buy stop", "has it triggered", "check my watchlist", or
  after /nasdaq-scanner.
argument-hint: "[check | watch | watchlist] [TICKER] [--setup sip|orb|level]"
---

# nasdaq-entry

The Entry Timer turns a setup into one order and one moment. For Stocks in
Play the order is placed BEFORE the move: a buy stop sits one cent over the
opening-range high and fills on the touch. Nothing to chase, nothing late if
it is placed right after 16:35 Cairo (09:35 ET).

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/entry.py" check MGNI                 # sip: in play? the buy stop, stop, target
python3 "${CLAUDE_SKILL_DIR}/entry.py" check MGNI --write         # also save trader-us/entry.json
python3 "${CLAUDE_SKILL_DIR}/entry.py" watch MGNI                 # GET READY, PLACE THE BUY STOP, then the fill
python3 "${CLAUDE_SKILL_DIR}/entry.py" check AAPL --setup orb     # the first bar to CLOSE over the range high
python3 "${CLAUDE_SKILL_DIR}/entry.py" check AAPL --setup level --level 250
python3 "${CLAUDE_SKILL_DIR}/entry.py" watchlist                  # every hit in trader-us/watchlist.json
```

Other flags: `--or-minutes N` (5), `--interval 5m|1m`, `--near-pct X`,
`--until HH:MM` (New York, or "22:30 Cairo"), `--json`, `--offline PATH`,
`--daily PATH`, `--now "2026-12-07 09:36"` (New York) or
`--now "2026-12-07 16:36 Cairo"` to replay a day. Output is Cairo time, New
York in brackets.

## The statuses

- **waiting / RANGE FORMING**: before 16:35 Cairo. A GET READY goes out 5+
  minutes before the order is due.
- **PLACE THE BUY STOP** (sip, ready): in play; the order is live until 22:30
  Cairo (15:30 ET).
  When the price is within 0.3% of the buy stop the result says so: there is
  no time to place it safely, so do not chase.
- **TRIGGERED**: the buy stop filled (any bar's high reached it). If the user
  had no ticket in before that, it is LATE: skip it.
- **SKIP**: not in play (RVOL under 1.0x, a red range, thin, earnings ...).
- **EXPIRED**: no fill by 22:30 Cairo (15:30 ET): cancel the order.

## Example: MGNI, 2026-12-07 16:36 Cairo (replayed)

```
MGNI  Mon 2026-12-07 16:36 Cairo (09:36 ET)  Stocks in Play buy stop (5-minute range) on 5-minute bars (TradingView, real-time)
Opening range 16:30 to 16:35 Cairo: high $30.65, low $29.62, green (open $29.64, close $30.36), volume 47,158, RVOL 24.84x its 14-session average, gap +2.72%.
PLACE THE BUY STOP: buy MGNI, stop order at $30.66 (one cent over the range high), day order, good until 22:30 Cairo (15:30 ET).
  Stop    $29.61  (one cent under the opening-range low)
  Target  $33.81  (3R: 3 times the $1.05 risk a share, 3.42% of the entry)
  Flat by 22:50 Cairo (15:50 ET), win or lose.
Last price $30.36, 0.98% under the buy stop.
```

## Steps

1. `check TICKER --write` after 16:35 Cairo. Give the user the buy stop, the
   stop, the target and the times exactly as printed: Cairo first, New York
   in brackets.
2. Then `/nasdaq-exit`, `/nasdaq-budget`, `/nasdaq-risk` and `/nasdaq-broker`
   build the ticket. Or day.py does it all.
3. A TRIGGERED stock the user had not ordered yet is LATE: say "skip it".

## What it never does

It never places an order, never trades the short side, and never shortens
the 5-minute warning.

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
