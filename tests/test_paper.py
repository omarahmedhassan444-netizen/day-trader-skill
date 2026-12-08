"""trader-egx/paper.py tests: the STRONG DAY and OVERNIGHT paper signals on a made-up market."""

import datetime
import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout

from _load import load

paper = load("trader-egx", "paper")
E = paper.E
D1, D2 = datetime.date(2026, 11, 3), datetime.date(2026, 11, 4)   # Tuesday, Wednesday


def bars(day, path):
    """54 five-minute bars on a Cairo day; path(slot) -> close. Each bar opens at the last close."""
    out, prev = [], path(0)
    for i in range(54):
        c = path(i)
        t = E.ts_of(E.cairo_to_utc(datetime.datetime.combine(day, datetime.time(10, 0)) +
                                   datetime.timedelta(minutes=5 * i)))
        out.append({"t": t, "o": prev, "h": max(prev, c), "l": min(prev, c), "c": c, "v": 100})
        prev = c
    return out


# UP climbs 1% by 11:00 and ends +2%; FLAT stays at 10; DOWN falls. Next day everything opens +1%.
MARKET = {
    "UP": bars(D1, lambda i: 10 * (1 + 0.02 * i / 53)) + bars(D2, lambda i: 10.2 * 1.01),
    "FLAT": bars(D1, lambda i: 10.0) + bars(D2, lambda i: 10.0),
    "DOWN": bars(D1, lambda i: 10 * (1 - 0.01 * i / 53)) + bars(D2, lambda i: 9.9),
}


def fetch_at(clock):
    def fetch(symbols, sessions):
        now = E.ts_of(clock.now())
        return {s: paper.day_slots([b for b in MARKET[s] if b["t"] + 300 <= now]) for s in symbols}, {}
    return fetch


class Signals(unittest.TestCase):
    def test_strong_and_overnight(self):
        data = {s: paper.day_slots(b) for s, b in MARKET.items()}
        market, prices = paper.strong_signal(data, D1)
        self.assertAlmostEqual(market, (2.0 * 11 / 53 - 1.0 * 11 / 53) / 3, places=2)   # % from the open to 11:00
        self.assertEqual(sorted(prices), ["DOWN", "FLAT", "UP"])
        self.assertEqual(sorted(paper.overnight_signal(data, D1)), ["UP"])
        self.assertEqual(paper.nextday_signal(data, D1), {})                 # no yesterday in the data
        self.assertEqual(sorted(paper.nextday_signal(data, D2, up_pct=0.5)), ["UP"])   # +1% over 10.2

    def test_next_day_sells_at_14_20_the_next_session(self):
        data = {s: paper.day_slots(b) for s, b in MARKET.items()}
        j = {"days": {}, "trades": []}
        paper.add_trades(j, "nextday", D1, {"UP": 10.2}, paper.FLAT_SLOT)
        self.assertEqual(paper.resolve(j, data, datetime.datetime(2026, 11, 4, 14, 0), 0.0), [])   # not yet
        done = paper.resolve(j, data, datetime.datetime(2026, 11, 4, 14, 21), 0.0, 0.0)
        self.assertEqual((done[0]["exit_date"], done[0]["pct"]), ("2026-11-04", 1.0))

    def test_price_with_no_trade_is_the_last_close(self):
        data = paper.day_slots(MARKET["UP"][:10])
        self.assertEqual(paper.price_at(data, D1, 30), MARKET["UP"][9]["c"])


class Day(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "j.json")
        self.pushed = []

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_day(self, start, strong_pct=None):
        clock = E_sim(start)
        old = paper.STRONG_PCT
        if strong_pct is not None:
            paper.STRONG_PCT = strong_pct
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                paper.run_day(clock.now, clock.sleep, fetch_at(clock),
                              lambda t, b, u: self.pushed.append((t, b)), self.path, 0.021, ["UP", "FLAT", "DOWN"])
        finally:
            paper.STRONG_PCT = old
        return out.getvalue(), clock

    def test_two_days(self):
        text, clock = self.run_day(datetime.datetime(2026, 11, 3, 9, 50), strong_pct=0.001)
        self.assertGreaterEqual(E.to_cairo(clock.now()).time(), datetime.time(14, 20))
        j = paper.load_journal(self.path)
        strong = [t for t in j["trades"] if t["strategy"] == "strong"]
        self.assertEqual(len(strong), 3)
        self.assertTrue(all(t["pct"] is not None for t in strong))        # closed at 14:20
        night = [t for t in j["trades"] if t["strategy"] == "overnight"]
        self.assertEqual([(t["symbol"], t["exit"]) for t in night], [("UP", None)])
        titles = [t for t, _ in self.pushed]
        self.assertIn("EGX PAPER strong day", titles)
        self.assertIn("EGX PAPER overnight", titles)

        text, clock = self.run_day(datetime.datetime(2026, 11, 4, 9, 50))
        j = paper.load_journal(self.path)
        night = [t for t in j["trades"] if t["strategy"] == "overnight" and t["date"] == "2026-11-03"][0]
        self.assertEqual(night["exit_date"], "2026-11-04")
        self.assertAlmostEqual(night["pct"], (10.302 / night["entry"] - 1) * 100 - 0.042 - paper.SPREAD_PCT, places=2)
        self.assertTrue(any("OVERNIGHT" in b for t, b in self.pushed if t == "EGX PAPER result"))
        self.assertIn("NEXT DAY", "\n".join(paper.report_lines(j)))
        rep = "\n".join(paper.report_lines(j))
        self.assertIn("OVERNIGHT", rep)
        self.assertIn("Paper only", rep)

    def test_not_a_strong_day(self):
        text, _ = self.run_day(datetime.datetime(2026, 11, 3, 9, 50))
        self.assertIn("not a strong day", text)
        j = paper.load_journal(self.path)
        self.assertFalse(any(t["strategy"] == "strong" for t in j["trades"]))

    def test_closed_day_does_nothing(self):
        text, _ = self.run_day(datetime.datetime(2026, 11, 6, 9, 50))   # Friday
        self.assertIn("EGX is closed", text)

    def test_late_start_skips_the_11_check(self):
        text, _ = self.run_day(datetime.datetime(2026, 11, 3, 12, 0))
        self.assertIn("started after 11:05", text)


def E_sim(cairo_start):
    entry = load("trader-entry", "entry")
    return entry.SimClock(E.cairo_to_utc(cairo_start))


if __name__ == "__main__":
    unittest.main()
