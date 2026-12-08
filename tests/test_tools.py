"""Every tool end to end, offline, on 2026-12-07 (real bars, real filings, real headlines)."""

import datetime
import io
import json
import os
import unittest
import zipfile

from _load import DAY, FIX, load, run, workdir

NOW = "2026-12-07 09:36"


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class OneTrade(unittest.TestCase):
    """The path day.py walks for one ticket: entry, exit, odds, size, risk, ticket, yes, alerts."""

    @classmethod
    def setUpClass(cls):
        cls.w = w = workdir()
        code, cls.setup = run("nasdaq-data", "us_data", ["setup"], w)
        assert code == 0, cls.setup
        _, cls.entry = run("nasdaq-entry", "entry", ["check", "MGNI", "--offline", DAY, "--now", NOW, "--write"], w)
        _, cls.exit = run("nasdaq-exit", "exit", ["plan", "--write", "--now", NOW], w)
        _, cls.tm = run("nasdaq-timemachine", "timemachine",
                        ["run", "--offline", os.path.join(DAY, "5m", "MGNI.json.gz"), "--seed", "1", "--now", NOW], w)
        _, cls.size = run("nasdaq-budget", "size", ["--write", "--now", NOW], w)
        cls.risk_code, cls.risk = run("nasdaq-risk", "check", ["--now", NOW, "--today", "2026-12-07"], w)
        _, cls.ticket = run("nasdaq-broker", "ticket", ["show", "--now", NOW, "--today", "2026-12-07"], w)

    def test_setup_makes_a_paper_config_once(self):
        self.assertIn("Made", self.setup)
        cfg = read_json(os.path.join(self.w, "config.json"))
        self.assertIs(cfg["paper"], True)
        _, again = run("nasdaq-data", "us_data", ["setup"], self.w)
        self.assertIn("Kept your", again)

    def test_entry_is_the_buy_stop(self):
        self.assertIn("PLACE THE BUY STOP: buy MGNI, stop order at $30.66", self.entry)
        self.assertIn("RVOL 24.84x", self.entry)
        self.assertIn("Prices are real-time (Cboe One)", self.entry)
        doc = read_json(os.path.join(self.w, "entry.json"))
        self.assertEqual(doc["symbol"], "MGNI")

    def test_exit_plan(self):
        plan = read_json(os.path.join(self.w, "plan.json"))
        self.assertEqual((plan["entry"], plan["stop"], plan["target"]), (30.66, 29.61, 33.81))
        self.assertIn("Flat by       22:50 Cairo (15:50 ET)", self.exit)
        self.assertIn("nothing here places an order", self.exit)

    def test_time_machine_is_seeded(self):
        self.assertIn("10,000 replays", self.tm)
        self.assertIn("Same seed, same numbers", self.tm)
        _, again = run("nasdaq-timemachine", "timemachine",
                       ["run", "--offline", os.path.join(DAY, "5m", "MGNI.json.gz"), "--seed", "1", "--now", NOW], self.w)
        self.assertEqual(again, self.tm)

    def test_size_is_bound_by_the_max_loss(self):
        self.assertIn("92 shares  <- binds", self.size)
        self.assertIn("Max loss at the stop, with costs: $99.53", self.size)
        orders = read_json(os.path.join(self.w, "orders.json"))
        o = orders["orders"][0] if isinstance(orders, dict) else orders[0]
        self.assertEqual((o["symbol"], str(o["qty"]), o["type"]), ("MGNI", "92", "stop"))

    def test_risk_passes_it(self):
        self.assertEqual(self.risk_code, 0, self.risk)
        self.assertIn("PASS  #1 buy MGNI 92 shares", self.risk)

    def test_the_ticket_is_paper_and_asks_for_a_yes(self):
        self.assertIn("ORDER 1 of 1, PAPER: practice only, do NOT enter it in your broker app", self.ticket)
        self.assertIn('Reply "yes" to take this one trade', self.ticket)
        self.assertIn("If it has not filled by 22:30 Cairo (15:30 ET), CANCEL it", self.ticket)
        self.assertIn("Flat by 22:50 Cairo (15:50 ET): sell whatever is still open", self.ticket)
        self.assertIn("not financial advice", self.ticket)

    def test_only_an_explicit_yes_for_this_order_is_recorded(self):
        w = workdir()
        for name in ("config.json", "orders.json"):
            with open(os.path.join(self.w, name)) as a, open(os.path.join(w, name), "w") as b:
                b.write(a.read())
        os.makedirs(os.path.join(w, "state"), exist_ok=True)
        run("nasdaq-risk", "check", ["--now", NOW, "--today", "2026-12-07"], w)
        args = ["approve", "--index", "1", "--now", NOW, "--today", "2026-12-07", "--reply"]
        for reply in ("ok", "sure", "yes to all", "yes CDNA", "yes 100", "yes but wait", "yes?"):
            code, out = run("nasdaq-broker", "ticket", args + [reply], w)
            self.assertNotEqual(code, 0, reply)
            self.assertIn("Not recorded", out, reply)
        code, out = run("nasdaq-broker", "ticket", args + ["yes"], w)
        self.assertEqual(code, 0, out)
        self.assertIn("Recorded your yes for order 1", out)
        self.assertIn("Paper trade: do NOT enter it", out)

    def test_risk_blocks(self):
        w = workdir()
        for name in ("config.json", "orders.json"):
            with open(os.path.join(self.w, name)) as a, open(os.path.join(w, name), "w") as b:
                b.write(a.read())
        with open(os.path.join(w, "earnings.json"), "w") as fh:
            json.dump({"earnings": {"MGNI": "2026-12-07"}}, fh)
        code, out = run("nasdaq-risk", "check", ["--now", NOW, "--today", "2026-12-07", "--no-write",
                                                  "--earnings", os.path.join(w, "earnings.json")], w)
        self.assertEqual(code, 1)
        self.assertIn("BLOCK #1", out)
        self.assertIn("earnings_blackout", out)
        code, out = run("nasdaq-risk", "check", ["--now", "2026-12-07 15:35", "--today", "2026-12-07",
                                                  "--no-write"], w)
        self.assertEqual(code, 1)
        self.assertIn("no new entries after 22:30 Cairo (15:30 ET) (it is 22:35 Cairo (15:35 ET))", out)
        code, out = run("nasdaq-risk", "check", ["--now", "2026-12-07 09:32", "--today", "2026-12-07",
                                                  "--no-write"], w)
        self.assertEqual(code, 1)
        self.assertIn("no new entries before 16:35 Cairo (09:35 ET)", out)

    def test_plan_alerts_warn_five_minutes_ahead(self):
        _, out = run("nasdaq-alerts", "alerts", ["add", "--from-plan", "--date", "2026-12-07"], self.w)
        self.assertEqual(out.count("Added"), 9)
        rules = read_json(os.path.join(self.w, "alerts.json"))
        rules = rules.get("rules", rules) if isinstance(rules, dict) else rules
        at = {r["id"]: r.get("at") for r in rules}
        self.assertEqual((at["mgni-cancel-warning"], at["mgni-cancel"]), ("15:25", "15:30"))
        self.assertEqual((at["mgni-flat-by-warning"], at["mgni-flat-by"]), ("15:45", "15:50"))
        label = {r["id"]: r.get("label") for r in rules}
        self.assertEqual(label["mgni-flat-by-warning"], "5-minute warning: sell by 22:50 Cairo (15:50 ET)")
        self.assertEqual(label["mgni-cancel"], "no new trades after 22:30 Cairo (15:30 ET)")

    def test_an_early_close_moves_the_plan_once(self):
        # 2026-11-27 closes at 13:00: nasdaq-exit already moved the plan's flat_by to 12:50, so the
        # alerts must ring at 12:45 and 12:50 New York (19:45, 19:50 Cairo), never 3 hours earlier again
        al = load("nasdaq-alerts", "alerts")
        plan = {"symbol": "MGNI", "date": "2026-11-27", "entry": 30.66, "stop": 29.61, "target": 33.81,
                "order_type": "buy stop", "flat_by": "12:50"}
        rules = {r["id"]: r for r in al.rules_from_plan(plan, "15:50", "15:30")}
        status = al.market_status(datetime.datetime(2026, 11, 27, 16, 0))
        rings = {k: al.ring_time(r, status).strftime("%H:%M") for k, r in rules.items() if r["type"] == "time"}
        self.assertEqual(rings, {"mgni-flat-by-warning": "12:45", "mgni-flat-by": "12:50",
                                 "mgni-cancel-warning": "12:25", "mgni-cancel": "12:30"})
        self.assertEqual(rules["mgni-flat-by-warning"]["label"], "5-minute warning: sell by 19:50 Cairo (12:50 ET)")

    def test_a_ticket_in_the_six_hour_weeks(self):
        # 2026-03-20: New York is on summer time, Cairo not yet, so 15:30 New York is 21:30 Cairo
        tk = load("nasdaq-broker", "ticket")
        order = {"symbol": "MGNI", "side": "buy", "qty": "92", "type": "stop", "stop_price": 30.66,
                 "stop_loss_stop_price": 29.61, "take_profit_limit_price": 33.81, "order_class": "bracket",
                 "plan": {"flat_by": "15:50", "date": "2026-03-20"}}
        text = " ".join(tk.entry_steps(order, {"no_entries_after": "15:30"}))
        self.assertIn("If it has not filled by 21:30 Cairo (15:30 ET), CANCEL it", text)
        self.assertIn("Flat by 21:50 Cairo (15:50 ET)", text)


class Tools(unittest.TestCase):
    def test_scanner_stocks_in_play(self):
        code, out = run("nasdaq-scanner", "scan", ["sip", "--symbols", "MGNI,CDNA,TLN,JD,AAL", "--offline", DAY,
                                                   "--now", NOW, "--no-write"], workdir())
        self.assertIn("4 qualified (left out: 1 moves too little)", out)
        lines = [l for l in out.splitlines() if "RVOL" in l and "buy stop" in l]
        self.assertEqual([l.split()[0] for l in lines], ["MGNI", "CDNA", "TLN", "JD"])
        self.assertIn("lost about 0.06R a trade after costs", out)

    def test_scanner_refuses_before_the_range_closes(self):
        code, out = run("nasdaq-scanner", "scan", ["sip", "--symbols", "MGNI", "--offline", DAY,
                                                   "--now", "2026-12-07 09:33", "--no-write"], workdir())
        self.assertNotIn("buy stop     $30.66", out)

    def test_news_flags_the_deal_and_the_index_add(self):
        w = workdir()
        code, out = run("nasdaq-news", "news", ["--tickers", "MGNI", "CDNA", "--offline", os.path.join(FIX, "news"),
                                                "--now", "2026-12-08 08:50", "--all", "--hours", "168", "--dry-run"], w)
        self.assertIn("MGNI   $30.25 +4.82%", out)
        self.assertIn("MOVING", out)
        flagged = [l for l in out.splitlines() if l.startswith("! ")]
        self.assertTrue(any("Yospace" in l for l in flagged))
        self.assertTrue(any("Magnite to buy Yospace" in l for l in flagged))
        self.assertTrue(any("CareDX" in l and "S&P SmallCap 600" in l for l in flagged))
        self.assertFalse(any("Here's Why You Should Add" in l for l in flagged))
        self.assertIn("Not financial advice", out)

    def test_news_shows_an_item_once(self):
        w = workdir()
        args = ["--tickers", "MGNI", "--offline", os.path.join(FIX, "news"), "--now", "2026-12-08 08:50",
                "--hours", "168", "--no-moves"]
        _, first = run("nasdaq-news", "news", args, w)
        _, second = run("nasdaq-news", "news", args, w)
        self.assertIn("Yospace", first)
        self.assertNotIn("Yospace", second)

    def test_analyst_reads_the_quarters(self):
        code, out = run("nasdaq-analyst", "facts", ["CDNA", "--offline", os.path.join(FIX, "analyst")], workdir())
        self.assertIn("CDNA  CareDx, Inc.", out)
        self.assertIn("2026-Q3  2026-09-30       139.4m   +39.3%", out)
        self.assertIn("adj EPS", out)
        self.assertIn("Beat the EPS estimate in 4 of the last 4 quarters.", out)
        self.assertIn("next 2027-03-03", out)
        self.assertNotRegex(out.lower(), r"\b(strong buy|undervalued|overvalued)\b")

    def test_insiders_from_form_4_and_144(self):
        code, out = run("nasdaq-insiders", "insiders",
                        ["--tickers", "MGNI", "--offline", os.path.join(FIX, "sec"), "--days", "30", "--max-docs", "8",
                         "--dry-run", "--now", "2026-12-08 08:00"], workdir())
        self.assertIn("PLANS TO SELL SEAN BUCKLEY (Officer) 28,703 sh ~$828K", out)
        self.assertIn("Buonasera David (Chief Technology Officer) 1,148 sh @ $27.80  $32K  10b5-1 plan", out)
        self.assertIn("Form 4 comes up to two business days after the trade", out)

    def test_insider_parsers(self):
        ins = load("nasdaq-insiders", "insiders")
        with open(os.path.join(FIX, "sec", "0001966857-26-000023.xml"), encoding="utf-8") as fh:
            f4 = ins.parse_form4(fh.read())
        self.assertEqual(f4["ticker"], "MGNI")
        self.assertIs(f4["plan"], True)
        t = f4["trades"][0]
        self.assertEqual((t["code"], t["kind"], t["shares"], t["price"]), ("S", "sale", 1148.0, 27.8))
        with open(os.path.join(FIX, "sec", "0001950047-26-011975.xml"), encoding="utf-8") as fh:
            f144 = ins.parse_form144(fh.read())
        self.assertEqual((f144["who"], f144["shares"], f144["around"]), ("SEAN BUCKLEY", 28703.0, "2026-12-07"))
        with open(os.path.join(FIX, "sec", "latest4.atom"), encoding="utf-8") as fh:
            latest = ins.parse_latest(fh.read())
        self.assertTrue(latest)
        self.assertTrue(all(x["form"] in ("4", "4/A") for x in latest))
        self.assertTrue(all(len(x["accession"]) == 20 for x in latest))

    def test_insider_flags(self):
        ins = load("nasdaq-insiders", "insiders")
        rows = [{"ticker": "X", "who": "A", "kind": "purchase", "value": 50000.0, "plan_10b5_1": None, "code": "P"},
                {"ticker": "X", "who": "B", "kind": "purchase", "value": 80000.0, "plan_10b5_1": None, "code": "P"},
                {"ticker": "Y", "who": "C", "kind": "sale", "value": 2500000.0, "plan_10b5_1": False, "code": "S"},
                {"ticker": "Y", "who": "D", "kind": "sale", "value": 2500000.0, "plan_10b5_1": True, "code": "S"}]
        ins.flag(rows)
        self.assertIn("cluster: 2 insiders buying", rows[0]["why"])
        self.assertTrue(rows[2]["important"])
        self.assertFalse(rows[3]["important"])          # a planned 10b5-1 sale is routine

    def test_alerts_clock(self):
        code, out = run("nasdaq-alerts", "alerts", ["clock", "--now", "2026-11-27 10:00"], workdir())
        self.assertIn("early close at 20:00 Cairo (13:00 ET)", out)
        self.assertIn("Fri 2026-11-27 17:00 Cairo (10:00 ET)", out)
        code, out = run("nasdaq-alerts", "alerts", ["clock", "--now", "2026-12-07 16:40 Cairo"], workdir())
        self.assertIn("OPEN", out)
        self.assertIn("Today's session: 16:30 Cairo (09:30 ET) to 23:00 Cairo (16:00 ET)", out)
        code, out = run("nasdaq-alerts", "alerts", ["clock", "--now", "2026-12-25 10:00"], workdir())
        self.assertIn("closed", out)


class Day(unittest.TestCase):
    def test_the_whole_day_replayed(self):
        w = workdir()
        journal = os.path.join(w, "paper_journal.json")
        code, out = run("nasdaq-data", "day", ["--offline", DAY, "--now", "2026-12-07 09:20", "--journal", journal], w)
        self.assertEqual(code, 0, out)
        self.assertIn("PAPER", out.splitlines()[0])
        self.assertIn("Session 16:30 Cairo (09:30 ET) to 23:00 Cairo (16:00 ET)", out)
        self.assertIn("16:30 Cairo  GET READY  At 16:35 Cairo (09:35 ET)", out)
        self.assertIn("good until 22:30 Cairo (15:30 ET), flat by 22:50 Cairo (15:50 ET)", out)
        self.assertIn("TLN    SKIP: the price $374.38 is within 0.3% of the buy stop $374.39", out)
        self.assertIn("TICKET  BUY STOP 92 MGNI at 30.66, stop 29.61, target 33.81", out)
        self.assertIn("Edge gate: 3 filled paper trades over 1 session", out)
        self.assertTrue(out.rstrip().endswith("Paper mode."))
        self.assertNotIn("the computer stayed awake", out)       # a replay never slept or stayed awake
        doc = read_json(journal)
        mgni = [t for t in doc["trades"] if t["symbol"] == "MGNI"][0]
        self.assertEqual((mgni["status"], mgni["R"], mgni["ticketed"]), ("loss", -1.031, True))

    def test_no_config_no_live_day(self):
        w = workdir()
        code, out = run("nasdaq-data", "day", ["--now", "2026-12-07 09:20"], w)
        self.assertEqual(code, 1)
        self.assertIn("us_data.py setup", out)


class Update(unittest.TestCase):
    def test_the_updater_writes_only_the_nasdaq_pack(self):
        up = load("nasdaq-data", "update")
        root = workdir()
        os.makedirs(os.path.join(root, "trader-us"))
        with open(os.path.join(root, "trader-us", "config.json"), "w") as fh:
            fh.write('{"budget": 1}')
        with open(os.path.join(root, "notes.txt"), "w") as fh:
            fh.write("mine")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("nasdaq-trader-main/nasdaq-data/new.py", "x = 1\n")
            z.writestr("nasdaq-trader-main/README.md", "readme\n")
            z.writestr("nasdaq-trader-main/trader-us/config.json", "{}")
            z.writestr("nasdaq-trader-main/notes.txt", "theirs\n")
            z.writestr("nasdaq-trader-main/README.md.sh", "no\n")
            z.writestr("nasdaq-trader-main/other-tool/x.py", "no\n")
            z.writestr("nasdaq-trader-main/nasdaq-data/../../evil.py", "no\n")
            z.writestr("nasdaq-trader-main/tests/../../evil2.py", "no\n")
        changed, added = up.install(buf.getvalue(), root)
        self.assertEqual((changed, sorted(added)), ([], ["README.md", "nasdaq-data/new.py"]))
        for gone in ("other-tool", "README.md.sh", "evil.py", "evil2.py"):
            self.assertFalse(os.path.exists(os.path.join(root, gone)), gone)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(root), "evil.py")))
        with open(os.path.join(root, "notes.txt")) as fh:
            self.assertEqual(fh.read(), "mine")
        with open(os.path.join(root, "trader-us", "config.json")) as fh:
            self.assertEqual(fh.read(), '{"budget": 1}')


if __name__ == "__main__":
    unittest.main()
