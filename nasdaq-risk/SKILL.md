---
name: nasdaq-risk
description: >-
  Risk check for US orders. Checks every proposed order in
  trader-us/orders.json against the user's limits before a ticket is printed:
  a stop on every buy, max loss a trade and a day (fees and slippage in), the
  trade count, position and order caps, the entry window (16:35 to 22:30
  Cairo, 09:35 to 15:30 New York), the flat-by time, settled cash in a cash account (T+1, no
  good-faith violations), the pattern-day-trader rule while the user's broker
  keeps it, the earnings blackout, the price and liquidity floors, a blocked
  list, and no options, margin or short selling. PASS or BLOCK with the
  reason. Use when the user says "check this order", "is this allowed", "risk
  check", "can I take this trade", or after /nasdaq-budget.
argument-hint: "[--orders trader-us/orders.json] [--earnings trader-us/earnings.json] [--now \"YYYY-MM-DD HH:MM\"]"
---

# nasdaq-risk

The risk check is the gate between a plan and a ticket. /nasdaq-broker prints
only an order that passed here, today, unchanged.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/check.py"                              # trader-us/orders.json
python3 "${CLAUDE_SKILL_DIR}/check.py" --orders trader-us/orders.json --earnings trader-us/earnings.json
python3 "${CLAUDE_SKILL_DIR}/check.py" --no-write --json
```

Flags: `--config`, `--portfolio` (default `trader-us/portfolio.json`; without
one, a fresh account funded with the budget), `--prices`, `--state` (what
nasdaq-broker recorded today), `--now`, `--today`, `--out`.

## The checks (each one can BLOCK)

- **Stop**: every buy has a stop under the entry (`require_stop`).
- **Max loss**: shares x (entry - stop) plus costs, under
  `max_loss_per_trade_usd`; the day's losses plus this one under
  `max_daily_loss_usd`.
- **Counts**: `max_trades_per_day`, `max_orders_per_day`.
- **Size**: `max_position_pct` of the budget, `max_order_usd`,
  `min_order_usd`, reward:risk at least `min_reward_risk`.
- **Time**: no entries before `no_entries_before` (09:35 New York, 16:35
  Cairo) or after `no_entries_after` (15:30 New York, 22:30 Cairo); on a
  13:00 New York (20:00 Cairo) early close the cutoff moves to 12:30
  (19:30 Cairo). The config keeps New York times; messages print Cairo first.
- **Cash (T+1)**: a cash account buys only with settled cash. Money from a
  sale settles the next business day; spending it on a trade that is sold
  the same day is a good-faith violation, blocked.
- **PDT**: FINRA ended the $25,000 pattern-day-trader rule on June 4, 2026,
  but brokers may keep it until October 20, 2027. With
  `broker_enforces_pdt` true and a margin account under $25,000: 3 day
  trades in 5 business days.
- **Earnings**: no day trade in a stock reporting today or before the next
  open (`earnings_blackout`, dates from nasdaq-scanner).
- **Floors**: `min_price` ($5), `min_dollar_volume` ($20M), `exchanges`.
- **Never**: options, margin borrowing, short selling, leverage, a ticker in
  `blocked`.

## Example: the MGNI order, 2026-12-07 16:36 Cairo

```
PASS  #1 buy MGNI 92 shares, entry
          entry 30.66 (the stop price), stop 29.61, target 33.81: risk 1.05 a share
          max loss $99.53 (limit $100), reward:risk 3.00 (min 1)
          today before this: 0 of 3 trades, $0 of $300 daily loss

1 passed, 0 blocked at Mon 2026-12-07 16:36 Cairo (09:36 ET). Cash after the passed orders: $22,179.28, settled $22,179.28 (paper, cash account).
Every order passed. nasdaq-broker prints each ticket; you enter it yourself in your broker app.
```

## Steps

1. Run it after `/nasdaq-budget --write`. Give each verdict with its reason.
2. A BLOCK is final for that order. Do not loosen a limit to make it pass;
   the user changes their own config if they choose to.
3. A PASS goes to `/nasdaq-broker show`.

## What it never does

It never places an order, never edits the user's limits, and never passes an
order without a stop.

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
