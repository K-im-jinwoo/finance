from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.response import addinfourl
import subprocess

from stock_assistant.backtest import SWING_POLICY
from stock_assistant.market_briefing import (
    _commentary, _live_news, build_market_briefing, normalize_phase, publish_market_briefing,
)
from stock_assistant.models import OHLCV
from stock_assistant.news_cost import NewsApiBudget, NewsCostBlocked
from stock_assistant.providers.http import NetworkError
from stock_assistant.providers.news import NewsArticle, NewsPage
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

    def seed_changes(self, rates):
        with closing(sqlite3.connect(self.stock)) as db, db:
            for i, rate in enumerate(rates):
                symbol = f"{100001+i:06}"
                db.execute("INSERT INTO securities VALUES (?,?)", (symbol, json.dumps({"name": f"가상기업{i}"})))
                for day, price in (("2024-12-30", 10000), ("2025-01-02", 10000 + round(rate * 100))):
                    db.execute("INSERT INTO ohlcv VALUES(?,?,?,?)", (symbol, day, AS_OF.isoformat(),
                               json.dumps({"close": price, "volume": 100})))

    @staticmethod
    def response(summary):
        return {"headline": "시장 동향", "issues": [{"title": "시장", "detail": "관찰"}],
                "summary": summary, "checkpoints": ["발표 확인"]}

    def check_claim(self, text, accepted, *, phase="pre-market", **options):
        with self.subTest(text=text), patch("stock_assistant.market_briefing._hermes",
                                           return_value=self.response(text)):
            result = build_market_briefing(phase, **{**self.paths, "as_of": AS_OF,
                                           "ai_mode": "hermes", **options})
            self.assertEqual(result["generator"], "HERMES_AI" if accepted else "FALLBACK_EVIDENCE")
            if accepted:
                self.assertEqual(result["summary"], text)

    def seed_close(self, *, current=True, article=None):
        close = AS_OF.replace(hour=18, minute=10)
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.execute("INSERT INTO securities VALUES (?, ?)", ("005930", json.dumps({"name": "예시기업"})))
        if current:
            self.save_bar(1, 100, AS_OF-timedelta(hours=15))
            self.save_bar(0, 104, close)
        else:
            self.save_bar(4, 100, AS_OF-timedelta(days=3))
            self.save_bar(1, 104, AS_OF-timedelta(hours=15))
        if article:
            self.data.put("recent_archive_article", "005930", {"title": article,
                          "published_at": AS_OF.isoformat()}, observed_at=AS_OF)
        return {"phase": "close", "as_of": close}

    def test_close_comparison_is_not_a_historical_return(self):
        options = self.seed_close(current=False, article="예시기업 실적 발표")
        self.check_claim("전일보다 4% 상승 마감", False, **options)
        # Include the issuer so a missing-reference rejection cannot mask a date bug.
        self.check_claim("예시기업 전일보다 4% 상승 마감", False, **options)
        self.check_claim("예시기업 전일 일봉 4% 상승", True, **options)

    @patch("stock_assistant.market_briefing.datetime", wraps=datetime)
    @patch("stock_assistant.market_briefing._live_news")
    def test_partial_citation_cannot_drop_a_rebuttal_or_failed_rise(self, news, clock):
        close = self.seed_close()["as_of"]
        clock.now.return_value = close
        for title in ("예시기업 6% 상승 보도 사실과 달라", "예시기업 6% 상승설 일축",
                      "예시기업 6% 상승하지 못했다"):
            with self.subTest(title=title):
                news.return_value = [{"symbol": "005930", "name": "예시기업", "title": title,
                                      "summary": "", "published_at": AS_OF.isoformat(),
                                      "observed_at": close.isoformat()}]
                options = {"phase": "close", "as_of": None, "fetch_live_news": True}
                self.check_claim("기사에 따르면 예시기업 6% 상승", False, **options)
                self.check_claim("기사에 따르면 " + title, True, **options)

    def test_sma20_percentage_cannot_support_market_cap_threshold(self):
        options = self.seed_close()
        self.data.put("unified_report", "ALL", {"contract": "UNIFIED_RESEARCH_V1",
                      "as_of": AS_OF.isoformat(), "candidates": [],
                      "market_breadth": {"above_sma20": 5513, "total": 10000}}, observed_at=AS_OF)
        self.check_claim("시가총액 1조원 상회 비율 55.13%", False, **options)
        self.check_claim("20일선 상회 비율 55.13%", True, **options)

    def test_band_direction_after_kkaji_particle(self):
        options = self.seed_close()
        self.check_claim("예시기업 4%대까지 하락했다", False, **options)
        self.check_claim("예시기업 4%대까지 상승했다", True, **options)

    @patch("stock_assistant.market_briefing.collect_sectors", return_value={})
    @patch("stock_assistant.market_briefing.collect_kr_flow")
    @patch("stock_assistant.market_briefing.datetime", wraps=datetime)
    def test_failed_live_close_does_not_relabel_legacy_flow_for_next_close(self, clock, kr, sectors):
        stamp = AS_OF.replace(hour=15, minute=31)
        close = AS_OF.replace(hour=18, minute=10)
        later = close + timedelta(minutes=1)
        legacy = {"present": True, "session": "2025-01-03", "as_of": stamp.isoformat(),
                  "investor_flow": {"kospi": {"foreign": 123}},
                  "foreign_top_buys": [{"symbol": "005930", "name": "예시기업", "net_buy": 123}]}
        original = self.data.put("briefing_kr_flow", "KR", legacy, observed_at=stamp)
        kr.side_effect = [{"present": False}, {
            "present": True, "session": "2025-01-03", "as_of": later.isoformat(),
            "kospi": {"value": 3131, "change_pct": 0.4, "as_of": stamp.replace(minute=30).isoformat()}}]
        clock.now.return_value = close
        publish_market_briefing("close", live_feeds="auto", **self.paths)
        saved = self.data.latest("briefing_kr_flow", "KR", as_of=close)
        clock.now.return_value = later
        result = publish_market_briefing("close", live_feeds="auto", **self.paths)
        self.assertEqual(kr.call_count, 2)
        with self.subTest(stage="failed collection"):
            self.assertEqual(saved["input_id"], original)
            self.assertNotIn("phase", saved["payload"])
        with self.subTest(stage="next close"):
            overview = result["market_overview"]
            self.assertEqual(overview["kospi"]["value"], 3131)
            self.assertEqual(overview["investor_flow"], {})
            self.assertEqual(overview["foreign_top_buys"], [])
            self.assertEqual(self.data.latest("briefing_kr_flow", "KR", as_of=later)["payload"]["phase"], "CLOSE")


    def test_close_story_requires_explicit_prior_session_for_yesterday_rate(self):
        options = self.seed_close(current=False, article="예시기업 실적 발표")
        self.check_claim("예시기업 4% 상승 마감", False, **options)
        self.check_claim("전일 예시기업 4% 상승", True, **options)

    def test_citation_must_preserve_denial(self):
        options = self.seed_close(article="예시기업 6% 상승 사실무근")
        self.check_claim("기사에 따르면 예시기업 6% 상승", False, **options)
        self.check_claim("기사에 따르면 예시기업 6% 상승 사실무근", True, **options)

    def test_news_background_uses_actual_rate_but_explicit_quotes_need_article_support(self):
        options = self.seed_close(article="예시기업 베타 서비스 공개")
        background = "베타 서비스 공개가 보도된 가운데 예시기업은 "
        self.check_claim(background + "+4% 상승", True, **options)
        self.check_claim(background + "+6% 상승", False, **options)
        for phrase in ("기사에 따르면", "보도에 의하면", "언론에 따르면", "기사에서는", "보도에서는"):
            self.check_claim(f"{phrase} 예시기업 +4% 상승", False, **options)

    def test_quoted_company_names_do_not_turn_intervening_rates_into_news_quotes(self):
        options = self.seed_close(article="예시기업 베타 서비스 공개")
        evidence = build_market_briefing(**options, **self.paths)
        known = {"005930": {"symbol": "005930", "name": "예시기업", "change_pct": 4},
                 "000660": {"symbol": "000660", "name": "하이닉스", "change_pct": -1}}
        for quote in ("'", '"'):
            with self.subTest(quote=quote):
                text = f"베타 서비스 공개가 보도된 가운데 {quote}예시기업{quote}은 +4%, {quote}하이닉스{quote}는 -1%"
                result = _commentary(self.response(text), known, evidence)
                self.assertIsNotNone(result)
                self.assertEqual(result["summary"], text)

    def test_quoted_actual_rate_cannot_omit_article_denial(self):
        options = self.seed_close(article="예시기업 4% 상승 사실무근")
        self.check_claim("기사에는 “예시기업 4% 상승”이라고 적혔다", False, **options)

    def assert_followup_rate_rejected(self, text):
        evidence = build_market_briefing("intraday", as_of=AS_OF.replace(hour=12), **self.paths)
        known = {"005930": {"symbol": "005930", "name": "삼성전자", "change_pct": -2.93}}
        evidence["issue_followup"] = [{"symbol": "005930", "prev_pct": -2.26, "current_pct": -2.93,
                                       "prev_as_of": AS_OF.replace(minute=30).isoformat()}]
        failure = {}
        self.assertIsNone(_commentary(self.response(text), known, evidence, failure=failure))
        self.assertEqual(failure["reason"], "rate_mismatch")

    def test_later_followup_cannot_reuse_morning_rate_after_arrow(self):
        self.assert_followup_rate_rejected("삼성전자 장전 -2.26% → 장중 -2.93%, 후속은 아침과 같은 -2.26%")

    def test_evening_time_does_not_match_morning_rate(self):
        self.assert_followup_rate_rejected("삼성전자 18시 30분 -2.26%")

    def test_followup_rate_requires_matching_symbol_time_and_pre_market_context(self):
        evidence = build_market_briefing("intraday", as_of=AS_OF.replace(hour=12), **self.paths)
        known = {"005930": {"symbol": "005930", "name": "삼성전자", "change_pct": -2.93},
                 "000660": {"symbol": "000660", "name": "하이닉스", "change_pct": -1}}
        morning = {"symbol": "005930", "prev_pct": -2.26, "current_pct": -2.93,
                   "prev_as_of": AS_OF.replace(minute=30).isoformat()}

        def check(text, accepted, **overrides):
            with self.subTest(text=text, overrides=overrides):
                evidence["issue_followup"] = [{**morning, **overrides}]
                result = _commentary(self.response(text), known, evidence)
                self.assertEqual(result is not None, accepted)

        check("삼성전자는 장전 관측 -2.26% → 장중 후속 집계 -2.93%로 낙폭이 확대됐습니다.", True)
        check("아침 후속 자료에서 삼성전자는 정규장 개장 전인 08:30 KST에 -2.26%, 후속 값은 -2.93%였어요.", True)
        for label in ("장전", "프리마켓", "08:30", "8시 30분", "개장 전", "아침"):
            check(f"삼성전자 {label} -2.26%", True)
        for text in ("삼성전자 -2.26%", "하이닉스 장전 -2.26%", "삼성전자 장전 -2.26% → -2.26%",
                     "삼성전자 장전 -2.26%, 현재 -2.26%", "삼성전자 장중 -2.26%", "삼성전자 후속 -2.26%"):
            check(text, False)
        check("삼성전자 장전 -2.26%", False, prev_as_of=None)
        check("삼성전자 장전 -2.26%", False, prev_pct="-2.26")
        check("삼성전자 장전 -2%", True, prev_pct=-2)

    def test_uncited_headline_cannot_override_actual_close(self):
        options = self.seed_close(article="예시기업 6% 상승")
        self.check_claim("예시기업 6% 상승", False, **options)
        self.check_claim("예시기업 4% 상승", True, **options)
        self.check_claim("기사에 따르면 예시기업 6% 상승", True, **options)

    def test_sma_breadth_requires_aggregate_context_and_correct_side(self):
        options = self.seed_close()
        self.data.put("unified_report", "ALL", {"contract": "UNIFIED_RESEARCH_V1",
                      "as_of": AS_OF.isoformat(), "candidates": [],
                      "market_breadth": {"above_sma20": 5513, "total": 10000}}, observed_at=AS_OF)
        self.check_claim("예시기업 20일선 대비 55.13% 상승", False, **options)
        self.check_claim("20일선 하회 비율 55.13%", False, **options)
        self.check_claim("20일선 상회 비율 55.13%", True, **options)
        self.check_claim("20일선 하회 비율 44.87%", True, **options)

    def test_band_direction_after_particle(self):
        options = self.seed_close()
        for suffix in ("대의 하락률을 기록했다", "대 하락률", "대 약세", "대 급락"):
            self.check_claim("예시기업 4%" + suffix, False, **options)
        self.check_claim("예시기업 4%대의 상승률을 기록했다", True, **options)

    def test_comparison_word_does_not_turn_rounded_percent_into_a_band(self):
        # 4.80 rounds to 5 but belongs to the 4% band. '대비' must use rounding.
        self.seed_changes([4.8])
        self.check_claim("가상기업0 4%대 상승", True)
        for separator in ("", " "):
            self.check_claim(f"가상기업0 4%{separator}대비", False)
            self.check_claim(f"가상기업0 5%{separator}대비", True)

    def test_percentage_bands_are_half_open_signed_and_distinct_from_rounding(self):
        self.seed_changes([29, 29.98, 28.99, 30, -4, -4.99, -5, -3.99, 4, -29.5])
        for i in (0, 1, 2, 3, 9):
            self.check_claim(f"{100001+i} 29%대 상승", i in (0, 1))
        for i in (4, 5, 6, 7, 8):
            self.check_claim(f"{100001+i} 4%대 하락", i in (4, 5))
        for text, valid in (("100002 30% 상승", True), ("100002 29.9% 상승", False),
                            ("100006 4.99% 하락", True), ("100006 4.99% 상승", False)):
            self.check_claim(text, valid)

    def test_today_article_and_filing_do_not_authorize_prior_close_as_current(self):
        self.seed_changes([4, 7])
        for i, kind in enumerate(("recent_archive_article", "dart_filing")):
            self.data.put(kind, str(100001+i), {"title": "실적 발표", "published_at": AS_OF.isoformat()},
                          observed_at=AS_OF)
        self.check_claim("100001 오늘 4% 상승", False)
        self.check_claim("100002 오늘 7% 상승", False)
        result = build_market_briefing("pre-market", as_of=AS_OF, **self.paths)
        self.assertEqual(result["movers"]["session"], "2025-01-02")
        self.assertEqual([s["change_pct"] for s in result["movers"]["gainers"]], [7, 4])

    def test_distribution_and_report_ratios_require_their_own_metric(self):
        self.seed_changes([1, 2, 3, 4, -1, -2, 0])
        for (kind, symbol, contract), breadth in zip(REPORTS, (
                {"above_sma20": 5513, "total": 10000}, {"ratio_pct": 61.2, "total": 500})):
            self.data.put(kind, symbol, {"contract": contract, "as_of": AS_OF.isoformat(),
                          "market_breadth": breadth, "candidates": []}, observed_at=AS_OF)
        for claim in ("상승 종목 비중 약 57%", "하락 종목 비중 28.57%", "보합 종목 비중 14.3%",
                      "20일선 상회 비율 55.13%", "20일 이동평균 상회 비율 61.2%"):
            self.check_claim(claim, True)
        for claim in ("하락 종목 비중 57%", "상승 종목 비중 55.13%", "20일선 상회 비율 57%",
                      "20일선 상회 비율 55.15%", "100001 55.13% 상승", "영업이익률 28.57%"):
            self.check_claim(claim, False)

    def test_zero_denominator_cannot_support_a_percentage(self):
        self.data.put("swing_report", "ALL", {"contract": SWING_POLICY, "as_of": AS_OF.isoformat(),
                      "market_breadth": {"total": 0, "above_sma20": 0, "ratio_pct": 72}}, observed_at=AS_OF)
        self.check_claim("20일선 상회 비율 72%", False)

    @patch("stock_assistant.market_briefing.datetime", wraps=datetime)
    @patch("stock_assistant.market_briefing._live_news")
    def test_unassigned_news_can_be_quoted_but_cannot_set_stock_rates(self, news, clock):
        self.seed_changes([4])
        clock.now.return_value = AS_OF
        news.return_value = [{"symbol": "", "name": "시장", "title": "지니언스 1.55% 하락",
                              "summary": "가상기업0 8.12% 상승", "published_at": AS_OF.isoformat(),
                              "observed_at": AS_OF.isoformat()}]
        for text, valid in (("기사에 따르면 지니언스 1.55% 하락", True),
                            ("기사에 따르면 가상기업0 8.12% 상승", True),
                            ("기사에 따르면 지니언스 1.56% 하락", False),
                            ("기사에 따르면 지니언스 1.55% 상승", False),
                            ("100001 현재 8.12% 상승", False)):
            self.check_claim(text, valid, as_of=None, fetch_live_news=True)
        reply = self.response("기사에 따르면 가상기업0 8.12% 상승")
        reply["issues"][0]["stocks"] = [{"symbol": "100001", "change_pct": 8.12}]
        with patch("stock_assistant.market_briefing._hermes", return_value=reply):
            result = build_market_briefing("pre-market", fetch_live_news=True, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual(result["generator"], "HERMES_AI")
        self.assertEqual(result["issues"][0]["stocks"][0]["change_pct"], 4)
        self.assertTrue(all(row["change_pct"] is None for row in result["disclosures_news"]))

    def test_saved_news_diversity_survives_preselection_and_duplicate_titles(self):
        for n in range(25):
            self.data.put("recent_archive_article", "005930", {"title": f"반도체 소식 {n}",
                          "published_at": (AS_OF-timedelta(minutes=n)).isoformat()}, observed_at=AS_OF)
        for n in range(8):
            title = f"업종 뉴스 {n}"
            self.data.put("swing_news_snapshot", f"{200001+n:06}", {"articles": [
                {"title": title, "published_at": (AS_OF-timedelta(hours=1)).isoformat()},
                {"title": title, "published_at": (AS_OF-timedelta(hours=2)).isoformat()}]}, observed_at=AS_OF)
        news = build_market_briefing("pre-market", as_of=AS_OF, **self.paths)["sources"]["news"]
        self.assertEqual(len(news), 20)
        self.assertEqual(len({r["title"] for r in news}), 20)
        self.assertEqual({r["symbol"] for r in news}, {"005930", *(str(200001+i) for i in range(8))})
        self.assertIn("반도체 소식 0", [r["title"] for r in news])


    def run_processes(self, replies, **options):
        prompts = []
        def launch(command, **kwargs):
            prompts.append(Path(command[-1]).read_text(encoding="utf-8"))
            reply = replies[len(prompts)-1]
            proc = unittest.mock.Mock()
            proc.stdout = BytesIO(reply if isinstance(reply, bytes) else json.dumps(reply).encode())
            proc.wait.return_value = 0
            return proc

        with patch("stock_assistant.market_briefing.subprocess.Popen", side_effect=launch):
            result = build_market_briefing("intraday", **{**self.paths, "ai_mode": "hermes",
                                            "as_of": AS_OF, **options})
        return result, prompts

    def test_invalid_issues_are_dropped_whole_without_retrying_valid_commentary(self):
        self.seed_changes([4])
        reply = self.response("시장 요약")
        reply["issues"] = [
            {"title": "혼합", "detail": "제외 대상", "stocks": [{"symbol": "100001"}, {"symbol": "999999"}]},
            {"title": "시장", "detail": "관찰", "stocks": [{"symbol": "100001"}]},
            {"title": "수치 오류", "detail": "100001 +87% 상승"},
            {"title": "999999", "detail": "미등록"},
        ]
        with self.assertLogs("stock_assistant.market_briefing", level="INFO") as logs:
            result, prompts = self.run_processes([reply])
        self.assertEqual(len(prompts), 1)
        self.assertEqual(result["generator"], "HERMES_AI")
        self.assertEqual([issue["title"] for issue in result["issues"]], ["시장"])
        self.assertEqual(result["issues"][0]["stocks"][0]["symbol"], "100001")
        dropped = [r for r in logs.records if "commentary_issue_dropped" in r.getMessage()]
        self.assertEqual(len(dropped), 3)
        self.assertCountEqual([r.reason for r in dropped], ["unknown_symbol", "rate_mismatch", "unknown_symbol"])

    def test_summary_rebuilt_only_from_valid_content_when_missing_or_blank(self):
        self.seed_changes([4])
        for fields in ({}, {"summary": None}, {"summary": ""}, {"summary": "   "}):
            with self.subTest(fields=fields):
                reply = self.response(None)
                del reply["summary"]
                reply.update(fields)
                reply["issues"].insert(0, {"title": "제외 대상", "detail": "999999"})
                result, prompts = self.run_processes([reply])
                self.assertEqual(len(prompts), 1)
                self.assertEqual(result["generator"], "HERMES_AI")
                self.assertTrue(any(s in result["summary"] for s in ("시장 동향", "시장", "관찰")))
                self.assertNotIn("제외 대상", result["summary"])
                self.assertNotIn("999999", result["summary"])

    def test_valid_issue_cannot_rescue_invalid_global_fields(self):
        self.seed_changes([4])
        for key, value in (("headline", "999999"), ("checkpoints", ["999999"]),
                           ("highlights", ["시장", "999999", "뉴스"]), ("summary", "100001 +87% 상승")):
            with self.subTest(key=key):
                reply = {**self.response("시장 요약"), key: value}
                result, prompts = self.run_processes([reply] * 2)
                self.assertEqual(len(prompts), 2)
                self.assertEqual(result["generator"], "FALLBACK_EVIDENCE")

    def test_prompt_discourages_repeating_card_numbers_and_inventing_news(self):
        self.seed_changes([4])
        _, (prompt,) = self.run_processes([self.response("시장 요약")])
        for term in ("방향", "소수점", "근거 표기", "오늘 새로 나온 뉴스는 안 보여요",
                     "카드", "등락률", "시각", "거래대금", "반복", "시장 흐름", "관련주", "symbol"):
            self.assertIn(term, prompt)
        self.assertRegex(prompt, r"뉴스[^\n]*(?:지어내|만들어|추측|꾸며|추정)")

    def test_fractional_seconds_and_decimals_do_not_trigger_symbol_retry(self):
        self.seed_changes([4])
        summary = "08:35:43.144861 및 18:10:01.896990 기준 12.345678"
        result, prompts = self.run_processes([self.response(summary)])
        self.assertEqual(len(prompts), 1)
        self.assertEqual(result["generator"], "HERMES_AI")
        self.assertEqual(result["summary"], summary)

    def test_prompt_truncates_iso_time_without_changing_evidence(self):
        self.seed_changes([4])
        cutoff = AS_OF.replace(microsecond=896990)
        published = cutoff.replace(minute=35, microsecond=144861)
        self.data.put("recent_archive_article", "100001", {"title": "시장 소식",
                      "published_at": published.isoformat()}, observed_at=cutoff)
        result, (prompt,) = self.run_processes([self.response("시장 요약")], as_of=cutoff)
        cutoff_utc = cutoff.astimezone(timezone.utc)
        self.assertEqual(result["as_of"], cutoff_utc.isoformat())
        article = result["sources"]["news"][0]
        self.assertEqual(article["published_at"], published.isoformat())
        self.assertEqual(datetime.fromisoformat(article["observed_at"]), cutoff)
        for stamp in (cutoff_utc, published):
            self.assertIn(stamp.isoformat(timespec="seconds"), prompt)
            self.assertNotIn(stamp.isoformat(), prompt)

    def test_unknown_symbol_retries_once_and_still_rejects_unrepaired_codes(self):
        self.seed_changes([4])
        for text in ("999999", "(999999)", "삼성전자.999999"):
            with self.subTest(text=text):
                result, prompts = self.run_processes([self.response(text), self.response("시장 요약")])
                self.assertEqual(len(prompts), 2)
                self.assertIn("summary / unknown_symbol", prompts[1])
                self.assertEqual(result["generator"], "HERMES_AI")
                self.assertEqual(result["summary"], "시장 요약")
        result, prompts = self.run_processes([self.response("999999")] * 2)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(result["generator"], "FALLBACK_EVIDENCE")

    def test_retry_repairs_json_and_numeric_failures_without_refetching(self):
        self.seed_changes([4])
        for failure in (b"bad-json-private", self.response("private-reply 100001 87% 상승")):
            with self.subTest(failure=type(failure)), \
                    patch("stock_assistant.market_briefing._live_news", return_value=[]) as news, \
                    patch("stock_assistant.market_briefing.collect_kr_flow", return_value={}) as kr, \
                    patch("stock_assistant.market_briefing.collect_sectors", return_value={}) as sectors:
                result, prompts = self.run_processes([failure, self.response("시장 요약")],
                    as_of=None, fetch_live_news=True, live_feeds="auto")
                self.assertEqual(len(prompts), 2)
                self.assertEqual(result["generator"], "HERMES_AI")
                self.assertNotEqual(*prompts)
                self.assertIn("방향", prompts[0])
                self.assertIn("소수점", prompts[0])
                if isinstance(failure, dict):
                    self.assertIn("summary / rate_mismatch", prompts[1])
                for prompt in prompts:
                    self.assertIn("100001", prompt)
                    self.assertIn("가상기업0", prompt)
                self.assertNotIn("private-reply", prompts[1])
                self.assertNotIn("bad-json-private", prompts[1])
                news.assert_called_once()
                kr.assert_called_once()
                sectors.assert_called_once()

    def test_repeated_rejection_is_bounded_and_logged_without_raw_content(self):
        self.seed_changes([4])
        self.data.put("recent_archive_article", "005930", {"title": "private-story",
                      "published_at": AS_OF.isoformat()}, observed_at=AS_OF)
        with self.assertLogs("stock_assistant.market_briefing", level="DEBUG") as logs:
            result, prompts = self.run_processes([self.response("private-reply 100001 87% 상승")]*2)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(result["generator"], "FALLBACK_EVIDENCE")
        records = [str(vars(r)) + r.getMessage() for r in logs.records]
        for marker in ("private-story", "private-reply"):
            self.assertNotIn(marker, str(records))
        keys = ("phase", "field", "reason", "reference_type", "expected", "actual", "attempt", "elapsed_ms")
        failures = [r for r in records if all(k in r for k in keys)]
        self.assertEqual(len(failures), 2)
        for i, record in enumerate(failures, 1):
            self.assertRegex(record, rf"""attempt['"]?[:= ]+{i}\b""")
            self.assertIn("INTRADAY", record)
            self.assertIn("summary", record)
        self.assertNotIn("elapsed_ms", json.dumps(result))

    def test_authentication_error_on_stdout_is_not_retried(self):
        self.seed_changes([4])
        for reply in (b"401 Unauthorized", {"error": "authentication failed"},
                      {"status": 401, "message": "Unauthorized"}, {"status_code": 403},
                      {"code": "408"}, {"status": 504}, {"detail": "timed out"},
                      {"message": "invalid_api_key"}):
            with self.subTest(reply=reply):
                result, prompts = self.run_processes([reply, self.response("재시도 금지")])
                self.assertEqual(len(prompts), 1)
                self.assertEqual(result["generator"], "FALLBACK_EVIDENCE")

    def test_expired_total_budget_does_not_launch_a_second_process(self):
        self.seed_changes([4])
        elapsed = 0
        def finish(**kwargs):
            nonlocal elapsed
            elapsed = 200
            return 0
        with patch("stock_assistant.market_briefing.monotonic", side_effect=lambda: elapsed), \
                patch("stock_assistant.market_briefing.subprocess.Popen") as launch:
            launch.return_value.stdout = BytesIO(b"bad-json")
            launch.return_value.wait.side_effect = finish
            result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
        launch.assert_called_once()
        self.assertEqual(result["generator"], "FALLBACK_EVIDENCE")

    def test_discovery_queries_use_master_and_saved_issuers_with_one_reservation(self):
        self.seed_changes([9, 8, 7, 6, 5])
        names = {"200001": "동해제약", "200002": "서해조선", "200003": "한빛철강"}
        with closing(sqlite3.connect(self.stock)) as db, db:
            for symbol, name in names.items():
                db.execute("INSERT INTO securities VALUES (?,?)", (symbol, json.dumps({"name": name})))
        for symbol in ("200001", "200002"):
            self.data.put("recent_archive_article", symbol, {"title": names[symbol]+" 신규 계약",
                          "published_at": AS_OF.isoformat()}, observed_at=AS_OF)
        def page(*, query, start):
            self.assertEqual(start, 1)
            titles = {"특징주": ["한빛철강, 생산 확대", "한빛철강·동해제약 동반 강세"],
                      "관련주": ["공급망 관련주 강세"]}
            rows = tuple(NewsArticle(t, "https://example.invalid", AS_OF, AS_OF) for t in titles.get(query, []))
            return NewsPage(rows, len(rows), 1, 1, AS_OF)
        with patch("stock_assistant.market_briefing.datetime", wraps=datetime) as clock, \
                patch("stock_assistant.market_briefing.NewsApiBudget") as budget, \
                patch("stock_assistant.research_cli._credential", return_value="fixture"), \
                patch("stock_assistant.market_briefing.NaverNewsClient") as provider:
            clock.now.return_value = AS_OF
            budget.return_value.path.samefile.return_value = False
            client = provider.return_value
            client.archive_page.side_effect = page
            result = build_market_briefing("pre-market", fetch_live_news=True, **self.paths)
        self.assertEqual(provider.call_args.kwargs["budget_scope"], "BRIEFING")
        client.archive_batch.assert_called_once_with(8)
        self.assertEqual(client.method_calls[0], unittest.mock.call.archive_batch(8))
        self.assertCountEqual([c.kwargs["query"] for c in client.archive_page.call_args_list],
                              ["코스피", "코스닥", "특징주", "관련주", "가상기업0", "가상기업1", "동해제약", "서해조선"])
        articles = {r["title"]: (r["symbol"], r["name"]) for r in result["sources"]["news"]}
        self.assertEqual(articles["한빛철강, 생산 확대"], ("200003", "한빛철강"))
        self.assertEqual(articles["한빛철강·동해제약 동반 강세"][0], "")
        self.assertEqual(articles["공급망 관련주 강세"][0], "")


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

    def test_distribution_thresholds_upper_limits_and_news(self):
        stamp = AS_OF - timedelta(minutes=1)
        changes = (30, 30, 30, 29.5, 29.499, 10, 5, 1, 0, -1, -5, -10)
        with closing(sqlite3.connect(self.stock)) as db, db:
            for n, pct in enumerate(changes):
                symbol = f"{n:06}"
                db.execute("INSERT INTO securities VALUES (?, ?)", (symbol, json.dumps({"name": f"종목{n}"})))
                for day, close in (("2025-01-02", 100000), ("2025-01-03", round(100000 + pct * 1000))):
                    db.execute("INSERT INTO ohlcv VALUES (?, ?, ?, ?)",
                               (symbol, day, stamp.isoformat(), json.dumps({"close": close, "volume": 10})))
        self.data.put("dart_profile", "000000", {"main_business": "반도체 장비 제조"}, observed_at=stamp)
        self.data.put("dart_profile", "000000", {"main_business": "미래 정보"}, observed_at=AS_OF + timedelta(seconds=1))
        self.data.put("dart_filing", "000000", {"title": "수주 계약", "published_at": stamp.isoformat()}, observed_at=stamp)
        for i, keyword in enumerate(("로봇", "자동차", "반도체", "금융", "제약", "전력", "방산")):
            self.data.put("recent_archive_article", f"{i:06}", {
                "title": keyword + " 소식", "published_at": (stamp - timedelta(minutes=i+1)).isoformat(),
            }, observed_at=stamp)
        result = build_market_briefing("close", as_of=AS_OF, **self.paths)
        dist = result["distribution"]
        self.assertEqual([row["count"] for row in dist["buckets"]], [6, 1, 1, 1, 1, 1, 1])
        self.assertEqual((dist["up"], dist["flat"], dist["down"]), (8, 1, 3))
        self.assertEqual(dist["equal_weight_avg_pct"], round(sum(changes) / len(changes), 2))
        limits = result["upper_limits"]
        self.assertEqual(limits["count"], 4)
        self.assertEqual(limits["others"], ["종목3"])
        self.assertEqual(limits["leaders"][0]["reason"], "수주 계약")
        self.assertEqual(result["issues"][0]["stocks"][0]["description"], "반도체 장비 제조")
        self.assertEqual(len(result["news_keywords"]), 4)
        self.assertEqual(len(result["disclosures_news"]), 5)
        self.assertEqual(result["disclosures_news"][0]["kind"], "DISCLOSURE")
        self.assertEqual(result["disclosures_news"][1]["kind"], "NEWS")
        self.assertEqual(len(result["highlights"]), 3)

    def test_today_news_does_not_show_yesterday_returns_or_future_profiles(self):
        self.save_bar(4, 100, AS_OF - timedelta(days=3))
        self.save_bar(1, 110, AS_OF - timedelta(hours=15))
        self.data.put("dart_profile", "000012", {"business": "선박 엔진 제조"}, observed_at=AS_OF)
        self.data.put("dart_profile", "000012", {"business": "미래 사업",
                      "published_at": (AS_OF + timedelta(seconds=1)).isoformat()}, observed_at=AS_OF)
        self.data.put("dart_filing", "005930", {"title": "정정 공시",
                      "published_at": (AS_OF - timedelta(hours=1)).isoformat()}, observed_at=AS_OF)
        for n in range(6):
            self.data.put("recent_archive_article", "005930" if n else "000012", {
                "title": f"업종 소식 {n}", "published_at": (AS_OF - timedelta(minutes=n)).isoformat(),
            }, observed_at=AS_OF)
        self.data.put("recent_archive_article", "005930", {"synthetic": True, "title": "모의 뉴스",
                      "published_at": AS_OF.isoformat()}, observed_at=AS_OF)
        result = build_market_briefing("pre-market", as_of=AS_OF, **self.paths)
        self.assertEqual(result["disclosures_news"][-1]["kind"], "DISCLOSURE")
        self.assertTrue(all(r["change_pct"] is None for r in result["disclosures_news"]))
        self.assertEqual(result["issues"][1]["stocks"][0]["description"], "선박 엔진 제조")
        self.assertNotIn("모의 뉴스", result["summary"])
        self.assertEqual(result["distribution"]["equal_weight_avg_pct"], 10)

    @patch("stock_assistant.market_briefing._hermes")
    def test_today_story_issue_stocks_preserve_only_current_prices(self, hermes):
        self.save_bar(4, 100, AS_OF - timedelta(days=3))
        self.save_bar(1, 104, AS_OF - timedelta(hours=15))
        for kind, title in (("recent_archive_article", "실적 보도"), ("dart_filing", "실적 공시")):
            self.data.put(kind, "005930", {"title": title, "published_at": AS_OF.isoformat()}, observed_at=AS_OF)
        hermes.return_value = {"headline": "실적", "summary": "발표", "checkpoints": ["확인"],
                               "issues": [{"title": "실적 보도", "detail": "발표", "stocks": [{"symbol": "005930"}]}]}
        for phase in ("pre-market", "intraday", "close"):
            result = build_market_briefing(phase, as_of=AS_OF, **self.paths)
            self.assertEqual(result["issues"][0]["stocks"][0]["change_pct"], 4)
            self.assertEqual([r["stocks"][0]["change_pct"] for r in result["issues"][1:]], [None, None])
            ai = build_market_briefing(phase, as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
            self.assertEqual(ai["generator"], "HERMES_AI")
            self.assertIsNone(ai["issues"][0]["stocks"][0]["change_pct"])
        close = AS_OF.replace(hour=18)
        self.save_bar(0, 130, close)
        result = build_market_briefing("close", as_of=close, **self.paths)
        self.assertEqual([r["stocks"][0]["change_pct"] for r in result["issues"][1:]], [25, 25])

    def test_morning_and_calendar_are_kst_point_in_time(self):
        stamp = AS_OF - timedelta(minutes=1)
        self.data.put("market_calendar", "KR", {"calendar": {
            "today": {"date": "2025-01-03", "integrated": {"regularMarket": {"startTime": "2025-01-03T00:00:00Z"}}},
            "tomorrow": {"date": "2025-01-04", "integrated": None},
            "nextBusinessDay": {"date": "2025-01-06", "integrated": {"regularMarket": {}}}
        }}, observed_at=stamp)
        self.save_bar(4, 100, stamp)
        self.save_bar(1, 110, stamp)
        morning = publish_market_briefing("pre-market", as_of=AS_OF, **self.paths)
        self.assertEqual([e["kind"] for e in morning["schedule"]], ["OPEN", "HOLIDAY"])
        self.assertEqual(morning["schedule"][0]["time"], "09:00")
        self.assertIn("오늘 새로 나온 뉴스는 안 보여요", morning["highlights"])
        later = AS_OF + timedelta(hours=4)
        intraday = build_market_briefing("intraday", as_of=later, **self.paths)
        self.assertEqual(intraday["issue_followup"][0]["prev_pct"], 10)
        self.assertIsNone(intraday["issue_followup"][0]["current_pct"])
        self.save_bar(0, 121, later)
        self.assertEqual(build_market_briefing("close", as_of=later, **self.paths)["issue_followup"][0]["current_pct"], 10)
        self.assertEqual(build_market_briefing("close", as_of=later+timedelta(days=1), **self.paths)["issue_followup"], [])

    def test_naver_transport_refuses_redirects_before_forwarding_credentials(self):
        seen = []
        headers = {"X-Naver-Client-Id": "fixture-id", "X-Naver-Client-Secret": "fixture-secret"}

        def redirect(handler, request):
            seen.append(request.host)
            self.assertEqual(request.host, "news.example.invalid")
            self.assertTrue(all(request.get_header(k.capitalize()) == v for k, v in headers.items()))
            location = Message()
            location["Location"] = "https://untrusted.example.invalid/redirect"
            response = addinfourl(BytesIO(b""), location, request.full_url, status)
            response.msg = "Redirect"
            return response

        with patch("socket.socket.connect", side_effect=AssertionError("unexpected network")), \
                patch("urllib.request.HTTPSHandler.https_open", new=redirect), \
                patch("urllib.request.getproxies", return_value={}), \
                patch("stock_assistant.market_briefing.NewsApiBudget") as budget, \
                patch("stock_assistant.research_cli._credential", return_value="fixture"), \
                patch("stock_assistant.market_briefing.NaverNewsClient") as provider:
            budget.return_value.path = self.stock
            provider.return_value.archive_page.return_value = NewsPage((), 0, 1, 0, AS_OF)
            _live_news([], (self.research,))
            fetch = provider.call_args.kwargs["fetch_json"]
            for status in (300, 301, 302, 303, 304, 305, 307, 308, 399):
                seen.clear()
                with self.subTest(status=status), self.assertRaises((ValueError, NetworkError)):
                    fetch("https://news.example.invalid/search", headers=headers)
                self.assertEqual(seen, ["news.example.invalid"])

    def test_news_budget_separate_cooldown_shared_cost_and_page_cap(self):
        usage = self.stock.parent / "usage.db"
        NewsApiBudget.initialize(usage, at=AS_OF-timedelta(hours=2), used_today=1990, used_month=49990)
        budget = NewsApiBudget(usage, free_check=lambda: None)
        for scope in ("DEFAULT", "SWING", "BRIEFING"):
            budget.reserve(1, at=AS_OF, scope=scope)
        with self.assertRaisesRegex(NewsCostBlocked, "COOLDOWN"):
            budget.reserve(1, scope="BRIEFING", at=AS_OF)
        with self.assertRaisesRegex(NewsCostBlocked, "COST_LIMIT"):
            budget.reserve(8, scope="BRIEFING", at=AS_OF + timedelta(hours=1))
        leaders = [{"name": f"테스트기업{i}", "symbol": f"{i:06}"} for i in range(10)]
        article = NewsArticle("테스트기업0, 신제품 공개", "https://example.invalid", AS_OF, AS_OF)
        with patch("stock_assistant.market_briefing.NewsApiBudget", return_value=budget), \
                patch("stock_assistant.research_cli._credential", return_value="fixture"), \
                patch("stock_assistant.market_briefing.NaverNewsClient") as provider:
            client = provider.return_value
            client.archive_page.return_value = NewsPage((article,), 1, 1, 1, AS_OF)
            result = _live_news(leaders, (self.stock, self.research))
            self.assertEqual(provider.call_args.kwargs["budget_scope"], "BRIEFING")
            client.archive_batch.assert_called_once_with(8)
            self.assertEqual(client.archive_page.call_count, 8)
            self.assertEqual(result[0]["symbol"], "000000")
            client.archive_batch.side_effect = NewsCostBlocked("NEWS_REFRESH_COOLDOWN")
            self.assertEqual(_live_news(leaders, (self.stock, self.research)), [])
            self.assertEqual(client.archive_page.call_count, 8)
        with patch("stock_assistant.market_briefing._live_news") as fetch:
            build_market_briefing("close", as_of=AS_OF, fetch_live_news=True, **self.paths)
            fetch.assert_not_called()

    @patch("stock_assistant.market_briefing._hermes")
    def test_five_issues_and_guarded_highlights(self, hermes):
        self.save_bar(4, 100, AS_OF - timedelta(days=3))
        self.save_bar(1, 104, AS_OF - timedelta(hours=1))
        for text, expected in (("005930 +4%", "HERMES_AI"), ("999999", "FALLBACK_EVIDENCE"),
                               ("005930 +40%", "FALLBACK_EVIDENCE"), ("\ud800", "FALLBACK_EVIDENCE")):
            hermes.return_value = {"headline": "반등", "summary": "거래일 정리", "checkpoints": ["거래량 확인"],
                                   "highlights": [text, "일봉", "오늘 새로 나온 뉴스는 안 보여요"],
                                   "issues": [{"title": str(i), "detail": "일봉"} for i in range(5)]}
            result = build_market_briefing("close", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
            self.assertEqual(result["generator"], expected)
            self.assertEqual(len(result["highlights"]), 3)
            if expected == "HERMES_AI":
                self.assertEqual(len(result["issues"]), 5)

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
                popen.reset_mock()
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
                    if not isinstance(failure, bytes):
                        popen.assert_called_once()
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
        # Today's story needs a same-session close to support the positive price cases.
        close_at = AS_OF.replace(hour=18)
        self.save_bar(1, 100, AS_OF - timedelta(hours=15))
        self.save_bar(0, 104, close_at)
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.execute("INSERT INTO securities VALUES (?, ?)", ("005930", json.dumps({"name": "삼성전자"})))
        stamp = AS_OF - timedelta(hours=1)
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.execute("INSERT INTO securities VALUES (?, ?)", ("000660", json.dumps({"name": "하이닉스"})))
            for day, close in (("2025-01-02", 100), ("2025-01-03", 93)):
                db.execute("INSERT INTO ohlcv VALUES (?, ?, ?, ?)",
                           ("000660", day, close_at.isoformat(), json.dumps({"close": close, "volume": 100})))
        self.data.put("recent_archive_article", "005930", {
            "evidence": {"title": "삼성전자 실적 발표", "published_at": stamp.isoformat()},
            "description": "영업이익 35% 증가"}, observed_at=stamp)
        for text, accepted in (("999999가 급등", False), ("999999은 강세", False),
                               ("삼성전자, +80%", False), ("삼성전자 +4%, 하이닉스 -7%", True),
                               ("삼성전자 +4%, 하이닉스 +35%", False), ("005930은 +80%", False), ("삼성전자가 −4.0%", False),
                               ("삼성전자(005930)는 + 80.0 %", False), ("-80% 하락한 삼성전자", False),
                               ("005930은 +4.00%", True), ("삼성전자는 4% 상승", True),
                               ("삼성전자 영업이익 +35.0%", False), ("거래량 19999991주", True),
                               ("영업이익 35% 증가", False), ("기사에 따르면 영업이익 35% 증가", True),
                               ("삼성전자 실적 발표 후 주가 35% 상승", False),
                               ("삼성전자 실적 발표 후 주가 4% 상승", True),
                               ("삼성전자 실적 발표 후 35% 급등", False),
                               ("삼성전자 매출 발표로 35% 강세", False)):
            with self.subTest(text=text):
                hermes.return_value = {"headline": "시황", "summary": text, "checkpoints": ["확인"],
                                       "issues": [{"title": "시장", "detail": "일봉"}]}
                result = build_market_briefing("close", as_of=close_at, **dict(self.paths, ai_mode="hermes"))
                self.assertEqual(result["generator"], "HERMES_AI" if accepted else "FALLBACK_EVIDENCE")

    @patch("stock_assistant.market_briefing._hermes")
    def test_unsigned_declines_and_price_context_cannot_borrow_earnings_rates(self, hermes):
        close_at = AS_OF.replace(hour=18)
        self.save_bar(1, 100, AS_OF - timedelta(hours=15))
        self.save_bar(0, 104, close_at)
        self.data.put("recent_archive_article", "005930", {
            "title": "실적 발표", "description": "영업이익 +35% 증가", "published_at": AS_OF.isoformat(),
        }, observed_at=AS_OF)
        cases = [("4% 급락", False), ("실적 발표 후 전일 대비 +35%로 마감", False),
                 ("실적 발표 후 전일 대비 +4%로 마감", True), ("영업이익 +35% 증가", False)]
        # The article is the only source of 35%. It must be explicitly attributed.
        self.check_claim("기사에 따르면 영업이익 +35% 증가", True, phase="close", as_of=close_at)
        cases.extend((word + " 4%", False) for word in ("하락", "급락", "약세", "내리", "하한가"))
        cases.extend(("실적 발표 후 " + word + " +35%", False)
                     for word in ("전일", "마감", "종가", "장중", "프리마켓", "시간외"))
        for text, accepted in cases:
            with self.subTest(text=text):
                hermes.return_value = {"headline": "시황", "summary": "005930 " + text, "checkpoints": ["확인"],
                                       "issues": [{"title": "시장", "detail": "일봉"}]}
                result = build_market_briefing("close", as_of=close_at, **dict(self.paths, ai_mode="hermes"))
                self.assertEqual(result["generator"], "HERMES_AI" if accepted else "FALLBACK_EVIDENCE")

    @patch("stock_assistant.market_briefing._hermes")
    def test_index_theme_and_average_require_matching_rate_evidence(self, hermes):
        self.save_bar(4, 100, AS_OF - timedelta(days=3))
        self.save_bar(1, 104, AS_OF - timedelta(hours=15))
        self.data.put("dart_profile", "005930", {"industry": "원전"}, observed_at=AS_OF)
        self.data.put("briefing_kr_flow", "KR", {
            "present": True, "session": "2025-01-02", "as_of": AS_OF.isoformat(),
            "kospi": {"value": 2500, "change_pct": -1.23}}, observed_at=AS_OF)
        for line, valid in (("코스피 -1.23%", True), ("코스피 -1.2%", True), ("코스피 -1.30%", False),
                            ("코스피 1.23% 상승", False), ("KOSPI 1.23% 하락", True), ("코스닥 1%", False),
                            ("전 종목 평균 +4%", True), ("원전 +4%", True), ("원전 +5%", False),
                            ("근거 없는 +70%", False), ("005930 4% 하락", False), ("005930 +4.15%", False)):
            with self.subTest(line=line):
                hermes.return_value = {"headline": "시황", "summary": line, "checkpoints": ["확인"],
                                       "issues": [{"title": "시장", "detail": "일봉"}]}
                result = build_market_briefing("pre-market", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
                self.assertEqual(result["generator"], "HERMES_AI" if valid else "FALLBACK_EVIDENCE")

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
