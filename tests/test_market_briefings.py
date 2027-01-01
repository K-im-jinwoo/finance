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
from research_dashboard.briefing_bridge import _details, market_briefings
from research_dashboard.phase_b_db import research_database_path, stock_database_path
from stock_assistant.briefing_themes import summarize_themes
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

    def test_optional_market_metadata_is_validated_without_changing_legacy_sections(self):
        day, at = "2025-01-03", "2025-01-03T12:00:00+09:00"
        tile = dict(theme="철강", leader_symbol="005930", leader_name="예시기업", weight=1, count=1, avg_change_pct=4)
        record = dict(phase="INTRADAY", as_of=at, movers={"session": day},
                      distribution=dict(present=True, session=day, up=1, flat=0, down=1, equal_weight_avg_pct=1,
                                        buckets=[dict(label=str(i), count=int(i in (0, 6))) for i in range(7)]),
                      market_overview=dict(present=True, session=day, as_of=at, kospi=dict(value=2500, change_pct=1)),
                      theme_summary=dict(present=True, session=day, classified_count=1, total_count=2, theme_map=[tile]))
        legacy = _details(record)
        self.assertEqual(legacy["distribution"], record["distribution"])
        self.assertEqual(legacy["theme_summary"]["theme_map"], [tile])
        self.assertNotIn("delayed", legacy["theme_summary"])
        self.assertNotIn("turnover_basis", legacy["movers"])
        self.assertNotIn("stock_count", legacy["market_overview"]["kospi"])
        for source in ("KRX_DELAYED", "KRX_EOD", "OHLCV", "INTRADAY_SAMPLE"):
            delayed = source == "KRX_DELAYED"
            basis = "ACTUAL" if source.startswith("KRX_") else "ESTIMATED"
            metadata = dict(kospi_count=1, kosdaq_count=1, universe_count=4, coverage_pct=50, source=source, delayed=delayed)
            record["distribution"].update(metadata)
            record["theme_summary"]["delayed"] = delayed
            record["market_overview"]["kospi"]["stock_count"] = 1
            record["movers"]["turnover_basis"] = basis
            item = _details(record)
            self.assertEqual(item["distribution"], {**legacy["distribution"], **metadata})
            self.assertIs(item["theme_summary"]["delayed"], delayed)
            self.assertEqual(item["market_overview"]["kospi"]["stock_count"], 1)
            self.assertEqual(item["movers"]["turnover_basis"], basis)
        record["theme_summary"]["delayed"] = "false"
        record["market_overview"]["kospi"]["stock_count"] = -2
        record["movers"]["turnover_basis"] = "UNKNOWN"
        for pct in (-1, 101, float("nan")):
            record["distribution"].update(kospi_count=-1, kosdaq_count=True, universe_count="4",
                                          coverage_pct=pct, source="UNKNOWN", delayed=1)
            self.assertEqual(_details(record), legacy)

    def test_contradictory_distribution_metadata_is_rejected_while_legacy_counts_survive(self):
        legacy = dict(present=True, session="2025-01-03", up=1, flat=0, down=1, equal_weight_avg_pct=0,
                      buckets=[dict(label=str(i), count=int(i in (0, 6))) for i in range(7)])
        record = dict(phase="INTRADAY", as_of="2025-01-03T12:00:00+09:00", distribution=legacy)
        self.assertEqual(_details(record)["distribution"], legacy)
        for metadata in (dict(source="KRX_DELAYED", delayed=False), dict(source="KRX_DELAYED"),
                         dict(source="OHLCV", delayed=True), dict(universe_count=1),
                         dict(kospi_count=2, kosdaq_count=1)):
            with self.subTest(metadata=metadata):
                item = _details(dict(record, distribution={**legacy, **metadata}))
                self.assertEqual(item["distribution"], {"present": False})

    def test_close_theme_map_survives_v1_history_without_diagnostics(self):
        stamp = datetime(2025, 1, 3, 9, tzinfo=timezone.utc)
        tile = {"theme": "철강", "leader_symbol": "005930", "leader_name": "예시기업",
                "weight": 1, "count": 1, "avg_change_pct": 4}
        themes = {"present": True, "session": "2025-01-02", "classified_count": 1, "total_count": 2,
                  "theme_map": [tile], "strong_themes": [tile], "weak_themes": []}
        db = ResearchData(self.research, source_database=self.stock)
        db.put("market_briefing", "ALL", {"contract": "MARKET_BRIEFING_V1", "phase": "CLOSE",
               "summary": "마감 브리핑", "as_of": stamp.isoformat(), "theme_summary": themes,
               "attempt": 2, "reason": "private-rejection", "elapsed_ms": 180}, observed_at=stamp)
        response = market_briefings(self.root)
        for item in (response["history"][0], response["briefings"]["CLOSE"]):
            self.assertEqual(item["theme_summary"], themes)
            self.assertFalse({"attempt", "reason", "elapsed_ms"} & item.keys())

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
            for key in ("headline", "issues", "checkpoints", "movers", "generator", "highlights", "data_status",
                        "distribution", "upper_limits", "news_keywords", "disclosures_news", "schedule", "issue_followup",
                        "us_market", "market_overview", "theme_summary"):
                expected[phase][key] = result[key]
            snapshot = {"PRE_MARKET": "pre_market", "INTRADAY": "intraday_snapshot", "CLOSE": "after_hours"}[phase]
            self.assertEqual(result[snapshot], {"present": False})
            expected[phase][snapshot] = result[snapshot]
        before = self.research.read_bytes()
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected AI")):
            response = market_briefings(self.root)
        self.assertEqual(before, self.research.read_bytes())
        self.assertTrue(response["present"])
        self.assertEqual(response["briefings"], expected)
        self.assertEqual([r["phase"] for r in response["history"]], ["CLOSE", "INTRADAY", "PRE_MARKET"])
        self.assertIn("/market", Handler.routes)

    def test_get_returns_published_external_tiles_without_refreshing_memberships_or_writing(self):
        at = datetime.fromisoformat("2025-01-03T15:46:00+09:00")
        label = "해저 통신망"
        rates = {"100001": 5, "100002": 7, "100003": -3}
        stocks = {s: dict(name=f"기업{i}", turnover=10**9 if i < 2 else None) for i, s in enumerate(rates)}
        group = dict(source_id="23", label=label, symbols=list(stocks), observed_at=at.isoformat())
        snapshot = dict(schema_version=1, source="NAVER_THEME", groups=[group], observed_at=at.isoformat())
        summary = summarize_themes(stocks, rates, "2025-01-03", map_memberships=dict.fromkeys(stocks, [label]),
                                   turnover_basis="ACTUAL")
        record = dict(contract="MARKET_BRIEFING_V1", phase="CLOSE", as_of=at.isoformat(),
                      summary="마감 요약", theme_summary=summary)
        store = ResearchData(self.research, source_database=self.stock)
        store.put_many([("briefing_theme_memberships", "KR", snapshot), ("market_briefing", "ALL", record)],
                       observed_at=at)
        before = self.research.read_bytes()
        with patch("socket.socket.connect", side_effect=AssertionError("network on GET")) as network, \
                patch("sqlite3.connect", wraps=sqlite3.connect) as connect:
            response = market_briefings(self.root)
        network.assert_not_called()
        self.assertTrue(connect.called)
        for call in connect.call_args_list:
            self.assertIn("mode=ro", call.args[0])
            self.assertTrue(call.kwargs["uri"])
        self.assertEqual(self.research.read_bytes(), before)
        self.assertEqual(len(response["history"]), 1)
        for item in (response["briefings"]["CLOSE"], response["history"][0]):
            self.assertEqual(item["theme_summary"], summary)
            tile, = item["theme_summary"]["leading_themes"]
            self.assertEqual((tile["theme"], tile["count"], tile["avg_change_pct"]), (label, 3, 3))
            self.assertNotIn("source_id", json.dumps(item))

    def test_dual_maps_and_related_roles_round_trip_alongside_legacy_v1(self):
        at = datetime.fromisoformat("2025-01-03T15:46:00+09:00")
        with closing(sqlite3.connect(self.stock)) as db, db:
            for n, name in enumerate(("지니언스", "파수", "라온시큐어")):
                symbol = f"{n:06}"
                db.execute("INSERT INTO securities VALUES(?,?)",
                           (symbol, json.dumps({"name": name, "sector": "일반서비스"})))
                for day, price in (("2025-01-02", 100), ("2025-01-03", 115 - n)):
                    db.execute("INSERT INTO ohlcv VALUES(?,?,?,?)",
                               (symbol, day, at.isoformat(), json.dumps({"close": price, "volume": 100})))
        store = ResearchData(self.research, source_database=self.stock)
        prior = at - timedelta(days=1)
        store.put("market_briefing", "ALL", {"contract": "MARKET_BRIEFING_V1", "phase": "CLOSE",
                  "as_of": prior.isoformat(), "summary": "기존 요약"}, observed_at=prior)
        result = publish_market_briefing("close", stock_db=self.stock, research_db=self.research, as_of=at, ai_mode="off")
        before = self.research.read_bytes()
        with patch("socket.socket.connect", side_effect=AssertionError("network on GET")):
            response = market_briefings(self.root)
        self.assertEqual(self.research.read_bytes(), before)
        for item in (response["briefings"]["CLOSE"], response["history"][0]):
            self.assertEqual(item["theme_summary"], result["theme_summary"])
            self.assertEqual(item["data_status"], result["data_status"])
            self.assertEqual(item["issues"], result["issues"])
            self.assertEqual(item["theme_summary"]["leading_themes"][0]["theme"], "정보보안")
            self.assertEqual(item["theme_summary"]["sector_map"][0]["theme"], "일반서비스")
            self.assertEqual(item["issues"][0]["stocks"][1]["themes"], ["정보보안", "문서 보안", "AI보안"])
        self.assertEqual(response["history"][1]["summary"], "기존 요약")
        self.assertNotIn("data_status", response["history"][1])
        self.assertNotIn("theme_summary", response["history"][1])

    def test_nested_map_status_and_related_stock_fields_are_allowlisted(self):
        member = dict(symbol="0100A0", name="예시", change_pct=5, private=True)
        legacy = dict(theme="대표", count=2, weight=2, leader_symbol="0100A0", leader_name="예시", avg_change_pct=2)
        tile = dict(legacy, theme="정보보안", up_count=1, up_ratio_pct=50, leader_change_pct=5,
                    news_count=1, members=[member, dict(member, symbol="0100A1", name="동반", change_pct=-1)], private=True)
        invalid = [dict(tile, **override) for override in (
            dict(count=1), dict(count=True), dict(up_count=3), dict(up_ratio_pct=51),
            dict(up_ratio_pct=float("nan")), dict(news_count=-1), dict(news_count=True),
            dict(members=[member, member]), dict(members=[dict(member, symbol="bad")]),
            dict(members=[dict(member, change_pct=float("inf"))]), dict(leader_change_pct=6),
            dict(members=[member, None]), dict(members=[]), dict(weight=-1), dict(theme="\ud800"),
        )]
        summary = dict(present=True, session="2025-01-03", classified_count=2, total_count=2, theme_map=[legacy])
        record = dict(phase="CLOSE", as_of="2025-01-03T15:46:00+09:00",
                      data_status=dict(news_count=0, schedule_count=0, after_hours="PENDING", private=True),
                      issues=[dict(title="시황", detail="설명", stocks=[
                          dict(member, themes=["정보보안", "문서 보안"], sector="일반서비스"),
                          dict(member, symbol="123456", themes=["태그", {"private": True}], sector="\x00오류")])],
                      theme_summary=dict(summary, leading_themes=invalid, sector_map=[tile]))
        item = _details(record)
        self.assertEqual(item["theme_summary"]["theme_map"], [legacy])
        self.assertEqual(item["theme_summary"]["leading_themes"], [])
        self.assertEqual(item["theme_summary"]["sector_map"][0]["members"][1]["symbol"], "0100A1")
        self.assertEqual(item["data_status"], {"news_count": 0, "schedule_count": 0, "after_hours": "PENDING"})
        valid, bad = item["issues"][0]["stocks"]
        self.assertEqual(valid["themes"], ["정보보안", "문서 보안"])
        self.assertNotIn("themes", bad)
        self.assertNotIn("sector", bad)
        self.assertNotIn("private", json.dumps(item, ensure_ascii=False, allow_nan=False))
        record["data_status"] = dict(news_count=True, schedule_count=33, after_hours="private", distribution_present=1)
        self.assertNotIn("data_status", _details(record))

    def test_only_known_leading_method_survives_v1_bridge(self):
        tile = dict(theme="철강", count=2, weight=3, leader_symbol="000001", leader_name="대표", avg_change_pct=5)
        summary = dict(present=True, session="2025-01-03", classified_count=2, total_count=2, theme_map=[tile],
                       strong_themes=[tile], weak_themes=[])
        for method in ("ABS_MEAN_V1", "ABS_MEAN_V2", True, ["ABS_MEAN_V1"], {}, None):
            with self.subTest(method=method):
                result = _details(dict(phase="CLOSE", as_of="2025-01-03T15:46:00+09:00",
                                       theme_summary=dict(summary, leading_method=method)))
                expected = dict(summary, leading_method=method) if method == "ABS_MEAN_V1" else summary
                self.assertEqual(result["theme_summary"], expected)

    def test_external_only_rounded_members_survive_bridge(self):
        stocks = {"000001": {"name": "대표기업"}, "000002": {"name": "동반기업"}}
        summary = summarize_themes(stocks, {"000001": 4, "000002": 0.004}, "2025-01-03",
                                   map_memberships=dict.fromkeys(stocks, ["HBM"]))
        result = _details(dict(phase="CLOSE", as_of="2025-01-03T15:46:00+09:00", theme_summary=summary))
        self.assertEqual(result["theme_summary"], summary)
        self.assertEqual(summary["classified_count"], 2)
        tile, = result["theme_summary"]["leading_themes"]
        self.assertEqual((tile["theme"], tile["count"], tile["up_count"]), ("HBM", 2, 1))
        self.assertEqual([m["change_pct"] for m in tile["members"]], [4, 0])

    def test_complete_tile_totals_must_agree_with_members_after_rounding(self):
        members = [dict(symbol="000001", name="대표", change_pct=10),
                   dict(symbol="000002", name="동반", change_pct=10)]
        tile = dict(theme="정보보안", count=2, weight=10, up_count=2, up_ratio_pct=100, news_count=0,
                    leader_symbol="000001", leader_name="대표", leader_change_pct=10, avg_change_pct=10,
                    members=members)
        summary = dict(present=True, session="2025-01-03", classified_count=10, total_count=10, theme_map=[tile])
        for override, valid in ((dict(avg_change_pct=-40, up_count=0, up_ratio_pct=0), False),
                                (dict(avg_change_pct=-40), False), (dict(up_count=0, up_ratio_pct=0), False),
                                (dict(avg_change_pct=9.99), True),
                                (dict(count=5, up_count=2, up_ratio_pct=40, avg_change_pct=-3), True)):
            with self.subTest(override=override):
                tiles = [dict(tile, **override)]
                row = _details(dict(phase="CLOSE", as_of="2025-01-03T15:46:00+09:00",
                                    theme_summary=dict(summary, leading_themes=tiles, sector_map=tiles)))
                for key in ("leading_themes", "sector_map"):
                    self.assertEqual(row["theme_summary"][key], tiles if valid else [])

    def test_status_uses_sanitized_snapshot_distribution_and_phase_visible_rows(self):
        stamp = "2025-01-03T15:46:00+09:00"
        target = "2025-01-03T18:00:00+09:00"
        section = dict(present=True, count=1, universe_count=1, up_count=1, down_count=0, base_session="2025-01-03",
                       as_of=target, first_quote_at=target, last_quote_at=target)
        news = dict(kind="NEWS", name="예시", title="소식", published_at=stamp)
        record = dict(phase="CLOSE", as_of=stamp, after_hours=section,
                      distribution=dict(present=True, buckets=[]),
                      schedule=[dict(date="2025-01-03", kind="IPO", label="오늘"),
                                dict(date="2025-01-06", kind="OPEN", label="개장"),
                                dict(date="bad", kind="OPEN", label="오류")],
                      disclosures_news=[news, dict(news, kind="DISCLOSURE"), dict(news, published_at=target)],
                      data_status=dict(after_hours="OBSERVED", distribution_present=True, schedule_count=3, news_count=0))
        result = _details(record)
        self.assertEqual(result["after_hours"], {"present": False})
        self.assertEqual(result["data_status"], dict(after_hours="PENDING", distribution_present=False,
                                                     schedule_count=1, news_count=1))
        record["as_of"] = target
        record["data_status"]["after_hours"] = "PENDING"
        self.assertEqual(_details(record)["data_status"]["after_hours"], "OBSERVED")
        record["after_hours"] = dict(section, last_quote_at=stamp)
        self.assertEqual(_details(record)["data_status"]["after_hours"], "UNAVAILABLE")
        record.update(phase="INTRADAY", disclosures_news=[], schedule=record["schedule"][:1])
        record["data_status"]["news_count"] = 99
        self.assertEqual(_details(record)["data_status"], dict(distribution_present=False, schedule_count=1, news_count=0))
        record["disclosures_news"] = [dict(news, title=str(i)) for i in range(5)]
        # The headlines card is capped at five. A larger verified daily count can be legitimate.
        self.assertEqual(_details(record)["data_status"]["news_count"], 99)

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

    def test_historical_preview_disables_optional_feeds_and_news(self):
        before = self.research.read_bytes()
        preview = self.run_cli("--dry-run", "--live-feeds", "auto", "--news-mode", "auto")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        result = json.loads(preview.stdout)
        self.assertEqual(result["us_market"], {"present": False})
        self.assertEqual(result["pre_market"], {"present": False})
        self.assertEqual(self.research.read_bytes(), before)

    def test_batch_cache_reader_only_uses_read_only_price_routes_and_never_refreshes(self):
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", [str(scripts), *sys.path]):
            import run_market_briefing as batch
        with patch.dict(os.environ, {"DAYTRADE_CLIENT_ID_FILE": "", "DAYTRADE_TOKEN_CACHE": ""}), \
                patch.object(batch, "SharedTokenCache") as cache_type, patch.object(batch, "Path") as client, \
                patch.object(batch, "build_opener"), patch.object(batch, "get_json") as fetch, \
                patch.object(batch, "time", return_value=1000):
            with self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
                self.assertIsNone(batch._toss_reader())
            self.assertEqual(logs.records[-1].reason, "missing_token")
            cache_type.assert_not_called()
            os.environ.update(DAYTRADE_CLIENT_ID_FILE="mock-client", DAYTRADE_TOKEN_CACHE="mock-cache")
            client.return_value.stat.return_value.st_size = 8
            client.return_value.read_text.return_value = "fixture"
            cache = cache_type.return_value
            cache.directory.resolve.return_value = cache.directory
            cache.directory.stat.return_value.st_mode = 0o700
            cache.path.is_symlink.return_value = False
            cache.read.return_value = {"token": "private-token", "valid_until": 1089}
            with self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
                self.assertIsNone(batch._toss_reader())
            self.assertEqual(logs.records[-1].reason, "expired_token")
            self.assertNotIn("private-token", str(vars(logs.records[-1])))
            self.assertNotIn("fixture", str(vars(logs.records[-1])))
            for value in (None, {"token": "fixture", "valid_until": 1010}):
                cache.read.return_value = value
                self.assertIsNone(batch._toss_reader())
            cache.read.return_value = {"token": "fixture", "valid_until": 2000}
            reader = batch._toss_reader()
            fetch.assert_not_called()
            for path in ("prices", "candles"):
                reader(batch.TOSS_BASE_URL + "/api/v1/" + path, query={}, timeout_seconds=5)
            with self.assertRaises(ValueError):
                reader(batch.TOSS_BASE_URL + "/api/v1/unsupported", query={}, timeout_seconds=5)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(cache.read.call_count, 4)  # 89s remaining, missing, expired, usable
            cache.get.assert_not_called()
            cache.write.assert_not_called()
            cache.locked.assert_not_called()
            cache.invalidate.assert_not_called()

    def test_saved_optional_sections_reject_future_dates_and_out_of_session_followup(self):
        store = ResearchData(self.research, source_database=self.stock)
        at = datetime.fromisoformat("2025-01-03T12:00:00+09:00")
        morning = at.replace(hour=8, minute=30)
        stock = {"name": "시각테스트", "symbol": "000001"}
        record = {"contract": "MARKET_BRIEFING_V1", "phase": "INTRADAY", "summary": "본래 요약",
                  "as_of": at.isoformat(),
                  "intraday_snapshot": {"present": True, "base_session": "2025-01-03", "as_of": at.isoformat(),
                                        "first_quote_at": at.isoformat(), "last_quote_at": at.isoformat(),
                                        "count": 1, "universe_count": 1, "up_count": 1, "down_count": 0},
                  "upper_limits": {"present": True, "session": "2025-01-04", "count": 1},
                  "issue_followup": [dict(stock, prev_as_of=t.isoformat(), prev_pct=1, current_pct=2)
                                     for t in (at, morning-timedelta(days=1), morning)],
                  "disclosures_news": [dict(stock, title="시각 확인", kind="NEWS", published_at=t.isoformat())
                                       for t in (at+timedelta(seconds=1), at-timedelta(days=1), at)]}
        store.put("market_briefing", "ALL", record, observed_at=at)
        result = market_briefings(self.root)["briefings"]["INTRADAY"]
        self.assertEqual(result["summary"], "본래 요약")
        self.assertFalse(result["intraday_snapshot"]["present"])
        self.assertFalse(result["upper_limits"]["present"])
        self.assertEqual([r["prev_as_of"] for r in result["issue_followup"]], [morning.isoformat()])
        self.assertEqual([r["published_at"] for r in result["disclosures_news"]], [at.isoformat()])

    def test_cached_close_does_not_relabel_noon_index_as_closing_price(self):
        store = ResearchData(self.research, source_database=self.stock)
        at = datetime.fromisoformat("2025-01-03T18:10:00+09:00")
        store.put("market_briefing", "ALL", {
            "contract": "MARKET_BRIEFING_V1", "phase": "CLOSE", "summary": "마감", "as_of": at.isoformat(),
            "market_overview": {"present": True, "session": "2025-01-03", "as_of": at.isoformat(),
                                "kospi": {"value": 2500, "change_pct": 1, "as_of": "2025-01-03T12:00:00+09:00"},
                                "kosdaq": {"value": 710, "change_pct": 2, "as_of": "2025-01-03T15:30:00+09:00"}},
        }, observed_at=at)
        before = self.research.read_bytes()
        result = market_briefings(self.root)["briefings"]["CLOSE"]["market_overview"]
        self.assertNotIn("kospi", result)
        self.assertEqual(result["kosdaq"]["value"], 710)
        self.assertEqual(before, self.research.read_bytes())

    def test_saved_snapshots_filter_untrusted_fields_and_off_session_times(self):
        db = ResearchData(self.research, source_database=self.stock)
        stamp = datetime.fromisoformat("2025-01-02T08:35:00+09:00")
        target = stamp - timedelta(minutes=5)
        section = {"present": True, "count": 5, "universe_count": 20, "base_session": "2024-12-30",
                   "as_of": target.isoformat(), "first_quote_at": target.isoformat(), "last_quote_at": target.isoformat(),
                   "up_count": 3, "down_count": 2, "summary": "세 종목 상승", "private": "forbidden",
                   "leaders": [{"symbol": "005930", "name": "예시", "change_pct": 1, "theme": "반도체", "private": "a"}]}
        record = {"contract": "MARKET_BRIEFING_V1", "phase": "PRE_MARKET", "summary": "프리마켓",
                  "as_of": stamp.isoformat(), "pre_market": section,
                  "us_market": {"as_of": (target - timedelta(hours=2)).isoformat(), "present": True,
                                "indices": [{"code": "^SOX", "value": 1200, "change_pct": -0.5, "private": True}]},
                  "market_overview": {"as_of": stamp.isoformat(), "session": "2024-12-30", "present": True,
                                      "investor_flow": {"kospi": {"foreign": 10, "private": "x"}}}}
        db.put("market_briefing", "ALL", record, observed_at=stamp)
        previous = self.research.read_bytes()
        with patch("socket.socket.connect", side_effect=AssertionError("network on GET")):
            result = market_briefings(self.root)["briefings"]["PRE_MARKET"]
        self.assertEqual(self.research.read_bytes(), previous)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result["pre_market"]["leaders"][0]["theme"], "반도체")
        self.assertEqual(result["us_market"]["indices"][0]["value"], 1200)
        self.assertEqual(result["market_overview"]["investor_flow"]["kospi"], {"foreign": 10})
        section["last_quote_at"] = stamp.isoformat()
        db.put("market_briefing", "ALL", record, observed_at=stamp + timedelta(seconds=1))
        self.assertEqual(market_briefings(self.root)["briefings"]["PRE_MARKET"]["pre_market"], {"present": False})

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

    def test_optional_sections_are_sanitized_without_exposing_raw_inputs(self):
        db = ResearchData(self.research, source_database=self.stock)
        stamp = datetime(2025, 1, 2, tzinfo=timezone.utc)
        identifier = db.put("market_briefing", "ALL", {"fixture": True}, observed_at=stamp)
        stock = {"symbol": "000001", "name": "회사", "description": "\udfff", "private": True}
        record = {"contract": "MARKET_BRIEFING_V1", "phase": "INTRADAY", "summary": "요약", "as_of": stamp.isoformat(),
                  "highlights": ["시장", "\ud800", "주도주"], "distribution": {"present": True, "buckets": [None]},
                  "upper_limits": {"present": True, "session": "2025-01-02", "count": 1, "leaders": [stock]},
                  "disclosures_news": [dict(stock, kind="NEWS", title="소식", change_pct=float("nan"))],
                  "news_keywords": [{"keyword": "시험", "summary": "\udfff"}],
                  "schedule": [{"kind": "HOLIDAY", "date": "not a date", "label": "휴장"}],
                  "issue_followup": [dict(stock, prev_pct=10**500, current_pct=1.5)],
                  "issues": [{"title": str(i), "detail": "근거", "stocks": [stock]} for i in range(5)]}
        with closing(sqlite3.connect(self.research)) as conn, conn:
            conn.execute("UPDATE research_inputs SET payload_json=? WHERE input_id=?", (json.dumps(record), identifier))
        before = self.research.read_bytes()
        with patch("subprocess.Popen", side_effect=AssertionError("AI on GET")), \
                patch("socket.socket.connect", side_effect=AssertionError("network on GET")):
            item = market_briefings(self.root)["briefings"]["INTRADAY"]
        self.assertEqual(self.research.read_bytes(), before)
        self.assertNotIn(b"private", json.dumps(item, ensure_ascii=False, allow_nan=False).encode())
        self.assertEqual(item["highlights"], ["시장", "주도주"])
        self.assertEqual(item["distribution"], {"present": False})
        self.assertEqual(len(item["issues"]), 5)
        self.assertEqual(item["news_keywords"], [])
        self.assertEqual(item["schedule"], [])
        self.assertIsNone(item["issue_followup"][0]["prev_pct"])
        self.assertIsNone(item["disclosures_news"][0]["change_pct"])

    def test_latest_and_history_share_microsecond_and_rowid_order(self):
        db = ResearchData(self.research, source_database=self.stock)
        stamp = datetime(2025, 1, 2, tzinfo=timezone.utc)
        for summary, micros in (("first", 201), ("second", 201), ("older", 200)):
            db.put("market_briefing", "ALL", {"contract": "MARKET_BRIEFING_V1", "phase": "CLOSE",
                   "as_of": stamp.isoformat(), "summary": summary}, observed_at=stamp.replace(microsecond=micros))
        result = market_briefings(self.root)
        self.assertEqual([row["summary"] for row in result["history"]], ["second", "first", "older"])
        self.assertEqual(result["briefings"]["CLOSE"]["summary"], result["history"][0]["summary"])

    def test_theme_and_schedule_contract_strips_nonfinite_surrogates_and_private_fields(self):
        store = ResearchData(self.research, source_database=self.stock)
        stamp = datetime(2025, 1, 3, 3, tzinfo=timezone.utc)
        ref = store.put("market_briefing", "ALL", {"fixture": True}, observed_at=stamp)
        tile = {"theme": "전력기기", "avg_change_pct": 2, "leader_symbol": "123456", "leader_name": "예시",
                "count": 2, "weight": 2.4}
        record = {"contract": "MARKET_BRIEFING_V1", "phase": "INTRADAY", "as_of": stamp.isoformat(), "summary": "시황",
                  "theme_summary": {"present": True, "session": "2025-01-03", "total_count": 100,
                                    "classified_count": 50, "strong_themes": [tile], "weak_themes": [tile],
                                    "theme_map": [dict(tile, private="hidden"), dict(tile, theme="\ud800"),
                                                  dict(tile, theme="무효", weight=float("inf")),
                                                  dict(tile, theme="무효2", avg_change_pct=float("nan"))]},
                  "schedule": [{"date": "2025-01-03", "kind": "IPO", "label": "청약", "private": True},
                               {"date": "2025-01-06", "kind": "LISTING", "label": "신규기업"},
                               {"date": "2025-01-04", "kind": "IPO", "label": "\udfff"}]}
        with closing(sqlite3.connect(self.research)) as db, db:
            db.execute("UPDATE research_inputs SET payload_json=? WHERE input_id=?", (json.dumps(record), ref))
        result = market_briefings(self.root)["history"][0]
        self.assertEqual(result["theme_summary"]["theme_map"], [tile])
        self.assertEqual(result["theme_summary"]["weak_themes"], [])
        self.assertEqual([row["label"] for row in result["schedule"]], ["청약", "신규기업"])
        self.assertNotIn(b"private", json.dumps(result, allow_nan=False, ensure_ascii=False).encode())
