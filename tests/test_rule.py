"""The Stocks in Play rule, the pool ranking and the paper journal on 2026-12-07 (real bars)."""

import datetime
import json
import os
import unittest

from _load import DAY, load, workdir

E = load("nasdaq-data", "us_data")
R = load("nasdaq-data", "rule")
P = load("nasdaq-data", "pool")
paper = load("nasdaq-data", "paper")
D = datetime.date(2026, 12, 7)
SYMS = ["AAL", "CDNA", "JD", "MGNI", "TLN"]


class Rule(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.intra, cls.daily, failed = P.history(SYMS, offline=DAY)
        assert not failed, failed
        cls.st = R.settings()
        cls.now = E.et_to_utc(datetime.datetime(2026, 12, 7, 9, 36))

    def test_defaults(self):
        st = self.st
        self.assertEqual((st["range_minutes"], st["min_rvol"], st["top_n"], st["target_r"]), (5, 1.0, 20, 3.0))
        self.assertEqual((st["min_price"], st["min_dollar_volume"], st["min_atr"], st["rvol_days"]),
                         (5.0, 20000000.0, 0.5, 14))
        self.assertEqual((st["no_entries_after"], st["flat_by"]), ("15:30", "15:50"))

    def test_mgni_is_in_play_with_its_levels(self):
        cands, top, skipped = P.rank(self.intra, self.daily, D, self.st, None, self.now)
        self.assertEqual(skipped, {})
        by = {c["symbol"]: c for c in cands}
        self.assertEqual([c["symbol"] for c in top], ["MGNI", "CDNA", "TLN", "JD"])     # highest RVOL first
        self.assertAlmostEqual(by["MGNI"]["rvol"], 24.84, places=2)
        lv = by["MGNI"]["levels"]
        self.assertEqual((lv["entry"], lv["stop"], lv["target"], lv["risk"]), (30.66, 29.61, 33.81, 1.05))
        self.assertEqual(lv["stop_label"], "one cent under the opening-range low")
        self.assertEqual(by["AAL"]["why_not"], "moves too little (ATR under $0.50)")

    def test_earnings_day_is_left_out(self):
        cands, top, _ = P.rank(self.intra, self.daily, D, self.st, {"MGNI": "2026-12-07"}, self.now)
        self.assertNotIn("MGNI", [c["symbol"] for c in top])
        self.assertEqual({c["symbol"]: c.get("why_not") for c in cands}["MGNI"], "earnings 2026-12-07")

    def test_no_peeking_before_the_range_closes(self):
        early = E.et_to_utc(datetime.datetime(2026, 12, 7, 9, 34))
        cands, top, skipped = P.rank(self.intra, self.daily, D, self.st, None, early)
        self.assertEqual(top, [])
        self.assertEqual(sorted(skipped), SYMS)

    def test_slots_and_early_close(self):
        self.assertEqual(R.slots_for(D, self.st), (1, 71, 75))                     # 09:35, 15:30, 15:50
        self.assertEqual(R.slots_for(datetime.date(2026, 11, 27), self.st), (1, 35, 39))   # 12:30, 12:50
        self.assertEqual(R.slot_time(D, 0), datetime.datetime(2026, 12, 7, 9, 35))
        self.assertEqual((R.tick(0.5), R.tick(30)), (0.0001, 0.01))

    def test_the_day_played_out(self):
        rows, info = paper.play_day(self.intra, self.daily, D, self.st, None, {"MGNI"})
        by = {r["symbol"]: r for r in rows}
        self.assertEqual(info["in_play"], 4)
        m = by["MGNI"]
        self.assertEqual((m["status"], m["fill_time"], m["exit_time"], m["ticketed"]), ("loss", "09:40", "12:40", True))
        self.assertAlmostEqual(m["R"], -1.031, places=3)                         # -1R plus fees and slippage
        self.assertEqual(by["CDNA"]["status"], "no fill")
        self.assertIsNone(by["CDNA"]["R"])
        self.assertEqual((by["JD"]["status"], by["JD"]["exit_time"]), ("flat", "15:50"))
        self.assertEqual(by["TLN"]["status"], "loss")

    def test_the_journal_keeps_the_0935_picks(self):
        # day.py journals the list it picked live, not a re-ranking on the day's final bars
        cands, top, _ = P.rank(self.intra, self.daily, D, self.st, None, self.now)
        picked = [c for c in top if c["symbol"] in ("CDNA", "MGNI")]
        rows, info = paper.play_day(self.intra, self.daily, D, self.st, None, {"MGNI"}, picked=picked)
        self.assertEqual([r["symbol"] for r in rows], ["MGNI", "CDNA"])      # RVOL order, as picked
        self.assertEqual(info["in_play"], 2)
        self.assertAlmostEqual([r for r in rows if r["symbol"] == "MGNI"][0]["R"], -1.031, places=3)

    def test_worst_case_when_a_bar_touches_both(self):
        row = [None, {"o": 10.0, "h": 10.2, "l": 9.9, "c": 10.1}, {"o": 10.1, "h": 10.5, "l": 9.5, "c": 10.0}]
        row += [{"o": 10.0, "h": 10.0, "l": 10.0, "c": 10.0}] * 3
        lv = {"entry": 10.1, "stop": 9.8, "target": 10.4, "risk": 0.3, "last_entry_slot": 4}
        worst = R.simulate(row, 1, lv, 4, 0.0, "worst")
        self.assertEqual(worst["status"], "loss")
        self.assertAlmostEqual(worst["R"], -1.0, places=6)


class Journal(unittest.TestCase):
    def test_the_gate_stays_shut_until_the_paper_trades_show_an_edge(self):
        work = workdir()
        path = os.path.join(work, "paper_journal.json")
        cfg = {"require_paper_edge": True}
        self.assertFalse(paper.gate(cfg, path)["open"])

        def journal(rs):
            trades = [{"date": "2026-11-%02d" % (1 + i % 12), "symbol": "X%d" % i, "status": "win" if r > 0 else "loss",
                       "R": r, "pct": r} for i, r in enumerate(rs)]
            with open(path, "w") as fh:
                json.dump({"trades": trades}, fh)

        journal([3.0, -1.0] * 10)                       # 20 trades: too few
        g = paper.gate(cfg, path)
        self.assertFalse(g["open"])
        self.assertIn("the gate needs 30+ trades over 10+ sessions", g["why"])
        journal([-1.0] * 24 + [0.5] * 16)               # 40 trades, losing
        g = paper.gate(cfg, path)
        self.assertFalse(g["open"])
        self.assertIn("not positive after one standard error", g["why"])
        journal([3.0, -1.0, -1.0] * 14)                 # 42 trades, +0.333R average
        g = paper.gate(cfg, path)
        self.assertTrue(g["open"] and g["edge"])
        self.assertTrue(paper.gate({"require_paper_edge": False}, os.path.join(work, "none.json"))["open"])

    def test_store_replaces_the_day(self):
        work = workdir()
        path = os.path.join(work, "j.json")
        rows = [{"date": "2026-12-07", "symbol": "MGNI", "status": "loss", "R": -1.031, "pct": -3.5}]
        paper.store(rows, {"in_play": 1}, D, path, "offline")
        paper.store(rows, {"in_play": 1}, D, path, "offline")
        s = paper.score(paper.load(path))
        self.assertEqual((s["trades"], s["days"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
