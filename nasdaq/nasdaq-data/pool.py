#!/usr/bin/env python3
"""The pool and who is in play: shared by nasdaq-scanner (scan.py premarket and sip)
and day.py, so the stocks you are shown are the stocks the rule trades.

  pool_rows      the most traded NASDAQ stocks over min_price, from TradingView's
                 screener (one request), with their pre-market numbers and next
                 earnings date
  premarket      the pre-market movers among them (gap and volume before 09:30)
  earnings_map   {SYMBOL: "YYYY-MM-DD HH:MM"} New York time of the next report
  history        5-minute bars (enough sessions for the relative volume) and daily
                 bars for a list of tickers, or the same from saved files
  rank           the rule's candidates on one day (rule.candidate), the in-play
                 list (rule.in_play) and each one's levels (rule.levels)

Every failure names the ticker and the reason; a ticker is never dropped silently.
"""

import datetime
import json
import os

import us_data as E
import rule as R

POOL = 300                   # the backtest's pool: the 300 most traded NASDAQ stocks
SESSIONS = R.DEFAULTS["rvol_days"] + 2
DAILY_BARS = 40


class PoolError(Exception):
    pass


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def pool_rows(cfg=None, limit=POOL, rows=None):
    """The pool, most traded first: common stocks (and depositary receipts) on the config's exchanges over
    min_price. rows = saved screener rows (parse_scan output) instead of the network."""
    cfg = cfg or {}
    min_price = float(cfg.get("min_price") or R.DEFAULTS["min_price"])
    exchanges = tuple(cfg.get("exchanges") or E.EXCHANGES)
    if rows is None:
        try:
            rows = E.universe(exchanges=exchanges, limit=max(limit * 2, 600), min_price=min_price)
        except E.USDataError as e:
            raise PoolError(str(e))
    out = []
    blocked = {str(b).upper() for b in cfg.get("blocked") or []}
    for r in rows:
        if r.get("type") not in ("stock", "dr", None) or r.get("exchange") not in exchanges + (None,):
            continue
        sym = E.norm_symbol(r.get("symbol") or "")
        if not sym or sym in blocked:
            continue
        if (_f(r.get("close")) or 0) < min_price:
            continue
        out.append(dict(r, symbol=sym))
    out.sort(key=lambda r: (-(_f(r.get("Value.Traded")) or 0), r["symbol"]))
    return out[:limit]


def earnings_map(rows):
    """{SYMBOL: "YYYY-MM-DD HH:MM"} in New York time, from the screener's next earnings date."""
    out = {}
    for r in rows:
        ts = r.get("earnings_release_next_date")
        if isinstance(ts, (int, float)) and ts > 0:
            out[r["symbol"]] = E.et_of_ts(int(ts)).strftime("%Y-%m-%d %H:%M")
    return out


def earnings_today(emap, day):
    """The symbols that report between `day` 00:00 and the next session's open (New York time)."""
    start = datetime.datetime.combine(day, datetime.time(0, 0))
    end = datetime.datetime.combine(E.add_trading_days(day, 1), E.REG_OPEN)
    out = {}
    for s, w in (emap or {}).items():
        try:
            when = datetime.datetime.strptime(str(w)[:16], "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if start <= when < end:
            out[s] = "reports %s ET" % when.strftime("%a %H:%M")
    return out


def premarket(rows, min_gap=2.0, min_volume=50000):
    """The pre-market movers: |premarket_gap| >= min_gap % on at least min_volume shares before the open.
    Biggest dollar volume before the open first."""
    out = []
    for r in rows:
        gap = _f(r.get("premarket_gap"))
        vol = _f(r.get("premarket_volume"))
        if gap is None or vol is None or abs(gap) < min_gap or vol < min_volume:
            continue
        px = _f(r.get("premarket_close")) or _f(r.get("close")) or 0
        out.append({"symbol": r["symbol"], "name": " ".join(str(r.get("description") or "").split())[:40],
                    "premarket_gap": round(gap, 2), "premarket_volume": int(vol),
                    "premarket_price": round(px, 4 if px < 1 else 2),
                    "premarket_dollars": int(vol * px), "rvol_10d": _f(r.get("relative_volume_10d_calc")),
                    "atr": _f(r.get("ATR")), "float": _f(r.get("float_shares_outstanding")),
                    "sector": r.get("sector")})
    out.sort(key=lambda x: (-x["premarket_dollars"], x["symbol"]))
    return out


def save_earnings(path, emap, now_utc):
    if not emap:
        return
    old = E.read_json(path, {}) or {}
    cur = dict(old.get("earnings") or {})
    cur.update(emap)
    E.write_json(path, {"created_by": "nasdaq-scanner", "as_of": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "note": "Next earnings report, New York time (TradingView's screener).",
                        "earnings": cur})


# ---------------------------------------------------------------- bars

def read_saved(folder):
    """A folder with 5m/ and 1d/ chart files (backtest.py --save writes it) -> ({sym: bars}, {sym: bars})."""
    def load(sub):
        out = {}
        d = os.path.join(folder, sub)
        if not os.path.isdir(d):
            return out
        for name in sorted(os.listdir(d)):
            if name.endswith((".json", ".json.gz")):
                bars, meta = E.bars_of_chart(json.loads(E.read_text(os.path.join(d, name))))
                out[E.norm_symbol(meta.get("symbol") or name.split(".")[0])] = bars
        return out
    if not os.path.isdir(folder):
        raise PoolError("no folder %s (it wants 5m/ and 1d/ chart files)" % folder)
    return load("5m"), load("1d")


def history(symbols, sessions=SESSIONS, offline=None, progress=None):
    """5-minute bars for `sessions` sessions (today's included) and daily bars, for each ticker.
    -> (intraday, daily, failed) with failed = {SYMBOL: reason}."""
    if offline:
        intraday, daily = read_saved(offline)
        failed = {}
        for s in symbols:
            if s not in intraday:
                failed[s] = "no 5-minute file in %s/5m" % offline
        return ({s: intraday[s] for s in symbols if s in intraday},
                {s: daily[s] for s in symbols if s in daily}, failed)
    n = E.bars_for_days("5m", sessions)
    r5 = E.chart_many(symbols, "5m", n, progress=progress)
    r1 = E.chart_many(sorted(r5["ok"]), "1d", DAILY_BARS)
    failed = dict(r5["errors"])
    for s, e in r1["errors"].items():
        failed[s] = "daily bars: %s" % e
    return ({s: ser["bars"] for s, ser in r5["ok"].items()},
            {s: ser["bars"] for s, ser in r1["ok"].items()}, failed)


def closed_only(bars, now_utc, step=300):
    """Bars that have closed by now_utc (a bar counts once start + 5 minutes <= now)."""
    cut = E.ts_of(now_utc)
    return [b for b in bars if b["t"] + step <= cut]


def rank(intraday, daily, day, st, earnings=None, now_utc=None):
    """The rule on one day for every ticker. -> (candidates, in_play, skipped)
    candidates: every rule.candidate() (with "why_not" for the ones that do not qualify)
    in_play:    the top_n by RVOL, each with its "levels" (entry, stop, target, risk)
    skipped:    {SYMBOL: reason} for tickers with no complete range today"""
    cands, skipped = [], {}
    n = st["range_minutes"] // R.STEP
    for sym in sorted(intraday):
        bars = intraday[sym]
        if now_utc is not None:
            bars = closed_only(bars, now_utc)
        days = R.day_slots(bars)
        if day not in days or any(i not in days[day] for i in range(n)):
            skipped[sym] = "no complete %d-minute range on %s" % (st["range_minutes"], day.isoformat())
            continue
        ctx = R.daily_context([b for b in daily.get(sym, []) if E.et_of_ts(b["t"]).date() < day])
        c = R.candidate(sym, days, day, ctx, st, earnings)
        if c is not None:
            cands.append(c)
    top = R.in_play(cands, st)
    for c in top:
        try:
            c["levels"] = R.levels(c, st)
        except R.RuleError as e:
            c["levels"] = None
            c["why_not"] = str(e)
    return cands, [c for c in top if c.get("levels")], skipped
