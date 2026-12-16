from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from stock_assistant.models import AssetType, CompanyKind, Evidence, Market, OHLCV, Security
from stock_assistant.news_research import ReviewedEvent
from stock_assistant.providers.http import JsonResponse
from stock_assistant.providers.krx import KrxClient
from stock_assistant.performance import evaluate_all_report_performance, evaluate_report_performance, evaluate_swing_performance
from stock_assistant.providers.news import NewsArticle, NewsPage
from stock_assistant.providers.toss import TossMarketDataClient
from stock_assistant.repository import StockRepository
from stock_assistant.research_data import ResearchData
from stock_assistant.swing_market import (
    DUAL_STRATEGY, FLOW_TRACK, LEADER_TRACK, compute_market_breadth, managed_equity_codes,
    rank_swing_tracks, swing_price_signal,
)
from stock_assistant.swing_theme import SWING_POLICY, refresh_swing, swing_catalysts, swing_report_id


NOW = datetime(2026, 9, 21, 10, tzinfo=timezone.utc)
DAYS = tuple(NOW.date() - timedelta(days=n) for n in range(20, -1, -1))


def samsung():
    return Security('005930', '삼성전자', Market.KOSPI, AssetType.COMMON, CompanyKind.GENERAL, date(1975, 6, 11))


def bars(symbol, days=DAYS, *, close=125, at=NOW):
    return [OHLCV(symbol, day, Decimal('100'), Decimal(max(100, close)), Decimal('100'),
                  Decimal(close if index == len(days)-1 else 100), 100, 'KRX_OPEN_API', at)
            for index, day in enumerate(days)]


class SwingThemeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = StockRepository(Path(tmp.name) / 'stock.sqlite3')
        self.store = ResearchData(Path(tmp.name) / 'research.sqlite3', source_database=self.repo.database_path)

    def test_price_boundaries_use_real_turnover_and_strict_overheat_exclusion(self):
        values = [Decimal('1200000000')] * 20 + [Decimal('3000000000')]
        self.assertEqual(swing_price_signal(bars('005930'), values)['turnover_multiple'], Decimal('2.5'))
        self.assertIsNone(swing_price_signal(bars('005930', close=126), values))
        self.assertIsNone(swing_price_signal(bars('005930', close=100), values))
        self.assertIsNone(swing_price_signal(bars('005930'), values[:-1] + [values[-1] - 1]))

    def test_breadth_uses_exact_krx_window_and_includes_45_percent(self):
        rows = [replace(samsung(), symbol=str(100000+i), market=Market.KOSDAQ if i % 2 else Market.KOSPI)
                for i in range(23)]
        rows[-1] = replace(rows[-1], asset_type=AssetType.PREFERRED)
        self.repo.save_securities(rows)
        for i, sec in enumerate(rows):
            history = bars(sec.symbol, close=100 if 9 <= i < 20 else 120)
            if i == 20:
                del history[-10]
            if i == 21:
                history[-2] = replace(history[-2], source='TEST')
            self.repo.save_bars(history)
        self.assertEqual(compute_market_breadth(self.repo, sessions=DAYS, as_of=NOW),
                         {'above_sma20': 9, 'total': 20, 'ratio_pct': Decimal(45), 'regime': 'STRONG'})
        self.assertEqual(compute_market_breadth(self.repo, sessions=DAYS[:-1], as_of=NOW)['regime'], 'WEAK')

    def test_flow_nonoverlapping_window_and_turnover_sort(self):
        rows = [replace(samsung(), symbol=str(100000+i)) for i in range(5)]
        days = tuple(NOW.date() - timedelta(days=n) for n in range(22, -1, -1))
        self.repo.save_securities(rows)
        self.repo.save_bars([bar for row in rows for bar in bars(row.symbol, days, close=120)])
        krx = Mock()
        def values(market, day):
            today = [5_400_000_000, 5_399_999_999, 6_000_000_000, 5_400_000_000, 4_999_999_999]
            base = [3_000_000_000, 3_000_000_000, 3_000_000_000, 2_000_000_000, 1_000_000_000]
            return {row.symbol: {'turnover': str((today if day in days[-3:] else base)[i]),
                                 'market_cap': '50000000000'} for i, row in enumerate(rows)}
        krx.equity_values.side_effect = values
        for size in (21, 22, 23):
            ranked = rank_swing_tracks(self.repo, self.store, krx, sessions=days[-size:],
                                       clock=lambda: NOW, sleeper=lambda _: None)
            self.assertEqual([sec for sec, _ in ranked[FLOW_TRACK]], [rows[2], rows[3], rows[0]])
            signal = ranked[FLOW_TRACK][-1][1]
            self.assertEqual(signal['flow_3d_multiple'], Decimal('1.8'))
            self.assertEqual(signal['return_5d'], Decimal('0.20'))
            self.assertEqual(ranked[LEADER_TRACK], [])
        self.assertEqual(krx.equity_values.call_count, 23)

    def test_leader_percentile_before_liquidity_and_trend_filters(self):
        days = tuple(NOW.date() - timedelta(days=n) for n in range(64, -1, -1))
        rows = [replace(samsung(), symbol=str(100000+i)) for i in range(30)]
        self.repo.save_securities(rows)
        for i, row in enumerate(rows):
            history = bars(row.symbol, days, close=138 if i == 3 else 140-i)
            if i == 1:
                history[-1] = replace(history[-1], open=history[-1].close)
            self.repo.save_bars(history)
        krx = Mock()
        krx.equity_values.return_value = {
            row.symbol: {'turnover': str(5_000_000_000+i-1), 'market_cap': '50000000000'}
            for i, row in enumerate(rows)}
        for size in (59, 60, 65):
            ranked = rank_swing_tracks(self.repo, self.store, krx, sessions=days[-size:],
                                       clock=lambda: NOW, sleeper=lambda _: None)
            self.assertEqual([s for s, _ in ranked[LEADER_TRACK]], [rows[3], rows[2]] if size >= 60 else [])
        signal = ranked[LEADER_TRACK][0][1]
        self.assertEqual(signal['return_20d'], Decimal('0.38'))
        self.assertGreater(signal['sma20'], signal['sma60'])
        self.assertEqual(signal['strategy_track'], LEADER_TRACK)
        self.assertEqual(krx.equity_values.call_count, 23)

    def premarket_fixture(self, *, regular=True):
        now = datetime(2026, 9, 22, 23, 35, tzinfo=timezone.utc)
        session = date(2026, 9, 22)
        market = Mock()
        market.calendar.return_value = {
            'today': {'date': '2026-09-23', 'integrated': {'regularMarket':
                {'endTime': '2026-09-23T15:30:00+09:00'} if regular else None}},
            'previousBusinessDay': {'date': session.isoformat(), 'integrated': {'regularMarket': True}},
        }
        krx, news, management = Mock(), Mock(), Mock(return_value=set())
        def refresh():
            return refresh_swing(self.repo, self.store, krx_client=krx, market_client=market,
                                 news_client=news, management_list=management, clock=lambda: now)
        return now, session, refresh, krx, news, management

    def test_premarket_report_uses_previous_session_and_reuses_publication(self):
        now, session, refresh, _, news, management = self.premarket_fixture()
        history = tuple(session - timedelta(days=n) for n in range(20, -1, -1))
        self.repo.save_bars(bars('005930', (*history, date(2026, 9, 23)), at=now))
        self.repo.save_daily_check({'status': 'READY', 'target_date': '2026-09-22', 'checked_at': now.isoformat()})
        report = refresh()
        self.assertEqual(report['status'], 'READY')
        self.assertEqual((report['price_session'], report['orders_enabled']), ('2026-09-22', False))
        self.assertEqual(report['report_id'], swing_report_id(session))
        self.assertEqual(refresh(), report)
        self.assertEqual(len(self.store.records('swing_report', '2026-09-22', as_of=now)), 1)
        management.assert_not_called()
        news.archive_batch.assert_not_called()

    def test_premarket_skip_on_non_trading_day_without_screening(self):
        _, _, refresh, krx, news, management = self.premarket_fixture(regular=False)
        self.assertEqual(refresh(), {
            'contract': SWING_POLICY, 'status': 'SKIPPED', 'reason': 'SWING_NON_TRADING_DAY',
            'orders_enabled': False, 'candidates': [],
        })
        self.assertFalse(krx.mock_calls or news.mock_calls or management.mock_calls)

    def test_short_history_stays_pending_without_requests(self):
        now, session, refresh, krx, news, management = self.premarket_fixture()
        self.repo.save_bars(bars('005930', DAYS[-19:] + (session,), at=now))
        self.repo.save_daily_check({'status': 'READY', 'target_date': session.isoformat(),
                                    'checked_at': now.isoformat()})
        self.assertEqual(refresh()['reason'], 'SWING_KRX_HISTORY_INCOMPLETE')
        self.assertFalse(krx.mock_calls or news.mock_calls or management.mock_calls)

    def test_premarket_requires_latest_ready_check_for_the_exact_session(self):
        now, _, refresh, krx, news, _ = self.premarket_fixture()
        self.assertEqual(refresh()['reason'], 'SWING_KRX_DAILY_UNVERIFIED')
        for offset, (status, target) in enumerate((('FAILED', '2026-09-22'), ('READY', '2026-09-21')), start=1):
            with self.subTest(status=status, target=target):
                checked = now - timedelta(minutes=3 - offset)
                self.repo.save_daily_check({'status': status, 'target_date': target, 'checked_at': checked.isoformat()})
                self.assertEqual(refresh()['reason'], 'SWING_KRX_DAILY_UNVERIFIED')
        self.assertFalse(krx.mock_calls or news.mock_calls)

    def test_kind_management_snapshot_rejects_truncated_list(self):
        html = ('<table class="bbs_tb"><tr><th>종목명</th><th>종목코드</th></tr>'
                '<tr><td>예시기업</td><td>005930</td><td>2026-11-23</td></tr></table>')
        fetch = Mock()
        fetch.return_value.payload = html.encode()
        self.assertEqual(managed_equity_codes(fetch_bytes=fetch), {'005930'})
        fetch.return_value.payload = html.removesuffix('</table>').encode()
        with self.assertRaisesRegex(RuntimeError, 'KIND_MANAGEMENT_LIST_INCOMPLETE'):
            managed_equity_codes(fetch_bytes=fetch)

    def test_provider_contracts_preserve_actual_turnover_and_active_warnings(self):
        krx = KrxClient('fixture-key', fetch_json=Mock(return_value=JsonResponse(200, {'OutBlock_1': [{
            'BAS_DD': DAYS[-1].strftime('%Y%m%d'), 'ISU_CD': '005930', 'TDD_OPNPRC': '100',
            'ACC_TRDVOL': '123', 'ACC_TRDVAL': '3,001,000,000', 'MKTCAP': '50,000,000,000',
        }]})))
        self.assertEqual(krx.equity_values('KOSPI', DAYS[-1])['005930'],
                         {'turnover': '3001000000', 'market_cap': '50000000000'})
        fetch = Mock(side_effect=[JsonResponse(200, {'result': [{'symbol': '005930', 'status': 'ACTIVE'}]}),
                                  JsonResponse(200, {'result': [{'warningType': 'INVESTMENT_WARNING'}]})])
        market = TossMarketDataClient('fixture-id', 'fixture-secret', fetch_json=fetch,
                                      post_form=Mock(return_value=JsonResponse(200, {'access_token': 'fixture'})))
        self.assertIn('005930', market.stock_reference(['005930']))
        self.assertEqual(market.stock_warnings('005930'), {'INVESTMENT_WARNING'})
        self.assertTrue(fetch.call_args.args[0].endswith('/api/v1/stocks/005930/warnings'))

    def test_catalysts_require_a_company_event_and_point_in_time(self):
        security = samsung()
        def article(title, n, when=NOW):
            return NewsArticle(title, f'https://news.example/{n}', when, when)
        items = [article('삼성전자 신제품 출시', 1), article('삼성전자 수주 기대', 2),
                 article('삼성전자 테마주 강세', 3), article('삼성전자 반도체 수주', 4),
                 article('삼성전자 공급계약 체결', 5, NOW+timedelta(minutes=1)),
                 article('삼성전자 정부 정책 수혜주로 부각', 6),
                 article('삼성전자 신제품 출시 관련주 강세', 7),
                 article('삼성전자 정부 지원사업 선정', 8)]
        self.assertEqual({item['category'] for item in swing_catalysts(security, items, as_of=NOW)},
                         {'THEME', 'CONTRACT', 'POLICY'})
        self.assertNotIn('부각', ' '.join(item['title'] for item in swing_catalysts(security, items, as_of=NOW)))

    def test_theme_beneficiaries_and_issuer_risk_veto(self):
        sec = replace(samsung(), name='지니언스')
        def article(title):
            return NewsArticle(title, 'https://example.test/' + title, NOW, NOW)
        positive = article('해킹 공포 커지자 보안주 들썩… 지니언스 강세')
        short = replace(sec, name='안랩')
        theme = article('해킹 공포 커지자 보안주 들썩… 안랩 강세')
        self.assertEqual(swing_catalysts(short, [theme], as_of=NOW)[0]['category'], 'THEME')
        self.assertEqual(swing_catalysts(short, [theme, article('안랩 고객 자료 유출')], as_of=NOW), [])
        self.assertEqual(swing_catalysts(short, [theme, article('안랩 거래 정지')], as_of=NOW), [])
        self.assertEqual(swing_catalysts(short, [article('보안주 강세… 안랩테크 주목')], as_of=NOW), [])
        for title in (positive.title, '타사 사이버공격 피해로 지니언스 수혜', '지니언스 보안 수요 증가',
                      '지니언스 자금 유입', '지니언스 업종 동반 상승', '지니언스 성장 기대감'):
            with self.subTest(title=title):
                self.assertEqual(swing_catalysts(sec, [article(title)], as_of=NOW)[0]['category'], 'THEME')
        for risk in ('해킹 피해', '고객 개인정보 유출', '침해사고', '사이버 공격 당해', '횡령', '배임',
                     '유상증자', '감자', '거래정지', '상장폐지', '감사의견 거절', '소송', '리콜',
                     '루머', '부인', '계약 취소', '해지', '오보', '사실무근'):
            with self.subTest(risk=risk):
                negative = article(f'지니언스 {risk}… 보안주 강세')
                self.assertEqual(swing_catalysts(sec, [positive, negative], as_of=NOW), [])

    def test_refresh_filters_before_news_and_saves_one_session_report(self):
        rows = [replace(samsung(), symbol=f'{100000+i}', name=f'예시기업{i}') for i in range(16)]
        self.repo.save_securities(rows)
        self.repo.save_bars([bar for row in rows for bar in bars(row.symbol, close=120)])
        self.repo.save_daily_check({'status':'READY', 'target_date':DAYS[-1].isoformat(), 'checked_at':NOW.isoformat()})
        symbol = rows[4].symbol
        event = ReviewedEvent(symbol, 'dart-risk-fixture', 'MANAGEMENT', 'NEGATIVE', 'ACTIVE', 'HIGH', True, True,
                              NOW, NOW, None, 'fixture', 'official risk', (Evidence(
                                  'DART', '관리 위험 확인', 'https://dart.fss.or.kr/example',
                                  NOW, NOW, True, (f'ISSUER:{symbol}',)),))
        self.store.put('reviewed_event', symbol, event, observed_at=NOW)
        krx = Mock()
        krx.equity_values.side_effect = lambda market, day: {
            row.symbol: {'turnover': '5000000000' if day == DAYS[-1] else '1200000000',
                         'market_cap': '49999999999' if index == 1 else '50000000000'}
            for index, row in enumerate(rows) if market == row.market.value}
        market = Mock()
        market.calendar.return_value = {'today':{'date':DAYS[-1].isoformat(),
            'integrated':{'regularMarket':{'endTime':f'{DAYS[-1]}T15:30:00+09:00'}}},
            'previousBusinessDay':{'date':DAYS[-2].isoformat(),'integrated':{'regularMarket':True}}}
        market.stock_reference.return_value = {
            row.symbol: {'status':'ACTIVE', 'market':row.market.value,
                         'koreanMarketDetail':{'krxTradingSuspended': index == 2, 'liquidationTrading':False}}
            for index, row in enumerate(rows)}
        market.stock_warnings.side_effect = lambda symbol: {'INVESTMENT_WARNING'} if symbol == rows[3].symbol else set()
        news = Mock()
        news.archive_page.side_effect = lambda query, start: NewsPage((
            NewsArticle(f'{query} 공급계약 체결', f'https://news.example/{query}', NOW, NOW),), 1, 1, 1, NOW)
        report = refresh_swing(self.repo, self.store, krx_client=krx, market_client=market, news_client=news,
                               management_list=lambda: {rows[0].symbol},
                               clock=lambda:NOW, sleeper=lambda _:None)
        self.assertEqual(report['contract'], SWING_POLICY)
        self.assertEqual(report['report_id'], swing_report_id(DAYS[-1]))
        self.assertEqual([r['symbol'] for r in report['candidates']], [r.symbol for r in rows[5:8]])
        self.assertEqual([len(t['candidates']) for t in report['tracks']], [3, 0])
        self.assertEqual(report['candidates'][0]['price']['strategy'], FLOW_TRACK)
        self.assertIsNone(report['candidates'][0]['sma60'])
        news.archive_batch.assert_called_once_with(11)
        self.assertEqual(news.archive_page.call_count, 11)
        again = refresh_swing(self.repo, self.store, krx_client=krx, market_client=market, news_client=news,
                              management_list=lambda: set(), clock=lambda:NOW, sleeper=lambda _:None)
        self.assertEqual(again, report)
        self.assertEqual(news.archive_page.call_count, 11)

    def _refresh_both(self, *, overlap):
        days = tuple(NOW.date() - timedelta(days=n) for n in range(65, -1, -1))
        count = 3 if overlap else 15
        rows = [replace(samsung(), symbol=str(100000+i), name=f'예시기업{i}') for i in range(count * 10)]
        self.repo.save_securities(rows)
        def close(i):
            if i < count:
                return 120 if overlap and i == 0 else 125
            return 115 if i < count * 2 else 100
        self.repo.save_bars([bar for i, row in enumerate(rows) for bar in bars(row.symbol, days, close=close(i))])
        self.repo.save_daily_check({'status': 'READY', 'target_date': days[-1].isoformat(),
                                    'checked_at': NOW.isoformat()})
        krx, market, news = Mock(), Mock(), Mock()
        krx.equity_values.side_effect = lambda market, day: {
            row.symbol: {'turnover': '6000000000' if day in days[-3:] else '2000000000',
                         'market_cap': '50000000000'} for row in rows}
        market.calendar.return_value = {
            'today': {'date': days[-1].isoformat(),
                      'integrated': {'regularMarket': {'endTime': f'{days[-1]}T15:30:00+09:00'}}},
            'previousBusinessDay': {'date': days[-2].isoformat(), 'integrated': {'regularMarket': True}}}
        market.stock_reference.side_effect = lambda codes: {
            code: {'status': 'ACTIVE', 'market': 'KOSPI',
                   'koreanMarketDetail': {'krxTradingSuspended': False, 'liquidationTrading': False}}
            for code in codes}
        market.stock_warnings.return_value = set()
        news.archive_page.side_effect = lambda query, start: NewsPage((
            NewsArticle(f'{query} 자금 유입', f'https://news.example/{query}', NOW, NOW),), 1, 1, 1, NOW)
        report = refresh_swing(self.repo, self.store, krx_client=krx, market_client=market, news_client=news,
                               management_list=set, clock=lambda: NOW, sleeper=lambda _: None)
        return report, market, news

    def test_overlapping_tracks_reuse_market_and_news_and_publish_one_candidate(self):
        report, market, news = self._refresh_both(overlap=True)
        self.assertFalse(report['orders_enabled'])
        self.assertEqual(report['market_breadth']['regime'], 'WEAK')
        self.assertEqual([len(track['candidates']) for track in report['tracks']], [3, 3])
        self.assertEqual(len(report['candidates']), 5)
        common = report['candidates'][0]
        self.assertEqual(common['strategy_tracks'], [FLOW_TRACK, LEADER_TRACK])
        self.assertEqual(common['strategy_label'], '지속 수급 초입 · 강세 주도주')
        self.assertEqual(common['price']['strategy'], DUAL_STRATEGY)
        for track in report['tracks']:
            self.assertIn(common, track['candidates'])
        refs = [s for call in market.stock_reference.call_args_list for s in call.args[0]]
        self.assertEqual(len(refs), len(set(refs)))
        self.assertEqual(market.stock_warnings.call_count, 6)
        news.archive_batch.assert_called_once_with(6)
        self.assertEqual(news.archive_page.call_count, 6)

    def test_two_full_shortlists_share_the_news_budget_in_rank_order(self):
        report, market, news = self._refresh_both(overlap=False)
        self.assertEqual(market.stock_warnings.call_count, 30)
        news.archive_batch.assert_called_once_with(25)
        self.assertEqual(report['news_checked_count'], 25)
        self.assertEqual(report['news_unchecked_count'], 5)
        self.assertEqual([call.kwargs['query'] for call in news.archive_page.call_args_list[:4]],
                         ['예시기업15', '예시기업0', '예시기업16', '예시기업1'])
        self.assertEqual([row['symbol'] for row in report['candidates']],
                         ['100015', '100016', '100017', '100000', '100001', '100002'])

    def test_weekly_swing_uses_only_3_5_10_and_does_not_skip_missing_entry(self):
        report_id = swing_report_id(DAYS[-1])
        unified_id = 'UR-' + 'a' * 24
        self.store.put('unified_report', 'ALL', {'report_id': unified_id, 'contract': 'UNIFIED_RESEARCH_V1',
            'policy_version': 'unified-fixture', 'as_of': NOW.isoformat(), 'candidates': [
                {'symbol': '005930', 'action_decision': 'BUY_RECOMMENDATION'}]}, observed_at=NOW)
        self.store.put('swing_report', DAYS[-1].isoformat(), {'report_id':report_id, 'contract':SWING_POLICY,
            'policy_version':SWING_POLICY, 'as_of':NOW.isoformat(), 'candidates':[
                {'symbol':symbol, 'action_decision':'SWING_CANDIDATE'}
                for symbol in ('005930', '000660', '035720')]}, observed_at=NOW)
        future = tuple(DAYS[-1]+timedelta(days=n) for n in range(1, 12))
        elapsed = NOW+timedelta(days=15)
        self.repo.save_bars(bars('005930', future, at=elapsed))
        self.repo.save_bars(bars('000660', future[1:], at=elapsed))
        halted = bars('035720', future, at=elapsed)
        self.repo.save_bars([replace(halted[0], volume=0), *halted[1:]])
        records = evaluate_report_performance(self.repo, report_id=report_id, evaluated_at=elapsed,
                                              research_database=self.store.path).records
        self.assertEqual(len(records), 9)
        entry = next(row for row in records if row.symbol == '005930' and row.trading_days == 10)
        self.assertEqual((entry.entry_date, entry.net_return), (future[0].isoformat(), Decimal('0.247')))
        self.assertEqual({r.trading_days for r in records}, {3, 5, 10})
        self.assertEqual({r.status for r in records if r.symbol == '000660'}, {'PENDING_ENTRY'})
        self.assertEqual({r.status for r in records if r.symbol == '035720'}, {'UNTRADABLE_ENTRY'})
        weekly = evaluate_swing_performance(self.repo, evaluated_at=elapsed, research_database=self.store.path)
        self.assertEqual([row['sample_count'] for row in weekly['summary']], [1, 1, 1])
        self.assertEqual(weekly['evaluated_reports'], 1)
        unified = evaluate_all_report_performance(self.repo, evaluated_at=elapsed, research_database=self.store.path)
        self.assertEqual([item.report_id for item in unified], [unified_id])
        self.assertEqual({row.trading_days for row in unified[0].records}, {5, 20, 60})
