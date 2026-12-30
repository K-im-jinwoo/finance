from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from stock_assistant.briefing_feeds import collect_sectors
from stock_assistant.briefing_themes import build_theme_dictionary, expand_related, summarize_themes
from stock_assistant.daytrade.contracts import KST
from stock_assistant.market_briefing import build_market_briefing
from stock_assistant.providers.http import JsonResponse
from stock_assistant.repository import StockRepository
from stock_assistant.research_data import ResearchData

AT = datetime(2025, 1, 3, 8, 35, tzinfo=KST)


class ThemeTests(unittest.TestCase):
    def test_dart_code_beats_broad_krx_sector_after_business_and_name(self):
        profiles = {"000001": {"industry_code": "26111"}, "000002": {"industry_code": "31111"},
                    "000003": {"industry_code": "261", "business": "배터리 제조"}}
        rows = build_theme_dictionary({"000002": {"name": "SK하이닉스"}}, profiles,
                                      {symbol: "화학" for symbol in profiles})
        self.assertEqual([rows[s]["theme"] for s in profiles], ["반도체·HBM", "반도체·HBM", "2차전지·리튬"])

    def test_related_expansion_excludes_broad_industries(self):
        for theme in ("조선", "2차전지·리튬", "전기·전자", "일반서비스", "정유·화학", "금융·창투사", "기계·장비"):
            with self.subTest(theme=theme):
                stocks = {s: dict(symbol=s, name=s, theme=theme, change_pct=3) for s in ("000001", "000002")}
                issues = [{"stocks": [stocks["000001"]]}]
                expand_related(issues, stocks)
                expected = list(stocks) if theme in ("조선", "2차전지·리튬") else ["000001"]
                self.assertEqual([r["symbol"] for r in issues[0]["stocks"]], expected)

    def test_ksic_coverage_and_verified_name_or_business_precedence(self):
        profiles = {f"{i:06}": {"industry_code": code} for i, code in
                    enumerate(("24111", "30399", "58222", "24111", "99999", "24111"))}
        profiles["000005"]["business"] = "배터리 제조"
        rows = build_theme_dictionary({"000003": {"name": "SK하이닉스"}}, profiles, {})
        self.assertIn("철강", rows["000000"]["theme"])
        self.assertIn("자동차", rows["000001"]["theme"])
        self.assertIn("소프트웨어", rows["000002"]["theme"])
        self.assertEqual(rows["000003"]["theme"], "반도체·HBM")
        self.assertEqual(rows["000004"], {})
        self.assertEqual(rows["000005"]["theme"], "2차전지·리튬")

    def test_sources_precedence_and_unknowns_across_universe(self):
        securities = {"000001": {"name": "SK하이닉스"}, "000002": {"sector": "기타"},
                      "000003": {"name": "조선일보"}, "000004": {"industry": "자동차 부품"},
                      "000005": {"company_kind": "FINANCIAL"}, "000006": {"industry": "정보보호 서비스"}}
        profiles = {"000002": {"business_area": "  로봇    제조\n휴머노이드  "},
                    "000007": {"induty_code": "31111"}, "000008": {"industry": "\ud800"}}
        result = build_theme_dictionary(securities, profiles, {"000009": "의약품"}, symbols=["000009", "000010"])
        self.assertEqual(len(result), 10)
        self.assertEqual(result["000001"]["theme"], "반도체·HBM")
        self.assertEqual(result["000002"], {"theme": "로봇·휴머노이드", "description": "로봇 제조 휴머노이드"})
        self.assertEqual(result["000003"], {})
        self.assertEqual(result["000004"]["theme"], "자동차")
        self.assertEqual(result["000005"]["theme"], "금융·창투사")
        self.assertEqual(result["000006"]["theme"], "보안·AI소프트웨어")
        self.assertEqual(result["000007"]["theme"], "조선")
        self.assertEqual(result["000008"], {})
        self.assertEqual(result["000009"]["theme"], "바이오·제약")
        self.assertEqual(result["000010"], {})
        labels = build_theme_dictionary({"000011": {"sector": "기타"}}, {"000011": {"industry": "미분류"}},
                                        {"000011": "철강", "000012": "의약품"})
        self.assertEqual(labels["000011"], {"theme": "철강", "description": "철강"})
        self.assertEqual(labels["000012"]["theme"], "바이오·제약")

    def test_rank_by_average_and_limit_map_by_weight_without_filling_empty_sides(self):
        stocks = {f"{i:06}": {"name": f"기업{i}", "theme": f"업종{i}"} for i in range(20)}
        changes = {f"{i:06}": Decimal(i-10) for i in range(20)}
        stocks["000020"] = {"name": "두 번째", "theme": "업종19"}
        changes["000020"] = Decimal(3)
        stocks["000021"] = {"name": "분류 불가"}
        changes["000021"] = Decimal(30)
        summary = summarize_themes(stocks, changes, "2025-01-02")
        self.assertEqual((summary["total_count"], summary["classified_count"]), (22, 21))
        self.assertEqual([r["avg_change_pct"] for r in summary["strong_themes"]], [8, 7, 6])
        self.assertEqual([r["avg_change_pct"] for r in summary["weak_themes"]], [-10, -9])
        self.assertEqual(len(summary["theme_map"]), 16)
        top = summary["theme_map"][0]
        self.assertEqual((top["theme"], top["count"], top["avg_change_pct"], top["leader_symbol"]),
                         ("업종19", 2, 6, "000019"))
        self.assertEqual(summarize_themes(stocks, {"000019": 9}, "2025-01-02")["weak_themes"], [])
        self.assertEqual(summarize_themes(stocks, {"000021": 9}, "2025-01-02"), {"present": False})

    def test_related_are_same_direction_same_session_and_bounded(self):
        stocks = {f"{i:06}": {"symbol": f"{i:06}", "name": f"테스트{i}", "theme": "조선",
                               "change_pct": pct, "description": "선박 제조"}
                  for i, pct in enumerate((1, 3, 4, 5, 6, 7, -9, 0, None, 10))}
        stocks["000009"]["theme"] = "원전"
        issues = [{"stocks": [stocks["000000"]]}, {"stocks": [stocks["000006"]]}, {"stocks": []}]
        expand_related(issues, stocks)
        self.assertEqual([row["change_pct"] for row in issues[0]["stocks"]], [1, 7, 6, 5, 4])
        self.assertEqual(issues[0]["stocks"][1]["relationship"], "동반 상승")
        self.assertEqual(len(issues[1]["stocks"]), 1)
        self.assertEqual(issues[2]["stocks"], [])
        morning = [{"stocks": [stocks["000000"]]}]
        expand_related(morning, stocks, {"000000": stocks["000000"]})
        self.assertEqual(len(morning[0]["stocks"]), 1)

    def test_public_krx_sector_contract_and_isolated_failure(self):
        fetch = Mock(side_effect=[TimeoutError(), JsonResponse(200, {"block1": [
            {"ISU_SRT_CD": "123456", "IDX_IND_NM": "화학", "TDD_CLSPRC": "999"},
            {"ISU_SRT_CD": "invalid", "IDX_IND_NM": "화학"},
            {"ISU_SRT_CD": "777777", "IDX_IND_NM": "\ud800"}]})])
        self.assertEqual(collect_sectors("2025-01-02", fetch=fetch), {"123456": "화학"})
        self.assertEqual([call.kwargs["form"]["mktId"] for call in fetch.call_args_list], ["STK", "KSQ"])
        self.assertEqual(fetch.call_args.kwargs["timeout_seconds"], 5)
        self.assertEqual(fetch.call_args.kwargs["form"]["trdDd"], "20250102")


class ThemeIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.stock = Path(temp.name) / "stock.sqlite3"
        self.research = Path(temp.name) / "research.sqlite3"
        StockRepository(self.stock)
        self.db = ResearchData(self.research, source_database=self.stock)
        self.paths = {"stock_db": self.stock, "research_db": self.research, "as_of": AT}

    @patch("stock_assistant.market_briefing._hermes")
    def test_model_stock_expands_with_observed_peers_only(self, hermes):
        with closing(sqlite3.connect(self.stock)) as db, db:
            for n, rate in enumerate((5, 3, 1, -5, 9)):
                symbol = f"{n:06}"
                db.execute("INSERT INTO securities VALUES(?,?)", (symbol, json.dumps({"name": f"기업{n}"})))
                for day, price in (("2024-12-30", 100), ("2025-01-02", 100+rate)):
                    db.execute("INSERT INTO ohlcv VALUES(?,?,?,?)", (symbol, day, AT.isoformat(),
                               json.dumps({"close": price, "volume": 100})))
                self.db.put("dart_profile", symbol, {"business": "배터리 제조" if n != 4 else "전력기기 제조"},
                            observed_at=AT)
        hermes.return_value = {"headline": "산업 동향", "summary": "관련 기업", "checkpoints": ["일정 확인"],
                               "issues": [{"title": "이차전지", "detail": "일봉", "stocks": [{"symbol": "000000"}]}]}
        result = build_market_briefing("pre-market", ai_mode="hermes", **self.paths)
        self.assertEqual(result["generator"], "HERMES_AI")
        self.assertEqual([s["symbol"] for s in result["issues"][0]["stocks"]], ["000000", "000001", "000002"])
        self.assertEqual(result["issues"][0]["stocks"][1]["description"], "배터리 제조")
        self.assertEqual(result["theme_summary"]["session"], "2025-01-02")
        self.assertEqual(result["theme_summary"]["strong_themes"][0]["theme"], "전력기기")
        self.assertIn("theme_summary", hermes.call_args.args[2])

    def test_news_catalyst_does_not_reclassify_daily_leader(self):
        with closing(sqlite3.connect(self.stock)) as db, db:
            for day, price in (("2024-12-30", 100), ("2025-01-02", 104)):
                db.execute("INSERT INTO ohlcv VALUES(?,?,?,?)", ("000011", day, AT.isoformat(),
                           json.dumps({"close": price, "volume": 100})))
        self.db.put("dart_profile", "000011", {"industry_code": "24111"}, observed_at=AT)
        self.db.put("recent_archive_article", "000011", {
            "title": "희토류 관련주 부각", "published_at": AT.isoformat()}, observed_at=AT)
        result = build_market_briefing("pre-market", ai_mode="off", **self.paths)
        self.assertEqual(result["sources"]["news"][0]["title"], "희토류 관련주 부각")
        self.assertIn("철강", result["theme_summary"]["theme_map"][0]["theme"])
        self.assertEqual(result["movers"]["gainers"][0]["change_pct"], 4)

    def test_ipo_calendar_listing_corrections_and_time_boundaries(self):
        self.db.put("market_calendar", "KR", {"calendar": {"today": {
            "date": "2025-01-03", "integrated": {"regularMarket": {"startTime": "2025-01-03T09:00:00+09:00"}}
        }}}, observed_at=AT)
        ipo = {"kind": "IPO", "label": "가상기업 공모 청약", "date": "2025-01-03", "time": "10:00"}
        listing = {"kind": "NEW_LISTING", "name": "가상기업", "date": "2025-01-06"}
        self.db.put("briefing_schedule", "KR", {"events": [
            ipo, ipo, listing, dict(ipo, date="bad"), dict(ipo, label="시간 오류", time="25:00"),
            dict(ipo, label="과거", date="2025-01-02"), dict(ipo, label="범위 밖", date="2025-01-11"),
            dict(ipo, label="취소", event_id="cancel"), dict(ipo, label="합성", synthetic=True),
            dict(ipo, label="미래 공지", published_at=(AT+timedelta(seconds=1)).isoformat()),
        ]}, observed_at=AT-timedelta(hours=2))
        self.db.put("briefing_schedule", "KR", dict(ipo, event_id="cancel", status="CANCELLED"), observed_at=AT)
        self.db.put("briefing_schedule", "KR", dict(ipo, label="뒤늦은 공지"), observed_at=AT+timedelta(seconds=1))
        result = build_market_briefing("pre-market", ai_mode="off", **self.paths)
        self.assertEqual(result["schedule"], [
            {"kind": "OPEN", "date": "2025-01-03", "label": "국내 증시 개장", "time": "09:00"},
            ipo, {"kind": "LISTING", "date": "2025-01-06", "label": "가상기업"},
        ])

    def test_rescheduled_outside_window_and_cancelled_natural_key_suppress_old_events(self):
        a = {"kind": "IPO", "date": "2025-01-05", "event_id": "A", "label": "변경된 청약"}
        b = {"kind": "LISTING", "date": "2025-01-06", "name": "취소된 상장"}
        self.db.put("briefing_schedule", "KR", {"events": [a, b]}, observed_at=AT-timedelta(hours=1))
        self.db.put("briefing_schedule", "KR", {"events": [dict(a, date="2025-03-01"),
                    dict(b, status="cancelled")]}, observed_at=AT)
        self.assertEqual(build_market_briefing("pre-market", ai_mode="off", **self.paths)["schedule"], [])
