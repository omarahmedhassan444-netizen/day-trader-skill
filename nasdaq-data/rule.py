#!/usr/bin/env python3
"""The trading rule, in one place: Stocks in Play opening-range breakout (long only).

day.py trades it, backtest.py replays it, paper.py journals it and nasdaq-entry and
nasdaq-timemachine read it, all through these functions, so the rule you test is the rule
you trade.

  1. The pool: NASDAQ stocks over min_price ($5) with min_dollar_volume ($20 million a day
     over 20 days) and a 14-day ATR of at least $0.50.
  All times here are New York (the market's clock); the tools print them in Cairo time
  (New York + 7 hours, + 6 in a few weeks of spring and autumn).
  2. In play: the opening range is the first range_minutes (5: the 09:30 bar, 16:30 Cairo). Its relative
     volume (RVOL) is that bar's volume over its average on the last 14 sessions (the same
     Cboe feed both sides, so the ratio is fair). Candidates need RVOL >= min_rvol (1.0) and
     a green range (close above the open). The top_n (20) by RVOL are in play.
  3. Entry: a BUY STOP one cent over the range high, placed when the range closes (09:35,
     16:35 Cairo).
     You place it before the move, so nothing comes late.
  4. Stop: one cent under the range low (stop_rule "low"), or entry - K x ATR ("atr:K").
  5. Target: entry + target_r x risk (3R), or "close" for none.
  6. Flat by 15:50 ET = 22:50 Cairo (an early-close day: 12:50 ET = 19:50 Cairo), win or
     lose. An unfilled buy stop is cancelled at no_entries_after (15:30 ET = 22:30 Cairo).

What the backtest says (300 most traded NASDAQ stocks, 2026, after 0.05% a side): this rule
lost 0.063R a trade with the worst-case fill and 0.054R on bar closes (5-minute bars, 64
sessions from 2026-09-08 to 2026-12-07, 887 filled trades for the top 20). No
variant tested had an edge after costs. So day.py keeps it on paper until the paper journal
shows otherwise (require_paper_edge). Not financial advice.
"""

import datetime
import math
import statistics

import us_data as U

DEFAULTS = {"range_minutes": 5, "min_rvol": 1.0, "top_n": 20, "stop_rule": "low", "target_r": 3.0,
            "min_price": 5.0, "min_dollar_volume": 20e6, "min_atr": 0.5, "rvol_days": 14,
            "no_entries_before": "09:35", "no_entries_after": "15:30", "flat_by": "15:50",
            "fee_pct": 0.003, "slippage_pct": 0.05}
STEP = 5                     # minutes a bar
SESSION_BARS = 78            # 09:30 to 16:00 in 5-minute bars
MIN_HISTORY = 10             # sessions of first-bar volume needed for an RVOL


class RuleError(Exception):
    pass


def settings(cfg=None, **over):
    """The rule's settings: DEFAULTS, then the config's keys, then explicit overrides."""
    s = dict(DEFAULTS)
    for k in DEFAULTS:
        if cfg and cfg.get(k) not in (None, ""):
            s[k] = cfg[k]
    for k, v in over.items():
        if v is not None:
            s[k] = v
    s["range_minutes"] = int(s["range_minutes"])
    if s["range_minutes"] <= 0 or s["range_minutes"] % STEP:
        raise RuleError("range_minutes must be a multiple of 5 (5, 15, 30)")
    tr = s["target_r"]
    s["target_r"] = None if tr in (None, "close", "none", 0) else float(str(tr).rstrip("Rr"))
    return s


def hhmm(text):
    h, m = str(text).split(":")
    return datetime.time(int(h), int(m))


def tick(price):
    """US stocks quote in cents over $1, in hundredths of a cent under $1."""
    return 0.0001 if price < 1 else 0.01


def up_tick(x):
    t = tick(x)
    return round(math.ceil(round(x / t, 6)) * t, 4)


def down_tick(x):
    t = tick(x)
    return round(math.floor(round(x / t, 6)) * t, 4)


def shift_for_close(day, t, cal=None):
    """A clock time moves up with an early close: 15:50 becomes 12:50 when the market closes at 13:00."""
    s = U.session(day, cal)
    if not s or s[1] >= U.REG_CLOSE:
        return t
    dt = datetime.datetime.combine(day, t) - (datetime.datetime.combine(day, U.REG_CLOSE) -
                                              datetime.datetime.combine(day, s[1]))
    return dt.time()


# ---------------------------------------------------------------- bars

def day_slots(bars, cal=None):
    """[{t,o,h,l,c,v}] (5-minute) -> {date: {slot: bar}}: regular-session bars, slot 0 = 09:30."""
    out = {}
    for b in bars:
        local = U.et_of_ts(b["t"])
        m = U.minutes_of(local) - 570
        if m < 0 or m % STEP:
            continue
        s = U.session(local.date(), cal)
        if not s or local.time() >= s[1]:
            continue
        out.setdefault(local.date(), {})[m // STEP] = b
    return out


def full_session(slots, day, cal=None):
    """{slot: bar} -> [bar] for every slot of the day's session, gaps filled flat at the last close
    (no trade means no change). None if the first bar is missing."""
    s = U.session(day, cal)
    if not s or 0 not in slots:
        return None
    n = (U.minutes_of(s[1]) - 570) // STEP
    row = []
    for i in range(n):
        b = slots.get(i)
        if b is None:
            pc = row[-1]["c"]
            b = {"t": None, "o": pc, "h": pc, "l": pc, "c": pc, "v": 0, "filled": True}
        row.append(b)
    return row


def opening_range(slots, n):
    """The first n bars -> {"high","low","open","close","volume","bars"} or None if any is missing."""
    if any(i not in slots for i in range(n)):
        return None
    bs = [slots[i] for i in range(n)]
    return {"high": max(b["h"] for b in bs), "low": min(b["l"] for b in bs), "open": bs[0]["o"],
            "close": bs[-1]["c"], "volume": sum(b["v"] for b in bs), "bars": n}


def daily_context(daily_bars):
    """Daily bars -> {date: {"atr", "dollar_volume", "prev_close"}}, each from the days BEFORE that date:
    the 14-day average true range, the 20-day average dollar volume, the last close. One pass."""
    out, trs, dvs, prev = {}, [], [], None
    for b in daily_bars:
        d = U.et_of_ts(b["t"]).date()
        out[d] = {"atr": statistics.mean(trs[-14:]) if len(trs) >= 14 else None,
                  "dollar_volume": statistics.mean(dvs[-20:]) if len(dvs) >= 10 else None,
                  "prev_close": prev["c"] if prev else None}
        trs.append(b["h"] - b["l"] if prev is None else max(b["h"], prev["c"]) - min(b["l"], prev["c"]))
        dvs.append(b["v"] * b["c"])
        prev = b
    if prev is not None:   # the day after the last daily bar (today, before its daily bar exists)
        out["next"] = {"atr": statistics.mean(trs[-14:]) if len(trs) >= 14 else None,
                       "dollar_volume": statistics.mean(dvs[-20:]) if len(dvs) >= 10 else None,
                       "prev_close": prev["c"], "after": U.et_of_ts(prev["t"]).date()}
    return out


def context_on(ctx, day):
    """The daily context for `day`: its own entry, or "next" when the daily bars stop before it."""
    if day in ctx:
        return ctx[day]
    nxt = ctx.get("next")
    if nxt and day > nxt["after"]:
        return nxt
    return {"atr": None, "dollar_volume": None, "prev_close": None}


# ---------------------------------------------------------------- in play

def range_volumes(days, n):
    """{date: the opening range's volume} for every day with a complete range."""
    out = {}
    for d, sl in days.items():
        r = opening_range(sl, n)
        if r:
            out[d] = r["volume"]
    return out


def candidate(sym, days, day, ctx, st, earnings=None, volumes=None):
    """One stock on one day -> a candidate dict (with "why_not" when it does not qualify), or None
    when today's range is not complete yet. days = day_slots() of its 5-minute bars, ctx =
    daily_context() of its daily bars, volumes = range_volumes() (computed here when not given)."""
    n = st["range_minutes"] // STEP
    today = days.get(day) or {}
    orr = opening_range(today, n)
    if not orr:
        return None
    vols = volumes if volumes is not None else range_volumes(days, n)
    prior = [vols[d] for d in sorted(x for x in vols if x < day)[-int(st["rvol_days"]):]]
    dc = context_on(ctx, day)
    c = {"symbol": sym, "date": day.isoformat(), "range": orr, "rvol": None, "atr": dc["atr"],
         "dollar_volume": dc["dollar_volume"], "prev_close": dc["prev_close"],
         "green": orr["close"] > orr["open"], "why_not": None}
    if len(prior) >= MIN_HISTORY and statistics.mean(prior) > 0:
        c["rvol"] = round(orr["volume"] / statistics.mean(prior), 2)
    c["gap_pct"] = round((orr["open"] / c["prev_close"] - 1) * 100, 2) if c["prev_close"] else None
    min_dv, min_atr = float(st["min_dollar_volume"] or 0), float(st["min_atr"] or 0)
    if orr["open"] < float(st["min_price"]):
        c["why_not"] = "under $%g" % float(st["min_price"])
    elif min_dv > 0 and (c["dollar_volume"] is None or c["dollar_volume"] < min_dv):
        c["why_not"] = ("no daily bars for its dollar volume" if c["dollar_volume"] is None
                        else "thin (under $%gM a day)" % (min_dv / 1e6))
    elif min_atr > 0 and (c["atr"] is None or c["atr"] < min_atr):
        c["why_not"] = ("no daily bars for its ATR" if c["atr"] is None
                        else "moves too little (ATR under $%.2f)" % min_atr)
    elif c["rvol"] is None:
        c["why_not"] = "not enough history for its relative volume"
    elif c["rvol"] < float(st["min_rvol"]):
        c["why_not"] = "relative volume %.2fx under %.2fx" % (c["rvol"], float(st["min_rvol"]))
    elif not c["green"]:
        c["why_not"] = "the opening range is red (long only)"
    elif earnings and sym in earnings:
        c["why_not"] = "earnings %s" % earnings[sym]
    return c


def in_play(cands, st):
    """The qualifying candidates, highest RVOL first, at most top_n."""
    ok = [c for c in cands if c and not c["why_not"]]
    ok.sort(key=lambda c: (-c["rvol"], c["symbol"]))
    return ok[:int(st["top_n"])]


def levels(c, st):
    """Entry, stop and target for a candidate. Raises RuleError when there is no room."""
    orr = c["range"]
    entry = up_tick(orr["high"] + tick(orr["high"]))
    rule = str(st["stop_rule"])
    if rule == "low":
        stop = down_tick(orr["low"] - tick(orr["low"]))
        label = "one cent under the opening-range low"
    elif rule.startswith("atr:"):
        k = float(rule[4:])
        if not c.get("atr"):
            raise RuleError("an atr stop needs the 14-day ATR")
        stop = down_tick(entry - k * c["atr"])
        label = "%g x the 14-day ATR ($%.2f) under the entry" % (k, c["atr"])
    else:
        raise RuleError("stop_rule is low or atr:K, not %r" % rule)
    risk = round(entry - stop, 4)
    if risk <= 0:
        raise RuleError("no room between the entry and the stop")
    target = up_tick(entry + st["target_r"] * risk) if st["target_r"] else None
    return {"entry": entry, "stop": stop, "target": target, "risk": risk, "stop_label": label,
            "target_r": st["target_r"], "risk_pct": round(risk / entry * 100, 3)}


# ---------------------------------------------------------------- the outcome

def simulate(row, start, lv, flat_slot, cost_pct=0.0, ambiguous="worst"):
    """The trade on one session's bars. The buy stop is live from bar `start` through the last bar that
    closes by no_entries_after; then the position runs to `flat_slot`'s close at the latest.
    -> {"status", "fill", "exit", "R", "pct", "fill_slot", "exit_slot"}

    status: "no fill", "win" (target), "loss" (stop), "flat" (out at flat_by). On a session still in
    progress (row shorter than the day) it can also be "pending" (the buy stop is still waiting) or
    "open" (filled, no exit yet: exit and R are at the last close, not taken).

    Conservative fills: a bar that opens over the entry fills at its open (a gap costs you); a bar that
    reaches both the stop and the target counts the stop; a bar that opens under the stop exits at its open.
    The fill bar: 5-minute bars cannot say whether its low came before or after the fill. "worst" counts
    the stop whenever the bar reaches it; "close" only when the bar also closes at or under it. The truth
    is in between (a 1-minute check on 17 sessions put it closer to "close")."""
    entry, stop, target = lv["entry"], lv["stop"], lv.get("target")
    last_entry = min(lv.get("last_entry_slot", flat_slot), flat_slot)
    end = len(row) - 1
    fill, k = None, None
    for i in range(start, min(last_entry, end) + 1):
        b = row[i]
        if b["h"] >= entry:
            fill, k = max(entry, b["o"]), i
            break
    if fill is None:
        return {"status": "no fill" if end >= last_entry else "pending", "R": 0.0, "pct": 0.0, "fill": None,
                "exit": None, "fill_slot": None, "exit_slot": None}
    out, why, j = None, None, None
    for i in range(k, min(flat_slot, end) + 1):
        b = row[i]
        hit = b["l"] <= stop
        if hit and i == k and fill > b["o"] and ambiguous == "close":
            hit = b["c"] <= stop
        if hit:
            out, why, j = (min(stop, b["o"]) if i > k else stop), "loss", i
            break
        if target is not None and b["h"] >= target:
            out, why, j = max(target, b["o"]) if i > k else target, "win", i
            break
    if out is None:
        if end >= flat_slot:
            out, why, j = row[flat_slot]["c"], "flat", flat_slot
        else:
            out, why, j = row[end]["c"], "open", None
    cost = fill * cost_pct / 100.0 * 2
    gross = out - fill
    return {"status": why, "fill": round(fill, 4), "exit": round(out, 4), "fill_slot": k, "exit_slot": j,
            "R": round((gross - cost) / (entry - stop), 3), "pct": round((gross - cost) / fill * 100, 3)}


def closed_row(slots, upto):
    """{slot: bar} -> [bar] for slots 0..upto (closed bars only), gaps filled flat. None without bar 0."""
    if 0 not in slots:
        return None
    row = []
    for i in range(upto + 1):
        b = slots.get(i)
        if b is None:
            pc = row[-1]["c"]
            b = {"t": None, "o": pc, "h": pc, "l": pc, "c": pc, "v": 0, "filled": True}
        row.append(b)
    return row


def slots_for(day, st, cal=None):
    """(first entry slot, last entry slot, flat slot) for a day: bars are 5 minutes from 09:30."""
    n = st["range_minutes"] // STEP
    before = shift_for_close(day, hhmm(st["no_entries_before"]), cal)
    after = shift_for_close(day, hhmm(st["no_entries_after"]), cal)
    flat = shift_for_close(day, hhmm(st["flat_by"]), cal)
    first = max(n, (U.minutes_of(before) - 570) // STEP)
    last = (U.minutes_of(after) - 570) // STEP - 1          # the bar that closes at no_entries_after
    flat_slot = (U.minutes_of(flat) - 570) // STEP - 1      # the bar that closes at flat_by
    return first, last, flat_slot


def slot_time(day, slot):
    """The ET time the bar in `slot` closes."""
    return datetime.datetime.combine(day, U.REG_OPEN) + datetime.timedelta(minutes=STEP * (slot + 1))
