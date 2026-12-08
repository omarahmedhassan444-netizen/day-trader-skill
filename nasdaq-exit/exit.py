#!/usr/bin/env python3
"""Exit Planner for nasdaq-exit: sets the stop and the target BEFORE you
enter a NASDAQ trade, so you know when to get out. Long side only. It never
places an order: you type the stop and target into your broker app yourself.

    python3 exit.py plan                                   # from trader-us/entry.json (a sip buy stop)
    python3 exit.py plan --write                           # save trader-us/plan.json
    python3 exit.py plan --symbol CDNA --entry 86.47 --or-high 86.46 --or-low 84.07
    python3 exit.py plan --stop atr:1.5 --offline data/    # ATR needs the session's bars
    python3 exit.py plan --symbol AAPL --entry 231.50 --setup level --stop pct:1
    python3 exit.py show                                   # the current trader-us/plan.json

Prices are US dollars. US stocks quote in cents ($0.01), and in hundredths
of a cent ($0.0001) under $1.

Stops (a long's stop rounds DOWN to the price step, away from the entry):
  or-low     one cent under the opening-range low (the rule's stop, and the
             default for sip and orb entries)
  or-mid     the opening-range midpoint
  price:X    your price
  pct:X      X percent under the entry
  atr:K      K times the 14-bar ATR under the entry, on the session's bars up
             to the entry bar (--offline PATH or TradingView through
             nasdaq-data/us_data.py). With fewer than 14 bars by then it
             averages all of them and says so.
  A level setup has no opening-range default: give a stop.

Targets (round half up to the price step):
  3R (default, the rule's), 2R, 1.5R ...   entry + R x risk, risk = entry - stop
  price:X                                  your price

A sip entry.json that is "ready" (the buy stop is not filled yet) plans at
the buy stop's price, so the bracket is ready before the fill. One that is
"triggered" plans at the fill.

Refused, with the reason: a stop at or above the entry, a target at or below
it, a risk under 0.05% of the price (too tight to survive the spread), an
entry.json that has not triggered and is not a ready buy stop (unless you
give --entry), a short (this pack is long only).

flat_by (default 15:50 New York = 22:50 Cairo, or "flat_by" in
trader-us/config.json): out by then, win or lose, ten minutes before the 16:00
close (23:00 Cairo). On an early-close day (13:00) it moves up with the close
(12:50 New York = 19:50 Cairo). The plan file keeps New York times (the
market's clock); everything printed shows Cairo time first, New York in brackets. /nasdaq-alerts warns you at least
5 minutes before it. "min_reward_risk" in the config (default 1.0) only warns
here; nasdaq-risk enforces it.

A stop is a plan, not a guarantee: a gap or a fast market can fill past it,
and a trading halt (LULD) can hold you in. Not financial advice.
Exit codes: plan 0 = a plan, 1 = refused or an error. show 0 = a plan exists.
"""

import argparse
import datetime
import json
import os
import re
import sys
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "nasdaq-data"))
import us_data as E  # noqa: E402

INTERVALS = {"1m": 60, "5m": 300}
DEFAULTS = {"flat_by": "15:50", "min_reward_risk": 1.0}
ATR_BARS = 14
MIN_RISK_PCT = Decimal("0.05")     # risk under 0.05% of the price is inside the spread's noise
CENT = Decimal("0.01")
SUB = Decimal("0.0001")            # US stocks under $1 quote in hundredths of a cent
EPOCH = datetime.datetime(1970, 1, 1)
NOTE = "A stop is a plan, not a guarantee: a gap, a fast market or a trading halt can fill past it."
OPEN = E.REG_OPEN
CLOSE = E.REG_CLOSE


class PlanError(Exception):
    pass


# ---------------------------------------------------------------- time

to_local = E.to_et
local_to_utc = E.et_to_utc
utc_now = E.utc_now
utc_of = E.utc_of


def parse_now(text):
    """--now -> naive UTC. "2026-12-07 09:36" (or just "09:36" for today) is New York time,
    "2026-12-07 16:36 Cairo" is Cairo time, ...Z or an offset is absolute. Empty: the real clock."""
    if not text:
        return E.utc_now()
    try:
        return E.parse_clock(text)
    except ValueError as e:
        raise PlanError("--now %s" % e)


def parse_hhmm(text, what, day=None):
    """"15:30" (New York) or "22:30 Cairo" (converted on `day`, default today) -> an ET time."""
    try:
        return E.parse_hhmm_et(text, day)
    except ValueError as e:
        raise PlanError("%s %s" % (what, e))


def parse_clock(text, what):
    """09:40, 14:05, or 2:05 PM -> time."""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*([AaPp][Mm])?\s*$", str(text))
    if not m:
        raise PlanError("%s wants a time like 09:40, not %r" % (what, text))
    h, mi = int(m.group(1)), int(m.group(2))
    if m.group(3):
        if not 1 <= h <= 12:
            raise PlanError("%s wants a time like 09:40, not %r" % (what, text))
        h = h % 12 + (12 if m.group(3).upper() == "PM" else 0)
    if h > 23 or mi > 59:
        raise PlanError("%s wants a time like 09:40, not %r" % (what, text))
    return datetime.time(h, mi)


def hm(t):
    return "%02d:%02d" % (t.hour, t.minute)


def ampm(t):
    """Times in plans and messages: 24-hour New York time, 09:40."""
    return "%02d:%02d" % (t.hour, t.minute)


def session(d):
    """(open_time, close_time) in New York time, or None when the market is closed all day."""
    return E.session(d)


# ---------------------------------------------------------------- money math (Decimal, to the cent)

def D(x, what="a number"):
    try:
        if isinstance(x, float):
            return Decimal(repr(x))
        return Decimal(str(x).strip().replace("USD", "").replace("$", "").replace(",", "").strip())
    except (InvalidOperation, ValueError):
        raise PlanError("%s is not a number: %r" % (what, x))


def cents(x, q=CENT):
    """Round half up to the price step ($0.01, or $0.0001 under $1)."""
    return D(x).quantize(q, rounding=ROUND_HALF_UP)


def floor_cents(x, q=CENT):
    """A long's stop: round down to the price step, away from the entry."""
    return D(x).quantize(q, rounding=ROUND_FLOOR)


def tick_for(price):
    """US price step (Reg NMS rule 612): $0.0001 under $1, else $0.01."""
    return SUB if D(price) < 1 else CENT


def money(x, q=None):
    if q is None:
        q = SUB if abs(D(x)) < 1 and D(x) != 0 else CENT
    v = D(x).quantize(q, rounding=ROUND_HALF_UP)
    return ("-$" if v < 0 else "$") + format(abs(v), ",f")


def num(x):
    """1, 1.5, 2.25: a Decimal without trailing zeros."""
    s = format(D(x).normalize(), "f")
    return s


def ratio(x):
    """reward:risk for people: 1.0, 1.5, 1.37."""
    s = "%.2f" % float(x)
    return s[:-1] if s.endswith("0") else s


WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}


def parse_stop(text):
    t = str(text).strip().lower()
    if t in ("or-mid", "or_mid", "mid", "or-midpoint"):
        return "or_mid", None
    if t in ("or-low", "or_low", "low"):
        return "or_low", None
    m = re.match(r"^(price|pct|atr):\s*\$?([0-9][0-9,]*\.?[0-9]*)$", t)
    if not m:
        raise PlanError("--stop is or-mid, or-low, price:X, pct:X or atr:K (got %r)" % text)
    kind, val = m.group(1), D(m.group(2), "--stop")
    if val <= 0:
        raise PlanError("--stop %s needs a number above 0" % kind)
    if kind == "pct" and val >= 100:
        raise PlanError("--stop pct:X needs X under 100")
    return kind, val


def parse_target(text):
    t = str(text).strip()
    m = re.match(r"^([0-9]*\.?[0-9]+)\s*[Rr]$", t)
    if m:
        r = D(m.group(1), "--target")
        if r <= 0:
            raise PlanError("--target needs an R multiple above 0, like 2R or 3R")
        return "r", r
    m = re.match(r"^price:\s*\$?([0-9][0-9,]*\.?[0-9]*)$", t.lower())
    if m:
        return "price", D(m.group(1), "--target")
    raise PlanError("--target is 3R, 2R, 1.5R ... or price:X (got %r)" % text)


def r_label(r):
    n = int(r) if r == r.to_integral_value() else None
    return "%sR (%s times the risk)" % (num(r), WORDS.get(n, num(r)))


def compute(entry, stop_rule, stop_param, target_rule, target_param, or_high=None, or_low=None,
            atr=None, atr_bars=None):
    """The stop, the target and the risk, in exact price steps. Raises PlanError with the reason."""
    q = tick_for(entry) if D(entry) > 0 else CENT
    e = cents(entry, q)
    if e <= 0:
        raise PlanError("the entry price must be above 0")
    detail = ""
    if stop_rule in ("or_mid", "or_low"):
        if or_high is None or or_low is None:
            raise PlanError("an %s stop needs the opening range (--or-high and --or-low)" % stop_rule.replace("_", "-"))
        oh, ol = cents(or_high, q), cents(or_low, q)
        if oh <= ol:
            raise PlanError("the opening-range high %s must be above its low %s" % (money(oh), money(ol)))
        if stop_rule == "or_mid":
            raw = (oh + ol) / 2
            label = "opening-range midpoint"
            detail = "(%s + %s) / 2 = %s" % (money(oh), money(ol), num(raw))
        else:
            raw, label = ol - tick_for(ol), "one cent under the opening-range low"
            if tick_for(ol) != CENT:
                label = "one tick under the opening-range low"
            detail = "%s - $%s = %s" % (money(ol), num(tick_for(ol)), num(raw))
    elif stop_rule == "price":
        raw, label = stop_param, "your price"
    elif stop_rule == "pct":
        raw = e * (1 - stop_param / 100)
        label = "%s%% under the entry" % num(stop_param)
        detail = "%s x (1 - %s%%) = %s" % (money(e), num(stop_param), num(raw))
    elif stop_rule == "atr":
        if atr is None:
            raise PlanError("an atr stop needs the session's bars")
        a = D(round(atr, 6))
        raw = e - stop_param * a
        label = "%s x ATR(%d) under the entry" % (num(stop_param), atr_bars)
        detail = "ATR %s over the %d bars to the entry%s" % (
            num(a.quantize(Decimal("0.0001"))), atr_bars, " (fewer than 14 so far)" if atr_bars < ATR_BARS else "")
    else:
        raise PlanError("unknown stop rule %r" % stop_rule)
    stop = floor_cents(raw, q)
    if stop != D(raw):
        detail = (detail + ", rounded down" if detail else "%s rounded down" % num(raw))
    if stop >= e:
        raise PlanError("the stop %s (%s) is at or above the entry %s: a long's stop goes under the entry"
                        % (money(stop), label, money(e)))
    if stop <= 0:
        raise PlanError("the stop works out to %s: pick a stop above 0" % money(stop))
    risk = e - stop
    floor_risk = e * MIN_RISK_PCT / 100
    if risk < floor_risk:
        raise PlanError("the stop is %s under the entry, less than 0.05%% of the price (%s on %s): too tight to "
                        "survive the spread, normal wiggle would stop you out. Widen it."
                        % (money(risk), money(floor_risk.quantize(q, rounding=ROUND_HALF_UP)), money(e)))
    if target_rule == "r":
        target = cents(e + target_param * risk, q)
        t_label = r_label(target_param)
    else:
        target = cents(target_param, q)
        t_label = None
    if target <= e:
        raise PlanError("the target %s is at or below the entry %s: a long's target goes above it"
                        % (money(target), money(e)))
    rr = ((target - e) / risk).quantize(CENT, rounding=ROUND_HALF_UP)
    if t_label is None:
        t_label = "your price (%sR)" % ratio(rr)
    return {"entry": e, "stop": stop, "stop_label": label, "stop_detail": detail, "target": target,
            "target_r": target_param if target_rule == "r" else rr, "target_label": t_label,
            "risk": risk, "reward_risk": rr}


# ---------------------------------------------------------------- bars for ATR (same reader as nasdaq-entry)

def read_text(path):
    return E.read_text(path)


def load_chart(sym, interval, day, offline=None):
    ysym = sym.upper()
    if offline:
        path = offline
        if os.path.isdir(offline):
            for d in (os.path.join(offline, interval), offline):
                path = os.path.join(d, ysym + ".json")
                if not os.path.exists(path):
                    path += ".gz"
                if os.path.exists(path):
                    break
        if not os.path.exists(path):
            raise PlanError("no offline file %s" % path)
        try:
            text = read_text(path)
        except (OSError, ValueError) as e:
            raise PlanError("could not read %s: %s" % (path, e))
    else:
        back, d = 0, day
        today = to_local(utc_now()).date()
        while d < today:
            if session(d):
                back += 1
            d += datetime.timedelta(days=1)
        try:
            text = E.chart_text(sym, interval, E.bars_for_days(interval, back + 1), with_prev_close=False)
        except E.USDataError as e:
            raise PlanError(str(e))
    try:
        data = json.loads(text)
        res = data["chart"]["result"]
    except (ValueError, KeyError, TypeError):
        raise PlanError("the chart data for %s is not in the expected shape" % sym)
    if not res:
        err = (data.get("chart") or {}).get("error") or {}
        raise PlanError("no data for %s: %s" % (sym, err.get("description") or "unknown ticker"))
    r = res[0] or {}
    meta = r.get("meta") or {}
    if str(meta.get("symbol") or ysym).upper() != ysym:
        raise PlanError("the chart file holds %s, not %s" % (meta.get("symbol"), sym))
    q = ((r.get("indicators") or {}).get("quote") or [{}])[0] or {}

    def at(key, i):
        arr = q.get(key) or []
        return arr[i] if i < len(arr) else None

    bars = []
    for i, t in enumerate(r.get("timestamp") or []):
        c = at("close", i)
        if t is None or c is None:
            continue
        h, lo = at("high", i), at("low", i)
        bars.append({"t": int(t), "h": float(c if h is None else h), "l": float(c if lo is None else lo),
                     "c": float(c)})
    return {"bars": bars, "data_time": meta.get("regularMarketTime")}


def session_bars(chart, day, interval, upto_slot=None, now_utc=None):
    """Closed, on-grid bars of one session, oldest first (off-grid ticks are dropped)."""
    step = INTERVALS[interval]
    s = session(day)
    if not s:
        return []
    open_dt = datetime.datetime.combine(day, s[0])
    close_dt = datetime.datetime.combine(day, s[1])
    if now_utc is None and chart.get("data_time"):
        now_utc = utc_of(chart["data_time"])
    local = to_local(now_utc) if now_utc else None
    out = {}
    for b in chart["bars"]:
        if b["t"] % step:
            continue
        et = to_local(utc_of(b["t"]))
        if et.date() != day or not (open_dt <= et < close_dt):
            continue
        if local and et + datetime.timedelta(seconds=step) > local:
            continue
        slot = int((et - open_dt).total_seconds()) // step
        if upto_slot is not None and slot > upto_slot:
            continue
        out[slot] = b
    return [out[k] for k in sorted(out)]


def atr_of(bars, n=ATR_BARS):
    """Average true range of the last n bars (all of them if fewer). The first
    bar of the session uses its own high - low (no overnight gap)."""
    trs, prev = [], None
    for b in bars:
        tr = b["h"] - b["l"]
        if prev is not None:
            tr = max(tr, abs(b["h"] - prev), abs(b["l"] - prev))
        trs.append(tr)
        prev = b["c"]
    use = trs[-n:]
    return sum(use) / len(use), len(use)


# ---------------------------------------------------------------- plan

def read_json(path, what):
    if not path or not os.path.exists(path):
        raise PlanError("no %s at %s" % (what, path))
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise PlanError("%s is not valid JSON: %s" % (path, e))


def read_config(path):
    cfg = dict(DEFAULTS)
    if path and os.path.exists(path):
        doc = read_json(path, "config")
        for k in DEFAULTS:
            if doc.get(k) is not None:
                cfg[k] = doc[k]
    return cfg


def resolve_flat_by(day, explicit, cfg, entry_time):
    """(HH:MM, note). The config's flat-by moves up with an early close (13:00)."""
    t = parse_hhmm(explicit or cfg.get("flat_by") or DEFAULTS["flat_by"], "--flat-by" if explicit else "flat_by",
                   day)
    note = ""
    s = session(day) if day else None
    if s:
        close_dt = datetime.datetime.combine(day, s[1])
        at = datetime.datetime.combine(day, t)
        if at >= close_dt:
            if explicit:
                raise PlanError("--flat-by %s is at or after the %s close on %s" % (
                    E.et_clock(t, day), E.et_clock(s[1], day), day))
            moved = at - (datetime.datetime.combine(day, CLOSE) - close_dt)
            if moved.time() <= OPEN:
                raise PlanError("flat_by %s in the config is at or after the close" % E.et_clock(t, day))
            t = moved.time()
            note = "moved up for the early close (the market closes at %s)" % E.et_clock(s[1], day)
    if entry_time and entry_time >= t:
        raise PlanError("the entry at %s is at or after your flat-by %s: there is no time left to hold it"
                        % (E.et_clock(entry_time, day), E.et_clock(t, day)))
    return hm(t), note


def gather(a):
    """The entry facts, from trader-us/entry.json or the flags."""
    if a.symbol and a.from_path:
        raise PlanError("use --from or --symbol, not both")
    if a.side in ("sell", "short"):
        raise PlanError("this pack plans longs only: no stops above a short entry. Plan a buy instead.")
    if a.symbol:
        if a.entry is None:
            raise PlanError("--symbol needs --entry PRICE")
        if (a.or_high is None) != (a.or_low is None):
            raise PlanError("give both --or-high and --or-low, or neither")
        info = {"symbol": E.norm_symbol(a.symbol), "entry": a.entry, "order_type": "buy stop" if a.setup == "sip" else None,
                "rule_stop": None, "setup": a.setup or ("orb" if a.or_high is not None else "level"),
                "date": a.date, "entry_time": a.time, "entry_bar": a.entry_bar, "interval": a.interval or "5m",
                "or_high": a.or_high, "or_low": a.or_low, "or_minutes": a.or_minutes, "source": "flags"}
    else:
        path = a.from_path or os.path.join(E.WORK, "entry.json")
        doc = read_json(path, "entry (run /nasdaq-entry first, or give --symbol and --entry)")
        if str(doc.get("side") or "buy").lower() not in ("buy", "long"):
            raise PlanError("%s is a %s: this pack plans longs only" % (path, doc.get("side")))
        order = doc.get("order") or {}
        ready = doc.get("status") == "ready" and order.get("trigger") is not None
        if doc.get("status") != "triggered" and not ready and a.entry is None:
            raise PlanError("%s says %s is %s, not triggered: plan once it triggers, or give --entry PRICE to plan ahead"
                            % (path, doc.get("symbol"), doc.get("status") or "unknown"))
        orr = doc.get("opening_range") or {}
        price = doc.get("price")
        if ready and a.entry is None:
            price = order["trigger"]
        info = {"symbol": str(doc.get("symbol") or "").upper(), "entry": a.entry if a.entry is not None else price,
                "order_type": "buy stop" if (doc.get("setup") == "sip" and a.entry is None) else None,
                "rule_stop": order.get("stop") if a.entry is None else None,
                "setup": a.setup or doc.get("setup") or "orb", "date": a.date or doc.get("date"),
                "entry_time": a.time or (doc.get("time") if a.entry is None else None),
                "entry_bar": a.entry_bar if a.entry_bar is not None else (doc.get("bar_index") if a.entry is None else None),
                "interval": a.interval or doc.get("interval") or "5m",
                "or_high": a.or_high if a.or_high is not None else orr.get("high"),
                "or_low": a.or_low if a.or_low is not None else orr.get("low"),
                "or_minutes": orr.get("minutes") or a.or_minutes, "source": path}
        if not info["symbol"] or info["entry"] is None:
            raise PlanError("%s has no symbol or price" % path)
    if info["interval"] not in INTERVALS:
        raise PlanError("interval is 5m or 1m")
    return info


def build_plan(a, now_utc):
    info = gather(a)
    cfg = read_config(a.config)
    stop_text = a.stop
    if not stop_text:
        if info["setup"] not in ("orb", "sip"):
            raise PlanError("a %s setup has no opening-range stop to default to: give --stop price:X, pct:X or atr:K"
                            % info["setup"])
        stop_text = "or-low"
    stop_rule, stop_param = parse_stop(stop_text)
    target_rule, target_param = parse_target(a.target or "3R")
    day = None
    if info["date"]:
        try:
            day = datetime.date.fromisoformat(str(info["date"]))
        except ValueError:
            raise PlanError("date wants YYYY-MM-DD, not %r" % info["date"])
    else:
        day = to_local(now_utc).date()
    entry_time = parse_clock(info["entry_time"], "the entry time") if info["entry_time"] else None
    atr = atr_n = None
    if stop_rule == "atr":
        chart = load_chart(info["symbol"], info["interval"], day, a.offline)
        bars = session_bars(chart, day, info["interval"], info["entry_bar"], parse_now(a.now) if a.now else None)
        if len(bars) < 3:
            raise PlanError("an atr stop needs at least 3 closed %s bars of %s on %s by the entry; found %d"
                            % (info["interval"], info["symbol"], day, len(bars)))
        atr, atr_n = atr_of(bars)
    c = compute(info["entry"], stop_rule, stop_param, target_rule, target_param, info["or_high"], info["or_low"],
                atr, atr_n)
    flat_by, flat_note = resolve_flat_by(day, a.flat_by, cfg, entry_time)
    orr = None
    if info["or_high"] is not None and info["or_low"] is not None:
        orr = {"high": float(cents(info["or_high"])), "low": float(cents(info["or_low"])),
               "minutes": int(info["or_minutes"] or 5)}
    plan = {"created_by": "nasdaq-exit", "symbol": info["symbol"], "side": "buy", "date": day.isoformat(),
            "order_type": info.get("order_type") or "buy",
            "setup": info["setup"], "entry": float(c["entry"]),
            "entry_time": ampm(entry_time) if entry_time else None,
            "entry_bar": info["entry_bar"], "interval": info["interval"], "opening_range": orr,
            "stop": float(c["stop"]), "stop_rule": stop_rule, "stop_label": c["stop_label"],
            "target": float(c["target"]), "target_r": float(c["target_r"]), "target_label": c["target_label"],
            "risk_per_share": float(c["risk"]), "reward_risk": float(c["reward_risk"]), "flat_by": flat_by,
            "stop_detail": c["stop_detail"], "created_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "note": NOTE}
    if atr is not None:
        plan["atr"] = round(atr, 4)
        plan["atr_bars"] = atr_n
    warnings = []
    if flat_note:
        warnings.append("Flat-by %s: %s." % (E.et_clock(flat_by, day), flat_note))
    mrr = cfg.get("min_reward_risk")
    try:
        if mrr is not None and c["reward_risk"] < D(mrr):
            warnings.append("Reward:risk %s is under your min_reward_risk %s in the config: nasdaq-risk checks that."
                            % (ratio(c["reward_risk"]), num(D(mrr))))
    except PlanError:
        pass
    if info.get("rule_stop") is not None and stop_rule == "or_low" and abs(float(c["stop"]) - float(info["rule_stop"])) > 1e-9:
        warnings.append("The rule's stop in %s is %s; this plan's is %s." % (info["source"], money(info["rule_stop"]),
                                                                         money(c["stop"])))
    today = to_local(now_utc).date()
    if day != today:
        warnings.append("This plan is for %s, not today (%s)." % (day.isoformat(), today.isoformat()))
    return plan, warnings


def describe(plan):
    day = datetime.date.fromisoformat(plan["date"])
    setup = {"sip": "Stocks in Play buy stop", "orb": "opening-range breakout",
             "level": "close over a level"}.get(plan["setup"], plan["setup"])
    e = D(plan["entry"])
    risk = D(plan["risk_per_share"])
    pct = (risk / e * 100).quantize(CENT, rounding=ROUND_HALF_UP)
    when = ""
    if plan.get("entry_time"):
        when = " at %s" % E.et_clock(plan["entry_time"], day)
        if plan.get("entry_bar") is not None:
            when += " (bar %d)" % plan["entry_bar"]
    out = ["Exit plan: %s long, %s, %s on %s bars" % (
        plan["symbol"], day.strftime("%a %Y-%m-%d"), setup, "5-minute" if plan["interval"] == "5m" else "1-minute")]
    out.append("  Entry         %s%s" % (money(plan["entry"]), when))
    out.append("  Stop          %s  %s%s" % (money(plan["stop"]), plan["stop_label"],
                                             (": " + plan["stop_detail"]) if plan.get("stop_detail") else ""))
    out.append("  Target        %s  %s" % (money(plan["target"]), plan["target_label"]))
    out.append("  Risk a share  %s (%s%% of the entry)" % (money(plan["risk_per_share"], tick_for(plan["entry"])), pct))
    out.append("  Reward:risk   %s" % ratio(plan["reward_risk"]))
    out.append("  Flat by       %s, win or lose: no overnight hold (the sell warning comes 5+ minutes before)"
               % E.et_clock(plan["flat_by"], day))
    if plan.get("order_type") == "buy stop":
        out.append("  The order     a BUY STOP at %s with this stop and target attached (a bracket, if your broker "
                   "offers one)" % money(plan["entry"]))
    out.append("Set before the entry. If price hits the stop, you are out; never move it further away.")
    out.append("Enter the stop and target yourself in your broker app: nothing here places an order.")
    out.append(NOTE)
    return out


def cmd_plan(a):
    now = parse_now(a.now)
    plan, warnings = build_plan(a, now)
    if a.write:
        d = os.path.dirname(a.write)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, indent=2)
            fh.write("\n")
    if a.json:
        print(json.dumps(dict(plan, warnings=warnings), indent=2))
        return 0
    for line in describe(plan):
        print(line)
    for w in warnings:
        print("Note: " + w)
    if a.write:
        print("Wrote %s." % a.write)
    print("Next: /nasdaq-timemachine replays it, then /nasdaq-budget sizes it to your max loss. Nothing was placed.")
    return 0


def cmd_show(a):
    if not os.path.exists(a.plan):
        print("No plan at %s yet. Make one: exit.py plan --write" % a.plan)
        return 1
    plan = read_json(a.plan, "plan")
    for k in ("symbol", "date", "entry", "stop", "target", "risk_per_share", "reward_risk", "flat_by"):
        if plan.get(k) is None:
            raise PlanError("%s is missing %r: make a new plan with exit.py plan --write" % (a.plan, k))
    if a.json:
        print(json.dumps(plan, indent=2))
        return 0
    for line in describe(dict({"setup": "orb", "interval": "5m", "stop_label": "", "target_label": ""}, **plan)):
        print(line)
    today = to_local(parse_now(a.now)).date().isoformat()
    if plan["date"] != today:
        print("Note: this plan is for %s, not today (%s)." % (plan["date"], today))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Exit Planner (nasdaq-exit): the stop and target before the entry.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("plan", help="set the stop and target")
    p.add_argument("--from", dest="from_path", metavar="PATH", help="entry.json to plan from (default trader-us/entry.json)")
    p.add_argument("--symbol")
    p.add_argument("--entry", type=float, help="entry price (or a plan-ahead price with --from)")
    p.add_argument("--or-high", type=float)
    p.add_argument("--or-low", type=float)
    p.add_argument("--or-minutes", type=int, default=5)
    p.add_argument("--setup", choices=["sip", "orb", "level"])
    p.add_argument("--date", help="session date YYYY-MM-DD (default: the entry's, or today)")
    p.add_argument("--time", help="entry time, New York, e.g. 09:40")
    p.add_argument("--entry-bar", type=int)
    p.add_argument("--interval", choices=["5m", "1m"])
    p.add_argument("--side", default="buy", choices=["buy", "long", "sell", "short"], help="buy only")
    p.add_argument("--stop", help="or-low (sip and orb default), or-mid, price:X, pct:X, atr:K")
    p.add_argument("--target", help="3R (default), 2R, 1.5R, price:X")
    p.add_argument("--flat-by", help='HH:MM New York time, or "22:50 Cairo" (default: config flat_by, 15:50 New York)')
    p.add_argument("--config", default=E.CONFIG)
    p.add_argument("--offline", metavar="PATH", help="saved chart JSON for an atr stop")
    p.add_argument("--now", help='pretend it is this New York time, e.g. "2026-12-07 09:36"')
    p.add_argument("--write", nargs="?", const=os.path.join(E.WORK, "plan.json"), metavar="PATH",
                   help="save the plan (default trader-us/plan.json)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("show", help="print the current plan")
    p.add_argument("--plan", default=os.path.join(E.WORK, "plan.json"))
    p.add_argument("--now")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"plan": cmd_plan, "show": cmd_show}[a.cmd](a)
    except PlanError as e:
        print("exit.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
