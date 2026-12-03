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
other stocks. One trade a day by default (--trades N).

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
DOWN_MINUTES = 10   # how long without a connection before the day's watch gives up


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


def watch(symbols, fetch, clock, sleep, notify, cfg, every=30):
    """Watch every symbol until one triggers with a GET READY 5+ minutes before it.
    -> (symbol, result) or (None, reason)"""
    opts = {"cfg": entry.read_config(None) if not cfg else _entry_cfg(cfg), "near_pct": entry.NEAR_PCT}
    warned, dead, said = {}, set(), set()
    down_since = None
    while True:
        now = clock()
        local = E.to_cairo(now)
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
        try:
            charts, errs = fetch(live, day)
        except E.EGXDataError as e:
            # no connection (Wi-Fi not back after the Mac woke, a dropped network): say it, wait for the
            # next check and try again; give up only after DOWN_MINUTES without any connection
            if down_since is None:
                down_since = now
                say("%s Cairo  no connection: %s. Trying again every %d seconds." % (
                    local.strftime("%H:%M"), e, every))
            elif (now - down_since).total_seconds() >= DOWN_MINUTES * 60:
                msg = "no connection to the market data for %d minutes (%s). Watching stopped." % (DOWN_MINUTES, e)
                notify("EGX NO CONNECTION", msg, True)
                return None, msg
            sleep(every)
            continue
        if down_since is not None:
            say("%s Cairo  connection is back." % local.strftime("%H:%M"))
            down_since = None
        late_by = max([ch.get("delay") or 0 for ch in charts.values() if ch] or [0])
        if late_by >= 300 and "delayed" not in said:
            # a delayed feed makes every trigger at least that old when it shows: all of them come out LATE
            said.add("delayed")
            msg = ("The prices are %d minutes late, so every trigger arrives too late to act on and is skipped. "
                   "%s Fix: on the Mac run  python3 trader-egx/egx_data.py login  (or check  egx_data.py status)."
                   % (late_by // 60, " ".join(E.login_lines(late_by))))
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


def trade_steps(sym, res, now, cfg_path, target, now_text=None, replay=True, offline=None):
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
                   "--write", os.path.join(td, "orders.json")] + nowarg, "size")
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


def alert_loop(clock, sleep, cfg_path, until_local, offline=None, now_text=None):
    """trader-alerts every minute until until_local (Cairo)."""
    run([tool("trader-alerts", "alerts"), "add", "--from-plan", "--plan", os.path.join("trader", "plan.json"),
         "--config", cfg_path], "trade alerts set")
    while True:
        now = clock()
        if E.to_cairo(now) >= until_local:
            say("%s Cairo  the session is over for this trade. Record your fills: ticket.py fill." %
                E.to_cairo(now).strftime("%H:%M"))
            return
        args = [tool("trader-alerts", "alerts"), "check", "--config", cfg_path, "--now",
                E.to_cairo(now).strftime("%Y-%m-%d %H:%M")]
        if offline:
            args += ["--offline", offline]
        p = subprocess.run([PY] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        for line in (p.stdout or "").splitlines():
            if line.startswith(("ALERT", "note:", "error:")):
                say("%s Cairo  %s" % (E.to_cairo(now).strftime("%H:%M"), line))
        sleep(60)


# ---------------------------------------------------------------- main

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
    ap.add_argument("--max", type=int, default=3, help="how many stocks to watch when it picks (default 3)")
    ap.add_argument("--trades", type=int, default=1, help="trades to set up today (default 1)")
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
    if not (a.offline or a.now or a.no_paper) and cfg.get("paper_signals", True):
        paper = _load("trader-egx", "paper")
        E.auth_token()   # sign in once, before the two threads share the connection settings
        paper_th = paper.start_thread(cfg, notify)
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
        syms, why = pick_symbols(a.symbols, cfg, daily, a.max)
        if not syms:
            say("Nothing to watch (%s). Name stocks: day.py COMI ETEL" % why)
            return 1
        say("Watching %s (%s)." % (", ".join(syms), why))
        fetch = offline_fetch(a.offline) if a.offline else live_fetch
        done = 0
        while done < a.trades:
            sym, res = watch(syms, fetch, clock, sleep, notify, cfg)
            if not sym:
                say("No trade today: %s. Nothing was placed." % res)
                notify("EGX no trade", "No trade today: %s." % res, False)
                return 0
            now = clock()
            t = res["trigger"]
            price, problem = (None, None) if (a.offline and not a.quotes_offline) else \
                live_price(sym, a.quotes_offline)
            failed = breakout_check(res, price)
            if failed:
                msg = "FAILED BREAKOUT %s: %s" % (sym, failed)
                say("%s Cairo  %s Still watching the others." % (E.to_cairo(now).strftime("%H:%M"), msg))
                notify("EGX FAILED BREAKOUT %s" % sym, failed, False)
                syms = [s for s in syms if s != sym]
                if not syms:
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
            ok, summary = trade_steps(sym, res, now, a.config, a.target,
                                      E.to_cairo(now).strftime("%Y-%m-%d %H:%M") if a.now else None,
                                      replay=not a.no_replay, offline=None)
            if not ok:
                say("%s: %s. Still watching the others." % (sym, summary))
                notify("EGX NO TRADE %s" % sym, summary, False)
                syms = [s for s in syms if s != sym]
                if not syms:
                    return 0
                continue
            done += 1
            say("TICKET  %s" % summary)
            notify("EGX TICKET %s" % sym, summary + (" PAPER: do not enter it." if cfg.get("paper", True)
                                                     else " Enter it in Telda now."), True)
            day = E.to_cairo(now).date()
            flat = entry.parse_hhmm(cfg.get("flat_by") or "14:20", "flat_by")
            until = datetime.datetime.combine(day, flat) + datetime.timedelta(minutes=1)
            alert_loop(clock, sleep, a.config, until, a.alerts_offline,
                       E.to_cairo(now).strftime("%Y-%m-%d %H:%M") if a.now else None)
        return 0
    except KeyboardInterrupt:
        stopped = True
        say("Stopped. Nothing was placed.")
        return 1
    except E.EGXDataError as e:
        say("day.py: %s" % e)
        return 1
    finally:
        if paper_th is not None and not stopped and paper_th.is_alive():
            say("Trading part done. The paper signals (11:00 and 14:20) keep running until 14:21.")
            try:
                paper_th.join()
            except KeyboardInterrupt:
                say("Stopped.")
        if awake is not None:
            awake.terminate()


if __name__ == "__main__":
    sys.exit(main())
