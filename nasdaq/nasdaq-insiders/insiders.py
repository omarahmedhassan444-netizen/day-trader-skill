#!/usr/bin/env python3
"""Insider tracker for nasdaq-insiders: US stocks, from SEC EDGAR.

US officers, directors and 10% owners must report a trade in their company's
shares on SEC Form 4 within two business days, and file Form 144 before they
sell restricted or control shares. This tool reads those filings straight from
the SEC, turns each trade into a row (who, their role, bought or sold, shares,
price, dollars, what they own after, and whether it ran under a 10b5-1 plan
set up in advance), shows every new row once, and flags the ones that carry
information: open-market BUYS, several insiders buying together (a cluster),
and large sales made outside a plan.

    python3 insiders.py                              # your tickers: watchlist + plan + portfolio
    python3 insiders.py --tickers MGNI CDNA --days 60
    python3 insiders.py --latest                     # the SEC's newest Form 4s, any NASDAQ stock
    python3 insiders.py --kind purchase --all --days 90
    python3 insiders.py --json

Kinds (Form 4 transaction codes):
  purchase  P: bought on the open market with their own money (the one that matters most)
  sale      S: sold on the open market
  exercise  M, X, C: options or other derivatives turned into shares
  tax       F: shares withheld to pay the tax on vesting stock
  grant     A: stock awarded by the company
  gift      G
  other     anything else (D, J, K, ...)
  planned   Form 144: an insider says they plan to sell (shares, dollars, around when)
  stake     Schedule 13D (a 5%+ holder with plans: activist) or 13G (a passive 5%+ holder)

Flags ("!"):
  an open-market purchase by an insider; a cluster (two or more insiders
  buying the same stock in the window); a sale of $1 million or more that was
  NOT under a 10b5-1 plan; a new 13D.

Sources (one attempt per request, a failure is printed as a note):
  - https://www.sec.gov/files/company_tickers_exchange.json  ticker -> CIK and
    exchange (once a week, kept in trader-us/state/sec_tickers.json)
  - https://data.sec.gov/submissions/CIK<number>.json   each company's filings
  - the filed XML of each Form 4 and Form 144 in the window (one request each,
    newest first, at most --max-docs per ticker)
  - --latest: https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4
    (the newest Form 4s across the market), then each filing's index.json and
    XML for the NASDAQ issuers in it, at most --max-docs.
The SEC asks automated clients to name themselves: a generic name is sent
unless you set "sec_user_agent" in trader-us/config.json. Your email is never
sent by this tool. The SEC allows 10 requests a second; this tool sends them
one after another.

State: trader-us/state/insiders.json remembers what you have seen (120 days),
so a row shows once. --offline DIR reads sec_tickers.json, sec-<TICKER>.json,
<accession>.xml, latest4.atom and index-<accession>.json from DIR.

Fast, not early: Form 4 comes up to two business days after the trade. These
are public filings, not inside information. Not financial advice.
"""

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "nasdaq-data"))
import us_data as E  # noqa: E402

KEEP_DAYS = 120
KINDS = ("purchase", "sale", "exercise", "tax", "grant", "gift", "other", "planned", "stake")
CODE_KIND = {"P": "purchase", "S": "sale", "M": "exercise", "X": "exercise", "C": "exercise", "F": "tax",
             "A": "grant", "G": "gift"}
DEFAULT_KINDS = ("purchase", "sale", "planned", "stake")   # tax, grant, exercise and gift rows are routine
BIG_SALE = 1000000.0     # a sale this large, outside a 10b5-1 plan, is flagged
MAX_DOCS = 20
LATEST_URL = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&company=&dateb=&owner=include"
              "&count=100&output=atom")
STAKE_FORMS = ("SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A", "SCHEDULE 13D", "SCHEDULE 13D/A", "SCHEDULE 13G",
               "SCHEDULE 13G/A")


class InsiderError(Exception):
    pass


# ---------------------------------------------------------------- time

def parse_now(text):
    if not text:
        return E.utc_now()
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = _dt.datetime.fromisoformat(t)
    except ValueError:
        raise InsiderError('--now wants a time like "2026-12-08 09:00" (New York) or ...Z (UTC)')
    if dt.tzinfo is None:
        return E.et_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def utc_of_iso(text):
    """"2026-12-07T21:29:49Z" -> naive UTC datetime, None when not parseable."""
    try:
        return _dt.datetime.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S")
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- XML

def _local(tag):
    return tag.split("}", 1)[-1]


def _first(el, name):
    """The first descendant called `name`, whatever its namespace."""
    if el is None:
        return None
    for x in el.iter():
        if _local(x.tag) == name:
            return x
    return None


def _text(el, name):
    """Text of the first `name` descendant; a Form 4 <x><value>..</value></x> gives the value."""
    x = _first(el, name)
    if x is None:
        return None
    v = _first(x, "value")
    t = (v.text if v is not None else x.text) or ""
    t = t.strip()
    return t or None


def _num(t):
    try:
        return float(str(t).replace(",", "").replace("$", ""))
    except (TypeError, ValueError):
        return None


def _flag(t):
    if t is None:
        return None
    return str(t).strip().lower() in ("1", "true", "y", "yes")


def _xml(text):
    try:
        return ET.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    except ET.ParseError as e:
        raise InsiderError("the SEC sent XML that does not parse: %s" % e)


def role_of(owner_el):
    rel = _first(owner_el, "reportingOwnerRelationship")
    roles = []
    title = _text(rel, "officerTitle")
    if _flag(_text(rel, "isOfficer")):
        roles.append(title.title() if title else "Officer")
    if _flag(_text(rel, "isDirector")):
        roles.append("Director")
    if _flag(_text(rel, "isTenPercentOwner")):
        roles.append("10% owner")
    if not roles and _flag(_text(rel, "isOther")):
        roles.append(_text(rel, "otherText") or "Other")
    return ", ".join(roles) or "insider"


def parse_form4(text):
    """A Form 4 (or 4/A) XML -> {"ticker", "company", "owners": [(name, role)], "plan": bool or None,
    "trades": [{"code", "kind", "date", "shares", "price", "value", "acquired", "owned_after", "direct",
    "security"}]}. Only the non-derivative table: shares that changed hands."""
    root = _xml(text)
    issuer = _first(root, "issuer")
    owners = []
    for x in root.iter():
        if _local(x.tag) == "reportingOwner":
            owners.append((" ".join((_text(x, "rptOwnerName") or "?").split()), role_of(x)))
    plan = _flag(_text(root, "aff10b5One"))
    notes = " ".join((f.text or "") for f in root.iter() if _local(f.tag) == "footnote")
    if plan is None and re.search(r"10b5-1", notes):
        plan = True
    trades = []
    table = _first(root, "nonDerivativeTable")
    for t in (table if table is not None else []):
        if _local(t.tag) != "nonDerivativeTransaction":
            continue
        code = (_text(t, "transactionCode") or "").upper()
        shares, price = _num(_text(t, "transactionShares")), _num(_text(t, "transactionPricePerShare"))
        trades.append({"code": code, "kind": CODE_KIND.get(code, "other"),
                       "date": (_text(t, "transactionDate") or "")[:10] or None,
                       "shares": shares, "price": price,
                       "value": round(shares * price, 2) if shares is not None and price else None,
                       "acquired": _text(t, "transactionAcquiredDisposedCode") == "A",
                       "owned_after": _num(_text(t, "sharesOwnedFollowingTransaction")),
                       "direct": _text(t, "directOrIndirectOwnership") or "D",
                       "security": _text(t, "securityTitle") or ""})
    return {"ticker": (_text(issuer, "issuerTradingSymbol") or "").upper(), "company": _text(issuer, "issuerName"),
            "owners": owners or [("?", "insider")], "plan": plan, "trades": trades}


def parse_form144(text):
    """A Form 144 XML -> {"who", "role", "shares", "value", "around", "how"}."""
    root = _xml(text)
    when = _text(root, "approxSaleDate")
    try:
        when = _dt.datetime.strptime(when, "%m/%d/%Y").date().isoformat() if when else None
    except ValueError:
        pass
    return {"who": " ".join((_text(root, "nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold") or "?").split()),
            "role": _text(root, "relationshipToIssuer") or "insider",
            "shares": _num(_text(root, "noOfUnitsSold")), "value": _num(_text(root, "aggregateMarketValue")),
            "around": when, "how": _text(root, "natureOfAcquisitionTransaction") or ""}


def parse_latest(text):
    """The EDGAR latest-filings Atom feed -> [{"cik" (the issuer), "accession", "updated", "company"}] of Form 4s."""
    root = _xml(text)
    out = []
    for e in root:
        if _local(e.tag) != "entry":
            continue
        cat = _first(e, "category")
        if cat is None or cat.get("term") not in ("4", "4/A"):
            continue
        title = (_first(e, "title").text or "") if _first(e, "title") is not None else ""
        m = re.match(r"^\S+\s+-\s+(.+?)\s+\((\d{10})\)\s+\(Issuer\)\s*$", title)
        if not m:
            continue
        idm = re.search(r"accession-number=([\d-]+)", (_first(e, "id").text or "") if _first(e, "id") is not None
                        else "")
        if not idm:
            continue
        out.append({"cik": int(m.group(2)), "company": m.group(1), "accession": idm.group(1),
                    "updated": (_first(e, "updated").text or "") if _first(e, "updated") is not None else "",
                    "form": cat.get("term")})
    return out


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    """Live: one attempt per request. Offline: files from a folder."""

    def __init__(self, offline=None, cfg=None):
        self.offline = offline
        self.cfg = cfg or {}
        self.requests = 0
        self._map = None

    def _file(self, name):
        p = os.path.join(self.offline, name)
        if not os.path.exists(p):
            raise InsiderError("no file %s" % p)
        with open(p, encoding="utf-8") as fh:
            return fh.read()

    def _get(self, url):
        self.requests += 1
        try:
            return E.sec_get(url, self.cfg)
        except E.USDataError as e:
            raise InsiderError(str(e))

    def tickers(self):
        if self._map is None:
            try:
                if self.offline:
                    self._map = E.sec_ticker_map(text=self._file("sec_tickers.json"))
                else:
                    self._map = E.sec_ticker_map(self.cfg)
            except E.USDataError as e:
                raise InsiderError(str(e))
        return self._map

    def filings(self, ticker):
        if self.offline:
            return E.parse_filings(self._file("sec-%s.json" % ticker))
        co = self.tickers().get(ticker)
        if not co:
            raise InsiderError("the SEC's ticker list has no %s (a fund, a foreign listing or a new ticker?)" % ticker)
        try:
            return E.parse_filings(self._get(E.sec_filings_url(co["cik"])))
        except E.USDataError as e:
            raise InsiderError(str(e))

    def document(self, filing):
        if self.offline:
            return self._file("%s.xml" % filing["accession"])
        return self._get(E.sec_raw_url(filing["url"]))

    def latest(self):
        if self.offline:
            return self._file("latest4.atom")
        return self._get(LATEST_URL)

    def xml_in_folder(self, cik, accession):
        """The XML file of a filing, found through its index.json (one request)."""
        folder = "https://www.sec.gov/Archives/edgar/data/%d/%s" % (cik, accession.replace("-", ""))
        text = self._file("index-%s.json" % accession) if self.offline else self._get(folder + "/index.json")
        try:
            items = json.loads(text)["directory"]["item"]
        except (ValueError, KeyError, TypeError):
            raise InsiderError("the SEC's index for %s is not in the expected shape" % accession)
        names = [i.get("name", "") for i in items if str(i.get("name", "")).lower().endswith(".xml")]
        if not names:
            raise InsiderError("no XML in filing %s" % accession)
        return folder + "/" + names[0]


# ---------------------------------------------------------------- rows

def rows_from_form4(doc, filing, ticker):
    out = []
    who = "; ".join(n for n, _ in doc["owners"])
    role = "; ".join(sorted(set(r for _, r in doc["owners"])))
    for k, t in enumerate(doc["trades"]):
        out.append({"id": "%s#%d" % (filing["accession"], k), "ticker": ticker or doc["ticker"],
                    "company": doc["company"] or filing.get("company"), "who": who, "role": role,
                    "kind": t["kind"], "code": t["code"], "date": t["date"], "shares": t["shares"],
                    "price": t["price"], "value": t["value"], "acquired": t["acquired"],
                    "owned_after": t["owned_after"], "direct": t["direct"], "plan_10b5_1": doc["plan"],
                    "filed": filing.get("accepted"), "form": filing["form"], "url": filing["index"]})
    return out


def row_from_144(doc, filing, ticker):
    return {"id": filing["accession"], "ticker": ticker, "company": filing.get("company"), "who": doc["who"],
            "role": doc["role"], "kind": "planned", "code": "144", "date": doc["around"], "shares": doc["shares"],
            "price": (doc["value"] / doc["shares"]) if doc["value"] and doc["shares"] else None,
            "value": doc["value"], "acquired": False, "owned_after": None, "direct": None, "plan_10b5_1": None,
            "how": doc["how"], "filed": filing.get("accepted"), "form": filing["form"], "url": filing["index"]}


def row_from_stake(filing, ticker):
    return {"id": filing["accession"], "ticker": ticker, "company": filing.get("company"),
            "who": "(see the filing)", "role": "5%+ holder", "kind": "stake", "code": filing["form"],
            "date": (filing.get("accepted") or "")[:10] or filing.get("filed"), "shares": None, "price": None,
            "value": None, "acquired": None, "owned_after": None, "direct": None, "plan_10b5_1": None,
            "activist": "13D" in filing["form"], "filed": filing.get("accepted"), "form": filing["form"],
            "url": filing["index"]}


def collect_ticker(fetcher, ticker, since, max_docs, notes):
    """Rows for one ticker from its filings accepted since `since` (naive UTC)."""
    try:
        filings = fetcher.filings(ticker)
    except InsiderError as e:
        notes.append("%s: %s" % (ticker, e))
        return []
    recent = [f for f in filings if (utc_of_iso(f.get("accepted")) or _dt.datetime.min) >= since]
    docs = [f for f in recent if f["form"] in ("4", "4/A", "144", "144/A")]
    rows = []
    for f in docs[:max_docs]:
        try:
            text = fetcher.document(f)
            if f["form"].startswith("144"):
                rows.append(row_from_144(parse_form144(text), f, ticker))
            else:
                rows += rows_from_form4(parse_form4(text), f, ticker)
        except InsiderError as e:
            notes.append("%s %s %s: %s" % (ticker, f["form"], f["accession"], e))
    if len(docs) > max_docs:
        notes.append("%s: %d more Form 4/144 filings in the window were not read (raise --max-docs)"
                     % (ticker, len(docs) - max_docs))
    rows += [row_from_stake(f, ticker) for f in recent if f["form"] in STAKE_FORMS]
    return rows


def collect_latest(fetcher, since, max_docs, exchanges, notes):
    """Rows from the SEC's newest Form 4s for issuers listed on `exchanges` (SEC names: Nasdaq, NYSE, CBOE)."""
    try:
        entries = parse_latest(fetcher.latest())
        tickers = fetcher.tickers()
    except InsiderError as e:
        notes.append("latest filings: %s" % e)
        return []
    by_cik = {}
    for t, co in sorted(tickers.items()):
        if co.get("exchange") in exchanges:
            by_cik.setdefault(co["cik"], t)
    seen, picked = set(), []
    for en in entries:
        if en["accession"] in seen or en["cik"] not in by_cik:
            continue
        seen.add(en["accession"])
        picked.append(en)
    rows = []
    for en in picked[:max_docs]:
        filing = {"accession": en["accession"], "form": en["form"], "company": en["company"],
                  "accepted": _iso_utc(en["updated"]),
                  "index": "https://www.sec.gov/Archives/edgar/data/%d/%s/%s-index.htm"
                           % (en["cik"], en["accession"].replace("-", ""), en["accession"])}
        try:
            url = fetcher.xml_in_folder(en["cik"], en["accession"])
            text = fetcher._file("%s.xml" % en["accession"]) if fetcher.offline else fetcher._get(url)
            rows += rows_from_form4(parse_form4(text), filing, by_cik[en["cik"]])
        except InsiderError as e:
            notes.append("%s %s: %s" % (by_cik[en["cik"]], en["accession"], e))
    if len(picked) > max_docs:
        notes.append("%d more Form 4s in the feed were not read (raise --max-docs)" % (len(picked) - max_docs))
    return [r for r in rows if (utc_of_iso(r.get("filed")) or _dt.datetime.max) >= since]


def _iso_utc(text):
    """"2026-12-08T07:20:28-05:00" -> "2026-12-08T12:20:28Z"."""
    try:
        d = _dt.datetime.fromisoformat(str(text))
    except ValueError:
        return None
    if d.tzinfo is not None:
        d = (d - d.utcoffset()).replace(tzinfo=None)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- reading the rows

def flag(rows):
    """Marks rows["important"] and returns {ticker: summary}."""
    buyers = {}
    for r in rows:
        if r["kind"] == "purchase":
            buyers.setdefault(r["ticker"], set()).add(r["who"])
    summary = {}
    for r in rows:
        why = []
        if r["kind"] == "purchase":
            why.append("open-market buy")
            if len(buyers.get(r["ticker"], ())) >= 2:
                why.append("cluster: %d insiders buying" % len(buyers[r["ticker"]]))
        if r["kind"] == "sale" and (r["value"] or 0) >= BIG_SALE and r["plan_10b5_1"] is not True:
            why.append("a $%s sale outside a 10b5-1 plan" % _short(r["value"]))
        if r["kind"] == "stake" and r.get("activist") and "/A" not in r["code"]:
            why.append("a new activist (13D) stake")
        r["why"] = why
        r["important"] = bool(why)
        s = summary.setdefault(r["ticker"], {"company": r.get("company"), "bought": 0.0, "sold": 0.0,
                                             "buyers": set(), "sellers": set(), "planned": 0.0, "plan_sold": 0.0})
        if r["kind"] == "purchase":
            s["bought"] += r["value"] or 0
            s["buyers"].add(r["who"])
        elif r["kind"] == "sale":
            s["sold"] += r["value"] or 0
            s["sellers"].add(r["who"])
            if r["plan_10b5_1"]:
                s["plan_sold"] += r["value"] or 0
        elif r["kind"] == "planned":
            s["planned"] += r["value"] or 0
    for s in summary.values():
        s["buyers"], s["sellers"] = sorted(s["buyers"]), sorted(s["sellers"])
    return summary


def fingerprint(r):
    return hashlib.sha1(r["id"].encode("utf-8")).hexdigest()[:16]


def select(rows, state, kinds=None, holder=None, show_all=False, min_value=0.0):
    seen = state.setdefault("seen", {})
    out = []
    for r in rows:
        if kinds and r["kind"] not in kinds:
            continue
        if holder and holder.lower() not in (r["who"] or "").lower():
            continue
        if min_value and (r["value"] or 0) < min_value and r["kind"] not in ("stake",):
            continue
        r["new"] = fingerprint(r) not in seen
        if r["new"] or show_all:
            out.append(r)
    out.sort(key=lambda r: (not r["important"], -(_ts(r.get("filed")))))
    return out


def _ts(iso):
    d = utc_of_iso(iso)
    return (d - _dt.datetime(1970, 1, 1)).total_seconds() if d else 0


def remember(rows, state, now):
    seen = state.setdefault("seen", {})
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for r in rows:
        seen.setdefault(fingerprint(r), stamp)
    cutoff = (now - _dt.timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    state["seen"] = {k: v for k, v in seen.items() if v >= cutoff}
    state["last_check"] = stamp


def _short(v):
    if v is None:
        return "?"
    a = abs(v)
    if a >= 1e9:
        return "%.2fB" % (v / 1e9)
    if a >= 1e6:
        return "%.2fM" % (v / 1e6)
    if a >= 1e3:
        return "%.0fK" % (v / 1e3)
    return "%.0f" % v


LABEL = {"purchase": "BUY", "sale": "SELL", "exercise": "EXERCISE", "tax": "TAX", "grant": "GRANT", "gift": "GIFT",
         "other": "OTHER", "planned": "PLANS TO SELL", "stake": "STAKE"}


def render_row(r):
    mark = "!" if r["important"] else " "
    who = "%s (%s)" % (r["who"], r["role"])
    if r["kind"] == "stake":
        body = "%s filed %s: %s" % (r["ticker"], r["code"], E.FORMS.get(r["code"].replace("/A", ""), "a stake"))
    elif r["kind"] == "planned":
        body = "%s %s sh ~$%s around %s%s" % (
            who, "{:,.0f}".format(r["shares"]) if r["shares"] else "?", _short(r["value"]), r["date"] or "?",
            (" (%s)" % r["how"]) if r.get("how") else "")
    else:
        px = (" @ %s" % E.px(r["price"])) if r["price"] else ""
        val = ("  $%s" % _short(r["value"])) if r["value"] else ""
        plan = "  10b5-1 plan" if r["plan_10b5_1"] else ""
        after = ("  owns %s after" % "{:,.0f}".format(r["owned_after"])) if r["owned_after"] is not None else ""
        ind = "  (indirect)" if r.get("direct") == "I" else ""
        body = "%s %s sh%s%s%s%s%s" % (who, "{:,.0f}".format(r["shares"]) if r["shares"] is not None else "?",
                                       px, val, plan, after, ind)
    line = "%s %-10s %-6s %-13s %s" % (mark, r["date"] or "?", r["ticker"], LABEL[r["kind"]], body)
    if r["why"]:
        line += "   <- " + "; ".join(r["why"])
    return line


def render(shown, summary, notes, now, days, tickers, latest, kinds=None):
    out = []
    what = "the SEC's newest Form 4s (NASDAQ issuers)" if latest else ", ".join(tickers)
    out.append("Insider filings, %s, last %d days (SEC EDGAR Form 4, 144, 13D/13G), checked %s." % (
        what, days, E.et_and_yours(now)))
    if kinds is not None:
        hidden = [k for k in KINDS if k not in kinds]
        if hidden:
            out.append("Showing %s; %s rows hidden (--kind all shows them)." % (", ".join(kinds), ", ".join(hidden)))
    for t in sorted(summary):
        s = summary[t]
        out.append("  %-6s %s: bought $%s (%d insider%s), sold $%s (%d insider%s, $%s under 10b5-1 plans)%s." % (
            t, s["company"] or "", _short(s["bought"]), len(s["buyers"]), "" if len(s["buyers"]) == 1 else "s",
            _short(s["sold"]), len(s["sellers"]), "" if len(s["sellers"]) == 1 else "s", _short(s["plan_sold"]),
            ("; planned sales $%s (Form 144)" % _short(s["planned"])) if s["planned"] else ""))
    out.append("")
    if not shown:
        out.append("Nothing new.")
    for r in shown:
        out.append(render_row(r))
    for n in notes:
        out.append("note: %s" % n)
    out.append("Form 4 comes up to two business days after the trade: fast, not early. Sales under a 10b5-1 plan "
               "were scheduled months before; an open-market buy is an insider's own money. Not financial advice.")
    return "\n".join(out) + "\n"


def load_json(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def watch_from_files(portfolio, watchlist, plan):
    out = []
    wl = load_json(watchlist) or {}
    out += [h.get("symbol") for h in wl.get("hits", []) if h.get("symbol")]
    pl = load_json(plan) or {}
    if pl.get("symbol"):
        out.append(pl["symbol"])
    pf = load_json(portfolio) or {}
    out += [p.get("ticker") or p.get("symbol") for p in pf.get("positions", []) if p.get("ticker") or p.get("symbol")]
    seen = []
    for t in out:
        t = E.norm_symbol(t)
        if t not in seen:
            seen.append(t)
    return seen


def main(argv=None):
    ap = argparse.ArgumentParser(description="Insider tracker for nasdaq-insiders: SEC Form 4, 144 and 13D/13G.")
    ap.add_argument("--tickers", nargs="*", help="default: watchlist + plan + portfolio")
    ap.add_argument("--latest", action="store_true", help="the SEC's newest Form 4s across NASDAQ stocks")
    ap.add_argument("--any-exchange", action="store_true", help="with --latest: NYSE and Cboe issuers too")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--kind", help="comma-separated: %s, or all (default: %s)" % (", ".join(KINDS),
                                                                                 ",".join(DEFAULT_KINDS)))
    ap.add_argument("--holder", help="rows whose insider's name contains this")
    ap.add_argument("--min-value", type=float, default=0.0, help="dollars; smaller trades are left out")
    ap.add_argument("--max-docs", type=int, default=MAX_DOCS, help="Form 4/144 documents read per ticker")
    ap.add_argument("--all", action="store_true", help="show seen rows too")
    ap.add_argument("--portfolio", default=os.path.join(E.WORK, "portfolio.json"))
    ap.add_argument("--watchlist", default=os.path.join(E.WORK, "watchlist.json"))
    ap.add_argument("--plan", default=os.path.join(E.WORK, "plan.json"))
    ap.add_argument("--config", default=E.CONFIG)
    ap.add_argument("--state", default=os.path.join(E.WORK, "state", "insiders.json"))
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--now", help='pretend it is this time ("2026-12-08 09:00" New York, or ...Z)')
    ap.add_argument("--dry-run", action="store_true", help="do not update the state file")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        now = parse_now(a.now)
        kinds = None if a.kind == "all" else ([k.strip() for k in a.kind.split(",")] if a.kind else
                                               list(DEFAULT_KINDS))
        bad = [k for k in kinds or [] if k not in KINDS]
        if bad:
            raise InsiderError("unknown kind %s (want %s)" % (", ".join(bad), ", ".join(KINDS)))
        tickers = [] if a.latest else ([E.norm_symbol(t) for t in a.tickers] if a.tickers else
                                       watch_from_files(a.portfolio, a.watchlist, a.plan))
    except (InsiderError, E.USDataError) as e:
        print("insiders.py: %s" % e, file=sys.stderr)
        return 2
    if not a.latest and not tickers:
        print("insiders.py: no tickers. Pass --tickers, use --latest, or run /nasdaq-scanner first (it writes %s)."
              % a.watchlist, file=sys.stderr)
        return 2
    cfg = load_json(a.config) or {}
    fetcher = Fetcher(a.offline, cfg)
    since = now - _dt.timedelta(days=a.days)
    notes, rows = [], []
    if a.latest:
        ex = ("Nasdaq", "NYSE", "CBOE") if a.any_exchange else ("Nasdaq",)
        rows = collect_latest(fetcher, since, a.max_docs, ex, notes)
    else:
        for t in tickers:
            rows += collect_ticker(fetcher, t, since, a.max_docs, notes)
    summary = flag(rows)
    state = load_json(a.state) or {}
    shown = select(rows, state, kinds, a.holder, a.all, a.min_value)
    if a.json:
        print(json.dumps({"checked": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "days": a.days, "tickers": tickers,
                          "latest": a.latest, "summary": summary, "rows": shown, "notes": notes,
                          "requests": fetcher.requests}, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render(shown, summary, notes, now, a.days, tickers, a.latest, kinds))
    if not a.dry_run:
        remember(rows, state, now)
        d = os.path.dirname(a.state)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.write("\n")
    return 0 if any(r["new"] for r in shown) else 1


if __name__ == "__main__":
    sys.exit(main())
