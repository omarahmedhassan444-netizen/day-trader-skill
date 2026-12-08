"""trader-egx/day.py tests: the whole day in one command, replayed on COMI 3 Nov 2026."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX, ROOT

day = load("trader-egx", "day")


class Pick(unittest.TestCase):
    def test_your_names_win_and_off_list_is_said(self):
        syms, why = day.pick_symbols(["comi", "xyz1"], {"same_day_list": ["COMI"]})
        self.assertEqual(syms, ["COMI", "XYZ1"])
        self.assertIn("not on your T+0 list: XYZ1", why)

    def test_daily_setups_on_the_t0_list(self):
        import datetime
        d0 = datetime.date(2026, 8, 1)
        up = [(d0 + datetime.timedelta(days=i), 10.0 + i * 0.01, 200000) for i in range(40)]
        up[-1] = (up[-1][0], 12.0, 200000)                           # a 20-day breakout
        flat = [(d0 + datetime.timedelta(days=i), 10.0, 900000) for i in range(40)]
        syms, why = day.pick_symbols([], {"same_day_list": ["AAA", "BBB"]},
                                     {"AAA": up, "BBB": flat, "CCC": up}, 3)
        self.assertEqual(syms, ["AAA"])                               # CCC is not T+0
        self.assertIn("breakout_20d", why)
        syms, why = day.pick_symbols([], {"same_day_list": ["BBB"]}, {"BBB": flat}, 3)
        self.assertEqual(syms, ["BBB"])
        self.assertIn("most traded", why)


class Replay(unittest.TestCase):
    def test_the_whole_day(self):
        tmp = tempfile.mkdtemp()
        cwd = os.getcwd()
        try:
            os.makedirs(os.path.join(tmp, "trader"))
            os.makedirs(os.path.join(tmp, "charts"))
            shutil.copy(os.path.join(FIX, "trader-entry", "COMI-2026-11-03-5m.json"),
                        os.path.join(tmp, "charts", "COMI.json"))
            with open(os.path.join(ROOT, "trader-budget", "config.example.json")) as fh:
                cfg = json.load(fh)
            cfg["same_day_list"] = ["COMI"]
            with open(os.path.join(tmp, "trader", "config.json"), "w") as fh:
                json.dump(cfg, fh)
            os.chdir(tmp)
            out = io.StringIO()
            with redirect_stdout(out):
                code = day.main(["COMI", "--offline", "charts", "--now", "2026-11-03 09:50", "--no-replay",
                                 "--alerts-offline", os.path.join(FIX, "trader-alerts")])
            text = out.getvalue()
            self.assertEqual(code, 0, text)
            self.assertIn("10:15 Cairo  GET READY  COMI", text)
            self.assertIn("10:25 Cairo  COMI TRIGGERED at 10:25, EGP 122.41", text)
            self.assertIn("TICKET  BUY 306 COMI at market, stop 121.75, target 123.07, sell by 14:20.", text)
            self.assertIn("14:15 Cairo  ALERT 5-minute warning", text)
            self.assertIn("14:21 Cairo  the session is over", text)
            self.assertIn("SUMMARY  Tickets 1 (COMI). GET READY 1 (COMI). LATE 0", text)
            self.assertIn("Mac awake all day", text)
            self.assertNotIn("$", text)
            with open(os.path.join(tmp, "trader", "orders.json")) as fh:
                self.assertEqual(json.load(fh)["orders"][0]["qty"], "306")
        finally:
            os.chdir(cwd)
            shutil.rmtree(tmp)

    def test_two_trades_a_day(self):
        tmp = tempfile.mkdtemp()
        cwd = os.getcwd()
        try:
            os.makedirs(os.path.join(tmp, "trader"))
            os.makedirs(os.path.join(tmp, "charts"))
            src = os.path.join(FIX, "trader-entry", "COMI-2026-11-03-5m.json")
            shutil.copy(src, os.path.join(tmp, "charts", "COMI.json"))
            with open(src) as fh:
                doc = json.load(fh)
            doc["chart"]["result"][0]["meta"]["symbol"] = "ETEL"   # the same day, as a second stock
            with open(os.path.join(tmp, "charts", "ETEL.json"), "w") as fh:
                json.dump(doc, fh)
            with open(os.path.join(ROOT, "trader-budget", "config.example.json")) as fh:
                cfg = json.load(fh)
            cfg.update(same_day_list=["COMI", "ETEL"], trades_per_day=2)
            with open(os.path.join(tmp, "trader", "config.json"), "w") as fh:
                json.dump(cfg, fh)
            os.chdir(tmp)
            out = io.StringIO()
            with redirect_stdout(out):
                code = day.main(["COMI", "ETEL", "--offline", "charts", "--now", "2026-11-03 09:50", "--no-replay",
                                 "--alerts-offline", os.path.join(FIX, "trader-alerts")])
            text = out.getvalue()
            self.assertEqual(code, 0, text)
            self.assertIn("each one is sized on EGP 25000.0", text)
            self.assertIn("TICKET 1 of up to 2  BUY 153 COMI", text)     # 75% of EGP 25,000 / 122.41
            self.assertIn("still watching ETEL for trade 2", text)
            self.assertIn("TICKET 2 of up to 2  BUY 153 ETEL", text)
            self.assertIn("14:21 Cairo  the session is over", text)
        finally:
            os.chdir(cwd)
            shutil.rmtree(tmp)

    def test_a_blocked_trade_means_no_trade(self):
        tmp = tempfile.mkdtemp()
        cwd = os.getcwd()
        try:
            os.makedirs(os.path.join(tmp, "trader"))
            os.makedirs(os.path.join(tmp, "charts"))
            shutil.copy(os.path.join(FIX, "trader-entry", "COMI-2026-11-03-5m.json"),
                        os.path.join(tmp, "charts", "COMI.json"))
            with open(os.path.join(ROOT, "trader-budget", "config.example.json")) as fh:
                cfg = json.load(fh)
            cfg["same_day_list"] = ["ETEL"]                           # COMI is not T+0 here: risk BLOCKs it
            with open(os.path.join(tmp, "trader", "config.json"), "w") as fh:
                json.dump(cfg, fh)
            os.chdir(tmp)
            out = io.StringIO()
            with redirect_stdout(out):
                code = day.main(["COMI", "--offline", "charts", "--now", "2026-11-03 09:50", "--no-replay"])
            text = out.getvalue()
            self.assertEqual(code, 0)
            self.assertIn("BLOCKED by your limits", text)
            self.assertNotIn("TICKET  BUY", text)
        finally:
            os.chdir(cwd)
            shutil.rmtree(tmp)


class FailedBreakout(unittest.TestCase):
    RES = {"level": 122.0, "trigger": {"price": 122.41, "time": "10:25"}}

    def test_check(self):
        self.assertIsNone(day.breakout_check(self.RES, 122.30))          # still above: holds
        self.assertIsNone(day.breakout_check(self.RES, None))            # no price: no verdict
        why = day.breakout_check(self.RES, 121.90)
        self.assertIn("back to 121.9, at or under the breakout level 122.0", why)
        self.assertIn("Don't buy", why)
        self.assertIsNotNone(day.breakout_check(self.RES, 122.0))        # exactly at the level fails too

    def _replay(self, lp):
        tmp = tempfile.mkdtemp()
        cwd = os.getcwd()
        try:
            for d in ("trader", "charts", "quotes"):
                os.makedirs(os.path.join(tmp, d))
            shutil.copy(os.path.join(FIX, "trader-entry", "COMI-2026-11-03-5m.json"),
                        os.path.join(tmp, "charts", "COMI.json"))
            with open(os.path.join(tmp, "quotes", "tradingview-COMI.json"), "w") as fh:
                json.dump({"lp": lp}, fh)
            with open(os.path.join(ROOT, "trader-budget", "config.example.json")) as fh:
                cfg = json.load(fh)
            cfg["same_day_list"] = ["COMI"]
            with open(os.path.join(tmp, "trader", "config.json"), "w") as fh:
                json.dump(cfg, fh)
            os.chdir(tmp)
            out = io.StringIO()
            with redirect_stdout(out):
                code = day.main(["COMI", "--offline", "charts", "--now", "2026-11-03 09:50", "--no-replay",
                                 "--quotes-offline", "quotes",
                                 "--alerts-offline", os.path.join(FIX, "trader-alerts")])
            return code, out.getvalue()
        finally:
            os.chdir(cwd)
            shutil.rmtree(tmp)

    def test_price_back_under_the_level_means_no_ticket(self):
        code, text = self._replay(121.90)
        self.assertEqual(code, 0)
        self.assertIn("FAILED BREAKOUT COMI", text)
        self.assertNotIn("TICKET  BUY", text)

    def test_price_still_above_gives_the_ticket(self):
        code, text = self._replay(122.45)
        self.assertEqual(code, 0, text)
        self.assertIn("COMI TRIGGERED at 10:25, EGP 122.41, live 122.45", text)
        self.assertIn("TICKET  BUY 306 COMI", text)


class Connection(unittest.TestCase):
    def _run(self, fail_times):
        calls = {"n": 0}
        comi = os.path.join(FIX, "trader-entry", "COMI-2026-11-03-5m.json")

        def fetch(symbols, d):
            calls["n"] += 1
            if calls["n"] <= fail_times:
                raise day.E.EGXDataError("could not reach data.tradingview.com: nodename nor servname provided")
            return {"COMI": day.entry.get_chart("COMI", "5m", offline=comi)}, {}
        clock = day.entry.SimClock(day.entry.parse_now("2026-11-03 10:14"))
        pushed = []
        out = io.StringIO()
        with redirect_stdout(out):
            res = day.watch(["COMI"], fetch, clock.now, clock.sleep, lambda t, b, u: pushed.append(t), {})
        return res, out.getvalue(), pushed

    def test_a_dropped_connection_does_not_end_the_day(self):
        (sym, res), text, pushed = self._run(3)
        self.assertEqual(sym, "COMI")
        self.assertEqual(res["trigger"]["time"], "10:25")
        self.assertIn("no connection: could not reach data.tradingview.com", text)
        self.assertIn("connection is back", text)

    def test_ten_minutes_down_stops_and_says_so(self):
        (sym, why), text, pushed = self._run(1000)
        self.assertIsNone(sym)
        self.assertIn("no connection to the market data for 10 minutes", why)
        self.assertIn("EGX NO CONNECTION", pushed)

    def test_delayed_data_is_pushed_once_and_named_in_late(self):
        # the fixture is TradingView's delayed feed (900 seconds): every trigger would come out LATE
        (sym, res), text, pushed = self._run(0)
        self.assertEqual(pushed.count("EGX DATA 15 MIN LATE"), 1)
        self.assertIn("python3 trader-egx/egx_data.py login", text)

    def test_sleep_is_not_counted_as_no_connection(self):
        # the Mac sleeps 40 minutes mid-morning, then the Wi-Fi takes 3 minutes to come back
        comi = os.path.join(FIX, "trader-entry", "COMI-2026-11-03-5m.json")
        clock = day.entry.SimClock(day.entry.parse_now("2026-11-03 10:14"))
        state = {"n": 0}

        def sleep(sec):
            state["n"] += 1
            clock.sleep(2400 if state["n"] == 3 else sec)

        def fetch(symbols, d):
            local = day.E.to_cairo(clock.now())
            if local.hour == 10 and 55 <= local.minute < 58:
                raise day.E.EGXDataError("could not reach data.tradingview.com: nodename nor servname provided")
            return {"COMI": day.entry.get_chart("COMI", "5m", offline=comi)}, {}
        pushed = []
        out = io.StringIO()
        with redirect_stdout(out):
            sym, res = day.watch(["COMI", "ETEL"], fetch, clock.now, sleep,
                                 lambda t, b, u: pushed.append(t), {"no_entries_after": "11:30"})
        text = out.getvalue()
        self.assertIn("the Mac was asleep from", text)
        self.assertIn("EGX MAC WAS ASLEEP", pushed)
        self.assertNotIn("EGX NO CONNECTION", pushed)


class Crash(unittest.TestCase):
    def test_a_crash_is_pushed_not_silent(self):
        pushed = []
        old_notify, old_pick = day.E.notify, day.pick_symbols
        day.E.notify = lambda t, b, cfg=None, urgent=False: (pushed.append((t, urgent)), ([], []))[1]
        day.pick_symbols = lambda *a: 1 / 0
        tmp = tempfile.mkdtemp()
        try:
            cfg = os.path.join(tmp, "config.json")
            with open(cfg, "w") as fh:
                json.dump({"paper": True}, fh)
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                code = day.main(["COMI", "--config", cfg, "--now", "2026-11-03 09:50", "--no-paper"])
            self.assertEqual(code, 1)
            self.assertIn(("EGX TOOL STOPPED", True), pushed)
            self.assertIn("ZeroDivisionError", out.getvalue())
        finally:
            day.E.notify, day.pick_symbols = old_notify, old_pick
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
