#!/usr/bin/env python3
"""News monitor for nasdaq-news: US stocks.

Watches headlines and SEC filings for the stocks you watch or hold and prints
only what is new since the last check, newest first, with how far each stock
has moved (pre-market too), its next earnings date, and a "!" on what can move
a stock today.

    python3 news.py                                  # watchlist + plan + portfolio tickers
    python3 news.py --tickers MGNI CDNA AAPL
    python3 news.py --tickers MGNI --all --hours 72  # everything in the last 3 days, seen or not
    python3 news.py --no-sec                         # TradingView headlines only
    python3 news.py --no-moves                       # skip the price line per ticker

Your tickers, when --tickers is not given: every hit in trader-us/watchlist.json
(nasdaq-scanner), the symbol in trader-us/plan.json (nasdaq-exit) and the
positions in trader-us/portfolio.json.

Sources (one attempt per request; a failure is printed as a note, never hidden):
  - TradingView's headlines for each ticker (one request each), through
    nasdaq-data/us_data.py: Reuters, Dow Jones, Seeking Alpha, MT Newswires,
    Zacks, press releases and TradingView's own write-ups.
    https://news-headlines.tradingview.com/v2/headlines?symbol=NASDAQ:<TICKER>
  - SEC EDGAR, the company's own filings (one request each, plus the SEC's
    ticker list once a week): 8-K current reports (results, deals, CEO
    changes, delisting notices, restatements), offerings (S-1, S-3, 424B),
    10-Q / 10-K, activist 13D stakes, tender offers. Form 4 insider trades and
    Form 144 planned sales are left to nasdaq-insiders.
    https://data.sec.gov/submissions/CIK<number>.json
  - The move: TradingView's quote for each ticker (one connection for all):
    the last price against yesterday's close, and the pre-market or
    after-hours price when there is one. Real-time (Cboe One).

Important items get a "!": results, guidance, an offering (new shares: often a
drop), an FDA decision, an upgrade or downgrade, a deal, an index change, a
halt, and the 8-K items that move stocks (bankruptcy, delisting notice,
restatement, change of control, a completed acquisition).

Times print in Cairo time with New York time (ET) in brackets:
"2026-12-07 23:29 Cairo (16:29 ET)". --now takes New York time, or Cairo time
with the word Cairo ("2026-12-08 17:00 Cairo"). State:
trader-us/state/news.json remembers what you have seen (30 days), so an item
shows once. Offline: --offline DIR reads tv-<TICKER>.json (headlines),
tradingview-<TICKER>.json (quote), sec_tickers.json and sec-<TICKER>.json
from DIR. The tests use it.

The SEC asks automated clients to name themselves: a generic name is sent
unless you set "sec_user_agent" in trader-us/config.json. Your email is never
sent by this tool.

Headlines are leads, not facts: open the story before acting, and treat
nothing here as advice. Not financial advice.
"""

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "nasdaq-data"))
import us_data as E  # noqa: E402

KEEP_DAYS = 30
MOVE_PCT = 3.0  # a stock this far from yesterday's close is flagged as moving
MAX_RELATED = 3  # a story tagged with more tickers than this touches only the ones it names
SKIP_FORMS = ("4", "4/A", "3", "3/A", "5", "5/A", "144", "144/A", "S-8", "S-8 POS", "11-K", "SD", "CORRESP",
              "UPLOAD", "FWP", "ARS", "PX14A6G", "DEFA14A", "CERT", "EFFECT", "IRANNOTICE")

KEYWORDS = [
    ("earnings", r"\bearnings\b|\bresults\b|\bprofits?\b|\bEPS\b|\bguidance\b|\boutlook\b|\brevenues?\b|"
                 r"\b[1-4]Q\b|\bQ[1-4]\b|\bbeats?\b|\bmiss(?:es)?\b"),
    ("filing", r"^SEC\b|\b8-K\b|\b10-[QK]\b|\b6-K\b"),
    ("offering", r"\boffering\b|\bS-[13]\b|\b424B\d\b|\bshelf\b|\bdilut|\bconvertible\b|\bATM program\b|"
                 r"\bprivate placement\b|\bwarrants?\b"),
    ("analyst", r"\bupgrade[sd]?\b|\bdowngrade[sd]?\b|\bprice target\b|\binitiat\w* coverage\b|"
                r"\boverweight\b|\bunderweight\b|\boutperform\b|\bunderperform\b"),
    ("index", r"\bS&P (?:500|MidCap 400|SmallCap 600)\b|\bNasdaq[- ]100\b|\bRussell (?:1000|2000|3000)\b|"
              r"\bto join\b|\bto exit\b|\bindex (?:add|inclusion|deletion)"),
    ("fda", r"\bFDA\b|\bPDUFA\b|\bphase (?:1|2|3|I{1,3})\b|\bclinical\b|\btrial\b|\bcomplete response letter\b"),
    ("deal", r"\bacqui(?:re|res|red|sition)\b|\bmerger\b|\bbuyout\b|\btakeover\b|\bto buy\b|\bdeal\b|\bIPO\b|"
             r"\bspin-?off\b|\btender offer\b"),
    ("capital", r"\bdividends?\b|\bbuyback\b|\brepurchase\b|\bstock split\b|\breverse split\b|\bdebt\b|\bnotes\b"),
    ("people", r"\bCEO\b|\bCFO\b|\bchair(?:man|woman)?\b|\bresign|\bsteps down\b|\bappoint|\bnamed\b"),
    ("regulator", r"\bSEC\b|\bFTC\b|\bDOJ\b|\bantitrust\b|\bhalt(?:ed)?\b|\bsuspen|\bdelist|\bNasdaq notice\b"),
    ("risk", r"\blawsuit\b|\bclass action\b|\bcourt\b|\bdefault\b|\bbankrupt|\bChapter 11\b|\brecall\b|"
             r"\bfine[sd]?\b|\bprobe\b|\binvestigation\b|\brestat"),
    ("macro", r"\bFed\b|\bFOMC\b|\bPowell\b|\binterest rates?\b|\binflation\b|\bCPI\b|\bPCE\b|\bjobs report\b|"
              r"\bpayrolls\b|\btariffs?\b|\bTreasury yields?\b"),
]
IMPORTANT = re.compile(
    r"\bresults?\b|\bearnings\b|\bguidance\b|\bQ[1-4]\b.*\b(?:revenue|EPS|loss|profit)\b|\boffering\b|\bFDA\b|\bPDUFA\b|\bupgrade[sd]?\b|"
    r"\bdowngrade[sd]?\b|\bacqui(?:re|res|red|sition)\b|\bmerger\b|\btakeover\b|\bbuyout\b|\btender offer\b|"
    r"(?<!time )(?-i:\bto buy [A-Z])|\bhalt(?:ed)?\b|"
    r"\bbankrupt|\bdelist|\bto join S&P\b|\bto exit S&P\b|\bjoin(?:s)? the Nasdaq-100\b|\bsuspen|\brestat", re.I)


class NewsError(Exception):
    pass


# ---------------------------------------------------------------- time

def to_local(utc):
    """An aware or naive UTC datetime -> naive New York time."""
    if utc.tzinfo is not None:
        utc = utc.astimezone(_dt.timezone.utc).replace(tzinfo=None)
    return E.to_et(utc)


def naive(utc):
    return utc.astimezone(_dt.timezone.utc).replace(tzinfo=None) if utc.tzinfo else utc


def parse_time(value):
    """ISO 8601 (no offset = New York time) or unix seconds -> aware UTC datetime (None when unknown)."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return _dt.datetime.fromtimestamp(int(value), _dt.timezone.utc)
    v = str(value).strip()
    try:
        d = _dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        return E.et_to_utc(d).replace(tzinfo=_dt.timezone.utc)
    return d.astimezone(_dt.timezone.utc)


def when(utc):
    """"2026-12-07 23:29 Cairo (16:29 ET)": Cairo date and time, New York time in brackets."""
    return E.cairo_stamp(naive(utc))


# ---------------------------------------------------------------- files

def load_json(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def watch_from_files(portfolio, watchlist, plan):
    """{ticker: name or None}: the scanner's hits, the planned trade and your holdings."""
    out = {}
    wl = load_json(watchlist) or {}
    for h in wl.get("hits", []):
        sym = h.get("symbol") or h.get("ticker")
        if sym:
            out[sym.upper()] = h.get("name")
    pl = load_json(plan) or {}
    if pl.get("symbol"):
        out.setdefault(pl["symbol"].upper(), pl.get("name"))
    pf = load_json(portfolio) or {}
    for p in pf.get("positions", []):
        sym = p.get("ticker") or p.get("symbol")
        if sym:
            out[sym.upper()] = p.get("name") or out.get(sym.upper())
    return out


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    """Live: one attempt per request. Offline: files from a folder."""

    def __init__(self, offline=None, cfg=None):
        self.offline = offline
        self.cfg = cfg or {}
        self._tickers = None

    def _file(self, name):
        p = os.path.join(self.offline, name)
        if not os.path.exists(p):
            raise NewsError("no file %s" % p)
        with open(p, encoding="utf-8") as fh:
            return fh.read()

    def headlines(self, ticker):
        if self.offline:
            return E.parse_news(self._file("tv-%s.json" % ticker))
        try:
            return E.headlines(ticker)
        except E.USDataError as e:
            raise NewsError(str(e))

    def filings(self, ticker):
        try:
            if self.offline:
                return E.parse_filings(self._file("sec-%s.json" % ticker))
            if self._tickers is None:
                self._tickers = E.sec_ticker_map(self.cfg)
            return E.sec_filings(ticker, self.cfg, self._tickers)
        except E.USDataError as e:
            raise NewsError(str(e))

    def quotes(self, tickers):
        if self.offline:
            ok, errors = {}, {}
            for t in tickers:
                try:
                    ok[t] = json.loads(self._file("tradingview-%s.json" % t))
                except NewsError as e:
                    errors[t] = str(e)
            return {"ok": ok, "errors": errors}
        try:
            return E.quote(tickers)
        except E.USDataError as e:
            raise NewsError(str(e))


US_PREFIXES = tuple(x + ":" for x in E.US_LISTINGS)


def items_from_tv(heads, ticker):
    out = []
    for h in heads:
        out.append({"id": "tv:" + (h["id"] or h["url"] or h["title"]), "ticker": ticker, "kind": "headline",
                    "source": h["provider"] or "tradingview", "title": h["title"], "summary": "",
                    "link": h["url"], "time": parse_time(h["published"]) if h["published"] else None,
                    "symbols": [s.split(":")[-1] for s in h["symbols"] if s.startswith(US_PREFIXES)]})
    return out


def items_from_sec(filings, ticker, all_forms=False):
    out = []
    for f in filings:
        if not all_forms and f["form"] in SKIP_FORMS:
            continue
        out.append({"id": "sec:" + str(f["accession"]), "ticker": ticker, "kind": "filing", "source": "sec",
                    "title": "SEC %s" % E.filing_label(f), "summary": f.get("description") or "",
                    "link": f["url"], "time": parse_time(f["accepted"]) if f.get("accepted") else
                    parse_time((f.get("filed") or "") + "T16:00:00" if f.get("filed") else None),
                    "symbols": [ticker], "form": f["form"], "items": f.get("items") or [],
                    "important_filing": E.filing_important(f)})
    return out


def collect_moves(fetcher, watch, errors=None):
    errors = [] if errors is None else errors
    try:
        r = fetcher.quotes(sorted(watch))
    except NewsError as exc:
        errors.append("prices: %s" % exc)
        return []
    out = []
    for t in sorted(watch):
        f = r["ok"].get(t)
        if not f:
            if t in r["errors"] and not (fetcher.offline and "no file" in r["errors"][t]):
                errors.append("price for %s: %s" % (t, r["errors"][t]))
            continue
        lp, pc = f.get("lp"), f.get("prev_close_price")
        if lp is None or not pc:
            continue
        m = {"ticker": t, "price": float(lp), "prev_close": float(pc),
             "pct": round(100.0 * (float(lp) / float(pc) - 1), 2),
             "time": parse_time(f.get("lp_time")) if f.get("lp_time") else None,
             "delay_seconds": E.delay_seconds(f.get("update_mode")), "name": f.get("description"),
             "session": f.get("current_session")}
        if f.get("rtc") is not None and f.get("current_session") in ("pre_market", "post_market"):
            m["extended"] = {"price": float(f["rtc"]), "pct": f.get("rchp"),
                             "time": parse_time(f.get("rtc_time")) if f.get("rtc_time") else None,
                             "label": "pre-market" if f["current_session"] == "pre_market" else "after hours"}
        nxt = f.get("earnings_release_next_date")
        if nxt:
            m["earnings_next"] = to_local(parse_time(nxt)).date().isoformat()
        out.append(m)
        if f.get("description") and not watch.get(t):
            watch[t] = f.get("description")
    return out


def short_name(name):
    """"Magnite, Inc." -> "Magnite"; "Advanced Micro Devices, Inc." -> "Advanced Micro Devices"."""
    n = re.split(r",|\(|\s+-\s+", name or "")[0]
    for _ in range(3):
        n = re.sub(r"\s+\b(Inc\.?|Incorporated|Corp\.?|Corporation|Company|Co\.?|Holdings?|Group|Ltd\.?|Limited|"
                   r"plc|PLC|N\.V\.|S\.A\.|SE|AG|LLC|L\.P\.|Class [A-C]|Common Stock|Ordinary Shares|ADS|"
                   r"Technologies|Therapeutics)\s*$", "", n.strip(), flags=re.I).strip()
    return n


def mention_patterns(watch):
    pats = {}
    for t, name in watch.items():
        et = re.escape(t)
        alts = [r"\(%s\)" % et, r"\b(?:NASDAQ|NYSE|AMEX)\s*:\s*%s\b" % et, r"\$%s\b" % et]
        sn = short_name(name)
        if sn and len(sn) >= 4:
            alts.append(r"(?i:\b%s\b)" % re.escape(sn).replace(r"\ ", r"[\s-]"))
        pats[t] = re.compile("|".join(alts))
    return pats


def tag(items, watch):
    """Which of your tickers each item touches, why it matters, and whether it is important."""
    pats = mention_patterns(watch)
    for it in items:
        hay = "%s %s" % (it["title"], it.get("summary") or "")
        # A roundup tagged with many tickers (an index change, a sector wrap) touches only the tickers
        # it names; a story about a few stocks touches each of them.
        few = it["kind"] == "filing" or len(it.get("symbols") or []) <= MAX_RELATED
        touches = {it["ticker"]} if it["ticker"] in watch and few else set()
        if few:
            touches.update(s for s in it.get("symbols", []) if s in watch)
        for t, rx in pats.items():
            if rx.search(hay):
                touches.add(t)
        it["touches"] = sorted(touches)
        it["tags"] = [label for label, rx in KEYWORDS if re.search(rx, hay, re.I)]
        if it["kind"] == "filing":
            it["important"] = bool(it.get("important_filing"))
            it["tags"] = sorted(set(it["tags"]) | {"filing"})
        else:
            it["important"] = bool(IMPORTANT.search(it["title"]))
    return items


def dedupe(items):
    """One item per story: same id, or same link, or same title the same day."""
    seen, out = {}, []
    for it in items:
        keys = [it["id"], it["link"],
                "%s|%s" % (re.sub(r"\W+", " ", it["title"].lower()).strip(),
                           it["time"].date() if it["time"] else "")]
        hit = next((seen[k] for k in keys if k and k in seen), None)
        if hit is not None:
            for t in it.get("touches", []):
                if t not in hit["touches"]:
                    hit["touches"].append(t)
            hit["touches"].sort()
            continue
        for k in keys:
            if k:
                seen[k] = it
        out.append(it)
    return out


def fingerprint(it):
    return hashlib.sha1(it["id"].encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- the check

def collect(fetcher, watch, sec=True, all_forms=False, errors=None):
    errors = [] if errors is None else errors
    items = []
    for t in sorted(watch):
        try:
            items += items_from_tv(fetcher.headlines(t), t)
        except NewsError as exc:
            errors.append("headlines for %s: %s" % (t, exc))
        if sec:
            try:
                items += items_from_sec(fetcher.filings(t), t, all_forms)
            except NewsError as exc:
                if not (fetcher.offline and "no file" in str(exc)):
                    errors.append("SEC filings for %s: %s" % (t, exc))
    return items


def select(items, state, now, hours=48, show_all=False):
    """Items within the window that touch your tickers; only unseen ones unless show_all."""
    seen = state.setdefault("seen", {})
    cutoff = now - _dt.timedelta(hours=hours)
    ahead = now + _dt.timedelta(minutes=10)  # a pinned --now: nothing from after it
    out = []
    for it in items:
        if not it.get("touches"):
            continue
        if it["time"] is not None and (it["time"] < cutoff or it["time"] > ahead):
            continue
        fp = fingerprint(it)
        it["new"] = fp not in seen
        if it["new"] or show_all:
            out.append(it)
    out.sort(key=lambda i: (i["time"] or now), reverse=True)
    return out


def remember(items, state, now):
    seen = state.setdefault("seen", {})
    stamp = now.isoformat()
    for it in items:
        seen.setdefault(fingerprint(it), stamp)
    cutoff = (now - _dt.timedelta(days=KEEP_DAYS)).isoformat()
    state["seen"] = {k: v for k, v in seen.items() if v >= cutoff}
    state["last_check"] = stamp


def render_moves(moves, move_pct=MOVE_PCT):
    out = []
    for m in moves:
        flag = "MOVING" if abs(m["pct"]) >= move_pct else ""
        at = (" at %s" % E.cairo_et(naive(m["time"]))) if m.get("time") else ""
        line = "%-6s %s %+.2f%% vs yesterday's close %s%s%s" % (
            m["ticker"], E.px(m["price"]), m["pct"], E.px(m["prev_close"]), at,
            E.delay_phrase(m.get("delay_seconds") or 0))
        x = m.get("extended")
        if x:
            pct = (" %+.2f%%" % x["pct"]) if x.get("pct") is not None else ""
            xat = (" at %s" % E.cairo_et(naive(x["time"]))) if x.get("time") else ""
            line += "; %s %s%s%s" % (x["label"], E.px(x["price"]), pct, xat)
            if x.get("pct") is not None and abs(x["pct"]) >= move_pct:
                flag = "MOVING"
        if m.get("earnings_next"):
            line += "; next earnings %s" % m["earnings_next"]
        out.append((line + "  " + flag).rstrip())
    return out


def render(items, errors, now, moves=None, move_pct=MOVE_PCT):
    out = render_moves(moves or [], move_pct)
    if out:
        out.append("")
    if not items:
        out.append("Nothing new.")
    for it in items:
        stamp = when(it["time"]) if it["time"] else "time unknown"
        mark = "!" if it.get("important") else " "
        who = ",".join(it["touches"]) or it["ticker"]
        out.append("%s %s  %-11s %-13s %s" % (mark, stamp, who, it["source"][:13], it["title"]))
        extra = []
        if it["tags"]:
            extra.append("tags: " + ", ".join(it["tags"]))
        if it["link"]:
            extra.append(it["link"])
        if extra:
            out.append("      " + "  ".join(extra))
    for e in errors:
        out.append("note: %s" % e)
    out.append("Checked %s. Headlines are leads, not facts; open the story or the filing before acting. "
               "Not financial advice." % when(now))
    return "\n".join(out) + "\n"


def _json_ready(items):
    out = []
    for it in items:
        d = dict(it)
        d["time"] = it["time"].isoformat() if it["time"] else None
        out.append(d)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="News monitor for nasdaq-news: headlines and SEC filings for "
                                             "your US stocks.")
    ap.add_argument("--tickers", nargs="*", help="default: watchlist + plan + portfolio")
    ap.add_argument("--portfolio", default=os.path.join(E.WORK, "portfolio.json"))
    ap.add_argument("--watchlist", default=os.path.join(E.WORK, "watchlist.json"))
    ap.add_argument("--plan", default=os.path.join(E.WORK, "plan.json"))
    ap.add_argument("--config", default=E.CONFIG)
    ap.add_argument("--state", default=os.path.join(E.WORK, "state", "news.json"))
    ap.add_argument("--hours", type=float, default=48, help="ignore items older than this")
    ap.add_argument("--all", action="store_true", help="show seen items too")
    ap.add_argument("--no-sec", action="store_true", help="skip SEC EDGAR filings")
    ap.add_argument("--all-forms", action="store_true", help="every SEC form, Form 4 and 144 included")
    ap.add_argument("--no-moves", action="store_true", help="skip the price line per ticker")
    ap.add_argument("--move-pct", type=float, default=MOVE_PCT, help="flag a move this big (percent)")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--now", help='time, for reproducible runs: "2026-12-08 09:00" (New York), "... 16:00 Cairo" or ...Z')
    ap.add_argument("--dry-run", action="store_true", help="do not update the state file")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        if args.tickers:
            watch = {E.norm_symbol(t): None for t in args.tickers}
            known = watch_from_files(args.portfolio, args.watchlist, args.plan)
            watch.update({t: known[t] for t in watch if known.get(t)})
        else:
            watch = watch_from_files(args.portfolio, args.watchlist, args.plan)
    except E.USDataError as e:
        print("news: %s" % e, file=sys.stderr)
        return 2
    if not watch:
        print("news: no tickers. Pass --tickers, or run /nasdaq-scanner first (it writes "
              "%s)." % args.watchlist, file=sys.stderr)
        return 2
    try:
        now = E.parse_clock(args.now).replace(tzinfo=_dt.timezone.utc) if args.now else \
            _dt.datetime.now(_dt.timezone.utc)
    except ValueError as e:
        print("news.py: --now %s" % e, file=sys.stderr)
        return 2
    if now is None:
        print('news: --now wants a time like "2026-12-08 09:00" (New York) or ...Z (UTC)', file=sys.stderr)
        return 2
    cfg = load_json(args.config) or {}
    state = load_json(args.state) or {}
    errors = []
    fetcher = Fetcher(offline=args.offline, cfg=cfg)
    moves = [] if args.no_moves else collect_moves(fetcher, watch, errors)   # also learns company names
    items = collect(fetcher, watch, sec=not args.no_sec, all_forms=args.all_forms, errors=errors)
    items = dedupe(tag(items, watch))
    shown = select(items, state, now, hours=args.hours, show_all=args.all)
    if args.json:
        mv = []
        for m in moves:
            d = dict(m, time=m["time"].isoformat() if m.get("time") else None,
                     moving=abs(m["pct"]) >= args.move_pct)
            if m.get("extended"):
                d["extended"] = dict(m["extended"], time=m["extended"]["time"].isoformat()
                                     if m["extended"].get("time") else None)
            mv.append(d)
        print(json.dumps({"checked": now.isoformat(), "moves": mv, "items": _json_ready(shown),
                          "notes": errors}, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render(shown, errors, now, moves, args.move_pct))
    if not args.dry_run:
        remember(items, state, now)
        folder = os.path.dirname(args.state)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.write("\n")
    return 0 if any(i["new"] for i in shown) else 1


if __name__ == "__main__":
    sys.exit(main())
