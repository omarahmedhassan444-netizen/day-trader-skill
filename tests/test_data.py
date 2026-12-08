"""us_data.py: New York and Cairo time, the US calendar, tickers, and the SEC and TradingView parsers on real files."""

import datetime
import json
import os
import unittest

from _load import FIX, load

E = load("nasdaq-data", "us_data")
D = datetime.date
DT = datetime.datetime


def read(*parts):
    with open(os.path.join(FIX, *parts), encoding="utf-8") as fh:
        return fh.read()


class Clock(unittest.TestCase):
    def test_new_york_time_follows_daylight_saving(self):
        self.assertEqual(E.to_et(DT(2026, 12, 7, 14, 30)), DT(2026, 12, 7, 9, 30))    # EST, UTC-5
        self.assertEqual(E.to_et(DT(2026, 7, 7, 13, 30)), DT(2026, 7, 7, 9, 30))      # EDT, UTC-4
        self.assertEqual(E.et_to_utc(DT(2026, 12, 7, 9, 30)), DT(2026, 12, 7, 14, 30))
        # 2026: DST from March 8 to November 1
        self.assertEqual(E.to_et(DT(2026, 3, 8, 6, 59)).hour, 1)
        self.assertEqual(E.to_et(DT(2026, 3, 8, 7, 0)).hour, 3)
        self.assertEqual(E.to_et(DT(2026, 11, 1, 6, 0)).hour, 1)

    def test_phases(self):
        self.assertEqual(E.phase(DT(2026, 12, 7, 9, 0)), "pre-market")
        self.assertEqual(E.phase(DT(2026, 12, 7, 10, 0)), "open")
        self.assertEqual(E.phase(DT(2026, 12, 7, 17, 0)), "after-hours")
        self.assertEqual(E.phase(DT(2026, 12, 25, 10, 0)), "closed")

    def test_session_slots(self):
        self.assertEqual(E.session_slot(DT(2026, 12, 7, 9, 30)), 0)
        self.assertEqual(E.session_slot(DT(2026, 12, 7, 9, 36)), 1)


class Cairo(unittest.TestCase):
    """Every time the user reads is Cairo time, New York in brackets."""

    def test_cairo_follows_egypts_summer_time(self):
        # since 2023: UTC+3 from 00:00 on the last Friday of April to 24:00 on the last Thursday of October
        self.assertEqual(E.cairo_offset(DT(2026, 4, 23, 21, 59)), 2)
        self.assertEqual(E.cairo_offset(DT(2026, 4, 23, 22, 0)), 3)        # Fri Apr 24 00:00 local
        self.assertEqual(E.cairo_offset(DT(2026, 10, 29, 20, 59)), 3)
        self.assertEqual(E.cairo_offset(DT(2026, 10, 29, 21, 0)), 2)       # Thu Oct 29 24:00 local
        self.assertEqual(E.cairo_offset(DT(2022, 7, 1, 12, 0)), 2)         # no summer time 2015 to 2022
        self.assertEqual(E.cairo_to_utc(DT(2026, 12, 7, 16, 36)), DT(2026, 12, 7, 14, 36))
        self.assertEqual(E.cairo_to_utc(DT(2026, 7, 7, 16, 30)), DT(2026, 7, 7, 13, 30))

    def test_the_rules_match_the_time_zone_database(self):
        try:
            from zoneinfo import ZoneInfo
            cairo, ny = ZoneInfo("Africa/Cairo"), ZoneInfo("America/New_York")
        except Exception:      # Python 3.8, or no tz database here: the fixed dates above still run
            self.skipTest("no zoneinfo time zone database")
        utc = datetime.timezone.utc
        t = DT(2023, 1, 1)
        while t < DT(2031, 1, 1):
            u = t.replace(tzinfo=utc)
            self.assertEqual(u.astimezone(cairo).utcoffset(), datetime.timedelta(hours=E.cairo_offset(t)), t)
            self.assertEqual(u.astimezone(ny).utcoffset(), datetime.timedelta(hours=E.et_offset(t)), t)
            t += datetime.timedelta(hours=1)

    def test_the_open_in_cairo(self):
        open_utc = lambda d: E.et_to_utc(DT.combine(d, E.REG_OPEN))
        self.assertEqual(E.cairo_et(open_utc(D(2026, 12, 8))), "16:30 Cairo (09:30 ET)")
        self.assertEqual(E.cairo_et(open_utc(D(2026, 7, 7))), "16:30 Cairo (09:30 ET)")
        self.assertEqual(E.cairo_et(open_utc(D(2026, 3, 20))), "15:30 Cairo (09:30 ET)")   # NY moved, Cairo not yet
        self.assertEqual(E.cairo_et(open_utc(D(2026, 10, 30))), "15:30 Cairo (09:30 ET)")  # Cairo back, NY not yet
        self.assertEqual(E.session_cairo(D(2026, 12, 8)), ("16:30", "23:00"))
        self.assertEqual(E.session_cairo(D(2026, 11, 27)), ("16:30", "20:00"))             # early close
        self.assertEqual(E.six_hour_weeks(2026), [(D(2026, 3, 9), D(2026, 4, 23)), (D(2026, 10, 30), D(2026, 10, 30))])
        self.assertEqual(E.six_hour_weeks(2027), [(D(2027, 3, 15), D(2027, 4, 29)), (D(2027, 10, 29), D(2027, 11, 5))])

    def test_rule_times_read_in_cairo(self):
        d = D(2026, 12, 7)
        self.assertEqual(E.et_clock("15:30", d), "22:30 Cairo (15:30 ET)")
        self.assertEqual(E.et_clock(datetime.time(15, 50), d), "22:50 Cairo (15:50 ET)")
        self.assertEqual(E.et_clock("20:00", d), "03:00 Cairo next day (20:00 ET)")
        self.assertEqual(E.et_clock("2026-12-08 09:30", date=True), "Tue 2026-12-08 16:30 Cairo (09:30 ET)")
        self.assertEqual(E.et_clock("15:30", D(2026, 3, 20)), "21:30 Cairo (15:30 ET)")
        self.assertEqual(E.cairo_hm("09:35", d), "16:35")
        self.assertEqual(E.your_clock(DT(2026, 12, 7, 14, 35)), "16:35")
        self.assertEqual(E.et_and_yours(DT(2026, 12, 7, 14, 35)), "16:35 Cairo (09:35 ET)")

    def test_typed_times(self):
        ny = DT(2026, 12, 7, 14, 36)
        self.assertEqual(E.parse_clock("2026-12-07 09:36"), ny)               # New York by default
        self.assertEqual(E.parse_clock("2026-12-07 09:36 ET"), ny)
        self.assertEqual(E.parse_clock("2026-12-07 16:36 Cairo"), ny)
        self.assertEqual(E.parse_clock("2026-12-07T16:36 cairo"), ny)
        self.assertEqual(E.parse_clock("2026-12-07T14:36:00Z"), ny)
        self.assertEqual(E.parse_clock("2026-12-07 16:36+02:00"), ny)
        self.assertEqual(E.parse_clock("16:36 Cairo", now_utc=DT(2026, 12, 7, 10, 0)), ny)
        self.assertEqual(E.parse_clock("09:36", now_utc=DT(2026, 12, 7, 10, 0)), ny)
        with self.assertRaises(ValueError):
            E.parse_clock("tomorrow")
        self.assertEqual(E.parse_hhmm_et("22:30 Cairo", D(2026, 12, 7)), datetime.time(15, 30))
        self.assertEqual(E.parse_hhmm_et("21:30 cairo", D(2026, 3, 20)), datetime.time(15, 30))
        self.assertEqual(E.parse_hhmm_et("15:30"), datetime.time(15, 30))
        with self.assertRaises(ValueError):
            E.parse_hhmm_et("25:00 Cairo")

    def test_status_says_both_clocks(self):
        lines = E.status_lines(DT(2026, 12, 8, 14, 40), delay=0)
        self.assertIn("Tue 2026-12-08 16:40 Cairo (09:40 ET)", lines[0])
        self.assertIn("Cairo is 7 hours ahead", lines[0])
        self.assertIn("OPEN until 23:00 Cairo (16:00 ET)", lines[1])
        lines = E.status_lines(DT(2026, 12, 12, 12, 0))         # a Saturday
        self.assertIn("Next open Mon 2026-12-14 16:30 Cairo (09:30 ET)", lines[1])


class Calendar(unittest.TestCase):
    def test_holidays_by_rule(self):
        self.assertEqual(E.rule_holidays(2026), ["2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03",
                                                 "2026-05-25", "2026-06-19", "2026-07-03", "2026-09-07",
                                                 "2026-11-26", "2026-12-25"])
        self.assertNotIn("2022-12-31", E.rule_holidays(2022))   # New Year's on a Saturday: no holiday

    def test_early_closes(self):
        self.assertEqual(E.rule_early_closes(2026), ["2026-11-27", "2026-12-24"])
        self.assertEqual(E.rule_early_closes(2027), ["2027-11-26"])
        self.assertEqual(E.session(D(2026, 11, 27)), (datetime.time(9, 30), datetime.time(13, 0)))
        self.assertEqual(E.session(D(2026, 12, 24))[1], datetime.time(13, 0))
        self.assertIsNone(E.session(D(2026, 12, 25)))
        self.assertIsNone(E.session(D(2026, 12, 26)))               # a Saturday
        # NYSE announced no early close on 2027-12-23 (TradingView lists one)
        self.assertEqual(E.session(D(2027, 12, 23))[1], datetime.time(16, 0))
        self.assertIn("2027-12-23", E.NOT_EARLY)

    def test_the_shipped_calendar_agrees_with_the_rules(self):
        cal = json.loads(read("..", "..", "nasdaq-data", "calendar.json"))
        for year in range(2019, int(cal["known_through"]) + 1):
            early = sorted(d for d in cal["early_closes"] if d.startswith(str(year)))
            self.assertEqual(early, E.rule_early_closes(year), year)
            hol = set(d for d in cal["holidays"] if d.startswith(str(year)))
            self.assertTrue(set(E.rule_holidays(year)) <= hol, year)

    def test_trading_days(self):
        self.assertEqual(E.next_open(D(2026, 12, 24)), "2026-12-28 09:30")
        self.assertEqual(E.add_trading_days(D(2026, 12, 24), 1), D(2026, 12, 28))
        self.assertEqual(E.prev_trading_day(D(2026, 12, 28)), D(2026, 12, 24))


class Tickers(unittest.TestCase):
    def test_norm_symbol(self):
        self.assertEqual(E.norm_symbol("aapl"), "AAPL")
        self.assertEqual(E.norm_symbol("NASDAQ:MGNI"), "MGNI")
        self.assertEqual(E.norm_symbol("brk-b"), "BRK.B")
        self.assertEqual(E.norm_symbol("BRK/B"), "BRK.B")
        with self.assertRaises(E.USDataError):
            E.norm_symbol("NSE:SAIL")             # a foreign listing is refused
        with self.assertRaises(E.USDataError):
            E.norm_symbol("1234")

    def test_tradingview_is_asked_for_a_us_listing(self):
        # a bare SAIL is India's NSE:SAIL on TradingView; the US one is asked for by name
        self.assertEqual(E.tv_name("SAIL"), "NASDAQ:SAIL")
        E._learn(["NYSE:IBM"])
        self.assertEqual(E.tv_name("IBM"), "NYSE:IBM")
        self.assertTrue(E.is_us({"country_code": "US"}))
        self.assertFalse(E.is_us({"country_code": "IN", "listed_exchange": "NSE"}))
        self.assertTrue(E.is_us({"listed_exchange": "NASDAQ", "currency_code": "USD"}))
        self.assertFalse(E.is_us({"listed_exchange": "NSE", "currency_code": "INR"}))


class Sec(unittest.TestCase):
    def test_ticker_list(self):
        m = E.parse_sec_tickers(read("sec", "sec_tickers.json"))
        self.assertEqual(m["MGNI"]["cik"], 1595974)
        self.assertIn("BRK.B", m)
        exch = E.parse_sec_tickers(json.dumps({"fields": ["cik", "name", "ticker", "exchange"],
                                               "data": [[320193, "Apple Inc.", "AAPL", "Nasdaq"],
                                                        [1067983, "BERKSHIRE HATHAWAY INC", "BRK-B", "NYSE"]]}))
        self.assertEqual(exch["AAPL"], {"cik": 320193, "name": "Apple Inc.", "exchange": "Nasdaq"})
        self.assertEqual(exch["BRK.B"]["exchange"], "NYSE")

    def test_filings_newest_first_with_utc_times(self):
        fl = E.parse_filings(read("sec", "sec-MGNI.json"))
        self.assertEqual(len(fl), 40)
        self.assertEqual(fl[0]["accession"], "0001950047-26-011975")
        self.assertEqual(fl[0]["accepted"], "2026-12-07T21:29:49Z")
        self.assertEqual([f["accepted"] for f in fl], sorted((f["accepted"] for f in fl), reverse=True))
        eight_k = [f for f in fl if f["form"] == "8-K"][0]
        self.assertEqual(eight_k["items"], ["2.02", "9.01"])
        self.assertEqual(E.filing_label(eight_k), "8-K results")
        self.assertTrue(E.filing_important(eight_k))
        stake = [f for f in fl if f["form"].startswith("SCHEDULE 13G")][0]
        self.assertIn("passive 5%+ holder", E.filing_label(stake))
        self.assertFalse(E.filing_important(stake))

    def test_raw_xml_url(self):
        url = "https://www.sec.gov/Archives/edgar/data/1595974/000195004726011975/xsl144X01/primary_doc.xml"
        self.assertEqual(E.sec_raw_url(url),
                         "https://www.sec.gov/Archives/edgar/data/1595974/000195004726011975/primary_doc.xml")
        self.assertEqual(E.sec_filings_url(1595974), "https://data.sec.gov/submissions/CIK0001595974.json")

    def test_the_sec_never_gets_the_users_email_unless_set(self):
        self.assertEqual(E.sec_user_agent({}), "nasdaq-trader-skill personal-research admin@example.com")
        self.assertEqual(E.sec_user_agent({"sec_user_agent": "Jo Trader jo@example.com"}), "Jo Trader jo@example.com")


class TradingView(unittest.TestCase):
    def test_headlines(self):
        items = E.parse_news(read("news", "tv-MGNI.json"))
        self.assertEqual(len(items), 12)
        self.assertEqual(items[0]["provider"], "reuters")
        self.assertIn("Yospace", items[0]["title"])
        self.assertEqual(items[0]["symbols"], ["NASDAQ:MGNI"])
        self.assertTrue(items[0]["url"].startswith("https://www.tradingview.com/news/"))

    def test_saved_chart(self):
        doc = json.loads(E.read_text(os.path.join(FIX, "day", "5m", "MGNI.json.gz")))
        bars, meta = E.bars_of_chart(doc)
        self.assertEqual(meta["symbol"], "MGNI")
        self.assertEqual(meta["delaySeconds"], 0)          # real-time
        first = [b for b in bars if E.et_of_ts(b["t"]) == DT(2026, 12, 7, 9, 30)][0]
        self.assertEqual((first["h"], first["l"]), (30.65, 29.62))

    def test_delay_words(self):
        self.assertEqual(E.delay_phrase(0), "")
        self.assertEqual(E.delay_phrase(900), " (15 min late)")
        self.assertIn("real-time (Cboe One)", E.late_sentence(0))
        self.assertTrue(E.late_sentence(900).startswith("Prices are 15 min late."))
        self.assertEqual((E.delay_note(0), E.delay_note(900), E.delay_note(None)),
                         ("real-time", "DELAYED 15 min", "delay unknown"))


if __name__ == "__main__":
    unittest.main()
