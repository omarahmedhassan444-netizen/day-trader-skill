#!/usr/bin/env python3
"""The backtest: day.py's exact rule on every past session of every stock on your T+0 list.

    python3 trader-egx/backtest.py                    # your T+0 list (trader/config.json), ~90 sessions
    python3 trader-egx/backtest.py COMI ETEL HRHO     # the stocks you name
    python3 trader-egx/backtest.py --top 100          # the 100 most traded EGX stocks

The rule, the way day.py trades it live:
  - the opening range is the 10:00, 10:05 and 10:10 bars (15 minutes);
  - the trigger is the first 5-minute bar closing above the range high, by 14:00;
  - GET READY needs an earlier bar closing within 1% under the high: without it the trigger is LATE
    and skipped (its result is still counted, separately, to show what the rule costs);
  - you enter by hand after the ticket, so the fill is the NEXT bar's open; if that open is back at or
    under the range high it is a FAILED BREAKOUT and skipped;
  - stop at the range midpoint, target 1R or 2R; a bar that touches both counts as the stop;
  - anything still open is sold at the 14:20 close (flat by);
  - fees (fee_pct each way, from your config) and the spread (0.2% a round trip by default) come off
    every trade.

Results are in R: +1R means you made what you risked, -1R means the stop. Breakdowns by stock, by
time of day, by trigger-bar volume and by how far the stock was already up, then a check on newer
sessions of what the older ones said (so a lucky stock does not look like a good one).

It reads past prices only. It places nothing. Not financial advice: the past is not the future.
"""

import argparse
import datetime
import gzip
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import egx_data as E  # noqa: E402

OR_BARS = 3               # 15-minute opening range
LAST_ENTRY_SLOT = 47      # the 13:55 bar: closes 14:00 (no_entries_after)
FLAT_SLOT = 51            # the 14:15 bar: closes 14:20 (flat_by)
SESSION_BARS = 54
NEAR_PCT = 1.0            # GET READY distance, as day.py
MIN_FILL = 0.60           # a session counts when at least 60% of its bars traded
BATCH = 10                # tickers per connection (5000 bars each)
MIN_TRADES = 5            # a stock needs this many trades to be ranked
VOL_X = 1.5               # "strong volume": trigger bar >= 1.5x the opening range's average bar
SPREAD_PCT = 0.2          # round trip: buying at the ask and selling at the bid (an estimate for EGX)
UP_PCT = 7.0              # "already up": trigger price >= 7% over the previous close (EGX halts at 10%)
TARGETS = (1.0, 2.0)
HOURS = (("10:20-10:59", 10 * 60 + 20, 11 * 60), ("11:00-11:59", 11 * 60, 12 * 60),
         ("12:00-12:59", 12 * 60, 13 * 60), ("13:00-14:00", 13 * 60, 14 * 60 + 1))


class BacktestError(Exception):
    pass


def say(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- sessions

def bars_of_chart(doc):
    """Chart JSON (the tools' format) -> [{t,o,h,l,c,v}]."""
    r = doc["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    out = []
    for i, t in enumerate(r.get("timestamp") or []):
        row = [q[k][i] for k in ("open", "high", "low", "close")]
        if t is None or None in row:
            continue
        out.append({"t": int(t), "o": row[0], "h": row[1], "l": row[2], "c": row[3], "v": q["volume"][i] or 0})
    return out


def sessions_of(bars, before=None):
    """Regular full sessions, oldest first: [(date, [54 bars], prev_close)]. Missing bars (no trades)
    are filled flat at the previous close. Short (Ramadan) and thin sessions are left out."""
    days = {}
    for b in bars:
        local = E.to_cairo(E.utc_of(b["t"]))
        slot = ((local.hour * 60 + local.minute) - 10 * 60) // 5
        if 0 <= slot < SESSION_BARS and (local.hour * 60 + local.minute) % 5 == 0:
            days.setdefault(local.date(), {})[slot] = b
    out, prev, left_out = [], None, 0
    need = int(math.ceil(MIN_FILL * SESSION_BARS))
    for d in sorted(days):
        s = days[d]
        last_close = s[max(s)]["c"]
        sess = E.session(d)
        if (before and d >= before) or not sess or sess[1] != E.DEFAULT_CLOSE or len(s) < need or \
                any(i not in s for i in range(OR_BARS)):
            left_out += 1
            prev = last_close
            continue
        row = []
        for i in range(SESSION_BARS):
            b = s.get(i)
            if b is None:
                pc = row[-1]["c"]
                b = {"o": pc, "h": pc, "l": pc, "c": pc, "v": 0}
            row.append(b)
        out.append((d, row, prev))
        prev = last_close
    return out, left_out


# ---------------------------------------------------------------- one session

def tick(price):
    return 0.001 if price < 1 else 0.01


def floor_tick(x):
    t = tick(x)
    return round(math.floor(round(x / t, 6)) * t, 3)


def run_session(D, prev_close=None, fee_pct=0.0, near_pct=NEAR_PCT, spread_pct=0.0):
    """day.py's rule on one session -> None (no trigger) or a dict with the outcome for each target."""
    oh = max(b["h"] for b in D[:OR_BARS])
    ol = min(b["l"] for b in D[:OR_BARS])
    k = next((i for i in range(OR_BARS, LAST_ENTRY_SLOT + 1) if D[i]["c"] > oh), None)
    if k is None:
        return None
    warned = any(D[j]["c"] >= oh * (1 - near_pct / 100.0) for j in range(OR_BARS - 1, k))
    mins = 10 * 60 + 5 * (k + 1)
    or_vol = sum(b["v"] for b in D[:OR_BARS]) / float(OR_BARS)
    res = {"time": "%02d:%02d" % (mins // 60, mins % 60), "minutes": mins, "level": oh,
           "trigger": D[k]["c"], "late": not warned,
           "vol_x": round(D[k]["v"] / or_vol, 2) if or_vol else None,
           "up_pct": round((D[k]["c"] / prev_close - 1) * 100, 2) if prev_close else None}
    if k + 1 > FLAT_SLOT:
        res["status"] = "too late in the day"
        return res
    entry = D[k + 1]["o"]
    res["entry"] = entry
    if entry <= oh:
        res["status"] = "failed"
        return res
    stop = floor_tick((oh + ol) / 2.0)
    risk = entry - stop
    if risk <= 0:
        res["status"] = "no room for a stop"
        return res
    res.update(status="trade", stop=stop, risk_pct=round(risk / entry * 100, 3))
    fee_r = entry * (2 * fee_pct + spread_pct) / 100.0 / risk
    for tr in TARGETS:
        target = entry + tr * risk
        r = None
        for b in D[k + 1:FLAT_SLOT + 1]:
            if b["l"] <= stop:
                r = -1.0
                break
            if b["h"] >= target:
                r = tr
                break
        if r is None:
            r = (D[FLAT_SLOT]["c"] - entry) / risk
        res["R%g" % tr] = round(r - fee_r, 3)
    return res


# ---------------------------------------------------------------- summaries

def stats(rows, key="R1"):
    rs = [x[key] for x in rows]
    if not rs:
        return {"n": 0, "win": None, "avg": None, "total": 0.0}
    return {"n": len(rs), "win": round(sum(1 for r in rs if r > 0) / len(rs) * 100, 1),
            "avg": round(statistics.mean(rs), 3), "total": round(sum(rs), 2)}


def line(label, rows, width=26):
    a, b = stats(rows, "R1"), stats(rows, "R2")
    if not a["n"]:
        return "  %-*s %4d trades" % (width, label, 0)
    return "  %-*s %4d trades  win %5.1f%%  1R: avg %+.2fR total %+6.1fR   2R: avg %+.2fR total %+6.1fR" % (
        width, label, a["n"], a["win"], a["avg"], a["total"], b["avg"], b["total"])


def backtest(series, fee_pct=0.0, before=None, spread_pct=0.0):
    """{SYM: chart doc or bar list} -> the whole result."""
    per, all_rows = {}, []
    counts = {"sessions": 0, "left_out": 0, "triggers": 0, "late": 0, "failed": 0, "trades": 0, "other": 0}
    dates = set()
    for sym in sorted(series):
        bars = series[sym] if isinstance(series[sym], list) else bars_of_chart(series[sym])
        sess, left = sessions_of(bars, before)
        counts["sessions"] += len(sess)
        counts["left_out"] += left
        rows = []
        for d, D, prev in sess:
            dates.add(d)
            r = run_session(D, prev, fee_pct, spread_pct=spread_pct)
            if not r:
                continue
            r.update(symbol=sym, date=d.isoformat())
            counts["triggers"] += 1
            if r["status"] == "trade":
                if r["late"]:
                    counts["late"] += 1
                else:
                    counts["trades"] += 1
            elif r["status"] == "failed":
                counts["failed"] += 1
            else:
                counts["other"] += 1
            rows.append(r)
        per[sym] = {"sessions": len(sess), "rows": rows}
        all_rows += rows
    return {"counts": counts, "per": per, "rows": all_rows,
            "first": min(dates).isoformat() if dates else None, "last": max(dates).isoformat() if dates else None,
            "fee_pct": fee_pct, "spread_pct": spread_pct}


def taken(rows):
    return [r for r in rows if r["status"] == "trade" and not r["late"]]


def split_check(res):
    """Rank stocks on the older half of the dates, then score the picks on the newer half."""
    dates = sorted({r["date"] for r in res["rows"]})
    if len(dates) < 20:
        return None
    mid = dates[len(dates) // 2]
    old = [r for r in taken(res["rows"]) if r["date"] < mid]
    new = [r for r in taken(res["rows"]) if r["date"] >= mid]
    good = set()
    for sym in res["per"]:
        o = [r for r in old if r["symbol"] == sym]
        if len(o) >= 3 and stats(o)["avg"] > 0:
            good.add(sym)
    return {"split": mid, "good": sorted(good), "new_all": new,
            "new_good": [r for r in new if r["symbol"] in good],
            "new_rest": [r for r in new if r["symbol"] not in good]}


def report(res, failed=None, show=15):
    c = res["counts"]
    out = ["EGX backtest: day.py's opening-range breakout, %s to %s, %d stocks, %d sessions "
           "(%d short or thin sessions left out), fees %.3f%% each way, spread %.2f%% a round trip." % (
               res["first"], res["last"], len(res["per"]), c["sessions"], c["left_out"], res["fee_pct"],
               res.get("spread_pct", 0)),
           "Triggers %d: taken %d, LATE %d, FAILED BREAKOUT %d, other %d." % (
               c["triggers"], c["trades"], c["late"], c["failed"], c["other"]), ""]
    t = taken(res["rows"])
    late = [r for r in res["rows"] if r["status"] == "trade" and r["late"]]
    out += ["THE RULE AS day.py TRADES IT", line("every trade taken", t),
            line("LATE ones it skipped", late), ""]
    out.append("BY TIME OF THE TRIGGER")
    for label, a, b in HOURS:
        out.append(line(label, [r for r in t if a <= r["minutes"] < b]))
    out += ["", "FILTERS TO TEST (on the trades taken)",
            line("volume >= %.1fx the range" % VOL_X, [r for r in t if (r["vol_x"] or 0) >= VOL_X]),
            line("volume under %.1fx" % VOL_X, [r for r in t if (r["vol_x"] or 0) < VOL_X]),
            line("already up >= %g%% on the day" % UP_PCT, [r for r in t if (r["up_pct"] or 0) >= UP_PCT]),
            line("up less than %g%%" % UP_PCT, [r for r in t if (r["up_pct"] or 0) < UP_PCT]),
            line("stop under 1% away", [r for r in t if r["risk_pct"] < 1]),
            line("stop 1% or more away", [r for r in t if r["risk_pct"] >= 1]), ""]
    ranked = []
    for sym, p in res["per"].items():
        st = taken(p["rows"])
        if len(st) >= MIN_TRADES:
            ranked.append((stats(st)["avg"], sym, st))
    ranked.sort(reverse=True)
    out.append("BY STOCK (%d+ trades; %d stocks ranked)" % (MIN_TRADES, len(ranked)))
    if ranked:
        out.append("  best:")
        out += [line(sym, st, 10) for _, sym, st in ranked[:show]]
        out.append("  worst:")
        out += [line(sym, st, 10) for _, sym, st in ranked[-min(show, max(0, len(ranked) - show)):]] \
            if len(ranked) > show else ["  (all shown above)"]
    out.append("")
    sc = split_check(res)
    if sc:
        out += ["THE HONEST CHECK: stocks that made money before %s, on the sessions after it" % sc["split"],
                line("all stocks, newer half", sc["new_all"]),
                line("the %d 'good' stocks" % len(sc["good"]), sc["new_good"]),
                line("the rest", sc["new_rest"]),
                "  If the 'good' stocks are not clearly better on the newer half, picking stocks by past"
                " results does not work yet.", ""]
    if failed:
        out.append("Could not read %d: %s" % (len(failed), ", ".join("%s (%s)" % kv for kv in sorted(failed.items()))))
    out += ["1R = what you risked. Win = trades that made money after fees. A sample this small (months, not",
            "years) can mislead: treat a filter as real only if it holds on the newer half too.",
            "Past prices only. Nothing was placed. Not financial advice."]
    return out


# ---------------------------------------------------------------- data

def read_dir(folder):
    out = {}
    for name in sorted(os.listdir(folder)):
        if not (name.endswith(".json") or name.endswith(".json.gz")):
            continue
        p = os.path.join(folder, name)
        with (gzip.open(p, "rt") if name.endswith(".gz") else open(p)) as fh:
            doc = json.load(fh)
        out[doc["chart"]["result"][0]["meta"]["symbol"]] = doc
    return out


def fetch(symbols, save=None):
    data, failed = {}, {}
    for k in range(0, len(symbols), BATCH):
        part = symbols[k:k + BATCH]
        try:
            r = E.chart(part, "5m", E.MAX_BARS)
        except E.EGXDataError as e:
            r = {"ok": {}, "errors": dict((s, str(e)) for s in part)}
        if r["errors"]:   # one more try for a slow moment
            try:
                again = E.chart(sorted(r["errors"]), "5m", E.MAX_BARS)
                r["ok"].update(again["ok"])
                r["errors"] = again["errors"]
            except E.EGXDataError:
                pass
        for s, ser in r["ok"].items():
            data[s] = E.to_chart_json(ser)
            if save:
                with gzip.open(os.path.join(save, "%s-5m.json.gz" % s), "wt") as fh:
                    json.dump(data[s], fh)
        failed.update(r["errors"])
        say("  read %d of %d stocks" % (min(k + BATCH, len(symbols)), len(symbols)))
    return data, failed


def main(argv=None):
    ap = argparse.ArgumentParser(description="day.py's rule on every past session of your T+0 stocks.")
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--top", type=int, help="the N most traded EGX stocks instead of your T+0 list")
    ap.add_argument("--offline", help="a folder of saved 5-minute chart files")
    ap.add_argument("--save", help="save what was read to this folder (for --offline later)")
    ap.add_argument("--fee-pct", type=float, help="each way, in %% (default: your config's fee_pct)")
    ap.add_argument("--spread-pct", type=float, default=SPREAD_PCT,
                    help="what crossing the bid/ask costs a round trip, in %% (default %(default)s)")
    ap.add_argument("--show", type=int, default=15)
    ap.add_argument("--write", default="trader/backtest.json")
    a = ap.parse_args(argv)
    cfg = {}
    if os.path.exists(a.config):
        with open(a.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
    fee = a.fee_pct if a.fee_pct is not None else float(cfg.get("fee_pct") or 0)
    failed = {}
    try:
        if a.offline:
            data = read_dir(a.offline)
            if a.symbols:
                data = dict((s, d) for s, d in data.items() if s in [x.upper() for x in a.symbols])
        else:
            if a.symbols:
                syms = [s.upper() for s in a.symbols]
            elif a.top:
                syms = [r["symbol"] for r in E.universe()[:a.top]]
            else:
                syms = list(cfg.get("same_day_list") or [])
                if not syms:
                    say("Your T+0 list in %s is empty: name stocks, or use --top 100." % a.config)
                    return 1
            if a.save:
                os.makedirs(a.save, exist_ok=True)
            say("Reading about 90 sessions of 5-minute bars for %d stocks (a few minutes)..." % len(syms))
            data, failed = fetch(syms, a.save)
    except E.EGXDataError as e:
        say("Could not read the market data: %s" % e)
        return 1
    if not data:
        say("No data to test.")
        return 1
    res = backtest(data, fee, spread_pct=a.spread_pct)
    say("\n".join(report(res, failed, a.show)))
    if a.write:
        d = os.path.dirname(a.write)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump({"counts": res["counts"], "first": res["first"], "last": res["last"], "fee_pct": fee,
                       "failed": failed, "trades": res["rows"]}, fh, indent=1)
        say("Wrote %s" % a.write)
    return 0


if __name__ == "__main__":
    sys.exit(main())
