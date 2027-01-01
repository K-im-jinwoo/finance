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
from stock_assistant.briefing_themes import expand_related, summarize_themes
from stock_assistant.market_briefing import (
    _commentary, _keywords, _live_news, _mentioned_symbols, _merge_news, build_market_briefing, normalize_phase,
    publish_market_briefing,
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
        self.themes = self.enterContext(patch("stock_assistant.market_briefing.collect_themes", return_value={}))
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

    def seed_theme_close(self):
        at = AS_OF.replace(hour=15, minute=46)
        with closing(sqlite3.connect(self.stock)) as db, db:
            for i, (name, rate) in enumerate(zip(("강원에너지", "바이넥스", "광진실업", "지니언스", "파수AI", "라온시큐어"),
                                                  (30, 29.99, 29.98, 15, 12, 9))):
                symbol = str(100001 + i)
                db.execute("INSERT INTO securities VALUES(?,?)",
                           (symbol, json.dumps({"name": name, "sector": "일반서비스"})))
                for day, close in (("2025-01-02", 10000), ("2025-01-03", 10000 + round(rate * 100))):
                    db.execute("INSERT INTO ohlcv VALUES(?,?,?,?)",
                               (symbol, day, at.isoformat(), json.dumps({"close": close, "volume": 100})))
        return at

    @patch("stock_assistant.market_briefing._hermes")
    def test_issue_stocks_require_direct_support_instead_of_sharing_a_limit_or_sector(self, hermes):
        at = self.seed_theme_close()
        self.data.put("dart_filing", "100001", {"title": "강원에너지 합병", "published_at": AS_OF.isoformat()},
                      observed_at=at)
        self.data.put("recent_archive_article", "100004", {
            "title": "지니언스·파수AI·라온시큐어 정보보안 동반 강세", "published_at": AS_OF.isoformat()}, observed_at=at)
        self.data.put("briefing_kr_flow", "KR", {"present": True, "session": "2025-01-03", "as_of": at.isoformat(),
                      "investor_flow": {"kosdaq": {"foreign": 100, "institution": -50}},
                      "institution_top_buys": [{"symbol": "100002", "name": "바이넥스", "net_buy": 75}],
                      "foreign_top_buys": [{"symbol": "100002", "name": "바이넥스", "net_buy": 100}]}, observed_at=at)
        def issue(title, *numbers):
            return {"title": title, "detail": "시장 흐름", "stocks": [{"symbol": str(100000+n)} for n in numbers]}
        hermes.return_value = dict(self.response("보안주 강세"), issues=[
            issue("강원에너지 합병", 1, 2, 3), issue("정보보안", 4, 5, 6, 2), issue("외국인 순매수", 1, 2, 3),
            issue("코스닥 상장사 강원에너지 합병", 1, 2), issue("기관 순매도 수급", 1, 2)])
        result = build_market_briefing("close", as_of=at, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual(result["generator"], "HERMES_AI")
        self.assertEqual([[s["name"] for s in item["stocks"]] for item in result["issues"]],
                         [["강원에너지"], ["지니언스", "파수AI", "라온시큐어"], ["강원에너지", "바이넥스"],
                          ["강원에너지"], ["강원에너지"]])
        self.assertEqual(result["issues"][1]["stocks"][1]["description"], "문서 보안")
        self.assertEqual(result["issues"][1]["stocks"][1]["sector"], "일반서비스")
        self.assertEqual(result["issues"][1]["stocks"][0]["themes"], ["정보보안", "네트워크 보안"])
        self.assertEqual(result["sources"]["news"][0]["symbols"], ["100004", "100005", "100006"])
        self.assertEqual(result["theme_summary"]["leading_themes"][0]["news_count"], 1)
        self.assertEqual(result["upper_limits"]["count"], 3)
        self.assertNotIn("after_hours", hermes.call_args.args[2])
        self.assertNotIn("data_status", hermes.call_args.args[2])

    def test_explicit_co_mention_can_link_unlike_businesses_but_not_a_chain(self):
        at = self.seed_theme_close()
        for symbol, codes in (("100001", ["100001", "100002"]), ("100002", ["100002", "100003"])):
            self.data.put("dart_filing", symbol, {"title": "공동 공시 " + symbol, "symbols": codes,
                          "published_at": AS_OF.isoformat()}, observed_at=at)
        reply = dict(self.response("공동 공시"), issues=[{"title": "공동 공시", "detail": "발표 내용",
                     "stocks": [{"symbol": s} for s in ("100001", "100002", "100003")]}])
        with patch("stock_assistant.market_briefing._hermes", return_value=reply):
            result = build_market_briefing("close", as_of=at, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual([s["symbol"] for s in result["issues"][0]["stocks"]], ["100001", "100002"])

    def test_issue_anchor_comes_from_title_detail_or_filing_and_survives_expansion(self):
        at = self.seed_theme_close()
        self.data.put("dart_filing", "100001", {"title": "전환합병 결정", "published_at": AS_OF.isoformat()},
                      observed_at=at)
        stocks = [{"symbol": s} for s in ("100004", "100001", "100002")]
        reply = dict(self.response("합병 공시"), issues=[
            dict(title="강원에너지 합병", detail="시장 흐름", stocks=stocks),
            dict(title="기업 소식", detail="강원에너지 합병", stocks=stocks),
            dict(title="전환합병 결정", detail="공시 내용", stocks=stocks),
            dict(title="강원에너지 합병", detail="발표 내용", stocks=stocks[:1]),
            dict(title="정보보안 강세", detail="동반주", stocks=stocks[::-1]),
        ])
        with patch("stock_assistant.market_briefing._hermes", return_value=reply):
            result = build_market_briefing("close", as_of=at, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual(result["generator"], "HERMES_AI")
        self.assertEqual([[s["name"] for s in issue["stocks"]] for issue in result["issues"]],
                         [["강원에너지"]] * 4 + [["지니언스", "파수AI", "라온시큐어"]])

        def add_unrelated(issues, universe, *args, map_only_themes=()):
            issues[0]["stocks"].append(universe["100003"])

        with patch("stock_assistant.market_briefing._hermes", return_value=reply), \
                patch("stock_assistant.market_briefing.expand_related", side_effect=add_unrelated) as expansion:
            result = build_market_briefing("close", as_of=at, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual(expansion.call_count, 5)
        self.assertEqual([[s["symbol"] for s in issue["stocks"]] for issue in result["issues"]],
                         [["100001"]] * 4 + [["100004"]])

    def test_issue_anchor_accepts_object_particles_in_title_and_detail(self):
        at = self.seed_theme_close()
        stocks = [dict(symbol=s) for s in ("100004", "100001", "100002")]
        reply = dict(self.response("합병"), issues=[
            dict(title="강원에너지를 둘러싼 합병", detail="기업 소식", stocks=stocks),
            dict(title="합병", detail="강원에너지를 둘러싼 합병", stocks=stocks),
            dict(title="광진실업을 인수", detail="기업 소식", stocks=stocks),
        ])
        with patch("stock_assistant.market_briefing._hermes", return_value=reply):
            result = build_market_briefing("close", as_of=at, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual([[s["name"] for s in issue["stocks"]] for issue in result["issues"]],
                         [["강원에너지"], ["강원에너지"], ["광진실업"]])
        self.assertEqual(_mentioned_symbols("신강원에너지를 인수", {"100001": "강원에너지"}), [])

    def test_short_catalogued_issuer_anchors_only_at_word_boundaries(self):
        known = {s: dict(symbol=s, name=name) for s, name in (
            ("100004", "지니언스"), ("000270", "기아"), ("100002", "바이넥스"), ("100099", "가상"))}
        stocks = [dict(symbol=s) for s in ("100004", "000270", "100002")]
        reply = dict(self.response("실적"), issues=[
            dict(title=t, detail="발표 내용", stocks=stocks)
            for t in ("기아 실적 발표", "[기아] 실적 발표", "신기아 실적 발표", "기아차 실적 발표", "가상 실적 발표")])
        result = _commentary(reply, known, self.commentary_evidence())
        self.assertEqual([[s["name"] for s in issue["stocks"]] for issue in result["issues"]],
                         [["기아"], ["기아"], ["지니언스"], ["지니언스"], ["지니언스"]])

    def test_background_index_move_does_not_add_buyers_to_company_issue(self):
        evidence = self.commentary_evidence()
        evidence["market_overview"]["foreign_top_buys"] = [dict(symbol="100002", net_buy=100)]
        known = {s: dict(symbol=s, name=n) for s, n in (("100001", "강원에너지"), ("100002", "바이넥스"))}
        stocks = [dict(symbol=s) for s in known]
        reply = dict(self.response("시장"), issues=[
            dict(title="강원에너지 합병", detail="코스피 상승에도 합병 불확실성", stocks=stocks),
            dict(title="강원에너지 합병", detail="외국인 순매수", stocks=stocks),
            dict(title="시장 동향", detail="코스피 상승", stocks=stocks),
            dict(title="코스피 상승과 강원에너지", detail="주요 종목", stocks=stocks),
        ])
        result = _commentary(reply, known, evidence)
        self.assertEqual([[s["symbol"] for s in issue["stocks"]] for issue in result["issues"]],
                         [["100001"]] + [["100001", "100002"]] * 3)

    def test_joint_headline_needs_a_shared_topic_beyond_market_sentiment(self):
        at = self.seed_theme_close()
        self.data.put("recent_archive_article", "100001", {
            "title": "강원에너지·바이넥스 실적 기대감", "published_at": AS_OF.isoformat()}, observed_at=at)
        stocks = [dict(symbol=s) for s in ("100001", "100002")]
        reply = dict(self.response("기업 동향"), issues=[
            dict(title="강원에너지 합병 기대감", detail="기업 소식", stocks=stocks),
            dict(title="강원에너지 실적 기대감", detail="기업 소식", stocks=stocks),
        ])
        with patch("stock_assistant.market_briefing._hermes", return_value=reply):
            result = build_market_briefing("close", as_of=at, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual(result["sources"]["news"][0]["symbols"], ["100001", "100002"])
        self.assertEqual([[s["symbol"] for s in issue["stocks"]] for issue in result["issues"]],
                         [["100001"], ["100001", "100002"]])

    def test_industrial_supply_and_unrelated_joint_articles_are_not_investor_evidence(self):
        at = self.seed_theme_close()
        self.data.put("briefing_kr_flow", "KR", {"present": True, "session": "2025-01-03", "as_of": at.isoformat(),
                      "foreign_top_buys": [{"symbol": "100002", "name": "바이넥스", "net_buy": 100}]}, observed_at=at)
        for title, stamp in (("강원에너지·바이넥스 합병 검토", AS_OF - timedelta(days=1)),
                             ("강원에너지·바이넥스 실적 발표", AS_OF)):
            self.data.put("recent_archive_article", "100001", {"title": title, "symbols": ["100001", "100002"],
                          "published_at": stamp.isoformat()}, observed_at=stamp)
        stocks = [dict(symbol=s) for s in ("100001", "100002")]
        reply = dict(self.response("시장"), issues=[
            dict(title="강원에너지 합병", detail="원재료 수급 불안", stocks=stocks),
            dict(title="강원에너지 합병", detail="거래소 발표", stocks=stocks),
            dict(title="강원에너지 실적 발표", detail="관련 기사", stocks=stocks),
            dict(title="외국인 수급", detail="상위 종목", stocks=stocks),
            dict(title="개인 수급", detail="상위 종목", stocks=stocks),
        ])
        with patch("stock_assistant.market_briefing._hermes", return_value=reply):
            result = build_market_briefing("close", as_of=at, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual(len(result["sources"]["news"]), 2)
        self.assertEqual([[s["symbol"] for s in issue["stocks"]] for issue in result["issues"]],
                         [["100001"], ["100001"], ["100001", "100002"], ["100001", "100002"], ["100001"]])

    def test_fallback_before_after_hours_uses_facts_and_keeps_coverage_out_of_text(self):
        at = self.seed_theme_close()
        self.data.put("briefing_kr_flow", "KR", {
            "present": True, "session": "2025-01-03", "as_of": at.isoformat(),
            "kospi": {"value": 2400, "change_pct": -1.25, "as_of": at.isoformat()},
            "investor_flow": {"kospi": {"foreign": 1200000000, "institution": -100000000},
                              "kosdaq": {"foreign": 500000000, "institution": -200000000}}}, observed_at=at)
        result = build_market_briefing("close", as_of=at, **self.paths)
        self.assertEqual(result["data_status"], dict(news_count=0, schedule_count=0, after_hours="PENDING",
                                                     distribution_present=True))
        self.assertFalse(result["after_hours"]["present"])
        self.assertIn("코스피 하락, 비교 종목은 상승 우세", result["headline"])
        self.assertNotIn(result["headline"], result["highlights"])
        body = json.dumps([result[k] for k in ("headline", "issues", "highlights", "summary")], ensure_ascii=False)
        self.assertNotRegex(body, "확인 불가|자료 없음|오늘 새로 나온 뉴스|시간외")
        for fact in ("코스피 -1.25%", "6종목 중 6종목(100.0%)", "외국인·기관 합산 순매수 14.0억 원",
                     "정보보안 평균 +12.00%", "네트워크 접근제어"):
            self.assertIn(fact, body)
        self.assertEqual([r["name"] for r in result["issues"][0]["stocks"]], ["지니언스", "파수AI", "라온시큐어"])
        self.assertEqual(build_market_briefing("close", as_of=at.replace(hour=18), **self.paths)
                         ["data_status"]["after_hours"], "UNAVAILABLE")
        with patch("stock_assistant.market_briefing._hermes", return_value=self.response("시간외 동향 확인 불가")):
            safe = build_market_briefing("close", as_of=at, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual(safe["generator"], "FALLBACK_EVIDENCE")
        self.assertNotIn("확인 불가", safe["summary"])

    def test_fallback_joins_a_matching_story_without_repeating_the_same_issue_or_asserting_a_cause(self):
        at = self.seed_theme_close()
        title = "지니언스·파수AI·라온시큐어, 정보보안 동반 강세"
        self.data.put("recent_archive_article", "100004", {"title": title, "published_at": AS_OF.isoformat()},
                      observed_at=at)
        result = build_market_briefing("close", as_of=at, **self.paths)
        issue, = result["issues"]
        self.assertEqual(len(issue["stocks"]), 3)
        self.assertIn("관련 보도 · " + title, issue["detail"])
        self.assertEqual(result["summary"].count(title), 1)

    def test_derived_ratios_flows_and_theme_rates_preserve_scope_direction_and_dates(self):
        at = self.seed_theme_close()
        evidence = build_market_briefing("close", as_of=at, **self.paths)
        evidence["distribution"].update(up=1607, flat=100, down=779)
        evidence["market_overview"].update(present=True, session="2025-01-03", kospi={"change_pct": 1.2},
            investor_flow={"kospi": {"foreign": 10**12, "institution": 200_000_000_000},
                           "kosdaq": {"foreign": 30_000_000_000, "institution": 4_500_000_000}})
        for accepted, claims in (
            (True, ["정보보안 평균 +12.00%", "정보보안 상승 비중 100%", "상승 비중 64.6%",
                    "전체 종목의 65%가 상승", "2,486종목 중 1,607종목(64.6%) 상승",
                    "코스피 +1.2%, 전체 종목의 65%가 상승", "외국인·기관 합산 순매수 1조 2,345억 원",
                    "외국인과 기관이 합산 12,345억원 순매수", "코스피 외국인·기관 합산 1.2조 원 순매수",
                    "코스피 외국인·기관 합산 순매수 1조 2천억 원",
                    "코스피, 외국인·기관 합산 1조 2,000억 순매수", "외국인·기관 합산 1,234,500,000,000원 순매수",
                    "코스닥 외국인·기관 합산 순매수 345억원"]),
            (False, ["정보보안 평균 +12% 하락", "정보보안 +13%", "정보보안 상승 비중 64.6%",
                     "상승 비중 65.1%", "전체 종목의 65% 하락", "2,486종목 중 1,606종목(64.6%) 상승",
                     "외국인·기관 합산 순매도 1조 2,345억원", "외국인·기관 합산 순매수 1조 2,346억원",
                     "외국인·기관 합산 순매수 1조 7천억 원", "외국인·기관 합산 순매수 1조 1억 2천만 원",
                     "코스닥 외국인·기관 합산 순매수 1.2조원", "외국인·기관 합산 -12,345억 원 순매수",
                     "코스피, 외국인·기관 합산 12,345억 순매수", "외국인·기관 합산 순매수 88억"]),
        ):
            for claim in claims:
                with self.subTest(claim=claim):
                    self.assertEqual(_commentary(self.response(claim), {}, evidence) is not None, accepted)
        evidence["theme_summary"]["session"] = evidence["market_overview"]["session"] = "2025-01-02"
        for claim in ("오늘 정보보안 평균 +12%", "오늘 정보보안 상승 비중 100%", "오늘 외국인·기관 합산 순매수 12,345억 원"):
            self.assertIsNone(_commentary(self.response(claim), {}, evidence))
        self.assertIsNotNone(_commentary(self.response("오늘 상승 비중 64.6%"), {}, evidence))
        del evidence["market_overview"]["investor_flow"]["kosdaq"]["institution"]
        self.assertIsNone(_commentary(self.response("코스닥 외국인·기관 합산 300억원 순매수"), {}, evidence))

    def commentary_evidence(self):
        evidence = build_market_briefing("close", as_of=AS_OF.replace(hour=18, minute=10), **self.paths)
        evidence["movers"]["session"] = "2025-01-03"
        evidence["distribution"] = dict(present=True, session="2025-01-03", up=1607, down=779, flat=100)
        evidence["theme_summary"] = dict(present=True, session="2025-01-03",
            leading_themes=[dict(theme="정보보안", avg_change_pct=-12, count=4, up_count=1, up_ratio_pct=25)])
        evidence["market_overview"] = dict(present=True, session="2025-01-03",
            kospi=dict(value=2530, change_pct=1.2), kosdaq=dict(value=990, change_pct=-1),
            investor_flow={"kosdaq": {"foreign": 300 * 10**8, "institution": -45 * 10**8, "retail": -255 * 10**8}})
        return evidence

    def assert_claims(self, evidence, accepted, rejected, known=None):
        for expected, claims in ((True, accepted), (False, rejected)):
            for text in claims:
                with self.subTest(text=text):
                    result = _commentary(self.response(text), known or {}, evidence)
                    self.assertEqual(result is not None, expected)
                    if expected:
                        self.assertEqual(result["summary"], text)

    def test_flow_claims_separate_net_joint_and_ordered_investor_directions(self):
        evidence = self.commentary_evidence()
        self.assert_claims(evidence, [
            "외국인·기관 합산 순매수 255억원", "외국인·기관 합산 순매수", "외국인 순매수, 기관 순매도",
            "외국인 300억원 순매수, 기관 45억원 순매도", "외국인·기관 각각 300억원 순매수, 45억원 순매도",
            "기관과 외국인은 각각 -45억, +300억", "외국인 300억원 순매수, 개인 255억원 순매도",
        ], [
            "외국인·기관 동반 순매수 255억원", "기관 순매수", "외국인·기관 동반 순매수",
            "외국인·기관 합산 순매도", "외국인·기관 각각 300억원, 45억원 순매수",
            "외국인·기관 각각 45억원 순매수, 300억원 순매도", "외국인·기관 각각 255억원 순매수",
            "외국인 순매도, 기관 순매수", "외국인·기관 합산 -255억원", "기관과 외국인은 각각 +45억, +300억",
        ])
        evidence["market_overview"]["investor_flow"]["kospi"] = {"foreign": 30 * 10**8, "institution": 10 * 10**8}
        self.assert_claims(evidence, [
            "코스닥 외국인 300억원 순매수, 기관 45억원 순매도",
            "코스닥 외국인 300억원 순매수, 코스피 기관 10억원 순매수",
            "코스피 외국인과 기관 동반 순매수 40억원", "코스피 외국인과 기관은 각각 30억, 10억원 순매수",
            "코스피에서는 외국인 순매수, 기관 순매수", "코스피·코스닥 외국인·기관 합산 295억원 순매수",
        ], [
            "코스닥 외국인 300억원 순매수, 기관 35억원 순매도", "코스닥 외국인 순매수, 기관 순매수",
            "코스피 외국인과 기관 각각 10억, 30억원 순매수", "코스피 외국인과 기관 동반 순매도",
        ])

    def test_numeric_claims_must_match_the_dated_evidence_section(self):
        evidence = self.commentary_evidence()
        evidence["theme_summary"]["session"] = evidence["market_overview"]["session"] = "2025-01-02"
        self.assert_claims(evidence, [
            "2025-01-02 정보보안 평균 -12%", "1월 2일 코스닥 외국인·기관 합산 순매수 255억원",
            "2025년 1월 2일 정보보안 상승 비중 25%", "2025-01-02 코스피 +1.2%",
        ], [
            "2025-01-03 정보보안 평균 -12%", "1월 3일 코스닥 외국인·기관 합산 순매수 255억원",
            "2025-01-03 외국인·기관 합산 순매수 255억", "2025-01-03 정보보안 상승 비중 25%",
            "2025.01.03 코스피 +1.2%", "2025-01-02 상승 비중 64.6%", "1월 3일 코스닥 기관 순매도",
        ])

    def test_theme_breadth_inherits_the_previous_subject_until_a_market_reset(self):
        evidence = self.commentary_evidence()
        self.assert_claims(evidence, [
            "정보보안 평균 -12%, 상승 비중 25%", "정보보안 4종목 중 1종목(25%) 상승",
            "정보보안 평균 -12%, 4종목 중 1종목 상승", "정보보안 평균 -12%, 전체 종목의 65%가 상승",
            "정보보안 평균 -12%, 시장 전체 상승 비중 64.6%", "상승 비중 64.6%, 정보보안 상승 비중 25%",
            "정보보안 평균 -12%. 상승 비중 64.6%",
        ], [
            "정보보안 평균 -12%, 상승 비중 64.6%", "정보보안 4종목 중 2종목(25%) 상승",
            "정보보안 5종목 중 1종목(25%) 상승", "정보보안 4종목 중 1종목(64.6%) 상승",
            "정보보안 평균 -12%, 시장 전체 상승 비중 25%", "정보보안 평균 -12%, 4종목 중 2종목 상승",
        ])

    def test_issue_detail_inherits_title_theme_until_subject_changes(self):
        evidence = self.commentary_evidence()
        evidence["theme_summary"]["leading_themes"].append(
            dict(theme="반도체", avg_change_pct=3, count=5, up_count=3, up_ratio_pct=60))
        details = ["상승 비중 64.6%", "상승 비중 25%", "4종목 중 1종목 상승",
                   "반도체 상승 비중 60%", "시장 전체 상승 비중 64.6%"]
        reply = dict(self.response("테마"), issues=[dict(title="정보보안 평균 -12%", detail=d) for d in details])
        result = _commentary(reply, {}, evidence)
        self.assertEqual([issue["detail"] for issue in result["issues"]], details[1:])

    def test_issue_detail_inherits_title_market_until_explicit_flow_switch(self):
        evidence = self.commentary_evidence()
        evidence["market_overview"]["investor_flow"]["kospi"] = {"institution": 2000 * 10**8}
        details = ["기관 순매수", "기관 45억원 순매도", "코스피 기관 2,000억원 순매수",
                   "기관 순매도, 전체 시장 기관 1,955억원 순매수", "기관 순매도, 코스피 기관 순매수"]
        reply = dict(self.response("수급"), issues=[dict(title="코스닥 수급", detail=d) for d in details])
        result = _commentary(reply, {}, evidence)
        self.assertEqual([issue["detail"] for issue in result["issues"]], details[1:])

    def test_issue_title_date_applies_to_flows_and_ratios_unless_detail_redates(self):
        evidence = self.commentary_evidence()
        for subject, detail in (("코스닥 수급", "기관 45억원 순매도"), ("정보보안", "상승 비중 25%"),
                                ("시장", "상승 비중 64.6%"), ("시장", "코스피 +1.2%")):
            with self.subTest(subject=subject, detail=detail):
                reply = dict(self.response("시장"), issues=[
                    dict(title="2025-01-02 " + subject, detail=detail),
                    dict(title="1월 3일 " + subject, detail=detail),
                    dict(title="2025-01-02 " + subject, detail="2025-01-03 " + detail),
                ])
                result = _commentary(reply, {}, evidence)
                self.assertEqual(result["issues"], [dict(i, stocks=[]) for i in reply["issues"][1:]])

    def test_index_and_stock_rates_override_unmarked_map_labels_only(self):
        evidence = self.commentary_evidence()
        known = {"005930": dict(symbol="005930", name="삼성전자", change_pct=2)}
        labels = ("코스피", "삼성전자")
        evidence["theme_summary"]["leading_themes"] = [
            dict(theme=label, avg_change_pct=-7, count=3, up_count=0, up_ratio_pct=0) for label in labels]
        evidence["theme_summary"]["sector_map"] = [
            dict(theme=label, avg_change_pct=5, count=4, up_count=4, up_ratio_pct=100) for label in labels]
        for label, rate in zip(labels, ("+1.2%", "+2%")):
            self.assert_claims(evidence, [
                f"{label} {rate}", f"{label} 테마 평균 -7%", f"{label} 업종 평균 +5%",
                f"KRX {label} +5%", f"{label} 섹터 평균 +5%",
            ], [
                f"{label} -7%", f"{label} +5%", f"{label} 테마 평균 {rate}",
                f"{label} 업종 평균 {rate}", f"{label} 섹터 평균 -7%",
            ], known)

    def test_same_named_sector_and_investment_theme_use_distinct_rates_counts_and_ratios(self):
        evidence = self.commentary_evidence()
        evidence["theme_summary"]["sector_map"] = [
            dict(theme="정보보안", avg_change_pct=3, count=20, up_count=12, up_ratio_pct=60)]
        self.assert_claims(evidence, [
            "정보보안 테마 평균 -12%", "정보보안 업종 평균 +3%", "KRX 업종 정보보안 +3%",
            "정보보안 업종 평균 +3%, 상승 비중 60%", "정보보안 테마 평균 -12%, 상승 비중 25%",
            "정보보안 업종 20종목 중 12종목(60%) 상승", "정보보안 테마 평균 -12%, 정보보안 업종 평균 +3%",
        ], [
            "정보보안 테마 평균 +3%", "정보보안 업종 평균 -12%", "KRX 업종 정보보안 -12%",
            "정보보안 업종 상승 비중 25%", "정보보안 테마 상승 비중 60%",
            "정보보안 업종 4종목 중 1종목(25%) 상승",
        ])

    def test_plain_breadth_counts_index_points_and_direction_synonyms_require_evidence(self):
        evidence = self.commentary_evidence()
        known = {"005930": dict(symbol="005930", name="삼성전자", change_pct=2),
                 "000660": dict(symbol="000660", name="하이닉스", change_pct=-2)}
        self.assert_claims(evidence, [
            "2,486종목 중 1,607종목 상승", "2,486종목 중 779종목이 하락", "100종목 보합",
            "2,486종목 중 상승 1,607종목", "상승 1,607종목, 하락 779종목, 보합 100종목",
            "코스피 2,530포인트로 마감", "코스피 30포인트 상승", "코스닥 10포인트 하락",
            "삼성전자 2% 뛰었다", "하이닉스 2% 떨어졌다", "하이닉스 2% 밀렸다",
        ], [
            "2,486종목 중 9,999종목 상승", "2,480종목 중 1,607종목 상승", "2,486종목 중 1,607종목이 하락",
            "2,486종목 중 상승 9,999종목", "상승 1,607종목, 하락 777종목", "상승 1,604종목",
            "101종목 보합", "코스피 9,999포인트 상승", "코스피 2,530포인트 상승", "코스피 30포인트 하락",
            "코스닥 999포인트로 마감", "코스닥 10포인트 상승", "삼성전자 2% 떨어졌다", "삼성전자 2% 빠졌다",
            "삼성전자 2% 밀렸다", "삼성전자 2% 떨어지는 중", "삼성전자 2% 빠지며", "삼성전자 2% 밀리며",
            "하이닉스 2% 뛰었다", "하이닉스 2% 치솟았다",
        ], known)

    def test_breadth_counts_allow_the_korean_counter_without_bypassing_validation(self):
        self.assert_claims(self.commentary_evidence(), [
            "2,486개 종목 중 1,607개 종목 상승", "2,486개종목 중 하락 779개 종목",
            "2,486개 종목 중 1,607개 종목(64.6%) 상승",
        ], [
            "2,486개 종목 중 9,999개 종목 상승", "2,480개 종목 중 1,607종목 상승", "하락 778개 종목",
            "2,486개 종목 중 1,607개 종목(25%) 상승",
        ])

    def test_snapshot_counts_use_only_the_named_session(self):
        evidence = self.commentary_evidence()
        evidence["after_hours"] = dict(present=True, count=30, up_count=8, down_count=20)
        evidence["pre_market"] = dict(present=True, count=12, up_count=9, down_count=3)
        evidence["intraday_snapshot"] = dict(present=True, count=18, up_count=7, down_count=10)
        self.assert_claims(evidence, [
            "시간외 30종목 중 8종목 상승", "시간외 30개 종목 중 8개 종목(26.7%) 상승", "시간외 2종목 보합",
            "프리마켓 12종목 중 9종목 상승", "장전 하락 3개 종목", "12:00 18종목 중 10종목 하락",
            "장전 12종목 중 9종목 상승 마감", "시간외 상승 8종목, 하락 20종목",
        ], [
            "시간외 2,486종목 중 1,607종목 상승", "시간외 30종목 중 9종목 상승", "장전 30종목 중 8종목 상승",
            "프리마켓 하락 779개 종목", "12:00 2,486종목 중 779종목 하락", "시간외 30종목 중 8종목(64.6%) 상승",
        ])
        evidence["pre_market"]["as_of"] = (AS_OF - timedelta(days=1)).isoformat()
        self.assert_claims(evidence, [], ["장전 12종목 중 9종목 상승"])
        evidence["pre_market"] = dict(present=False)
        self.assert_claims(evidence, [], ["장전 2,486종목 중 1,607종목 상승"])

    def test_index_return_before_comma_does_not_scope_following_market_counts(self):
        self.assert_claims(self.commentary_evidence(), [
            "코스피 +1.2%, 2,486종목 중 1,607종목(64.6%) 상승",
            "코스피 +1.2%, 2,486개 종목 중 1,607개 종목 상승",
        ], [
            "코스피 +1.2%, 2,486종목 중 1,606종목(64.6%) 상승",
            "코스피 +1.2%, 2,486종목 중 1,607종목(25%) 상승", "코스피 2,486종목 중 1,607종목 상승",
        ])

    def test_session_specific_returns_and_issue_badges_never_borrow_the_regular_close(self):
        evidence = self.commentary_evidence()
        known = {"005930": dict(symbol="005930", name="삼성전자", change_pct=2),
                 "000660": dict(symbol="000660", name="하이닉스", change_pct=1)}
        for key, hour, minute, pct in (("pre_market", 8, 30, -3), ("after_hours", 18, 0, 5)):
            evidence[key] = dict(present=True, as_of=AS_OF.replace(hour=hour, minute=minute).isoformat(),
                                 leaders=[dict(known["005930"], change_pct=pct)])
        self.assert_claims(evidence, [
            "시간외 삼성전자 +5%", "삼성전자 종가 +2%", "장전 삼성전자 -3%", "정규장 삼성전자 +2%",
            "삼성전자 장전 -3% → 정규장 +2% → 시간외 +5%", "2025-01-03 시간외 삼성전자 +5%",
        ], [
            "시간외 삼성전자 +2%", "삼성전자 정규장 +5%", "삼성전자 장전 +2%",
            "시간외 하이닉스 +1%", "장전 하이닉스 +1%", "2025-01-02 시간외 삼성전자 +5%",
            "2025-01-02 삼성전자 +2%", "시간외 삼성전자 +5%, 하이닉스 +1%",
            "시간외 정보보안 평균 -12%", "장전 코스피 +1.2%", "시간외 상승 비중 64.6%",
        ], known)
        reply = dict(self.response("요약"), issues=[
            dict(title=title, detail="삼성전자 " + detail, stocks=[dict(symbol="005930")])
            for title, detail in (("시간외", "+2%"), ("시간외", "+5%"), ("정규장", "+2%"), ("장전", "-3%"))])
        result = _commentary(reply, known, evidence)
        self.assertIsNotNone(result)
        self.assertEqual([(r["title"], r["stocks"][0]["change_pct"]) for r in result["issues"]],
                         [("시간외", 5), ("정규장", 2), ("장전", -3)])

    def test_trailing_session_labels_apply_to_the_same_rate_and_badge(self):
        evidence = self.commentary_evidence()
        stock = dict(symbol="005930", name="삼성전자", change_pct=2)
        known = {"005930": stock}
        evidence["after_hours"] = dict(present=True, leaders=[dict(stock, change_pct=5)])
        evidence["pre_market"] = dict(present=True, leaders=[dict(stock, change_pct=-3)])
        self.assert_claims(evidence, [
            "삼성전자 +5%로 시간외 마감", "삼성전자 -3%로 프리마켓 마감", "삼성전자 -3% 장전",
            "삼성전자 +2%, 시간외 삼성전자 +5%", "삼성전자 +5%로 시간외 마감, 정규장 삼성전자 +2%",
        ], [
            "삼성전자 +2%로 시간외 마감", "삼성전자 +2%로 프리마켓 마감", "삼성전자 +2% 장전",
            "삼성전자 +5%로 시간외 마감, 정규장 삼성전자 +5%",
        ], known)
        reply = dict(self.response("시장"), issues=[
            dict(title="삼성전자", detail="삼성전자 " + text, stocks=[dict(symbol="005930")])
            for text in ("+5%로 시간외 마감", "-3%로 장전 마감", "+2%로 시간외 마감")])
        result = _commentary(reply, known, evidence)
        self.assertEqual([issue["stocks"][0]["change_pct"] for issue in result["issues"]], [5, -3])

    def test_transition_words_keep_the_later_session_off_the_first_return(self):
        evidence = self.commentary_evidence()
        stock = dict(symbol="005930", name="삼성전자", change_pct=2)
        other = dict(symbol="000660", name="하이닉스", change_pct=1)
        evidence["after_hours"] = dict(present=True, leaders=[dict(stock, change_pct=5), dict(other, change_pct=5)])
        self.assert_claims(evidence, [
            "삼성전자 정규장 +2% 이후 시간외 +5%", "삼성전자 정규장 +2%에 이어 시간외 +5%",
            "삼성전자 정규장 +2% 뒤 시간외 +5%", "삼성전자 정규장 +2% 하이닉스 +5%로 시간외 마감",
        ], [
            "삼성전자 정규장 +5% 이후 시간외 +5%", "삼성전자 정규장 +2% 이후 시간외 +2%",
            "삼성전자 정규장 +2% 하이닉스 +1%로 시간외 마감",
        ], {"005930": stock, "000660": other})

    def test_current_in_after_hours_issue_keeps_snapshot_rates_and_counts(self):
        evidence = self.commentary_evidence()
        stock = dict(symbol="005930", name="삼성전자", change_pct=2)
        evidence["after_hours"] = dict(present=True, count=30, up_count=8, down_count=20,
                                       leaders=[dict(stock, change_pct=5)])
        details = ["현재 삼성전자 +5%", "현재 30종목 중 8종목(26.7%) 상승", "현재 정규장 삼성전자 +2%",
                   "현재 삼성전자 +2%", "현재 2,486종목 중 1,607종목 상승"]
        reply = dict(self.response("시장"), issues=[
            dict(title="시간외", detail=d, stocks=[dict(symbol="005930")]) for d in details])
        result = _commentary(reply, {"005930": stock}, evidence)
        self.assertEqual([(i["detail"], i["stocks"][0]["change_pct"]) for i in result["issues"]],
                         list(zip(details[:3], [5, 5, 2])))

    def test_pre_market_prior_daily_issue_badge_keeps_the_previous_close(self):
        self.save_bar(4, 10000, AS_OF - timedelta(days=3))
        self.save_bar(1, 10200, AS_OF - timedelta(hours=15))
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.execute("INSERT INTO securities VALUES (?,?)", ("005930", json.dumps({"name": "삼성전자"})))

        def observe(snapshot, db):
            snapshot._add("005930", 10710, snapshot.target, AS_OF)

        reply = dict(self.response("시장"), issues=[
            dict(title=title, detail=detail, stocks=[dict(symbol="005930")]) for title, detail in (
                ("시장", "전일 삼성전자 +2%"), ("전일 삼성전자 +2%", "일봉 기준"), ("전일 일봉", "삼성전자 +2%"),
                ("시장", "전일 삼성전자 +5%"), ("장전", "삼성전자 전일 대비 +5%"))])
        with patch("stock_assistant.market_briefing.SessionPrices.read_stock", autospec=True, side_effect=observe), \
                patch("stock_assistant.market_briefing._hermes", return_value=reply):
            result = build_market_briefing("pre-market", as_of=AS_OF, **dict(self.paths, ai_mode="hermes"))
        self.assertEqual(result["generator"], "HERMES_AI")
        self.assertEqual([(i["detail"], i["stocks"][0]["change_pct"]) for i in result["issues"]], [
            ("전일 삼성전자 +2%", 2), ("일봉 기준", 2), ("삼성전자 +2%", 2), ("삼성전자 전일 대비 +5%", 5)])
        self.assertEqual(result["pre_market"]["tracked"][0]["change_pct"], 5)

    def test_year_end_calendar_includes_confirmed_next_open_and_ignores_future_revisions(self):
        at = datetime.fromisoformat("2025-12-30T15:46:00+09:00")
        def calendar(when):
            return {"calendar": {"tomorrow": {"date": "2025-12-31", "integrated": None},
                    "nextBusinessDay": {"date": "2026-01-02", "integrated": {"regularMarket": {"startTime": when}}}}}
        self.data.put("market_calendar", "KR", calendar("2026-01-02T01:00:00Z"), observed_at=at)
        self.data.put("market_calendar", "KR", calendar("2026-01-02T00:00:00Z"), observed_at=at+timedelta(seconds=1))
        result = build_market_briefing("close", as_of=at, **self.paths)
        self.assertEqual(result["schedule"], [{"date": "2025-12-31", "label": "국내 증시 휴장", "kind": "HOLIDAY"},
                         {"date": "2026-01-02", "time": "10:00", "label": "국내 증시 개장", "kind": "OPEN"}])
        self.assertEqual(result["data_status"]["schedule_count"], 2)

    def test_next_session_is_not_superseded_by_old_calendars_or_crowded_out_by_listings(self):
        at = datetime.fromisoformat("2025-01-06T15:46:00+09:00")
        self.data.put("market_calendar", "KR", {"calendar": {"nextBusinessDay": {"date": "2025-01-08"}}},
                      observed_at=at - timedelta(hours=1))
        tomorrow = {"date": "2025-01-07", "integrated": {"regularMarket": {"startTime": "2025-01-07T00:00:00Z"}}}
        self.data.put("market_calendar", "KR", {"calendar": {"tomorrow": tomorrow, "nextBusinessDay": tomorrow}},
                      observed_at=at)
        self.data.put("briefing_schedule", "ALL", {"events": [
            {"date": "2025-01-06", "kind": "LISTING", "name": f"신규기업{i}"} for i in range(33)]}, observed_at=at)
        result = build_market_briefing("close", as_of=at, **self.paths)
        self.assertEqual(len(result["schedule"]), 32)
        self.assertEqual(result["schedule"][-1], {"date": "2025-01-07", "kind": "OPEN",
                                                  "label": "국내 증시 개장", "time": "09:00"})
        self.assertEqual(result["data_status"]["schedule_count"], 1)

    def test_corrected_next_business_day_suppresses_an_older_tomorrow_open(self):
        at = datetime.fromisoformat("2025-01-06T15:46:00+09:00")
        old = {"date": "2025-01-07", "integrated": {"regularMarket": {"startTime": "2025-01-07T00:00:00Z"}}}
        self.data.put("market_calendar", "KR", {"calendar": {"tomorrow": old, "nextBusinessDay": old}},
                      observed_at=at - timedelta(hours=1))
        self.data.put("market_calendar", "KR", {"calendar": {"nextBusinessDay": {"date": "2025-01-08"}}},
                      observed_at=at)
        result = build_market_briefing("close", as_of=at, **self.paths)
        self.assertEqual(result["schedule"], [{"date": "2025-01-08", "kind": "OPEN", "label": "국내 증시 개장"}])
        self.assertEqual(result["data_status"]["schedule_count"], 1)

    def test_curated_short_issuers_support_list_particles_and_exact_alias_boundaries(self):
        names = {"000001": "기아", "000002": "현대차", "000003": "파수AI", "000004": "지니언스",
                 "000005": "라온시큐어", "000006": "공급"}
        for sep in ("와 ", "랑 ", ", ", "·", "ㆍ"):
            with self.subTest(sep=sep):
                self.assertEqual(_mentioned_symbols("기아" + sep + "현대차 동반 상승", names), ["000001", "000002"])
        self.assertEqual(_mentioned_symbols("지니언스와 파수, 라온시큐어", names), ["000004", "000003", "000005"])
        self.assertEqual(_mentioned_symbols("파수와 지니언스", names), ["000003", "000004"])
        self.assertEqual(_mentioned_symbols("기아와 빈곤 문제", names), [])
        self.assertEqual(_mentioned_symbols("기아차량·파수꾼과 공급·현대차", names), ["000002"])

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
        self.enterContext(patch("stock_assistant.market_briefing.collect_krx_market_prices", return_value={}))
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

    @patch("stock_assistant.market_briefing.collect_krx_market_prices", return_value={})
    def test_retry_repairs_json_and_numeric_failures_without_refetching(self, krx):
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

    def seed_market(self, count=2):
        excluded = ("ETF", "LEVERAGED_ETF", "INVERSE_ETF", "FUND", "PREFERRED", "SPAC", "OTHER")
        rates = [1] * count + [30] * len(excluded)
        self.seed_changes(rates)
        rows = {}
        with closing(sqlite3.connect(self.stock)) as db, db:
            for i in range(len(rates)):
                symbol = str(100001 + i)
                market = "KOSPI" if i < count // 2 else "KOSDAQ"
                asset = "COMMON" if i < count else excluded[i-count]
                security = dict(name=f"기업{i}", market=market, industry="반도체",
                                asset_type="COMMON" if asset == "FUND" else asset,
                                company_kind="FUND" if asset == "FUND" else "NORMAL")
                db.execute("UPDATE securities SET payload_json=? WHERE symbol=?", (json.dumps(security), symbol))
                rows[symbol] = dict(symbol=symbol, name=f"기업{i}", market=market, sector_type="일반",
                                    change_pct=Decimal(7 if i == 1 else -3 if i == 0 else 30),
                                    close=Decimal(200), volume=1000, turnover=900000-i, market_cap=5000000)
        return rows

    def market_run(self, phase, rows, sample, *, news=False, untraded=None):
        stamp = AS_OF.replace(hour=12 if phase == "INTRADAY" else 18, minute=5)
        day = stamp.date().isoformat()
        tick = stamp.replace(hour=15, minute=30) if phase == "CLOSE" else stamp
        index = dict(value=2500, change_pct=1, as_of=tick.isoformat())
        flow = dict(present=True, session=day, as_of=stamp.isoformat(), kospi=index, kosdaq=index)
        feed = dict(present=bool(rows), session=day, rows=rows, untraded_rows=untraded or {},
                    source="KRX_DELAYED" if phase == "INTRADAY" else "KRX_EOD")
        captured = {}

        def collect(snapshot, fetch, priority, *, max_symbols):
            captured.update(base=snapshot.base.copy(), limit=max_symbols)
            for symbol in sample:
                snapshot._add(symbol, snapshot.base[symbol] * Decimal("1.2"), snapshot.target, stamp)

        with patch("stock_assistant.market_briefing.datetime", wraps=datetime) as clock, \
                patch("stock_assistant.market_briefing.collect_krx_market_prices", return_value=feed) as prices, \
                patch("stock_assistant.market_briefing.collect_kr_flow", return_value=flow), \
                patch("stock_assistant.market_briefing.collect_sectors", return_value={}) as sectors, \
                patch("stock_assistant.market_briefing.SessionPrices.collect", autospec=True, side_effect=collect):
            clock.now.return_value = stamp
            result = build_market_briefing(phase, live_feeds="auto", fetch_live_news=news, **self.paths)
            prices.assert_called_once_with(day, phase=phase, clock=unittest.mock.ANY)
            receipt_clock = prices.call_args.kwargs["clock"]
            self.assertEqual(receipt_clock(), stamp)
            clock.now.return_value = stamp + timedelta(seconds=2)
            self.assertEqual(receipt_clock(), stamp + timedelta(seconds=2))
            sectors.assert_called_once_with(result["movers"]["session"])
        return result, captured

    def test_daily_universe_excludes_noncommon_assets_from_all_market_sections(self):
        self.seed_market()
        result, captured = self.market_run("INTRADAY", {}, [])
        self.assertEqual(set(captured["base"]), {"100001", "100002"})
        dist = result["distribution"]
        self.assertEqual((dist["source"], dist["kospi_count"], dist["kosdaq_count"], dist["universe_count"],
                          dist["coverage_pct"], dist["equal_weight_avg_pct"]), ("OHLCV", 1, 1, 2, 100, 1))
        self.assertEqual(result["theme_summary"]["total_count"], 2)
        self.assertEqual({r["symbol"] for r in result["movers"]["turnover"]}, {"100001", "100002"})
        self.assertEqual(result["movers"]["turnover_basis"], "ESTIMATED")
        self.assertIn("2025-01-02 기준", result["issues"][0]["title"])
        self.assertIn("2025-01-02 기준", " ".join(result["highlights"]))

    def test_intraday_krx_statistics_exclude_funds_and_toss_sample_and_prioritize_live_leaders(self):
        rows = self.seed_market()
        with patch("stock_assistant.market_briefing.NewsApiBudget") as budget, \
                patch("stock_assistant.research_cli._credential", return_value="fixture"), \
                patch("stock_assistant.market_briefing.NaverNewsClient") as provider:
            budget.return_value.path.samefile.return_value = False
            client = provider.return_value
            client.archive_page.return_value = NewsPage((), 0, 1, 1, AS_OF)
            result, captured = self.market_run("INTRADAY", rows, ["100001"], news=True)
            self.assertEqual([c.kwargs["query"] for c in client.archive_page.call_args_list][:2], ["기업1", "기업0"])
        self.assertEqual(captured["limit"], 200)
        self.assertEqual(result["intraday_snapshot"]["leaders"][0]["change_pct"], 20)
        dist = result["distribution"]
        self.assertEqual((dist["source"], dist["delayed"], dist["equal_weight_avg_pct"]), ("KRX_DELAYED", True, 2))
        self.assertEqual((dist["kospi_count"], dist["kosdaq_count"], dist["universe_count"], dist["coverage_pct"]),
                         (1, 1, 2, 100))
        for market, expected in (("kospi", -3), ("kosdaq", 7)):
            index = result["market_overview"][market]
            self.assertEqual((index["stock_count"], index["equal_avg_pct"]), (1, expected))
        self.assertTrue(result["theme_summary"]["delayed"])
        self.assertEqual(result["theme_summary"]["total_count"], 2)
        self.assertEqual(result["movers"]["turnover_basis"], "ACTUAL")
        self.assertEqual([r["turnover"] for r in result["movers"]["turnover"]], [900000, 899999])

    def test_followup_and_ai_distinguish_noon_observation_from_delayed_krx_rate(self):
        rows = self.seed_market()
        morning = dict(present=True, base_session="2025-01-02", as_of=AS_OF.replace(minute=30).isoformat(),
                       tracked=[dict(symbol="100001", name="기업0", change_pct=2)])
        self.data.put("market_briefing", "ALL", dict(contract="MARKET_BRIEFING_V1", phase="PRE_MARKET",
                      summary="장전 관측", as_of=AS_OF.isoformat(), pre_market=morning), observed_at=AS_OF)
        for text, accepted in (("12:00 실시간 기업0 -3% 하락", False), ("12:00 관측 기업0 +20% 상승", True),
                               ("KRX 지연 기업0 -3% 하락", True)):
            with self.subTest(text=text), patch.dict(self.paths, ai_mode="hermes"), \
                    patch("stock_assistant.market_briefing._hermes", return_value=self.response(text)) as hermes:
                result, _ = self.market_run("INTRADAY", rows, ["100001"])
                leader, = result["intraday_snapshot"]["leaders"]
                followup, = result["issue_followup"]
                self.assertEqual((leader["symbol"], leader["change_pct"]), ("100001", 20))
                self.assertEqual((followup["symbol"], followup["current_pct"]), ("100001", 20))
                self.assertEqual(result["market_overview"]["kospi"]["equal_avg_pct"], -3)
                self.assertEqual(result["generator"], "HERMES_AI" if accepted else "FALLBACK_EVIDENCE")
                if accepted:
                    self.assertEqual(result["summary"], text)
                else:
                    self.assertEqual(hermes.call_args.kwargs["correction"], "summary / rate_mismatch")

    def test_close_with_300_current_daily_bars_limits_toss_without_krx_fallback(self):
        self.seed_market(300)
        stamp = AS_OF.replace(hour=18, minute=10)
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.executemany("INSERT INTO ohlcv VALUES(?,?,?,?)", [
                (str(100001+i), "2025-01-03", stamp.replace(hour=16).isoformat(),
                 json.dumps({"close": 10200, "volume": 100})) for i in range(300)])
        with patch("stock_assistant.market_briefing.datetime", wraps=datetime) as clock, \
                patch("stock_assistant.market_briefing.collect_krx_market_prices") as prices, \
                patch("stock_assistant.market_briefing.collect_kr_flow", return_value={}), \
                patch("stock_assistant.market_briefing.collect_sectors", return_value={}), \
                patch("stock_assistant.market_briefing.SessionPrices.collect", autospec=True) as collect:
            clock.now.return_value = stamp
            result = build_market_briefing("CLOSE", live_feeds="auto", **self.paths)
        prices.assert_not_called()
        collect.assert_called_once()
        self.assertEqual(len(collect.call_args.args[0].base), 300)
        self.assertEqual(collect.call_args.kwargs["max_symbols"], 200)
        self.assertEqual(result["distribution"]["source"], "OHLCV")
        self.assertEqual(result["movers"]["session"], "2025-01-03")

    def test_noon_followup_never_fills_missing_observation_with_delayed_price(self):
        rows = self.seed_market()
        tracked = [dict(symbol=s, name=rows[s]["name"], change_pct=2) for s in ("100001", "100002")]
        morning = dict(present=True, base_session="2025-01-02", as_of=AS_OF.replace(minute=30).isoformat(),
                       tracked=tracked)
        self.data.put("market_briefing", "ALL", dict(contract="MARKET_BRIEFING_V1", phase="PRE_MARKET",
                      summary="장전 관측", as_of=AS_OF.isoformat(), pre_market=morning), observed_at=AS_OF)
        result, _ = self.market_run("INTRADAY", rows, ["100001"])
        self.assertEqual(result["distribution"]["source"], "KRX_DELAYED")
        self.assertEqual(result["market_overview"]["kosdaq"]["equal_avg_pct"], 7)
        self.assertEqual({r["symbol"]: r["current_pct"] for r in result["issue_followup"]},
                         {"100001": 20, "100002": None})

    def test_issue_badge_matches_each_issues_observed_or_delayed_source(self):
        rows = self.seed_market()
        rows["100001"]["name"] = "삼성전자"
        reply = self.response("시장 요약")
        reply["issues"] = [dict(title=title, detail=detail, stocks=[{"symbol": "100001"}])
                           for title, detail in (("정오 시세", "12:00 관측 삼성전자 +20% 상승"),
                                                 ("지연 시세", "KRX 지연 삼성전자 -3% 하락"))]
        with patch.dict(self.paths, ai_mode="hermes"), \
                patch("stock_assistant.market_briefing._hermes", return_value=reply):
            result, _ = self.market_run("INTRADAY", rows, ["100001"])
        self.assertEqual(result["generator"], "HERMES_AI")
        self.assertEqual([r["detail"] for r in result["issues"]], [r["detail"] for r in reply["issues"]])
        self.assertEqual([(r["stocks"][0]["symbol"], r["stocks"][0]["change_pct"]) for r in result["issues"]],
                         [("100001", 20), ("100001", -3)])

    def test_noon_issue_title_binds_detail_and_badge_to_observed_price(self):
        rows = self.seed_market()
        rows["100001"]["name"] = "삼성전자"
        reply = self.response("시장 요약")
        reply["issues"] = [dict(title="12:00 실시간 관측", detail=text, stocks=[{"symbol": "100001"}])
                           for text in ("삼성전자 -3% 하락", "삼성전자 +20% 상승")]
        with patch.dict(self.paths, ai_mode="hermes"), \
                patch("stock_assistant.market_briefing._hermes", return_value=reply):
            result, _ = self.market_run("INTRADAY", rows, ["100001"])
        self.assertEqual(result["generator"], "HERMES_AI")
        issue, = result["issues"]
        self.assertEqual(issue["detail"], "삼성전자 +20% 상승")
        self.assertEqual((issue["stocks"][0]["symbol"], issue["stocks"][0]["change_pct"]), ("100001", 20))

    def test_delayed_market_average_cannot_be_claimed_as_live_observation(self):
        rows = self.seed_market()
        rows["100002"]["change_pct"] = Decimal(-3)
        evidence, _ = self.market_run("INTRADAY", rows, ["100001"])
        self.assertEqual(evidence["distribution"]["equal_weight_avg_pct"], -3)
        failure = {}
        result = _commentary(self.response("실시간 관측 종목 평균 -3% 하락"), {}, evidence,
                             delayed_source=True, observed_rates={"100001": 20}, failure=failure)
        self.assertIsNone(result)
        self.assertEqual(failure["reason"], "rate_mismatch")

    def test_empty_toss_snapshot_leaves_delayed_followup_rate_unknown(self):
        rows = self.seed_market()
        morning = dict(present=True, base_session="2025-01-02", as_of=AS_OF.replace(minute=30).isoformat(),
                       tracked=[dict(symbol="100001", name="기업0", change_pct=2)])
        self.data.put("market_briefing", "ALL", dict(contract="MARKET_BRIEFING_V1", phase="PRE_MARKET",
                      summary="장전 관측", as_of=AS_OF.isoformat(), pre_market=morning), observed_at=AS_OF)
        result, _ = self.market_run("INTRADAY", rows, [])
        self.assertEqual(result["distribution"]["source"], "KRX_DELAYED")
        self.assertFalse(result["intraday_snapshot"]["present"])
        followup, = result["issue_followup"]
        self.assertEqual(followup["symbol"], "100001")
        self.assertIsNone(followup["current_pct"])

    def test_single_daily_stock_cannot_shrink_200_stock_master_for_krx_validation(self):
        self.seed_changes([1])
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.executemany("INSERT INTO securities VALUES (?,?)", [
                (str(100001+i), json.dumps(dict(name=f"기업{i}", market="KOSPI", asset_type="COMMON")))
                for i in range(1, 200)])
        row = dict(symbol="100001", name="기업0", market="KOSPI", close=Decimal(100),
                   change_pct=Decimal(-3), turnover=100000, volume=1000)
        result, _ = self.market_run("INTRADAY", {"100001": row}, [])
        dist = result["distribution"]
        self.assertEqual((dist["source"], dist["session"], dist["equal_weight_avg_pct"]), ("OHLCV", "2025-01-02", 1))

    def test_comma_inherits_preceding_source_or_date_but_not_later_commentary(self):
        self.seed_changes([-3])
        evidence = build_market_briefing("intraday", as_of=AS_OF.replace(hour=12), **self.paths)
        known = {"005930": dict(symbol="005930", name="삼성전자", change_pct=-3),
                 "100001": dict(symbol="100001", name="예시기업", change_pct=-3)}
        for text, reason in (("실시간 기준, 삼성전자 -3% 하락", "rate_mismatch"),
                             ("12:00 관측 기준, 삼성전자 +20% 상승", None),
                             ("오늘 기준, 예시기업 -3% 하락", "stale_rate_claim"),
                             ("2025-01-02 기준 예시기업 -3% 하락, 오늘은 관망", None)):
            with self.subTest(text=text):
                failure = {}
                result = _commentary(self.response(text), known, evidence, failure=failure,
                                     delayed_source=True, observed_rates={"005930": 20})
                if reason:
                    self.assertIsNone(result)
                    self.assertEqual(failure["reason"], reason)
                else:
                    self.assertEqual(result["summary"], text)

    def test_master_without_daily_bars_rejects_one_krx_row_for_200_common_stocks(self):
        with closing(sqlite3.connect(self.stock)) as db, db:
            db.executemany("INSERT INTO securities VALUES (?,?)", [
                (str(100001+i), json.dumps(dict(name=f"기업{i}", market="KOSPI", asset_type="COMMON")))
                for i in range(200)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ohlcv").fetchone()[0], 0)
        row = dict(symbol="100001", name="기업0", market="KOSPI", close=Decimal(100),
                   change_pct=Decimal(3), turnover=100000, volume=1000)
        result, _ = self.market_run("INTRADAY", {"100001": row}, [])
        self.assertEqual(result["distribution"], {"present": False})
        self.assertIsNone(result["movers"]["session"])
        self.assertEqual(result["movers"]["gainers"], [])

    def test_one_krx_row_cannot_replace_two_hundred_daily_stocks(self):
        rows = self.seed_market(200)
        result, _ = self.market_run("INTRADAY", {"100001": rows["100001"]}, [])
        dist = result["distribution"]
        self.assertEqual((dist["source"], dist["session"], dist["universe_count"]), ("OHLCV", "2025-01-02", 200))
        self.assertEqual((dist["up"], dist["equal_weight_avg_pct"]), (200, 1))
        self.assertEqual(result["movers"]["session"], "2025-01-02")
        self.assertEqual(result["theme_summary"]["total_count"], 200)

    def test_krx_coverage_includes_untraded_common_stocks_in_denominator(self):
        rows = self.seed_market(200)
        traded = {s: rows[s] for s in list(rows)[:180]}
        untraded = {s: {k: rows[s][k] for k in ("name", "market", "sector_type")} for s in list(rows)[180:200]}
        result, _ = self.market_run("INTRADAY", traded, [], untraded=untraded)
        dist = result["distribution"]
        self.assertEqual((dist["source"], dist["universe_count"], dist["coverage_pct"]), ("KRX_DELAYED", 200, 90.0))
        self.assertEqual((dist["kospi_count"], dist["kosdaq_count"]), (100, 80))
        self.assertEqual(dist["up"] + dist["down"] + dist["flat"], 180)

    def test_prior_breadth_rejects_today_but_later_comma_segment_does_not_redate_rate(self):
        self.seed_changes([4, -2])
        evidence = build_market_briefing("intraday", as_of=AS_OF.replace(hour=12), **self.paths)
        known = {"100001": dict(symbol="100001", name="가상기업0", change_pct=4)}
        self.assertEqual(evidence["distribution"]["session"], "2025-01-02")
        failure = {}
        self.assertIsNone(_commentary(self.response("오늘 상승 종목 비율 50%"), known, evidence, failure=failure))
        self.assertEqual(failure["reason"], "stale_rate_claim")
        for text in ("2025-01-02 기준 상승 종목 비율 50%", "2025-01-02 기준 가상기업0 +4% 상승, 오늘은 관망"):
            self.assertIsNotNone(_commentary(self.response(text), known, evidence))

    def test_single_observation_in_99_stock_universe_remains_a_snapshot(self):
        self.seed_market(99)
        result, _ = self.market_run("INTRADAY", {}, ["100001"])
        sample = result["intraday_snapshot"]
        self.assertEqual((sample["count"], sample["universe_count"]), (1, 99))
        self.assertEqual(result["distribution"]["source"], "OHLCV")
        self.assertEqual(result["distribution"]["universe_count"], 99)
        self.assertEqual(result["theme_summary"]["session"], "2025-01-02")
        self.assertIsNone(result["market_overview"]["kospi"]["equal_avg_pct"])

    def test_krx_eod_supplies_after_hours_base_without_writing_daily_bars(self):
        rows = self.seed_market()
        before = self.stock.read_bytes()
        result, captured = self.market_run("CLOSE", rows, ["100002"])
        self.assertEqual(self.stock.read_bytes(), before)
        self.assertEqual(captured["base"], {"100001": Decimal(200), "100002": Decimal(200)})
        self.assertEqual(captured["limit"], 200)
        self.assertEqual(result["after_hours"]["base_session"], "2025-01-03")
        self.assertEqual(result["after_hours"]["leaders"][0]["change_pct"], 20)
        self.assertEqual(result["movers"]["turnover_basis"], "ACTUAL")
        dist = result["distribution"]
        self.assertEqual((dist["session"], dist["source"], dist["delayed"]), ("2025-01-03", "KRX_EOD", False))

    def test_small_or_single_market_sample_cannot_replace_prior_market_statistics(self):
        symbols = list(self.seed_market(100))[:100]
        for sample in (symbols[:10], symbols[:50], symbols[:38] + symbols[50:62]):
            with self.subTest(count=len(sample), last=sample[-1]):
                result, _ = self.market_run("INTRADAY", {}, sample)
                self.assertEqual(result["intraday_snapshot"]["count"], len(sample))
                self.assertEqual(result["distribution"]["source"], "OHLCV")
                self.assertEqual(result["distribution"]["equal_weight_avg_pct"], 1)
                self.assertEqual(result["theme_summary"]["session"], "2025-01-02")
                self.assertEqual(result["theme_summary"]["total_count"], 100)
                self.assertIsNone(result["market_overview"]["kospi"]["equal_avg_pct"])
        result, _ = self.market_run("INTRADAY", {}, symbols[:37] + symbols[50:63])
        self.assertEqual(result["distribution"]["source"], "INTRADAY_SAMPLE")
        self.assertEqual(result["distribution"]["coverage_pct"], 50)

    def test_prior_rates_reject_current_claims_but_allow_dated_neutral_and_observed_quotes(self):
        self.seed_market()
        evidence = build_market_briefing("pre-market", as_of=AS_OF, **self.paths)
        known = {"100001": dict(symbol="100001", name="기업0", change_pct=1)}
        theme = evidence["theme_summary"]["theme_map"][0]["theme"]
        for label in ("기업0", theme, "전 종목 평균"):
            for when in ("오늘", "당일", "현재", "지금", "실시간", "금일", "장중", "장전", "시간외"):
                with self.subTest(label=label, when=when):
                    failure = {}
                    text = f"{when} {label} +1.00% 상승"
                    self.assertIsNone(_commentary(self.response(text), known, evidence, failure=failure))
                    self.assertEqual(failure["reason"], "stale_rate_claim")
            for when in ("", "2025-01-02 기준"):
                self.assertIsNotNone(_commentary(self.response(f"{when} {label} +1.00% 상승"), known, evidence))
        known["100001"]["change_pct"] = 5
        evidence["pre_market"] = dict(present=True, as_of=AS_OF.replace(minute=30).isoformat(),
                                      leaders=[known["100001"]])
        self.assertIsNotNone(_commentary(self.response("오늘 장전 08:30 기업0 +5%"), known, evidence))

    def test_discovery_removes_noise_and_keeps_market_news_url_and_material_keywords(self):
        titles = ("[포토] 코스피 개장", "코스피 목표주가 상승", "曺 탄핵 공방", "탄핵 정국에 코스피 2% 하락")
        articles = tuple(NewsArticle(t, f"https://example.invalid/{i}", AS_OF, AS_OF) for i, t in enumerate(titles))
        with patch("stock_assistant.market_briefing.NewsApiBudget") as budget, \
                patch("stock_assistant.research_cli._credential", return_value="fixture"), \
                patch("stock_assistant.market_briefing.NaverNewsClient") as provider:
            budget.return_value.path.samefile.return_value = False
            provider.return_value.archive_page.side_effect = lambda query, start: NewsPage(
                articles if query == "코스피" else (), 4, 1, 1, AS_OF)
            news = _live_news([], (self.stock, self.research))
        self.assertEqual([(r["title"], r["url"]) for r in news], [(titles[-1], "https://example.invalid/3")])
        keywords = _keywords([dict(title="코스피 하락 상승 반도체", symbol="", summary="")])
        self.assertEqual([r["keyword"] for r in keywords], ["반도체"])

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
        shared = next(r for r in result["sources"]["news"] if "동반 강세" in r["title"])
        self.assertEqual(shared["symbols"], ["200003", "200001"])
        self.assertEqual(articles["공급망 관련주 강세"][0], "")

    def test_leading_theme_overrides_same_named_primary_in_commentary(self):
        evidence = self.commentary_evidence()
        evidence["theme_summary"]["theme_map"] = [dict(theme="정보보안", avg_change_pct=3, count=2)]
        self.assert_claims(evidence, ["정보보안 테마 평균 -12%, 상승 비중 25%"], ["정보보안 테마 평균 +3%"])

    @patch("stock_assistant.market_briefing._live_news", return_value=[])
    @patch("stock_assistant.market_briefing._hermes")
    def test_live_map_feed_ranks_for_search_but_does_not_link_business_peers(self, hermes, search):
        rows = self.seed_market(3)
        with closing(sqlite3.connect(self.stock)) as db, db:
            for row, name in zip(rows.values(), ("지니언스", "파수AI", "바이넥스")):
                row["name"] = name
                db.execute("UPDATE securities SET payload_json=json_set(payload_json, '$.name', ?) WHERE symbol=?",
                           (name, row["symbol"]))
        self.themes.return_value = {"100001": ["HBM"], "100003": ["HBM"]}
        hermes.return_value = dict(self.response("시장 흐름"), issues=[
            dict(title="HBM 강세", detail="시장 흐름", stocks=[dict(symbol="100001"), dict(symbol="100002")])])
        self.paths["ai_mode"] = "hermes"
        live, _ = self.market_run("CLOSE", rows, [], news=True)
        self.themes.assert_called_once()
        search.assert_called_once()
        self.assertEqual(search.call_args.kwargs["dictionary"]["100001"]["themes"], ["정보보안", "네트워크 보안"])
        for tiles in (search.call_args.kwargs["leading_themes"], live["theme_summary"]["leading_themes"]):
            tile = next(row for row in tiles if row["theme"] == "HBM")
            self.assertEqual({m["symbol"] for m in tile["members"]}, {"100001", "100003"})
        self.assertEqual(live["generator"], "HERMES_AI")
        self.assertEqual([s["symbol"] for s in live["issues"][0]["stocks"]], ["100001"])

    def test_map_only_title_keeps_direct_article_support(self):
        from stock_assistant.market_briefing import _related_symbols

        known = {s: dict(name=name, themes=["정보보안"]) for s, name in
                 (("100001", "지니언스"), ("100002", "파수AI"), ("100003", "라온시큐어"))}
        evidence = self.commentary_evidence()
        issue = dict(title="HBM 강세", detail="시장 흐름")
        evidence["sources"]["news"] = [dict(title=issue["title"], published_at=AS_OF.isoformat(),
                                            symbols=["100001", "100002"])]
        self.assertEqual(_related_symbols(list(known), issue, known, evidence, map_only_themes={"HBM"}),
                         ["100001", "100002"])

    @staticmethod
    def membership_snapshot(at, label="HBM"):
        group = dict(source_id="17", label=label, symbols=["100001", "100002"], observed_at=at.isoformat())
        return dict(schema_version=1, source="NAVER_THEME", observed_at=at.isoformat(), groups=[group])

    def test_publish_only_persists_changed_memberships_and_reuses_cache_on_outage(self):
        rows = self.seed_market(3)
        for symbol in ("100001", "100002"):
            rows[symbol]["turnover"] = 10**9
        stamp = AS_OF.replace(hour=18, minute=5)
        feed = dict(present=True, session=stamp.date().isoformat(), rows=rows, source="KRX_EOD", untraded_rows={})
        snapshot = self.membership_snapshot(stamp.astimezone(timezone.utc), "해저 통신망")
        snapshot["groups"][0]["symbols"].append("100003")
        self.themes.side_effect = [dict(snapshot, changed=True),
                                   dict(snapshot, observed_at=(stamp + timedelta(minutes=1)).isoformat(), changed=False),
                                   dict(snapshot, groups=[], changed=False)]
        with patch("stock_assistant.market_briefing.datetime", wraps=datetime) as clock, \
                patch("stock_assistant.market_briefing.collect_krx_market_prices", return_value=feed), \
                patch("stock_assistant.market_briefing.collect_kr_flow", return_value={}), \
                patch("stock_assistant.market_briefing.collect_sectors", return_value={}), \
                patch("stock_assistant.market_briefing.SessionPrices.collect"), \
                patch("socket.socket.connect", side_effect=AssertionError("network")):
            for minute in range(3):
                clock.now.return_value = stamp + timedelta(minutes=minute)
                result = publish_market_briefing("close", live_feeds="auto", **self.paths)
                self.assertTrue(self.themes.call_args.kwargs["snapshot"])
                self.assertEqual(self.themes.call_args.kwargs["now"], clock.now.return_value)
                self.assertEqual(self.themes.call_args.kwargs["existing_groups"], snapshot["groups"] if minute else [])
                tile, = result["theme_summary"]["leading_themes"]
                self.assertEqual((tile["theme"], tile["count"], tile["avg_change_pct"]), ("해저 통신망", 3, 11.33))
                with closing(sqlite3.connect(self.research)) as db:
                    saved = db.execute("SELECT symbol, payload_json FROM research_inputs "
                                       "WHERE kind='briefing_theme_memberships'").fetchall()
                self.assertEqual([(key, json.loads(raw)) for key, raw in saved], [("KR", snapshot)])

    def test_historical_memberships_exclude_future_expired_and_invalid_observations(self):
        self.seed_changes([2, 6])
        past = AS_OF - timedelta(hours=2)
        snapshot = self.membership_snapshot(past)
        group = snapshot["groups"][0]
        snapshot["groups"].extend([
            dict(group, source_id="18", label="CDMO", observed_at=(AS_OF - timedelta(days=7, seconds=1)).isoformat()),
            dict(group, source_id="19", label="정보보안", observed_at=(AS_OF + timedelta(seconds=1)).isoformat()),
            dict(group, source_id="1234567", label="의료AI"),
            dict(group, source_id="20", label="게임", symbols=["100001", "bad"]),
        ])
        self.data.put("briefing_theme_memberships", "KR", snapshot, observed_at=past)
        for delta, key, override in ((-60, "KR", {"schema_version": 2}), (-50, "KR", {"source": "OTHER"}),
                                     (-40, "US", {}), (1, "KR", {})):
            at = AS_OF + timedelta(minutes=delta)
            self.data.put("briefing_theme_memberships", key, dict(self.membership_snapshot(at, "원전"), **override),
                          observed_at=at)
        with patch("socket.socket.connect", side_effect=AssertionError("network during replay")), \
                patch("stock_assistant.market_briefing.collect_sectors") as sectors, \
                patch("stock_assistant.market_briefing._live_news") as news:
            for mode in ("auto", "off"):
                result = build_market_briefing("pre-market", as_of=AS_OF, live_feeds=mode,
                                               fetch_live_news=True, **self.paths)
                tile, = result["theme_summary"]["leading_themes"]
                self.assertEqual((tile["theme"], tile["avg_change_pct"]), ("HBM", 4))
            self.themes.assert_not_called()
            sectors.assert_not_called()
            news.assert_not_called()

    def test_live_timeout_reuses_members_at_seven_days_with_current_prices(self):
        rows = self.seed_market()
        at = AS_OF.replace(hour=12, minute=5) - timedelta(days=7)
        self.data.put("briefing_theme_memberships", "KR", self.membership_snapshot(at), observed_at=at)
        self.themes.side_effect = TimeoutError()
        result, _ = self.market_run("INTRADAY", rows, [])
        tile, = result["theme_summary"]["leading_themes"]
        self.assertEqual((tile["theme"], tile["avg_change_pct"]), ("HBM", 2))

    def test_live_outage_discards_snapshot_older_than_seven_days(self):
        rows = self.seed_market()
        at = AS_OF.replace(hour=12, minute=5) - timedelta(days=7, seconds=1)
        self.data.put("briefing_theme_memberships", "KR", self.membership_snapshot(at), observed_at=at)
        self.themes.side_effect = TimeoutError()
        result, _ = self.market_run("INTRADAY", rows, [])
        self.assertEqual(self.themes.call_args.kwargs["existing_groups"], [])
        self.assertEqual(result["theme_summary"]["leading_themes"], [])

    def test_map_only_liquidity_gate_preserves_verified_and_all_member_average(self):
        rates = {"100001": 3, "100002": 6, "100003": -3}
        stocks = {s: dict(name=s, turnover=None) for s in rates}
        stocks["100001"]["turnover"] = 10**9
        memberships = {s: ["해저 통신망", "해저  통신망", "해저 중계망"] for s in stocks}
        for s in ("100001", "100002"):
            memberships[s].extend(["HBM", "해저 광케이블"])
        for basis, amount, accepted in (("ACTUAL", 10**9, True), ("ACTUAL", 10**9 - 1, False),
                                        ("ACTUAL", None, False), ("ESTIMATED", 10**10, False), (None, 10**10, False)):
            with self.subTest(basis=basis, amount=amount):
                stocks["100002"]["turnover"] = amount
                summary = summarize_themes(stocks, rates, "2025-01-03", map_memberships=memberships,
                                           turnover_basis=basis)
                tiles = summary["leading_themes"]
                self.assertEqual(summary["classified_count"], 3 if accepted else 2)
                self.assertEqual([t["theme"] for t in tiles], ["HBM", "해저 중계망"] if accepted else ["HBM"])
                if accepted:
                    self.assertEqual((tiles[1]["count"], tiles[1]["avg_change_pct"]), (3, 2))
        self.assertTrue(all(set(row) == {"name", "turnover"} for row in stocks.values()))

    def test_verified_theme_wins_identical_external_set_and_two_external_members_are_insufficient(self):
        stocks = {s: dict(name=s, turnover=10**9) for s in ("100001", "100002", "100003")}
        memberships = {s: ["해저 통신망", "정보보안"] for s in stocks}
        memberships["100001"].append("해저 광케이블")
        memberships["100002"].append("해저 광케이블")
        result = summarize_themes(stocks, dict.fromkeys(stocks, 5), "2025-01-03",
                                  map_memberships=memberships, turnover_basis="ACTUAL")
        self.assertEqual([t["theme"] for t in result["leading_themes"]], ["정보보안"])

    def test_unverified_map_label_neither_expands_peers_nor_uses_news_budget(self):
        label = "해저 통신망"
        stocks = {s: dict(symbol=s, name=s, themes=["정보보안"], change_pct=2) for s in ("100001", "100002")}
        issue = dict(title=label + " 강세", stocks=[stocks["100001"]])
        expand_related([issue], stocks, map_only_themes={label})
        self.assertEqual(issue["stocks"], [stocks["100001"]])
        with patch("stock_assistant.market_briefing.NewsApiBudget") as budget, \
                patch("stock_assistant.research_cli._credential", return_value="fixture"), \
                patch("stock_assistant.market_briefing.NaverNewsClient") as provider:
            budget.return_value.path.samefile.return_value = False
            client = provider.return_value
            client.archive_page.return_value = NewsPage((), 0, 1, 1, AS_OF)
            _live_news([], (self.stock, self.research), leading_themes=[dict(theme=label), dict(theme="HBM")])
        queries = [c.kwargs["query"] for c in client.archive_page.call_args_list]
        self.assertIn("HBM", queries)
        self.assertNotIn(label, queries)

    def test_auto_theme_feed_is_live_only_and_supplements_uncatalogued_issuers(self):
        rows = self.seed_market()
        self.themes.return_value = {symbol: ["HBM", "온디바이스AI"] for symbol in ("100001", "100002")}
        live, _ = self.market_run("INTRADAY", rows, [])
        self.themes.assert_called_once()
        self.assertEqual({t["theme"] for t in live["theme_summary"]["leading_themes"]}, {"HBM", "온디바이스AI"})
        past = build_market_briefing("intraday", live_feeds="auto", as_of=AS_OF, **self.paths)
        self.themes.assert_called_once()
        self.assertEqual(past["theme_summary"]["leading_themes"], [])

    def test_ranked_theme_search_preserves_aliases_bounded_symbols_and_duplicate_evidence(self):
        names = {str(100001+i): name for i, name in enumerate(("지니언스", "파수AI", "라온시큐어", "안랩", "윈스", "이글루코퍼레이션"))}
        leaders = [dict(symbol=s, name=name) for s, name in names.items()]
        title = "[특징주] 지니언스·파수·라온시큐어·안랩·윈스·이글루코퍼레이션 정보보안 강세"
        def page(query, start):
            articles = (NewsArticle(title, "https://example.invalid/a", AS_OF, AS_OF),
                        NewsArticle("정보보안 관련주 상승", "https://example.invalid/b", AS_OF, AS_OF))
            return NewsPage(articles if query == "정보보안" else (), 2, start, 1, AS_OF)
        with patch("stock_assistant.market_briefing.NewsApiBudget") as budget, \
                patch("stock_assistant.research_cli._credential", return_value="fixture"), \
                patch("stock_assistant.market_briefing.NaverNewsClient") as provider:
            budget.return_value.path.samefile.return_value = False
            client = provider.return_value
            client.archive_page.side_effect = page
            live = _live_news(leaders, (self.stock, self.research), names,
                              leading_themes=[dict(theme=tag) for tag in ("정보보안", "HBM", "원전")])
        client.archive_batch.assert_called_once_with(8)
        self.assertEqual([call.kwargs["query"] for call in client.archive_page.call_args_list],
                         ["지니언스", "파수AI", "코스피", "코스닥", "특징주", "관련주", "정보보안", "HBM"])
        self.assertEqual(live[0]["symbols"], list(names)[:5])
        self.assertEqual(live[0]["themes"], ["정보보안"])
        self.assertEqual((live[1]["symbol"], live[1]["symbols"], live[1]["theme"]), ("", [], "정보보안"))
        saved = dict(title=title, symbol="100001", name="지니언스", summary="원문 요약",
                     published_at=AS_OF.isoformat(), observed_at=AS_OF.isoformat())
        merged = _merge_news([saved], live + [dict(saved, title="미래", published_at=(AS_OF+timedelta(seconds=1)).isoformat())], AS_OF)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["symbols"], list(names)[:5])
        self.assertEqual(merged[0]["theme"], "정보보안")
        self.assertEqual(merged[0]["summary"], "원문 요약")
        self.assertNotIn("symbols", saved)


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
        self.assertEqual([e["kind"] for e in morning["schedule"]], ["OPEN", "HOLIDAY", "OPEN"])
        self.assertEqual(morning["schedule"][-1], {"date": "2025-01-06", "kind": "OPEN", "label": "국내 증시 개장"})
        self.assertEqual(morning["schedule"][0]["time"], "09:00")
        self.assertEqual(morning["data_status"]["news_count"], 0)
        self.assertNotIn("오늘 새로 나온 뉴스는 안 보여요", morning["highlights"])
        self.assertEqual(morning["data_status"]["schedule_count"], 1)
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
