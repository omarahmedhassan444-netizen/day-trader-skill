---
name: nasdaq-broker
description: >-
  Order tickets for US day trades, entered by hand. Prints each order that
  passed /nasdaq-risk today as a step-by-step ticket for the user's own broker
  app (a BUY STOP with a bracket stop-loss and take-profit, the 22:30 Cairo
  cancel, the 22:50 Cairo flat-by, New York times in brackets), PAPER or REAL
  MONEY by the config and the edge gate, and
  records the user's explicit yes or no for each ticket, what they did in the
  app, the fill and the exit. Never places an order, never connects to a
  broker, never asks for logins. Use when the user says "show the ticket",
  "yes", "no", "I placed it", "I got filled", "I'm out", "flatten MGNI", or
  after /nasdaq-risk.
argument-hint: "[show | approve --index N --reply yes | decline --index N | result --index N --status placed | fill | flatten --symbol S | log]"
---

# nasdaq-broker

A ticket is what the user types into their own broker app, one field at a
time. Claude prints it; the user decides, enters it and reports back.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/ticket.py" show                                      # every PASSed order, one ticket each
python3 "${CLAUDE_SKILL_DIR}/ticket.py" approve --index 1 --reply "yes"           # ONLY after the user typed yes for ticket 1
python3 "${CLAUDE_SKILL_DIR}/ticket.py" decline --index 1 --reply "no"
python3 "${CLAUDE_SKILL_DIR}/ticket.py" result --index 1 --status placed          # entered in the app (or skipped / failed)
python3 "${CLAUDE_SKILL_DIR}/ticket.py" result --index 1 --status placed --filled-qty 92 --filled-price 30.68
python3 "${CLAUDE_SKILL_DIR}/ticket.py" fill --symbol MGNI --side sell --qty 92 --price 29.58   # the exit
python3 "${CLAUDE_SKILL_DIR}/ticket.py" flatten --symbol MGNI                     # a sell ticket that closes it by 22:50 Cairo
python3 "${CLAUDE_SKILL_DIR}/ticket.py" log                                       # today's decisions
```

## The yes

- One ticket, one yes. "yes" in the chat after the ticket for order 1 is a
  yes for order 1 only, never for a batch, never for a later order.
- No yes, no `approve`; `--reply` records the user's words exactly. Silence, "maybe" or "looks good" is not a yes: ask.
- `approve` refuses an order that did not PASS nasdaq-risk today or that
  changed since.
- A PAPER ticket says "do NOT enter it in your broker app"; the yes records a
  paper trade. The config's `paper` and the edge gate decide which it is.

## Example: MGNI, 2026-12-07 16:36 Cairo (paper)

```
ORDER 1 of 1, PAPER: practice only, do NOT enter it in your broker app
  BUY 92 MGNI, BUY STOP at 30.66, good for today
  stop-loss 29.61
  take-profit 33.81
  max loss about $99.53 if the stop fills at 29.61 (it can fill worse in a fast market)
  READY: nasdaq-risk PASS, waiting for your yes
  To enter it yourself:
    1. In your broker app: BUY 92 shares of MGNI, a STOP order (buy stop) with stop price 30.66 ...
    2. Attach the exits as a bracket (one-cancels-other) if your broker app offers it ...
    3. If it has not filled by 22:30 Cairo (15:30 ET), CANCEL it (and its bracket) ...
    4. Flat by 22:50 Cairo (15:50 ET): sell whatever is still open ...
    5. Check the live price in your broker app first, and do not chase: if it is already over 30.66, skip it.
  Reply "yes" to take this one trade, or "no" to skip it. Nothing is sent anywhere:
  record it as a paper trade.
```

## Steps

1. `show`. Paste the ticket to the user as printed (its times are Cairo time
   for that day, New York in brackets: never convert them yourself).
2. Wait for "yes" or "no" for that ticket. Then `approve --index N --reply`
   with the user's words, or `decline --index N`.
3. After the user acts in the app: `result --index N --status placed`
   (with `--filled-qty` and `--filled-price` once it fills), `fill` for the
   exit, and `flatten --symbol SYMBOL` at the 22:45 Cairo warning if still open.
4. The fill and the exit feed `trader-us/portfolio.json`, which the next
   risk check reads (settled cash, today's losses, the trade count).

## What it never does

It never places, changes or cancels an order anywhere, never connects to a
broker or an API, and never asks for a login, password, PIN, card number,
account number or 2FA code. If the user offers one, tell them not to share it.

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
