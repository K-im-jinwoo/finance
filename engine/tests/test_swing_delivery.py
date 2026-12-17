from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from stock_assistant.swing_delivery import (
    SWING_POLICY, deliver_once, main, render_swing, render_weekly, summarize_with_hermes, swing_route,
)
from stock_assistant.swing_market import DUAL_STRATEGY, FLOW_TRACK, LEADER_TRACK

ROOT = Path(__file__).resolve().parents[1]
GIT_BASH = Path('C:/Program Files/Git/bin/bash.exe')
BASH = str(GIT_BASH) if GIT_BASH.is_file() else shutil.which('bash')

DAILY_REPORT = {
    'contract': SWING_POLICY, 'status': 'READY', 'orders_enabled': False,
    'report_id': 'SW-' + 'a' * 24, 'price_session': '2026-12-08',
    'news_checked_count': 3, 'candidates': [],
}
WEEKLY_REPORT = {'contract': SWING_POLICY, 'evaluated_at': '2026-12-12T13:30:00+09:00',
                 'evaluated_reports': 4, 'summary': []}
SLACK_FIXTURE_TOKEN = 'xoxb-' + 'fixture'


def run_delivery(root, mode, profile_env, *, environ=None, report=None, response=None):
    ledger = root / 'delivery.sqlite3'
    stdin = Mock(buffer=io.BytesIO(json.dumps(report).encode()))
    stderr = io.StringIO()
    opener = Mock()
    body = io.BytesIO(json.dumps(response).encode())
    body.status = 200
    opener.open.return_value = body
    with (patch.dict(os.environ, environ or {}, clear=True),
          patch.dict('sys.modules', {'dotenv': Mock(dotenv_values=lambda _: profile_env)}),
          patch('sys.stdin', stdin), patch('sys.stderr', stderr),
          patch('urllib.request.build_opener', return_value=opener)):
        code = main([mode, '--profile', str(root), '--ledger', str(ledger)])
    return code, stderr.getvalue().strip(), opener.open.call_args_list, ledger


class SwingDeliveryTests(unittest.TestCase):
    def _dual_report(self):
        candidates = [
            {'symbol': str(100000+i), 'name': f'종목{i}', 'turnover': '6500000000',
             'flow_3d_multiple': '2.15', 'return_20d': '0.3', 'return_5d': '0.045',
             'strategy_tracks': [FLOW_TRACK if i < 3 else LEADER_TRACK],
             'news_reference_date': '2026-12-08', 'news_evidence': [
                 {'title': '업종 동반 상승', 'category': 'THEME', 'url': 'https://news.example/article'}]}
            for i in range(6)]
        return {**DAILY_REPORT, 'candidates': candidates, 'news_checked_count': 12,
                'market_breadth': {'regime': 'STRONG', 'ratio_pct': '69.5', 'total': 200},
                'tracks': [{'id': FLOW_TRACK, 'candidates': candidates[:3]},
                           {'id': LEADER_TRACK, 'candidates': candidates[3:]}]}

    def test_dual_daily_text_uses_korean_names_breadth_and_unique_count(self):
        report = self._dual_report()
        report['candidates'] = report['candidates'][:1]
        report['candidates'][0]['strategy_tracks'] = [FLOW_TRACK, LEADER_TRACK]
        for track in report['tracks']:
            track['candidates'] = report['candidates']
        text = render_swing(report, {'100000': (0, 'ONE_OFF')})
        for fragment in ('기준일 2026-12-08 장마감 기준', '시장 상태: 강세 (20일선 상회 69.5%)', '추천 1종목',
                         '■ 지속 수급 초입 (최근 3일 연속 자금 유입 · 과열 전 추세 진입)',
                         '■ 강세 주도주 (시장 대비 최근 1개월 강세 상위 · 정배열 양봉)',
                         '3일 수급 2.15배', '20일 수익률 +30.00%', '거래대금 65.0억원',
                         '5일 수익률 +4.50%', '재료 사업·테마 · 업종 동반 상승',
                         '단발성 가능', 'https://news.example/article'):
            self.assertIn(fragment, text)
        self.assertEqual(text.count('1. 종목0 (100000) [두 전략 공통 포착]'), 2)
        self.assertNotRegex(text, 'SWING_|SW-|P1|P3|보고서')
        report['market_breadth'].update(regime='WEAK', ratio_pct='25')
        report['tracks'][1]['candidates'] = []
        report['candidates'][0]['strategy_tracks'] = [FLOW_TRACK]
        weak = render_swing(report)
        self.assertIn('시장 상태: 약세장 주의 (20일선 상회 25.0% · 하락장 구간)', weak)
        self.assertIn('조건을 충족한 후보가 없습니다.', weak)
        self.assertNotIn('두 전략 공통 포착', weak)

    def test_daily_delivery_accepts_six_and_rejects_excess_total_or_track(self):
        for case in ('six', 'seven', 'four_in_one', 'unverified'):
            report = self._dual_report()
            if case == 'seven':
                report['candidates'].append(report['candidates'][0])
            if case == 'four_in_one':
                report['tracks'][0]['candidates'].append(report['candidates'][3])
            if case == 'unverified':
                report['tracks'][0]['candidates'][0] = {**report['candidates'][0], 'symbol': '999999'}
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                code, _, calls, _ = run_delivery(
                    Path(directory), 'daily', {'SLACK_SWING_CHANNEL': 'C123AB', 'SLACK_BOT_TOKEN': SLACK_FIXTURE_TOKEN},
                    report=report, response={'ok': True, 'channel': 'C123AB', 'ts': '1.01'})
                self.assertEqual((code, len(calls)), (0, 1) if case == 'six' else (1, 0))
                if calls:
                    text = json.loads(calls[0].args[0].data)['text']
                    self.assertIn('추천 6종목', text)
                    self.assertNotRegex(text, 'SWING_|P1|P3')

    def test_weekly_summary_includes_all_strategies_without_identifiers(self):
        row = {'trading_days': 3, 'sample_count': 2, 'average_net_return': '0.012', 'win_rate': '0.5',
               'pending_entry': 1, 'untradable_entry': 0, 'pending_horizon': 2}
        groups = [{**row, 'strategy': key} for key in (FLOW_TRACK, LEADER_TRACK, DUAL_STRATEGY, SWING_POLICY)]
        text = render_weekly({**WEEKLY_REPORT, 'summary': [row], 'track_summary': groups})
        for label in ('전체', '지속 수급 초입', '강세 주도주', '두 전략 공통', '기존 스윙'):
            self.assertIn('■ ' + label, text)
        self.assertEqual(text.count('평균 순수익률 +1.20% · 승률 50.0%'), 5)
        self.assertNotRegex(text, 'SWING_|P1|P3')

    def test_daily_and_weekly_use_slack_with_one_swing_header(self):
        for mode, report, environ, expected_channel, expected_title in (
            ('daily', DAILY_REPORT, {}, 'C123AB', '중단기 테마·스윙'),
            ('weekly', WEEKLY_REPORT, {'SWING_SLACK_CHANNEL': ' G456CD '}, 'G456CD', '스윙 주간 성과'),
        ):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                code, message, calls, ledger = run_delivery(
                    Path(directory), mode, {'SLACK_SWING_CHANNEL': 'C123AB', 'SLACK_BOT_TOKEN': SLACK_FIXTURE_TOKEN},
                    environ=environ, report=report,
                    response={'ok': True, 'channel': expected_channel, 'ts': '1.01'},
                )
                self.assertEqual((code, message), (0, 'STOCK_SWING status=SENT'))
                call, = calls
                request = call.args[0]
                self.assertEqual(request.full_url, 'https://slack.com/api/chat.postMessage')
                payload = json.loads(request.data)
                self.assertEqual(payload['channel'], expected_channel)
                self.assertEqual(payload['text'].splitlines().count('[스윙]'), 1)
                self.assertTrue(payload['text'].startswith('[스윙]\n' + expected_title))
                with closing(sqlite3.connect(ledger)) as db:
                    self.assertEqual(db.execute('SELECT status FROM deliveries').fetchone(), ('SENT',))

    def test_slack_rejection_records_failure_without_telegram_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            code, message, calls, ledger = run_delivery(
                Path(directory), 'daily',
                {'SLACK_SWING_CHANNEL': 'C123AB', 'SLACK_BOT_TOKEN': SLACK_FIXTURE_TOKEN,
                 'TELEGRAM_HOME_CHANNEL': '-100123', 'TELEGRAM_SWING_CHAT_ID': '123456789',
                 'TELEGRAM_SWING_BOT_TOKEN': '10002:' + 'b' * 24},
                report=DAILY_REPORT, response={'ok': False, 'error': 'not_in_channel'},
            )
            self.assertEqual((code, message), (1, 'STOCK_SWING status=FAILED'))
            call, = calls
            self.assertEqual(call.args[0].full_url, 'https://slack.com/api/chat.postMessage')
            with closing(sqlite3.connect(ledger)) as db:
                self.assertEqual(db.execute('SELECT status, http_status FROM deliveries').fetchone(), ('FAILED', 200))

    def test_slack_check_validates_channel_and_token_without_sending(self):
        for channel, token, reason in (
            ('C123AB', SLACK_FIXTURE_TOKEN, ''),
            ('#swing', SLACK_FIXTURE_TOKEN, 'SLACK_CHANNEL_ID_INVALID'),
            ('C123AB', '', 'EXISTING_SLACK_BOT_TOKEN_REQUIRED'),
            ('C123AB', 'malformed-token', 'EXISTING_SLACK_BOT_TOKEN_REQUIRED'),
        ):
            with self.subTest(channel=channel, expected=reason), tempfile.TemporaryDirectory() as directory:
                code, message, calls, ledger = run_delivery(
                    Path(directory), 'check', {'SLACK_SWING_CHANNEL': channel, 'SLACK_BOT_TOKEN': token},
                )
                expected = (1, f'STOCK_SWING status=DELIVERY_UNAVAILABLE reason={reason}') if reason else (0, '')
                self.assertEqual((code, message), expected)
                self.assertEqual(calls, [])
                self.assertFalse(ledger.exists())

    def test_missing_swing_slack_channel_uses_existing_telegram_route(self):
        with tempfile.TemporaryDirectory() as directory:
            code, message, calls, _ = run_delivery(
                Path(directory), 'daily',
                {'SLACK_BOT_TOKEN': SLACK_FIXTURE_TOKEN, 'TELEGRAM_HOME_CHANNEL': '-100123',
                 'TELEGRAM_SWING_CHAT_ID': '123456789', 'TELEGRAM_SWING_MESSAGE_THREAD_ID': '42',
                 'TELEGRAM_SWING_BOT_TOKEN': '10002:' + 'b' * 24},
                report=DAILY_REPORT, response={'ok': True, 'result': {'message_id': 1, 'chat': {'id': 123456789}}},
            )
            self.assertEqual((code, message), (0, 'STOCK_SWING status=SENT'))
            call, = calls
            request = call.args[0]
            self.assertEqual(request.host, 'api.telegram.org')
            payload = json.loads(request.data)
            self.assertEqual((payload['chat_id'], payload['message_thread_id']), ('123456789', 42))
            self.assertTrue(payload['text'].startswith('[스윙]\n중단기 테마·스윙\n'))

    def test_daily_skips_holiday_but_other_nonready_reports_fail(self):
        env = {'TELEGRAM_HOME_CHANNEL': '-100123', 'TELEGRAM_SWING_CHAT_ID': '123456789',
               'TELEGRAM_SWING_BOT_TOKEN': '10002:' + 'b' * 24}
        for status, expected in (('SKIPPED', 0), ('VERIFY_PENDING', 1)):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                ledger = root / 'delivery.sqlite3'
                report = {'contract': SWING_POLICY, 'status': status, 'orders_enabled': False, 'candidates': []}
                stderr = io.StringIO()
                with (patch.dict(os.environ, env, clear=True),
                      patch.dict('sys.modules', {'dotenv': Mock(dotenv_values=lambda _: {})}),
                      patch('sys.stdin', Mock(buffer=io.BytesIO(json.dumps(report).encode()))),
                      patch('sys.stderr', stderr), patch('stock_assistant.swing_delivery.TelegramSender') as sender):
                    self.assertEqual(main(['daily', '--profile', str(root), '--ledger', str(ledger)]), expected)
                self.assertEqual(stderr.getvalue().strip(), f'STOCK_SWING status={status}')
                sender.assert_not_called()
                self.assertFalse(ledger.exists())

    def test_dedicated_topic_cannot_alias_longterm_destination(self):
        env = {'TELEGRAM_HOME_CHANNEL': '-100123'}
        with self.assertRaisesRegex(ValueError, 'SWING_TELEGRAM_ROUTE_NOT_DISTINCT'):
            swing_route(env)
        self.assertEqual(swing_route({**env, 'TELEGRAM_SWING_MESSAGE_THREAD_ID': '2'}).message_thread_id, 2)
        with self.assertRaisesRegex(ValueError, 'SWING_TELEGRAM_ROUTE_NOT_DISTINCT'):
            swing_route({**env, 'TELEGRAM_SWING_MESSAGE_THREAD_ID': '1'})

    def test_distinct_bots_can_use_the_same_explicit_private_chat(self):
        env = {'TELEGRAM_HOME_CHANNEL': '123456789', 'TELEGRAM_SWING_CHAT_ID': '123456789',
               'TELEGRAM_BOT_TOKEN': '10001:' + 'a' * 24, 'TELEGRAM_SWING_BOT_TOKEN': '10002:' + 'b' * 24}
        self.assertEqual(swing_route(env).chat_id, '123456789')
        for changes in (
            {'TELEGRAM_SWING_BOT_TOKEN': ''},
            {'TELEGRAM_SWING_BOT_TOKEN': '10001:' + 'b' * 24},
            {'TELEGRAM_SWING_CHAT_ID': ''},
            {'TELEGRAM_SWING_MESSAGE_THREAD_ID': '1'},
            {'TELEGRAM_HOME_CHANNEL': '-100123', 'TELEGRAM_SWING_CHAT_ID': '-100123'},
        ):
            with self.subTest(fields=tuple(changes)), self.assertRaisesRegex(ValueError, 'SWING_TELEGRAM_ROUTE_NOT_DISTINCT'):
                swing_route({**env, **changes})

    def test_hermes_returns_only_evidence_selection_and_duration(self):
        row = {'symbol':'005930', 'name':'삼성전자', 'turnover_multiple':'2.5',
               'news_reference_date':'2026-11-24', 'news_evidence':[
                   {'title':'삼성전자 공급계약 체결', 'category':'CONTRACT', 'url':'https://example.test/news'}]}
        report = {'report_id':'SW-fixture', 'price_session':'2026-11-24', 'candidates':[row],
                  'news_checked_count':12, 'status':'READY'}
        valid = {'symbol':'005930', 'evidence_index':0, 'duration':'POTENTIALLY_PERSISTENT'}
        runner = Mock(return_value={'status':'COMPLETE', 'memo':json.dumps([valid])})
        summaries = summarize_with_hermes(report, runner)
        self.assertIn('지속 가능', render_swing(report, summaries))
        self.assertIn('뉴스 기준일 2026-11-24', render_swing(report, summaries))
        runner.return_value['memo'] = json.dumps([{**valid, 'order':'즉시 주문', 'score':100}])
        rejected = summarize_with_hermes(report, runner)
        self.assertEqual(rejected, {})
        text = render_swing(report, rejected)
        self.assertTrue(text.startswith('[스윙]\n'))
        self.assertIn('지속성 확인 필요', text)
        self.assertNotIn('즉시 주문', text)

    def test_reservation_never_sends_same_report_twice_across_workers(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / 'delivery.sqlite3'
            sender = Mock(return_value={'status':'SENT', 'http_status':200})
            with ThreadPoolExecutor(max_workers=2) as workers:
                states = list(workers.map(lambda _: deliver_once(db, 'SW-fixture', '스윙', sender), range(2)))
            self.assertEqual(sorted(states), ['ALREADY_RESERVED', 'SENT'])
            sender.assert_called_once_with('스윙')
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute('SELECT bot_channel, delivery_policy, status FROM deliveries').fetchone(),
                                 ('SWING', 'AT_MOST_ONCE', 'SENT'))

    @unittest.skipUnless(BASH, 'POSIX shell required')
    def test_daily_and_weekly_jobs_dispatch_directly_to_swing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'fixture.env'
            config.write_text('# Offline fixture\n', encoding='utf-8')
            log = root / 'commands.txt'
            docker = root / 'docker'
            docker.write_text('''#!/bin/sh
case "$*" in
  *refresh-daily*) printf 'refresh-daily\\n' >> "$SWING_TEST_LOG" ;;
  *refresh-swing*) printf 'refresh-swing\\n' >> "$SWING_TEST_LOG"; printf '{"daily":true}\\n' ;;
  *evaluate-swing*) printf 'evaluate-swing\\n' >> "$SWING_TEST_LOG"; printf '{"weekly":true}\\n' ;;
  *) exit 23 ;;
esac
''', encoding='utf-8', newline='\n')
            sender = root / 'swing-python'
            sender.write_text('''#!/bin/sh
if [ "$3" = stock_assistant.swing_job ]; then
  exec "$SWING_TEST_PYTHON" "$@"
fi
printf 'swing:%s\\n' "$4" >> "$SWING_TEST_LOG"
[ "$4" = check ] || cat >> "$SWING_TEST_LOG"
''', encoding='utf-8', newline='\n')
            for path in (docker, sender):
                path.chmod(0o700)
            env = {**os.environ, 'PATH': str(root) + os.pathsep + os.environ['PATH'],
                   'STOCK_SCHEDULE_ENV_FILE': config.as_posix(), 'STOCK_CANDIDATE_ENV_FILE': config.as_posix(),
                   'STOCK_SWING_PYTHON': sender.as_posix(), 'SWING_TEST_LOG': log.as_posix(),
                   'SWING_TEST_PYTHON': Path(sys.executable).as_posix()}
            for args in (('check',), ('daily', '--once'), ('weekly',)):
                result = subprocess.run([BASH, (ROOT / 'deploy/jobs/stock-swing.sh').as_posix(), *args],
                                        env=env, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, '')
            self.assertEqual(log.read_text(encoding='utf-8').splitlines(), [
                'swing:check',
                'swing:check', 'refresh-daily', 'refresh-swing', 'swing:daily', '{"daily":true}', 'evaluate-swing',
                'swing:check', 'evaluate-swing', 'swing:weekly', '{"weekly":true}',
            ])
