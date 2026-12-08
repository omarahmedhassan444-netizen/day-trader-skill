#!/usr/bin/env python3
"""One command for the whole US trading day: nasdaq-data/day.py.

    python3 nasdaq-data/day.py                 # from the nasdaq-trader folder, before 16:30 Cairo
    python3 nasdaq-data/day.py --trades 2      # up to 2 tickets today (default: trades_per_day, 1)
    python3 nasdaq-data/day.py --offline DIR --now "2026-12-07 09:20"   # replay a saved day (New York time)

Start it before the US open (16:30 Cairo; 15:30 Cairo in the weeks when Cairo is only 6 hours
ahead: us_data.py calendar lists them) and leave the window open. Every time prints in Cairo
time with New York time (ET) in brackets: "16:35 Cairo (09:35 ET)". It:

  1. keeps the Mac awake (macOS caffeinate) until it ends;
  2. before the open: reads the pool (the 300 most traded NASDAQ stocks over $5,
     TradingView's screener), the pre-market movers among them, every next earnings
     date (saved to trader-us/earnings.json) and 16 sessions of 5-minute bars for the
     pool, so nothing is slow at 16:35 Cairo;
  3. at the open, 16:30 Cairo (09:30 ET), pushes GET READY: the picks come in 5 minutes, open your broker app;
  4. at 16:35 Cairo (09:35 ET), the moment the first 5-minute bar closes, ranks the pool exactly like
     the backtest (nasdaq-data/rule.py through pool.py): the opening range's volume
     against the stock's own 14-session average (RVOL), a green range, liquidity,
     ATR, no earnings today. The top 20 are in play;
  5. for the best of them, in RVOL order, until it has your number of tickets: skips
     a stock that already reached its buy stop or sits within 0.3% of it (no
     chasing), then plans the stop and the 3R target (nasdaq-exit), replays it
     (nasdaq-timemachine), sizes it (nasdaq-budget), checks your limits, the T+1
     settled cash, the PDT rule and earnings (nasdaq-risk) and pushes the ticket: a
     BUY STOP bracket you place yourself, good until 22:30 Cairo (15:30 ET), flat by
     22:50 Cairo (15:50 ET);
  6. rings the trade's alerts every minute (filled, 5 minutes before an unfilled buy
     stop must be cancelled, cancel at 22:30 Cairo, stop, target, 5 minutes before flat_by,
     flat_by) until 22:51 Cairo (19:51 on an early-close day);
  7. after the close journals every in-play stock's paper result (paper.py) and
     pushes the day's summary with the paper record and the edge gate.

The edge gate: the backtest of this rule LOST money after costs (about -0.06R a trade
over 64 sessions). So with "require_paper_edge" on (the default) every ticket is
PAPER until the paper journal shows an edge (paper.py gate), whatever "paper" says.

It NEVER places an order and never connects to a broker: you place the ticket in your
broker's app yourself (or don't). A BLOCK from the risk check means no ticket for that
stock. Ctrl + C stops it at any point. Not financial advice.
"""

import argparse
import datetime
import importlib.util
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PACK = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import us_data as E  # noqa: E402
import rule as R  # noqa: E402
import pool as P  # noqa: E402
import paper  # noqa: E402

PY = sys.executable or "python3"
LEAD_MIN = 5          # minutes of warning before you act; never shortened
SETTLE = 5            # seconds after a bar closes before it is read
RECORD_AFTER = 5      # minutes after the close before the paper journal is written
DOWN_MINUTES = 10     # minutes without a connection before a step gives up
SLEEP_GAP = 180       # a gap this long between two clock readings means the computer slept


def _load(folder, name):
    spec = importlib.util.spec_from_file_location("day_" + name, os.path.join(PACK, folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


entry = _load("nasdaq-entry", "entry")


def tool(folder, name):
    return os.path.join(PACK, folder, name + ".py")


def say(msg):
    print(msg, flush=True)


def at(utc):
    """"16:35 Cairo (09:35 ET)"."""
    return E.cairo_et(utc)


def stamp(utc):
    """The log's time: "16:35 Cairo"."""
    return E.to_cairo(utc).strftime("%H:%M ") + E.CAIRO


# ---------------------------------------------------------------- the clock

class Clock(object):
    """Real time, or a replay clock that only moves when it sleeps."""

    def __init__(self, start=None):
        self.sim = start
        self.prev = None
        self.slept = []

    def now(self):
        t = self.sim if self.sim is not None else E.utc_now()
        if self.prev is not None and (t - self.prev).total_seconds() > SLEEP_GAP and self.sim is None:
            self.slept.append((stamp(self.prev), stamp(t)))
            say("%s  the computer was asleep from %s to %s: nothing was checked then." % (stamp(t), stamp(self.prev),
                                                                                       stamp(t)))
        self.prev = t
        return t

    def sleep(self, seconds):
        seconds = max(1, int(round(seconds)))
        if self.sim is not None:
            self.sim += datetime.timedelta(seconds=seconds)
        else:
            time.sleep(seconds)

    def until(self, target):
        """Sleep until `target` (naive UTC), in steps of at most a minute so a sleeping computer catches up."""
        while True:
            left = (target - self.now()).total_seconds()
            if left <= 0:
                return
            self.sleep(min(60, left))


# ---------------------------------------------------------------- data

def merge(old, new):
    """Two lists of bars -> one, by start time; the newer bar wins (a forming bar grows)."""
    by_t = dict((b["t"], b) for b in old)
    for b in new:
        by_t[b["t"]] = b
    return [by_t[t] for t in sorted(by_t)]


def refresh(intraday, symbols, n_bars, say_fail=True):
    """Today's newest bars for `symbols` (TradingView, ~50 a connection), merged into intraday.
    -> {SYMBOL: reason} for the ones that failed."""
    r = E.chart_many(symbols, "5m", n_bars)
    for s, ser in r["ok"].items():
        intraday[s] = merge(intraday.get(s, []), ser["bars"])
    if say_fail:
        for s, e in sorted(r["errors"].items())[:5]:
            say("  note: %s: %s" % (s, e))
        if len(r["errors"]) > 5:
            say("  note: %d more tickers failed (%s)" % (len(r["errors"]) - 5, ", ".join(sorted(r["errors"])[5:])))
    return r["errors"]


def chart_for(sym, bars, now, live):
    """The entry tool's chart for one stock. A replay gets closed bars only (no peeking at the bar still
    forming); live data keeps the forming bar, whose high so far is real (the buy stop fills on a touch)."""
    use = bars if live else P.closed_only(bars, now)
    series = {"symbol": sym, "interval": "5m", "bars": use, "delay_seconds": 0 if live else None,
              "exchange": E.LISTING.get(sym, E.HOME_LISTING)}
    return entry.parse_chart(json.dumps(E.to_chart_json(series, now if live else None)), sym)


def before_day(bars, day):
    return [b for b in bars or [] if E.et_of_ts(b["t"]).date() < day]


# ---------------------------------------------------------------- the trade steps

def run(args, label, show=True):
    """Run one tool, print its output, return (exit code, output)."""
    p = subprocess.run([PY] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    out = p.stdout or ""
    if show:
        say("---- %s" % label)
        say(out.rstrip())
    return p.returncode, out


def trade_steps(sym, res, now, cfg_path, target, td, now_text=None, replay=True, offline=None, budget=None):
    """Plan, replay, size and check one buy stop. -> (passed, summary, order or None)"""
    entry_path, plan_path, orders_path = (os.path.join(td, n) for n in ("entry.json", "plan.json", "orders.json"))
    entry.write_json(entry_path, entry.entry_doc(res, now))
    nowarg = ["--now", now_text] if now_text else []
    code, _ = run([tool("nasdaq-exit", "exit"), "plan", "--from", entry_path, "--target", target,
                   "--config", cfg_path, "--write", plan_path] + nowarg, "stop and target")
    if code:
        return False, "the exit plan was refused (see above)", None
    plan = E.read_json(plan_path, {}) or {}
    verdict = ""
    if replay:
        off = []
        if offline:
            p = entry.offline_file(offline, sym, "5m")
            off = ["--offline", p]
        code, out = run([tool("nasdaq-timemachine", "timemachine"), "run", "--plan", plan_path,
                         "--until", plan.get("flat_by") or "15:50"] + nowarg + off, "the odds (Time Machine)")
        for line in out.splitlines():
            if line.startswith(("Close to", "Leans", "Strongly", "No replay")):
                verdict = line.strip()
    code, _ = run([tool("nasdaq-budget", "size"), "--plan", plan_path, "--config", cfg_path,
                   "--write", orders_path] + nowarg + (["--budget", str(budget)] if budget else []), "size")
    if code:
        return False, "no ticket: the size was refused (see above)", None
    code, out = run([tool("nasdaq-risk", "check"), "--orders", orders_path, "--config", cfg_path,
                     "--earnings", os.path.join(td, "earnings.json")] + nowarg, "risk check")
    if code:
        reasons = [ln.strip() for ln in out.splitlines() if ln.strip().startswith(("BLOCK", "-"))]
        return False, "BLOCKED by your limits: " + " ".join(reasons[:3]), None
    run([tool("nasdaq-broker", "ticket"), "show", "--orders", orders_path, "--config", cfg_path] + nowarg,
        "your ticket")
    o = (E.read_json(orders_path, {}) or {}).get("orders", [None])[0]
    if not o:
        return False, "no order in %s" % orders_path, None
    pl = o.get("plan") or {}
    day = E.to_et(now).date()
    summary = ("BUY STOP %s %s at %s, stop %s, target %s, good until %s, flat by %s. At the stop you lose "
               "about %s.%s" % (o["qty"], sym, o.get("stop_price") or o.get("limit_price") or "market",
                                o["stop_loss_stop_price"], o["take_profit_limit_price"],
                                E.et_clock((res.get("order") or {}).get("good_until") or "15:30", day),
                                E.et_clock(plan.get("flat_by") or "15:50", day),
                                E.money(pl.get("max_loss") or 0), (" " + verdict) if verdict else ""))
    return True, summary, o


def alerts_add(cfg_path, td, day):
    run([tool("nasdaq-alerts", "alerts"), "add", "--from-plan", "--plan", os.path.join(td, "plan.json"),
         "--config", cfg_path, "--date", day.isoformat()], "trade alerts set")


def alerts_check(now, cfg_path, offline=None):
    args = [tool("nasdaq-alerts", "alerts"), "check", "--config", cfg_path, "--now",
            E.to_et(now).strftime("%Y-%m-%d %H:%M")]
    if offline:
        args += ["--offline", offline]
    _, out = run(args, "alerts", show=False)
    for line in out.splitlines():
        if line.startswith(("ALERT", "note:", "error:")):
            say("%s  %s" % (stamp(now), line))


# ---------------------------------------------------------------- the day

def gate_config(cfg, cfg_path, td, gate):
    """The config the tools read. With the gate shut, a copy that says paper: true."""
    if cfg.get("paper", True) or gate["open"]:
        return cfg_path
    path = os.path.join(td, "state", "day-config.json")
    E.write_json(path, dict(cfg, paper=True, _day_py="paper forced: the edge gate is shut (paper.py gate)"))
    return path


def pick(top, intraday, daily, now, cfg, live, log):
    """In-play stocks in RVOL order with the entry tool's verdict; a stock already through its buy stop,
    or within the chase distance, is skipped. -> [(symbol, result)] still placeable."""
    out = []
    ecfg = dict(entry.DEFAULTS)
    for k in entry.DEFAULTS:
        if cfg.get(k):
            ecfg[k] = cfg[k]
    for c in top:
        sym = c["symbol"]
        day = E.to_et(now).date()
        res = entry.evaluate_sip(chart_for(sym, intraday[sym], now, live), now, ecfg,
                                 before_day(daily.get(sym), day), rule_cfg=cfg)
        if res["status"] == "triggered":
            log.append(("late", sym))
            say("  %-6s SKIP: it already reached its buy stop %s in the %s bar, before a ticket could be placed. "
                "Don't chase." % (sym, E.px(res["level"]), res["trigger"]["bar_start"]))
        elif res["status"] == "ready" and res.get("chase"):
            log.append(("chase", sym))
            say("  %-6s SKIP: the price %s is within %.1f%% of the buy stop %s: no time to place it. Don't chase."
                % (sym, E.px(res["last"]["close"]), entry.CHASE_PCT, E.px(res["level"])))
        elif res["status"] != "ready":
            log.append(("skip", sym))
            say("  %-6s SKIP: %s" % (sym, res.get("reason")))
        else:
            out.append((sym, res))
    return out


def record_paper(intraday, daily, day, st, earnings, ticketed, journal, offline, top, now):
    """After the close: today's in-play stocks played out, journaled. -> (rows, line)"""
    if not offline and top:
        refresh(intraday, [c["symbol"] for c in top], R.SESSION_BARS + 2)
    rows, info = paper.play_day(intraday, daily, day, st, earnings, ticketed, picked=top or None)
    paper.store(rows, info, day, journal, "offline" if offline else "tradingview", now)
    f = [t for t in rows if t["R"] is not None]
    line = "Paper today: %d in play, %d filled%s" % (
        len(rows), len(f), (", average %+.2fR after costs" % (sum(t["R"] for t in f) / len(f))) if f else "")
    mine = [t for t in rows if t["ticketed"]]
    if mine:
        line += "; your ticket%s: %s" % ("s" if len(mine) > 1 else "", ", ".join(
            "%s %s" % (t["symbol"], ("%+.2fR" % t["R"]) if t["R"] is not None else t["status"]) for t in mine))
    return rows, line


def summary(log, clock, gate, real, paper_line):
    def names(kind):
        xs = [s for k, s in log if k == kind]
        return ("%d (%s)" % (len(xs), ", ".join(xs))) if xs else "0"
    parts = ["Tickets %s" % names("ticket"), "skipped as already through %s" % names("late"),
             "too close to chase %s" % names("chase"), "blocked %s" % names("blocked")]
    if clock.slept:
        parts.append("asleep %s" % ", ".join("%s to %s" % g for g in clock.slept))
    elif not getattr(clock, "sim", False):
        parts.append("the computer stayed awake")
    if paper_line:
        parts.append(paper_line)
    parts.append("Edge gate: %s" % gate["why"])
    return ". ".join(parts) + ". " + ("REAL MONEY mode." if real else "Paper mode.")


def keep_awake():
    if sys.platform == "darwin":
        try:
            return subprocess.Popen(["caffeinate", "-dimsw", str(os.getpid())])
        except OSError:
            return None
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="The whole US trading day in one command (never places orders).")
    ap.add_argument("--trades", type=int, help="tickets to set up today (default: trades_per_day, else 1)")
    ap.add_argument("--target", help="the target: 3R (default: the rule's target_r), 2R, price:X")
    ap.add_argument("--limit", type=int, default=P.POOL, help="the pool: the N most traded stocks (default 300)")
    ap.add_argument("--config", default=E.CONFIG)
    ap.add_argument("--journal", default=paper.JOURNAL)
    ap.add_argument("--no-replay", action="store_true", help="skip the Time Machine")
    ap.add_argument("--no-paper", action="store_true", help="do not journal the day after the close")
    ap.add_argument("--offline", metavar="DIR", help="replay a saved day (tests): DIR/5m and DIR/1d chart files")
    ap.add_argument("--alerts-offline", metavar="DIR", help="saved quotes for the alerts (tests)")
    ap.add_argument("--now", help='start the clock here for a replay: "2026-12-07 09:20" (New York) or '
                                  '"2026-12-07 16:20 Cairo"')
    ap.add_argument("--notify", action="store_true", help="with --offline: push the notifications anyway")
    a = ap.parse_args(argv)

    td = E.WORK
    if os.path.exists(a.config):
        cfg = E.read_json(a.config, {}) or {}
    elif a.offline:
        cfg = {k: v for k, v in (E.read_json(E.EXAMPLE_CONFIG, {}) or {}).items() if not k.startswith("_")}
        a.config = os.path.join(td, "state", "replay-config.json")
        E.write_json(a.config, cfg)
    else:
        say("No %s. Make it first: python3 nasdaq-data/us_data.py setup (a copy of the example: paper, "
            "safe limits), set your budget and max loss in it, then run this from the nasdaq-trader folder."
            % a.config)
        return 1
    clock = Clock(entry.parse_now(a.now) if a.now else None)
    live = not a.offline
    now_text = (lambda: E.to_et(clock.now()).strftime("%Y-%m-%d %H:%M")) if a.now else (lambda: None)

    def notify(title, body, urgent=False):
        if a.offline and not a.notify:
            return
        _, errs = E.notify(title, body, cfg, urgent=urgent)
        for e in errs:
            say("note: " + e)

    awake = keep_awake() if live else None
    log, started, stopped = [], False, False
    gate, real, paper_line = {"why": "not checked", "open": False}, False, None
    try:
        now = clock.now()
        local = E.to_et(now)
        day = local.date()
        sess = E.session(day)
        if not sess:
            say("The US market is closed today, %s (%s). Next session: %s." % (
                day.strftime("%a %Y-%m-%d"), E.trading_day(day)[1], E.et_clock(E.next_open(day), date=True)))
            return 0
        st = R.settings(cfg)
        target = a.target or ("%gR" % st["target_r"] if st["target_r"] else "3R")
        first, last_entry, flat_slot = R.slots_for(day, st)
        open_et = datetime.datetime.combine(day, sess[0])
        close_et = datetime.datetime.combine(day, sess[1])
        picks_et = open_et + datetime.timedelta(minutes=st["range_minutes"])
        cutoff_et, flat_et = R.slot_time(day, last_entry), R.slot_time(day, flat_slot)
        gate = paper.gate(cfg, a.journal)
        real = (not cfg.get("paper", True)) and gate["open"]
        tool_cfg = gate_config(cfg, a.config, td, gate)
        say("NASDAQ day.py  %s  %s  %s" % (E.to_cairo(now).strftime("%a %Y-%m-%d"), at(now),
                                          "REAL MONEY: you place the tickets yourself" if real else "PAPER"))
        say("Session %s to %s%s (Cairo is %d hours ahead of New York today); picks at %s, no new entries after "
            "%s, flat by %s. Data: TradingView, %s." % (
                at(E.et_to_utc(open_et)), at(E.et_to_utc(close_et)),
                " (EARLY CLOSE)" if sess[1] != E.REG_CLOSE else "", E.cairo_gap(now),
                at(E.et_to_utc(picks_et)), at(E.et_to_utc(cutoff_et)), at(E.et_to_utc(flat_et)),
                "saved files (replay)" if a.offline else "real-time for US stocks (Cboe One)"))
        if not cfg.get("paper", True) and not gate["open"]:
            say("Your config says paper: false, but the edge gate is SHUT: %s. Every ticket today is PAPER." % gate["why"])
        else:
            say("Edge gate: %s." % gate["why"])
        if local >= cutoff_et:
            say("It is past %s, the last time for a new entry today. Nothing to do; paper.py record journals the "
                "day after the close." % at(E.et_to_utc(cutoff_et)))
            return 0

        # 1. the pool, the movers, the earnings dates
        if a.offline:
            symbols = sorted(P.read_saved(a.offline)[0])[:a.limit]
            emap = ((E.read_json(os.path.join(a.offline, "earnings.json"), {}) or {}).get("earnings")
                    or (E.read_json(os.path.join(td, "earnings.json"), {}) or {}).get("earnings") or {})
            say("Pool: %d stocks from the saved files in %s." % (len(symbols), a.offline))
        else:
            rows = P.pool_rows(cfg, a.limit)
            symbols = [r["symbol"] for r in rows]
            emap = P.earnings_map(rows)
            P.save_earnings(os.path.join(td, "earnings.json"), emap, now)
            movers = P.premarket(rows)
            say("Pool: the %d most traded %s stocks over $%g (TradingView's screener)." % (
                len(symbols), "/".join(cfg.get("exchanges") or E.EXCHANGES), st["min_price"]))
            if movers:
                say("Moving before the open: %s." % ", ".join(
                    "%s %+.1f%%" % (m["symbol"], m["premarket_gap"]) for m in movers[:8]))
        earnings = P.earnings_today(emap, day) if cfg.get("earnings_blackout", True) else {}
        if earnings:
            say("Earnings today or before the next open (left out): %s." % ", ".join(sorted(earnings)))

        # 2. the history, before the open
        say("Reading %d sessions of 5-minute bars and %d daily bars for %d stocks..." % (
            P.SESSIONS, P.DAILY_BARS, len(symbols)))
        intraday, daily, failed = P.history(symbols, P.SESSIONS, a.offline)
        say("Read %d of %d.%s" % (len(intraday), len(symbols), (" Failed: %s." % ", ".join(
            "%s (%s)" % (s, e) for s, e in sorted(failed.items())[:5])) if failed else ""))
        started = True
        notify("NASDAQ started", "%d stocks in the pool. The picks come at %s, a GET READY 5 minutes before. %s "
               "Keep the computer awake until %s." % (len(intraday), at(E.et_to_utc(picks_et)),
                                                     "REAL MONEY tickets." if real else "Paper tickets.",
                                                     at(E.et_to_utc(close_et))))

        # 3. GET READY, 5 minutes before the picks (never less: a late start moves the tickets later)
        heads_up = max(clock.now(), E.et_to_utc(picks_et) - datetime.timedelta(minutes=LEAD_MIN))
        clock.until(heads_up)
        msg = ("At %s the stocks in play are picked and your ticket follows. Open your broker app and check your "
               "settled cash. The ticket is a BUY STOP you place right away, before the price gets there."
               % at(E.et_to_utc(picks_et)))
        say("%s  GET READY  %s" % (stamp(clock.now()), msg))
        notify("NASDAQ GET READY", msg, False)
        tickets_from = heads_up + datetime.timedelta(minutes=LEAD_MIN)

        # 4. the picks
        clock.until(max(E.et_to_utc(picks_et) + datetime.timedelta(seconds=SETTLE), tickets_from))
        now = clock.now()
        if live:
            n_today = int((E.to_et(now) - open_et).total_seconds() // 300) + 2
            say("%s  reading today's bars for %d stocks..." % (stamp(now), len(intraday)))
            refresh(intraday, sorted(intraday), max(2, n_today))
            now = clock.now()
        cands, top, skipped = P.rank(intraday, daily, day, st, earnings, now)
        say("%s  %d of %d stocks had a complete range; %d in play (RVOL >= %gx, green, top %d):" % (
            stamp(now), len(cands), len(intraday), len(top), st["min_rvol"], st["top_n"]))
        for c in top:
            lv = c["levels"]
            say("  %-6s RVOL %6.2fx  gap %+6.2f%%  buy stop %10s  stop %10s  target %10s" % (
                c["symbol"], c["rvol"], c.get("gap_pct") or 0, E.px(lv["entry"]), E.px(lv["stop"]),
                E.px(lv["target"]) if lv["target"] else "-"))
        if not top:
            say("Nothing in play today. No ticket.")
            notify("NASDAQ no trade", "Nothing in play at %s: no ticket today." % stamp(now), False)

        # 5. the tickets
        trades = a.trades or int(cfg.get("trades_per_day") or 1)
        cap = int(cfg.get("max_trades_per_day") or 0)
        if cap and trades > cap:
            say("trades_per_day %d is over max_trades_per_day %d: using %d." % (trades, cap, cap))
            trades = cap
        budget = round(float(cfg["budget"]) / trades, 2) if trades > 1 and cfg.get("budget") else None
        if budget:
            say("Up to %d tickets: each sized on %s (your budget / %d)." % (trades, E.money(budget), trades))
        done, ticketed = 0, []
        placeable = pick(top, intraday, daily, now, cfg, live, log) if top else []
        for sym, res in placeable:
            if done >= trades:
                break
            now = clock.now()
            say("%s  %s: in play, RVOL %.2fx. Building the ticket..." % (stamp(now), sym, res["candidate"]["rvol"]))
            ok, text, order = trade_steps(sym, res, now, tool_cfg, target, td, now_text(), not a.no_replay,
                                          a.offline, budget)
            if not ok:
                log.append(("blocked", sym))
                say("%s: %s. Next stock." % (sym, text))
                continue
            done += 1
            ticketed.append(sym)
            log.append(("ticket", sym))
            say(("TICKET %d of %d  " % (done, trades) if trades > 1 else "TICKET  ") + text)
            notify("NASDAQ TICKET %s" % sym, text + (" Place it in your broker app now, or skip it: your call. "
                                                     "Not financial advice." if real else
                                                     " PAPER: do not place it."), True)
            alerts_add(tool_cfg, td, day)
        if top and not done:
            say("No ticket today: every stock in play was skipped or blocked. Nothing was placed.")
            notify("NASDAQ no trade", "No ticket today: every stock in play was skipped or blocked.", False)

        # 6. the alerts, every minute until flat_by
        if done:
            if a.offline and not a.alerts_offline:
                say("(replay: the alerts are not checked without --alerts-offline)")
            else:
                say("%s  watching the alerts every minute until %s." % (stamp(clock.now()),
                                                                        at(E.et_to_utc(flat_et))))
                end = E.et_to_utc(flat_et) + datetime.timedelta(minutes=1)
                while clock.now() < end:
                    alerts_check(clock.now(), tool_cfg, a.alerts_offline)
                    clock.sleep(60)
                say("%s  the trading part is over. Record your fills: nasdaq-broker ticket.py fill." %
                    stamp(clock.now()))

        # 7. after the close: the paper journal
        if not a.no_paper and top:
            clock.until(E.et_to_utc(close_et) + datetime.timedelta(minutes=RECORD_AFTER))
            try:
                _, paper_line = record_paper(intraday, daily, day, st, earnings, ticketed, a.journal, a.offline,
                                             top, clock.now())
                say(paper_line)
                gate = paper.gate(cfg, a.journal)
            except (E.USDataError, P.PoolError, OSError) as e:
                say("note: the paper journal was not written (%s). Run paper.py record after the close." % e)
        return 0
    except KeyboardInterrupt:
        stopped = True
        say("Stopped. Nothing was placed.")
        return 1
    except (E.USDataError, P.PoolError, R.RuleError) as e:
        say("day.py: %s" % e)
        notify("NASDAQ TOOL STOPPED", "day.py stopped: %s. No more alerts today." % e, True)
        return 1
    except Exception as e:   # anything unexpected: say so on the phone instead of going silent
        import traceback
        traceback.print_exc()
        say("day.py stopped: %s: %s" % (type(e).__name__, e))
        notify("NASDAQ TOOL STOPPED", "day.py crashed (%s: %s). No more alerts today." % (type(e).__name__, e),
               True)
        return 1
    finally:
        if started and not stopped:
            msg = summary(log, clock, gate, real, paper_line)
            say("SUMMARY  " + msg)
            notify("NASDAQ day summary", msg, False)
        if awake is not None:
            awake.terminate()


if __name__ == "__main__":
    sys.exit(main())
