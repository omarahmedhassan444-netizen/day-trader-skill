---
name: nasdaq-budget
description: >-
  Budget and position sizer for US day trades. Sizes the planned trade in
  trader-us/plan.json so a stop-out loses no more than the user's max loss a
  trade (fees and slippage included), and checks the position cap, the max
  order and the cash (with a buffer, settled cash in a cash account), the
  smallest limit winning. Writes the proposed order (a BUY STOP with its
  stop-loss and take-profit) to trader-us/orders.json for /nasdaq-risk. Can
  also split a budget across a list of weights for a long-term portfolio. Use
  when the user says "how many shares", "size it", "what can I afford", "how
  much do I put in", or after /nasdaq-timemachine.
argument-hint: "[--plan trader-us/plan.json] [--budget USD] [--write] | --weights AAPL=40,MSFT=20"
---

# nasdaq-budget

Size comes from the stop, not from a feeling. The max loss a trade divided by
the risk a share (with costs) gives the shares; the other limits can only
make it smaller.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py" --write                    # from trader-us/plan.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --budget 10000 --write
python3 "${CLAUDE_SKILL_DIR}/size.py" --limit 30.60 --write      # a limit order instead of the buy stop
python3 "${CLAUDE_SKILL_DIR}/size.py" --targets "${CLAUDE_SKILL_DIR}/targets.example.json" --budget 5000
```

Flags: `--plan`, `--config` (default `trader-us/config.json`), `--market`,
`--prices`, `--portfolio`, `--now`, `--json`, and for weights mode
`--weights`, `--targets`, `--top N`, `--whole-shares`, `--cents`.

## The config

`trader-us/config.json` holds the user's limits. If it is missing, make it
with `python3 nasdaq/nasdaq-data/us_data.py setup` (a copy of
`config.example.json`; it never overwrites one) and set the budget and the max
loss with the user. Every number in it is a starting value:

- `budget` (25,000) and `cash_buffer_pct` (10): what the tools may use.
- `max_loss_per_trade_usd` (100), `max_daily_loss_usd` (300),
  `max_trades_per_day` (3).
- `max_position_pct` (50), `max_order_usd`, `min_order_usd`.
- `fee_pct` (0.003% a side: the SEC fee on sales and FINRA's small fee),
  `commission_per_share`, `slippage_pct` (0.05% a side).
- `fractional` (false: whole shares).
- `account_type` (cash: only settled cash buys; US trades settle T+1).

## Example: MGNI, 2026-12-07, the default config

```
Limits (whole shares; the smallest one wins):
  max loss      $100 max loss / 1.0819 risk a share (with 0.03 costs)       92 shares  <- binds
  position cap  50% of $25,000 = $12,500 / 30.66                           407 shares
  max order     $12,500 / 30.66                                            407 shares
  cash          budget $25,000 minus the $2,500 cash buffer = $22,500 / 30.66 733 shares

Size: 92 shares of MGNI = $2,820.72 at 30.66. Max loss at the stop, with costs: $99.53.
Proposed order (you enter it yourself in your broker app; nothing has been placed):
  buy 92 MGNI, BUY STOP at 30.66, day, take-profit 33.81, stop-loss 29.61
```

## Steps

1. `size.py --write` after `/nasdaq-exit plan --write`. With no config it
   stops and says so: run `us_data.py setup` first.
2. Tell the user the shares, the dollars, which limit binds and the max loss
   with costs. A buy stop can fill above its price in a fast move; say so.
3. Then `/nasdaq-risk`.

Weights mode (`targets.example.json`: AAPL 40, MSFT 20, NVDA 20, AMZN 20) is
a split of a budget for a buy-and-hold list, not a recommendation of those
stocks.

## What it never does

It never places an order, never sizes past the max loss, and never uses
margin, options or leverage.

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
