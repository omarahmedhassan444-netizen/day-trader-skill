---
name: nasdaq-timemachine
description: >-
  Time Machine for a planned US day trade. Replays the rest of the session
  10,000 times from the stock's own 5-minute bars at the same time of day over
  its last ~60 sessions, and reports how often the target came first, the stop
  came first or neither by the 22:50 Cairo flat-by (15:50 New York), the
  median price then, the
  average R, and what the Stocks in Play rule itself did on that stock in that
  history. Reads trader-us/plan.json from /nasdaq-exit. Seeded and
  repeatable. Use when the user says "what are the odds", "replay this
  trade", "simulate it", "how often does the stop hit", "is 3R realistic",
  or after /nasdaq-exit.
argument-hint: "[run | chart] [--plan trader-us/plan.json] [--seed N] [--replays N]"
---

# nasdaq-timemachine

The Time Machine answers one question before the money goes in: on days like
this stock's recent days, how did a trade like this one end? It is a
simulation from the stock's own history, not a forecast.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run                    # from trader-us/plan.json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --seed 7 --write   # save trader-us/timemachine.json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" chart                  # an ASCII fan of the replays
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --symbol MGNI --entry 30.66 --stop 29.61 --target 33.81 --setup sip
```

Flags: `--replays N` (10,000), `--window N` (draw from the same time of day
+- N bars, 2), `--until HH:MM` (New York, or "22:30 Cairo"; default the plan's
flat-by), `--offline PATH`, `--now "2026-12-07 09:36"` (New York) or
`--now "2026-12-07 16:36 Cairo"`, `--json`. The report prints Cairo time.

## How it works

1. Reads the plan: entry, stop, target, entry time, flat-by.
2. Reads 5-minute bars for the last ~60 full sessions (early closes and
   thin days left out, named).
3. Each replay builds the rest of the session one bar at a time, each bar
   drawn whole (its open, high, low and close moves) from the same time of day
   in history, scaled to today's price. A bar that touches both the stop and
   the target counts as the stop (the worst case).
4. Then the history check: the rule in `nasdaq-data/rule.py` run on each of
   those sessions, as day.py trades it, with how often the stock was in play
   and how its trades ended.

## Reading the numbers

- At 3R a trade breaks even if the target comes first in 25% of the replays
  that hit one side. The report says how far above or below that it was.
- "neither" is common for a 3R target: most replays end at the flat-by price
  (22:50 Cairo).
- Average R is before costs. Costs (fees and slippage) take about 0.03R to
  0.1R more a trade, more on a tight stop.

## Example: MGNI, 2026-12-07 (replayed)

```
MGNI buy, Monday 2026-12-07: entry 30.66 at 16:40 Cairo (09:40 ET) (bar 1), stop 29.61, target 33.81 (3R, risk 1.05 a share).
10,000 replays of the rest of the session, 16:40 to 22:50 Cairo (15:50 ET) (74 five-minute bars), seed 1.
  target first   1.3 %
  stop first     16.6 %
  neither        82.2 %   still open at 22:50 Cairo
  green          45.2 %   target first, or above the entry at 22:50 Cairo
  Price at 22:50 Cairo: median 30.57, 90 % of replays between 29.35 and 31.84.
  Average R: -0.031 (R = the 1.05 risk: +3R at the target, -1R at the stop).
History: the rule itself on MGNI's last 62 sessions: in play 10 times, filled 9: 0 target, 3 stop, 6 flat.
```

That day the buy stop filled in the 16:35 Cairo bar and the stop was hit: -1.03R after
costs in the paper journal.

## What it never does

It never calls a trade good or bad, never changes the plan, and never places
an order. A simulation cannot see earnings, news, halts or gaps that the
history never had.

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
