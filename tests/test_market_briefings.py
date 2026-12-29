from contextlib import closing
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from research_dashboard.server import Handler
from research_dashboard.briefing_bridge import market_briefings
from research_dashboard.phase_b_db import research_database_path, stock_database_path
from stock_assistant.market_briefing import publish_market_briefing
from stock_assistant.repository import StockRepository
from stock_assistant.research_data import ResearchData


class BriefingTests(unittest.TestCase):
    @patch.dict("os.environ", {"STOCK_UNIFIED_RESEARCH_DATABASE": "fixture.sqlite"})
    def test_saved_phases_only(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(market_briefings(root)["reason"], "DATABASE_MISSING")
            source = root / "empty"
            source.touch()
            db = ResearchData(root / "fixture.sqlite", source_database=source)
            self.assertEqual(market_briefings(root)["briefings"], {})
            for phase, hour in [("PRE_MARKET", 0), ("INTRADAY", 4), ("CLOSE", 7),
                                ("OTHER", 6), ("INTRADAY", 2), ("CLOSE", 10)]:
                db.put("market_briefing", "ALL", {
                    "phase": phase, "contract": "MARKET_BRIEFING_V1", "summary": str(hour),
                    "as_of": datetime(2025, 1, 2, hour, tzinfo=timezone.utc).isoformat(), "private": "ignored",
                }, observed_at=datetime(2025, 1, 2, 8, tzinfo=timezone.utc))
            response = market_briefings(root)
            self.assertEqual([r["summary"] for r in response["history"]], ["7", "4", "2", "0"])
            self.assertNotIn("private", response["history"][0])
            items = response["briefings"]
            self.assertEqual({k: v["summary"] for k, v in items.items()},
                             {"PRE_MARKET": "0", "INTRADAY": "4", "CLOSE": "7"})
            self.assertNotIn("private", items["CLOSE"])


class BriefingBatchTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.dict(os.environ, {
            "STOCK_DATABASE_PATH": "fixture-stock.sqlite3",
            "STOCK_UNIFIED_RESEARCH_DATABASE": "fixture-research.sqlite3",
            "DAYTRADE_STATE_ROOT": "fixture-daytrade",
        }))
        self.stock = stock_database_path(self.root)
        self.research = research_database_path(self.root)
        StockRepository(self.stock)
        ResearchData(self.research, source_database=self.stock)

    def test_publish_round_trip(self):
        expected = {}
        for alias, phase, hour in (("pre-market", "PRE_MARKET", 0),
                                   ("intraday", "INTRADAY", 3), ("close", "CLOSE", 7)):
            stamp = datetime(2025, 1, 2, hour, tzinfo=timezone.utc)
            result = publish_market_briefing(
                alias, stock_db=self.stock, research_db=self.research, as_of=stamp, ai_mode="off",
            )
            self.assertEqual(datetime.fromisoformat(result["observed_at"]), stamp)
            expected[phase] = {"summary": result["summary"].strip(), "as_of": stamp.isoformat(),
                               "observed_at": stamp.isoformat()}
            for key in ("headline", "issues", "checkpoints", "movers", "generator"):
                expected[phase][key] = result[key]
        before = self.research.read_bytes()
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected AI")):
            response = market_briefings(self.root)
        self.assertEqual(before, self.research.read_bytes())
        self.assertTrue(response["present"])
        self.assertEqual(response["briefings"], expected)
        self.assertEqual([r["phase"] for r in response["history"]], ["CLOSE", "INTRADAY", "PRE_MARKET"])
        self.assertIn("/market", Handler.routes)

    def test_history_limit_does_not_hide_older_phase(self):
        db = ResearchData(self.research, source_database=self.stock)
        start = datetime(2025, 1, 1, tzinfo=timezone.utc)
        for n in range(33):
            stamp = start + timedelta(days=n)
            latest = db.put("market_briefing", "ALL", {
                "contract": "MARKET_BRIEFING_V1", "phase": "CLOSE" if n else "PRE_MARKET",
                "as_of": stamp.isoformat(), "summary": str(n), "sources": {"private": True},
            }, observed_at=stamp)
        response = market_briefings(self.root)
        self.assertEqual(response["briefings"]["PRE_MARKET"]["summary"], "0")
        self.assertEqual([r["summary"] for r in response["history"]], [str(i) for i in range(32, 2, -1)])
        self.assertEqual(response["history"][0]["id"], latest)
        self.assertNotIn("sources", response["history"][0])

    def run_cli(self, *extra):
        script = Path(__file__).resolve().parents[1] / "scripts" / "run_market_briefing.py"
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(script), "--root", str(self.root),
             "--phase", "pre-market", "--ai-mode", "off", "--as-of", "2025-01-02T08:40:00+09:00", *extra],
            cwd=self.root, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            capture_output=True, encoding="utf-8", timeout=30,
        )

    def test_cli_dry_run_then_publish(self):
        stock_before = self.stock.read_bytes()
        research_before = self.research.read_bytes()
        preview = self.run_cli("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        payload = json.loads(preview.stdout)
        self.assertEqual(payload["phase"], "PRE_MARKET")
        self.assertTrue(payload["summary"].strip())
        self.assertEqual(self.research.read_bytes(), research_before)
        self.assertEqual(market_briefings(self.root)["briefings"], {})

        saved = self.run_cli()
        self.assertEqual(saved.returncode, 0, saved.stderr)
        items = market_briefings(self.root)["briefings"]
        self.assertEqual(set(items), {"PRE_MARKET"})
        self.assertEqual(items["PRE_MARKET"]["summary"], payload["summary"].strip())
        self.assertEqual(items["PRE_MARKET"]["as_of"], "2025-01-01T23:40:00+00:00")
        self.assertEqual(self.stock.read_bytes(), stock_before)

    def test_cli_extreme_turnover_is_handled_without_traceback(self):
        observed = "2024-12-30T07:00:00+00:00"
        raw = json.dumps({"close": "1e999999", "volume": 10, "observed_at": observed})
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.execute("INSERT INTO ohlcv(symbol, trade_date, observed_at, payload_json) "
                       "VALUES ('005930', '2024-12-30', ?, ?)", (observed, raw))
        result = self.run_cli("--dry-run")
        self.assertNotIn("Traceback", result.stderr + result.stdout)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        if result.returncode == 1:
            self.assertTrue(result.stderr.strip())
        else:
            payload = json.loads(result.stdout)
            self.assertTrue(payload["summary"].strip())
            self.assertLessEqual(len(payload["summary"]), 4000)
            self.assertNotRegex(payload["summary"], r"(?i)infinity|nan|1e\+?999999")
        self.assertEqual(market_briefings(self.root)["briefings"], {})

    def test_cli_missing_database(self):
        for variable in ("STOCK_DATABASE_PATH", "STOCK_UNIFIED_RESEARCH_DATABASE"):
            with self.subTest(variable=variable), patch.dict(os.environ, {variable: "missing.db"}):
                result = self.run_cli()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertTrue(result.stderr.strip())
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse((self.root / "missing.db").exists())

    def test_surrogate_text_does_not_break_utf8_response(self):
        db = ResearchData(self.research, source_database=self.stock)
        stamp = datetime(2025, 1, 2, tzinfo=timezone.utc)
        base = {"contract": "MARKET_BRIEFING_V1", "phase": "CLOSE", "as_of": stamp.isoformat()}
        bad = "\ud800"
        for summary in ("안전한 본문", bad):
            identifier = db.put("market_briefing", "ALL", {**base, "summary": str(len(summary))}, observed_at=stamp)
            record = {**base, "summary": summary, "headline": bad, "checkpoints": [bad, "정상"],
                      "issues": [{"title": "제목", "detail": bad}],
                      "movers": {"session": bad, "gainers": [{"symbol": "005930", "name": bad}]}}
            with closing(sqlite3.connect(self.research)) as conn, conn:
                conn.execute("UPDATE research_inputs SET payload_json=? WHERE input_id=?",
                             (json.dumps(record), identifier))
        result = market_briefings(self.root)
        json.dumps(result, ensure_ascii=False).encode("utf-8")
        self.assertEqual(len(result["history"]), 1)
        item = result["briefings"]["CLOSE"]
        self.assertEqual(item["summary"], "안전한 본문")
        self.assertNotIn("headline", item)
        self.assertEqual(item["checkpoints"], ["정상"])
        self.assertEqual(item["issues"], [])
        self.assertEqual(item["movers"]["gainers"], [])

    def test_latest_and_history_share_microsecond_and_rowid_order(self):
        db = ResearchData(self.research, source_database=self.stock)
        stamp = datetime(2025, 1, 2, tzinfo=timezone.utc)
        for summary, micros in (("first", 201), ("second", 201), ("older", 200)):
            db.put("market_briefing", "ALL", {"contract": "MARKET_BRIEFING_V1", "phase": "CLOSE",
                   "as_of": stamp.isoformat(), "summary": summary}, observed_at=stamp.replace(microsecond=micros))
        result = market_briefings(self.root)
        self.assertEqual([row["summary"] for row in result["history"]], ["second", "first", "older"])
        self.assertEqual(result["briefings"]["CLOSE"]["summary"], result["history"][0]["summary"])
