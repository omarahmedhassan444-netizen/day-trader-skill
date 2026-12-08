---
name: nasdaq-exit
description: >-
  Exit Planner for US day trades. Before the trade, from trader-us/entry.json
  (nasdaq-entry), sets the stop (one cent under the opening-range low by
  default; or the range midpoint, an ATR multiple, a percent, a price), the
  target (3R by default; 2R, 1.5R, a price) and the flat-by time (22:50
  Cairo = 15:50 New York; 19:50 Cairo on an early close), checks reward to risk, and writes
  trader-us/plan.json for /nasdaq-timemachine, /nasdaq-budget, /nasdaq-risk and
  /nasdaq-alerts. Handles a buy-stop order (the price is the stop's trigger)
  and sub-dollar ticks. Use when the user says "where's my stop", "set a
  target", "plan the exit", "how much am I risking", "when do I get out", or
  after /nasdaq-entry.
argument-hint: "[plan | show] [--from trader-us/entry.json] [--stop or-low|or-mid|atr:K|pct:X|price:X] [--target 3R|2R|price:X]"
---

# nasdaq-exit

Every trade is planned before it is placed: where it is wrong (the stop),
where it is right (the target), and when it is over no matter what (flat-by).

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --write                         # from trader-us/entry.json
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --from trader-us/entry.json --target 2R --write
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --symbol MGNI --entry 30.66 --or-high 30.65 --or-low 29.62 --setup sip
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --stop atr:0.5 --offline chart.json
python3 "${CLAUDE_SKILL_DIR}/exit.py" show
```

Flags: `--stop` (or-low, or-mid, atr:K, pct:X, price:X), `--target` (3R,
2R, 1.5R, price:X), `--flat-by HH:MM` (New York, or "22:50 Cairo"), `--date`,
`--time`, `--json`, `--now "2026-12-07 09:36"` (New York) or
`--now "2026-12-07 16:36 Cairo"`. plan.json keeps New York times; the printed
plan shows Cairo first.

## The rules

- Long only. The stop must be under the entry and the target over it.
- Default stop for sip and orb: one cent under the opening-range low
  ($0.0001 under $1). The rule's backtest used exactly this.
- Default target: 3R, three times the risk a share.
- Flat by 22:50 Cairo, 15:50 ET (19:50 Cairo on an early-close day; 21:50
  Cairo in the 6-hour weeks): every position is sold by
  then, win or lose. No overnight holds: the risk check and the alerts assume it.
- A plan that risks more than the config allows, or has a reward:risk under
  `min_reward_risk`, is refused with the reason.

## Example: the MGNI buy stop, 2026-12-07

```
Exit plan: MGNI long, Mon 2026-12-07, Stocks in Play buy stop on 5-minute bars
  Entry         $30.66
  Stop          $29.61  one cent under the opening-range low: $29.62 - $0.01 = 29.61
  Target        $33.81  3R (three times the risk)
  Risk a share  $1.05 (3.42% of the entry)
  Reward:risk   3.0
  Flat by       22:50 Cairo (15:50 ET), win or lose: no overnight hold (the sell warning comes 5+ minutes before)
  The order     a BUY STOP at $30.66 with this stop and target attached (a bracket, if your broker offers one)
Set before the entry. If price hits the stop, you are out; never move it further away.
Enter the stop and target yourself in your broker app: nothing here places an order.
```

## Steps

1. `plan --write` right after `/nasdaq-entry check TICKER --write`.
2. Tell the user the stop, the target, the risk a share and the flat-by time.
3. Then `/nasdaq-timemachine` for the odds and `/nasdaq-budget` for the size.

## What it never does

It never places an order, never moves a stop further away once a trade is
open, and never plans an overnight hold.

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
