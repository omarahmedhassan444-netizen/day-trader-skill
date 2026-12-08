#!/usr/bin/env python3
"""Entry Timer for nasdaq-entry: tells you when and where to get into a NASDAQ
stock, long side only. It never places an order: you enter it yourself in your
broker app.

    python3 entry.py check NVDA                           # the day's rule: Stocks in Play buy stop
    python3 entry.py check NVDA --now "2026-12-07 09:36" --offline data/
    python3 entry.py check NVDA --setup orb               # close above the opening-range high
    python3 entry.py check NVDA --setup level --level 180.50
    python3 entry.py watch NVDA                           # from the open until it fills or expires
    python3 entry.py watchlist                            # every stock in trader-us/watchlist.json

Setups (longs only):
  sip    Stocks in Play, the rule day.py trades and backtest.py tests
         (nasdaq-data/rule.py). The opening range is the 09:30 five-minute bar.
         At 09:35 you place ONE order before the move: a BUY STOP one cent over
         the range high, with its stop one cent under the range low and its
         target at 3R (3 times the risk). The broker fills it if the price gets
         there; you do not have to catch the moment. The stock must be in play:
         the range's volume at least 1.0x its average over the last 14
         sessions (RVOL), a green range (close over open), a price over $5, a
         20-day dollar volume over $20 million and a 14-day ATR over $0.50.
         (day.py keeps the top 20 by RVOL; /nasdaq-scanner sip ranks them.)
  orb    a COMPLETED bar after the range that CLOSES over the range high
         (--or-minutes, default 5). A wick over the high is not a trigger.
  level  the first completed bar that closes over --level (a 20-day high from
         /nasdaq-scanner, for example).
  --min-volume-x X (orb, level): the trigger bar also needs X times the
         average volume of the range bars.

Statuses:
  sip    waiting (not open, or the range is forming), ready (place the buy
         stop now: it is live until no_entries_after, 22:30 Cairo = 15:30 ET),
         triggered (the price reached the buy stop: filled if yours was in),
         skip (not in play today, with the reason), expired (no fill by 22:30
         Cairo: cancel it), no-data.
  orb, level  waiting, get-ready (the last close is within --near-pct, 1%,
         of the level: open your broker app), triggered, expired, no-data.

The 5-minute warning. sip gives it by design: the heads-up comes when the
range starts forming at the open (16:30 Cairo = 09:30 ET) and the action (one
buy stop) comes 5 minutes later (16:35 Cairo = 09:35 ET); the
fill itself needs nothing from you. If the price already went through the buy
stop before you placed it, you missed it: LATE, skip it, never chase. For orb
and level, a trigger with no GET READY at least 5 minutes before it is LATE.

Every time prints in Cairo time, New York (ET) in brackets where you act on it:
"22:30 Cairo (15:30 ET)". Cairo is 7 hours ahead of New York, 6 in a few weeks
of spring and autumn (us_data.py calendar lists them); the tools know which.
--now and --until take New York time, or Cairo time with the word Cairo
("16:36 Cairo"). trader-us/config.json (optional, New York times, the
market's clock): no_entries_before (09:35), no_entries_after (15:30); the
rule's keys (min_rvol, top_n, target_r, ...) as rule.py reads them. On an
early-close day (13:00 New York, 20:00 Cairo) the cutoffs move up with the close.
The JSON files keep New York times; only what you read is converted.

Data: TradingView through nasdaq-data/us_data.py, real-time for US stocks
(Cboe One). Still check your broker's quote before you act. --offline PATH
reads saved chart JSON instead: a file, a folder of <TICKER>.json, or a folder
with 5m/ and 1d/ subfolders (the layout backtest.py --save writes). Without
--now, an offline file is read as of its own last bar.

Exit codes: check 0 = triggered (orb, level) or ready / triggered (sip), 1 =
anything else or an error. watch 0 on a trigger (or a sip fill), 1 otherwise.
watchlist 0 when at least one stock is ready or triggered.

Not financial advice.
"""

import argparse
import datetime
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "nasdaq-data"))
import us_data as E  # noqa: E402
import rule as R  # noqa: E402

PAUSE = 0.5      # seconds between symbols in a watchlist
GRACE = 2        # seconds after a bar closes before watch asks for it
SETTLE = 60      # seconds a closed bar may wait for the feed to catch up
INTERVALS = {"1m": 60, "5m": 300}
DEFAULTS = {"no_entries_before": "09:35", "no_entries_after": "15:30"}
NEAR_PCT = 1.0   # orb, level: get-ready when the last close is within this % of the level
CHASE_PCT = 0.3  # sip: the price this close under the buy stop leaves no time to place it
LEAD_MIN = 5     # minutes of warning the trader wants before acting
DAILY_BARS = 40
OPEN = E.REG_OPEN
CLOSE = E.REG_CLOSE
px = E.px


class EntryError(Exception):
    pass


# ---------------------------------------------------------------- time

to_local = E.to_et
local_to_utc = E.et_to_utc
utc_now = E.utc_now
utc_of = E.utc_of
ts_of = E.ts_of


def iso(utc):
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_now(text):
    """--now -> naive UTC. "2026-12-07 09:36" (or just "09:36" for today) is New York time,
    "2026-12-07 16:36 Cairo" is Cairo time, ...Z or an offset is absolute. Empty: the real clock."""
    if not text:
        return E.utc_now()
    try:
        return E.parse_clock(text)
    except ValueError as e:
        raise EntryError("--now %s" % e)


def parse_hhmm(text, what, day=None):
    """"15:30" (New York) or "22:30 Cairo" (converted on `day`, default today) -> an ET time."""
    try:
        return E.parse_hhmm_et(text, day)
    except ValueError as e:
        raise EntryError("%s %s" % (what, e))


def hm(t):
    """09:35: the files' wall-clock form (24-hour ET)."""
    return "%02d:%02d" % (t.hour, t.minute)


def short(x, day=None):
    """An ET datetime (or a time on `day`) -> "16:35 Cairo": the clock you read."""
    if isinstance(x, datetime.time):
        x = datetime.datetime.combine(day or to_local(utc_now()).date(), x)
    return E.et_to_cairo(x).strftime("%H:%M ") + E.CAIRO


ampm = short


def yours(local_et):
    """"16:35 Cairo (09:35 ET)" for an ET datetime."""
    return E.cairo_et(local_to_utc(local_et))


def cz(res, hhmm):
    """A result's stored ET "HH:MM" -> "16:35 Cairo"."""
    if not hhmm:
        return "-"
    return short(E._et_datetime(hhmm, datetime.date.fromisoformat(res["date"])))


def cp(res, hhmm):
    """A result's stored ET "HH:MM" -> "22:30 Cairo (15:30 ET)"."""
    if not hhmm:
        return "-"
    return E.et_clock(hhmm, datetime.date.fromisoformat(res["date"]))


def stamp(local_et, seconds=False):
    """The watch log's time for an ET datetime: "16:35 Cairo"."""
    return E.et_to_cairo(local_et).strftime("%H:%M:%S " if seconds else "%H:%M ") + E.CAIRO


def trading_day(d):
    """(is_trading_day, reason): Monday to Friday, minus NYSE/NASDAQ holidays."""
    return E.trading_day(d)


def session(d):
    """(open_time, close_time) in ET, or None if closed all day."""
    return E.session(d)


def next_open(d):
    return E.next_open(d)


# ---------------------------------------------------------------- data

def parse_chart(text, sym):
    """Chart JSON (us_data's layout) -> {symbol, meta, bars, prev_close, data_time, delay}."""
    try:
        data = json.loads(text)
        res = data["chart"]["result"]
    except (ValueError, KeyError, TypeError):
        raise EntryError("the chart data for %s is not in the expected shape" % sym)
    if not res:
        err = (data.get("chart") or {}).get("error") or {}
        raise EntryError("no data for %s: %s" % (sym, err.get("description") or "unknown ticker"))
    r = res[0] or {}
    meta = r.get("meta") or {}
    q = ((r.get("indicators") or {}).get("quote") or [{}])[0] or {}

    def at(key, i):
        arr = q.get(key) or []
        return arr[i] if i < len(arr) else None

    bars = []
    for i, t in enumerate(r.get("timestamp") or []):
        c = at("close", i)
        if t is None or c is None:
            continue
        o, h, lo = at("open", i), at("high", i), at("low", i)
        bars.append({"t": int(t), "o": float(c if o is None else o), "h": float(c if h is None else h),
                     "l": float(c if lo is None else lo), "c": float(c), "v": int(at("volume", i) or 0)})
    return {"symbol": E.norm_symbol(meta.get("symbol") or sym), "meta": meta, "bars": bars,
            "prev_close": meta.get("previousClose") or meta.get("chartPreviousClose"),
            "data_time": meta.get("regularMarketTime"), "delay": meta.get("delaySeconds")}


def read_text(path):
    return E.read_text(path)


def offline_file(path, sym, sub="5m"):
    """A saved chart: the file itself, PATH/<TICKER>.json(.gz), or PATH/<sub>/<TICKER>.json(.gz)."""
    if os.path.isdir(path):
        for d in (os.path.join(path, sub), path):
            for name in (sym + ".json", sym + ".json.gz"):
                p = os.path.join(d, name)
                if os.path.exists(p):
                    return p
        raise EntryError("no offline file for %s in %s (want %s.json or %s/%s.json)" % (sym, path, sym, sub, sym))
    if not os.path.exists(path):
        raise EntryError("no offline file %s" % path)
    return path


def sessions_back(day, today):
    """How many sessions from `day` to `today`."""
    n, d = 0, day
    while d < today:
        if session(d):
            n += 1
        d += datetime.timedelta(days=1)
    return n


def fetch_text(sym, interval, day, today, extra_days=0):
    """Live chart JSON from TradingView (us_data). One attempt."""
    back = sessions_back(day, today) + extra_days
    n = E.bars_for_days(interval, back + 1)
    if n >= E.MAX_BARS and back > extra_days:
        raise EntryError("TradingView keeps about %d %s bars (%s is too far back)" % (E.MAX_BARS, interval, day))
    try:
        return E.chart_text(sym, interval, n)
    except E.USDataError as e:
        raise EntryError(str(e))


def get_chart(sym, interval, day=None, offline=None, today=None, extra_days=0):
    """Bars for one ticker, from TradingView or a saved file."""
    sym = E.norm_symbol(sym)
    if offline:
        f = offline_file(offline, sym, interval)
        try:
            text = read_text(f)
        except (OSError, ValueError) as e:
            raise EntryError("could not read %s: %s" % (f, e))
    else:
        today = today or to_local(utc_now()).date()
        text = fetch_text(sym, interval, day or today, today, extra_days)
    ch = parse_chart(text, sym)
    if ch["symbol"] != sym:
        raise EntryError("the chart file holds %s, not %s" % (ch["symbol"], sym))
    gran = ch["meta"].get("dataGranularity")
    if gran and gran != interval:
        raise EntryError("%s has %s bars, not %s: use --interval %s" % (sym, gran, interval, gran))
    return ch


def get_daily(sym, offline=None, path=None):
    """Daily bars for the rule's pool filters (ATR, dollar volume, the last close), or None with a reason."""
    sym = E.norm_symbol(sym)
    try:
        if path or offline:
            src = path or offline
            if not os.path.isdir(src) and path is None:
                return None, "no daily bars (give --daily FILE or an --offline folder with 1d/)"
            f = offline_file(src, sym, "1d") if os.path.isdir(src) else src
            if os.path.isdir(src) and os.path.dirname(f) != os.path.join(src, "1d"):
                return None, "no daily bars in %s/1d" % src
            doc = json.loads(read_text(f))
        else:
            doc = E.to_chart_json(E.chart_one(sym, "1d", DAILY_BARS))
        bars, meta = E.bars_of_chart(doc)
    except (EntryError, E.USDataError, OSError, ValueError, KeyError, IndexError, TypeError) as e:
        return None, "no daily bars (%s)" % e
    if meta.get("dataGranularity") not in (None, "1d"):
        return None, "the daily file holds %s bars" % meta.get("dataGranularity")
    return bars, None


# ---------------------------------------------------------------- config

def read_config(path):
    """(cfg, raw): the entry window plus the whole file (the rule reads its own keys from it)."""
    cfg, raw = dict(DEFAULTS), {}
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)
        except ValueError as e:
            raise EntryError("%s is not valid JSON: %s" % (path, e))
        for k in DEFAULTS:
            if raw.get(k):
                cfg[k] = raw[k]
    for k in DEFAULTS:
        parse_hhmm(cfg[k], k)
    cfg["_raw"] = raw
    return cfg


def r2(x):
    return None if x is None else round(float(x), 2) + 0.0   # + 0.0 turns -0.0 into 0.0


def r4(x):
    return None if x is None else round(float(x), 4) + 0.0


def early_cutoff(day, t, close_dt):
    """A cutoff on an early-close day moves up with the close: 15:30 (30 minutes before a 16:00 close)
    becomes 12:30 before a 13:00 close. A cutoff that is already before the early close stays."""
    at = datetime.datetime.combine(day, t)
    if at < close_dt:
        return at
    moved = at - (datetime.datetime.combine(day, CLOSE) - close_dt)
    return moved if moved.time() > OPEN else close_dt


def _base(chart, now_utc, setup, interval, or_minutes, min_volume_x=None):
    local = to_local(now_utc)
    day = local.date()
    res = {"symbol": chart["symbol"], "setup": setup, "side": "buy", "date": day.isoformat(),
           "interval": interval, "or_minutes": or_minutes, "now": local.strftime("%Y-%m-%d %H:%M:%S"),
           "now_cairo": E.to_cairo(now_utc).strftime("%Y-%m-%d %H:%M:%S"), "status": "waiting", "phase": "", "reason": "",
           "opening_range": None, "level": None, "trigger": None, "last": None, "forming": None,
           "min_volume_x": min_volume_x, "prev_close": chart.get("prev_close"),
           "calendar_known": E.calendar_known(day), "delay": chart.get("delay"), "_bars": []}
    dt = chart.get("data_time")
    res["data_time"] = to_local(utc_of(dt)).strftime("%Y-%m-%d %H:%M:%S") if dt else None
    return res, local, day


def _closed_bars(chart, res, day, open_dt, close_dt, step, now_utc):
    """Session bars on the grid, split into closed ones (counted) and the one still forming."""
    dt = chart.get("data_time")
    local = to_local(now_utc)
    by_slot = {}
    for b in chart["bars"]:
        if b["t"] % step:
            continue                       # an off-grid tick is not a bar
        et = to_local(utc_of(b["t"]))
        if et.date() != day or not (open_dt <= et < close_dt):
            continue
        slot = int((et - open_dt).total_seconds()) // step
        by_slot[slot] = dict(b, et=et, end=et + datetime.timedelta(seconds=step), slot=slot)
    bars, pending, forming = [], None, None
    now_ts = ts_of(now_utc)
    top = max(by_slot) if by_slot else -1
    for slot in sorted(by_slot):
        b = by_slot[slot]
        end_ts = b["t"] + step
        if end_ts <= now_ts:
            # Closed by the clock. It counts once the feed has caught up: its last trade is at or
            # after the close, a later bar exists, or a minute has passed.
            if dt is None or dt >= end_ts or slot < top or now_ts >= end_ts + SETTLE:
                bars.append(b)
            else:
                pending = b
                res["forming"] = {"bar_start": hm(b["et"]), "closes": hm(b["end"]), "price": r4(b["c"])}
                res["lag_note"] = ("the feed's last trade is %s, before the %s bar's close: it counts once the feed "
                                   "catches up (a minute at most)" % (stamp(to_local(utc_of(dt)), seconds=True),
                                                                       short(b["et"])))
        elif b["et"] <= local:
            forming = b
            res["forming"] = {"bar_start": hm(b["et"]), "closes": hm(b["end"]), "price": r4(b["c"])}
    return bars, pending, forming


# ---------------------------------------------------------------- orb and level (close confirmation)

def evaluate(chart, now_utc, setup="orb", or_minutes=5, interval="5m", level=None,
             min_volume_x=None, cfg=None, near_pct=NEAR_PCT, daily=None, rule_cfg=None):
    """Pure function: the setup's status at now_utc from one session's bars."""
    if setup == "sip":
        return evaluate_sip(chart, now_utc, cfg=cfg, daily=daily, rule_cfg=rule_cfg)
    cfg = cfg or dict(DEFAULTS)
    if interval not in INTERVALS:
        raise EntryError("--interval is 5m or 1m")
    step = INTERVALS[interval]
    if or_minutes <= 0 or (or_minutes * 60) % step:
        raise EntryError("--or-minutes must be a whole number of %s bars" % interval)
    if setup not in ("orb", "level"):
        raise EntryError("--setup is sip, orb or level")
    if setup == "level" and level is None:
        raise EntryError("--setup level needs --level PRICE in dollars (for example a 20-day high)")
    n_or = or_minutes * 60 // step
    res, local, day = _base(chart, now_utc, setup, interval, or_minutes, min_volume_x)
    ok, why = trading_day(day)
    if not ok:
        res.update(status="no-data", phase="closed", reason="the US market is closed today (%s)" % why,
                   next_open=next_open(day))
        return res
    o, c = session(day)
    open_dt = datetime.datetime.combine(day, o)
    close_dt = datetime.datetime.combine(day, c)
    early = c != CLOSE
    before = datetime.datetime.combine(day, parse_hhmm(cfg["no_entries_before"], "no_entries_before"))
    cutoff = early_cutoff(day, parse_hhmm(cfg["no_entries_after"], "no_entries_after"), close_dt)
    or_end = open_dt + datetime.timedelta(minutes=or_minutes)
    res.update(opens=hm(o), closes=hm(c), early_close=("early close at %s" % hm(c)) if early else None,
               no_entries_before=hm(before), no_entries_after=hm(cutoff))
    bars, pending, _ = _closed_bars(chart, res, day, open_dt, close_dt, step, now_utc)
    res["_bars"] = bars
    res["bars_closed"] = len(bars)
    if local < open_dt:
        res.update(phase="pre-open", reason="the market opens at %s%s" % (short(o, day),
                   " and the %d-minute range is set at %s" % (or_minutes, short(or_end)) if setup == "orb" else ""))
        return res

    or_bars = [b for b in bars if b["slot"] < n_or]
    avg_vol = (sum(b["v"] for b in or_bars) / float(len(or_bars))) if or_bars else None
    if or_bars:
        res["opening_range"] = {"high": r4(max(b["h"] for b in or_bars)), "low": r4(min(b["l"] for b in or_bars)),
                                "minutes": or_minutes, "bars": len(or_bars), "of": n_or,
                                "complete": local >= or_end, "avg_volume": int(round(avg_vol))}
    if setup == "orb":
        if local < or_end:
            res.update(phase="forming", reason="%d of %d range bars closed; the range is set at %s" % (
                len(or_bars), n_or, short(or_end)))
            return res
        if not or_bars:
            res.update(status="no-data", phase="open", reason="TradingView sent no bars for the opening range")
            return res
        lvl = max(b["h"] for b in or_bars)
    else:
        lvl = float(level)
    res["level"] = r4(lvl)

    first_slot = n_or if setup == "orb" else 0
    trig, thin = None, []
    for b in bars:
        if b["slot"] < first_slot or b["end"] < before or b["end"] > cutoff:
            continue
        if b["c"] > lvl:
            vx = (b["v"] / avg_vol) if avg_vol else None
            if min_volume_x and (vx is None or vx < min_volume_x):
                thin.append(b)
                continue
            trig = b
            break
    last = bars[-1] if bars else None
    if last:
        res["last"] = {"bar_start": hm(last["et"]), "close": r4(last["c"]),
                       "vs_level_pct": r2(100.0 * (last["c"] / lvl - 1))}
    if trig:
        vx = (trig["v"] / avg_vol) if avg_vol else None
        res.update(status="triggered", phase="open" if local < close_dt else "after-close",
                   reason="the %s bar closed over %s" % (short(trig["et"]), "the range high" if setup == "orb" else "the level"))
        res["trigger"] = {"time": hm(trig["end"]), "close_time": hm(trig["end"]), "bar_start": hm(trig["et"]),
                          "bar_index": trig["slot"], "price": r4(trig["c"]), "close": trig["c"],
                          "volume": trig["v"], "volume_x": r2(vx), "pct_over": r2(100.0 * (trig["c"] / lvl - 1))}
        res["minutes_since"] = int((local - trig["end"]).total_seconds() // 60)
        res["late"] = res["minutes_since"] > step // 60
        dt = chart.get("data_time")
        if dt and utc_of(dt) < local_to_utc(trig["end"]):
            res["data_note"] = ("the feed's last trade is %s, before this bar closed: its close can still move a cent or two"
                                % stamp(to_local(utc_of(dt)), seconds=True))
        return res
    if not bars:
        res.update(status="no-data", phase="open", reason="TradingView sent no bars for %s yet" % day.isoformat())
        return res
    what = "close over the range high %s" % px(lvl) if setup == "orb" else "close over %s" % px(lvl)
    if local >= cutoff and not (pending and pending["end"] <= cutoff):
        res.update(status="expired", phase="after-close" if local >= close_dt else "after-cutoff",
                   reason="no %s by %s, the last time for a new entry%s" % (
                       what, short(cutoff, day), (" (early close today at %s)" % short(c, day)) if early else ""))
        return res
    res["phase"] = "open"
    if last["c"] > lvl and last in thin:
        res["reason"] = "the %s bar closed over at %s but on %.2fx the range's volume, under your %.2fx" % (
            short(last["et"]), px(last["c"]), last["v"] / avg_vol if avg_vol else 0, min_volume_x)
    elif last["c"] > lvl and last["end"] < before:
        res["reason"] = "the %s bar closed over at %s, but no entries before %s (config)" % (
            short(last["et"]), px(last["c"]), short(before))
    else:
        gap = lvl - last["c"]
        res["reason"] = "last close %s (%s bar), %s %s %s (%+.2f%%)" % (
            px(last["c"]), short(last["et"]), E.money(abs(gap)), "under" if gap >= 0 else "over",
            "the range high %s" % px(lvl) if setup == "orb" else "the level %s" % px(lvl),
            100.0 * (last["c"] / lvl - 1))
        if near_pct and 0 <= gap <= lvl * near_pct / 100.0:
            res["status"] = "get-ready"
            res["get_ready"] = {"level": r4(lvl), "last": r4(last["c"]), "gap_pct": r2(100.0 * gap / lvl),
                                "near_pct": near_pct, "bar_start": hm(last["et"])}
    return res


# ---------------------------------------------------------------- sip: the rule's buy stop

def evaluate_sip(chart, now_utc, cfg=None, daily=None, rule_cfg=None, daily_note=None):
    """Pure function: the Stocks in Play buy stop at now_utc. chart = 5-minute bars with at least
    10 earlier sessions (for the relative volume); daily = daily bars (None: the pool filters on
    ATR and dollar volume are not checked, and the result says so)."""
    cfg = cfg or dict(DEFAULTS)
    raw = dict(rule_cfg or {})
    for k in DEFAULTS:
        raw[k] = cfg.get(k, DEFAULTS[k])
    st = R.settings(raw)
    if daily is None:
        st["min_dollar_volume"], st["min_atr"] = 0, 0
    n_or = st["range_minutes"] // R.STEP
    step = 300
    res, local, day = _base(chart, now_utc, "sip", "5m", st["range_minutes"])
    res.update(rule={k: st[k] for k in ("min_rvol", "top_n", "stop_rule", "target_r", "min_price",
                                        "min_dollar_volume", "min_atr", "rvol_days")},
               order=None, candidate=None, outcome=None, pool_checked=daily is not None,
               daily_note=daily_note)
    ok, why = trading_day(day)
    if not ok:
        res.update(status="no-data", phase="closed", reason="the US market is closed today (%s)" % why,
                   next_open=next_open(day))
        return res
    o, c = session(day)
    open_dt = datetime.datetime.combine(day, o)
    close_dt = datetime.datetime.combine(day, c)
    first, last_entry, flat_slot = R.slots_for(day, st)
    or_end = open_dt + datetime.timedelta(minutes=st["range_minutes"])
    cutoff = open_dt + datetime.timedelta(minutes=R.STEP * (last_entry + 1))
    flat_at = open_dt + datetime.timedelta(minutes=R.STEP * (flat_slot + 1))
    res.update(opens=hm(o), closes=hm(c), early_close=("early close at %s" % hm(c)) if c != CLOSE else None,
               no_entries_before=hm(or_end), no_entries_after=hm(cutoff), flat_by=hm(flat_at))
    bars, pending, forming = _closed_bars(chart, res, day, open_dt, close_dt, step, now_utc)
    res["_bars"] = bars
    res["bars_closed"] = len(bars)
    if local < open_dt:
        res.update(phase="pre-open", reason="the market opens at %s; the %d-minute range is set at %s, when you "
                   "place one buy stop" % (short(o, day), st["range_minutes"], short(or_end)))
        return res
    closed = {b["slot"]: b for b in bars}
    if any(i not in closed for i in range(n_or)):
        if local < or_end + datetime.timedelta(seconds=SETTLE):
            res.update(phase="forming", reason="the range is set at %s (%d of %d range bars closed)" % (
                short(or_end), sum(1 for i in range(n_or) if i in closed), n_or))
        else:
            res.update(status="no-data", phase="open", reason="TradingView sent no %s bar for %s" % (
                short(open_dt), day.isoformat()))
        return res

    # the stock's history: every earlier session's slots, plus today's closed bars
    days = R.day_slots([b for b in chart["bars"] if to_local(utc_of(b["t"])).date() < day])
    days[day] = closed
    ctx = R.daily_context(daily) if daily else {}
    cand = R.candidate(res["symbol"], days, day, ctx, st)
    if cand["prev_close"] is None and chart.get("prev_close"):
        cand["prev_close"] = chart["prev_close"]
        cand["gap_pct"] = round((cand["range"]["open"] / chart["prev_close"] - 1) * 100, 2)
    orr = cand["range"]
    res["opening_range"] = {"high": r4(orr["high"]), "low": r4(orr["low"]), "open": r4(orr["open"]),
                            "close": r4(orr["close"]), "volume": orr["volume"], "minutes": st["range_minutes"],
                            "bars": n_or, "of": n_or, "complete": True, "green": cand["green"]}
    res["candidate"] = {"rvol": cand["rvol"], "gap_pct": cand.get("gap_pct"), "atr": r2(cand["atr"]),
                        "dollar_volume": cand["dollar_volume"], "prev_close": cand["prev_close"],
                        "why_not": cand["why_not"],
                        "history": len([d for d in days if d < day and 0 in days[d]])}
    if cand["why_not"]:
        res.update(status="skip", phase="open" if local < close_dt else "after-close",
                   reason="not in play today: %s" % cand["why_not"])
        return res
    try:
        lv = R.levels(cand, st)
    except R.RuleError as e:
        res.update(status="skip", phase="open", reason=str(e))
        return res
    lv["last_entry_slot"] = last_entry
    res["level"] = r4(lv["entry"])
    res["order"] = {"type": "buy stop", "trigger": lv["entry"], "stop": lv["stop"], "target": lv["target"],
                    "risk_per_share": lv["risk"], "risk_pct": lv["risk_pct"], "target_r": lv["target_r"],
                    "stop_label": lv["stop_label"], "good_until": hm(cutoff), "flat_by": hm(flat_at)}

    # the fill: any bar's high at the buy stop, including the bar still forming (the broker fills
    # on the touch, not on a close)
    top = max(closed) if closed else 0
    live = dict(closed)
    dt = chart.get("data_time")
    if dt is not None and dt <= ts_of(now_utc) + SETTLE:
        # live data: the forming bar's high so far is real. A saved file replayed at an earlier --now
        # holds the whole bar (its later high too), so there it waits for the bar to close.
        for b in (pending, forming):
            if b is not None and b["slot"] > top:
                live[b["slot"]] = b
    row = R.closed_row(live, max(live))
    sim = R.simulate(row, first, lv, flat_slot, 0.0, "worst")
    last_bar = row[-1]
    res["last"] = {"bar_start": hm(open_dt + datetime.timedelta(minutes=R.STEP * (len(row) - 1))),
                   "close": r4(last_bar["c"]), "vs_level_pct": r2(100.0 * (last_bar["c"] / lv["entry"] - 1))}
    if sim["status"] == "pending":
        if local >= cutoff:
            res.update(status="expired", phase="after-cutoff", reason="no fill by %s: cancel the buy stop" % short(cutoff))
            return res
        res.update(status="ready", phase="open",
                   reason="in play (RVOL %.2fx%s): a buy stop at %s is live until %s" % (
                       cand["rvol"], (", gap %+.2f%%" % cand["gap_pct"]) if cand.get("gap_pct") is not None else "",
                       px(lv["entry"]), short(cutoff)))
        gap = (lv["entry"] - last_bar["c"]) / lv["entry"] * 100
        res["chase"] = gap <= CHASE_PCT
        res["placed_by"] = hm(or_end)
        res["minutes_since_range"] = int((local - or_end).total_seconds() // 60)
        return res
    if sim["status"] == "no fill":
        res.update(status="expired", phase="after-cutoff" if local < close_dt else "after-close",
                   reason="the price never reached the buy stop %s by %s: cancel it" % (px(lv["entry"]), short(cutoff)))
        return res
    k = sim["fill_slot"]
    fill_start = open_dt + datetime.timedelta(minutes=R.STEP * k)
    fill_end = fill_start + datetime.timedelta(minutes=R.STEP)
    res.update(status="triggered", phase="open" if local < close_dt else "after-close",
               reason="the %s bar reached the buy stop %s" % (short(fill_start), px(lv["entry"])))
    res["trigger"] = {"time": hm(fill_end), "close_time": hm(fill_end), "bar_start": hm(fill_start), "bar_index": k,
                      "price": r4(sim["fill"]), "close": row[k]["c"], "volume": row[k]["v"], "volume_x": None,
                      "pct_over": r2(100.0 * (sim["fill"] / lv["entry"] - 1)), "gapped": sim["fill"] > lv["entry"]}
    res["minutes_since"] = max(0, int((local - fill_start).total_seconds() // 60))
    # a fill is late only for someone who had not placed the order before it: the buy stop was due at the
    # range's close, so a fill in the first 5 minutes after it left no time to act on a heads-up
    res["late"] = False
    res["outcome"] = {"status": sim["status"], "exit": sim["exit"], "R": sim["R"],
                      "exit_time": hm(open_dt + datetime.timedelta(minutes=R.STEP * (sim["exit_slot"] + 1)))
                      if sim["exit_slot"] is not None else None}
    return res


def public(res):
    """The result without the internal bar list, ready for JSON."""
    return {k: v for k, v in res.items() if not k.startswith("_")}


def entry_doc(res, now_utc):
    """trader-us/entry.json: what nasdaq-exit, nasdaq-budget and nasdaq-broker read."""
    t = res.get("trigger") or {}
    orr = res.get("opening_range")
    doc = {"created_by": "nasdaq-entry", "symbol": res["symbol"], "setup": res["setup"], "side": "buy",
           "date": res["date"], "status": res["status"], "time": t.get("time"), "bar_start": t.get("bar_start"),
           "bar_index": t.get("bar_index"), "price": t.get("price"), "level": res.get("level"),
           "interval": res["interval"],
           "opening_range": {"high": orr["high"], "low": orr["low"], "minutes": orr["minutes"]} if orr else None,
           "source": "tradingview", "delayed_seconds": res.get("delay"), "checked_at": iso(now_utc),
           "reason": res.get("reason")}
    if res["setup"] == "sip":
        doc["order"] = res.get("order")
        doc["candidate"] = res.get("candidate")
        doc["outcome"] = res.get("outcome")
    return doc


def write_json(path, doc):
    E.write_json(path, doc)


# ---------------------------------------------------------------- words

LABEL = {"triggered": "TRIGGERED", "get-ready": "GET READY", "waiting": "WAITING", "expired": "EXPIRED",
         "no-data": "NO DATA", "ready": "PLACE THE BUY STOP", "skip": "SKIP"}
PHASE_LABEL = {"pre-open": "NOT OPEN YET", "forming": "RANGE FORMING", "closed": "MARKET CLOSED"}
SHORT = {"pre-open": "not open", "forming": "forming", "closed": "closed"}


def delay_label(res):
    d = res.get("delay")
    if d is None:
        return "TradingView"
    return "TradingView, %s" % E.delay_note(d)


def setup_name(res):
    if res["setup"] == "sip":
        return "Stocks in Play buy stop (%d-minute range)" % res["or_minutes"]
    if res["setup"] == "orb":
        return "opening-range breakout (%d-minute range)" % res["or_minutes"]
    return "close over %s" % px(res["level"]) if res["level"] is not None else "close over a level"


def _head(res):
    when = datetime.datetime.strptime(res["now"], "%Y-%m-%d %H:%M:%S")
    bars = "5-minute" if res["interval"] == "5m" else "1-minute"
    head = "%s  %s %s  %s on %s bars (%s)" % (
        res["symbol"], E.et_to_cairo(when).strftime("%a %Y-%m-%d"), yours(when), setup_name(res), bars,
        delay_label(res))
    if res.get("data_time") and res["data_time"] <= res["now"] and res["data_time"][:10] == res["date"]:
        dtime = datetime.datetime.strptime(res["data_time"], "%Y-%m-%d %H:%M:%S")
        head += ", data to %s" % stamp(dtime, seconds=True)
    return head


def describe_sip(res):
    out = [_head(res)]
    orr = res.get("opening_range")
    cand = res.get("candidate") or {}
    if orr:
        out.append("Opening range %s to %s: high %s, low %s, %s (open %s, close %s), volume %s%s%s." % (
            cz(res, res["opens"]).split(" ")[0], cz(res, res["no_entries_before"]), px(orr["high"]), px(orr["low"]),
            "green" if orr.get("green") else "red", px(orr["open"]), px(orr["close"]), "{:,}".format(orr["volume"]),
            (", RVOL %.2fx its %d-session average" % (cand["rvol"], min(cand.get("history") or 0, res["rule"]["rvol_days"])))
            if cand.get("rvol") is not None else "",
            (", gap %+.2f%%" % cand["gap_pct"]) if cand.get("gap_pct") is not None else ""))
    st = res["status"]
    od = res.get("order") or {}
    if res["phase"] in PHASE_LABEL and st == "waiting":
        out.append("%s  %s." % (PHASE_LABEL[res["phase"]], res["reason"]))
        out.append("GET READY: open your broker app before %s. At that moment you place one BUY STOP one cent over "
                   "the range high, with its stop one cent under the range low, if the stock is in play. Nothing to "
                   "chase after that: the broker fills it if the price gets there." % (
                       cp(res, res.get("no_entries_before") or "09:35")))
    elif st == "skip":
        out.append("SKIP  %s. No order on %s today." % (res["reason"][0].upper() + res["reason"][1:], res["symbol"]))
    elif st == "ready":
        out.append("PLACE THE BUY STOP: buy %s, stop order at %s (one cent over the range high), day order, "
                   "good until %s." % (res["symbol"], px(od["trigger"]), cp(res, od["good_until"])))
        out.append("  Stop    %s  (%s)" % (px(od["stop"]), od["stop_label"]))
        if od.get("target"):
            out.append("  Target  %s  (%gR: %g times the %s risk a share, %.2f%% of the entry)" % (
                px(od["target"]), od["target_r"], od["target_r"], E.money(od["risk_per_share"]), od["risk_pct"]))
        else:
            out.append("  Target  none: out at %s" % cp(res, od["flat_by"]))
        out.append("  Flat by %s, win or lose. Next: entry.py check %s --write, then /nasdaq-exit (exit.py plan "
                   "--write), /nasdaq-budget (size.py --write), /nasdaq-risk and /nasdaq-broker for the ticket."
                   % (cp(res, od["flat_by"]), res["symbol"]))
        last = res.get("last") or {}
        if res.get("chase"):
            out.append("CAREFUL: the last price %s is only %.2f%% under the buy stop. Place it now or skip it; if the "
                       "price is over %s when you get to it, it is gone: never chase." % (
                           px(last.get("close")), -last.get("vs_level_pct", 0), px(od["trigger"])))
        elif last:
            out.append("Last price %s, %.2f%% under the buy stop." % (px(last["close"]), -last["vs_level_pct"]))
        if not res.get("pool_checked"):
            out.append("Note: %s, so the pool filters (ATR, dollar volume) were not checked." % (
                res.get("daily_note") or "no daily bars"))
    elif st == "triggered":
        t = res["trigger"]
        oc = res.get("outcome") or {}
        out.append("TRIGGERED: the price reached the buy stop %s in the %s bar (to %s); the fill is about %s%s." % (
            px(od["trigger"]), cz(res, t["bar_start"]), cp(res, t["time"]), px(t["price"]),
            " (it gapped over the stop price)" if t.get("gapped") else ""))
        out.append("If your buy stop was in, you are in: stop %s, target %s, out by %s. If it was not in, you "
                   "missed it: LATE, skip it, do not chase." % (px(od["stop"]), px(od.get("target")),
                                                                 cp(res, od["flat_by"])))
        if oc.get("status") == "loss":
            out.append("Since then: the stop %s was hit by %s (%+.2fR)." % (px(od["stop"]), cz(res, oc["exit_time"]),
                                                                            oc["R"]))
        elif oc.get("status") == "win":
            out.append("Since then: the target %s was hit by %s (%+.2fR)." % (px(od["target"]),
                                                                              cz(res, oc["exit_time"]), oc["R"]))
        elif oc.get("status") == "flat":
            out.append("Since then: flat at %s by %s (%+.2fR)." % (px(oc["exit"]), cz(res, oc["exit_time"]), oc["R"]))
        elif oc.get("status") == "open":
            out.append("Open: last %s (%+.2fR so far). /nasdaq-alerts watches the stop and target." % (
                px(oc["exit"]), oc["R"]))
        out.append("Nothing was placed.")
    elif st == "expired":
        out.append("EXPIRED  %s. Nothing was placed." % res["reason"])
    else:
        out.append("%s  %s." % (LABEL.get(st, st.upper()), res["reason"]))
        if res.get("next_open"):
            out.append("Next open: %s." % E.et_clock(res["next_open"], date=True))
    if res.get("lag_note") and st in ("waiting", "ready"):
        out.append(res["lag_note"] + ".")
    if res.get("early_close"):
        out.append("Early close today (%s): no new entries after %s, flat by %s." % (
            cp(res, res["closes"]), cp(res, res["no_entries_after"]), cp(res, res.get("flat_by"))))
    if not res.get("calendar_known"):
        out.append("The holiday list does not cover this date yet: run us_data.py calendar --refresh.")
    out.append(E.late_sentence(res.get("delay") or 0))
    return out


def describe(res):
    """Plain lines for a person."""
    if res["setup"] == "sip":
        return describe_sip(res)
    out = [_head(res)]
    orr = res.get("opening_range")
    if orr:
        start = E._et_datetime(res["opens"], datetime.date.fromisoformat(res["date"]))
        end = start + datetime.timedelta(minutes=orr["minutes"])
        out.append("Opening range %s to %s: high %s, low %s (%d of %d bars%s)." % (
            short(start).split(" ")[0], short(end), px(orr["high"]), px(orr["low"]), orr["bars"], orr["of"],
            "" if orr["complete"] else ", still forming"))
    label = PHASE_LABEL.get(res["phase"]) or LABEL.get(res["status"], res["status"].upper())
    t = res.get("trigger")
    if t:
        out.append("TRIGGERED %s at %s: the %s bar (bar %d) closed over %s %s (%+.2f%%%s)." % (
            cp(res, t["time"]), px(t["price"]), cz(res, t["bar_start"]), t["bar_index"],
            "the range high" if res["setup"] == "orb" else "the level", px(res["level"]), t["pct_over"],
            (", %.2fx the range's volume" % t["volume_x"]) if res.get("min_volume_x") and t.get("volume_x") else ""))
        step = INTERVALS[res["interval"]] // 60
        if res.get("late"):
            out.append("LATE: this trigger is %d minutes old. Skip it, or recheck the live price before you act." %
                       res.get("minutes_since", 0))
        if res.get("minutes_since", 0) > step and res.get("last"):
            out.append("That was %d minutes ago; the last close is %s (%s bar). A late entry is a different "
                       "trade: the price, the stop distance and the odds have moved." % (
                           res["minutes_since"], px(res["last"]["close"]), cz(res, res["last"]["bar_start"])))
        if res.get("data_note"):
            out.append(res["data_note"] + ".")
        if res.get("minutes_since", 0) > step:
            out.append("Nothing was placed.")
        else:
            out.append("This is the moment to get in, if you take the trade. Nothing was placed.")
        out.append("Next: set the stop and target BEFORE you buy: /nasdaq-exit "
                   "(exit.py plan --from trader-us/entry.json).")
    else:
        out.append("%s  %s." % (label, res["reason"]))
        g = res.get("get_ready")
        if g:
            out.append("GET READY: within %.2f%% of %s. Open your broker app and have the ticket ready; "
                       "it triggers on a %s CLOSE over %s. Draft: buy %s at about %s, "
                       "stop and size from /nasdaq-exit and /nasdaq-budget." % (
                           g["gap_pct"], px(g["level"]), "5-minute" if res["interval"] == "5m" else "1-minute",
                           px(g["level"]), res["symbol"], px(g["level"])))
        f = res.get("forming")
        if res.get("lag_note") and res["status"] in ("waiting", "get-ready"):
            out.append(res["lag_note"] + ".")
        elif f and res["status"] in ("waiting", "get-ready") and res["phase"] in ("open", "forming"):
            out.append("The %s bar is still forming (%s so far, closes %s); it does not count until it closes." % (
                cz(res, f["bar_start"]), px(f["price"]), cz(res, f["closes"])))
        if res["status"] == "expired":
            out.append("No entry on this setup today. Nothing was placed.")
        if res.get("next_open"):
            out.append("Next open: %s." % E.et_clock(res["next_open"], date=True))
    if res.get("early_close"):
        out.append("Early close today (%s): no new entries after %s." % (cp(res, res["closes"]),
                                                                         cp(res, res["no_entries_after"])))
    if not res.get("calendar_known"):
        out.append("The holiday list does not cover this date yet: run us_data.py calendar --refresh.")
    out.append(E.late_sentence(res.get("delay") or 0))
    return out


def bar_line(b, res):
    """One watch line for a bar that just closed."""
    start = short(b["et"])
    orr = res.get("opening_range") or {}
    lvl = res.get("level")
    t = res.get("trigger")
    n_or = orr.get("of") or 0
    if b["slot"] < n_or:
        seen = [x for x in res["_bars"] if x["slot"] <= b["slot"]]
        note = "range so far %s to %s" % (px(min(x["l"] for x in seen)), px(max(x["h"] for x in seen)))
        if b["slot"] == n_or - 1 and orr.get("high") is not None:
            note = "opening range set: high %s, low %s" % (px(orr["high"]), px(orr["low"]))
    elif t and t["bar_index"] == b["slot"]:
        if res["setup"] == "sip":
            note = "TRIGGERED: reached the buy stop %s" % px(lvl)
        else:
            note = "TRIGGERED: closed over %s (%+.2f%%). Get in now if you take it: %s, %s" % (
                px(lvl), t["pct_over"], cz(res, t["time"]), px(t["price"]))
    elif lvl is None:
        note = ""
    elif b["c"] > lvl:
        note = "over %s" % px(lvl)
        if res["setup"] == "level" or b["slot"] >= n_or:
            avg = orr.get("avg_volume")
            if res.get("min_volume_x") and avg:
                note += ", but volume %.2fx is under %.2fx" % (b["v"] / float(avg), res["min_volume_x"])
            elif res.get("no_entries_before") and b["end"] < datetime.datetime.combine(
                    b["et"].date(), parse_hhmm(res["no_entries_before"], "x")):
                note += ", but no entries before %s" % res["no_entries_before"]
    else:
        note = "%s under %s" % (E.money(lvl - b["c"]), px(lvl))
    return "%5s bar  closed %s  %s" % (start, px(b["c"]), note)


# ---------------------------------------------------------------- watch

class SimClock(object):
    """A clock that moves only when it sleeps: replays a day without waiting."""

    def __init__(self, start):
        self.t = start

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += datetime.timedelta(seconds=max(1, int(round(seconds))))


def _sleep(seconds):
    time.sleep(seconds)


def watch_loop(provider, clock, sleep, emit, opts, every=30, until=None, max_errors=5, on_trigger=None):
    """Poll bar by bar until a trigger (0), expiry, the close or --until (1).
    provider(now_utc) -> chart, clock() -> naive UTC, sleep(seconds), emit(line).
    It sleeps in steps of at most `every` seconds and re-reads the clock each time,
    so a computer that dozed off catches up as soon as it wakes."""
    sip = opts.get("setup") == "sip"
    step = INTERVALS[opts.get("interval", "5m")]
    printed, errors, said_preopen, first = -1, 0, False, True
    next_fetch = None
    warned_at = None
    told_ready = False
    while True:
        now = clock()
        if next_fetch is not None and now < next_fetch:
            sleep(max(1, min(every, (next_fetch - now).total_seconds())))
            continue
        local = to_local(now)
        day = local.date()
        s = session(day)
        if not s:
            emit("%s: the US market is closed today (%s). Nothing to watch." % (day.isoformat(), trading_day(day)[1]))
            return 1, None
        open_dt = datetime.datetime.combine(day, s[0])
        close_dt = datetime.datetime.combine(day, s[1])
        if local < open_dt + datetime.timedelta(seconds=step):
            if not said_preopen:
                emit("%s  %s: watching from the first bar's close at %s." % (
                    stamp(local), "not open yet" if local < open_dt else "open, no bar closed yet",
                    short(open_dt + datetime.timedelta(seconds=step))))
                if sip:
                    warned_at = now
                    emit("%s  GET READY: open your broker app. At %s, if %s is in play, you place one buy "
                         "stop over the range high." % (stamp(local), yours(open_dt + datetime.timedelta(
                             minutes=opts.get("or_minutes") or 5)), opts.get("symbol") or "the stock"))
                said_preopen = True
            next_fetch = local_to_utc(open_dt) + datetime.timedelta(seconds=step + GRACE)
            continue
        try:
            chart = provider(now)
            errors = 0
        except EntryError as e:
            errors += 1
            emit("%s  could not read bars: %s" % (stamp(local, seconds=True), e))
            if errors >= max_errors:
                emit("Stopping after %d failed reads in a row." % errors)
                return 1, None
            next_fetch = now + datetime.timedelta(seconds=every)
            continue
        res = evaluate(chart, now, **{k: v for k, v in opts.items() if k != "symbol"})
        bars = res["_bars"]
        lines = describe(res)
        fresh = first
        if first:
            emit(lines[0])
            if len(lines) > 1 and lines[1].startswith("Opening range"):
                emit(lines[1])
            if bars and not res.get("trigger"):
                emit(bar_line(bars[-1], res))
            printed = bars[-1]["slot"] if bars else -1
            first = False
        else:
            for b in bars:
                if b["slot"] > printed:
                    emit(bar_line(b, res))
                    printed = b["slot"]
        if sip:
            if res["status"] == "skip":
                for line in lines[1:]:
                    if line.startswith("SKIP"):
                        emit(line)
                return 1, res
            if res["status"] == "ready" and not told_ready:
                told_ready = True
                for line in lines[1:]:
                    if not line.startswith("Opening range"):
                        emit(line)
                if on_trigger:
                    on_trigger(res, now)
            if res["status"] == "triggered":
                for line in lines[1:]:
                    if line.startswith("Opening range"):
                        continue
                    emit(line)
                if not told_ready:
                    emit("LATE: the price reached the buy stop before you had it in front of you. Skip it, do not chase.")
                    res["late"] = True
                if on_trigger:
                    on_trigger(res, now)
                return 0, res
        else:
            if res["status"] == "get-ready" and warned_at is None:
                warned_at = now
                for line in lines:
                    if line.startswith("GET READY"):
                        emit("%s  %s" % (stamp(local), line))
            if res["status"] == "triggered":
                lead = int((now - warned_at).total_seconds() // 60) if warned_at else None
                if lead is None or lead < LEAD_MIN:
                    res["late"] = True
                    emit("LATE: no GET READY %d+ minutes before this trigger (%s). Skip it or recheck it." % (
                        LEAD_MIN, "none at all" if lead is None else "only %d min" % lead))
                for line in lines[1:]:
                    if line.startswith("LATE"):
                        continue
                    if line.startswith("Opening range") or (line.startswith("TRIGGERED") and not fresh):
                        continue
                    emit(line)
                if on_trigger:
                    on_trigger(res, now)
                return 0, res
        if res["status"] == "expired" or local >= close_dt:
            emit("EXPIRED  %s." % (res["reason"] or "the market closed without a trigger"))
            return 1, res
        if until and local >= until:
            emit("Stopped at --until %s without a trigger. %s." % (short(until, day), res["reason"]))
            return 1, res
        # sleep until just after the next bar closes; poll every `every` seconds if the feed is behind,
        # and every `every` seconds while a sip buy stop waits (the fill is on the touch, not the close)
        cur_slot = int((local - open_dt).total_seconds()) // step
        expected_last = cur_slot - 1
        behind = (not bars) or bars[-1]["slot"] < expected_last
        if behind or (sip and res["status"] == "ready"):
            wait = every
        else:
            nxt = open_dt + datetime.timedelta(seconds=(cur_slot + 1) * step + GRACE)
            wait = (nxt - local).total_seconds()
        cutoff = datetime.datetime.combine(day, parse_hhmm(res.get("no_entries_after") or "15:30", "cutoff"))
        for stop_at in (until, cutoff, close_dt):
            if stop_at and stop_at > local:
                wait = min(wait, (stop_at - local).total_seconds())
        next_fetch = now + datetime.timedelta(seconds=max(1, wait))


# ---------------------------------------------------------------- commands

def _opts(a, cfg):
    if a.side in ("sell", "short"):
        raise EntryError("this pack plans longs only: no short entries. Watch for a buy (--side buy) instead.")
    if a.setup in ("orb", "sip") and a.level is not None:
        raise EntryError("--level is for --setup level (an orb's or a sip's level is its range high)")
    if a.min_volume_x is not None and a.min_volume_x <= 0:
        raise EntryError("--min-volume-x must be above 0")
    if a.level is not None and a.level <= 0:
        raise EntryError("--level must be a price above 0")
    if a.near_pct is not None and a.near_pct < 0:
        raise EntryError("--near-pct must be 0 or more")
    if a.setup == "sip" and a.interval != "5m":
        raise EntryError("the sip rule runs on 5-minute bars (leave --interval at 5m)")
    o = {"setup": a.setup, "or_minutes": a.or_minutes or (5 if a.setup != "level" else 5), "interval": a.interval,
         "level": a.level, "min_volume_x": a.min_volume_x, "cfg": cfg, "near_pct": a.near_pct}
    if a.setup == "sip":
        rc = dict(cfg.get("_raw") or {})
        if a.or_minutes:
            rc["range_minutes"] = a.or_minutes
        o["rule_cfg"] = rc
        o["or_minutes"] = R.settings(rc)["range_minutes"]
    return o


def _load(a, sym, now):
    """(chart, now). An offline file without --now is read as of its own time."""
    real_today = to_local(utc_now()).date()
    extra = (R.DEFAULTS["rvol_days"] + 2) if a.setup == "sip" else 0
    if a.offline and now is None:
        ch = get_chart(sym, a.interval, offline=a.offline)
        return ch, (utc_of(ch["data_time"]) if ch.get("data_time") else utc_now())
    now = now or utc_now()
    return get_chart(sym, a.interval, to_local(now).date(), a.offline, real_today, extra), now


def _daily_for(a, sym, opts):
    if opts["setup"] != "sip":
        return opts
    bars, note = get_daily(sym, a.offline, a.daily)
    o = dict(opts)
    o["daily"] = bars
    return o, note


def _eval(chart, now, opts, note=None):
    if opts["setup"] == "sip":
        return evaluate_sip(chart, now, cfg=opts["cfg"], daily=opts.get("daily"), rule_cfg=opts.get("rule_cfg"),
                            daily_note=note)
    return evaluate(chart, now, **opts)


def cmd_check(a):
    cfg = read_config(a.config)
    opts = _opts(a, cfg)
    sym = E.norm_symbol(a.symbol)
    chart, now = _load(a, sym, parse_now(a.now) if a.now else None)
    note = None
    if opts["setup"] == "sip":
        opts, note = _daily_for(a, sym, opts)
    res = _eval(chart, now, opts, note)
    if a.write:
        write_json(a.write, entry_doc(res, now))
    if a.json:
        print(json.dumps(public(res), indent=2))
    else:
        for line in describe(res):
            print(line)
        if a.write:
            print("Wrote %s (status %s)." % (a.write, res["status"]))
    return 0 if res["status"] in ("triggered", "ready") else 1


def cmd_watch(a):
    cfg = read_config(a.config)
    opts = _opts(a, cfg)
    sym = E.norm_symbol(a.symbol)
    if a.every <= 0:
        raise EntryError("--every must be above 0 seconds")
    start = parse_now(a.now) if a.now else None
    if a.offline or start is not None:
        if start is None:
            start = _load(a, sym, None)[1]
        clock = SimClock(start)
        now_fn, sleep_fn = clock.now, clock.sleep
    else:
        now_fn, sleep_fn = utc_now, _sleep
    real_today = to_local(utc_now()).date()
    extra = (R.DEFAULTS["rvol_days"] + 2) if a.setup == "sip" else 0
    if opts["setup"] == "sip":
        opts, note = _daily_for(a, sym, opts)
        opts = dict(opts, symbol=sym)
        if note:
            print("note: %s; the pool filters (ATR, dollar volume) are not checked." % note, flush=True)

    def provider(now):
        return get_chart(sym, a.interval, to_local(now).date(), a.offline, real_today, extra)

    until = None
    if a.until:
        t = parse_hhmm(a.until, "--until")
        until = datetime.datetime.combine(to_local(now_fn()).date(), t)

    def on_trigger(res, now):
        write_json(a.out, entry_doc(res, now))
        print("Wrote %s." % a.out, flush=True)

    raw_cfg = cfg.get("_raw") or {}
    told = set()

    def emit(line):
        print(line, flush=True)
        if a.no_notify:
            return
        kind = ("GET READY" if "GET READY:" in line else "PLACE THE BUY STOP" if line.startswith("PLACE THE BUY STOP")
                else "TRIGGERED" if "TRIGGERED" in line else "LATE" if line.startswith("LATE") else None)
        if kind and kind not in told:
            told.add(kind)
            _, errs = E.notify("NASDAQ %s %s" % (sym, kind), line.split("ET  ", 1)[-1], raw_cfg,
                               urgent=kind in ("TRIGGERED", "PLACE THE BUY STOP"))
            for e in errs:
                print("note: " + e, flush=True)

    code, _ = watch_loop(provider, now_fn, sleep_fn, emit, opts, every=a.every, until=until,
                         on_trigger=on_trigger)
    return code


def read_watchlist(path):
    if not os.path.exists(path):
        raise EntryError("no watchlist at %s: run /nasdaq-scanner first (it writes the hits there)" % path)
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except ValueError as e:
        raise EntryError("%s is not valid JSON: %s" % (path, e))
    hits = [h for h in (doc.get("hits") or []) if isinstance(h, dict) and h.get("symbol")]
    if not hits:
        raise EntryError("no hits in %s: the scanner found nothing to watch" % path)
    return hits


def cmd_watchlist(a):
    cfg = read_config(a.config)
    opts = _opts(a, cfg)
    hits = read_watchlist(a.watchlist)
    if a.offline and not os.path.isdir(a.offline):
        raise EntryError("watchlist --offline wants a folder of <TICKER>.json files (or 5m/ and 1d/)")
    now = parse_now(a.now) if a.now else None
    rows = []
    for i, h in enumerate(hits):
        sym = E.norm_symbol(h["symbol"])
        o = dict(opts)
        if a.setup == "level" and o["level"] is None:
            o["level"] = h.get("level")
        try:
            if a.setup == "level" and o["level"] is None:
                raise EntryError("needs a level: --level PRICE or a \"level\" in the watchlist")
            if i and not a.offline:
                _sleep(PAUSE)
            chart, when = _load(a, sym, now)
            note = None
            if o["setup"] == "sip":
                o, note = _daily_for(a, sym, o)
            rows.append((sym, _eval(chart, when, o, note), None))
        except EntryError as e:
            rows.append((sym, None, str(e)))
    if a.json:
        print(json.dumps([{"symbol": s, "result": public(r) if r else None, "error": e} for s, r, e in rows], indent=2))
    else:
        print("%-6s  %-9s  %-6s  %-10s  %-10s  %-10s  %-8s  %s" % (
            "SYMBOL", "STATUS", "TIME", "PRICE", "LEVEL", "LAST", "VS LEVEL", "RVOL"))
        for s, r, e in rows:
            if e:
                print("%-6s  error: %s" % (s, e))
                continue
            t = r.get("trigger") or {}
            last = r.get("last") or {}
            cand = r.get("candidate") or {}
            status = SHORT.get(r["phase"], r["status"]) if r["status"] not in ("triggered", "ready", "skip") else r["status"]
            print("%-6s  %-9s  %-6s  %-10s  %-10s  %-10s  %-8s  %s" % (
                s, status[:9], t.get("time") or "-", px(t["price"]) if t else "-",
                px(r["level"]) if r.get("level") is not None else "-",
                px(last["close"]) if last else "-",
                ("%+.2f%%" % last["vs_level_pct"]) if last.get("vs_level_pct") is not None else "-",
                ("%.2fx" % cand["rvol"]) if cand.get("rvol") is not None else "-"))
        n = sum(1 for _, r, _ in rows if r and r["status"] in ("triggered", "ready"))
        print("%d of %d ready or triggered. Pick one, then: entry.py check <TICKER> --write, and /nasdaq-exit." % (n, len(rows)))
        print("TradingView bars%s: check the live price in your broker app. Nothing was placed." % E.delay_phrase())
    return 0 if any(r and r["status"] in ("triggered", "ready") for _, r, _ in rows) else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="Entry Timer (nasdaq-entry): when and where to get in.")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--setup", choices=["sip", "orb", "level"], default="sip")
        p.add_argument("--or-minutes", type=int, help="opening range length (default 5)")
        p.add_argument("--interval", choices=["5m", "1m"], default="5m")
        p.add_argument("--level", type=float, help="the price to close over (--setup level)")
        p.add_argument("--min-volume-x", type=float, help="orb, level: trigger bar volume vs the range bars' average")
        p.add_argument("--near-pct", type=float, default=NEAR_PCT,
                       help="orb, level: GET READY within this %% under the level (default 1.0; 0 = off)")
        p.add_argument("--side", default="buy", choices=["buy", "long", "sell", "short"], help="buy only")
        p.add_argument("--now", help='pretend it is this time: "2026-12-07 09:36" (New York) or "... 16:36 Cairo"')
        p.add_argument("--offline", metavar="PATH", help="saved chart JSON, a folder of them, or a folder with 5m/ and 1d/")
        p.add_argument("--daily", metavar="PATH", help="sip: saved daily chart JSON for the pool filters")
        p.add_argument("--config", default=E.CONFIG)

    p = sub.add_parser("check", help="the setup's status right now")
    p.add_argument("symbol")
    common(p)
    p.add_argument("--write", nargs="?", const=os.path.join(E.WORK, "entry.json"), metavar="PATH",
                   help="save the result (default trader-us/entry.json)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("watch", help="poll bar by bar until it triggers or expires")
    p.add_argument("symbol")
    common(p)
    p.add_argument("--every", type=float, default=30, help="seconds between polls (default 30)")
    p.add_argument("--until", help='stop at this time: HH:MM New York, or "22:30 Cairo"')
    p.add_argument("--out", default=os.path.join(E.WORK, "entry.json"), help="where a buy stop or a trigger is written")
    p.add_argument("--no-notify", action="store_true", help="print only: no Mac or phone notification")
    p = sub.add_parser("watchlist", help="check every hit in trader-us/watchlist.json")
    common(p)
    p.add_argument("--watchlist", default=os.path.join(E.WORK, "watchlist.json"))
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"check": cmd_check, "watch": cmd_watch, "watchlist": cmd_watchlist}[a.cmd](a)
    except (EntryError, R.RuleError) as e:
        print("entry.py: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("entry.py: stopped.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
