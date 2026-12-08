#!/usr/bin/env python3
"""The backtest: day.py's exact rule (rule.py) on every past session TradingView keeps.

    python3 nasdaq-data/backtest.py                    # the 300 most traded NASDAQ stocks, ~64 sessions
    python3 nasdaq-data/backtest.py --top 100
    python3 nasdaq-data/backtest.py AAPL NVDA TSLA     # the stocks you name (the pool is still them only)
    python3 nasdaq-data/backtest.py --stop atr:0.1 --target close --range 15   # a variant
    python3 nasdaq-data/backtest.py --offline DIR      # saved files: DIR/5m/<SYM>.json.gz and DIR/1d/<SYM>.json.gz

Each day, like day.py at 09:35 ET (16:35 Cairo): the stocks in play (top_n by the opening range's relative volume,
green range, the price, liquidity and ATR filters), a buy stop a cent over the range high, the stop,
the target, flat by 15:50, the unfilled stop cancelled at 15:30, fees and slippage on both sides.

It reports both fill assumptions for the bar the buy stop fills in (5-minute bars cannot say if its
low came before or after the fill): WORST counts the stop whenever that bar reaches it, CLOSE only
when it also closes there. The truth is between them. Results are in R (+1R = what you risked) and
in percent, after costs; then by month, relative volume, gap, fill time and stock, and an honest
check: rank on the older half of the dates, score on the newer half.

Writes trader-us/backtest.json; paper.py compares the live paper results with it.
Past prices only. Nothing is placed. Not financial advice: the past is not the future.
"""

import argparse
import collections
import gzip
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import us_data as E  # noqa: E402
import rule  # noqa: E402

POOL = 300
BATCH = 10


def say(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- the replay

def replay(intraday, daily, st, cal=None, progress=None):
    """{SYM: [5m bars]}, {SYM: [1d bars]} -> list of trades (one per stock in play per day), with the
    outcome under both fill assumptions."""
    cost = float(st["fee_pct"]) + float(st["slippage_pct"])
    slots = {s: rule.day_slots(b, cal) for s, b in intraday.items()}
    ctx = {s: rule.daily_context(daily.get(s) or []) for s in slots}
    vols = {s: rule.range_volumes(slots[s], st["range_minutes"] // rule.STEP) for s in slots}
    count = collections.Counter(d for s in slots for d in slots[s] if 0 in slots[s][d])
    most = max(count.values()) if count else 0
    # only sessions where at least half the pool has bars: early days hold just a few thin stocks
    dates = sorted(d for d, n in count.items() if n >= most / 2.0)
    trades = []
    for d in dates:
        if not E.session(d, cal):
            continue
        cands = [rule.candidate(s, slots[s], d, ctx[s], st, volumes=vols[s]) for s in sorted(slots) if d in slots[s]]
        picks = rule.in_play(cands, st)
        first, last, flat = rule.slots_for(d, st, cal)
        for c in picks:
            row = rule.full_session(slots[c["symbol"]].get(d) or {}, d, cal)
            if not row or flat >= len(row):
                continue
            try:
                lv = rule.levels(c, st)
            except rule.RuleError:
                continue
            lv["last_entry_slot"] = last
            t = {"date": d.isoformat(), "symbol": c["symbol"], "rvol": c["rvol"], "gap_pct": c["gap_pct"],
                 "entry": lv["entry"], "stop": lv["stop"], "target": lv["target"], "risk_pct": lv["risk_pct"]}
            for mode in ("worst", "close"):
                r = rule.simulate(row, first, lv, flat, cost, mode)
                t[mode] = {"status": r["status"], "R": r["R"], "pct": r["pct"]}
                if mode == "worst":
                    t["fill_slot"] = r["fill_slot"]
            trades.append(t)
    return trades, dates


def filled(trades):
    return [t for t in trades if t["worst"]["status"] != "no fill"]


def stats(rows, mode="worst"):
    rs = [t[mode]["R"] for t in rows]
    if not rs:
        return {"n": 0, "win": None, "avg": None, "pct": None, "total": 0.0}
    return {"n": len(rs), "win": round(100.0 * sum(1 for r in rs if r > 0) / len(rs), 1),
            "avg": round(statistics.mean(rs), 3), "pct": round(statistics.mean(t[mode]["pct"] for t in rows), 3),
            "total": round(sum(rs), 1)}


def line(label, rows, width=30):
    a, b = stats(rows, "worst"), stats(rows, "close")
    if not a["n"]:
        return "  %-*s %5d trades" % (width, label, 0)
    return "  %-*s %5d trades  WORST avg %+.3fR (%+.3f%%) win %4.1f%%   CLOSE avg %+.3fR (%+.3f%%) win %4.1f%%" % (
        width, label, a["n"], a["avg"], a["pct"], a["win"], b["avg"], b["pct"], b["win"])


def split_check(rows):
    dates = sorted({t["date"] for t in rows})
    if len(dates) < 20:
        return None
    mid = dates[len(dates) // 2]
    old = [t for t in rows if t["date"] < mid]
    new = [t for t in rows if t["date"] >= mid]
    good = set()
    for s in {t["symbol"] for t in old}:
        o = [t for t in old if t["symbol"] == s]
        if len(o) >= 3 and statistics.mean(t["worst"]["R"] for t in o) > 0:
            good.add(s)
    return {"split": mid, "old": old, "new": new, "good": sorted(good),
            "new_good": [t for t in new if t["symbol"] in good], "new_rest": [t for t in new if t["symbol"] not in good]}


def report(trades, dates, st, failed=None, show=10):
    f = filled(trades)
    out = ["NASDAQ backtest: Stocks in Play %d-minute opening-range breakout, %s to %s (%d sessions)." % (
        st["range_minutes"], dates[0] if dates else "-", dates[-1] if dates else "-", len(dates)),
        "Rule: top %d by relative volume >= %.1fx, green range, buy stop over the high, stop %s, target %s, "
        "flat by %s, cancel unfilled at %s. Costs %.3f%% fees + %.3f%% slippage, each side." % (
            int(st["top_n"]), float(st["min_rvol"]), st["stop_rule"],
            ("%gR" % st["target_r"]) if st["target_r"] else "none (hold to flat-by)", st["flat_by"],
            st["no_entries_after"], float(st["fee_pct"]), float(st["slippage_pct"])),
        "Stocks in play %d, buy stops filled %d (%d never filled)." % (len(trades), len(f), len(trades) - len(f)),
        "", "THE RULE AS day.py TRADES IT (WORST and CLOSE bracket the truth)", line("every filled trade", f)]
    by = collections.Counter(t["worst"]["status"] for t in f)
    out.append("  outcomes (WORST): %d target, %d stop, %d flat at the close" % (by["win"], by["loss"], by["flat"]))
    out += ["", "BY MONTH"]
    for m in sorted({t["date"][:7] for t in f}):
        out.append(line(m, [t for t in f if t["date"].startswith(m)]))
    out += ["", "BY RELATIVE VOLUME"]
    for lo, hi in ((0, 1.5), (1.5, 2.5), (2.5, 5), (5, 1e9)):
        out.append(line("RVOL %.1fx to %s" % (lo, ("%.1fx" % hi) if hi < 1e9 else "up"),
                        [t for t in f if lo <= (t["rvol"] or 0) < hi]))
    out += ["", "BY GAP AT THE OPEN"]
    for lo, hi, lab in ((-99, -1, "gap down over 1%"), (-1, 1, "gap within 1%"), (1, 4, "gap up 1 to 4%"),
                        (4, 999, "gap up over 4%")):
        out.append(line(lab, [t for t in f if t["gap_pct"] is not None and lo <= t["gap_pct"] < hi]))
    out += ["", "BY FILL TIME"]
    for lo, hi, lab in ((0, 6, "09:35 to 10:00"), (6, 18, "10:00 to 11:00"), (18, 99, "after 11:00")):
        out.append(line(lab, [t for t in f if t["fill_slot"] is not None and lo <= t["fill_slot"] < hi]))
    ranked = []
    for s in {t["symbol"] for t in f}:
        mine = [t for t in f if t["symbol"] == s]
        if len(mine) >= 4:
            ranked.append((stats(mine)["avg"], s, mine))
    ranked.sort(reverse=True)
    if ranked:
        out += ["", "BY STOCK (4+ trades, WORST): best and worst"]
        out += [line(s, m, 8) for _, s, m in ranked[:show]]
        if len(ranked) > show:
            out.append("  ...")
            out += [line(s, m, 8) for _, s, m in ranked[-min(show, len(ranked) - show):]]
    sc = split_check(f)
    if sc:
        out += ["", "THE HONEST CHECK: the stocks that made money before %s, on the sessions after it" % sc["split"],
                line("older half, all", sc["old"]), line("newer half, all", sc["new"]),
                line("newer half, the %d 'good' ones" % len(sc["good"]), sc["new_good"]),
                line("newer half, the rest", sc["new_rest"]),
                "  Treat a stock or a filter as real only if it holds on the newer half too."]
    if failed:
        out += ["", "Could not read %d: %s" % (len(failed), ", ".join(sorted(failed)[:20]))]
    a = stats(f)
    verdict = ("The rule LOST money after costs on these sessions." if a["n"] and a["avg"] < 0 and
               stats(f, "close")["avg"] < 0 else
               "The rule made money on these sessions under BOTH fill assumptions: check the newer half and the "
               "paper journal before trusting it." if a["n"] and a["avg"] > 0 else
               "The result depends on the fill assumption: no clear edge.")
    out += ["", "VERDICT: " + verdict,
            "Months of 5-minute bars, not years: one regime. Survivorship: today's most traded stocks.",
            "Past prices only. Nothing was placed. Not financial advice."]
    return out


def summary_doc(trades, dates, st):
    f = filled(trades)
    return {"first": dates[0].isoformat() if dates else None, "last": dates[-1].isoformat() if dates else None,
            "sessions": len(dates), "settings": {k: st[k] for k in sorted(st)}, "stocks_in_play": len(trades),
            "filled": len(f), "worst": stats(f, "worst"), "close": stats(f, "close"), "trades": trades}


# ---------------------------------------------------------------- data

def read_dir(folder):
    def load(sub):
        out = {}
        d = os.path.join(folder, sub)
        if not os.path.isdir(d):
            return out
        for name in sorted(os.listdir(d)):
            if name.endswith((".json", ".json.gz")):
                bars, meta = E.bars_of_chart(json.loads(E.read_text(os.path.join(d, name))))
                out[str(meta.get("symbol") or name.split(".")[0].split("-")[0]).upper()] = bars
        return out
    return load("5m"), load("1d")


def fetch(symbols, save=None):
    say("Reading about 64 sessions of 5-minute bars and 60 days of daily bars for %d stocks..." % len(symbols))
    r5 = E.chart_many(symbols, "5m", E.MAX_BARS, batch=BATCH,
                      progress=lambda k, n: say("  5-minute bars: %d of %d" % (k, n)) if k % 50 == 0 or k == n else None)
    r1 = E.chart_many(sorted(r5["ok"]), "1d", 80, batch=25)
    intraday = {s: ser["bars"] for s, ser in r5["ok"].items()}
    daily = {s: ser["bars"] for s, ser in r1["ok"].items()}
    if save:
        for sub, src in (("5m", r5["ok"]), ("1d", r1["ok"])):
            os.makedirs(os.path.join(save, sub), exist_ok=True)
            for s, ser in src.items():
                with gzip.open(os.path.join(save, sub, "%s.json.gz" % s), "wt") as fh:
                    json.dump(E.to_chart_json(ser), fh)
    failed = dict(r5["errors"])
    failed.update(r1["errors"])
    return intraday, daily, failed


def main(argv=None):
    ap = argparse.ArgumentParser(description="day.py's rule on every past session (Stocks in Play ORB).")
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--config", default=E.CONFIG)
    ap.add_argument("--top", type=int, default=POOL, help="the N most traded stocks (default %(default)s)")
    ap.add_argument("--offline", help="a folder with 5m/ and 1d/ chart files")
    ap.add_argument("--save", help="save what was read (for --offline later)")
    ap.add_argument("--range", type=int, dest="range_minutes", help="opening range minutes (5, 15, 30)")
    ap.add_argument("--top-n", type=int, help="stocks in play a day (default 20)")
    ap.add_argument("--min-rvol", type=float)
    ap.add_argument("--stop", dest="stop_rule", help="low or atr:K")
    ap.add_argument("--target", dest="target_r", help="3R, 2R ... or close")
    ap.add_argument("--fee-pct", type=float)
    ap.add_argument("--slippage-pct", type=float)
    ap.add_argument("--show", type=int, default=10)
    ap.add_argument("--write", default=os.path.join(E.WORK, "backtest.json"))
    a = ap.parse_args(argv)
    cfg, _ = E.read_config(a.config)
    try:
        st = rule.settings(cfg, range_minutes=a.range_minutes, top_n=a.top_n, min_rvol=a.min_rvol,
                           stop_rule=a.stop_rule, target_r=a.target_r, fee_pct=a.fee_pct,
                           slippage_pct=a.slippage_pct)
    except (rule.RuleError, ValueError) as e:
        say("backtest.py: %s" % e)
        return 1
    failed = {}
    try:
        if a.offline:
            intraday, daily = read_dir(a.offline)
            if a.symbols:
                keep = {E.norm_symbol(s) for s in a.symbols}
                intraday = {s: b for s, b in intraday.items() if s in keep}
        else:
            if a.symbols:
                syms = [E.norm_symbol(s) for s in a.symbols]
            else:
                rows = E.universe(exchanges=tuple(cfg.get("exchanges") or E.EXCHANGES), limit=a.top,
                                  min_price=st["min_price"])
                syms = [r["symbol"] for r in rows[:a.top]]
            intraday, daily, failed = fetch(syms, a.save)
    except E.USDataError as e:
        say("Could not read the market data: %s" % e)
        return 1
    if not intraday:
        say("No data to test.")
        return 1
    trades, dates = replay(intraday, daily, st)
    say("\n".join(report(trades, dates, st, failed, a.show)))
    if a.write:
        E.write_json(a.write, summary_doc(trades, dates, st))
        say("Wrote %s" % a.write)
    return 0


if __name__ == "__main__":
    sys.exit(main())
