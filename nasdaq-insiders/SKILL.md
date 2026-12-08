---
name: nasdaq-insiders
description: >-
  Insider tracker for US stocks, from SEC EDGAR. Reads Form 4 (what officers,
  directors and 10% owners bought and sold, at what price, under a 10b5-1
  plan or not, and what they own after), Form 144 (sales they plan to make)
  and Schedule 13D/13G (5%+ stakes, activist or passive) for the stocks the
  user watches or holds, or the SEC's newest Form 4s across NASDAQ. Flags an
  open-market buy, a cluster of insiders, a sale of $1M+ outside a plan, and a
  new 13D. Shows only what is new since the last check. Use when the user
  says "are insiders buying", "who's selling MGNI", "any Form 4s", "insider
  activity", "who owns 5%", or "latest insider buys".
argument-hint: "[--tickers A B] [--latest] [--days N] [--kind purchase,sale,planned,stake|all] [--all]"
---

# nasdaq-insiders

Insiders sell for many reasons (taxes, a house, a plan set months ago) and
buy for one. This reads the filings, sorts the routine from the unusual and
shows the user the difference.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/insiders.py"                              # watchlist + plan + portfolio tickers
python3 "${CLAUDE_SKILL_DIR}/insiders.py" --tickers MGNI CDNA --days 60
python3 "${CLAUDE_SKILL_DIR}/insiders.py" --latest                     # the SEC's newest Form 4s, NASDAQ issuers
python3 "${CLAUDE_SKILL_DIR}/insiders.py" --latest --kind purchase     # open-market buys only
python3 "${CLAUDE_SKILL_DIR}/insiders.py" --tickers MGNI --kind all --all
```

Flags: `--any-exchange` (with --latest: NYSE and Cboe issuers too),
`--holder NAME`, `--min-value USD`, `--max-docs N` (20 a ticker), `--dry-run`,
`--json`, `--offline DIR`, `--now`.

## The kinds

- **purchase** (Form 4 code P): bought on the open market with their own
  money. The strongest signal in the set, and a cluster of them more so.
- **sale** (S): sold on the market. "10b5-1 plan" means it was scheduled
  months before; a sale outside a plan is the insider's choice that day.
- **planned** (Form 144): a notice of a sale to come, often after vesting.
- **stake** (13D/13G): a 5%+ holder. 13D = may push the company (activist);
  13G = passive.
- **exercise** (M, X), **tax** (F), **grant** (A), **gift** (G), **other**:
  compensation mechanics, hidden unless `--kind all`.

## Example: MGNI, last 60 days (2026-12-08 14:53 Cairo)

```
  MGNI   MAGNITE, INC.: bought $0 (0 insiders), sold $1.42M (4 insiders, $57K under 10b5-1 plans); planned sales $4.34M (Form 144).

  2026-12-07 MGNI   PLANS TO SELL SEAN BUCKLEY (Officer) 28,703 sh ~$828K around 2026-12-07 (Exercise of Stock Options)
  2026-11-17 MGNI   SELL          Caine Paul (Director) 17,494 sh @ $28.63  $501K  owns 107,407 after
  2026-11-12 MGNI   SELL          Yu Diane (Director) 20,000 sh @ $29.17  $583K  owns 61,279 after
  2026-11-09 MGNI   SELL          Buonasera David (Chief Technology Officer) 871 sh @ $29.00  $25K  10b5-1 plan  owns 238,578 after
  2026-11-05 MGNI   STAKE         MGNI filed SCHEDULE 13G/A: a passive 5%+ holder
```

Read: officers selling after option exercises and vesting, directors trimming,
no buys. Routine for a company whose stock-based pay vests through the year;
not a signal on its own.

## Timing

A Form 4 is due within two business days of the trade, a 13D within five
business days of crossing 5%. Fast, but after the fact: the price may have
moved already. State it.

## Steps

1. Run it for the user's tickers. Give the summary line first, then any "!"
   row (an open-market buy, a cluster, a $1M+ sale outside a plan, a new 13D).
2. Say what kind each row is; a plan sale is not a vote against the company.
3. The SEC gets a generic program name unless the user sets
   `sec_user_agent` in `trader-us/config.json`; never the user's email
   without their say-so.

## What it never does

It never turns a filing into a trade or a verdict, and never guesses why an
insider sold.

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
