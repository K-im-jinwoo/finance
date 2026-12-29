from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from stock_assistant.backtest import SWING_POLICY
from stock_assistant.market_briefing import (
    build_market_briefing, normalize_phase, publish_market_briefing,
)
from stock_assistant.models import OHLCV
from stock_assistant.repository import StockRepository
from stock_assistant.research_data import ResearchData


PHASES = (("pre-market", "PRE_MARKET"), ("intraday", "INTRADAY"), ("close", "CLOSE"))
AS_OF = datetime(2025, 1, 3, 8, 40, tzinfo=timezone(timedelta(hours=9)))
REPORTS = (("unified_report", "ALL", "UNIFIED_RESEARCH_V1"),
           ("swing_report", "2025-01-02", SWING_POLICY))


class PhaseTests(unittest.TestCase):
    def test_aliases(self):
        for alias, phase in PHASES:
            for value in (alias, phase):
                with self.subTest(value=value):
                    self.assertEqual(normalize_phase(value), phase)

    def test_invalid_phase(self):
        for value in ("", " ", "after-hours", "CLOSING", "pre_market"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_phase(value)


class MarketBriefingTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.stock = root / "stock.sqlite3"
        self.research = root / "research.sqlite3"
        self.repo = StockRepository(self.stock)
        self.data = ResearchData(self.research, source_database=self.stock)
        self.paths = dict(stock_db=self.stock, research_db=self.research)

    def save_bar(self, days_ago, price, observed_at):
        value = Decimal(price)
        self.repo.save_bars([OHLCV(
            "005930", AS_OF.date() - timedelta(days=days_ago),
            value, value, value, value, 100, "fixture", observed_at,
        )])

    def insert_raw_bar(self, day, observed, raw):
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.execute("INSERT INTO ohlcv(symbol, trade_date, observed_at, payload_json) "
                       "VALUES ('005930', ?, ?, ?)", (day, observed.isoformat(), raw))

    def assert_valid_sessions(self):
        self.save_bar(4, 10000, AS_OF - timedelta(days=3))
        self.save_bar(1, 12000, AS_OF - timedelta(hours=15))
        payload = build_market_briefing("pre-market", as_of=AS_OF, **self.paths)
        daily = payload["sources"]["ohlcv"]
        self.assertEqual(daily["trade_date"], "2025-01-02")
        self.assertEqual(daily["previous_date"], "2024-12-30")
        self.assertEqual(daily["up"], 1)
        self.assertIn("2025-01-02", payload["summary"])
        self.assertIn("2024-12-30", payload["summary"])
        return payload

    def test_naive_latest_observation_does_not_displace_valid_sessions(self):
        observed = (AS_OF - timedelta(minutes=1)).astimezone(timezone.utc).replace(tzinfo=None)
        self.insert_raw_bar("2025-01-03", observed, json.dumps({"close": "9000", "volume": 10}))
        self.assert_valid_sessions()

    def test_future_payload_observation_does_not_displace_valid_sessions(self):
        raw = json.dumps({"close": "9000", "volume": 10,
                          "observed_at": (AS_OF + timedelta(seconds=1)).isoformat()})
        self.insert_raw_bar("2025-01-03", AS_OF - timedelta(minutes=1), raw)
        self.assert_valid_sessions()

    def test_corrupt_bar_does_not_erase_valid_version(self):
        self.insert_raw_bar("2025-01-02", AS_OF - timedelta(hours=1), '{"close":')
        self.assert_valid_sessions()

    def test_invalid_trade_dates_are_excluded(self):
        # The second invalid date passes a plain string comparison with the cutoff.
        for day in ("not-a-date", "2025-01-02-invalid"):
            self.insert_raw_bar(day, AS_OF - timedelta(minutes=1),
                                json.dumps({"close": "9000", "volume": 10}))
        payload = self.assert_valid_sessions()
        self.assertNotIn("not-a-date", payload["summary"])
        self.assertNotIn("2025-01-02-invalid", payload["summary"])

    def save_report(self, kind, symbol, contract, observed, count):
        return self.data.put(kind, symbol, {
            "contract": contract, "as_of": (AS_OF - timedelta(hours=2)).isoformat(),
            "mode": "SYNTHETIC", "candidates": [{}] * count,
        }, observed_at=observed)

    def test_corrupt_old_reports_do_not_hide_valid_reports(self):
        expected = {}
        for kind, symbol, contract in REPORTS:
            bad_id = self.save_report(kind, symbol, contract, AS_OF - timedelta(hours=2), 1)
            with closing(sqlite3.connect(self.research)) as db, db:
                db.execute("UPDATE research_inputs SET payload_json='{' WHERE input_id=?", (bad_id,))
            expected[kind] = self.save_report(kind, symbol, contract, AS_OF - timedelta(hours=1), 2)
        payload = build_market_briefing("close", as_of=AS_OF, **self.paths)
        for kind, identifier in expected.items():
            with self.subTest(kind=kind):
                self.assertEqual(payload["sources"][kind]["input_id"], identifier)
                self.assertEqual(payload["sources"][kind]["candidates"], 2)

    def test_latest_report_by_microsecond_even_when_inserted_first(self):
        earlier = (AS_OF - timedelta(minutes=1)).replace(microsecond=100)
        later = earlier + timedelta(microseconds=200)
        expected = {}
        for kind, symbol, contract in REPORTS:
            expected[kind] = self.save_report(kind, symbol, contract, later, 2)
            self.save_report(kind, symbol, contract, earlier, 1)
        payload = build_market_briefing("close", as_of=AS_OF, **self.paths)
        for kind, identifier in expected.items():
            with self.subTest(kind=kind):
                self.assertEqual(payload["sources"][kind]["input_id"], identifier)
                self.assertEqual(payload["sources"][kind]["candidates"], 2)

    def test_build_all_phases_is_deterministic_and_read_only(self):
        self.save_bar(4, 10000, AS_OF - timedelta(days=3))
        self.save_bar(1, 12000, AS_OF - timedelta(hours=15))
        before = self.stock.read_bytes(), self.research.read_bytes()
        for alias, phase in PHASES:
            with self.subTest(phase=phase):
                payload = build_market_briefing(alias, as_of=AS_OF, **self.paths)
                self.assertEqual(payload["contract"], "MARKET_BRIEFING_V1")
                self.assertEqual(payload["phase"], phase)
                stamp = datetime.fromisoformat(payload["as_of"])
                self.assertEqual(stamp, AS_OF)
                self.assertEqual(stamp.utcoffset(), timedelta(0))
                self.assertIsInstance(payload["sources"], dict)
                summary = payload["summary"]
                self.assertIsInstance(summary, str)
                self.assertTrue(summary.strip())
                self.assertLessEqual(len(summary), 4000)
                self.assertRegex(summary, "[가-힣]")
                self.assertEqual(payload, build_market_briefing(phase, as_of=AS_OF, **self.paths))
        self.assertEqual(before, (self.stock.read_bytes(), self.research.read_bytes()))

    def test_naive_as_of_rejected(self):
        with self.assertRaises(ValueError):
            build_market_briefing("close", as_of=AS_OF.replace(tzinfo=None), **self.paths)

    def test_empty_and_single_day_have_no_invented_market_changes(self):
        for days in (0, 1):
            if days:
                self.save_bar(1, 12000, AS_OF - timedelta(hours=15))
            with self.subTest(days=days):
                summary = build_market_briefing("pre-market", as_of=AS_OF, **self.paths)["summary"]
                self.assertRegex(summary, r"없|부족|확인 불가")
                self.assertNotRegex(summary, r"\d[\d,.]*\s*%")
                if not days:
                    self.assertNotRegex(summary, r"\d[\d,.]*\s*(?:조|억|만)?원")

    def test_future_observation_does_not_change_summary(self):
        self.save_bar(4, 10000, AS_OF - timedelta(days=3))
        before = build_market_briefing("intraday", as_of=AS_OF, **self.paths)
        self.save_bar(1, 15000, AS_OF + timedelta(minutes=1))
        after = build_market_briefing("intraday", as_of=AS_OF, **self.paths)
        self.assertEqual(before["summary"], after["summary"])

    def test_early_observation_rejected_without_write(self):
        before = self.research.read_bytes()
        with self.assertRaises(ValueError):
            publish_market_briefing("close", as_of=AS_OF,
                                    observed_at=AS_OF - timedelta(seconds=1), **self.paths)
        self.assertEqual(before, self.research.read_bytes())

    def test_publish_is_idempotent_and_preserves_stock(self):
        before = self.stock.read_bytes()
        payload = build_market_briefing("close", as_of=AS_OF, **self.paths)
        observed = AS_OF + timedelta(minutes=1)
        args = dict(as_of=AS_OF, observed_at=observed, **self.paths)
        result = publish_market_briefing("close", **args)
        again = publish_market_briefing("close", **args)
        self.assertIsInstance(result["input_id"], str)
        self.assertTrue(result["input_id"])
        self.assertEqual(result["input_id"], again["input_id"])
        self.assertEqual(datetime.fromisoformat(result["observed_at"]), observed)
        for field in ("phase", "as_of", "summary", "sources"):
            self.assertEqual(result[field], payload[field])
        records = self.data.records("market_briefing", "ALL", as_of=observed)
        self.assertEqual(records, [{
            "input_id": result["input_id"], "observed_at": observed.astimezone(timezone.utc).isoformat(),
            "payload": payload,
        }])
        self.assertEqual(before, self.stock.read_bytes())
