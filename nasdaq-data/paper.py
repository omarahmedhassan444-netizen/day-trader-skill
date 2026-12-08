#!/usr/bin/env python3
"""The paper journal and the edge gate: does day.py's rule make money LIVE, not just in the past?

    python3 nasdaq-data/paper.py record                 # after the close (23:00 Cairo): journal today's stocks in play
    python3 nasdaq-data/paper.py record --date 2026-12-07 --offline DIR
    python3 nasdaq-data/paper.py score                  # the paper record so far, against the backtest
    python3 nasdaq-data/paper.py gate                   # is real money unlocked? (exit 0 = yes)

record   Ranks the day exactly like day.py at 09:35 (pool.rank: the pool's opening-range RVOL,
         green range, the price, liquidity and ATR floors, earnings left out), then plays out
         every in-play stock's buy stop on the day's 5-minute bars with rule.simulate: the fill,
         the stop or the 3R target, cancelled at 15:30 if unfilled, flat by 15:50, fees and
         slippage on both sides, and the worst case when one bar touches both the fill and the
         stop. One row per stock, stored once per day in trader-us/paper_journal.json.
         day.py runs it after the close by itself.

score    Every filled paper trade so far: average R after costs, win rate, its standard error,
         by month; and the backtest's average next to it (trader-us/backtest.json, written by
         backtest.py) so you see whether live matches the past.

gate     require_paper_edge (config, default true): day.py prints REAL MONEY tickets only when
         the paper record has at least paper_edge_min_trades filled trades (30) over at least
         paper_edge_min_days sessions (10), and its average after costs is still positive after
         taking one standard error off it. Until then every ticket is PAPER, whatever "paper"
         says. The backtest of this rule lost money after costs, so expect the gate to stay shut
         unless the live market proves it wrong.

Nothing is placed, ever. Not financial advice.
"""

import argparse
import datetime
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import us_data as E  # noqa: E402
import rule as R  # noqa: E402
import pool as P  # noqa: E402

JOURNAL = os.path.join(E.WORK, "paper_journal.json")
BACKTEST = os.path.join(E.WORK, "backtest.json")
MIN_TRADES = 30
MIN_DAYS = 10


class PaperError(Exception):
    pass


# ---------------------------------------------------------------- the day

def play_day(intraday, daily, day, st, earnings=None, ticketed=None, picked=None):
    """Every in-play stock of `day` played out to the close. -> (rows, info).
    picked: the in-play list day.py chose at 09:35, with its levels. The first bar's volume can be revised
    after 09:35, so ranking again on the day's final bars can give a slightly different list; the journal
    keeps what could really have been traded. Without it (paper.py record), the final bars are ranked."""
    if picked is not None:
        cands, top, skipped = list(picked), [c for c in picked if c.get("levels")], {}
    else:
        cands, top, skipped = P.rank(intraday, daily, day, st, earnings)
    cost = float(st["fee_pct"]) + float(st["slippage_pct"])
    first, last, flat = R.slots_for(day, st)
    rows = []
    for c in top:
        lv = dict(c["levels"])
        lv["last_entry_slot"] = last
        row = R.full_session(R.day_slots(intraday[c["symbol"]]).get(day) or {}, day)
        t = {"date": day.isoformat(), "symbol": c["symbol"], "rvol": c["rvol"], "gap_pct": c.get("gap_pct"),
             "entry": lv["entry"], "stop": lv["stop"], "target": lv["target"], "risk_pct": lv["risk_pct"],
             "ticketed": c["symbol"] in (ticketed or ())}
        if not row or flat >= len(row):
            t.update(status="incomplete", R=None, pct=None, fill_time=None, exit_time=None)
        else:
            sim = R.simulate(row, first, lv, flat, cost, "worst")
            t.update(status=sim["status"], R=sim["R"] if sim["status"] != "no fill" else None,
                     pct=sim["pct"] if sim["status"] != "no fill" else None,
                     fill_time=R.slot_time(day, sim["fill_slot"] - 1).strftime("%H:%M")   # the fill bar's start
                     if sim.get("fill_slot") is not None else None,
                     exit_time=R.slot_time(day, sim["exit_slot"]).strftime("%H:%M")       # the exit bar's close
                     if sim.get("exit_slot") is not None else None)
        rows.append(t)
    info = {"candidates": len(cands), "in_play": len(top), "no_range": len(skipped),
            "earnings_left_out": sorted(earnings or {})}
    return rows, info


def load(path=JOURNAL):
    doc = E.read_json(path, None)
    if not isinstance(doc, dict):
        doc = {"created_by": "nasdaq-data paper.py", "trades": [], "days": {}}
    doc.setdefault("trades", [])
    doc.setdefault("days", {})
    return doc


def store(rows, info, day, path=JOURNAL, source="tradingview", now_utc=None):
    """Replace the day's rows (a re-run of the same day never doubles it)."""
    doc = load(path)
    d = day.isoformat()
    doc["trades"] = [t for t in doc["trades"] if t.get("date") != d] + rows
    doc["trades"].sort(key=lambda t: (t["date"], t["symbol"]))
    doc["days"][d] = dict(info, source=source, recorded_at=(now_utc or E.utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ"))
    E.write_json(path, doc)
    return doc


# ---------------------------------------------------------------- the score and the gate

def filled(doc):
    return [t for t in doc.get("trades", []) if t.get("R") is not None]


def score(doc):
    f = filled(doc)
    rs = [t["R"] for t in f]
    out = {"trades": len(f), "days": len({t["date"] for t in f}), "in_play": len(doc.get("trades", [])),
           "avg_R": None, "se_R": None, "win_pct": None, "total_R": round(sum(rs), 2) if rs else 0.0,
           "avg_pct": None, "by_month": {}}
    if rs:
        out["avg_R"] = round(statistics.mean(rs), 3)
        out["win_pct"] = round(100.0 * sum(1 for r in rs if r > 0) / len(rs), 1)
        out["avg_pct"] = round(statistics.mean(t["pct"] for t in f), 3)
        out["se_R"] = round(statistics.stdev(rs) / math.sqrt(len(rs)), 3) if len(rs) > 1 else None
        months = {}
        for t in f:
            months.setdefault(t["date"][:7], []).append(t["R"])
        out["by_month"] = {m: {"trades": len(v), "avg_R": round(statistics.mean(v), 3)}
                           for m, v in sorted(months.items())}
    return out


def gate(cfg, path=JOURNAL):
    """-> {"open": bool, "required": bool, "why": str, "score": {...}}. open = real-money tickets allowed."""
    cfg = cfg or {}
    s = score(load(path))
    need_n = int(cfg.get("paper_edge_min_trades") or MIN_TRADES)
    need_d = int(cfg.get("paper_edge_min_days") or MIN_DAYS)
    required = bool(cfg.get("require_paper_edge", True))
    have = "%d filled paper trade%s over %d session%s%s" % (
        s["trades"], "" if s["trades"] == 1 else "s", s["days"], "" if s["days"] == 1 else "s", (", average %+.3fR after costs (+/- %.3f)" % (s["avg_R"], s["se_R"] or 0))
        if s["avg_R"] is not None else "")
    if s["trades"] < need_n or s["days"] < need_d:
        ok, why = False, "%s; the gate needs %d+ trades over %d+ sessions" % (have, need_n, need_d)
    elif s["avg_R"] is None or s["avg_R"] - (s["se_R"] or 0) <= 0:
        ok, why = False, "%s: not positive after one standard error" % have
    else:
        ok, why = True, "%s: positive after one standard error" % have
    return {"open": ok or not required, "edge": ok, "required": required, "why": why, "score": s}


def render_score(s, bt=None):
    out = []
    if not s["trades"]:
        out.append("No filled paper trades yet (%d stocks in play journaled). day.py records each day after "
                   "the close; paper.py record does it by hand." % s["in_play"])
    else:
        out.append("Paper record: %d filled trades over %d sessions (%d stocks in play journaled)." % (
            s["trades"], s["days"], s["in_play"]))
        out.append("  average %+.3fR after costs (standard error %s), %+.3f%% a trade, win %.1f%%, total %+.1fR" % (
            s["avg_R"], ("%.3f" % s["se_R"]) if s["se_R"] is not None else "n/a", s["avg_pct"], s["win_pct"],
            s["total_R"]))
        for m, v in s["by_month"].items():
            out.append("  %s  %3d trades  %+.3fR" % (m, v["trades"], v["avg_R"]))
    if bt:
        w = bt.get("worst") or {}
        if w.get("avg") is not None:
            out.append("Backtest (%s to %s, %d filled, worst-case fill): %+.3fR a trade, win %.1f%%." % (
                bt.get("first"), bt.get("last"), bt.get("filled") or 0, w["avg"], w.get("win") or 0))
    return out


# ---------------------------------------------------------------- command line

def _day(text):
    try:
        return datetime.date(*[int(x) for x in text.split("-")])
    except (ValueError, TypeError, AttributeError):
        raise PaperError("--date wants YYYY-MM-DD, not %r" % text)


def cmd_record(a, cfg):
    try:
        now = E.parse_clock(a.now) if a.now else E.utc_now()
    except ValueError as e:
        raise PaperError("--now %s" % e)
    day = _day(a.date) if a.date else E.to_et(now).date()
    if not E.session(day):
        raise PaperError("no US session on %s (%s)" % (day, E.trading_day(day)[1]))
    flat_end = datetime.datetime.combine(day, E.session(day)[1])
    if not a.date and not a.offline and E.to_et(now) < flat_end:
        raise PaperError("the session is still open (until %s): record after the close, or give --date for an "
                         "earlier day" % E.et_clock(flat_end))
    st = R.settings(cfg)
    if a.symbols:
        symbols = [E.norm_symbol(s) for s in a.symbols]
    elif a.offline:
        symbols = sorted(P.read_saved(a.offline)[0])
    else:
        symbols = [r["symbol"] for r in P.pool_rows(cfg, a.limit)]
    sessions = P.SESSIONS
    if a.date and not a.offline:
        back = 0
        d = E.to_et(now).date()
        while d > day:
            d -= datetime.timedelta(days=1)
            back += 1 if E.session(d) else 0
        sessions += back
    print("Reading %d sessions of 5-minute bars for %d stocks..." % (sessions, len(symbols)), flush=True)
    intraday, daily, failed = P.history(symbols, sessions, a.offline)
    earnings = {}
    if cfg.get("earnings_blackout", True):
        earnings = P.earnings_today((E.read_json(a.earnings, {}) or {}).get("earnings") or {}, day)
    rows, info = play_day(intraday, daily, day, st, earnings)
    info["failed"] = len(failed)
    if not a.no_write:
        store(rows, info, day, a.journal, "offline" if a.offline else "tradingview", now)
    f = [t for t in rows if t["R"] is not None]
    print("%s: %d stocks in play, %d filled, %s." % (
        day.isoformat(), len(rows), len(f),
        ("average %+.3fR after costs" % statistics.mean(t["R"] for t in f)) if f else "no fills"))
    for t in rows:
        print("  %-6s RVOL %6.2fx  buy stop %10s  %-8s %s" % (
            t["symbol"], t["rvol"], E.px(t["entry"]), t["status"],
            ("%+.2fR (filled %s, out %s)" % (t["R"], t["fill_time"], t["exit_time"] or "?")) if t["R"] is not None
            else ""))
    for s, e in sorted(failed.items())[:10]:
        print("  note: %s: %s" % (s, e))
    if not a.no_write:
        print("Journaled in %s." % a.journal)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="The paper journal and the edge gate for day.py's rule.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("record", help="journal a day's stocks in play and how each did")
    p.add_argument("symbols", nargs="*", help="default: the pool (the 300 most traded NASDAQ stocks)")
    p.add_argument("--date", help="YYYY-MM-DD (default: today, after the close)")
    p.add_argument("--offline", metavar="DIR", help="a folder with 5m/ and 1d/ chart files")
    p.add_argument("--limit", type=int, default=P.POOL)
    p.add_argument("--earnings", default=os.path.join(E.WORK, "earnings.json"))
    p.add_argument("--now", help='"YYYY-MM-DD HH:MM" New York, or "YYYY-MM-DD HH:MM Cairo"')
    p.add_argument("--no-write", action="store_true")
    for name in ("score", "gate"):
        sub.add_parser(name)
    for p in sub.choices.values():
        p.add_argument("--config", default=E.CONFIG)
        p.add_argument("--journal", default=JOURNAL)
        p.add_argument("--backtest", default=BACKTEST)
        p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    cfg = E.read_json(a.config, {}) or {}
    try:
        if a.cmd == "record":
            return cmd_record(a, cfg)
        if a.cmd == "score":
            s = score(load(a.journal))
            if a.json:
                print(json.dumps(s, indent=2))
                return 0
            for line in render_score(s, E.read_json(a.backtest, None)):
                print(line)
            print("Paper only: nothing was placed. Not financial advice.")
            return 0
        g = gate(cfg, a.journal)
        if a.json:
            print(json.dumps(g, indent=2))
        else:
            if g["edge"]:
                print("EDGE SHOWN: %s. Real-money tickets are allowed when \"paper\" is false." % g["why"])
            elif g["required"]:
                print("LOCKED: %s. Every ticket stays PAPER (require_paper_edge)." % g["why"])
            else:
                print("No edge shown (%s), but require_paper_edge is false: real-money tickets are your call."
                      % g["why"])
            print("Not financial advice.")
        return 0 if g["open"] else 1
    except (PaperError, P.PoolError, R.RuleError, E.USDataError) as e:
        print("paper.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
