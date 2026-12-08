#!/usr/bin/env python3
"""Paper signals: the two ideas the backtest liked, tested live with no money.

    python3 trader-egx/paper.py report     # how both ideas did so far, against the backtest
    python3 trader-egx/paper.py run        # today's signals (day.py starts this by itself)
    python3 trader-egx/paper.py resolve    # work out results that are due (for missed mornings)

The ideas (backtest, 100 most traded EGX stocks, June to December 2026):

  STRONG DAY   at 11:00, if the 100 most traded stocks are up 0.3%+ on average since the open,
               paper-buy all of them at 11:00 and sell at 14:20. Backtest: +0.62% a trade after
               fees, but only 32 of 118 days qualified and most of it came from October.
  NEXT DAY     at 14:20, paper-buy the stocks up 3%+ from yesterday's close and sell at 14:20 the next
               trading day. 17 years of daily closes (2010 to 2026): positive every year, but only about
               +0.2% to +0.4% a trade since 2022, and thin trading can make it look better than it is.
  OVERNIGHT    at 14:20, paper-buy every one of those stocks that is up on the day, and sell at
               10:15 the next trading day. Backtest: +0.48% a trade after fees, 6 of 7 months
               positive. NOT a day trade: it holds overnight, and bad news before the open hurts.

Prices are the 5-minute bars at the time (real-time with your TradingView login). The journal is
trader/paper_journal.json. Results come to your phone. Nothing is ever placed: these are paper
trades, to see whether the live results match the backtest before any money is risked.
Not financial advice.
"""

import argparse
import datetime
import json
import os
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import egx_data as E  # noqa: E402

JOURNAL = os.path.join("trader", "paper_journal.json")
UNIVERSE_N = 100
STRONG_PCT = 0.3
STRONG_SLOT = 11      # the 10:55 bar: closes 11:00
FLAT_SLOT = 51        # the 14:15 bar: closes 14:20
MORNING_SLOT = 2      # the 10:10 bar: closes 10:15
BATCH = 50
UP_PCT = 3.0         # NEXT DAY: up this much on the day, from yesterday's close
SPREAD_PCT = 0.2     # round trip, %: what crossing the bid/ask costs on a typical EGX stock (an estimate)
# backtest averages after fees AND that spread (the first tests counted fees only: 0.62, 0.48, about 0.4)
EXPECT = {"strong": 0.42, "overnight": 0.28, "nextday": 0.20}
NAMES = {"strong": "STRONG DAY (11:00 to 14:20)", "overnight": "OVERNIGHT (14:20 to 10:15 next day)",
         "nextday": "NEXT DAY (up 3%+, 14:20 to 14:20)"}
KINDS = ("strong", "overnight", "nextday")
LOCK = threading.Lock()


def say(*a):
    with LOCK:
        print(*a, flush=True)


def slot_time(day, slot):
    """The Cairo time the bar in this slot closes."""
    return datetime.datetime.combine(day, datetime.time(10, 0)) + datetime.timedelta(minutes=5 * (slot + 1))


# ---------------------------------------------------------------- prices from bars

def day_slots(bars):
    """[{t,o,h,l,c,v}] -> {date: {slot: bar}} (regular-session 5-minute bars, Cairo)."""
    out = {}
    for b in bars:
        local = E.to_cairo(E.utc_of(b["t"]))
        mins = local.hour * 60 + local.minute - 600
        if 0 <= mins < 54 * 5 and mins % 5 == 0:
            out.setdefault(local.date(), {})[mins // 5] = b
    return out


def price_at(days, day, slot):
    """The price when the bar in `slot` closes on `day`: the close of the last bar at or before it that
    day, else the last close before that day (no trade means no change). None if nothing is known."""
    s = days.get(day) or {}
    got = [k for k in s if k <= slot]
    if got:
        return s[max(got)]["c"]
    before = [d for d in days if d < day and days[d]]
    if before:
        d = max(before)
        return days[d][max(days[d])]["c"]
    return None


def day_open(days, day):
    s = days.get(day) or {}
    return s[min(s)]["o"] if s else None


# ---------------------------------------------------------------- the two signals

def strong_signal(data, day):
    """{SYM: days} -> (market % from the open to 11:00, {SYM: 11:00 price})."""
    moves, prices = [], {}
    for sym, days in data.items():
        o = day_open(days, day)
        p = price_at(days, day, STRONG_SLOT)
        if o and p and day in days:
            moves.append((p / o - 1) * 100)
            prices[sym] = p
    if not moves:
        return None, {}
    return round(statistics.mean(moves), 3), prices


def prev_close(days, day):
    before = [d for d in days if d < day and days[d]]
    if not before:
        return None
    d = max(before)
    return days[d][max(days[d])]["c"]


def nextday_signal(data, day, up_pct=None):
    """{SYM: days} -> {SYM: 14:20 price} for the stocks up UP_PCT%+ from yesterday's close."""
    up_pct = UP_PCT if up_pct is None else up_pct
    out = {}
    for sym, days in data.items():
        pc = prev_close(days, day)
        p = price_at(days, day, FLAT_SLOT)
        if pc and p and day in days and p >= pc * (1 + up_pct / 100.0):
            out[sym] = p
    return out


def overnight_signal(data, day):
    """{SYM: days} -> {SYM: 14:20 price} for the stocks up on the day."""
    out = {}
    for sym, days in data.items():
        o = day_open(days, day)
        p = price_at(days, day, FLAT_SLOT)
        if o and p and day in days and p > o:
            out[sym] = p
    return out


# ---------------------------------------------------------------- the journal

def load_journal(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {"days": {}, "trades": []}


def save_journal(path, j):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(j, fh, indent=1)
    os.replace(tmp, path)


def add_trades(j, strategy, day, prices, slot):
    have = {(t["strategy"], t["date"], t["symbol"]) for t in j["trades"]}
    n = 0
    for sym, p in sorted(prices.items()):
        if (strategy, day.isoformat(), sym) in have:
            continue
        j["trades"].append({"strategy": strategy, "date": day.isoformat(), "symbol": sym, "entry": p,
                            "entry_time": slot_time(day, slot).strftime("%H:%M"), "exit": None, "exit_date": None,
                            "pct": None})
        n += 1
    return n


def exit_due(t, data_days, local_now):
    """(exit date, slot) once the exit time has passed, else None. Overnight: the next trading day
    after the entry that has bars (holidays skipped)."""
    d = datetime.date.fromisoformat(t["date"])
    if t["strategy"] == "strong":
        when = (d, FLAT_SLOT)
    else:
        later = sorted(x for x in data_days if x > d)
        if not later:
            return None
        when = (later[0], MORNING_SLOT if t["strategy"] == "overnight" else FLAT_SLOT)
    return when if local_now >= slot_time(*when) else None


def net(t):
    """A trade's result after costs; trades closed before the spread was counted get it taken off here."""
    return t["pct"] - (0 if "cost" in t else SPREAD_PCT)


def resolve(j, data, local_now, fee_pct, spread_pct=None):
    """Fill in the results that are due. -> the trades resolved now."""
    done = []
    for t in j["trades"]:
        if t["exit"] is not None or t["symbol"] not in data:
            continue
        days = data[t["symbol"]]
        due = exit_due(t, days, local_now)
        if not due:
            continue
        p = price_at(days, due[0], due[1])
        if p is None:
            continue
        t["exit"], t["exit_date"] = p, due[0].isoformat()
        t["cost"] = round(2 * fee_pct + (SPREAD_PCT if spread_pct is None else spread_pct), 3)
        t["pct"] = round((p / t["entry"] - 1) * 100 - t["cost"], 3)
        done.append(t)
    return done


def summary(trades):
    rs = [net(t) for t in trades if t["pct"] is not None]
    if not rs:
        return None
    days = sorted({t["date"] for t in trades if t["pct"] is not None})
    return {"n": len(rs), "days": len(days), "avg": round(statistics.mean(rs), 3),
            "win": round(sum(1 for r in rs if r > 0) / len(rs) * 100, 1)}


def report_lines(j):
    out = ["Paper signals, live since %s. Results after fees and a 0.2%% spread, per paper trade." % (
        min([t["date"] for t in j["trades"]] or ["(nothing yet)"]))]
    for k in KINDS:
        tr = [t for t in j["trades"] if t["strategy"] == k]
        s = summary(tr)
        openn = sum(1 for t in tr if t["pct"] is None)
        if not s:
            out.append("  %-36s no results yet%s" % (NAMES[k], (" (%d open)" % openn) if openn else ""))
            continue
        out.append("  %-36s %2d days, %4d trades, avg %+.2f%%, %4.1f%% winners (backtest %+.2f%%)%s" % (
            NAMES[k], s["days"], s["n"], s["avg"], s["win"], EXPECT[k], (", %d open" % openn) if openn else ""))
    sd = [d for d, v in j["days"].items() if v.get("market") is not None]
    if sd:
        out.append("  Strong days so far: %d of %d checked." % (
            sum(1 for d in sd if j["days"][d].get("strong")), len(sd)))
    out += ["Give it 4 to 6 weeks (20+ days) before reading much into it. Paper only: nothing was placed.",
            "Not financial advice."]
    return out


# ---------------------------------------------------------------- data

def universe_symbols(n=UNIVERSE_N):
    return [r["symbol"] for r in E.universe()[:n]]


def live_data(symbols, sessions=3):
    """{SYM: days} for the last few sessions, BATCH tickers a connection. -> (data, errors)"""
    data, errs = {}, {}
    n = E.bars_for_days("5m", sessions)
    for k in range(0, len(symbols), BATCH):
        part = symbols[k:k + BATCH]
        try:
            r = E.chart(part, "5m", n)
        except E.EGXDataError as e:
            errs.update(dict((s, str(e)) for s in part))
            continue
        for s, ser in r["ok"].items():
            data[s] = day_slots(ser["bars"])
        errs.update(r["errors"])
    return data, errs


# ---------------------------------------------------------------- the day

def run_day(clock, sleep, fetch, notify, path=JOURNAL, fee_pct=0.0, symbols=None, tries=10):
    """Resolve what is due, then the 11:00 and 14:20 signals, on today's clock. Returns at 14:21 (or
    at once on a closed or short day, after resolving). fetch(symbols, sessions) -> (data, errors)."""
    def local():
        return E.to_cairo(clock())

    def wait_until(when):
        while local() < when:
            sleep(max(1, min(300, (E.cairo_to_utc(when) - clock()).total_seconds())))

    def get(syms, sessions):
        for i in range(tries):
            try:
                data, errs = fetch(syms, sessions)
                if data:
                    return data
                why = next(iter(errs.values()), "no data")
            except E.EGXDataError as e:
                why = str(e)
            if i == 0:
                say("PAPER  no market data (%s): trying again every 30 seconds." % why)
            sleep(30)
        say("PAPER  no market data after %d tries: skipped." % tries)
        return None

    def do_resolve(label):
        j = load_journal(path)
        open_syms = sorted({t["symbol"] for t in j["trades"] if t["exit"] is None})
        if not open_syms:
            return
        oldest = min(datetime.date.fromisoformat(t["date"]) for t in j["trades"] if t["exit"] is None)
        sessions = min(80, max(3, (local().date() - oldest).days + 3))
        data = get(open_syms, sessions)
        if not data:
            return
        done = resolve(j, data, local(), fee_pct)
        save_journal(path, j)
        for k in KINDS:
            mine = [t for t in done if t["strategy"] == k]
            if not mine:
                continue
            s, total = summary(mine), summary([t for t in j["trades"] if t["strategy"] == k])
            msg = "%s: %d paper trades closed, avg %+.2f%% (%d%% winners). So far: %d days, avg %+.2f%% " \
                  "(backtest %+.2f%%). Paper only." % (NAMES[k], s["n"], s["avg"], s["win"], total["days"],
                                                      total["avg"], EXPECT[k])
            say("PAPER  %s" % msg)
            notify("EGX PAPER result", msg, False)

    today = local().date()
    sess = E.session(today)
    wait_until(datetime.datetime.combine(today, datetime.time(10, 16)) if sess else local())
    do_resolve("morning")
    if not sess or sess[1] != E.DEFAULT_CLOSE:
        say("PAPER  no paper signals today (%s)." % ("EGX is closed" if not sess else "short session"))
        return
    if symbols is None:
        try:
            symbols = universe_symbols()
        except E.EGXDataError as e:
            say("PAPER  could not read the stock list (%s): no paper signals today." % e)
            return
    t11 = slot_time(today, STRONG_SLOT)
    if local() < t11 + datetime.timedelta(minutes=5):
        wait_until(t11 + datetime.timedelta(seconds=30))
        data = get(symbols, 1)
        if data:
            market, prices = strong_signal(data, today)
            j = load_journal(path)
            strong = market is not None and market >= STRONG_PCT
            j["days"].setdefault(today.isoformat(), {})["market"] = market
            j["days"][today.isoformat()]["strong"] = strong
            if strong:
                add_trades(j, "strong", today, prices, STRONG_SLOT)
                msg = ("The market is up %+.2f%% since the open: a STRONG DAY. Paper-bought %d stocks at 11:00; "
                       "results at 14:20. Paper only: do not trade it." % (market, len(prices)))
                notify("EGX PAPER strong day", msg, False)
            else:
                msg = "the market is %s since the open: not a strong day, no paper trade." % (
                    "%+.2f%%" % market if market is not None else "unknown")
            say("PAPER  11:00  %s" % msg)
            save_journal(path, j)
    else:
        say("PAPER  started after 11:05: no STRONG DAY check today (a live test needs the live time).")
    t1420 = slot_time(today, FLAT_SLOT)
    if local() < t1420 + datetime.timedelta(minutes=5):
        wait_until(t1420 + datetime.timedelta(seconds=30))
        do_resolve("14:20")
        data = get(symbols, 1)
        if data:
            prices = overnight_signal(data, today)
            nd = nextday_signal(data, today)
            j = load_journal(path)
            add_trades(j, "overnight", today, prices, FLAT_SLOT)
            add_trades(j, "nextday", today, nd, FLAT_SLOT)
            save_journal(path, j)
            if nd:
                say("PAPER  14:20  NEXT DAY: paper-bought %d stocks up 3%%+ today (%s); sold tomorrow at 14:20." % (
                    len(nd), ", ".join(sorted(nd)[:8])))
            best = sorted(prices, key=lambda s: -(prices[s] / day_open(data[s], today)))[:5]
            msg = ("Paper-bought the %d stocks up today at 14:20 (top: %s). Results tomorrow at 10:15. "
                   "Paper only: do not trade it." % (len(prices), ", ".join(best) or "none"))
            say("PAPER  14:20  %s" % msg)
            notify("EGX PAPER overnight", msg, False)
    else:
        say("PAPER  started after 14:25: no OVERNIGHT signal today.")


def start_thread(cfg, notify, path=JOURNAL):
    """For day.py: today's paper signals in the background. Join it before exiting."""
    def go():
        try:
            run_day(E.utc_now, time.sleep, live_data, notify, path, float(cfg.get("fee_pct") or 0))
        except Exception as e:   # the paper test must never stop the trading day
            say("PAPER  stopped: %s" % e)
    th = threading.Thread(target=go, name="paper", daemon=True)
    th.start()
    return th


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description="Paper signals: STRONG DAY and OVERNIGHT, no money.")
    ap.add_argument("cmd", choices=("report", "run", "resolve"))
    ap.add_argument("--config", default=os.path.join("trader", "config.json"))
    ap.add_argument("--journal", default=JOURNAL)
    a = ap.parse_args(argv)
    cfg = {}
    if os.path.exists(a.config):
        with open(a.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
    fee = float(cfg.get("fee_pct") or 0)
    if a.cmd == "report":
        say("\n".join(report_lines(load_journal(a.journal))))
        return 0

    def notify(title, body, urgent):
        _, errs = E.notify(title, body, cfg, urgent=urgent)
        for e in errs:
            say("note: " + e)

    if a.cmd == "resolve":
        j = load_journal(a.journal)
        syms = sorted({t["symbol"] for t in j["trades"] if t["exit"] is None})
        if syms:
            data, errs = live_data(syms, 80)
            for s, e in sorted(errs.items()):
                say("%s: %s" % (s, e))
            done = resolve(j, data, E.to_cairo(E.utc_now()), fee)
            save_journal(a.journal, j)
            say("Resolved %d paper trades." % len(done))
        say("\n".join(report_lines(j)))
        return 0
    try:
        run_day(E.utc_now, time.sleep, live_data, notify, a.journal, fee)
    except KeyboardInterrupt:
        say("Stopped.")
        return 1
    say("\n".join(report_lines(load_journal(a.journal))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
