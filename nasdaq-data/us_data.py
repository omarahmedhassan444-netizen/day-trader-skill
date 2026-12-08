#!/usr/bin/env python3
"""US market data for every tool in the NASDAQ pack: prices, the session calendar,
the stock list and screener, fundamentals, headlines and SEC filings.

ALL fetching goes through this file. The other tools import it.

    python3 us_data.py status                          # open, pre-market or closed; minutes left; data delay
    python3 us_data.py calendar                         # sessions in Cairo time, the 6-hour weeks, holidays
    python3 us_data.py chart AAPL --interval 5m --bars 80
    python3 us_data.py chart AAPL NVDA TSLA --interval 1d --bars 30
    python3 us_data.py chart AAPL --interval 5m --extended   # with pre-market and after-hours bars
    python3 us_data.py quote AAPL                       # last price, earnings date, fundamentals
    python3 us_data.py universe                         # every NASDAQ stock, most traded (in dollars) first
    python3 us_data.py calendar --refresh               # re-read them from TradingView

Data: TradingView, no login.
  prices, sessions, holidays  wss://data.tradingview.com/socket.io/websocket
  stock list and screener     https://scanner.tradingview.com/america/scan
  headlines                   https://news-headlines.tradingview.com/v2/headlines
  insider filings (Form 4)    https://www.sec.gov, https://data.sec.gov, https://efts.sec.gov
US prices on TradingView's free feed are REAL-TIME (TradingView reports "streaming"): the
prices come from Cboe One, the Cboe exchanges' combined feed. Prices track the national best
bid and offer closely; INTRADAY VOLUME IS ONLY CBOE'S SHARE (about 5 to 15% of all trading).
Daily bars carry the full consolidated volume. So relative volume is always measured against
the same kind of bar, never intraday against daily. Every result says how late it is.

Rules this file keeps:
  - One attempt per request, with an overall deadline. No retry loops. A failure names the
    host and the reason, and the caller decides what to do.
  - A ticker that fails is reported, never silently dropped: chart() returns
    {"ok": {...}, "errors": {...}} and the tools print the errors.
  - Times: the market's rules are America/New_York (Eastern, UTC-5, UTC-4 in daylight time);
    what you read is Cairo time first (UTC+2, UTC+3 in Egypt's summer time), New York in
    brackets: "16:35 Cairo (09:35 ET)". Both rules are built in (no zoneinfo, no reliance on
    this computer's clock), so it runs on Python 3.8 anywhere.

Needs the websocket-client package for prices and quotes:  pip install websocket-client
The screener, headlines and SEC filings use the standard library only.
"""

import argparse
import datetime
import gzip
import json
import os
import random
import re
import string
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PACK = os.path.dirname(HERE)
CALENDAR_FILE = os.path.join(HERE, "calendar.json")         # shipped with the pack
WORK = os.environ.get("NASDAQ_TRADER_DIR") or "trader-us"     # your files: config, plans, logs
LOCAL_CALENDAR = os.path.join(WORK, "us_calendar.json")       # written by calendar --refresh
CONFIG = os.path.join(WORK, "config.json")
EXAMPLE_CONFIG = os.path.join(PACK, "nasdaq-budget", "config.example.json")

WS_HOST = "data.tradingview.com"
SCAN_HOST = "scanner.tradingview.com"
NEWS_HOST = "news-headlines.tradingview.com"
SEC_HOSTS = ("www.sec.gov", "data.sec.gov", "efts.sec.gov")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
TIMEOUT = 20
MAX_BARS = 5000          # TradingView's limit per request
BATCH = 25               # tickers per connection

INTERVALS = {"1m": ("1", 60), "5m": ("5", 300), "15m": ("15", 900), "30m": ("30", 1800),
             "60m": ("60", 3600), "1d": ("1D", 86400), "1wk": ("1W", 604800)}
INTRADAY = ("1m", "5m", "15m", "30m", "60m")

MARKET = "US"
CURRENCY = "USD"
TZ_NAME = "America/New_York"
EPOCH = datetime.datetime(1970, 1, 1)

REG_OPEN = datetime.time(9, 30)
REG_CLOSE = datetime.time(16, 0)
EARLY_CLOSE = datetime.time(13, 0)
PRE_OPEN = datetime.time(4, 0)
POST_CLOSE = datetime.time(20, 0)
TRADING_WEEKDAYS = (0, 1, 2, 3, 4)      # Monday to Friday


class USDataError(Exception):
    """A request failed. The message names the host and the reason."""


# ---------------------------------------------------------------- Eastern time

def _nth_weekday(year, month, weekday, n):
    """The n-th `weekday` (Monday=0) of a month; n=-1 is the last one."""
    if n > 0:
        d = datetime.date(year, month, 1)
        d += datetime.timedelta(days=(weekday - d.weekday()) % 7)
        return d + datetime.timedelta(days=7 * (n - 1))
    nxt = datetime.date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - datetime.timedelta(days=1)
    return d - datetime.timedelta(days=(d.weekday() - weekday) % 7)


def dst_bounds_utc(year):
    """(start, end) of US daylight time in naive UTC. Since 2007: 2:00 local on the second
    Sunday of March to 2:00 local on the first Sunday of November. Before: first Sunday of April
    to the last Sunday of October."""
    if year >= 2007:
        start, end = _nth_weekday(year, 3, 6, 2), _nth_weekday(year, 11, 6, 1)
    else:
        start, end = _nth_weekday(year, 4, 6, 1), _nth_weekday(year, 10, 6, -1)
    return (datetime.datetime.combine(start, datetime.time(7, 0)),     # 02:00 EST = 07:00 UTC
            datetime.datetime.combine(end, datetime.time(6, 0)))       # 02:00 EDT = 06:00 UTC


def et_offset(utc):
    """Hours from UTC for New York: -4 in daylight time, -5 otherwise."""
    naive = utc.replace(tzinfo=None)
    start, end = dst_bounds_utc(naive.year)
    return -4 if start <= naive < end else -5


def to_et(utc):
    """Naive UTC -> naive Eastern wall-clock time."""
    return utc.replace(tzinfo=None) + datetime.timedelta(hours=et_offset(utc))


def et_to_utc(local):
    """Naive Eastern wall-clock time -> naive UTC."""
    for off in (-4, -5):
        utc = local - datetime.timedelta(hours=off)
        if et_offset(utc) == off:
            return utc
    return local + datetime.timedelta(hours=4)    # the skipped hour in March


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)


def utc_of(ts):
    return EPOCH + datetime.timedelta(seconds=int(ts))


def ts_of(utc):
    return int((utc.replace(tzinfo=None) - EPOCH).total_seconds())


def et_of_ts(ts):
    return to_et(utc_of(ts))


def minutes_of(t):
    """A time (or datetime) -> minutes after midnight."""
    return t.hour * 60 + t.minute


# ---------------------------------------------------------------- Cairo time (what you read)
#
# The market runs on New York time and every rule here is written in it (09:30 open, 15:30 last
# entry, 15:50 flat). What you READ is Cairo time first, New York in brackets:
# "16:35 Cairo (09:35 ET)". The gap is 7 hours most of the year and 6 hours in the weeks when
# one country has changed its clocks and the other has not (from the second Sunday of March to
# Egypt's last Friday of April, and from Egypt's last Thursday of October to the first Sunday
# of November). Both rules are built in, so this never depends on the computer's own clock.

CAIRO = "Cairo"


def cairo_offset(utc):
    """Hours from UTC for Cairo: +3 in Egypt's summer time, +2 otherwise.
    Since 2023: from 00:00 local on the last Friday of April to 24:00 local on the last
    Thursday of October. 2015 to 2022: no summer time (+2 all year)."""
    naive = utc.replace(tzinfo=None)
    y = naive.year
    if y < 2023:
        return 2
    start = datetime.datetime.combine(_nth_weekday(y, 4, 4, -1), datetime.time(0, 0)) - datetime.timedelta(hours=2)
    end = datetime.datetime.combine(_nth_weekday(y, 10, 3, -1), datetime.time(21, 0))   # 24:00 at +3
    return 3 if start <= naive < end else 2


def to_cairo(utc):
    """Naive UTC -> naive Cairo wall-clock time."""
    return utc.replace(tzinfo=None) + datetime.timedelta(hours=cairo_offset(utc))


def cairo_to_utc(local):
    """Naive Cairo wall-clock time -> naive UTC."""
    for off in (3, 2):
        utc = local - datetime.timedelta(hours=off)
        if cairo_offset(utc) == off:
            return utc
    return local - datetime.timedelta(hours=2)    # the skipped hour in April


def et_to_cairo(local_et):
    """A New York wall-clock datetime -> the same moment on Cairo's clock."""
    return to_cairo(et_to_utc(local_et))


def cairo_gap(utc):
    """How many hours Cairo is ahead of New York at that moment: 7, or 6 in the gap weeks."""
    return cairo_offset(utc) - et_offset(utc)


def cairo_et(utc, seconds=False, date=False):
    """A moment as you read it: "16:35 Cairo (09:35 ET)".
    date=True: "Mon 2026-12-07 16:35 Cairo (09:35 ET)". Without the date, a Cairo time that
    falls on the next day says so: "03:00 Cairo next day (20:00 ET)"."""
    fmt = "%H:%M:%S" if seconds else "%H:%M"
    c, e = to_cairo(utc), to_et(utc)
    if date:
        return "%s %s (%s ET)" % (c.strftime("%a %Y-%m-%d " + fmt), CAIRO, e.strftime(fmt))
    nxt = " next day" if c.date() > e.date() else ""
    return "%s %s%s (%s ET)" % (c.strftime(fmt), CAIRO, nxt, e.strftime(fmt))


def cairo_stamp(utc, seconds=False):
    """A dated moment as you read it: "2026-12-05 00:49 Cairo (17:49 ET)" (the Cairo date)."""
    fmt = "%H:%M:%S" if seconds else "%H:%M"
    return "%s %s (%s ET)" % (to_cairo(utc).strftime("%Y-%m-%d " + fmt), CAIRO, to_et(utc).strftime(fmt))


def _et_datetime(when, day=None):
    """An ET wall time in any of the forms the tools keep -> a naive ET datetime.
    when: a datetime, a time (with day), "HH:MM" (with day) or "YYYY-MM-DD HH:MM"."""
    if isinstance(when, datetime.datetime):
        return when.replace(tzinfo=None)
    if isinstance(when, datetime.time):
        return datetime.datetime.combine(day, when)
    s = str(when).strip()
    if len(s) >= 16 and s[4] == "-":
        return datetime.datetime.strptime(s[:16].replace("T", " "), "%Y-%m-%d %H:%M")
    return datetime.datetime.combine(day, datetime.time(int(s[:2]), int(s[3:5])))


def et_clock(when, day=None, date=False):
    """An ET wall time (a rule time such as 15:30, or a stored "YYYY-MM-DD HH:MM") -> how you
    read it: "22:30 Cairo (15:30 ET)", or with date=True "Tue 2026-12-08 16:30 Cairo (09:30 ET)".
    `day` is the ET date a bare time belongs to (default: today in New York)."""
    if when is None or when == "":
        return "-"
    if day is None:
        day = to_et(utc_now()).date()
    return cairo_et(et_to_utc(_et_datetime(when, day)), date=date)


def cairo_hm(when, day=None):
    """An ET wall time -> just the Cairo "HH:MM" (for short lines)."""
    if day is None:
        day = to_et(utc_now()).date()
    return et_to_cairo(_et_datetime(when, day)).strftime("%H:%M")


ZONE_WORDS = {"et": "et", "ny": "et", "new york": "et", "edt": "et", "est": "et",
              "cairo": "cairo", "egypt": "cairo", "eet": "cairo", "eest": "cairo"}


def parse_clock(text, now_utc=None):
    """A typed time -> naive UTC.
    "2026-12-07 09:36" or "09:36" (today) is New York time, as the market's rules are;
    add "Cairo" for Cairo time ("2026-12-07 16:36 Cairo", "22:00 cairo"); "...Z" or an offset
    ("+02:00") is absolute. Raises ValueError with the forms it takes."""
    t = str(text or "").strip()
    zone = "et"
    m = re.match(r"^(.*?)\s*\b(new york|cairo|egypt|eest|eet|edt|est|et|ny)$", t, re.I)
    if m and m.group(1):
        t, zone = m.group(1).strip(), ZONE_WORDS[m.group(2).lower()]
    if re.match(r"^\d{1,2}:\d{2}(:\d{2})?$", t):
        now_utc = now_utc or utc_now()
        today = (to_cairo(now_utc) if zone == "cairo" else to_et(now_utc)).date()
        t = "%s %s" % (today.isoformat(), t.zfill(5) if len(t) < 6 else t.zfill(8))
    t = t.replace("T", " ", 1) if re.match(r"^\d{4}-\d\d-\d\dT", t) else t
    t = re.sub(r"Z$", "+00:00", t)
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise ValueError('wants a time like "2026-12-07 09:36" (New York), "2026-12-07 16:36 Cairo", '
                         '"09:36" (today), or ...Z for UTC, not %r' % (text,))
    if dt.tzinfo is not None:
        return (dt - dt.utcoffset()).replace(tzinfo=None)
    return cairo_to_utc(dt) if zone == "cairo" else et_to_utc(dt)


def parse_hhmm_et(text, day=None):
    """A typed time of day -> an ET datetime.time. "10:00" is New York; "17:00 Cairo" is
    converted on `day` (default today). Raises ValueError."""
    t = str(text or "").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})(?:\s*(new york|cairo|egypt|eest|eet|edt|est|et|ny))?$", t, re.I)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("wants a time like 10:00 (New York) or 17:00 Cairo, not %r" % (text,))
    hm = datetime.time(int(m.group(1)), int(m.group(2)))
    if m.group(3) and ZONE_WORDS[m.group(3).lower()] == "cairo":
        day = day or to_cairo(utc_now()).date()
        return to_et(cairo_to_utc(datetime.datetime.combine(day, hm))).time()
    return hm


# ---------------------------------------------------------------- the session calendar

def easter(year):
    """Easter Sunday (Gregorian; the anonymous algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month = (h + m - 7 * n + 114) // 31
    day = (h + m - 7 * n + 114) % 31 + 1
    return datetime.date(year, month, day)


def _observed(d):
    """A fixed-date holiday on a weekend moves to Friday (Saturday) or Monday (Sunday)."""
    if d.weekday() == 5:
        return d - datetime.timedelta(days=1)
    if d.weekday() == 6:
        return d + datetime.timedelta(days=1)
    return d


def rule_holidays(year):
    """NYSE and Nasdaq full-day holidays by rule. The exchanges do not move New Year's Day back
    into the old year: when January 1 is a Saturday there is no holiday for it."""
    out = []
    ny = datetime.date(year, 1, 1)
    if ny.weekday() != 5:
        out.append(_observed(ny))
    out.append(_nth_weekday(year, 1, 0, 3))                 # Martin Luther King Jr. Day
    out.append(_nth_weekday(year, 2, 0, 3))                 # Washington's Birthday
    out.append(easter(year) - datetime.timedelta(days=2))   # Good Friday
    out.append(_nth_weekday(year, 5, 0, -1))                # Memorial Day
    if year >= 2022:
        out.append(_observed(datetime.date(year, 6, 19)))   # Juneteenth
    out.append(_observed(datetime.date(year, 7, 4)))        # Independence Day
    out.append(_nth_weekday(year, 9, 0, 1))                 # Labor Day
    out.append(_nth_weekday(year, 11, 3, 4))                # Thanksgiving
    out.append(_observed(datetime.date(year, 12, 25)))      # Christmas
    return sorted(d.isoformat() for d in out)


def rule_early_closes(year):
    """13:00 closes by rule: July 3 (Monday to Thursday), the day after Thanksgiving, and
    Christmas Eve (Monday to Thursday)."""
    out = []
    j3 = datetime.date(year, 7, 3)
    if j3.weekday() <= 3:
        out.append(j3)
    out.append(_nth_weekday(year, 11, 3, 4) + datetime.timedelta(days=1))
    c24 = datetime.date(year, 12, 24)
    if c24.weekday() <= 3:
        out.append(c24)
    return sorted(d.isoformat() for d in out)


# early closes TradingView lists that the exchanges never announced (NYSE's 2027 calendar has one early
# close, November 26; Christmas is observed on Friday, December 24, with no early close the day before)
NOT_EARLY = {"2027-12-23"}


def calendar_from_symbol_info(info, fetched_at=None):
    """A calendar document from TradingView's symbol info for a US stock."""
    corr = ""
    for sub in info.get("subsessions") or []:
        if sub.get("id") == "regular":
            corr = sub.get("session-correction") or ""
            break
    else:
        corr = info.get("session-correction") or ""
    early, dayoff = {}, []
    for part in corr.split(";"):
        part = part.strip()
        m = re.match(r"^(\d{4})-(\d{4}):([\d,]+)$", part)
        if m:
            for d in m.group(3).split(","):
                iso = "%s-%s-%s" % (d[:4], d[4:6], d[6:8])
                if iso not in NOT_EARLY:
                    early[iso] = m.group(2)[:2] + ":" + m.group(2)[2:]
            continue
        m = re.match(r"^dayoff:([\d,]+)$", part)
        if m:
            dayoff += ["%s-%s-%s" % (d[:4], d[4:6], d[6:8]) for d in m.group(1).split(",")]
    hol = sorted(set("%s-%s-%s" % (d[:4], d[4:6], d[6:8])
                     for d in (info.get("session_holidays") or "").split(",") if re.match(r"^\d{8}$", d))
                 | set(dayoff))
    return {"source": "TradingView symbol info for US stocks (NASDAQ:AAPL)", "fetched_at": fetched_at,
            "timezone": info.get("timezone") or TZ_NAME, "regular": info.get("session") or "0930-1600",
            "holidays": hol, "early_closes": early, "known_through": hol[-1][:4] if hol else None}


_CAL = {}


def load_calendar(path=None):
    """The calendar: trader-us/us_calendar.json when calendar --refresh wrote one, else the shipped file."""
    for p in ([path] if path else [LOCAL_CALENDAR, CALENDAR_FILE]):
        if p and os.path.exists(p):
            if p in _CAL:
                return _CAL[p]
            with open(p, encoding="utf-8") as fh:
                doc = json.load(fh)
            doc["_path"] = p
            doc["_hol"] = set(doc.get("holidays") or [])
            _CAL[p] = doc
            return doc
    return {"holidays": [], "early_closes": {}, "known_through": None, "_path": None, "_hol": set()}


def calendar_known(day, cal=None):
    """True when the exchange's own list covers this date's year (beyond it, the rules decide)."""
    cal = cal or load_calendar()
    k = cal.get("known_through")
    return bool(k) and day.year <= int(k)


def trading_day(day, cal=None):
    """(is_trading_day, reason) for an Eastern date."""
    cal = cal or load_calendar()
    if day.weekday() not in TRADING_WEEKDAYS:
        return False, "weekend (US markets trade Monday to Friday)"
    if calendar_known(day, cal):
        if day.isoformat() in cal["_hol"]:
            return False, "US market holiday"
    elif day.isoformat() in rule_holidays(day.year):
        return False, "US market holiday (by rule: check nasdaq.com)"
    return True, ""


def session(day, cal=None):
    """(open, close) of the regular session in Eastern time, or None when closed all day."""
    cal = cal or load_calendar()
    if not trading_day(day, cal)[0]:
        return None
    iso = day.isoformat()
    if calendar_known(day, cal):
        ec = (cal.get("early_closes") or {}).get(iso)
        if ec:
            return REG_OPEN, datetime.time(int(ec[:2]), int(ec[3:5]))
    elif iso in rule_early_closes(day.year):
        return REG_OPEN, EARLY_CLOSE
    return REG_OPEN, REG_CLOSE


def is_short_day(day, cal=None):
    s = session(day, cal)
    return bool(s) and s[1] < REG_CLOSE


def extended(day, cal=None):
    """(pre-market open, after-hours close) in Eastern time, or None when closed all day.
    After-hours ends at 17:00 on a 13:00 early close."""
    s = session(day, cal)
    if not s:
        return None
    return PRE_OPEN, (datetime.time(17, 0) if s[1] < REG_CLOSE else POST_CLOSE)


def phase(local, cal=None):
    """Where an Eastern datetime falls: closed, pre-market, open, after-hours."""
    s = session(local.date(), cal)
    if not s:
        return "closed"
    x = extended(local.date(), cal)
    t = local.time()
    if t < x[0] or t >= x[1]:
        return "closed"
    if t < s[0]:
        return "pre-market"
    if t < s[1]:
        return "open"
    return "after-hours"


def next_open(day, cal=None):
    """"YYYY-MM-DD HH:MM" of the next regular session after `day`, or None."""
    nd = day + datetime.timedelta(days=1)
    for _ in range(20):
        s = session(nd, cal)
        if s:
            return "%s %02d:%02d" % (nd.isoformat(), s[0].hour, s[0].minute)
        nd += datetime.timedelta(days=1)
    return None


def prev_trading_day(day, cal=None):
    d = day - datetime.timedelta(days=1)
    for _ in range(20):
        if session(d, cal):
            return d
        d -= datetime.timedelta(days=1)
    return None


def add_trading_days(day, n, cal=None):
    """The trading day n sessions after `day` (n >= 1)."""
    d = day
    while n > 0:
        d += datetime.timedelta(days=1)
        if session(d, cal):
            n -= 1
    return d


def session_slot(local, interval_min=5, day_open=REG_OPEN):
    """The bar slot of an Eastern time in the regular session: 0 for 09:30, 1 for 09:35 ..."""
    return (minutes_of(local) - minutes_of(day_open)) // interval_min


# ---------------------------------------------------------------- symbols

US_LISTINGS = ("NASDAQ", "NYSE", "AMEX", "ARCA", "NYSE ARCA", "BATS", "CBOE", "OTC")
HOME_LISTING = "NASDAQ"   # a bare ticker is looked up on NASDAQ first
LISTING = {}              # ticker -> its US exchange, learned this run ("NYSE:IBM" given, or found)


def norm_symbol(sym):
    """"aapl", "NASDAQ:AAPL", "brk-b", "BRK/B" -> "AAPL", "BRK.B". A US exchange prefix ("NYSE:IBM")
    is remembered for this run (see tv_name); a foreign one is refused."""
    s = str(sym).strip().upper()
    if ":" in s:
        ex, s = s.split(":", 1)
        if ex not in US_LISTINGS:
            raise USDataError("%r: %s is not a US exchange (want NASDAQ, NYSE or AMEX)" % (sym, ex))
    s = s.replace("/", ".").replace("-", ".")
    if not re.match(r"^[A-Z][A-Z0-9]{0,5}(\.[A-Z]{1,2})?$", s):
        raise USDataError("%r is not a US ticker (want something like AAPL or BRK.B)" % sym)
    return s


def _learn(symbols):
    for x in symbols:
        t = str(x).strip().upper()
        if ":" in t:
            try:
                LISTING[norm_symbol(t)] = t.split(":", 1)[0]
            except USDataError:
                pass


def tv_name(sym):
    """The name TradingView is asked for: EXCHANGE:TICKER. A bare ticker can mean a foreign stock on
    TradingView (SAIL alone is India's NSE:SAIL), so a ticker is always asked for on a US exchange:
    the one given or found earlier this run, else NASDAQ."""
    return "%s:%s" % (LISTING.get(sym, HOME_LISTING), sym)


def is_us(info):
    """True when TradingView's symbol info (chart) or quote fields describe a US listing."""
    c = info.get("country_code") or info.get("country")
    if c:
        return c in ("US", "United States")
    ex = str(info.get("listed_exchange") or "").upper()
    return ex in US_LISTINGS and (info.get("currency_code") or "USD") == "USD"


def where(info):
    """"NSE:SAIL (India)" for an error message."""
    return "%s (%s)" % (info.get("pro_name") or info.get("listed_exchange") or "?",
                        info.get("country") or info.get("country_code") or "?")


# ---------------------------------------------------------------- TradingView socket

def _frame(m, p):
    s = json.dumps({"m": m, "p": p}, separators=(",", ":"))
    return "~m~%d~m~%s" % (len(s), s)


def split_frames(raw):
    """One websocket read -> its messages (dicts) and heartbeats ("~h~N")."""
    out = []
    i = 0
    while i < len(raw):
        m = re.match(r"~m~(\d+)~m~", raw[i:])
        if not m:
            break
        n = int(m.group(1))
        start = i + m.end()
        body = raw[start:start + n]
        i = start + n
        if body.startswith("~h~"):
            out.append(body)
            continue
        try:
            out.append(json.loads(body))
        except ValueError:
            continue
    return out


def _rand(prefix):
    return prefix + "".join(random.choice(string.ascii_lowercase) for _ in range(12))


ANON_TOKEN = "unauthorized_user_token"
LAST = {"delay": None}              # the delay TradingView reported on the last request


def delay_phrase(seconds="last"):
    """" (15 min late)" for a delayed feed, "" for real-time (the US default)."""
    if seconds == "last":
        seconds = LAST["delay"] or 0
    if not seconds:
        return ""
    return " (%d min late)" % (seconds // 60)


def late_sentence(seconds="last"):
    """The sentence the tools print next to a price."""
    ph = delay_phrase(seconds)
    if not ph:
        return "Prices are real-time (Cboe One): still check your broker's quote before you act."
    return "Prices are %s late. Check the live price in your broker app before you act." % ph.strip(" ()").replace(
        " late", "")


def _connect():
    try:
        from websocket import create_connection
    except ImportError:
        raise USDataError("the websocket-client package is missing: pip install websocket-client")
    try:
        return create_connection("wss://%s/socket.io/websocket" % WS_HOST, header=["Origin: https://www.tradingview.com"],
                                 timeout=TIMEOUT)
    except Exception as e:     # proxy refusals, DNS, TLS: all name the host
        raise USDataError("could not reach %s: %s" % (WS_HOST, e))


def _converse(ws, wanted, on_msg, deadline=None):
    """Read until on_msg says every wanted key is done. Answers heartbeats. Stops at an
    overall deadline: heartbeats keep a socket alive forever, so the deadline ends a request
    that never finishes."""
    done = set()
    stop_at = time.time() + (deadline or TIMEOUT)
    while done != wanted:
        if time.time() > stop_at:
            missing = ", ".join(sorted(wanted - done))
            raise USDataError("%s did not finish %s within %d seconds" % (WS_HOST, missing, deadline or TIMEOUT))
        try:
            raw = ws.recv()
        except Exception as e:
            missing = ", ".join(sorted(wanted - done))
            raise USDataError("%s stopped answering before %s finished: %s" % (WS_HOST, missing, e))
        for f in split_frames(raw):
            if isinstance(f, str):
                ws.send("~m~%d~m~%s" % (len(f), f))
                continue
            key = on_msg(f)
            if key:
                done.add(key)


def parse_series(frames):
    """The reader chart() uses, over saved frames (a test hook).
    -> {"bars": [...], "update_mode": str, "info": {...}, "error": str or None}"""
    out = {"bars": {}, "update_mode": None, "info": {}, "error": None}
    for f in frames:
        if not isinstance(f, dict):
            continue
        m, p = f.get("m"), f.get("p") or []
        if m in ("timescale_update", "du") and len(p) > 1:
            for sid, ser in (p[1] or {}).items():
                if isinstance(ser, dict):
                    for row in ser.get("s") or []:
                        v = row.get("v") or []
                        if len(v) >= 5:
                            out["bars"][int(v[0])] = v
        elif m == "symbol_resolved" and len(p) > 2:
            out["info"] = p[2]
        elif m == "series_completed" and len(p) > 2:
            out["update_mode"] = p[2]
        elif m in ("symbol_error", "series_error", "critical_error"):
            out["error"] = " ".join(str(x) for x in p[2:4]) or m
    bars = []
    for t in sorted(out["bars"]):
        v = out["bars"][t]
        bars.append({"t": int(v[0]), "o": float(v[1]), "h": float(v[2]), "l": float(v[3]), "c": float(v[4]),
                     "v": int(v[5]) if len(v) > 5 and v[5] is not None else 0})
    out["bars"] = bars
    return out


def delay_seconds(update_mode):
    """"delayed_streaming_900" -> 900; "streaming" -> 0; unknown -> None."""
    if not update_mode:
        return None
    m = re.search(r"delayed\w*?_(\d+)$", update_mode)
    if m:
        return int(m.group(1))
    return 0 if "streaming" in update_mode else None


NO_RETRY = ("resolve error", "US listing", "no quote")


def _clean(symbols):
    _learn(symbols)
    syms, errors = [], {}
    for s in symbols:
        try:
            ns = norm_symbol(s)
            if ns not in syms:
                syms.append(ns)
        except USDataError as e:
            errors[str(s)] = str(e)
    return syms, errors


def chart(symbols, interval="5m", n_bars=300, extended_hours=False):
    """Bars for one or more US tickers over ONE connection, one attempt.
    -> {"ok": {SYM: series}, "errors": {SYM: reason}}
    series = {"symbol", "interval", "bars": [{"t","o","h","l","c","v"}], "update_mode",
              "delay_seconds", "exchange", "info"}, t = the bar's start in unix seconds (UTC).
    extended_hours=True adds pre-market (04:00) and after-hours (to 20:00) bars."""
    if interval not in INTERVALS:
        raise USDataError("interval must be one of %s" % ", ".join(INTERVALS))
    n_bars = max(1, min(int(n_bars), MAX_BARS))
    syms, errors = _clean(symbols)
    if not syms:
        return {"ok": {}, "errors": errors}
    ok, err = _chart_once(syms, dict((s, tv_name(s)) for s in syms), interval, n_bars, extended_hours)
    # Not on NASDAQ: ask for the bare ticker once and keep it only if TradingView's answer is a US listing.
    other = [s for s in syms if s in err and s not in LISTING and "resolve error" in err[s]]
    if other:
        ok2, err2 = _chart_once(other, dict((s, s) for s in other), interval, n_bars, extended_hours)
        for s in other:
            if s in ok2 and is_us(ok2[s]["info"]):
                LISTING[s] = str(ok2[s]["info"].get("listed_exchange") or HOME_LISTING).upper()
                ok[s] = ok2[s]
                err.pop(s, None)
            elif s in ok2:
                err[s] = ("%s is not on NASDAQ, and TradingView's %s is %s, not a US listing. Give the exchange, "
                          "like NYSE:%s." % (s, s, where(ok2[s]["info"]), s))
            else:
                err[s] = "TradingView has no US listing for %s (tried %s:%s and %s)" % (s, HOME_LISTING, s, s)
    errors.update(err)
    for s in ok:
        if ok[s]["delay_seconds"] is not None:
            LAST["delay"] = ok[s]["delay_seconds"]
    return {"ok": ok, "errors": errors}


def _chart_once(syms, names, interval, n_bars, extended_hours):
    """One connection: {SYM: series}, {SYM: reason}. names = {SYM: what TradingView is asked for}."""
    errors = {}
    tv_iv = INTERVALS[interval][0]
    ws = _connect()
    frames, sess = {}, {}
    try:
        ws.send(_frame("set_auth_token", [ANON_TOKEN]))
        for s in syms:
            cs = _rand("cs_")
            sess[cs] = s
            frames[s] = []
            ws.send(_frame("chart_create_session", [cs, ""]))
            ws.send(_frame("resolve_symbol", [cs, "sds_sym_1", "=" + json.dumps(
                {"symbol": names[s], "adjustment": "splits",
                 "session": "extended" if extended_hours else "regular"})]))
            ws.send(_frame("create_series", [cs, "sds_1", "s1", "sds_sym_1", tv_iv, n_bars]))

        def on_msg(f):
            p = f.get("p") or []
            s = sess.get(p[0] if p and isinstance(p[0], str) else None)
            if not s:
                return None
            frames[s].append(f)
            if f.get("m") in ("series_completed", "series_error", "critical_error", "symbol_error"):
                return s
            return None

        _converse(ws, set(syms), on_msg, deadline=TIMEOUT + 2 * len(syms))
    finally:
        try:
            ws.close()
        except Exception:
            pass
    ok = {}
    for s in syms:
        r = parse_series(frames[s])
        if r["error"]:
            errors[s] = "TradingView: %s for %s (is it a US ticker?)" % (r["error"], names[s])
            continue
        if not r["bars"]:
            errors[s] = "TradingView sent no %s bars for %s" % (interval, s)
            continue
        info = r["info"]
        ok[s] = {"symbol": s, "interval": interval, "bars": r["bars"], "update_mode": r["update_mode"],
                 "delay_seconds": delay_seconds(r["update_mode"]),
                 "exchange": info.get("listed_exchange") or info.get("exchange"), "info": info,
                 "extended": bool(extended_hours)}
    return ok, errors


def chart_one(sym, interval="5m", n_bars=300, extended_hours=False):
    """One ticker; raises USDataError instead of returning an error map."""
    r = chart([sym], interval, n_bars, extended_hours)
    s = norm_symbol(sym)
    if s in r["ok"]:
        return r["ok"][s]
    raise USDataError(r["errors"].get(s) or next(iter(r["errors"].values()), "no data for %s" % s))


def chart_many(symbols, interval="5m", n_bars=300, extended_hours=False, batch=BATCH, progress=None):
    """Many tickers, `batch` per connection. A batch that fails as a whole is tried once more,
    ticker by ticker failures once more together. -> {"ok", "errors"} like chart()."""
    syms, errors = _clean(symbols)
    ok = {}
    for k in range(0, len(syms), batch):
        part = syms[k:k + batch]
        try:
            r = chart(part, interval, n_bars, extended_hours)
        except USDataError as e:
            r = {"ok": {}, "errors": dict((s, str(e)) for s in part)}
        if r["errors"]:
            retry = [s for s in r["errors"] if not any(x in r["errors"][s] for x in NO_RETRY)]
            if retry:
                try:
                    again = chart(retry, interval, n_bars, extended_hours)
                    r["ok"].update(again["ok"])
                    for s in retry:
                        if s in again["ok"]:
                            r["errors"].pop(s, None)
                        elif s in again["errors"]:
                            r["errors"][s] = again["errors"][s]
                except USDataError:
                    pass
        ok.update(r["ok"])
        errors.update(r["errors"])
        if progress:
            progress(min(k + batch, len(syms)), len(syms))
    return {"ok": ok, "errors": errors}


def quote(symbols):
    """Everything TradingView's quote session knows for each ticker: last price (lp, lp_time),
    bid/ask, pre-market and after-hours price (rtc), update_mode and about 1,400 fundamentals
    (earnings_release_next_date, earnings_per_share_fq_h, total_revenue_fq_h, ...).
    -> {"ok": {SYM: fields}, "errors": {SYM: reason}}"""
    syms, errors = _clean(symbols)
    if not syms:
        return {"ok": {}, "errors": errors}
    ok, err = _quote_once(syms, dict((s, tv_name(s)) for s in syms))
    other = [s for s in syms if s in err and s not in LISTING]
    if other:
        ok2, err2 = _quote_once(other, dict((s, s) for s in other))
        for s in other:
            if s in ok2 and is_us(ok2[s]):
                LISTING[s] = str(ok2[s].get("listed_exchange") or HOME_LISTING).upper()
                ok[s] = ok2[s]
                err.pop(s, None)
            elif s in ok2:
                err[s] = ("%s is not on NASDAQ, and TradingView's %s is %s, not a US listing. Give the exchange, "
                          "like NYSE:%s." % (s, s, where(ok2[s]), s))
    errors.update(err)
    for s in ok:
        d = delay_seconds(ok[s].get("update_mode"))
        if d is not None:
            LAST["delay"] = d
    return {"ok": ok, "errors": errors}


def _quote_once(syms, names):
    errors = {}
    qs = _rand("qs_")
    vals = dict((s, {}) for s in syms)
    status = {}
    ws = _connect()
    try:
        ws.send(_frame("set_auth_token", [ANON_TOKEN]))
        ws.send(_frame("quote_create_session", [qs]))
        ws.send(_frame("quote_add_symbols", [qs] + [names[s] for s in syms]))
        seen = set()

        def key(n):
            n = str(n)
            if n in vals:
                return n
            n = n.split(":")[-1]
            return n if n in vals else None

        def on_msg(f):
            p = f.get("p") or []
            if f.get("m") == "qsd" and len(p) > 1 and isinstance(p[1], dict):
                n = key(p[1].get("n", ""))
                if n:
                    status[n] = p[1].get("s")
                    vals[n].update(p[1].get("v") or {})
                    if status[n] == "error" and n not in seen:   # no quote_completed follows an error
                        seen.add(n)
                        return n
            elif f.get("m") == "quote_completed" and len(p) > 1:
                n = key(p[1])
                if n and n not in seen:
                    seen.add(n)
                    return n
            return None

        _converse(ws, set(syms), on_msg, deadline=TIMEOUT + len(syms))
    finally:
        try:
            ws.close()
        except Exception:
            pass
    ok = {}
    for s in syms:
        if status.get(s) == "error" or not vals[s]:
            errors[s] = "TradingView has no quote for %s (is it a US ticker?)" % names[s]
        else:
            ok[s] = vals[s]
    return ok, errors


# ---------------------------------------------------------------- Yahoo-shaped charts for the tools

def to_chart_json(series, now_utc=None, prev_close=None):
    """A series -> the chart JSON the tools read (Yahoo's v8 layout, as in the EGX pack, so one
    parser and one fixture format serve every tool)."""
    bars = series["bars"]
    step = INTERVALS[series["interval"]][1]
    last = bars[-1] if bars else None
    data_time = None
    if last:
        data_time = last["t"] + (step if series["interval"] in INTRADAY else 0)
        if now_utc is not None:
            data_time = min(data_time, ts_of(now_utc))
    prev = prev_close if prev_close is not None else series.get("prev_close")
    meta = {"symbol": series["symbol"], "exchangeName": series.get("exchange") or MARKET, "currency": CURRENCY,
            "exchangeTimezoneName": TZ_NAME, "dataGranularity": series["interval"],
            "regularMarketTime": data_time, "regularMarketPrice": last["c"] if last else None,
            "previousClose": prev, "chartPreviousClose": prev, "source": "tradingview",
            "updateMode": series.get("update_mode"), "delaySeconds": series.get("delay_seconds"),
            "extendedHours": bool(series.get("extended"))}
    return {"chart": {"result": [{"meta": meta, "timestamp": [b["t"] for b in bars],
                                  "indicators": {"quote": [{"open": [b["o"] for b in bars],
                                                            "high": [b["h"] for b in bars],
                                                            "low": [b["l"] for b in bars],
                                                            "close": [b["c"] for b in bars],
                                                            "volume": [b["v"] for b in bars]}]}}],
                      "error": None}}


def chart_text(sym, interval="5m", n_bars=300, now_utc=None, with_prev_close=True, extended_hours=False):
    """One ticker's chart as JSON text (the tools' format). Intraday charts carry the last daily close
    before the last bar's day as previousClose (a second request; None when that one fails).
    Raises USDataError."""
    series = chart_one(sym, interval, n_bars, extended_hours=extended_hours)
    if with_prev_close and interval in INTRADAY and series["bars"]:
        try:
            daily = chart_one(sym, "1d", 10)
            series["prev_close"] = prev_close_of(daily["bars"], et_of_ts(series["bars"][-1]["t"]).date())
        except USDataError:
            series["prev_close"] = None
    return json.dumps(to_chart_json(series, now_utc))


def bars_of_chart(doc):
    """Chart JSON (the tools' format) -> ([{t,o,h,l,c,v}], meta)."""
    r = doc["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    out = []
    for i, t in enumerate(r.get("timestamp") or []):
        row = [q[k][i] for k in ("open", "high", "low", "close")]
        if t is None or None in row:
            continue
        out.append({"t": int(t), "o": float(row[0]), "h": float(row[1]), "l": float(row[2]), "c": float(row[3]),
                    "v": int(q["volume"][i] or 0)})
    return out, r.get("meta") or {}


def prev_close_of(daily_bars, day):
    """The last daily close before an Eastern date."""
    prev = None
    for b in daily_bars:
        if et_of_ts(b["t"]).date() < day:
            prev = b["c"]
    return prev


def regular_only(bars, cal=None):
    """Intraday bars inside each day's regular session (drops pre-market and after-hours)."""
    out = []
    for b in bars:
        local = et_of_ts(b["t"])
        s = session(local.date(), cal)
        if s and s[0] <= local.time() < s[1]:
            out.append(b)
    return out


def bars_for_days(interval, days):
    """How many bars cover `days` regular sessions (6.5 hours each), capped at the limit."""
    step = INTERVALS[interval][1]
    if interval in INTRADAY:
        per = (6 * 3600 + 30 * 60) // step + 1
        return min(MAX_BARS, per * (days + 1))
    return min(MAX_BARS, days + 5)


def delay_note(seconds):
    if seconds is None:
        return "delay unknown"
    if seconds <= 0:
        return "real-time"
    return "DELAYED %d min" % (seconds // 60)


# ---------------------------------------------------------------- HTTP: screener, headlines, SEC

def _http(url, data=None, host=None, timeout=TIMEOUT, headers=None):
    hdr = {"User-Agent": UA, "Accept": "application/json", "Origin": "https://www.tradingview.com"}
    hdr.update(headers or {})
    hdr = dict((k, v) for k, v in hdr.items() if v is not None)
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        hdr["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdr)
    host = host or url.split("/")[2]
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        e.close()
        raise USDataError("%s answered HTTP %d" % (host, e.code))
    except urllib.error.URLError as e:
        raise USDataError("could not reach %s: %s" % (host, e.reason))
    except OSError as e:
        raise USDataError("network error from %s: %s" % (host, e))


UNIVERSE_COLUMNS = ["name", "description", "type", "exchange", "close", "change", "volume", "Value.Traded",
                    "average_volume_10d_calc", "average_volume_30d_calc", "relative_volume_10d_calc",
                    "market_cap_basic", "sector", "industry", "ATR", "gap", "premarket_change", "premarket_gap",
                    "premarket_volume", "premarket_close", "float_shares_outstanding",
                    "earnings_release_next_date", "earnings_release_date", "RSI", "SMA20", "SMA50", "SMA200",
                    "high", "low", "open", "price_52_week_high", "price_52_week_low", "postmarket_change"]
EXCHANGES = ("NASDAQ",)


def scan_request(columns=None, limit=1000, exchanges=EXCHANGES, min_price=None, min_value=None,
                 sort_by="Value.Traded", extra=None):
    flt = [{"left": "exchange", "operation": "in_range", "right": list(exchanges)},
           {"left": "type", "operation": "in_range", "right": ["stock", "dr"]},
           {"left": "is_primary", "operation": "equal", "right": True}]
    if min_price:
        flt.append({"left": "close", "operation": "egreater", "right": float(min_price)})
    if min_value:
        flt.append({"left": "Value.Traded", "operation": "egreater", "right": float(min_value)})
    flt += extra or []
    return {"filter": flt, "columns": columns or UNIVERSE_COLUMNS,
            "sort": {"sortBy": sort_by, "sortOrder": "desc"}, "range": [0, int(limit)]}


def parse_scan(text, columns=None):
    """Screener JSON -> [{"symbol", <column>: value, ...}] (TradingView's "name" is the ticker)."""
    columns = columns or UNIVERSE_COLUMNS
    try:
        doc = json.loads(text)
    except ValueError:
        raise USDataError("%s returned something that is not JSON" % SCAN_HOST)
    rows = []
    for r in doc.get("data") or []:
        d = dict(zip(columns, r.get("d") or []))
        sym = str(r.get("s", "")).split(":")[-1]
        if not sym:
            continue
        d["symbol"] = sym.replace("/", ".")
        rows.append(d)
    return rows


def universe(columns=None, exchanges=EXCHANGES, limit=1000, min_price=None, min_value=None, sort_by="Value.Traded",
             extra=None):
    """US stocks from TradingView's screener, most traded in dollars first. One request."""
    text = _http("https://%s/america/scan" % SCAN_HOST,
                 scan_request(columns, limit, exchanges, min_price, min_value, sort_by, extra))
    return parse_scan(text, columns)


def news_url(sym=None, exchange=None):
    base = "https://%s/v2/headlines?client=web&lang=en&streaming=false" % NEWS_HOST
    if sym:
        t = norm_symbol(sym)
        return base + "&symbol=%s:%s" % (exchange or LISTING.get(t, HOME_LISTING), t)
    return base + "&category=stock&market_country=US"


def parse_news(text):
    """Headlines JSON -> [{"id","title","provider","published","symbols","url","urgency"}]."""
    try:
        doc = json.loads(text)
    except ValueError:
        raise USDataError("%s returned something that is not JSON" % NEWS_HOST)
    items = doc.get("items", []) if isinstance(doc, dict) else (doc or [])
    out = []
    for it in items:
        if not isinstance(it, dict) or not it.get("title"):
            continue
        link = it.get("link") or it.get("storyPath") or ""
        if link.startswith("/"):
            link = "https://www.tradingview.com" + link
        out.append({"id": str(it.get("id", "")), "title": " ".join(str(it["title"]).split()),
                    "provider": it.get("provider") or it.get("source") or "",
                    "published": int(it.get("published") or 0), "urgency": it.get("urgency"),
                    "symbols": [s.get("symbol") for s in it.get("relatedSymbols") or [] if s.get("symbol")],
                    "url": link})
    return out


def headlines(sym=None, exchange=None):
    """Headlines for one US ticker (the exchange it is listed on: NASDAQ, NYSE, AMEX), or for
    the US market when sym is None."""
    return parse_news(_http(news_url(sym, exchange)))


def sec_user_agent(cfg=None):
    """The SEC asks automated clients to name themselves. Set "sec_user_agent" in your config to
    something like "Your Name you@example.com"; a generic name is used otherwise."""
    ua = str((cfg or {}).get("sec_user_agent") or "").strip()
    return ua or "nasdaq-trader-skill personal-research admin@example.com"


def sec_get(url, cfg=None, timeout=TIMEOUT):
    """GET an SEC EDGAR URL (www.sec.gov, data.sec.gov, efts.sec.gov). Text, one attempt."""
    host = url.split("/")[2]
    if host not in SEC_HOSTS:
        raise USDataError("not an SEC EDGAR address: %s" % url)
    return _http(url, host=host, timeout=timeout,
                 headers={"User-Agent": sec_user_agent(cfg), "Accept": "*/*", "Accept-Encoding": "gzip",
                          "Origin": None})


SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
SEC_MAP_DAYS = 7          # the ticker -> CIK list is kept this long in trader-us/state/sec_tickers.json

ITEMS_8K = {
    "1.01": "material agreement", "1.02": "agreement ended", "1.03": "bankruptcy",
    "1.05": "cybersecurity incident", "2.01": "acquisition or sale completed", "2.02": "results",
    "2.03": "new debt", "2.04": "debt accelerated", "2.05": "restructuring", "2.06": "impairment",
    "3.01": "delisting notice", "3.02": "unregistered share sale", "3.03": "shareholder rights changed",
    "4.01": "auditor changed", "4.02": "past results not reliable (restatement)", "5.01": "change of control",
    "5.02": "director or officer change", "5.03": "bylaws changed", "5.07": "shareholder vote",
    "7.01": "Reg FD disclosure", "8.01": "other events", "9.01": "exhibits"}
ITEMS_8K_IMPORTANT = ("1.03", "1.05", "2.01", "2.02", "2.04", "2.06", "3.01", "4.02", "5.01")

FORMS = {
    "8-K": "current report", "6-K": "foreign issuer report", "10-Q": "quarterly report", "10-K": "annual report",
    "20-F": "annual report (foreign)", "40-F": "annual report (Canada)", "S-1": "registration: an offering",
    "F-1": "registration: an offering", "S-3": "shelf registration: shares may be sold",
    "F-3": "shelf registration: shares may be sold", "424B1": "prospectus: an offering", "424B2": "prospectus",
    "424B3": "prospectus", "424B4": "prospectus: an offering priced", "424B5": "prospectus: an offering",
    "424B7": "prospectus: a resale", "SC 13D": "a 5%+ holder with plans (activist)", "SCHEDULE 13D":
    "a 5%+ holder with plans (activist)", "SC 13G": "a passive 5%+ holder", "SCHEDULE 13G": "a passive 5%+ holder",
    "SC TO-T": "a tender offer for the shares", "SC 14D9": "the company's answer to a tender offer",
    "25-NSE": "delisting", "25": "delisting", "DEFM14A": "merger vote proxy", "4": "insider trade",
    "144": "an insider plans to sell", "S-8": "shares for employees", "DEF 14A": "annual meeting proxy"}
OFFERING_FORMS = ("S-1", "F-1", "S-3", "F-3", "424B1", "424B4", "424B5")


def parse_sec_tickers(text):
    """The SEC's company_tickers_exchange.json (or company_tickers.json) -> {TICKER: {"cik": int,
    "name": str, "exchange": "Nasdaq" / "NYSE" / "CBOE" / "OTC" / None}} ("BRK-B" -> "BRK.B")."""
    try:
        doc = json.loads(text)
    except ValueError:
        raise USDataError("www.sec.gov sent a ticker list that is not JSON")
    out = {}
    if isinstance(doc, dict) and isinstance(doc.get("fields"), list) and isinstance(doc.get("data"), list):
        for row in doc["data"]:
            r = dict(zip(doc["fields"], row))
            try:
                out.setdefault(norm_symbol(str(r.get("ticker") or "")),
                               {"cik": int(r["cik"]), "name": str(r.get("name") or ""), "exchange": r.get("exchange")})
            except (USDataError, KeyError, TypeError, ValueError):
                continue
        return out
    for k, v in (doc.items() if isinstance(doc, dict) else enumerate(doc)):
        try:
            if "cik" in v:          # a list this module saved: {TICKER: {"cik", "name", "exchange"}}
                out[norm_symbol(k)] = {"cik": int(v["cik"]), "name": str(v.get("name") or ""),
                                       "exchange": v.get("exchange")}
                continue
            t = norm_symbol(str(v.get("ticker") or ""))
            out.setdefault(t, {"cik": int(v["cik_str"]), "name": str(v.get("title") or "")})
        except (USDataError, KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def sec_ticker_map(cfg=None, cache=None, text=None):
    """{TICKER: {"cik", "name"}}. text = a saved company_tickers.json (offline). Otherwise the copy in
    `cache` (default trader-us/state/sec_tickers.json) when under SEC_MAP_DAYS old, else one request
    to www.sec.gov, saved there."""
    if text is not None:
        return parse_sec_tickers(text)
    path = os.path.join(WORK, "state", "sec_tickers.json") if cache is None else cache
    if path and os.path.exists(path) and time.time() - os.path.getmtime(path) < SEC_MAP_DAYS * 86400:
        m = read_json(path, None)
        if isinstance(m, dict) and m:
            return m
    m = parse_sec_tickers(sec_get(SEC_TICKERS_URL, cfg))
    if path:
        try:
            write_json(path, m)
        except OSError:
            pass
    return m


def sec_raw_url(url):
    """The filed XML behind EDGAR's rendered page: .../xslF345X06/form4.xml -> .../form4.xml."""
    head, _, name = url.rpartition("/")
    folder, _, sub = head.rpartition("/")
    return "%s/%s" % (folder, name) if sub.lower().startswith("xsl") else url


def sec_filings_url(cik):
    return "https://data.sec.gov/submissions/CIK%010d.json" % int(cik)


def parse_filings(text):
    """data.sec.gov submissions JSON -> the recent filings, newest first:
    [{"form", "filed" (date), "accepted" (UTC "YYYY-MM-DDTHH:MM:SSZ"), "accession", "items" (8-K item
    numbers), "description", "url" (the main document), "index" (the filing's page), "company", "cik"}]."""
    try:
        doc = json.loads(text)
    except ValueError:
        raise USDataError("data.sec.gov sent filings that are not JSON")
    cik = int(doc.get("cik") or 0)
    r = (doc.get("filings") or {}).get("recent") or {}
    accs = r.get("accessionNumber") or []

    def col(k, i):
        v = r.get(k) or []
        return v[i] if i < len(v) else None
    out = []
    for i, acc in enumerate(accs):
        folder = "https://www.sec.gov/Archives/edgar/data/%d/%s" % (cik, str(acc).replace("-", ""))
        main = col("primaryDocument", i) or ""
        acc_t = str(col("acceptanceDateTime", i) or "")
        out.append({"form": str(col("form", i) or ""), "filed": col("filingDate", i),
                    "accepted": (acc_t[:19] + "Z") if len(acc_t) >= 19 else None, "accession": acc,
                    "items": [x.strip() for x in str(col("items", i) or "").split(",") if x.strip()],
                    "description": str(col("primaryDocDescription", i) or ""),
                    "url": "%s/%s" % (folder, main) if main else "%s/%s-index.htm" % (folder, acc),
                    "index": "%s/%s-index.htm" % (folder, acc), "company": doc.get("name") or "", "cik": cik})
    out.sort(key=lambda f: f["accepted"] or "", reverse=True)
    return out


def sec_filings(sym, cfg=None, tickers=None):
    """The recent SEC filings of one US ticker (two requests at most: the ticker list, when not cached,
    and the company's submissions)."""
    t = norm_symbol(sym)
    tickers = tickers if tickers is not None else sec_ticker_map(cfg)
    co = tickers.get(t)
    if not co:
        raise USDataError("the SEC's ticker list has no %s (a fund, a foreign listing or a new ticker?)" % t)
    return parse_filings(sec_get(sec_filings_url(co["cik"]), cfg))


def filing_label(f):
    """"8-K results, exhibits" / "S-3 shelf registration: shares may be sold"."""
    form = f["form"]
    if form.startswith("8-K") and f.get("items"):
        return "%s %s" % (form, ", ".join(ITEMS_8K.get(i, "item " + i) for i in f["items"] if i != "9.01")
                          or "exhibits")
    base = form.replace("/A", "")
    what = FORMS.get(base) or FORMS.get(base[:5]) or f.get("description") or ""
    return ("%s %s" % (form, what)).strip()


def filing_important(f):
    form = f["form"].replace("/A", "")
    if form.startswith("8-K"):
        return any(i in ITEMS_8K_IMPORTANT for i in f.get("items") or [])
    return form in OFFERING_FORMS or form in ("SC 13D", "SCHEDULE 13D", "SC TO-T", "25-NSE", "25", "10-K", "10-Q",
                                              "6-K", "20-F", "40-F", "DEFM14A")


# ---------------------------------------------------------------- notifications (Mac sound + phone)

NTFY_HOST = "ntfy.sh"


def notify_settings(cfg):
    """From the config: "notify_mac" (true), "notify_sound" ("Glass"), "notify_ntfy_topic" (none)."""
    cfg = cfg or {}
    return {"mac": cfg.get("notify_mac", True), "sound": str(cfg.get("notify_sound") or "Glass"),
            "topic": str(cfg.get("notify_ntfy_topic") or "").strip()}


def _applescript_text(s):
    return '"%s"' % str(s).replace("\\", "\\\\").replace('"', '\\"')


def notify(title, body, cfg=None, urgent=False, _run=None, _open=None):
    """Ring an alert: a macOS notification with a sound, and a push to your phone through ntfy
    (https://ntfy.sh/<your topic>) when "notify_ntfy_topic" is set. One attempt each, never raises.
    -> (sent: list of channel names, errors: list of strings)"""
    st = notify_settings(cfg)
    sent, errors = [], []
    if st["mac"] and sys.platform == "darwin":
        import subprocess
        run = _run or subprocess.run
        script = "display notification %s with title %s sound name %s" % (
            _applescript_text(body[:240]), _applescript_text(title[:80]), _applescript_text(st["sound"]))
        try:
            run(["osascript", "-e", script], check=True, timeout=10,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            sent.append("mac")
        except Exception as e:
            errors.append("Mac notification failed: %s" % e)
    if st["topic"]:
        if not re.match(r"^[A-Za-z0-9_-]{8,64}$", st["topic"]):
            errors.append("notify_ntfy_topic must be 8 to 64 letters, digits, - or _")
        else:
            req = urllib.request.Request("https://%s/%s" % (NTFY_HOST, st["topic"]), data=body.encode("utf-8"),
                                         headers={"Title": title.encode("ascii", "replace").decode("ascii")[:80],
                                                  "Priority": "urgent" if urgent else "high",
                                                  "Tags": "rotating_light" if urgent else "bell"})
            try:
                with (_open or urllib.request.urlopen)(req, timeout=10) as r:
                    r.read()
                sent.append("phone")
            except Exception as e:
                errors.append("phone push to %s failed: %s" % (NTFY_HOST, getattr(e, "reason", e)))
    return sent, errors


def new_topic():
    """A random, hard-to-guess ntfy topic name (anyone who knows it can read the alerts)."""
    return "us-" + "".join(random.SystemRandom().choice(string.ascii_lowercase + string.digits) for _ in range(20))


# ---------------------------------------------------------------- config and files

def read_config(path=None, fallback=True):
    """Your config (trader-us/config.json), else the shipped example (paper, safe limits).
    -> (config dict, the path it came from)"""
    for p in ([path] if path else []) + [CONFIG] + ([EXAMPLE_CONFIG] if fallback else []):
        if p and os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                doc = json.load(fh)
            if not isinstance(doc, dict):
                raise USDataError("%s is not a JSON object" % p)
            return doc, p
    return {}, None


def ensure_config(path=None):
    """Create trader-us/config.json from the example the first time. -> (path, created?)"""
    path = path or CONFIG
    if os.path.exists(path):
        return path, False
    with open(EXAMPLE_CONFIG, encoding="utf-8") as fh:
        text = fh.read()
    write_text(path, text)
    return path, True


def read_text(path):
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write_text(path, text):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    if path.endswith(".gz"):
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            fh.write(text)
    else:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
    os.replace(tmp, path)


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    return json.loads(read_text(path))


def write_json(path, doc):
    write_text(path, json.dumps(doc, indent=1, ensure_ascii=False) + "\n")


def money(x):
    """$1,234.56 (and -$12.30)."""
    return ("-$" if x < 0 else "$") + "{:,.2f}".format(abs(x))


def px(x):
    """A share price: $123.45, or $0.4567 under a dollar (sub-dollar stocks quote in hundredths of a cent)."""
    if x is None:
        return "-"
    return ("$%.4f" % x) if abs(x) < 1 and x != 0 else ("$%.2f" % x)


def session_cairo(day, cal=None):
    """(open, close) of the regular session on Cairo's clock, as "HH:MM" strings, or None."""
    s = session(day, cal)
    if not s:
        return None
    return cairo_hm(s[0], day), cairo_hm(s[1], day)


def six_hour_weeks(year):
    """[(first day, last day)] of the weekdays in `year` when the US open is 15:30 in Cairo, not
    16:30 (New York has moved its clocks and Cairo has not, or the other way round)."""
    out, run = [], None
    d = datetime.date(year, 1, 1)
    while d.year == year:
        if d.weekday() < 5 and cairo_gap(et_to_utc(datetime.datetime.combine(d, REG_OPEN))) != 7:
            run = [run[0] if run else d, d]
        elif d.weekday() < 5 and run:
            out.append(tuple(run))
            run = None
        d += datetime.timedelta(days=1)
    if run:
        out.append(tuple(run))
    return out


def bar_stamp(ts, interval="5m"):
    """A bar's start as you read it: "2026-12-07 16:35 Cairo (09:35 ET)"; a daily bar: its date."""
    if interval not in INTRADAY:
        return et_of_ts(ts).strftime("%Y-%m-%d")
    return cairo_stamp(utc_of(ts))


def your_clock(utc):
    """HH:MM in Cairo (the clock you live by), whatever this computer's own clock says."""
    return to_cairo(utc).strftime("%H:%M")


def et_and_yours(utc):
    """"16:35 Cairo (09:35 ET)": Cairo first, New York in brackets."""
    return cairo_et(utc)


# ---------------------------------------------------------------- commands

def status_lines(now_utc, cal=None, delay=None):
    cal = cal or load_calendar()
    local = to_et(now_utc)
    day = local.date()
    out = ["Now  %s  (New York UTC%+d, Cairo UTC%+d: Cairo is %d hours ahead)" % (
        cairo_et(now_utc, date=True), et_offset(now_utc), cairo_offset(now_utc), cairo_gap(now_utc))]
    s = session(day, cal)
    if not s:
        out.append("US market closed today: %s. Next open %s." % (trading_day(day, cal)[1],
                                                                    et_clock(next_open(day, cal), date=True)))
    else:
        o = datetime.datetime.combine(day, s[0])
        c = datetime.datetime.combine(day, s[1])
        tag = " (early close)" if is_short_day(day, cal) else ""
        ph = phase(local, cal)
        if local < o:
            out.append("%s. Opens at %s, closes %s%s: %d minutes to the open." % (
                "PRE-MARKET" if ph == "pre-market" else "Before the pre-market", et_clock(s[0], day),
                et_clock(s[1], day), tag, (o - local).total_seconds() // 60))
        elif local < c:
            out.append("OPEN until %s%s: %d minutes left." % (et_clock(s[1], day), tag,
                                                              (c - local).total_seconds() // 60))
        else:
            out.append("Closed at %s%s. Next open %s." % (
                et_clock(s[1], day), " (after-hours trading until %s)" % et_clock(extended(day, cal)[1], day)
                if ph == "after-hours" else "", et_clock(next_open(day, cal), date=True)))
    if not calendar_known(day, cal):
        out.append("The exchange holiday list runs through %s: the rules decide after that. Run calendar --refresh."
                   % (cal.get("known_through") or "nothing"))
    if delay is not None:
        out.append("TradingView data: %s (Cboe One prices; intraday volume is Cboe's share only)." % delay_note(delay))
    return out


def cmd_status(a):
    delay = None
    try:
        delay = chart_one(a.symbol, "1m", 2)["delay_seconds"]
    except USDataError as e:
        print("Data check failed: %s" % e)
    for line in status_lines(utc_now(), delay=delay):
        print(line)
    return 0


def cmd_chart(a):
    n = a.bars or (bars_for_days(a.interval, a.days) if a.days else 60)
    r = chart_many(a.symbols, a.interval, n, a.extended)
    for s, ser in sorted(r["ok"].items()):
        if a.save:
            path = a.save if len(a.symbols) == 1 else os.path.join(a.save, "%s-%s.json.gz" % (s, a.interval))
            write_text(path, json.dumps(to_chart_json(ser)))
            print("%s: %d %s bars -> %s (%s)" % (s, len(ser["bars"]), a.interval, path, delay_note(ser["delay_seconds"])))
            continue
        print("%s (%s)  %d %s bars, %s" % (s, ser.get("exchange"), len(ser["bars"]), a.interval,
                                           delay_note(ser["delay_seconds"])))
        for b in ser["bars"][-a.show:]:
            print("  %s  O %.2f  H %.2f  L %.2f  C %.2f  V %d" % (
                bar_stamp(b["t"], a.interval), b["o"], b["h"], b["l"], b["c"], b["v"]))
    for s, e in sorted(r["errors"].items()):
        print("%s  ERROR: %s" % (s, e))
    return 1 if r["errors"] else 0


QUOTE_FIELDS = ["description", "exchange", "lp", "lp_time", "ch", "chp", "bid", "ask", "rtc", "rchp", "volume",
                "update_mode", "current_session", "market_cap_basic", "price_earnings_ttm", "earnings_per_share_fq",
                "earnings_release_date", "earnings_release_next_date", "sector", "industry", "currency_code"]


def cmd_quote(a):
    r = quote(a.symbols)
    for s, v in sorted(r["ok"].items()):
        if a.json:
            print(json.dumps({s: v}, ensure_ascii=False))
            continue
        print(s)
        for k in QUOTE_FIELDS:
            if k in v:
                val = v[k]
                if k.endswith(("_time", "_date")) and isinstance(val, (int, float)):
                    val = cairo_et(utc_of(val), date=True)
                print("  %-28s %s" % (k, val))
    for s, e in sorted(r["errors"].items()):
        print("%s  ERROR: %s" % (s, e))
    return 1 if r["errors"] else 0


def cmd_universe(a):
    rows = universe(exchanges=tuple(a.exchange), limit=a.limit, min_price=a.min_price)
    if a.save:
        write_text(a.save, json.dumps(rows, ensure_ascii=False, indent=1))
        print("Wrote %d US stocks to %s." % (len(rows), a.save))
        return 0
    for r in rows[:a.top]:
        print("%-6s  %-40s  %9s  %s traded" % (r["symbol"], str(r.get("description") or "")[:40],
                                               "%.2f" % r["close"] if r.get("close") is not None else "-",
                                               money(r.get("Value.Traded") or 0)))
    print("%d stocks on %s (most traded in dollars first)." % (len(rows), ", ".join(a.exchange)))
    return 0


def cmd_setup(a):
    path, created = ensure_config(a.config)
    cfg, _ = read_config(path, fallback=False)
    print("%s %s." % ("Made" if created else "Kept your", path))
    if created:
        print("It is a copy of nasdaq-budget/config.example.json: paper trading, the edge gate on, a stop on "
              "every trade.")
    print("Set these to your own before you size a trade (USD):")
    for k in ("budget", "max_loss_per_trade_usd", "max_daily_loss_usd", "max_trades_per_day", "account_type",
              "broker_enforces_pdt", "commission_per_share"):
        print("  %-24s %s" % (k, json.dumps(cfg.get(k))))
    print("paper is %s. Nothing here places an order or connects to a broker; never put a login or a password in "
          "this file." % json.dumps(cfg.get("paper", True)))
    return 0


def cmd_calendar(a):
    if a.refresh:
        ser = chart_one(a.symbol, "1d", 2)
        doc = calendar_from_symbol_info(ser["info"], utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"))
        if not doc["holidays"]:
            raise USDataError("TradingView sent no holiday list; the calendar was not changed")
        path = a.out or LOCAL_CALENDAR
        write_text(path, json.dumps(doc, indent=1) + "\n")
        print("Wrote %s: %d holidays through %s, %d early closes." % (
            path, len(doc["holidays"]), doc["known_through"], len(doc["early_closes"])))
        _CAL.clear()
    cal = load_calendar()
    for line in status_lines(utc_now(), cal):
        print(line)
    year = to_et(utc_now()).year
    for y in (year, year + 1):
        if calendar_known(datetime.date(y, 1, 1), cal):
            hol = [h for h in cal["holidays"] if h.startswith(str(y))]
            ec = sorted(d for d in cal.get("early_closes") or {} if d.startswith(str(y)))
            src = cal.get("_path")
        else:
            hol, ec, src = rule_holidays(y), rule_early_closes(y), "the rules"
        print("%d holidays (%s): %s" % (y, src, ", ".join(hol) or "none"))
        print("%d early closes at 13:00 ET (20:00 Cairo): %s" % (y, ", ".join(ec) or "none"))
    print("The open in Cairo time: 16:30 (23:00 close) most of the year; 15:30 (22:00 close) when Cairo is "
          "only 6 hours ahead:")
    for y in (year, year + 1):
        for a_, b_ in six_hour_weeks(y):
            print("  %s to %s: open 15:30 Cairo, close 22:00 Cairo" % (a_.isoformat(), b_.isoformat()))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="US market data: prices, calendar, screener (TradingView, real-time).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("status", help="is the market open, and how late is the data?")
    p.add_argument("--symbol", default="AAPL")
    p = sub.add_parser("chart", help="OHLCV bars for one or more tickers")
    p.add_argument("symbols", nargs="+")
    p.add_argument("--interval", choices=sorted(INTERVALS), default="5m")
    p.add_argument("--bars", type=int, help="how many bars (max %d)" % MAX_BARS)
    p.add_argument("--days", type=int, help="enough bars for this many sessions")
    p.add_argument("--extended", action="store_true", help="include pre-market and after-hours bars")
    p.add_argument("--show", type=int, default=5, help="print the last N bars")
    p.add_argument("--save", help="write chart JSON (.json or .json.gz; a folder for several tickers)")
    p = sub.add_parser("quote", help="last price, earnings and fundamentals")
    p.add_argument("symbols", nargs="+")
    p.add_argument("--json", action="store_true", help="every field TradingView sends")
    p = sub.add_parser("universe", help="every stock on the exchange, most traded first")
    p.add_argument("--exchange", nargs="+", default=list(EXCHANGES), choices=["NASDAQ", "NYSE", "AMEX"])
    p.add_argument("--top", type=int, default=40)
    p.add_argument("--limit", type=int, default=1000)
    p.add_argument("--min-price", type=float)
    p.add_argument("--save")
    p = sub.add_parser("setup", help="make trader-us/config.json from the example (never overwrites yours)")
    p.add_argument("--config", default=CONFIG)
    p = sub.add_parser("calendar", help="session hours, holidays and early closes")
    p.add_argument("--refresh", action="store_true", help="re-read them from TradingView")
    p.add_argument("--out")
    p.add_argument("--symbol", default="AAPL")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"status": cmd_status, "chart": cmd_chart, "quote": cmd_quote, "universe": cmd_universe,
                "calendar": cmd_calendar, "setup": cmd_setup}[a.cmd](a)
    except USDataError as e:
        print("us_data.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
