from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from research_dashboard.briefing_bridge import market_briefings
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
            items = market_briefings(root)["briefings"]
            self.assertEqual({k: v["summary"] for k, v in items.items()},
                             {"PRE_MARKET": "0", "INTRADAY": "4", "CLOSE": "7"})
            self.assertNotIn("private", items["CLOSE"])
