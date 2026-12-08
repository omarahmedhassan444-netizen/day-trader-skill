#!/usr/bin/env python3
"""Earnings reader for nasdaq-analyst: US stocks.

Reads a US company's reported numbers from TradingView's fundamentals and
lays out what changed, quarter by quarter: revenue, gross, operating and net
margins, net income, diluted EPS, and growth against the same quarter a year
earlier. Then the beat-or-miss record: the last four quarters' EPS and
revenue against the analysts' average estimate, and what they expect next.
It also shows the last report date, the next one, the float and the beta.

    python3 facts.py MGNI
    python3 facts.py MGNI CDNA --quarters 8
    python3 facts.py MGNI --json
    python3 facts.py MGNI CDNA AAPL --metrics trader-us/metrics.json

Source: TradingView's quote session for NASDAQ:<TICKER> (or the US exchange
it is listed on; one connection for every ticker), through
nasdaq-data/us_data.py. Fields used, newest first:
  fiscal_period_end_fq_h          the end of each fiscal quarter
  total_revenue_fq_h              revenue (for banks: total income)
  gross_profit_fq_h               gross profit (blank for banks)
  oper_income_fq_h                operating income
  net_income_fq_h                 net income
  earnings_per_share_diluted_fq_h diluted EPS
  eps_estimates_fq_h, revenue_estimates_fq_h   the analysts' estimates and the
                                  reported figure for each quarter (EPS as the
                                  analysts count it, usually adjusted)
  earnings_release_next_date      the next report
  float_shares_outstanding, beta_1_year
Amounts are in US dollars (fundamental_currency_code); the report says so when
not. The numbers come from the companies' filings as TradingView's data
provider collects them: open the 10-Q or 10-K on SEC EDGAR (nasdaq-news lists
them) before you rely on a number. --offline DIR reads quote-<TICKER>.json(.gz)
from DIR instead.

--metrics FILE merges one row per ticker into a JSON file (for notes or a sheet)
(TTM revenue and EPS, margins, growth, P/E, dividend yield).

Numbers only: this tool never says whether a stock is a buy. Not financial advice.
"""

import argparse
import datetime as _dt
import gzip
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "nasdaq-data"))
import us_data as E  # noqa: E402

FIELDS = {"revenue": "total_revenue_fq_h", "gross": "gross_profit_fq_h", "operating": "oper_income_fq_h",
          "net_income": "net_income_fq_h", "eps": "earnings_per_share_diluted_fq_h"}


class FactsError(Exception):
    pass


def _date(ts):
    return E.utc_of(ts).date() if isinstance(ts, (int, float)) else None


def _at(arr, i):
    return arr[i] if isinstance(arr, list) and i < len(arr) else None


def quarters(q):
    """Quote fields -> [{"end", "period", "revenue", "gross", "operating", "net_income", "eps"}], newest first.
    The period is the calendar quarter the fiscal quarter ends in."""
    ends = q.get("fiscal_period_end_fq_h") or []
    out = []
    for i, ts in enumerate(ends):
        d = _date(ts)
        if d is None:
            continue
        # the label comes from the quarter's own end date: TradingView's earnings_* lists are
        # shorter and can be offset from the *_fq_h figures, so they are not used per row
        row = {"end": d.isoformat(), "period": "%d-Q%d" % (d.year, (d.month - 1) // 3 + 1)}
        for k, f in FIELDS.items():
            v = _at(q.get(f), i)
            row[k] = float(v) if isinstance(v, (int, float)) else None
        out.append(row)
    return out


def pct(a, b):
    if a is None or b is None or b == 0:
        return None
    return round(100.0 * (a / b - 1) if b > 0 else 100.0 * (a - b) / abs(b), 1)


def margin(part, whole):
    if part is None or not whole:
        return None
    return round(100.0 * part / whole, 1)


def analyse(q, n=6):
    """One company's quote fields -> the result (pure)."""
    qs = quarters(q)
    if not qs:
        raise FactsError("TradingView has no quarterly numbers for this ticker")
    rows = []
    for i, r in enumerate(qs[:n]):
        prev = qs[i + 4] if i + 4 < len(qs) else None
        rows.append(dict(r, revenue_yoy=pct(r["revenue"], prev and prev["revenue"]),
                         net_income_yoy=pct(r["net_income"], prev and prev["net_income"]),
                         eps_yoy=pct(r["eps"], prev and prev["eps"]),
                         gross_margin=margin(r["gross"], r["revenue"]),
                         operating_margin=margin(r["operating"], r["revenue"]),
                         net_margin=margin(r["net_income"], r["revenue"])))

    def ttm(k, start=0):
        vals = [x[k] for x in qs[start:start + 4]]
        return sum(vals) if len(vals) == 4 and None not in vals else None
    est = (q.get("earnings_per_share_forecast_fq_h") or [None])[0]
    rev_est = (q.get("revenue_forecast_fq_h") or [None])[0]
    last = qs[0]
    out = {"name": q.get("description"), "sector": q.get("sector"), "industry": q.get("industry"),
           "currency": q.get("fundamental_currency_code") or "USD", "price": q.get("lp"),
           "quarters": rows, "period_end": last["end"], "period": last["period"],
           "last_report": _date(q.get("earnings_release_date")).isoformat()
           if isinstance(q.get("earnings_release_date"), (int, float)) else None,
           "next_report": _date(q.get("earnings_release_next_date")).isoformat()
           if isinstance(q.get("earnings_release_next_date"), (int, float)) else None,
           "revenue_ttm": ttm("revenue"), "net_income_ttm": ttm("net_income"), "eps_ttm": ttm("eps"),
           "revenue_ttm_yoy": pct(ttm("revenue"), ttm("revenue", 4)),
           "net_income_ttm_yoy": pct(ttm("net_income"), ttm("net_income", 4)),
           "pe_ttm": q.get("price_earnings_ttm"), "dividend_yield": q.get("dividends_yield_current"),
           "dps_fy": q.get("dps_common_stock_prim_issue_fy"), "market_cap": q.get("market_cap_basic"),
           "eps_estimate": est, "revenue_estimate": rev_est,
           "float_shares": q.get("float_shares_outstanding"), "shares": q.get("total_shares_outstanding"),
           "beta": q.get("beta_1_year")}
    out.update(surprises(q))
    eps_rep = q.get("earnings_per_share_fq")
    if isinstance(est, (int, float)) and isinstance(eps_rep, (int, float)):
        out["eps_reported_vs_estimate"] = {"reported": eps_rep, "estimate": est,
                                           "surprise_pct": pct(eps_rep, est)}
    return out


def _estimates(q, field):
    """{"2026-Q3": {"actual", "estimate", "analysts", "reported"}} from a *_estimates_fq_h list."""
    out = {}
    for e in q.get(field) or []:
        if not isinstance(e, dict) or not e.get("FiscalPeriod"):
            continue
        est = e.get("Estimate") or {}
        out[str(e["FiscalPeriod"])] = {"actual": e.get("Actual"), "estimate": est.get("average"),
                                       "analysts": est.get("est_num"), "reported": bool(e.get("IsReported"))}
    return out


def surprises(q, n=4):
    """The beat-or-miss record: {"surprises": [newest reported first], "next_estimate": {...} or None}."""
    eps, rev = _estimates(q, "eps_estimates_fq_h"), _estimates(q, "revenue_estimates_fq_h")
    periods = sorted(set(eps) | set(rev))
    rows, nxt = [], None
    for per in periods:
        e, r = eps.get(per) or {}, rev.get(per) or {}
        reported = e.get("reported") or r.get("reported")
        row = {"period": per, "eps": e.get("actual"), "eps_estimate": e.get("estimate"),
               "eps_surprise_pct": pct(e.get("actual"), e.get("estimate")),
               "revenue": r.get("actual"), "revenue_estimate": r.get("estimate"),
               "revenue_surprise_pct": pct(r.get("actual"), r.get("estimate")),
               "analysts": e.get("analysts") or r.get("analysts")}
        if reported and (row["eps"] is not None or row["revenue"] is not None):
            rows.append(row)
        elif not reported and nxt is None:
            nxt = row
    rows = rows[::-1][:n]
    beats = [r for r in rows if r["eps_surprise_pct"] is not None]
    return {"surprises": rows, "next_estimate": nxt,
            "eps_beats": sum(1 for r in beats if r["eps"] > r["eps_estimate"]), "eps_counted": len(beats)}


def changes(result):
    """Plain sentences: what changed in the newest quarter."""
    r = result["quarters"][0]
    cur = result["currency"]
    lines = []

    def money(v):
        if v is None:
            return "n/a"
        a = abs(v)
        if a >= 1e9:
            s = "%.2f bn" % (v / 1e9)
        elif a >= 1e6:
            s = "%.1f m" % (v / 1e6)
        else:
            s = "{:,.0f}".format(v)
        if cur == "USD":
            return "$" + s.replace(" bn", "B").replace(" m", "M")
        return "%s %s" % (cur, s)
    if r["revenue"] is not None:
        lines.append("Revenue %s in %s%s." % (money(r["revenue"]), r["period"],
                                             (", %+.1f%% on a year earlier" % r["revenue_yoy"])
                                             if r["revenue_yoy"] is not None else ""))
    if r["net_income"] is not None:
        lines.append("Net income %s%s, a %s net margin." % (
            money(r["net_income"]), (" (%+.1f%% on a year earlier)" % r["net_income_yoy"])
            if r["net_income_yoy"] is not None else "",
            ("%.1f%%" % r["net_margin"]) if r["net_margin"] is not None else "n/a"))
    if r["eps"] is not None:
        lines.append("Diluted EPS %s%.2f%s." % ("$" if cur == "USD" else cur + " ", r["eps"],
                                                (" (%+.1f%% on a year earlier)" % r["eps_yoy"])
                                                if r["eps_yoy"] is not None else ""))
    sp = (result.get("surprises") or [None])[0]
    if sp and sp["eps_surprise_pct"] is not None:
        lines.append("%s against the analysts: adjusted EPS %.2f (the analysts' basis, not the diluted EPS above) "
                     "vs %.2f expected (%+.1f%%)%s." % (
            sp["period"], sp["eps"], sp["eps_estimate"], sp["eps_surprise_pct"],
            ("; revenue %+.1f%% against the estimate" % sp["revenue_surprise_pct"])
            if sp["revenue_surprise_pct"] is not None else ""))
    else:
        s = result.get("eps_reported_vs_estimate")
        if s and s["surprise_pct"] is not None:
            lines.append("Against the analysts' estimate: EPS %.2f vs %.2f expected (%+.1f%%)." % (
                s["reported"], s["estimate"], s["surprise_pct"]))
    if result.get("eps_counted"):
        lines.append("Beat the EPS estimate in %d of the last %d quarters." % (result["eps_beats"],
                                                                               result["eps_counted"]))
    if result.get("next_report"):
        lines.append("Next report expected around %s: a position held into it carries that risk "
                     "(nasdaq-risk blocks a day trade on report days while earnings_blackout is on)." %
                     result["next_report"])
    return lines


def _m(v):
    if v is None:
        return "n/a"
    a = abs(v)
    if a >= 1e9:
        return "%.2fbn" % (v / 1e9)
    if a >= 1e6:
        return "%.1fm" % (v / 1e6)
    return "{:,.0f}".format(v)


def _p(v):
    return "n/a" if v is None else "%.1f%%" % v


def _pm(v):
    return "n/a" if v is None else "%+.1f%%" % v


def render(ticker, result):
    out = ["%s  %s  (%s, %s; amounts in %s)" % (ticker, result.get("name") or "", result.get("sector") or "?",
                                               result.get("industry") or "?",
                                               "US dollars" if result["currency"] == "USD" else result["currency"])]
    out.append("  %-8s %-10s %12s %8s %12s %8s %8s %8s %8s %9s" % (
        "quarter", "ended", "revenue", "yoy", "net income", "yoy", "net mgn", "op mgn", "EPS", "EPS yoy"))
    for r in result["quarters"]:
        out.append("  %-8s %-10s %12s %8s %12s %8s %8s %8s %8s %9s" % (
            r["period"], r["end"], _m(r["revenue"]), _pm(r["revenue_yoy"]), _m(r["net_income"]),
            _pm(r["net_income_yoy"]), _p(r["net_margin"]), _p(r["operating_margin"]),
            "n/a" if r["eps"] is None else "%.2f" % r["eps"], _pm(r["eps_yoy"])))
    out.append("  TTM: revenue %s (%s), net income %s (%s), EPS %s; P/E %s; dividend yield %s." % (
        _m(result["revenue_ttm"]), _pm(result["revenue_ttm_yoy"]), _m(result["net_income_ttm"]),
        _pm(result["net_income_ttm_yoy"]), "n/a" if result["eps_ttm"] is None else "%.2f" % result["eps_ttm"],
        "n/a" if result["pe_ttm"] is None else "%.1f" % result["pe_ttm"], _p(result["dividend_yield"])))
    out.append("  Last report %s; next %s. Float %s shares of %s; market cap %s; 1-year beta %s." % (
        result.get("last_report") or "n/a", result.get("next_report") or "not announced",
        _m(result.get("float_shares")), _m(result.get("shares")), _m(result.get("market_cap")),
        "n/a" if result.get("beta") is None else "%.2f" % result["beta"]))
    if result.get("surprises"):
        out.append("  %-8s %10s %10s %8s %12s %12s %8s" % ("quarter", "adj EPS", "estimate", "surprise", "revenue",
                                                          "estimate", "surprise"))
        for r in result["surprises"]:
            out.append("  %-8s %10s %10s %8s %12s %12s %8s" % (
                r["period"], "n/a" if r["eps"] is None else "%.2f" % r["eps"],
                "n/a" if r["eps_estimate"] is None else "%.2f" % r["eps_estimate"], _pm(r["eps_surprise_pct"]),
                _m(r["revenue"]), _m(r["revenue_estimate"]), _pm(r["revenue_surprise_pct"])))
        nx = result.get("next_estimate")
        if nx:
            out.append("  %-8s %10s %10s %8s %12s %12s %8s  (expected, %s analysts)" % (
                nx["period"], "", "n/a" if nx["eps_estimate"] is None else "%.2f" % nx["eps_estimate"], "", "",
                _m(nx["revenue_estimate"]), "", nx.get("analysts") or "?"))
    for line in changes(result):
        out.append("  " + line)
    return out


def metrics_row(ticker, result):
    r = result["quarters"][0]
    return {"ticker": ticker, "name": result.get("name"), "period_end": result["period_end"],
            "currency": result["currency"], "revenue_ttm": result["revenue_ttm"],
            "net_income_ttm": result["net_income_ttm"],
            "eps_ttm": None if result["eps_ttm"] is None else round(result["eps_ttm"], 4),
            "revenue_growth_yoy": r["revenue_yoy"], "net_income_growth_yoy": r["net_income_yoy"],
            "eps_growth_yoy": r["eps_yoy"], "gross_margin": r["gross_margin"],
            "operating_margin": r["operating_margin"], "net_margin": r["net_margin"],
            "pe_ttm": None if result["pe_ttm"] is None else round(result["pe_ttm"], 2),
            "dividend_yield": None if result["dividend_yield"] is None else round(result["dividend_yield"], 2),
            "next_report": result.get("next_report"), "eps_beats": result.get("eps_beats"),
            "eps_counted": result.get("eps_counted"), "float_shares": result.get("float_shares"),
            "source": "TradingView fundamentals (US)"}


def load_offline(folder, ticker):
    for name in ("quote-%s.json" % ticker, "quote-%s.json.gz" % ticker):
        p = os.path.join(folder, name)
        if os.path.exists(p):
            opener = gzip.open if p.endswith(".gz") else open
            with opener(p, "rt", encoding="utf-8") as fh:
                doc = json.load(fh)
            return doc.get(ticker, doc) if isinstance(doc, dict) else doc
    raise FactsError("no quote-%s.json in %s" % (ticker, folder))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Earnings reader for nasdaq-analyst (US stocks, TradingView "
                                             "fundamentals).")
    ap.add_argument("tickers", nargs="+", help="US tickers, e.g. MGNI AAPL (NYSE:IBM for another exchange)")
    ap.add_argument("--quarters", type=int, default=6)
    ap.add_argument("--metrics", metavar="FILE", help="merge a row per ticker into this JSON")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--now", help="the as_of date for --metrics (YYYY-MM-DD)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    tickers = []
    for t in a.tickers:
        try:
            s = E.norm_symbol(t)
        except E.USDataError as e:
            print("facts.py: %s" % e, file=sys.stderr)
            return 1
        if s not in tickers:
            tickers.append(s)
    data, errors = {}, {}
    if a.offline:
        for t in tickers:
            try:
                data[t] = load_offline(a.offline, t)
            except FactsError as e:
                errors[t] = str(e)
    else:
        try:
            r = E.quote(tickers)
        except E.USDataError as e:
            print("facts.py: %s" % e, file=sys.stderr)
            return 1
        data, errors = r["ok"], dict(r["errors"])
    results = {}
    for t in tickers:
        if t not in data:
            continue
        try:
            results[t] = analyse(data[t], a.quarters)
        except FactsError as e:
            errors[t] = str(e)
    if a.metrics and results:
        doc = {}
        if os.path.exists(a.metrics):
            with open(a.metrics, encoding="utf-8") as fh:
                doc = json.load(fh)
        rows = {r["ticker"]: r for r in doc.get("companies", [])}
        for t, res in results.items():
            rows[t] = metrics_row(t, res)
        doc = {"as_of": a.now or _dt.date.today().isoformat(), "companies": [rows[k] for k in sorted(rows)]}
        d = os.path.dirname(a.metrics)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.metrics, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    if a.json:
        print(json.dumps({"results": results, "errors": errors}, indent=2, ensure_ascii=False))
    else:
        for t in tickers:
            if t in results:
                for line in render(t, results[t]):
                    print(line)
                print("")
        for t, e in sorted(errors.items()):
            print("%s: %s" % (t, e))
        if a.metrics and results:
            print("Merged %d row(s) into %s." % (len(results), a.metrics))
        print("Numbers from TradingView's fundamentals: check the company's 10-Q or 10-K on SEC EDGAR before you "
              "rely on one. Numbers only, never a verdict on the stock. Not financial advice.")
    return 0 if results and not errors else 1


if __name__ == "__main__":
    sys.exit(main())
