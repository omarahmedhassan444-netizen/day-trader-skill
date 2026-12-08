---
name: nasdaq-alerts
description: >-
  Price and time alerts plus the US market clock. Says whether the market is
  open in Cairo time (New York in brackets, both daylight-saving rules,
  holidays and early closes), gives real-time quotes, and watches rules:
  above, below, a percent move, the opening bell, and from a trade plan the
  fill, the 22:25 Cairo cancel warning, halfway-to-stop and halfway-to-target
  warnings, the stop, the target, the 22:45 Cairo five-minute sell warning
  and the 22:50 Cairo flat-by. Rings on
  the Mac and on the phone (ntfy, free). Use when the user says "is the
  market open", "alert me if MGNI drops", "watch my stop", "ping my phone",
  "set up notifications", or after /nasdaq-broker.
argument-hint: "[clock | quote A B | add ... | add --from-plan | check | list | reset ID | notify-setup | notify-test]"
---

# nasdaq-alerts

Alerts carry the 5-minute rule: every action the user must take gets a
warning at least 5 minutes before it is due (22:25 Cairo before the 22:30
cancel, 22:45 Cairo before the 22:50 flat-by, a halfway alert before the stop
and the target; an hour earlier in the 6-hour weeks). day.py marks a trigger that came without a heads-up LATE: skip it.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/alerts.py" clock                       # open? next open, early close, in Cairo time
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote MGNI CDNA             # real-time quotes
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --from-plan             # every rule for trader-us/plan.json
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol CDNA --pct 3 --id cdna-move-3
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol AAPL --below 240
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --opening-bell
python3 "${CLAUDE_SKILL_DIR}/alerts.py" check                       # run every minute while a trade is on
python3 "${CLAUDE_SKILL_DIR}/alerts.py" list
python3 "${CLAUDE_SKILL_DIR}/alerts.py" reset cdna-move-3
python3 "${CLAUDE_SKILL_DIR}/alerts.py" notify-setup                # make a private ntfy topic
python3 "${CLAUDE_SKILL_DIR}/alerts.py" notify-test
```

Other flags: `add --at HH:MM --label TEXT --before-close` (New York time, or
`--at "22:45 Cairo"`), `--date`,
`--direction`, `--rearm`, `--note`; `check --no-notify --offline DIR --now`.

## The plan rules (`add --from-plan`), MGNI 2026-12-07

```
mgni-plan-fill         fill at 30.66: check your fill; the bracket stop 29.61 and target 33.81 are live now
mgni-cancel-warning    22:25 Cairo (15:25 ET)  cancel the unfilled buy stop at 22:30 Cairo (unless filled)
mgni-cancel            22:30 Cairo (15:30 ET)  no new trades after 22:30 Cairo           (unless filled)
mgni-plan-warn-stop    below 30.13: halfway to the stop 29.61: open your broker app   (after the fill)
mgni-plan-warn-target  above 32.23: halfway to the target 33.81: open your broker app (after the fill)
mgni-plan-stop         stop 29.61
mgni-plan-target       target 33.81
mgni-flat-by-warning   22:45 Cairo (15:45 ET)  5-minute warning: sell by 22:50 Cairo
mgni-flat-by           22:50 Cairo (15:50 ET)  flat by close
```

`alerts.json` keeps New York times (the market's clock); `list`, `check`
and the phone show Cairo time first. A plan's own times are already set for
its day; a `--before-close` rule typed by hand moves up 3 hours on a 13:00
New York (20:00 Cairo) early close (the day after Thanksgiving, Christmas
Eve, July 3 in some years), so a 22:50 Cairo flat-by becomes 19:50 Cairo.

## Notifications

- Mac: a system notification (`notify_mac`, on by default).
- Phone: `notify-setup` makes a private random ntfy topic and saves it in
  `trader-us/config.json` (`notify_ntfy_topic`); the user installs the free
  ntfy app and subscribes to that topic. No account, no login. Only the
  alert text is sent: the ticker, the price and the rule.
- day.py rings the same channels with `--notify`.

## Steps

1. For a trade: `add --from-plan` after the ticket, then `check` every minute
   (or leave day.py running, which does it).
2. Tell the user which rules are armed and when each warning comes.
3. Clock questions ("is it open", "when does NASDAQ open in Egypt"): `clock`,
   and answer in Cairo time first, as it prints.

## What it never does

It never places, moves or cancels an order. An alert is a reminder for the
user to act in their own app.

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
