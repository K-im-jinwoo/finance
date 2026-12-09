"""Service scope and shutdown checks using injected transports only."""
from contextlib import closing
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import MagicMock, patch

from stock_assistant.daytrade.service_runtime import (
    NoRedirect,
    ReadOnlyTransport,
    SlackSender,
    TelegramSender,
    telegram_sender,
)
from stock_assistant.daytrade.daemon import StickyAdapter, _error_details


class RuntimeTests(unittest.TestCase):
    def test_candles_accounts_orders_and_other_paths_rejected_before_network(self):
        transport = ReadOnlyTransport(lambda: 'secret', threading.Event())
        for path in ('/api/v1/candles', '/api/v1/orders', '/api/v1/prices', '/oauth2/token'):
            with self.assertRaisesRegex(ValueError, 'PUBLIC_READ_SCOPE_REQUIRED'):
                transport(path, {})

    def test_failed_telegram_transport_returns_safe_metadata(self):
        for error in (TimeoutError('secret-token'), URLError('secret-token'), RuntimeError('secret-token')):
            with self.subTest(error=type(error)):
                opener = MagicMock()
                opener.open.side_effect = error
                sender = TelegramSender('secret-token', '123', env={}, opener=opener)
                self.assertEqual(sender('paper fill'), {'status': 'FAILED', 'http_status': None})

    def test_telegram_open_uses_default_or_custom_timeout(self):
        for options, expected_timeout in (({}, 5.0), ({'timeout': 3.0}, 3.0)):
            with self.subTest(options=options):
                opener = MagicMock()
                opener.open.side_effect = TimeoutError()
                sender = TelegramSender('fixture', '123', env={}, opener=opener, **options)
                sender('paper fill')
                opener.open.assert_called_once()
                self.assertEqual(opener.open.call_args.kwargs['timeout'], expected_timeout)

    def test_telegram_rejects_invalid_timeout(self):
        for timeout in (0, -1, 'invalid', None, True, float('nan'), float('inf')):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                TelegramSender('fixture', '123', env={}, opener=MagicMock(), timeout=timeout)

    def test_telegram_http_error_exposes_only_valid_status(self):
        for code, expected in ((400, 400), (403, 403), (429, 429), (99, None), (600, None), ('403', None)):
            with self.subTest(code=code):
                body = BytesIO(b'private response body')
                opener = MagicMock()
                opener.open.side_effect = HTTPError('https://api.telegram.org/botsecret-token/sendMessage',
                                                   code, 'private error', {}, body)
                sender = TelegramSender('secret-token', '123', env={}, opener=opener)
                self.assertEqual(sender('paper fill'), {'status': 'FAILED', 'http_status': expected})
                self.assertTrue(body.closed)

    def test_telegram_routes_each_axis_and_falls_back_with_its_header(self):
        class Opener:
            def open(self, request, **_kwargs):
                body = json.loads(request.data)
                bodies.append(body)
                response = MagicMock(status=200)
                response.__enter__.return_value = response
                response.read.return_value = json.dumps({
                    'ok': True, 'result': {'message_id': 123, 'chat': {'id': int(body['chat_id'])}},
                }).encode()
                return response

        bodies = []
        for axis, header in {'DAYTRADE': '[단타]', 'SWING': '[스윙]', 'LONGTERM': '[장기]'}.items():
            with self.subTest(axis=axis):
                route = {f'TELEGRAM_{axis}_CHAT_ID': ' -100123 ', f'TELEGRAM_{axis}_MESSAGE_THREAD_ID': '42'}
                for env, expected_chat, expected_thread, text in (
                    (route, '-100123', 42, '본문'),
                    ({f'TELEGRAM_{axis}_CHAT_ID': ' '}, '123', None, header + '\n본문'),
                ):
                    sender = TelegramSender('fixture', '123', bot_channel=axis, env=env, opener=Opener())
                    self.assertEqual(sender(text)['status'], 'SENT')
                    self.assertEqual(bodies[-1]['text'], header + '\n본문')
                    self.assertEqual(bodies[-1]['chat_id'], expected_chat)
                    self.assertEqual(bodies[-1].get('message_thread_id'), expected_thread)

    def test_daytrade_sender_uses_configured_bot_for_existing_private_recipient(self):
        default_token = '10001:' + 'a' * 24
        daytrade_token = '10002:' + 'b' * 24
        settings = {'TELEGRAM_HOME_CHANNEL': '123', 'TELEGRAM_BOT_TOKEN': default_token,
                    'TELEGRAM_DAYTRADE_BOT_TOKEN': daytrade_token}
        fake_dotenv = SimpleNamespace(dotenv_values=lambda _: settings)
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            with closing(sqlite3.connect(profile/'state.db')) as db, db:
                db.execute('CREATE TABLE sessions (source TEXT, chat_id TEXT, thread_id TEXT)')
                db.execute("INSERT INTO sessions VALUES ('telegram', '123', NULL)")
            with (patch.dict(sys.modules, {'dotenv': fake_dotenv}),
                  patch.dict(os.environ, {'DAYTRADE_TELEGRAM_PROFILE': directory}, clear=True)):
                sender = telegram_sender()
                self.assertEqual((sender.token, sender.route.chat_id), (daytrade_token, '123'))
                settings['TELEGRAM_DAYTRADE_BOT_TOKEN'] = 'malformed'
                with self.assertRaisesRegex(ValueError, 'EXISTING_BOT_TOKEN_REQUIRED'):
                    telegram_sender()
                del settings['TELEGRAM_DAYTRADE_BOT_TOKEN']
                self.assertEqual(telegram_sender().token, default_token)

    def test_longterm_cron_target_keeps_native_delivery_and_topic(self):
        from stock_assistant.telegram_routing import longterm_cron_target
        self.assertEqual(longterm_cron_target({}), 'telegram')
        self.assertEqual(longterm_cron_target({'TELEGRAM_LONGTERM_CHAT_ID': '-100123'}), 'telegram:-100123')
        self.assertEqual(longterm_cron_target({'TELEGRAM_HOME_CHANNEL': '-100456',
                                              'TELEGRAM_LONGTERM_MESSAGE_THREAD_ID': '42'}), 'telegram:-100456:42')
        self.assertEqual(longterm_cron_target({'SLACK_LONGTERM_CHANNEL': ' ', 'TELEGRAM_LONGTERM_CHAT_ID': '-100123'}),
                         'telegram:-100123')
        with self.assertRaisesRegex(ValueError, '^TELEGRAM_MESSAGE_THREAD_ID_INVALID$'):
            longterm_cron_target({'TELEGRAM_LONGTERM_CHAT_ID': '-100123',
                                  'TELEGRAM_LONGTERM_MESSAGE_THREAD_ID': '42,telegram:456'})

    def test_longterm_cron_target_prefers_explicit_slack_channel(self):
        from stock_assistant.telegram_routing import longterm_cron_target
        self.assertEqual(longterm_cron_target({'SLACK_LONGTERM_CHANNEL': ' C123AB ',
                                              'TELEGRAM_LONGTERM_CHAT_ID': '-100123'}), 'slack:C123AB')
        with self.assertRaisesRegex(ValueError, '^SLACK_CHANNEL_ID_INVALID$'):
            longterm_cron_target({'SLACK_LONGTERM_CHANNEL': '#longterm', 'TELEGRAM_LONGTERM_CHAT_ID': '-100123'})

    def test_sticky_subscription_pool_caps_eight_and_preserves_held_names(self):
        import random
        adapter = StickyAdapter(lambda: None, rng=random.Random(1))
        adapter.replace({f'trade:kr:{i:06d}' for i in range(12)}, now=1)
        self.assertEqual(len(adapter.desired), 16)
        adapter.held = ['999999']
        adapter.replace({'trade:kr:888888'}, now=2)
        self.assertIn('orderbook:kr:999999', adapter.desired)
        self.assertEqual(len(adapter.desired), 16)

    def test_slack_sender_posts_channel_header_and_validates_response(self):
        requests = []

        class Opener:
            def __init__(self, payload, status=200):
                self.payload = payload
                self.status = status

            def open(self, request, **kwargs):
                requests.append((request, kwargs))
                response = MagicMock(status=self.status)
                response.__enter__.return_value = response
                response.read.return_value = (
                    self.payload if isinstance(self.payload, bytes) else json.dumps(self.payload).encode('utf-8')
                )
                return response

        token = 'xoxb-' + 'a' * 12
        for text, expected in (
            ('체결 본문', '[단타]\n체결 본문'),
            ('[단타]\n체결 본문', '[단타]\n체결 본문'),
            ('<&> <@U123> <https://example.invalid/?a=1&b=2|종목>',
             '[단타]\n&lt;&amp;&gt; &lt;@U123&gt; &lt;https://example.invalid/?a=1&amp;b=2|종목&gt;'),
        ):
            with self.subTest(text=text):
                opener = Opener({'ok': True, 'channel': 'C0CR9TC2V8Q', 'ts': '1733640000.000100'})
                sender = SlackSender(token, ' C0CR9TC2V8Q ', opener=opener, timeout=3.0)
                self.assertEqual(sender(text), {'status': 'SENT', 'http_status': 200})
                req, kwargs = requests[-1]
                self.assertEqual(req.full_url, 'https://slack.com/api/chat.postMessage')
                self.assertEqual(req.get_method(), 'POST')
                self.assertEqual(req.get_header('Authorization'), 'Bearer ' + token)
                self.assertEqual(req.get_header('Content-type'), 'application/json; charset=utf-8')
                self.assertEqual(kwargs['timeout'], 3.0)
                self.assertEqual(json.loads(req.data), {'channel': 'C0CR9TC2V8Q', 'text': expected})

        bad_cases = (
            ({'ok': False, 'error': 'channel_not_found'}, 200, 200),
            ({'ok': True, 'channel': 'C9999999999', 'ts': '1733640000.000100'}, 200, 200),
            ({'ok': True, 'channel': 'C0CR9TC2V8Q', 'ts': 12345}, 200, 200),
            ({'ok': True, 'channel': 'C0CR9TC2V8Q', 'ts': ''}, 200, 200),
            ({'ok': True, 'channel': 'C0CR9TC2V8Q'}, 200, 200),
            (b'x' * 1_000_001, 200, 200),
            ({'ok': True, 'channel': 'C0CR9TC2V8Q', 'ts': '1733640000.000100'}, 500, 500),
        )
        for payload, status, expected_http in bad_cases:
            with self.subTest(payload=type(payload).__name__, status=status):
                sender = SlackSender(token, 'C0CR9TC2V8Q', opener=Opener(payload, status=status))
                self.assertEqual(sender('체결 본문'), {'status': 'FAILED', 'http_status': expected_http})

    def test_slack_sender_handles_http_errors_transport_errors_and_redirects(self):
        token = 'xoxb-' + 'b' * 12
        for code, expected in ((400, 400), (403, 403), (429, 429), (99, None), (600, None), ('429', None)):
            with self.subTest(code=code):
                body = BytesIO(b'private slack error')
                opener = MagicMock()
                opener.open.side_effect = HTTPError(
                    'https://slack.com/api/chat.postMessage', code, 'private error', {}, body
                )
                sender = SlackSender(token, 'C0CR9TC2V8Q', opener=opener)
                self.assertEqual(sender('paper fill'), {'status': 'FAILED', 'http_status': expected})
                self.assertTrue(body.closed)

        for error in (TimeoutError(token), URLError(token), RuntimeError(token), ValueError('REDIRECT_REFUSED')):
            with self.subTest(error=type(error)):
                opener = MagicMock()
                opener.open.side_effect = error
                sender = SlackSender(token, 'C0CR9TC2V8Q', opener=opener)
                self.assertEqual(sender('paper fill'), {'status': 'FAILED', 'http_status': None})

        default_sender = SlackSender(token, 'C0CR9TC2V8Q')
        self.assertTrue(any(isinstance(handler, NoRedirect) for handler in default_sender.opener.handlers))
        with self.assertRaisesRegex(ValueError, '^REDIRECT_REFUSED$'):
            NoRedirect().redirect_request(None, None, 302, 'Found', {}, 'https://evil.invalid/')

    def test_slack_sender_validates_timeout_channel_and_token(self):
        token = 'xoxb-' + 'c' * 12
        for timeout in (0, -1, 'invalid', None, True, float('nan'), float('inf')):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                SlackSender(token, 'C0CR9TC2V8Q', opener=MagicMock(), timeout=timeout)
        for bad_channel in ('', '   ', '#단타', 'c0cr9tc2v8q', 'U0CR9TC2V8Q', 'C0CR-9TC', 'C0CR 9TC'):
            with self.subTest(channel=bad_channel), self.assertRaisesRegex(ValueError, '^SLACK_CHANNEL_ID_INVALID$'):
                SlackSender(token, bad_channel, opener=MagicMock())
        for good_channel in ('C0CR9TC2V8Q', 'D12345678', 'G9999ABCD'):
            with self.subTest(channel=good_channel):
                self.assertEqual(SlackSender(token, good_channel, opener=MagicMock()).channel, good_channel)
        for bad_token in ('', '   ', 'xoxp-12345', 'xoxb-', 'xoxb-bad token', 'xoxb-bad\nheader'):
            with self.subTest(token=bad_token), self.assertRaisesRegex(ValueError, '^EXISTING_SLACK_BOT_TOKEN_REQUIRED$'):
                SlackSender(bad_token, 'C0CR9TC2V8Q', opener=MagicMock())

    def test_daytrade_sender_selects_slack_or_falls_back_to_telegram(self):
        slack_token = 'xoxb-' + 'd' * 12
        telegram_token = '10001:' + 'a' * 24
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            with closing(sqlite3.connect(profile/'state.db')) as db, db:
                db.execute('CREATE TABLE sessions (source TEXT, chat_id TEXT, thread_id TEXT)')
                db.execute("INSERT INTO sessions VALUES ('telegram', '123', NULL)")

            settings = {'SLACK_BOT_TOKEN': slack_token, 'SLACK_DAYTRADE_CHANNEL': 'C0CR9TC2V8Q',
                        'TELEGRAM_HOME_CHANNEL': '123', 'TELEGRAM_BOT_TOKEN': telegram_token}
            fake_dotenv = SimpleNamespace(dotenv_values=lambda _: settings)
            with (patch.dict(sys.modules, {'dotenv': fake_dotenv}),
                  patch.dict(os.environ, {'DAYTRADE_TELEGRAM_PROFILE': directory}, clear=True)):
                sender = telegram_sender()
                self.assertIsInstance(sender, SlackSender)
                self.assertEqual((sender.token, sender.channel), (slack_token, 'C0CR9TC2V8Q'))

            with (patch.dict(sys.modules, {'dotenv': fake_dotenv}),
                  patch.dict(os.environ, {'DAYTRADE_TELEGRAM_PROFILE': directory,
                                          'DAYTRADE_SLACK_CHANNEL': 'G12345ABC'}, clear=True)):
                sender = telegram_sender()
                self.assertIsInstance(sender, SlackSender)
                self.assertEqual(sender.channel, 'G12345ABC')

            with (patch.dict(sys.modules, {'dotenv': fake_dotenv}),
                  patch.dict(os.environ, {'DAYTRADE_TELEGRAM_PROFILE': directory,
                                          'DAYTRADE_SLACK_CHANNEL': '   '}, clear=True)):
                sender = telegram_sender()
                self.assertIsInstance(sender, SlackSender)
                self.assertEqual(sender.channel, 'C0CR9TC2V8Q')

            with (patch.dict(sys.modules, {'dotenv': fake_dotenv}),
                  patch.dict(os.environ, {'DAYTRADE_TELEGRAM_PROFILE': directory,
                                          'DAYTRADE_SLACK_CHANNEL': 'invalid-channel'}, clear=True)):
                with self.assertRaisesRegex(ValueError, '^SLACK_CHANNEL_ID_INVALID$'):
                    telegram_sender()

            bad_token_settings = {'SLACK_DAYTRADE_CHANNEL': 'C0CR9TC2V8Q', 'SLACK_BOT_TOKEN': 'xoxp-wrong'}
            with (patch.dict(sys.modules, {'dotenv': SimpleNamespace(dotenv_values=lambda _: bad_token_settings)}),
                  patch.dict(os.environ, {'DAYTRADE_TELEGRAM_PROFILE': directory}, clear=True)):
                with self.assertRaisesRegex(ValueError, '^EXISTING_SLACK_BOT_TOKEN_REQUIRED$'):
                    telegram_sender()

            missing_token_settings = {'SLACK_DAYTRADE_CHANNEL': 'C0CR9TC2V8Q'}
            with (patch.dict(sys.modules, {'dotenv': SimpleNamespace(dotenv_values=lambda _: missing_token_settings)}),
                  patch.dict(os.environ, {'DAYTRADE_TELEGRAM_PROFILE': directory,
                                          'SLACK_BOT_TOKEN': slack_token}, clear=True)):
                with self.assertRaisesRegex(ValueError, '^EXISTING_SLACK_BOT_TOKEN_REQUIRED$'):
                    telegram_sender()

            del settings['SLACK_DAYTRADE_CHANNEL']
            for profile_overrides, process_overrides in (
                ({}, {}),
                ({'DAYTRADE_SLACK_CHANNEL': 'C12345ABC'}, {}),
                ({}, {'SLACK_DAYTRADE_CHANNEL': 'G12345ABC'}),
            ):
                with (self.subTest(profile=profile_overrides, process=process_overrides),
                      patch.dict(settings, profile_overrides),
                      patch.dict(sys.modules, {'dotenv': fake_dotenv}),
                      patch.dict(os.environ, {'DAYTRADE_TELEGRAM_PROFILE': directory, **process_overrides}, clear=True)):
                    sender = telegram_sender()
                    self.assertIsInstance(sender, TelegramSender)
                    self.assertEqual((sender.token, sender.route.chat_id), (telegram_token, '123'))

    def test_slack_auth_errors_classify_as_auth_in_daemon(self):
        for code in ('EXISTING_SLACK_BOT_TOKEN_REQUIRED', 'SLACK_CHANNEL_ID_INVALID'):
            with self.subTest(code=code):
                self.assertEqual(_error_details(ValueError(code))['error_code'], 'AUTH')

    def test_systemd_assets_timer_and_restart_modes(self):
        root = Path(__file__).resolve().parents[1]/'deploy/daytrade'
        self.assertIn('Restart=on-failure', (root/'daytrade-paper.service').read_text())
        timer = (root/'daytrade-paper.timer').read_text()
        self.assertIn('08:55:00 Asia/Seoul', timer)
        self.assertIn('Persistent=true', timer)
        self.assertIn('Restart=always', (root/'daytrade-dashboard.service').read_text())


if __name__ == '__main__': unittest.main()
