"""Offline public-feed contracts. All network calls are replaced by local responses."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.client import IncompleteRead
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote

from stock_assistant.briefing_feeds import (
    US_FEATURED, US_INDICES, SessionPrices, clean_market_overview, clean_us_market, collect_kr_flow,
    collect_krx_market_prices, collect_sectors, collect_themes, collect_us_market, parse_buys, parse_investors,
    parse_kr_index, parse_us_chart,
)
from stock_assistant.daytrade import POLICY_VERSION
from stock_assistant.daytrade.contracts import KST
from stock_assistant.daytrade.ledger import DaytradeLedger
from stock_assistant.daytrade.market import QualityPolicy
from stock_assistant.market_briefing import build_market_briefing, publish_market_briefing
from stock_assistant.models import IntradayCandle, MarketQuote, OHLCV
from stock_assistant.providers.http import AuthenticationError, BinaryResponse, JsonResponse, NetworkError
from stock_assistant.providers.toss import TOSS_SOURCE
from stock_assistant.repository import StockRepository
from stock_assistant.research_data import ResearchData

NOW = datetime(2025, 1, 3, 8, 35, tzinfo=KST)
CLOSE = NOW.replace(hour=18, minute=10)
US_TIME = NOW.replace(hour=6, minute=0)
EXPECTED_KRX_HEADERS = {
    "Referer": "https://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd?menuId=MDC0201",
    "Origin": "https://data.krx.co.kr",
    "User-Agent": "Mozilla/5.0",
}


def chart(code, stamp=US_TIME, **extra):
    return {"chart": {"result": [{"meta": {"symbol": code, "regularMarketTime": int(stamp.timestamp()),
            "regularMarketPrice": 102.5, "chartPreviousClose": 100, **extra}}], "error": None}}


def kr_fixture(url, *, query=None, form=None, timeout_seconds):
    assert timeout_seconds == 5
    if "/index/" in url:
        market = url.split("/")[-2]
        return JsonResponse(200, {"itemCode": market, "localTradedAt": "2025-01-02T15:30:00+09:00",
                                  "closePrice": "2,599.8", "fluctuationsRatio": "-0.26"})
    assert form["money"] == "1"
    assert form["strtDd"] == form["endDd"] == "20250102"
    if form["bld"].endswith("02202"):
        assert (form["inqTpCd"], form["trdVolVal"], form["askBid"]) == ("2", "2", "3")
        return JsonResponse(200, {"output": [
            {"TRD_DD": "2025/01/02", "TRDVAL1": "-1,000", "TRDVAL2": "0", "TRDVAL3": "1,000", "TRDVAL4": "0"},
        ]})
    assert form["bld"].endswith("02401")
    assert form["invstTpCd"] in ("9000", "7050")
    ids = [1, 2, 3, 7, 8, 9] if form["invstTpCd"] == "9000" else [4, 5, 6, 7, 8, 9]
    return JsonResponse(200, {"output": [
        {"ISU_SRT_CD": f"{n:06}", "ISU_NM": f"종목{n}", "NETBID_TRDVAL": str(net)}
        for n, net in zip(ids, (900, 700, 800, 50, 0, -1))
    ]})


class ThemeSnapshotTests(unittest.TestCase):
    now = NOW.astimezone(timezone.utc)

    @staticmethod
    def listing(codes, encoding="utf-8"):
        links = "".join(f'<a href="/sise/sise_group_detail.naver?type=theme&amp;no={code}">해저 통신망{code}</a>'
                        for code in codes)
        return BinaryResponse(200, f'<table class="type_1"><tr><td>{links}</td></tr></table>'.encode(encoding))

    @staticmethod
    def detail(symbols):
        rows = "".join(f'<tr><td class="name"><a href="/item/main.naver?code={s}">기업</a></td></tr>'
                       for s in symbols)
        return BinaryResponse(200, f'<table class="type_5">{rows}</table>'.encode())

    def cached(self, code, hours):
        return dict(source_id=str(code), label=f"해저 통신망{code}", symbols=["000001"],
                    observed_at=(self.now - timedelta(hours=hours)).isoformat())

    def test_snapshot_prioritizes_missing_then_expired_within_page_and_detail_caps(self):
        existing = [self.cached(1, 25), self.cached(2, 23), self.cached(3, 26), self.cached(4, 27)]
        pages = [self.listing(range(1, 6), "cp949"), self.listing(range(5, 10)), self.listing(range(10, 15))]
        fetch = Mock(side_effect=pages + [self.detail(["000003", "000002", "000003"])] * 12)
        result = collect_themes(snapshot=True, now=self.now, existing_groups=existing, fetch=fetch)
        queries = [call.kwargs["query"] for call in fetch.call_args_list]
        self.assertEqual([str(q["page"]) for q in queries[:3]], ["1", "2", "3"])
        self.assertEqual([q["no"] for q in queries[3:]], [str(i) for i in range(5, 15)] + ["1", "3"])
        self.assertTrue(all(0 < c.kwargs["timeout_seconds"] <= 2 for c in fetch.call_args_list))
        self.assertEqual((result["schema_version"], result["source"], result["observed_at"], result["changed"]),
                         (1, "NAVER_THEME", self.now.isoformat(), True))
        groups = {g["source_id"]: g for g in result["groups"]}
        self.assertEqual(len(result["groups"]), 14)
        self.assertEqual(groups["2"], self.cached(2, 23))
        self.assertEqual(groups["4"], self.cached(4, 27))
        for code in ("1", "5", "14"):
            self.assertEqual(groups[code], dict(source_id=code, label=f"해저 통신망{code}",
                                                symbols=["000002", "000003"], observed_at=self.now.isoformat()))

    def test_snapshot_refreshes_only_beyond_ttl_and_flags_a_new_observation(self):
        fetch = Mock(side_effect=[self.listing([1, 2]), self.detail(["000001"])])
        result = collect_themes(snapshot=True, max_pages=1, fetch=fetch, now=self.now,
                                existing_groups=[self.cached(1, 24), self.cached(2, 25)])
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(fetch.call_args.kwargs["query"]["no"], "2")
        self.assertTrue(result["changed"])
        self.assertCountEqual(result["groups"], [self.cached(1, 24), self.cached(2, 0)])

    def test_identical_refreshes_rotate_past_twelve_then_skip_fresh_groups(self):
        saved = [self.cached(i, 25) for i in range(1, 14)]
        for minute, expected in enumerate((list(range(1, 13)), [13], [])):
            now = self.now + timedelta(minutes=minute)
            fetch = Mock(side_effect=[self.listing(range(1, 14))] + [self.detail(["000001"])] * len(expected))
            result = collect_themes(snapshot=True, max_pages=1, now=now, fetch=fetch, existing_groups=saved)
            self.assertEqual([int(c.kwargs["query"]["no"]) for c in fetch.call_args_list[1:]], expected)
            self.assertIs(result["changed"], bool(expected))
            if result["changed"]:
                saved = result["groups"]
            self.assertEqual(len(saved), 13)
            for group in saved:
                stamp = self.now if group["source_id"] != "13" else (
                    self.now + timedelta(minutes=1) if minute else self.now - timedelta(hours=25))
                self.assertEqual(group["observed_at"], stamp.isoformat())
                self.assertEqual(group["symbols"], ["000001"])

    def test_unsuccessful_refreshes_do_not_advance_observations(self):
        fetch = Mock(side_effect=[self.listing([1, 2]), TimeoutError(), self.detail([])])
        result = collect_themes(snapshot=True, max_pages=1, now=self.now, fetch=fetch,
                                existing_groups=[self.cached(1, 25), self.cached(2, 25)])
        self.assertFalse(result["changed"])
        self.assertCountEqual(result["groups"], [self.cached(1, 25), self.cached(2, 25)])

    def test_sidebar_attributes_on_listing_and_detail_tables_are_ignored(self):
        for marker in ('class="type_{} sidebar"', 'class="type_{}" id="aside"',
                       'class="type_{}" role="complementary"'):
            with self.subTest(marker=marker):
                listing = self.listing([1]).payload.decode().replace('class="type_1"', marker.format(1))
                detail = self.detail(["000001"]).payload.decode().replace('class="type_5"', marker.format(5))
                fetch = Mock(side_effect=[BinaryResponse(200, listing.encode() + self.listing([2]).payload),
                                          BinaryResponse(200, detail.encode() + self.detail(["000002"]).payload)])
                result = collect_themes(snapshot=True, now=self.now, max_pages=1, fetch=fetch)
                self.assertEqual(fetch.call_args.kwargs["query"]["no"], "2")
                group, = result["groups"]
                self.assertEqual((group["source_id"], group["symbols"]), ("2", ["000002"]))

    def test_snapshot_preserves_original_timestamps_on_partial_failures(self):
        existing = [self.cached(i, 30) for i in range(1, 6)]
        fetch = Mock(side_effect=[self.listing(range(1, 6)), self.listing([]), TimeoutError(),
                                  BinaryResponse(503, b""), self.detail([]),
                                  BinaryResponse(200, b"x" * 2_000_001), self.detail(["000009"])])
        result = collect_themes(snapshot=True, now=self.now, existing_groups=existing, fetch=fetch)
        groups = {g["source_id"]: g for g in result["groups"]}
        for code in range(1, 5):
            self.assertEqual(groups[str(code)], self.cached(code, 30))
        self.assertEqual(groups["5"]["symbols"], ["000009"])
        self.assertEqual(groups["5"]["observed_at"], self.now.isoformat())
        self.assertTrue(result["changed"])

    def test_snapshot_stops_at_ten_seconds_and_preserves_expired_group(self):
        elapsed = 0

        def fetch(url, *, query, timeout_seconds):
            nonlocal elapsed
            if "page" in query:
                elapsed = 9.5
                return self.listing([1, 2])
            self.assertEqual(query["no"], "1")
            self.assertEqual(timeout_seconds, 0.5)
            elapsed = 10.1
            return self.detail(["000002"])

        with patch("stock_assistant.briefing_feeds.monotonic", side_effect=lambda: elapsed):
            result = collect_themes(snapshot=True, max_pages=1, fetch=fetch, now=self.now,
                                    existing_groups=[self.cached(1, 25), self.cached(2, 25)])
        self.assertEqual(elapsed, 10.1)
        self.assertFalse(result["changed"])
        self.assertCountEqual(result["groups"], [self.cached(1, 25), self.cached(2, 25)])

    def test_snapshot_rejects_sidebar_bad_links_and_unsafe_labels_and_caps_members(self):
        link = '<a href="/sise/sise_group_detail.naver?type=theme&amp;no=1">해저 통신망</a>'
        invalid = (link.replace('href="/', 'href="https://example.invalid/') + link.replace("no=1", "no=1234567")
                   + link.replace("type=theme", "type=sector") + link.replace("해저 통신망", "관리종목")
                   + link.replace("해저 통신망", "&lt;script&gt;") + link.replace("해저 통신망", "해저\u202e망"))
        html = (f'<aside><table class="type_1">{link}</table></aside>'
                f'<table class="type_1">{invalid}{link.replace("no=1", "no=2")}</table>')
        fetch = Mock(side_effect=[BinaryResponse(200, html.encode()), self.detail(f"{i:06}" for i in range(501))])
        result = collect_themes(snapshot=True, now=self.now, max_pages=1, fetch=fetch)
        group, = result["groups"]
        self.assertEqual((group["source_id"], group["label"]), ("2", "해저 통신망"))
        self.assertEqual(group["symbols"], [f"{i:06}" for i in range(500)])

    def test_map_labels_normalize_nfc_aliases_and_reject_noise(self):
        from stock_assistant.briefing_themes import map_theme_label

        self.assertEqual(map_theme_label("ITO"), "IT 운영")
        self.assertEqual(map_theme_label("  해저   통신망 "), "해저 통신망")
        self.assertEqual(map_theme_label("가" * 40), "가" * 40)
        for raw in (None, 5, [], "가", "가" * 41, "정치인 인맥", "대선", "총선", "탄핵", "관리종목", "투자경고",
                    "투자위험", "정리매매", "스팩", "SPAC", "품절주", "우선주", "동전주", "지주사", "신규상장"):
            with self.subTest(raw=raw):
                self.assertEqual(map_theme_label(raw), "")
        for char in "\x00\x1f\x7f\ud800\u061c\u200e\u202e\u2066\u2069<>&\"'`":
            with self.subTest(code=ord(char)):
                self.assertEqual(map_theme_label("해저" + char + "통신망"), "")


class PublicFeedTests(unittest.TestCase):
    def test_theme_pages_are_bounded_and_ignore_prices_unrelated_links_and_broken_groups(self):
        listing = "".join(f'<a href="/sise/sise_group_detail.naver?type=theme&amp;no={i}">{name}</a>'
                          for i, name in enumerate(("보안주(정보)", "원전", "HBM(고대역폭메모리)", "미분류",
                                                    "전력기기", "건강기능식품", "게임", "조선", "SMR")))
        listing = f'<table class="type_1"><tr><td>{listing}</td></tr></table>'
        members = """<a href="/item/main.naver?code=123456">다른 종목</a>
            <td class="name"><div><a href="/item/main.naver?code=0099A0">테스트</a></div></td>
            <td class="name"><a href="/item/main.naver?code=999">오류</a></td>
            <td class="name"><a href="https://example.invalid/item/main.naver?code=777777">외부</a></td>
            <td class="number">1,234</td>"""
        members = f'<table class="type_5"><tr>{members}</tr></table>'
        fetch = Mock(side_effect=[BinaryResponse(200, listing.encode("cp949")), BinaryResponse(200, members.encode()),
                                  TimeoutError(), BinaryResponse(200, members.encode()), BinaryResponse(503, b""),
                                  NetworkError(), BinaryResponse(200, b"x" * 2_000_001)])
        self.assertEqual(collect_themes(fetch=fetch), {"0099A0": ["정보보안", "HBM"]})
        self.assertEqual(fetch.call_count, 7)
        self.assertTrue(all(0 < call.kwargs["timeout_seconds"] <= 2 for call in fetch.call_args_list))
        self.assertEqual([c.kwargs["query"]["no"] for c in fetch.call_args_list[1:]], ["0", "1", "2", "4", "5", "6"])
        self.assertEqual(collect_themes(fetch=Mock(side_effect=TimeoutError())), {})
        with patch("stock_assistant.briefing_feeds.monotonic", side_effect=[0, 0, 7]):
            fetch = Mock(return_value=BinaryResponse(200, listing.encode()))
            self.assertEqual(collect_themes(fetch=fetch), {})
            fetch.assert_called_once()

    @patch("stock_assistant.briefing_feeds.build_opener")
    def test_optional_theme_transport_caps_reads_and_isolates_invalid_html(self, opener):
        response = opener.return_value.open.return_value.__enter__.return_value
        response.status = 200
        response.read1.side_effect = [b"<![bogus]>", b""]
        self.assertEqual(collect_themes(), {})
        self.assertEqual(response.read1.call_count, 2)
        self.assertTrue(all(0 < call.args[0] <= 65536 for call in response.read1.call_args_list))
        response.read.assert_not_called()
        request, = opener.return_value.open.call_args.args
        self.assertEqual(request.full_url, "https://finance.naver.com/sise/theme.naver?page=1")
        self.assertEqual(request.get_header("Accept"), "text/html")
        self.assertFalse(any("naver-client" in key.lower() for key, _ in request.header_items()))

    def test_theme_members_require_a_detail_table_and_a_complete_theme_link(self):
        def link(code, label):
            return f'<a href="/sise/sise_group_detail.naver?type=theme&amp;no={code}">{label}</a>'

        def row(code):
            return f'<tr><td class="name"><a href="/item/main.naver?code={code}">예시</a></td></tr>'

        listing = (link(1, "게임") + '<table class="type_1 extra"><tr><td>'
                   + link(2, "<span>HBM</span> 장비") + link(3, "정보<span>보안</span>")
                   + link(4, "원전") + "</td></tr></table>")
        group = ('<table class="sidebar">' + row("111111") + '</table><table class="type_5">'
                 + row("222222") + '<tr><td><table>' + row("333333") + "</table></td></tr></table>" + row("444444"))
        maintenance = ('<h1>서비스 점검</h1><table>' + row("555555") + '</table>'
                       + '<aside><table class="type_5">' + row("666666") + '</table></aside>'
                       + '<div id="aside"><div><table class="type_5">' + row("777777") + '</table></div></div>')
        fetch = Mock(side_effect=[BinaryResponse(200, html.encode()) for html in (listing, group, maintenance)])
        self.assertEqual(collect_themes(fetch=fetch), {"222222": ["정보보안"]})
        self.assertEqual([c.kwargs["query"]["no"] for c in fetch.call_args_list[1:]], ["3", "4"])
        fetch = Mock(return_value=BinaryResponse(200, link(1, "게임").encode()))
        self.assertEqual(collect_themes(fetch=fetch), {})
        fetch.assert_called_once()

    @patch("stock_assistant.briefing_feeds.build_opener")
    def test_theme_response_deadline_is_shared_across_slow_chunks(self, opener):
        response = opener.return_value.open.return_value.__enter__.return_value
        response.status = 200
        elapsed = 0.0

        def read_chunk(size):
            nonlocal elapsed
            elapsed += 1.5
            self.assertLessEqual(elapsed, 6)
            return b"<td>"

        response.read1.side_effect = read_chunk
        with patch("stock_assistant.briefing_feeds.monotonic", side_effect=lambda: elapsed):
            self.assertEqual(collect_themes(), {})
        self.assertEqual(response.read1.call_count, 4)
        self.assertEqual(response.fp.raw._sock.settimeout.call_args.args, (1.5,))
        opener.return_value.open.return_value.__exit__.assert_called_once()

    @patch("stock_assistant.briefing_feeds.build_opener")
    def test_theme_page_stops_reading_immediately_after_size_cap(self, opener):
        response = opener.return_value.open.return_value.__enter__.return_value
        response.status = 200
        response.read1.side_effect = lambda size: b"x" * size
        self.assertEqual(collect_themes(), {})
        self.assertEqual(sum(call.args[0] for call in response.read1.call_args_list), 2_000_001)

    def test_krx_all_market_prices_filter_and_normalize_delayed_and_close_rows(self):
        row = dict(ISU_ABBRV="예시기업", SECT_TP_NM="일반", TDD_CLSPRC="12,345", FLUC_RT="-1.25",
                   ACC_TRDVOL="1,200", ACC_TRDVAL="14,000,100", MKTCAP="123,456,789")
        rows = [dict(row, ISU_SRT_CD=f"{i:06}", MKT_NM=market)
                for i, market in enumerate(("KOSPI", "KOSDAQ", "KOSDAQ GLOBAL", "KONEX"), 1)]
        for i, bad in enumerate(({"ACC_TRDVOL": "0"}, {"FLUC_RT": "NaN"}, {"FLUC_RT": "-100"},
                                 {"TDD_CLSPRC": "0"}, {"ACC_TRDVAL": "-1"}, {"TRD_DD": "20250101"}), 5):
            rows.append(dict(rows[0], ISU_SRT_CD=f"{i:06}", **bad))
        for phase, clock, expected, source, delay in (
                ("INTRADAY", "PM 02:18:53", "14:18:53", "KRX_DELAYED", 20),
                ("CLOSE", "PM 06:10:00", "18:10:00", "KRX_EOD", 0)):
            with self.subTest(phase=phase):
                fetch = Mock(return_value=JsonResponse(200, {"OutBlock_1": rows,
                             "CURRENT_DATETIME": "2025.01.02 " + clock}))
                data = collect_krx_market_prices("2025-01-02", phase=phase, fetch=fetch)
                fetch.assert_called_once()
                self.assertEqual(fetch.call_args.kwargs, {"headers": EXPECTED_KRX_HEADERS, "timeout_seconds": 5,
                    "form": {"bld": "dbms/MDC/STAT/standard/MDCSTAT01501", "mktId": "ALL", "trdDd": "20250102",
                             "share": "1", "money": "1", "csvxls_isNo": "false", "locale": "ko_KR"}})
                self.assertTrue(data["present"])
                self.assertEqual((data["session"], data["source"], data["delayed"], data["delay_minutes"]),
                                 ("2025-01-02", source, bool(delay), delay))
                self.assertEqual(data["as_of"], f"2025-01-02T{expected}+09:00")
                self.assertEqual(data["untraded_count"], 1)
                self.assertEqual(set(data["untraded_rows"]), {"000005"})
                self.assertEqual({s: r["market"] for s, r in data["rows"].items()},
                                 {"000001": "KOSPI", "000002": "KOSDAQ", "000003": "KOSDAQ"})
                self.assertEqual(data["rows"]["000001"], dict(symbol="000001", name="예시기업", market="KOSPI",
                    sector_type="일반", close=Decimal("12345"), change_pct=Decimal("-1.25"), volume=1200,
                    turnover=14000100, market_cap=123456789))

    def test_krx_clock_checks_response_against_receipt_instead_of_request_start(self):
        start = NOW.replace(hour=12, minute=5)
        received = start + timedelta(seconds=2)
        row = dict(ISU_SRT_CD="005930", MKT_NM="KOSPI", TDD_CLSPRC="105", FLUC_RT="5",
                   ACC_TRDVOL="100", ACC_TRDVAL="10500")
        for second in (1, 5):
            with self.subTest(second=second):
                payload = {"OutBlock_1": [row], "CURRENT_DATETIME": f"2025.01.03 PM 12:05:0{second}"}
                fetch = Mock(return_value=JsonResponse(200, payload))

                def clock():
                    fetch.assert_called_once()
                    return received

                result = collect_krx_market_prices("2025-01-03", cutoff=start, clock=clock, fetch=fetch)
                if second == 1:
                    self.assertTrue(result["present"])
                    self.assertEqual(result["as_of"], "2025-01-03T12:05:01+09:00")
                    self.assertEqual(set(result["rows"]), {"005930"})
                else:
                    self.assertEqual(result, {"present": False})

    def test_krx_prices_require_session_and_phase_time_at_or_before_cutoff(self):
        row = dict(ISU_SRT_CD="005930", MKT_NM="KOSPI", TDD_CLSPRC="105", FLUC_RT="5",
                   ACC_TRDVOL="100", ACC_TRDVAL="10500", TRD_DD="20250103")
        noon = NOW.replace(hour=12, minute=0)
        for phase, cutoff, stamp in (
                ("CLOSE", CLOSE, "2025.01.03 AM 11:59:00"),
                ("CLOSE", CLOSE, "2025.01.02 PM 06:10:00"),
                ("CLOSE", CLOSE + timedelta(days=1), "2025.01.04 PM 06:10:00"),
                ("CLOSE", CLOSE, "2025.01.03 PM 06:10:01"),
                ("CLOSE", CLOSE, None),
                ("INTRADAY", noon, "2025.01.03 AM 08:59:00"),
                ("INTRADAY", noon, "2025.01.03 PM 12:00:01")):
            with self.subTest(phase=phase, stamp=stamp):
                payload = {"OutBlock_1": [row]}
                if stamp is not None:
                    payload["CURRENT_DATETIME"] = stamp
                fetch = Mock(return_value=JsonResponse(200, payload))
                self.assertEqual(collect_krx_market_prices("2025-01-03", phase=phase, cutoff=cutoff, fetch=fetch),
                                 {"present": False})

    def test_krx_prices_isolate_empty_and_failed_responses(self):
        for fetch in (Mock(return_value=JsonResponse(200, {"OutBlock_1": []})),
                      Mock(return_value=JsonResponse(503, {})), Mock(side_effect=NetworkError("offline"))):
            self.assertEqual(collect_krx_market_prices("2025-01-02", fetch=fetch), {"present": False})

    def test_index_stock_count_requires_positive_integer(self):
        data = collect_kr_flow(NOW, "PRE_MARKET", "2025-01-02", fetch=kr_fixture)
        for count in (803, 0, -1, True, "803", 2.5):
            with self.subTest(count=count):
                data["kospi"]["stock_count"] = count
                index = clean_market_overview(data, NOW)["kospi"]
                if count == 803:
                    self.assertEqual(index["stock_count"], 803)
                else:
                    self.assertNotIn("stock_count", index)

    def test_request_diagnostics_count_rows_per_parser_without_payloads(self):
        def fetch(url, **kwargs):
            form = kwargs.get("form")
            if not form:
                return kr_fixture(url, **kwargs)
            self.assertEqual(kwargs.pop("headers"), EXPECTED_KRX_HEADERS)
            key = "output"
            if form["bld"].endswith("03901"):
                key = "block1"
                row = {"ISU_SRT_CD": "005930", "IDX_IND_NM": "철강"}
            else:
                row = kr_fixture(url, **kwargs).payload[key][0]
            return JsonResponse(200, {key: [row, dict(row, TRD_DD="20250101"),
                                           {"TRD_DD": "20250102", "contents": "private-body"}],
                                      "access_token": "private-token"})

        with self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
            collect_kr_flow(NOW, "PRE_MARKET", "2025-01-02", fetch=fetch)
            self.assertEqual(collect_sectors("2025-01-02", fetch=fetch), {"005930": "철강"})
        for endpoint in ("MDCSTAT02202", "MDCSTAT02401", "MDCSTAT03901"):
            records = [r for r in logs.records if getattr(r, "endpoint", None) == endpoint]
            self.assertEqual(len(records), 2)
            for r in records:
                undated = int(endpoint != "MDCSTAT02202")
                self.assertEqual((r.raw_rows, r.date_matched_rows, r.undated_rows, r.valid_rows),
                                 (3, 2-undated, undated, 1))
                self.assertEqual(r.http_status, 200)
                self.assertIn("block1" if endpoint.endswith("03901") else "output", r.response_keys)
                self.assertNotIn("private-", str(vars(r)))

    def test_undated_rows_still_parse_but_only_explicit_matching_dates_are_counted(self):
        row = {"ISU_SRT_CD": "005930", "IDX_IND_NM": "철강"}
        response = JsonResponse(200, {"block1": [
            row, dict(row, ISU_SRT_CD="000660", BAS_DD="20250102"),
            dict(row, ISU_SRT_CD="000001", TRD_DD="2025/01/02"),
            dict(row, ISU_SRT_CD="000002", BAS_DD="20250101")]})
        with self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
            sectors = collect_sectors("2025-01-02", fetch=Mock(return_value=response))
        self.assertEqual(set(sectors), {"005930", "000660", "000001"})
        self.assertEqual(len(logs.records), 2)
        for r in logs.records:
            self.assertEqual((r.raw_rows, r.date_matched_rows, r.undated_rows, r.valid_rows), (4, 2, 1, 3))

    def test_request_failure_distinguishes_status_from_transport_exception(self):
        fetch = Mock(side_effect=[JsonResponse(503, {"error": "private-body"}), TimeoutError("private-token")])
        with self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
            self.assertEqual(collect_sectors("2025-01-02", fetch=fetch), {})
        http, transport = logs.records
        self.assertEqual((http.endpoint, http.http_status), ("MDCSTAT03901", 503))
        self.assertEqual(transport.exception, "TimeoutError")
        self.assertNotEqual(http.stage, transport.stage)
        self.assertNotIn("private-", str(logs.output))

    def test_us_indices_featured_and_per_request_deadline(self):
        def fetch(url, *, query, timeout_seconds):
            self.assertEqual(timeout_seconds, 5)
            self.assertEqual(query["range"], "1d")
            code = unquote(url.split("/")[-1])
            return JsonResponse(200, chart(code))
        result = collect_us_market(NOW, fetch=fetch)
        self.assertEqual([row["code"] for row in result["indices"]], list(US_INDICES))
        self.assertEqual([row["symbol"] for row in result["featured"]], list(US_FEATURED))
        self.assertEqual(result["indices"][0]["change_pct"], 2.5)
        self.assertIn("다우 +2.50%", result["summary"])
        self.assertEqual(datetime.fromisoformat(result["as_of"]), US_TIME)

    def test_failure_isolated_and_no_cross_day_mixing(self):
        def partial(url, **kwargs):
            code = unquote(url.split("/")[-1])
            if code == "^IXIC":
                raise TimeoutError()
            if code == "^GSPC":
                return JsonResponse(200, {"chart": {"result": None}})
            return JsonResponse(200, chart(code, US_TIME - timedelta(days=int(code in ("^SOX", "INTC")))))
        result = collect_us_market(NOW, fetch=partial)
        self.assertEqual([row["name"] for row in result["indices"]], ["다우"])
        self.assertNotIn("INTC", [row["symbol"] for row in result["featured"]])
        for exc in (TimeoutError(), NetworkError("missing"), ValueError("invalid body"), IncompleteRead(b"")):
            fetch = Mock(side_effect=exc)
            self.assertEqual(collect_us_market(NOW, fetch=fetch), {"present": False})
            self.assertEqual(collect_kr_flow(NOW, "PRE_MARKET", "2025-01-02", fetch=fetch), {"present": False})
            self.assertLessEqual(fetch.call_count, 15)

    def test_intraday_tick_after_batch_start_requires_actual_receipt_and_same_session(self):
        start = NOW.replace(hour=12, minute=0)
        tick, received = start + timedelta(seconds=2), start + timedelta(seconds=3)

        def fetch(url, **kwargs):
            if "/index/" not in url:
                return JsonResponse(200, {"output": []})
            traded = tick if "KOSPI" in url else received + timedelta(seconds=1)
            return JsonResponse(200, {"closePrice": "2,500", "fluctuationsRatio": "1.23",
                                      "localTradedAt": traded.isoformat()})

        self.assertFalse(collect_kr_flow(start, "INTRADAY", fetch=fetch)["present"])
        data = collect_kr_flow(start, "INTRADAY", fetch=fetch, clock=lambda: received)
        self.assertEqual(datetime.fromisoformat(data["as_of"]), received)
        self.assertEqual(datetime.fromisoformat(data["kospi"]["as_of"]), tick)
        self.assertNotIn("kosdaq", data)
        data["kospi"]["as_of"] = (tick - timedelta(days=1)).isoformat()
        self.assertFalse(clean_market_overview(data, received)["present"])

    def test_us_index_time_cannot_be_hidden_by_an_earlier_envelope(self):
        future = NOW + timedelta(seconds=1)
        index = {"code": "^DJI", "value": 42000, "change_pct": 1}
        data = {"present": True, "as_of": NOW.isoformat(), "indices": [
            dict(index, as_of=future.isoformat()),
            dict(index, code="^GSPC", regularMarketTime=int(future.timestamp())),
            dict(index, code="^IXIC", as_of=NOW.isoformat()),
        ]}
        result = clean_us_market(data, NOW)
        self.assertEqual([row["code"] for row in result["indices"]], ["^IXIC"])
        data["indices"].pop()
        self.assertEqual(clean_us_market(data, NOW), {"present": False})

    def test_us_featured_filters_future_observations_per_symbol(self):
        data = {"present": True, "as_of": NOW.isoformat(),
                "indices": [{"code": "^DJI", "value": 42000, "change_pct": 1}],
                "featured": [
                    {"symbol": "NVDA", "change_pct": 3, "as_of": (NOW + timedelta(seconds=1)).isoformat()},
                    {"symbol": "AMD", "change_pct": 2, "as_of": NOW.isoformat()},
                    {"symbol": "INTC", "change_pct": -1},
                ]}
        featured = clean_us_market(data, NOW)["featured"]
        self.assertEqual([item["symbol"] for item in featured], ["AMD", "INTC"])
        self.assertEqual(datetime.fromisoformat(featured[0]["as_of"]), NOW)

    def test_corrupt_nonfinite_or_future_is_not_evidence(self):
        for value in (None, {}, [], {"chart": {"result": [False]}}, chart("^IXIC"),
                      chart("^DJI", NOW + timedelta(seconds=1)), chart("^DJI", US_TIME-timedelta(days=10)),
                      chart("^DJI", chartPreviousClose=0), chart("^DJI", regularMarketPrice=float("inf"))):
            self.assertIsNone(parse_us_chart(value, "^DJI", NOW))
        for value in (None, float("nan"), float("inf"), "1e99999", 10**100, True, "1,0", {}, "\udfff"):
            self.assertIsNone(parse_kr_index({"closePrice": value, "fluctuationsRatio": 1,
                              "localTradedAt": NOW.isoformat()}, "KOSPI", NOW))
            self.assertEqual(parse_investors({"output": [{"INVST_TP_NM": "개인", "TRDVAL_NETBUY": value}]},
                                              "2025-01-02"), {})
            self.assertEqual(parse_buys({"output": [{"ISU_SRT_CD": "000001", "ISU_ABBRV": "회사",
                                                     "NETBUY_TRDVAL": value}]}, "2025-01-02"), [])
        self.assertIsNone(parse_kr_index({"closePrice": 2300, "fluctuationsRatio": 1,
                          "localTradedAt": CLOSE.isoformat()}, "KOSPI", NOW))
        self.assertEqual(parse_investors({"output": [{"INVST_TP_NM": "개인", "TRDVAL_NETBUY": 100,
                                                        "BAS_DD": "20250103"}]}, "2025-01-02"), {})

    def test_kr_indices_flows_ranks_and_intersection_of_full_lists(self):
        result = collect_kr_flow(NOW, "PRE_MARKET", "2025-01-02", fetch=kr_fixture)
        for market in ("kospi", "kosdaq"):
            self.assertEqual(result[market]["value"], 2599.8)
            self.assertEqual(result[market]["change_pct"], -0.26)
            self.assertEqual(result["investor_flow"][market], {"institution": -1000, "foreign": 0, "retail": 1000})
        self.assertEqual([row["name"] for row in result["foreign_top_buys"]], ["종목1", "종목3", "종목2"])
        self.assertEqual([row["name"] for row in result["institution_top_buys"]], ["종목4", "종목6", "종목5"])
        self.assertEqual(result["dual_buys"], [{"symbol": "000007", "name": "종목7", "net_buy": 100}])
        result["investor_flow"]["kospi"]["retail"] = float("inf")
        result["dual_buys"][0]["name"] = "\udfff"
        clean = clean_market_overview(result, NOW)
        self.assertNotIn("retail", clean["investor_flow"]["kospi"])
        self.assertEqual(clean["dual_buys"], [])
        json.dumps(clean, ensure_ascii=False, allow_nan=False).encode()
        self.assertFalse(clean_us_market({"as_of": NOW.isoformat(), "present": True, "indices": [
            {"code": "^DJI", "value": float("nan"), "change_pct": 2}]}, NOW)["present"])

    def test_krx_mock_delegates_to_legacy_fetch_without_headers(self):
        for mode in ("side_effect", "wraps"):
            with self.subTest(mode=mode):
                fetch = Mock(**{mode: kr_fixture})
                result = collect_kr_flow(NOW, "PRE_MARKET", "2025-01-02", fetch=fetch)
                self.assertEqual(fetch.call_count, 6)
                self.assertEqual(result["investor_flow"]["kospi"]["institution"], -1000)
                self.assertEqual(result["dual_buys"][0]["symbol"], "000007")

    @patch("stock_assistant.briefing_feeds.post_form_json")
    @patch("stock_assistant.briefing_feeds.get_json", side_effect=kr_fixture)
    def test_read_only_krx_form_and_naver_index_transports(self, naver, krx):
        def post(url, *, form, headers, timeout_seconds):
            self.assertEqual(headers, EXPECTED_KRX_HEADERS)
            if form["bld"].endswith("03901"):
                self.assertEqual(timeout_seconds, 5)
                return JsonResponse(200, {"block1": [{"ISU_SRT_CD": "005930", "IDX_IND_NM": "철강"}]})
            return kr_fixture(url, form=form, timeout_seconds=timeout_seconds)

        krx.side_effect = post
        result = collect_kr_flow(NOW, "PRE_MARKET", "2025-01-02")
        self.assertEqual(naver.call_count, 2)
        self.assertEqual(krx.call_count, 4)
        self.assertEqual(collect_sectors("2025-01-02"), {"005930": "철강"})
        self.assertEqual(krx.call_count, 6)
        self.assertEqual(result["investor_flow"]["kospi"]["institution"], -1000)
        self.assertEqual(result["dual_buys"][0]["symbol"], "000007")
        self.assertEqual(parse_investors({"output": [{"INVST_TP_NM": "기관합계", "NETBID_TRDVAL": "10"},
                                                       {"INVST_TP_NM": "금융투자", "NETBID_TRDVAL": "5"}]},
                                         "2025-01-02"), {"institution": 10})


class FeedStorageTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("stock_assistant.market_briefing.collect_themes", return_value={}))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.stock = root / "stock.sqlite3"
        self.research = root / "research.sqlite3"
        self.repository = StockRepository(self.stock)
        self.store = ResearchData(self.research, source_database=self.stock)
        self.options = {"stock_db": self.stock, "research_db": self.research, "ai_mode": "off"}

    @patch("stock_assistant.market_briefing.collect_sectors", return_value={})
    @patch("stock_assistant.market_briefing.collect_kr_flow")
    @patch("stock_assistant.market_briefing.collect_us_market")
    def test_publish_persists_then_reuses_without_live_calls(self, collect_us, collect_kr, sectors):
        now = datetime.now(timezone.utc) - timedelta(seconds=1)
        yesterday = (now.astimezone(KST).date()-timedelta(days=1)).isoformat()
        collect_us.return_value = {"present": True, "as_of": now.isoformat(), "indices": [
            {"code": "^DJI", "value": 42000, "change_pct": 2.0}], "featured": []}
        collect_kr.return_value = {"present": True, "as_of": now.isoformat(), "session": yesterday,
                                   "kospi": {"value": 2500, "change_pct": 0.1}}
        result = publish_market_briefing("pre-market", **self.options, live_feeds="auto")
        stamp = datetime.fromisoformat(result["observed_at"])
        for kind, symbol, field in (("briefing_us_market", "US", "us_market"),
                                    ("briefing_kr_flow", "KR", "market_overview")):
            self.assertTrue(result[field]["present"])
            stored = self.store.latest(kind, symbol, as_of=stamp)["payload"]
            if kind == "briefing_kr_flow":
                self.assertNotIn("phase", result[field])
                self.assertEqual(stored, dict(result[field], phase="PRE_MARKET"))
            else:
                self.assertEqual(stored, result[field])
        before = self.research.read_bytes()
        cached = build_market_briefing("pre-market", **self.options, as_of=stamp, live_feeds="auto")
        self.assertEqual(self.research.read_bytes(), before)
        self.assertEqual(cached["us_market"], result["us_market"])
        self.assertEqual(cached["market_overview"], result["market_overview"])
        self.assertFalse(build_market_briefing("intraday", **self.options, as_of=stamp)["market_overview"]["present"])
        collect_us.assert_called_once()
        collect_kr.assert_called_once()
        sectors.assert_called_once()

    @patch("stock_assistant.market_briefing.collect_sectors", return_value={})
    @patch("stock_assistant.market_briefing.collect_us_market", return_value={})
    @patch("stock_assistant.market_briefing.collect_kr_flow")
    def test_live_index_preserved_and_only_matching_saved_flows_fill_gaps(self, kr, us, sectors):
        cached = collect_kr_flow(NOW, "PRE_MARKET", "2025-01-02", fetch=kr_fixture)
        kr.return_value = {"present": True, "as_of": NOW.isoformat(), "session": "2025-01-02",
                           "kospi": dict(cached["kospi"], value=3131)}
        def read():
            with patch("stock_assistant.market_briefing.datetime", wraps=datetime) as clock:
                clock.now.return_value = NOW
                return build_market_briefing("pre-market", live_feeds="auto", **self.options)["market_overview"]

        for override in ({"phase": "INTRADAY"}, {"session": "2024-12-30"},
                         {"as_of": (NOW+timedelta(seconds=1)).isoformat()}):
            self.store.put("briefing_kr_flow", "KR", {**cached, "phase": "PRE_MARKET", **override}, observed_at=NOW)
        rejected = read()
        for key in ("foreign_top_buys", "institution_top_buys", "dual_buys"):
            self.assertFalse(rejected[key])
        self.store.put("briefing_kr_flow", "KR", dict(cached, phase="PRE_MARKET"), observed_at=NOW)
        merged = read()
        self.assertEqual(merged["kospi"]["value"], 3131)
        for key in ("investor_flow", "foreign_top_buys", "institution_top_buys", "dual_buys"):
            self.assertEqual(merged[key], cached[key])
        kr.return_value["investor_flow"] = {"kospi": {"foreign": 12345}}
        self.assertEqual(read()["investor_flow"]["kospi"]["foreign"], 12345)

    @patch("stock_assistant.market_briefing.collect_sectors", return_value={})
    @patch("stock_assistant.market_briefing.collect_kr_flow")
    def test_close_live_index_requires_explicit_close_phase_to_merge_1531_flow(self, kr, sectors):
        self.enterContext(patch("stock_assistant.market_briefing.collect_krx_market_prices", return_value={}))
        stamp = CLOSE.replace(hour=15, minute=31)
        kr.return_value = {"present": True, "session": "2025-01-03", "as_of": CLOSE.isoformat(),
                           "kospi": {"as_of": stamp.replace(minute=30).isoformat(),
                                     "value": 3131, "change_pct": 0.4}}
        cached = {"present": True, "session": "2025-01-03", "as_of": stamp.isoformat(),
                  "investor_flow": {"kospi": {"foreign": 123}},
                  "foreign_top_buys": [{"symbol": "005930", "name": "예시기업", "net_buy": 123}]}
        with patch("stock_assistant.market_briefing.datetime", wraps=datetime) as clock:
            clock.now.return_value = CLOSE
            for phase in (None, "INTRADAY", "CLOSE"):
                with self.subTest(phase=phase):
                    row = dict(cached, phase=phase) if phase else cached
                    self.store.put("briefing_kr_flow", "KR", row, observed_at=stamp)
                    result = build_market_briefing("close", live_feeds="auto", **self.options)["market_overview"]
                    self.assertEqual(result["kospi"]["value"], 3131)
                    self.assertEqual(result["investor_flow"], cached["investor_flow"] if phase == "CLOSE" else {})
                    self.assertEqual(result["foreign_top_buys"], cached["foreign_top_buys"] if phase == "CLOSE" else [])

    def test_unusable_cache_cannot_hide_prior_qualified_observation(self):
        row = collect_kr_flow(NOW, "PRE_MARKET", "2025-01-02", fetch=kr_fixture)
        self.store.put("briefing_kr_flow", "KR", row, observed_at=NOW)
        self.store.put("briefing_kr_flow", "KR", {**row, "as_of": CLOSE.isoformat()}, observed_at=NOW)
        self.store.put("briefing_kr_flow", "KR", {**row, "synthetic": True}, observed_at=NOW)
        self.store.put("briefing_kr_flow", "KR", {"present": False}, observed_at=NOW)
        result = build_market_briefing("pre-market", as_of=NOW, **self.options)
        self.assertEqual(result["market_overview"], row)
        self.assertFalse(build_market_briefing("pre-market", as_of=NOW+timedelta(days=10),
                                               **self.options)["market_overview"]["present"])

    def test_close_checks_individual_index_ticks_even_when_fetched_at_1810(self):
        index = {"value": 2500, "change_pct": 0.5}
        stamp = CLOSE.replace(hour=15, minute=30)
        record = {"present": True, "as_of": CLOSE.isoformat(), "session": "2025-01-03",
                  "kospi": dict(index, as_of=stamp.replace(hour=12, minute=0).isoformat()),
                  "kosdaq": dict(index, as_of=stamp.isoformat())}
        self.store.put("briefing_kr_flow", "KR", record, observed_at=CLOSE)
        overview = build_market_briefing("close", as_of=CLOSE, **self.options)["market_overview"]
        self.assertNotIn("kospi", overview)
        self.assertEqual(datetime.fromisoformat(overview["kosdaq"]["as_of"]), stamp)
        record["kospi"]["market_status"] = "CLOSE"
        record["kospi"]["as_of"] = stamp.isoformat()
        record["kosdaq"]["as_of"] = (CLOSE + timedelta(seconds=1)).isoformat()
        self.store.put("briefing_kr_flow", "KR", record, observed_at=CLOSE)
        overview = build_market_briefing("close", as_of=CLOSE, **self.options)["market_overview"]
        self.assertIn("kospi", overview)
        self.assertNotIn("kosdaq", overview)
        record["kospi"] = dict(index, localTradedAt="2025-01-03T15:29:59")
        self.assertFalse(clean_market_overview(record, CLOSE, closing=True)["present"])

    def test_close_flag_cannot_override_a_pre_1530_kst_tick(self):
        index = {"value": 2500, "change_pct": 0.5, "market_status": "CLOSE"}
        record = {"present": True, "session": "2025-01-03", "as_of": CLOSE.isoformat(),
                  "kospi": dict(index, as_of="2025-01-03T12:00:00+09:00"),
                  "kosdaq": dict(index, as_of="2025-01-03T06:29:59Z")}
        self.store.put("briefing_kr_flow", "KR", record, observed_at=CLOSE)
        self.assertFalse(build_market_briefing("close", as_of=CLOSE, **self.options)["market_overview"]["present"])
        record["kosdaq"]["as_of"] = "2025-01-03T06:30:00Z"
        result = clean_market_overview(record, CLOSE, closing=True)
        self.assertNotIn("kospi", result)
        self.assertIn("kosdaq", result)

    def _bars(self):
        with closing(sqlite3.connect(self.stock)) as db, db:
            for n in range(1, 6):
                symbol = f"{n:06}"
                db.execute("INSERT INTO securities VALUES(?,?)", (symbol, json.dumps(
                    {"name": f"테스트{n}", "market": "KOSPI" if n <= 3 else "KOSDAQ", "industry": "반도체"})))
                for day, price in ((2, 100), (3, 110)):
                    stamp = NOW.replace(day=day, hour=16, minute=0)
                    p = Decimal(price)
                    db.execute("INSERT INTO ohlcv VALUES(?,?,?,?)", (symbol, stamp.date().isoformat(), stamp.isoformat(),
                               json.dumps({"close": str(p), "volume": 100})))

    def _quote(self, n, price, at, received=None):
        self.repository.save_market_quotes([MarketQuote(
            f"{n:06}", Decimal(price), "KRW", at, received or at, TOSS_SOURCE)])

    @patch("stock_assistant.market_briefing._hermes")
    def test_close_issues_and_expanded_peers_use_only_the_requested_price_window(self, hermes):
        self._bars()
        after = CLOSE.replace(hour=18, minute=0)
        with closing(sqlite3.connect(self.stock)) as db, db:
            for n, name in enumerate(("삼성전자", "SK하이닉스", "한미반도체"), 1):
                db.execute("UPDATE securities SET payload_json=? WHERE symbol=?",
                           (json.dumps(dict(name=name, market="KOSPI")), f"{n:06}"))
                db.execute("UPDATE ohlcv SET payload_json=? WHERE symbol=? AND trade_date='2025-01-03'",
                           (json.dumps(dict(close=102, volume=100)), f"{n:06}"))
        self._quote(1, "107.10", after)
        self._quote(2, "105.06", after)
        hermes.return_value = dict(headline="관찰 종목", summary="장별 비교", checkpoints=["다음 거래일"],
                                   issues=[dict(title=title, detail=detail, stocks=[dict(symbol="000001")])
                                           for title, detail in (("시간외 HBM", "삼성전자 +5% 상승 마감"),
                                                                 ("정규장 HBM", "삼성전자 +2% 상승"),
                                                                 ("시간외 HBM", "삼성전자 +2% 상승"))])
        result = build_market_briefing("close", as_of=CLOSE, **dict(self.options, ai_mode="hermes"))
        self.assertEqual(result["generator"], "HERMES_AI")
        self.assertEqual(result["data_status"]["after_hours"], "OBSERVED")
        self.assertEqual([issue["title"] for issue in result["issues"]], ["시간외 HBM", "정규장 HBM"])
        self.assertEqual([[(s["name"], s["change_pct"]) for s in issue["stocks"]] for issue in result["issues"]],
                         [[("삼성전자", 5), ("SK하이닉스", 3)],
                          [("삼성전자", 2), ("SK하이닉스", 2), ("한미반도체", 2)]])

    def test_pre_to_noon_then_regular_close_and_after_hours_are_distinct(self):
        self._bars()
        pre = NOW.replace(minute=30)
        noon = NOW.replace(hour=12, minute=0)
        after = NOW.replace(hour=18, minute=0)
        for n, price in enumerate((105, 103, 99, 101, 100), 1):
            self._quote(n, price, pre)
            self._quote(n, 200, pre+timedelta(seconds=1))
            self._quote(n, 110 - n, noon)
            self._quote(n, 120 - n, after)
        self._quote(1, 200, after+timedelta(minutes=4))
        self.store.put("recent_archive_article", "000001", {
            "title": "테스트1, 생산라인 증설", "published_at": (after-timedelta(minutes=5)).isoformat(),
        }, observed_at=after)
        self.store.put("recent_archive_article", "000001", {
            "title": "18시 이후 발표", "published_at": (after+timedelta(minutes=1)).isoformat(),
        }, observed_at=CLOSE)
        self.store.put("briefing_kr_flow", "KR", {
            "present": True, "as_of": noon.isoformat(), "session": "2025-01-03",
            "kospi": {"value": 2510, "change_pct": 0.4}, "kosdaq": {"value": 740, "change_pct": 1},
        }, observed_at=noon)
        before = self.stock.read_bytes()
        morning = publish_market_briefing("pre-market", as_of=NOW, **self.options)
        snapshot = morning["pre_market"]
        self.assertEqual(datetime.fromisoformat(snapshot["as_of"]), pre)
        self.assertEqual(snapshot["base_session"], "2025-01-02")
        self.assertEqual((snapshot["up_count"], snapshot["down_count"], snapshot["count"]), (3, 1, 5))
        self.assertEqual([r["change_pct"] for r in snapshot["leaders"]], [5, 3, 1])
        self.assertEqual(snapshot["leaders"][0]["description"], "반도체")
        self.assertEqual(snapshot["leaders"][0]["theme"], "반도체·HBM")
        mid = publish_market_briefing("intraday", as_of=noon, **self.options)
        self.assertTrue(mid["intraday_snapshot"]["present"])
        self.assertEqual(mid["distribution"]["up"], 5)
        self.assertEqual(mid["distribution"]["equal_weight_avg_pct"], 7)
        self.assertEqual(mid["market_overview"]["kospi"]["equal_avg_pct"], 8)
        self.assertEqual(mid["market_overview"]["kosdaq"]["equal_avg_pct"], 5.5)
        self.assertEqual(mid["movers"]["gainers"][0]["change_pct"], 9)
        self.assertEqual(mid["movers"]["turnover"], [])
        follow = mid["issue_followup"][0]
        self.assertEqual(datetime.fromisoformat(follow["prev_as_of"]), pre)
        self.assertEqual((follow["prev_pct"], follow["current_pct"]), (5, 9))
        close = publish_market_briefing("close", as_of=CLOSE, **self.options)
        self.assertEqual(close["issue_followup"][0]["current_pct"], 10)
        self.assertFalse(close["market_overview"]["present"], "noon index cannot stand in for closing data")
        self.assertEqual(close["distribution"]["equal_weight_avg_pct"], 10)
        self.assertEqual(close["after_hours"]["base_session"], "2025-01-03")
        self.assertEqual([r["change_pct"] for r in close["after_hours"]["leaders"]], [8.18, 7.27, 6.36])
        self.assertEqual(close["after_hours"]["leaders"][0]["reason"], "테스트1, 생산라인 증설")
        self.assertEqual(close["after_hours"]["leaders"][1]["reason"], "이유가 될 뉴스가 안 보여요")
        self.assertEqual(self.stock.read_bytes(), before)

    def test_incompatible_morning_baseline_or_corrupt_timestamp_is_not_compared_or_serialized(self):
        self._bars()
        pre = NOW.replace(minute=30)
        noon = NOW.replace(hour=12, minute=0)
        self._quote(1, 105, pre)
        self._quote(1, 109, noon)
        saved = publish_market_briefing("pre-market", as_of=NOW, **self.options)
        for base, timestamp in (("2024-12-30", pre.isoformat()),
                                ("2025-01-02", pre.isoformat().replace("T", "\ud800")),
                                ("2025-01-02", "not-a-time")):
            with self.subTest(base=base, timestamp=ascii(timestamp)):
                row = {**saved, "pre_market": dict(saved["pre_market"], base_session=base, as_of=timestamp)}
                with closing(sqlite3.connect(self.research)) as db, db:
                    db.execute("UPDATE research_inputs SET payload_json=? WHERE input_id=?",
                               (json.dumps(row, ensure_ascii=True), saved["input_id"]))
                result = publish_market_briefing("intraday", as_of=noon, **self.options)
                self.assertEqual(result["issue_followup"], [])
                self.assertEqual(result["intraday_snapshot"]["base_session"], "2025-01-02")
                json.dumps(result, ensure_ascii=False).encode("utf-8")

    def test_stale_late_future_and_zero_volume_are_not_current_quotes(self):
        self._bars()
        target = NOW.replace(minute=30)
        self._quote(1, 110, target-timedelta(minutes=5, seconds=1))
        self._quote(2, 105, target, NOW+timedelta(seconds=1))
        self._quote(3, 104, target+timedelta(seconds=1))
        p = Decimal(103)
        self.repository.save_intraday_candles([
            IntradayCandle("000004", target, p, p, p, p, 0, "KRW", "1m", NOW, TOSS_SOURCE)])
        self.assertFalse(build_market_briefing("pre-market", as_of=NOW, **self.options)["pre_market"]["present"])
        self.repository.save_intraday_candles([
            IntradayCandle("000005", target, p, p, p, p, 100, "KRW", "1m", NOW, TOSS_SOURCE)])
        pre = build_market_briefing("pre-market", as_of=NOW, **self.options)["pre_market"]
        self.assertEqual((pre["count"], pre["universe_count"]), (1, 5))
        self.assertEqual(pre["leaders"][0]["symbol"], "000005")
        self.assertFalse(build_market_briefing("close", as_of=NOW, **self.options)["after_hours"]["present"])

    def test_daytrade_real_observation_path_skips_synthetic_ledgers(self):
        self._bars()
        noon = NOW.replace(hour=12, minute=0)
        for synthetic in (True, False):
            root = self.stock.parent / str(synthetic)
            session = root / "daily" / "2025-01-03"
            session.mkdir(parents=True)
            with closing(DaytradeLedger.create(session, synthetic=synthetic, quality=QualityPolicy(30, 30, 30))) as ledger:
                ledger.apply({"policy_version": POLICY_VERSION, "id": "test-price", "sequence": 1,
                              "at": noon.isoformat(), "kind": "MARKET", "data": {
                                  "feed": "price", "symbol": "000001", "received_monotonic": 1,
                                  "payload": {"lastPrice": "106", "timestamp": noon.isoformat(), "currency": "KRW"}}})
            before = ledger.path.read_bytes()
            with self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
                mid = build_market_briefing("intraday", as_of=noon, daytrade_root=root, **self.options)
            self.assertEqual(ledger.path.read_bytes(), before)
            self.assertEqual(mid["intraday_snapshot"]["present"], not synthetic)
            if not synthetic:
                counts = {r.stage: r.observed_count for r in logs.records}
                self.assertEqual((counts["read_stock"], counts["read_daytrade"]), (0, 1))
                self.assertEqual(mid["distribution"]["equal_weight_avg_pct"], 6)


class SnapshotContractTests(unittest.TestCase):
    def test_price_limit_applies_to_priority_and_candle_requests(self):
        base = {str(100000+i): (Decimal(100), None) for i in range(250)}
        prices = SessionPrices("PRE_MARKET", NOW, {"2025-01-02": base})
        fetch = Mock(side_effect=[JsonResponse(200, {"result": [
            dict(symbol="100249", lastPrice="101", currency="KRW", timestamp=NOW.replace(minute=30).isoformat())]}),
            JsonResponse(503, {})])
        prices.collect(fetch, ["100249"], max_symbols=2, clock=lambda: NOW, pause=lambda _: None)
        self.assertEqual(fetch.call_args_list[0].kwargs["query"]["symbols"], "100249,100000")
        self.assertEqual(fetch.call_args_list[1].kwargs["query"]["symbol"], "100000")
        self.assertEqual(prices.changes(), {"100249": 1})

    def test_close_base_requires_same_day_and_preserves_existing_close(self):
        prices = SessionPrices("CLOSE", CLOSE, {})
        closes = {"005930": Decimal(100)}
        prices.set_base("2025-01-02", closes)
        self.assertFalse(prices.base)
        prices.set_base("2025-01-03", closes)
        closes["005930"] = Decimal(200)
        prices.set_base("2025-01-03", closes)
        self.assertEqual(prices.base_day, "2025-01-03")
        self.assertEqual(prices.base, {"005930": Decimal(100)})

    def collect_batch(self, symbols, rows):
        prices = SessionPrices("PRE_MARKET", NOW, {"2025-01-02": {
            symbol: (Decimal(100), None) for symbol in symbols}})

        def fetch(url, *, query, timeout_seconds):
            if url.endswith("/prices"):
                self.assertEqual(query["symbols"], ",".join(symbols))
                return JsonResponse(200, {"result": rows})
            self.assertTrue(url.endswith("/candles"))
            return JsonResponse(503, {})

        with self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
            prices.collect(fetch, [], clock=lambda: NOW, pause=lambda _: None)
        return prices.changes(), logs.records

    def test_toss_missing_timestamp_is_invalid_and_explicit_null_is_untraded(self):
        row = {"symbol": "005930", "lastPrice": "102", "currency": "KRW"}
        for quote, expected in ((row, (1, 0)), (dict(row, timestamp=None), (0, 1))):
            with self.subTest(quote=quote):
                changes, records = self.collect_batch(["005930"], [quote])
                self.assertEqual(changes, {})
                summary, = [r for r in records if r.reason == "batch_summary"]
                self.assertEqual((summary.invalid, summary.untraded), expected)

    def test_partial_toss_batch_preserves_traded_rows_and_reports_counts(self):
        symbols = [str(100001 + i) for i in range(200)]
        rows = [{"symbol": symbol, "lastPrice": "102", "currency": "KRW",
                 "timestamp": NOW.replace(minute=30).isoformat()} for symbol in symbols]
        for i in range(5):
            rows[i]["timestamp"] = None if i % 2 == 0 else ""
        for invalid in (0, 1):
            with self.subTest(invalid=invalid):
                if invalid:
                    rows[5]["lastPrice"] = "broken"
                changes, records = self.collect_batch(symbols, rows)
                self.assertEqual(changes, {symbol: 2 for symbol in symbols[5 + invalid:]})
                summary, = [r for r in records if r.stage == "prices"]
                self.assertEqual((summary.untraded, summary.invalid, summary.accepted),
                                 (5, invalid, 195 - invalid))

    def test_toss_rejects_duplicate_or_unrequested_symbols_before_skipping_untraded(self):
        row = {"symbol": "005930", "lastPrice": "102", "currency": "KRW",
               "timestamp": NOW.replace(minute=30).isoformat()}
        other = dict(row, symbol="000660")
        for rows in ([row, other, dict(row, timestamp=None)], [row, dict(other, symbol="999999", timestamp="")]):
            for symbols in (["005930", "000660"], ["005930", "000660", "035420", "035720"]):
                with self.subTest(rows=rows, symbols=symbols):
                    changes, records = self.collect_batch(symbols, rows)
                    self.assertEqual(changes, {})
                    self.assertIn("symbol_set_mismatch", [r.reason for r in records])

    def test_empty_or_non_list_prices_are_normalization_errors(self):
        for rows in (None, {}, []):
            with self.subTest(rows=rows):
                changes, records = self.collect_batch(["005930"], rows)
                self.assertEqual(changes, {})
                self.assertIn("normalize", [r.stage for r in records])

    def test_nonempty_subset_keeps_quote_and_requests_candles_only_for_missing_symbol(self):
        quote = {"symbol": "005930", "lastPrice": "102", "currency": "KRW",
                 "timestamp": NOW.replace(minute=30).isoformat()}
        batch = Mock(side_effect=[JsonResponse(200, {"result": [quote]}), JsonResponse(503, {})])
        prices = SessionPrices("PRE_MARKET", NOW, {"2025-01-02": {
            "005930": (Decimal(100), None), "000660": (Decimal(100), None)}})
        with self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
            prices.collect(batch, [], clock=lambda: NOW, pause=lambda _: None)
        self.assertEqual(prices.changes(), {"005930": 2})
        summary, = [r for r in logs.records if r.reason == "batch_summary"]
        self.assertEqual((summary.accepted, summary.missing_from_response), (1, 1))
        self.assertNotIn("symbol_set_mismatch", [r.reason for r in logs.records])
        self.assertEqual(batch.call_count, 2)
        self.assertTrue(batch.call_args.args[0].endswith("/candles"))
        self.assertEqual(batch.call_args.kwargs["query"]["symbol"], "000660")

    def test_partial_first_batch_keeps_199_quotes_and_pauses_before_next_batch(self):
        symbols = [str(100001 + i) for i in range(201)]
        events = []

        def fetch(url, *, query, timeout_seconds):
            if url.endswith("/candles"):
                events.append(query["symbol"])
                return JsonResponse(503, {})
            requested = query["symbols"].split(",")
            events.append(len(requested))
            return JsonResponse(200, {"result": [
                {"symbol": symbol, "lastPrice": "102", "currency": "KRW",
                 "timestamp": NOW.replace(minute=30).isoformat()}
                for symbol in requested if symbol != symbols[0]]})

        prices = SessionPrices("PRE_MARKET", NOW, {"2025-01-02": {
            symbol: (Decimal(100), None) for symbol in symbols}})
        with self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
            prices.collect(fetch, [], clock=lambda: NOW, pause=events.append)
        self.assertEqual(events[:3], [200, 0.45, 1])
        self.assertEqual(events[-1], symbols[0])
        self.assertEqual(prices.changes(), {symbol: 2 for symbol in symbols[1:]})
        first, second = [r for r in logs.records if r.reason == "batch_summary"]
        self.assertEqual((first.accepted, first.missing_from_response, second.accepted), (199, 1, 1))

    def test_partial_prices_keep_35_second_deadline_for_next_batch_and_candles(self):
        row = {"symbol": "100001", "lastPrice": "102", "currency": "KRW",
               "timestamp": NOW.replace(minute=30).isoformat()}
        for count in (2, 201):
            prices = SessionPrices("PRE_MARKET", NOW, {"2025-01-02": {
                str(100001 + i): (Decimal(100), None) for i in range(count)}})
            fetch = Mock(return_value=JsonResponse(200, {"result": [row]}))
            with self.subTest(count=count), patch("stock_assistant.briefing_feeds.monotonic") as clock, \
                    self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
                clock.return_value = 0
                prices.collect(fetch, [], clock=lambda: NOW, pause=lambda _: setattr(clock, "return_value", 35.01))
                fetch.assert_called_once()
                self.assertEqual(logs.records[-1].reason, "deadline")
                self.assertEqual(prices.changes(), {"100001": 2})

    def test_missing_token_and_outside_window_are_distinct(self):
        for at, fetch, reason in ((NOW, None, "missing_token"), (CLOSE, Mock(), "outside_window")):
            prices = SessionPrices("PRE_MARKET", at, {"2025-01-02": {
                "005930": (Decimal(100), None), "000660": (Decimal(100), None)}})
            with self.subTest(reason=reason), self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
                prices.collect(fetch, [], clock=lambda: NOW, pause=lambda _: None)
                self.assertIn(reason, [r.reason for r in logs.records])
                self.assertEqual(logs.records[-1].observed_count, 0)
                self.assertEqual(prices.changes(), {})
                if at == CLOSE:
                    fetch.assert_not_called()

    def test_toss_prices_fall_back_to_completed_candle_without_backdating(self):
        data = SessionPrices("PRE_MARKET", NOW, {"2025-01-02": {"005930": (Decimal(100), None)}})
        def fetch(url, *, query, timeout_seconds):
            self.assertEqual(timeout_seconds, 5)
            if url.endswith("/prices"):
                self.assertEqual(query["symbols"], "005930")
                return JsonResponse(200, {"result": [{"symbol": "005930", "lastPrice": "200",
                                                     "currency": "KRW", "timestamp": NOW.isoformat()}]})
            self.assertTrue(url.endswith("/candles"))
            self.assertEqual(query["interval"], "1m")
            return JsonResponse(200, {"result": {"candles": [
                {"openPrice": str(p), "closePrice": str(p), "highPrice": str(p), "lowPrice": str(p),
                 "volume": 20, "currency": "KRW", "timestamp": NOW.replace(minute=minute).isoformat()}
                for minute, p in ((29, 102), (30, 103), (32, 108))]}})
        with self.assertLogs("stock_assistant.briefing_feeds", level="INFO") as logs:
            data.collect(fetch, ["005930"], clock=lambda: NOW, pause=lambda _: None)
        final = logs.records[-1]
        self.assertEqual((final.stage, final.candle_fills, final.observed_count), ("collect", 1, 1))
        self.assertGreater(final.outside_window, 0)
        self.assertEqual(data.changes(), {"005930": 3})

    def test_missing_fetcher_token_rejection_and_invalid_calendar_window(self):
        for cutoff, error in ((NOW, AuthenticationError("invalid")), (NOW, TimeoutError()), (CLOSE, AssertionError())):
            prices = SessionPrices("PRE_MARKET", cutoff, {"2025-01-02": {"005930": (Decimal(100), None)}})
            prices.collect(None, [])
            prices.collect(Mock(side_effect=error), [], pause=lambda _: None)
            self.assertEqual(prices.section({}, []), {"present": False})

    def test_incomplete_or_unsuccessful_transport_stops_optional_toss_calls(self):
        for error in (NetworkError("offline"), IncompleteRead(b""), JsonResponse(503, {}), None):
            prices = SessionPrices("PRE_MARKET", NOW, {"2025-01-02": {"005930": (Decimal(100), None)}})
            fetch = Mock(side_effect=[error])
            prices.collect(fetch, [], clock=lambda: NOW, pause=lambda _: None)
            fetch.assert_called_once()
            self.assertEqual(prices.changes(), {})

    def test_timer_templates_and_batch_only_flags(self):
        path = Path(__file__).resolve().parents[1] / "deploy" / "briefing"
        for key, at in (("pre-market", "08:35"), ("intraday", "12:00"), ("close", "18:10")):
            timer = (path / f"market-briefing@{key}.timer").read_text(encoding="utf-8")
            self.assertIn(f"OnCalendar=Mon..Fri *-*-* {at}:00 Asia/Seoul", timer.splitlines())
            self.assertIn(f"Unit=market-briefing@{key}.service", timer.splitlines())
        service = (path / "market-briefing@.service").read_text(encoding="utf-8")
        self.assertIn("--phase %i", service)
        self.assertIn("--live-feeds auto", service)
        self.assertIn("--news-mode auto", service)
        self.assertIn("ReadOnlyPaths=/srv/stock-assistant/state/stock-assistant.sqlite3", service)
