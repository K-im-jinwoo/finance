from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import subprocess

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
        self.paths = dict(ai_mode="off", stock_db=self.stock, research_db=self.research)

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
            "mode": "OBSERVED", "candidates": [{}] * count,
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

    def test_evidence_windows_rankings_and_candidates(self):
        stamp = AS_OF - timedelta(hours=1)
        with closing(sqlite3.connect(self.stock)) as db, db:
            for n in range(13):
                symbol = f"{n:06}"
                db.execute("INSERT INTO securities VALUES (?, ?)", (symbol, json.dumps({"name": f"기업{n}"})))
                for day, close in (("2024-12-30", 100), ("2025-01-02", 94+n)):
                    db.execute("INSERT INTO ohlcv VALUES (?, ?, ?, ?)",
                               (symbol, day, stamp.isoformat(), json.dumps({"close": close, "volume": 100-n})))
        def evidence(title, hours):
            return {"title": title, "published_at": (AS_OF - timedelta(hours=hours)).isoformat()}
        self.data.put("swing_news_snapshot", "2025-01-02:000012", {"articles": [
            evidence("신규 수주", 3), evidence("만료", 49), evidence("미래", -1)]}, observed_at=stamp)
        self.data.put("recent_archive_article", "000012",
                      {"evidence": evidence("신규 수주", 2), "description": "계약 체결 소식"}, observed_at=stamp)
        for n in range(24):
            self.data.put("recent_archive_article", "000001", {"evidence": evidence(f"뉴스{n}", 5+n)},
                          observed_at=stamp)
        for n in range(12):
            self.data.put("dart_filing", "000002", evidence(f"유상증자{n}", 63+n), observed_at=stamp)
        for kind, symbol, contract in REPORTS:
            self.data.put(kind, symbol, {"contract": contract, "as_of": stamp.isoformat(),
                          "candidates": [{"symbol": "000004"}], "market_breadth": {"above_sma20": 5, "total": 9}},
                          observed_at=stamp)
        result = build_market_briefing("close", as_of=AS_OF, **self.paths)
        movers = result["movers"]
        self.assertEqual([r["change_pct"] for r in movers["gainers"]], [6, 5, 4, 3, 2])
        self.assertEqual([r["change_pct"] for r in movers["losers"]], [-6, -5, -4, -3, -2])
        self.assertEqual([r["turnover"] for r in movers["turnover"]], [9409, 9408, 9408, 9405, 9405])
        self.assertIn("기업12 (+6.00%)", result["headline"])
        self.assertIn("기업3", result["headline"])
        self.assertEqual(result["generator"], "FALLBACK_EVIDENCE")
        self.assertEqual(len(result["issues"]), 3)
        self.assertEqual([r["title"] for r in result["sources"]["news"]],
                         ["신규 수주"] + [f"뉴스{n}" for n in range(19)])
        self.assertEqual(len(result["sources"]["filings"]), 10)
        for text in ("신규 수주", "계약 체결 소식", "유상증자0", "기업2", "기업4", "20일 이동평균선"):
            self.assertIn(text, result["summary"])

    @patch.dict("os.environ", {"HERMES_HOME": "excluded", "STOCK_API_ROLE_TOKEN_FILE": "excluded"})
    @patch("stock_assistant.market_briefing.subprocess.Popen")
    def test_hermes_auto_and_grounded_stock(self, popen):
        self.save_bar(4, 100, AS_OF - timedelta(days=3))
        self.save_bar(1, 104, AS_OF - timedelta(hours=15))
        def run(command, **kwargs):
            self.assertEqual(command[1:-1], ["-p", "stock-market", "chat", "-Q", "--oneshot", "--source",
                             "tool", "--toolsets", "none", "--max-turns", "1", "--run-budget", "70", "--query-file"])
            self.assertIn("005930", Path(command[-1]).read_text(encoding="utf-8"))
            self.assertNotIn("HERMES_HOME", kwargs["env"])
            self.assertNotIn("STOCK_API_ROLE_TOKEN_FILE", kwargs["env"])
            response = {"headline": "반등", "issues": [{"title": "상승", "detail": "일봉 기준",
                        "stocks": [{"symbol": "005930", "change_pct": 80}]}],
                        "checkpoints": ["거래량 확인"], "summary": "시장 요약"}
            self.assertEqual(kwargs["stdout"], subprocess.PIPE)
            process = unittest.mock.Mock()
            process.stdout = BytesIO(b"Warning: Unknown toolsets: none\n" + json.dumps(response).encode())
            process.wait.return_value = 0
            return process
        popen.side_effect = run
        with patch.dict("os.environ", {"HERMES_BRIEFING_BIN": __file__}):
            result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode="auto"))
        self.assertEqual(result["generator"], "HERMES_AI")
        self.assertEqual(result["issues"][0]["stocks"], [{"name": "005930", "symbol": "005930", "change_pct": 4}])

    @patch("stock_assistant.market_briefing.subprocess.Popen")
    def test_fallback_on_failure_or_bad_output(self, popen):
        self.save_bar(1, 104, AS_OF - timedelta(hours=15))
        with patch.dict("os.environ", {"HERMES_BRIEFING_BIN": str(self.stock.parent / "missing")}):
            for mode in ("off", "auto"):
                result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode=mode))
                self.assertEqual(result["generator"], "FALLBACK_EVIDENCE")
        popen.assert_not_called()
        for failure in (FileNotFoundError(), subprocess.TimeoutExpired("mock", 85), 1, b"{}", b"x"*16001):
            with self.subTest(failure=type(failure)):
                def run(command, **kwargs):
                    if isinstance(failure, FileNotFoundError):
                        raise failure
                    process = unittest.mock.Mock()
                    process.stdout = BytesIO()
                    if isinstance(failure, bytes):
                        process.stdout = BytesIO(failure)
                        process.wait.return_value = 0
                    elif isinstance(failure, Exception):
                        process.wait.side_effect = failure
                    else:
                        process.wait.return_value = failure
                    return process
                popen.side_effect = run
                with patch("stock_assistant.market_briefing._stop") as stop:
                    result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
                    if isinstance(failure, subprocess.TimeoutExpired) or failure == b"x"*16001:
                        stop.assert_called_once()
                self.assertEqual(result["generator"], "FALLBACK_EVIDENCE")
                self.assertIn("005930", result["summary"])

    @patch("stock_assistant.market_briefing._hermes")
    def test_empty_evidence_skips_hermes(self, hermes):
        result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
        hermes.assert_not_called()
        self.assertEqual(result["generator"], "FALLBACK_EVIDENCE")

    @patch("stock_assistant.market_briefing._hermes")
    def test_unknown_stock_rejects_entire_commentary(self, hermes):
        self.save_bar(1, 104, AS_OF - timedelta(hours=15))
        for field in ("headline", "summary", "title", "detail", "checkpoints", "stocks", "valid"):
            with self.subTest(field=field):
                issue = {"title": "상승", "detail": "일봉", "stocks": [{"symbol": "005930"}]}
                reply = {"headline": "005930 거래대금", "summary": "시황", "issues": [issue],
                         "checkpoints": ["가격 확인"]}
                unknown = "999999 +80%"
                if field == "stocks":
                    issue["stocks"].append({"symbol": "999999"})
                elif field == "checkpoints":
                    reply[field].append(unknown)
                elif field in issue:
                    issue[field] = unknown
                elif field in reply:
                    reply[field] = unknown
                hermes.return_value = reply
                result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
                self.assertEqual(result["generator"], "HERMES_AI" if field == "valid" else "FALLBACK_EVIDENCE")
                self.assertNotIn("999999", json.dumps(result))

    @patch("stock_assistant.market_briefing._stop")
    @patch("stock_assistant.market_briefing.subprocess.Popen")
    def test_output_limit_stops_running_child_before_wait(self, popen, stop):
        self.save_bar(1, 104, AS_OF - timedelta(hours=15))
        class StreamingPipe(BytesIO):
            def close(self):
                self.consumed = self.tell()
                super().close()
        pipe = StreamingPipe(b"x" * 100000)
        child = popen.return_value
        child.stdout = pipe
        child.wait.side_effect = AssertionError("must stop before waiting for exit")
        result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual(pipe.consumed, 16001)
        stop.assert_called_once_with(child)
        self.assertEqual(result["generator"], "FALLBACK_EVIDENCE")

    def test_nonfinite_breadth_is_excluded(self):
        stamp = AS_OF - timedelta(hours=1)
        record = {"contract": SWING_POLICY, "as_of": stamp.isoformat(), "candidates": [],
                  "market_breadth": {"above_sma20": "overflow", "total": 25, "ratio_pct": "1e999"}}
        identifier = self.data.put("swing_report", "ALL", record, observed_at=stamp)
        raw = json.dumps(record).replace('"overflow"', '1e999')
        with closing(sqlite3.connect(self.research)) as db, db:
            db.execute("UPDATE research_inputs SET payload_json=? WHERE input_id=?", (raw, identifier))
        result = build_market_briefing("close", as_of=AS_OF, **self.paths)
        self.assertEqual(result["sources"]["swing_report"]["market_breadth"], {"total": 25})
        json.dumps(result, allow_nan=False)

    @patch("stock_assistant.market_briefing._hermes")
    def test_korean_particles_and_issuer_percentages(self, hermes):
        self.save_bar(4, 100, AS_OF - timedelta(days=3))
        self.save_bar(1, 104, AS_OF - timedelta(hours=15))
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.execute("INSERT INTO securities VALUES (?, ?)", ("005930", json.dumps({"name": "삼성전자"})))
        stamp = AS_OF - timedelta(hours=1)
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.execute("INSERT INTO securities VALUES (?, ?)", ("000660", json.dumps({"name": "하이닉스"})))
            for day, close in (("2024-12-30", 100), ("2025-01-02", 93)):
                db.execute("INSERT INTO ohlcv VALUES (?, ?, ?, ?)",
                           ("000660", day, stamp.isoformat(), json.dumps({"close": close, "volume": 100})))
        self.data.put("recent_archive_article", "005930", {
            "evidence": {"title": "삼성전자 실적 발표", "published_at": stamp.isoformat()},
            "description": "영업이익 35% 증가"}, observed_at=stamp)
        for text, accepted in (("999999가 급등", False), ("999999은 강세", False),
                               ("삼성전자, +80%", False), ("삼성전자 +4%, 하이닉스 -7%", True),
                               ("삼성전자 +4%, 하이닉스 +35%", False), ("005930은 +80%", False), ("삼성전자가 −4.0%", False),
                               ("삼성전자(005930)는 + 80.0 %", False), ("-80% 하락한 삼성전자", False),
                               ("005930은 +4.00%", True), ("삼성전자는 4% 상승", True),
                               ("삼성전자 영업이익 +35.0%", True), ("거래량 19999991주", True)):
            with self.subTest(text=text):
                hermes.return_value = {"headline": "시황", "summary": text, "checkpoints": ["확인"],
                                       "issues": [{"title": "시장", "detail": "일봉"}]}
                result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
                self.assertEqual(result["generator"], "HERMES_AI" if accepted else "FALLBACK_EVIDENCE")

    @patch("stock_assistant.market_briefing._hermes")
    def test_skip_synthetic_reports_and_find_previous_observation(self, hermes):
        for kind, symbol, contract in REPORTS:
            for minutes, marker in ((1, {"mode": "SYNTHETIC"}), (2, {"synthetic": True})):
                stamp = AS_OF - timedelta(minutes=minutes)
                self.data.put(kind, symbol, {"contract": contract, "as_of": stamp.isoformat(), **marker,
                              "candidates": [{"symbol": "999999"}], "market_breadth": {"total": 999}},
                              observed_at=stamp)
        result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
        hermes.assert_not_called()
        for kind, symbol, contract in REPORTS:
            self.assertEqual(result["sources"][kind], {})
            stamp = AS_OF - timedelta(hours=1)
            self.data.put(kind, symbol, {"contract": contract, "as_of": stamp.isoformat(),
                          "candidates": [{"symbol": "005930"}]}, observed_at=stamp)
        hermes.return_value = None
        result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
        hermes.assert_called_once()
        self.assertNotIn("999999", json.dumps(hermes.call_args.args[2]))
        for kind, _, _ in REPORTS:
            self.assertEqual(result["sources"][kind]["picks"][0]["symbol"], "005930")
