#!/usr/bin/env python3
"""One command for the whole trading day on EGX: day.py.

    python3 trader-egx/day.py                  # picks today's stocks from the morning scan (your T+0 list)
    python3 trader-egx/day.py COMI ETEL        # or watch the stocks you name
    python3 trader-egx/day.py --max 5          # watch up to 5 stocks (default 3)

Run it from the day-trader-skill folder, any time before 14:00 Cairo, and
leave the window open. It:

  1. keeps the Mac awake (macOS caffeinate) until it ends;
  2. picks the stocks to watch: the ones you name, else today's daily-scan
     setups that are on your same_day_list (T+0), most traded first, else the
     most traded T+0 stocks;
  3. watches them all, bar by bar, for an opening-range breakout and pushes
     GET READY, then TRIGGERED, to the Mac and your phone. A trigger with no
     GET READY 5+ minutes before it is LATE and skipped;
  4. on a good trigger, first checks the live price: if it is already back at or
     under the breakout level, the breakout failed and you get FAILED BREAKOUT
     (don't buy) instead of a ticket. Otherwise: plans the stop and target (trader-exit), replays it
     (trader-timemachine), sizes it (trader-budget) and checks it
     (trader-risk), then pushes the finished ticket to your phone;
  4b. alongside, runs the paper signals (paper.py): STRONG DAY at 11:00 and OVERNIGHT at 14:20,
     no money, results to your phone (--no-paper skips them);
  5. starts the trade alerts (GET READY levels, stop, target, 14:15 warning,
     14:20 flat-by) and checks them every minute until 14:21, or the close.

It NEVER places an order: you enter the ticket in Telda yourself (or log it
as paper). A BLOCK from the risk check means no trade: it keeps watching the
other stocks. One trade a day by default: set "trades_per_day" in your config
(or --trades N) for more. Each trade is then sized on budget / N, and the
alerts of the trades already set up keep ringing while it watches for the next.

Ctrl + C stops it at any point. Not financial advice.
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
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import egx_data as E  # noqa: E402

PY = sys.executable or "python3"
LEAD_MIN = 5
DOWN_MINUTES = 10   # how long (awake) without a connection before the day's watch gives up
SLEEP_GAP = 180     # a gap this long between two checks means the Mac was asleep


def _load(folder, name):
    spec = importlib.util.spec_from_file_location("day_" + name, os.path.join(ROOT, folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


entry = _load("trader-entry", "entry")


def tool(folder, name):
    return os.path.join(ROOT, folder, name + ".py")


def say(msg):
    print(msg, flush=True)


# ---------------------------------------------------------------- choosing the stocks

def pick_symbols(names, cfg, daily=None, max_n=3):
    """The stocks to watch: your names; else today's daily-scan hits on the T+0 list; else the
    most traded T+0 stocks. daily = {SYM: [(date, close, volume)]} or None. -> (symbols, why)"""
    t0 = [str(s).upper() for s in (cfg.get("same_day_list") or [])]
    if names:
        syms = [E.norm_symbol(n) for n in names]
        off = [s for s in syms if t0 and s not in t0]
        return syms[:max(max_n, len(syms))], ("your choice" + (" (not on your T+0 list: %s)" % ", ".join(off)
                                                               if off else ""))
    if not daily:
        return [], "no daily data"
    scan = _load("trader-scanner", "scan")
    pool = [s for s in daily if not t0 or s in t0]
    hits = []
    liq = []
    for s in pool:
        bars = daily[s]
        if len(bars) < scan.MIN_DAILY_BARS:
            continue
        closes = [c for _, c, _ in bars]
        vols = [v for _, _, v in bars[-10:]]
        value = closes[-1] * (sum(vols) / float(len(vols)) if vols else 0)
        if closes[-1] < 1.0 or value <= 0:
            continue
        liq.append((value, s))
        tags, _ = scan.find_setups(closes)
        if tags and any(t in ("breakout_20d", "bull_flag", "reclaim_ma20") for t in tags):
            hits.append((value, s, tags))
    hits.sort(reverse=True)
    if hits:
        return [s for _, s, _ in hits[:max_n]], "today's setups: " + ", ".join(
            "%s (%s)" % (s, ", ".join(t)) for _, s, t in hits[:max_n])
    liq.sort(reverse=True)
    return [s for _, s in liq[:max_n]], "no daily setups today: the most traded T+0 stocks"


def daily_bars(symbols, now_utc):
    """Complete daily bars for the T+0 list (TradingView, in batches)."""
    scan = _load("trader-scanner", "scan")
    data, failed = scan.fetch_many(list(symbols), "1d", 90)
    if failed:   # one more try for the ones that failed (a slow moment, a timed-out batch)
        again, failed = scan.fetch_many(sorted(failed), "1d", 90)
        data.update(again)
    out = {s: scan.daily_bars(ser, now_utc) for s, ser in data.items()}
    return out, failed


# ---------------------------------------------------------------- watching

def live_fetch(symbols, day_today):
    """{SYM: parsed chart} for today, one connection; failures reported."""
    n = E.bars_for_days("5m", 1)
    r = E.chart(symbols, "5m", n)
    out = {}
    for s, ser in r["ok"].items():
        out[s] = entry.parse_chart(json.dumps(E.to_chart_json(ser)), s)
    return out, r["errors"]


def offline_fetch(folder):
    def fetch(symbols, day_today):
        out, errs = {}, {}
        for s in symbols:
            try:
                out[s] = entry.get_chart(s, "5m", offline=folder)
            except entry.EntryError as e:
                errs[s] = str(e)
        return out, errs
    return fetch


def watch(symbols, fetch, clock, sleep, notify, cfg, every=30, on_tick=None, state=None):
    """Watch every symbol until one triggers with a GET READY 5+ minutes before it.
    -> (symbol, result) or (None, reason)"""
    opts = {"cfg": entry.read_config(None) if not cfg else _entry_cfg(cfg), "near_pct": entry.NEAR_PCT}
    state = {} if state is None else state   # kept across calls: a GET READY already sent still counts
    warned, dead, said = state.setdefault("warned", {}), state.setdefault("dead", set()), state.setdefault("said", set())
    down_secs, last_fail = None, None
    while True:
        now = clock()
        local = E.to_cairo(now)
        prev = state.get("prev")
        state["prev"] = now
        if prev is not None and (now - prev).total_seconds() > SLEEP_GAP:
            # the Mac was asleep (lid closed, no power): nothing could be checked, and the Wi-Fi may
            # take a while to come back. Say it, and push it once the connection is back.
            gap = (E.to_cairo(prev).strftime("%H:%M"), local.strftime("%H:%M"))
            state.setdefault("slept", []).append(gap)
            say("%s Cairo  the Mac was asleep from %s to %s: nothing was checked then." % (local.strftime("%H:%M"),
                                                                                       gap[0], gap[1]))
            last_fail = None   # time asleep is not time without a connection
        day = local.date()
        sess = E.session(day)
        if not sess:
            return None, "EGX is closed today (%s)" % E.trading_day(day)[1]
        cutoff = datetime.datetime.combine(day, entry.parse_hhmm(opts["cfg"]["no_entries_after"], "cutoff"))
        if local >= cutoff:
            return None, "no good trigger by %s, the last time for a new entry" % cutoff.strftime("%H:%M")
        live = [s for s in symbols if s not in dead]
        if not live:
            return None, "every stock was skipped today"
        open_dt = datetime.datetime.combine(day, sess[0])
        if local < open_dt + datetime.timedelta(minutes=15):
            if "wait" not in said:
                said.add("wait")
                say("%s Cairo  watching %s; the opening range is set at 10:15 (GET READY can come then), the "
                    "first trigger at 10:20 or later." % (local.strftime("%H:%M"), ", ".join(live)))
            sleep(max(1, min(60, (E.cairo_to_utc(open_dt + datetime.timedelta(minutes=15)) - now).total_seconds())))
            continue
        if on_tick:
            on_tick(now)
        try:
            charts, errs = fetch(live, day)
        except E.EGXDataError as e:
            # no connection (Wi-Fi not back after the Mac woke, a dropped network): say it, wait for the
            # next check and try again; give up only after DOWN_MINUTES without any connection
            if down_secs is None:
                down_secs = 0.0
                say("%s Cairo  no connection: %s. Trying again every %d seconds." % (
                    local.strftime("%H:%M"), e, every))
            elif last_fail is not None:
                down_secs += min((now - last_fail).total_seconds(), 2 * every)   # awake time only
            last_fail = now
            if down_secs >= DOWN_MINUTES * 60:
                msg = "no connection to the market data for %d minutes (%s). Watching stopped." % (DOWN_MINUTES, e)
                notify("EGX NO CONNECTION", msg, True)
                return None, msg
            sleep(every)
            continue
        if down_secs is not None:
            say("%s Cairo  connection is back." % local.strftime("%H:%M"))
            down_secs, last_fail = None, None
        if state.get("slept") and not state.get("slept_told"):
            state["slept_told"] = True
            notify("EGX MAC WAS ASLEEP", "The Mac slept from %s Cairo: no prices were checked and no alerts could "
                   "come then. Keep it plugged in with the lid open from 09:45 to 14:30." % ", ".join(
                       "%s to %s" % g for g in state["slept"]), True)
        late_by = max([ch.get("delay") or 0 for ch in charts.values() if ch] or [0])
        if late_by >= 300 and "delayed" not in said:
            # a delayed feed makes every trigger at least that old when it shows: all of them come out LATE
            said.add("delayed")
            msg = ("The prices are %d minutes late, so every trigger arrives too late to act on and is skipped. "
                   "%s %s" % (late_by // 60, " ".join(E.login_lines(late_by)), late_fix()))
            say("%s Cairo  DATA LATE: %s" % (local.strftime("%H:%M"), msg))
            notify("EGX DATA %d MIN LATE" % (late_by // 60), msg, True)
        for s, e in errs.items():
            if ("err", s) not in said:
                said.add(("err", s))
                say("%s: could not read bars: %s" % (s, e))
        for s in live:
            ch = charts.get(s)
            if not ch:
                continue
            res = entry.evaluate(ch, now, **opts)
            if res["status"] == "get-ready" and s not in warned:
                warned[s] = now
                g = res["get_ready"]
                msg = "%s within %.2f%% of %s: open Telda and get the ticket ready." % (s, g["gap_pct"], g["level"])
                state.setdefault("log", []).append(("ready", s))
                say("%s Cairo  GET READY  %s" % (local.strftime("%H:%M"), msg))
                notify("EGX GET READY %s" % s, msg, False)
            elif res["status"] == "triggered":
                lead = (now - warned[s]).total_seconds() / 60.0 if s in warned else None
                if lead is None or lead < LEAD_MIN or res.get("minutes_since", 0) > 5:
                    dead.add(s)
                    msg = "%s triggered at %s (%s) without a %d-minute warning: LATE, skipped." % (
                        s, res["trigger"]["time"], res["trigger"]["price"], LEAD_MIN)
                    if late_by >= 300:
                        msg += " Cause: the data is %d minutes late (see EGX DATA LATE)." % (late_by // 60)
                    say("%s Cairo  %s" % (local.strftime("%H:%M"), msg))
                    state.setdefault("log", []).append(("late", s))
                    notify("EGX LATE %s" % s, msg, False)
                    continue
                return s, res
            elif res["status"] in ("expired", "no-data") and res.get("phase") in ("after-cutoff", "after-close",
                                                                                  "closed"):
                dead.add(s)
        sleep(every)


def _entry_cfg(cfg):
    c = dict(entry.DEFAULTS)
    for k in entry.DEFAULTS:
        if cfg.get(k):
            c[k] = cfg[k]
    return c


# ---------------------------------------------------------------- the live-price check

def live_price(sym, quotes_dir=None):
    """The latest price: TradingView's quote (real-time with your login), or a saved quote file
    (tradingview-<SYM>.json) for replays. -> (price or None, problem or None)"""
    try:
        if quotes_dir:
            path = os.path.join(quotes_dir, "tradingview-%s.json" % sym)
            if not os.path.exists(path):
                return None, "no saved quote for %s" % sym
            with open(path, encoding="utf-8") as fh:
                f = json.load(fh)
        else:
            r = E.quote([sym])
            if sym not in r["ok"]:
                return None, r["errors"].get(sym, "no quote")
            f = r["ok"][sym]
        lp = f.get("lp")
        return (float(lp), None) if lp is not None else (None, "no last price")
    except (E.EGXDataError, OSError, ValueError) as e:
        return None, str(e)


def breakout_check(res, price):
    """None when the breakout still holds, else the reason it failed. A breakout has failed when the
    price is already back at or under the level it broke (the opening-range high)."""
    level = res.get("level")
    if price is None or level is None:
        return None
    if price <= level:
        return ("the price is already back to %s, at or under the breakout level %s (it triggered at %s): "
                "the breakout failed. Don't buy." % (price, level, res["trigger"]["price"]))
    return None


# ---------------------------------------------------------------- the trade steps

def run(args, label):
    """Run one tool, print its output, return (exit code, output)."""
    p = subprocess.run([PY] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    out = p.stdout or ""
    say("---- %s" % label)
    say(out.rstrip())
    return p.returncode, out


def trade_steps(sym, res, now, cfg_path, target, now_text=None, replay=True, offline=None, budget=None):
    """Plan, replay, size and check the trade. -> (passed, ticket summary)"""
    td = "trader"
    entry_path = os.path.join(td, "entry.json")
    entry.write_json(entry_path, entry.entry_doc(res, now))
    nowarg = ["--now", now_text] if now_text else []
    code, _ = run([tool("trader-exit", "exit"), "plan", "--from", entry_path, "--target", target, "--config", cfg_path,
                   "--write", os.path.join(td, "plan.json")] + nowarg, "stop and target")
    if code:
        return False, "the exit plan was refused (see above)"
    with open(os.path.join(td, "plan.json"), encoding="utf-8") as fh:
        plan = json.load(fh)
    verdict = ""
    if replay:
        code, out = run([tool("trader-timemachine", "timemachine"), "run", "--plan", os.path.join(td, "plan.json"),
                         "--until", plan.get("flat_by") or "14:20"] + nowarg + (["--offline", offline] if offline else []),
                        "the odds (Time Machine)")
        for line in out.splitlines():
            if line.startswith(("Close to", "Leans", "Strongly", "No replay")):
                verdict = line
    code, _ = run([tool("trader-budget", "size"), "--plan", os.path.join(td, "plan.json"), "--config", cfg_path,
                   "--write", os.path.join(td, "orders.json")] + nowarg +
                  (["--budget", str(budget)] if budget else []), "size")
    if code:
        return False, "no order: the size was refused (see above)"
    code, out = run([tool("trader-risk", "check"), "--orders", os.path.join(td, "orders.json"), "--config", cfg_path]
                    + nowarg, "risk check")
    if code:
        reasons = [ln.strip() for ln in out.splitlines() if ln.strip().startswith(("BLOCK", "-", "loss", "window",
                                                                                   "same-day", "daily", "trades"))]
        return False, "BLOCKED by your limits: " + " ".join(reasons[:3])
    run([tool("trader-broker", "ticket"), "show", "--orders", os.path.join(td, "orders.json"), "--config", cfg_path]
        + nowarg, "your ticket")
    with open(os.path.join(td, "orders.json"), encoding="utf-8") as fh:
        o = json.load(fh)["orders"][0]
    summary = "BUY %s %s %s, stop %s, target %s, sell by %s.%s" % (
        o["qty"], sym, "at market" if o["type"] == "market" else "limit " + o.get("limit_price", ""),
        o["stop_loss_stop_price"], o["take_profit_limit_price"], plan.get("flat_by") or "14:20",
        (" " + verdict) if verdict else "")
    return True, summary


def alerts_add(cfg_path):
    """The alerts for the plan just made (trader/plan.json): they add up, one set per trade."""
    run([tool("trader-alerts", "alerts"), "add", "--from-plan", "--plan", os.path.join("trader", "plan.json"),
         "--config", cfg_path], "trade alerts set")


def alerts_check(now, cfg_path, offline=None):
    """One trader-alerts check: rings what hit."""
    args = [tool("trader-alerts", "alerts"), "check", "--config", cfg_path, "--now",
            E.to_cairo(now).strftime("%Y-%m-%d %H:%M")]
    if offline:
        args += ["--offline", offline]
    p = subprocess.run([PY] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    for line in (p.stdout or "").splitlines():
        if line.startswith(("ALERT", "note:", "error:")):
            say("%s Cairo  %s" % (E.to_cairo(now).strftime("%H:%M"), line))


def alert_loop(clock, sleep, cfg_path, until_local, offline=None, now_text=None, add=True):
    """trader-alerts every minute until until_local (Cairo)."""
    if add:
        alerts_add(cfg_path)
    while True:
        now = clock()
        if E.to_cairo(now) >= until_local:
            say("%s Cairo  the session is over for today's trades. Record your fills: ticket.py fill." %
                E.to_cairo(now).strftime("%H:%M"))
            return
        alerts_check(now, cfg_path, offline)
        sleep(60)


# ---------------------------------------------------------------- main

REAL_WARNING = ("Note: this opening-range breakout lost about -0.24R a trade in the backtest, about -0.42R after "
                "a 0.2% spread (100 EGX stocks, June to December 2026). Real money is your call.")


def day_summary(state, done, cfg, journal=os.path.join("trader", "paper_journal.json")):
    """One line for the end of the day: what was seen, what was skipped, whether the Mac slept, the paper score."""
    log = state.get("log") or []

    def names(kind):
        xs = [s for k, s in log if k == kind]
        return ("%d (%s)" % (len(xs), ", ".join(xs))) if xs else "0"
    parts = ["Tickets %s" % names("ticket"), "GET READY %s" % names("ready"), "LATE %s" % names("late"),
             "FAILED BREAKOUT %s" % names("failed")]
    slept = state.get("slept")
    parts.append(("Mac asleep %s" % ", ".join("%s to %s" % g for g in slept)) if slept else "Mac awake all day")
    try:
        with open(journal, encoding="utf-8") as fh:
            j = json.load(fh)
        score = []
        for k, name in (("nextday", "NEXT DAY"), ("overnight", "OVERNIGHT"), ("strong", "STRONG DAY")):
            rs = [t["pct"] - (0 if "cost" in t else 0.2) for t in j.get("trades", [])
                  if t["strategy"] == k and t.get("pct") is not None]
            if rs:
                days = len({t["date"] for t in j["trades"] if t["strategy"] == k and t.get("pct") is not None})
                score.append("%s %+.2f%% (%d days)" % (name, sum(rs) / len(rs), days))
        if score:
            parts.append("Paper so far: " + ", ".join(score))
    except (OSError, ValueError, KeyError):
        pass
    return ". ".join(parts) + ". " + ("REAL MONEY mode." if not cfg.get("paper", True) else "Paper mode.")


def sign_in(clock, sleep, every=30):
    """Sign in to TradingView once, when the internet works: at the start of the day the Mac has often just
    woken and has no Wi-Fi yet, and a sign-in that fails then leaves the whole day on delayed prices.
    Waiting only opens a connection (no cookie, no sign-in). Never signs in when EGX is closed for the day.
    -> False when the session ended before the internet came back."""
    if not E.load_cred():
        return True   # no saved login: the delayed feed, and the usual retries, as before
    waiting = False
    while True:
        local = E.to_cairo(clock())
        sess = E.session(local.date())
        if not sess or local >= datetime.datetime.combine(local.date(), sess[1]):
            E.skip_login("not signed in, because EGX is closed for the day")
            return not waiting
        problem = E.web_reachable()
        if not problem:
            if waiting:
                say("%s Cairo  the internet is back: signing in to TradingView." % local.strftime("%H:%M"))
            E.auth_token()
            return True
        if not waiting:
            waiting = True
            say("%s Cairo  no internet yet (%s). Waiting for it before signing in to TradingView, checking every "
                "%d seconds." % (local.strftime("%H:%M"), problem, every))
        sleep(every)


def late_fix():
    """What to do about delayed prices. A sign-in that failed on the network is not a bad login."""
    if "could not reach" in (E._AUTH["note"] or ""):
        return ("The sign-in failed because of the internet, not your login: no need to log in again. The tool "
                "signs in again the next time it starts.")
    return "Fix: on the Mac run  python3 trader-egx/egx_data.py login  (or check  egx_data.py status)."


def keep_awake():
    if sys.platform == "darwin":
        try:
            return subprocess.Popen(["caffeinate", "-dimsw", str(os.getpid())])
        except OSError:
            return None
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="The whole EGX trading day in one command (never places orders).")
    ap.add_argument("symbols", nargs="*", help="stocks to watch (default: today's setups on your T+0 list)")
    ap.add_argument("--max", type=int, help="how many stocks to watch when it picks (default: watch_max in your "
                    "config, else 3, or trades + 2 when that is more)")
    ap.add_argument("--trades", type=int, help="trades to set up today (default: trades_per_day in your config, "
                    "else 1)")
    ap.add_argument("--target", default="1R", help="the target: 1R (default), 2R, price:X")
    ap.add_argument("--config", default=os.path.join("trader", "config.json"))
    ap.add_argument("--no-replay", action="store_true", help="skip the Time Machine")
    ap.add_argument("--offline", metavar="DIR", help="replay a saved day (tests): 5-minute chart files")
    ap.add_argument("--alerts-offline", metavar="DIR", help="saved quotes for the alerts (tests)")
    ap.add_argument("--now", help="start the clock here (Cairo), for a replay")
    ap.add_argument("--quotes-offline", metavar="DIR", help="saved quotes for the live-price check (tests)")
    ap.add_argument("--no-paper", action="store_true", help="skip today's paper signals (paper.py)")
    a = ap.parse_args(argv)

    cfg = {}
    if os.path.exists(a.config):
        with open(a.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
    elif not a.offline:
        say("No %s: run this from the day-trader-skill folder (cd ~/Downloads/day-trader-skill-main)." % a.config)
        return 1
    if a.now:
        clock_obj = entry.SimClock(entry.parse_now(a.now))
        clock, sleep = clock_obj.now, clock_obj.sleep
    else:
        clock, sleep = E.utc_now, time.sleep

    def notify(title, body, urgent):
        if a.offline:
            return
        _, errs = E.notify(title, body, cfg, urgent=urgent)
        for e in errs:
            say("note: " + e)

    awake = None if a.offline else keep_awake()
    paper_th, stopped = None, False
    watch_state, started, done = {}, [], 0
    real = not cfg.get("paper", True)
    if not (a.offline or a.now):
        try:
            online = sign_in(clock, sleep)   # once, before the two threads share the connection settings
        except KeyboardInterrupt:
            say("Stopped. Nothing was placed.")
            online = None
        if not online:
            if online is False:
                msg = "There was no internet until EGX closed: nothing was watched today."
                say(msg)
                notify("EGX NO CONNECTION", msg, True)
            if awake is not None:
                awake.terminate()
            return 1
    if not (a.offline or a.now or a.no_paper) and cfg.get("paper_signals", True):
        try:
            paper = _load("trader-egx", "paper")
            paper_th = paper.start_thread(cfg, notify)
        except Exception as e:   # the paper test must never stop the trading day
            say("note: paper signals are off today (%s: %s). Download trader-egx/paper.py again." % (
                type(e).__name__, e))
            notify("EGX paper test off", "paper.py could not start (%s). The trading alerts still run. "
                   "Download trader-egx/paper.py again." % type(e).__name__, False)
    try:
        now = clock()
        say("EGX day.py  %s Cairo  %s  %s" % (E.to_cairo(now).strftime("%a %Y-%m-%d %H:%M"),
                                             "PAPER" if cfg.get("paper", True) else "REAL MONEY: you enter tickets in Telda",
                                             "" if a.offline else E.late_sentence()))
        daily = None
        if not a.symbols and not a.offline:
            say("Reading daily bars for your %d T+0 stocks..." % len(cfg.get("same_day_list") or []))
            daily, failed = {}, {}
            for attempt in range(DOWN_MINUTES * 2):
                try:
                    daily, failed = daily_bars(cfg.get("same_day_list") or [], now)
                except E.EGXDataError as e:
                    failed = {"(all)": str(e)}
                if daily:
                    break
                if attempt == 0:
                    say("No market data yet (%s). Trying again every 30 seconds." % next(iter(failed.values()), "?"))
                sleep(30)
                now = clock()
            for s, e in sorted(failed.items())[:5]:
                say("  %s: %s" % (s, e))
        n_watch = a.max or int(cfg.get("watch_max") or max(3, int(cfg.get("trades_per_day") or 1) + 2))
        syms, why = pick_symbols(a.symbols, cfg, daily, n_watch)
        if not syms:
            say("Nothing to watch (%s). Name stocks: day.py COMI ETEL" % why)
            return 1
        say("Watching %s (%s)." % (", ".join(syms), why))
        started.append(", ".join(syms))
        notify("EGX started", "Watching %s. %s. %s Keep the Mac plugged in with the lid open until 14:30." % (
            ", ".join(syms), "REAL MONEY tickets" if real else "Paper tickets",
            "" if a.offline else E.late_sentence().split(":")[0] + "."), False)
        fetch = offline_fetch(a.offline) if a.offline else live_fetch
        trades = a.trades if a.trades else int(cfg.get("trades_per_day") or 1)
        cap = int(cfg.get("max_trades_per_day") or 0)
        if cap and trades > cap:
            say("trades_per_day %d is over your max_trades_per_day %d: using %d." % (trades, cap, cap))
            trades = cap
        budget = None
        if trades > 1 and cfg.get("budget"):
            # every trade gets an equal slice, so all of them can be open at the same time
            budget = round(float(cfg["budget"]) / trades, 2)
            say("Up to %d trades today: each one is sized on EGP %s (your budget / %d)." % (trades, budget, trades))
        day = E.to_cairo(clock()).date()
        flat = entry.parse_hhmm(cfg.get("flat_by") or "14:20", "flat_by")
        until = datetime.datetime.combine(day, flat) + datetime.timedelta(minutes=1)
        now_text = (lambda: E.to_cairo(clock()).strftime("%Y-%m-%d %H:%M")) if a.now else (lambda: None)
        last_check = [None]

        def tick(now):
            # while watching for the next trade, keep ringing the alerts of the ones already set up
            if done and (last_check[0] is None or (now - last_check[0]).total_seconds() >= 60):
                last_check[0] = now
                alerts_check(now, a.config, a.alerts_offline)

        while done < trades and syms:
            sym, res = watch(syms, fetch, clock, sleep, notify, cfg, on_tick=tick, state=watch_state)
            if not sym:
                if not done:
                    say("No trade today: %s. Nothing was placed." % res)
                    notify("EGX no trade", "No trade today: %s." % res, False)
                    return 0
                say("No more trades today: %s." % res)
                break
            syms = [s for s in syms if s != sym]
            now = clock()
            t = res["trigger"]
            price, problem = (None, None) if (a.offline and not a.quotes_offline) else \
                live_price(sym, a.quotes_offline)
            failed = breakout_check(res, price)
            if failed:
                msg = "FAILED BREAKOUT %s: %s" % (sym, failed)
                say("%s Cairo  %s Still watching the others." % (E.to_cairo(now).strftime("%H:%M"), msg))
                notify("EGX FAILED BREAKOUT %s" % sym, failed, False)
                watch_state.setdefault("log", []).append(("failed", sym))
                if not syms and not done:
                    say("No trade today: every stock was skipped. Nothing was placed.")
                    notify("EGX no trade", "No trade today: every stock was skipped.", False)
                    return 0
                continue
            if problem:
                say("%s Cairo  note: could not check %s's live price (%s): check it in Telda before buying." % (
                    E.to_cairo(now).strftime("%H:%M"), sym, problem))
            msg = "%s TRIGGERED at %s, EGP %s%s. Building your ticket..." % (
                sym, t["time"], t["price"], (", live %s" % price) if price is not None else "")
            say("%s Cairo  %s" % (E.to_cairo(now).strftime("%H:%M"), msg))
            notify("EGX TRIGGERED %s" % sym, msg, True)
            ok, summary = trade_steps(sym, res, now, a.config, a.target, now_text(),
                                      replay=not a.no_replay, offline=None, budget=budget)
            if not ok:
                say("%s: %s. Still watching the others." % (sym, summary))
                notify("EGX NO TRADE %s" % sym, summary, False)
                if not syms and not done:
                    return 0
                continue
            done += 1
            say(("TICKET %d of up to %d  %s" % (done, trades, summary)) if trades > 1 else ("TICKET  " + summary))
            watch_state.setdefault("log", []).append(("ticket", sym))
            notify("EGX TICKET %s" % sym, summary + (" Enter it in Telda now. " + REAL_WARNING if real
                                                     else " PAPER: do not enter it."), True)
            alerts_add(a.config)
            if done < trades and syms:
                say("%s Cairo  still watching %s for trade %d (the alerts keep running)." % (
                    E.to_cairo(clock()).strftime("%H:%M"), ", ".join(syms), done + 1))
        if done:
            alert_loop(clock, sleep, a.config, until, a.alerts_offline, add=False)
        return 0
    except KeyboardInterrupt:
        stopped = True
        say("Stopped. Nothing was placed.")
        return 1
    except E.EGXDataError as e:
        say("day.py: %s" % e)
        notify("EGX TOOL STOPPED", "day.py stopped: %s. No more alerts today: open Terminal and check "
               "trader/day.log." % e, True)
        return 1
    except Exception as e:   # anything unexpected: say so on the phone instead of going silent
        import traceback
        traceback.print_exc()
        say("day.py stopped: %s: %s" % (type(e).__name__, e))
        notify("EGX TOOL STOPPED", "day.py crashed (%s: %s). No more alerts today: send the end of "
               "trader/day.log to Claude." % (type(e).__name__, e), True)
        return 1
    finally:
        if paper_th is not None and not stopped and paper_th.is_alive():
            say("Trading part done. The paper signals (11:00 and 14:20) keep running until 14:21.")
            try:
                paper_th.join()
            except KeyboardInterrupt:
                say("Stopped.")
        if started and not stopped:
            msg = day_summary(watch_state, done, cfg)
            say("SUMMARY  " + msg)
            notify("EGX day summary", msg, False)
        if awake is not None:
            awake.terminate()


if __name__ == "__main__":
    sys.exit(main())
