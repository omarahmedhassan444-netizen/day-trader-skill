"""trader-egx/backtest.py tests: day.py's rule on past sessions (offline, COMI's 60-session fixture)."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout

from _load import load, FIX

bt = load("trader-egx", "backtest")


def session(closes, opens=None, lows=None, highs=None, vol=100):
    """54 bars from closes (padded flat with the last one)."""
    closes = list(closes) + [closes[-1]] * (bt.SESSION_BARS - len(closes))
    rows = []
    for i, c in enumerate(closes):
        o = (opens or {}).get(i, c)
        rows.append({"o": o, "h": (highs or {}).get(i, max(o, c)), "l": (lows or {}).get(i, min(o, c)),
                     "c": c, "v": vol})
    return rows


class RunSession(unittest.TestCase):
    # opening range 9.90 to 10.00 (high from the 10:00 bar), mid 9.95
    BASE = [10.0, 9.95, 9.95]

    def test_no_trigger(self):
        self.assertIsNone(bt.run_session(session(self.BASE + [9.96] * 51)))

    def test_warned_trigger_hits_the_target(self):
        D = session(self.BASE + [9.97, 10.05, 10.06, 10.20], lows={0: 9.90})
        r = bt.run_session(D)
        self.assertEqual((r["status"], r["late"], r["time"], r["entry"], r["stop"]), ("trade", False, "10:25", 10.06, 9.95))
        self.assertEqual(r["R1"], 1.0)        # 10.06 + 0.11 = 10.17, reached at the 10:30 bar

    def test_far_below_then_jump_is_late(self):
        D = session([10.0, 9.50, 9.50, 9.50, 10.10, 10.12], lows={0: 9.40})
        self.assertTrue(bt.run_session(D)["late"])

    def test_next_open_back_under_the_level_is_a_failed_breakout(self):
        D = session(self.BASE + [10.05, 9.99], opens={4: 9.99}, lows={0: 9.90})
        self.assertEqual(bt.run_session(D)["status"], "failed")

    def test_a_bar_touching_both_counts_as_the_stop(self):
        D = session(self.BASE + [10.05, 10.06, 10.06], lows={0: 9.90, 5: 9.90}, highs={5: 10.50})
        self.assertEqual(bt.run_session(D)["R1"], -1.0)

    def test_fees_come_off(self):
        D = session(self.BASE + [9.97, 10.05, 10.06, 10.20], lows={0: 9.90})
        self.assertLess(bt.run_session(D, fee_pct=0.05)["R1"], 1.0)


class Offline(unittest.TestCase):
    def test_comi_report_and_json(self):
        tmp = tempfile.mkdtemp()
        try:
            shutil.copy(os.path.join(FIX, "trader-timemachine", "COMI-60d5m.json.gz"), tmp)
            out_json = os.path.join(tmp, "bt.json")
            out = io.StringIO()
            with redirect_stdout(out):
                code = bt.main(["--offline", tmp, "--fee-pct", "0.021", "--write", out_json,
                                "--config", os.path.join(tmp, "none.json")])
            text = out.getvalue()
            self.assertEqual(code, 0, text)
            self.assertIn("EGX backtest: day.py's opening-range breakout", text)
            self.assertIn("THE RULE AS day.py TRADES IT", text)
            self.assertIn("Nothing was placed", text)
            with open(out_json) as fh:
                d = json.load(fh)
            self.assertGreater(d["counts"]["sessions"], 40)
            self.assertTrue(all(t["symbol"] == "COMI" for t in d["trades"]))
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
