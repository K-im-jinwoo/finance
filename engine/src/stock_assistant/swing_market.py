"""Korean exchange inputs and deterministic safety gates for swing screening."""
from datetime import timedelta
from decimal import Decimal
from html import unescape
from itertools import batched
import re

from .identifiers import require_korean_security_symbol
from .models import AssetType
from .news_research import event_from_dict, score_news
from .providers.http import UpstreamSchemaError, get_bytes

MARKETS = ('KOSPI', 'KOSDAQ')
FLOW_TRACK = 'SWING_FLOW_V1'
LEADER_TRACK = 'SWING_LEADER_V1'
DUAL_STRATEGY = 'SWING_DUAL_V1'
TRACK_LABELS = {FLOW_TRACK: '지속 수급 초입', LEADER_TRACK: '강세 주도주'}
TRACK_DESCRIPTIONS = {
    FLOW_TRACK: '최근 3일 연속 자금 유입 · 과열 전 추세 진입',
    LEADER_TRACK: '시장 대비 최근 1개월 강세 상위 · 정배열 양봉',
}
MIN_SWING_TURNOVER = Decimal('5000000000')
MIN_MARKET_CAP = Decimal('50000000000')
MARKET_BREADTH_WEAK_PCT = Decimal('45')
KIND_MANAGEMENT_URL = 'https://kind.krx.co.kr/investwarn/adminissue.do'
BLOCKED_WARNINGS = {'INVESTMENT_WARNING', 'INVESTMENT_RISK', 'LIQUIDATION_TRADING'}


def managed_equity_codes(*, fetch_bytes=get_bytes):
    response = fetch_bytes(KIND_MANAGEMENT_URL, query={
        'method': 'searchAdminIssueSub', 'forward': 'adminissue_down',
        'currentPageSize': '3000', 'pageIndex': '1', 'orderMode': '1', 'orderStat': 'D',
    }, timeout_seconds=10)
    try:
        raw = response.payload
        if len(raw) > 2_000_000:
            raise ValueError
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            text = raw.decode('cp949')
        table = re.search(r'<table\b[^>]*class=[\'\"]bbs_tb[\'\"][^>]*>(.*?)</table>', text, re.I | re.S)
        if table is None or not re.search(r'<th\b[^>]*>\s*종목코드\s*</th>', table[1]):
            raise ValueError
        codes = set()
        rows = re.findall(r'<tr\b[^>]*>(.*?)</tr>', table[1], re.I | re.S)
        data_rows = [row for row in rows if '<td' in row.lower()]
        if len(data_rows) >= 3000 or not data_rows:
            raise ValueError
        for row in data_rows:
            cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.I | re.S)
            if len(cells) == 1 and re.search(r'조회된.*없습니다', cells[0]):
                continue
            if len(cells) < 3:
                raise ValueError
            code = unescape(re.sub(r'<[^>]+>', '', cells[1])).strip()
            codes.add(require_korean_security_symbol(code))
        return codes
    except (ValueError, UnicodeError):
        raise UpstreamSchemaError('KIND_MANAGEMENT_LIST_INCOMPLETE') from None


def swing_price_signal(bars, turnover):
    if len(bars) != 21 or len(turnover) != 21:
        return None
    latest = bars[-1]
    average = sum(turnover[:-1]) / 20
    sma20 = sum(bar.close for bar in bars[-20:]) / 20
    if average <= 0 or latest.volume <= 0 or latest.close <= sma20 or bars[-6].close <= 0:
        return None
    multiple = turnover[-1] / average
    gain5 = latest.close / bars[-6].close - 1
    if turnover[-1] < 3_000_000_000 or multiple < Decimal('2.5') or gain5 > Decimal('0.25'):
        return None
    return {'turnover': turnover[-1], 'turnover_multiple': multiple, 'sma20': sma20,
            'close': latest.close, 'return_5d': gain5}


def _krx_values(store, client, market, sessions, *, clock, sleeper):
    values = []
    for session in sessions:
        key = f'{market}:{session.isoformat()}'
        cached = store.latest('swing_krx_values', key, as_of=clock())
        if cached:
            values.append(cached['payload'])
            continue
        rows = client.equity_values(market, session)
        sleeper(0.1)
        if not rows:
            raise UpstreamSchemaError('SWING_KRX_EQUITY_VALUES_UNAVAILABLE')
        store.put('swing_krx_values', key, rows, observed_at=clock())
        values.append(rows)
    return values


def _common_shares(repository, session):
    return [row for row in repository.list_securities()
            if row.asset_type is AssetType.COMMON and row.market.value in MARKETS
            and (row.listed_on is None or row.listed_on <= session)
            and (row.delisted_on is None or row.delisted_on > session)]


def swing_histories(repository, *, sessions, as_of):
    """Share a single point-in-time read across breadth and both screens."""
    histories = {}
    if len(sessions) < 20:
        return histories
    for security in _common_shares(repository, sessions[-1]):
        by_date = {bar.trade_date: bar for bar in repository.bars_for(
            security.symbol, as_of=as_of, limit=len(sessions) + 5)
            if bar.source == 'KRX_OPEN_API' and bar.close > 0}
        recent = []
        for day in reversed(sessions[-60:]):
            if day not in by_date:
                break
            recent.append(by_date[day])
        if len(recent) >= 20:
            histories[security] = recent[::-1]
    return histories


def compute_market_breadth(repository, *, sessions, as_of, histories=None):
    if histories is None:
        histories = swing_histories(repository, sessions=sessions, as_of=as_of)
    total = len(histories)
    above = sum(bars[-1].close * 20 > sum(bar.close for bar in bars[-20:])
                for bars in histories.values())
    ratio = Decimal(above * 100) / total if total else Decimal(0)
    return {'above_sma20': above, 'total': total, 'ratio_pct': ratio,
            'regime': 'WEAK' if ratio < MARKET_BREADTH_WEAK_PCT else 'STRONG'}


def _turnover_ratios(values, symbol):
    # Three current sessions and up to twenty preceding sessions, without overlap.
    if any(symbol not in day for day in values[-21:]):
        return None, None
    amounts = [Decimal(day[symbol]['turnover']) for day in values if symbol in day]
    prior20 = sum(amounts[-21:-1])
    multiple = amounts[-1] * 20 / prior20 if prior20 else None
    if len(amounts) != len(values):
        return multiple, None
    base = sum(amounts[:-3])
    flow = sum(amounts[-3:]) * (len(amounts) - 3) / (base * 3) if base else None
    return multiple, flow


def rank_swing_tracks(repository, store, krx_client, *, sessions, clock, sleeper, histories=None):
    sessions = tuple(sessions)
    if not 21 <= len(sessions) <= 65 or sessions != tuple(sorted(set(sessions))):
        raise ValueError('SWING_KRX_HISTORY_INCOMPLETE')
    if histories is None:
        histories = swing_histories(repository, sessions=sessions, as_of=clock())
    ranked = {track: [] for track in TRACK_LABELS}
    # Rank against all calculable common shares, before liquidity, cap and trend filters.
    returns = {sec: bars[-1].close / bars[-21].close - 1
               for sec, bars in histories.items() if len(bars) >= 21}
    # Equal returns share the cutoff rank. Turnover breaks ties in the final shortlist.
    cutoff = None
    if returns and len(sessions) >= 60:
        cutoff = sorted(returns.values(), reverse=True)[(len(returns) - 1) // 10]
    for market in MARKETS:
        securities = [sec for sec in returns if sec.market.value == market]
        if not securities:
            continue
        values = _krx_values(store, krx_client, market, sessions[-23:], clock=clock, sleeper=sleeper)
        for sec in securities:
            today = values[-1].get(sec.symbol)
            if not today:
                continue
            amount, cap = Decimal(today['turnover']), Decimal(today['market_cap'])
            if amount < MIN_SWING_TURNOVER or cap < MIN_MARKET_CAP:
                continue
            bars = histories[sec]
            latest = bars[-1]
            sma20 = sum(b.close for b in bars[-20:]) / 20
            if latest.volume <= 0 or latest.close <= sma20:
                continue
            sma60 = sum(b.close for b in bars[-60:]) / 60 if len(bars) >= 60 else None
            multiple, flow = _turnover_ratios(values, sec.symbol)
            gain5 = latest.close / bars[-6].close - 1
            signal = {'turnover': amount, 'market_cap': cap, 'turnover_multiple': multiple,
                      'flow_3d_multiple': flow, 'close': latest.close, 'sma20': sma20,
                      'sma60': sma60, 'return_5d': gain5, 'return_20d': returns[sec]}
            if flow is not None and flow >= Decimal('1.8') and 0 <= gain5 <= Decimal('0.20'):
                ranked[FLOW_TRACK].append((sec, {**signal, 'strategy_track': FLOW_TRACK,
                                                  'strategy_label': TRACK_LABELS[FLOW_TRACK]}))
            if (cutoff is not None and returns[sec] >= cutoff and sma60 is not None
                    and sma20 > sma60 and latest.close > latest.open):
                ranked[LEADER_TRACK].append((sec, {**signal, 'strategy_track': LEADER_TRACK,
                                                    'strategy_label': TRACK_LABELS[LEADER_TRACK]}))
    ranked[FLOW_TRACK].sort(key=lambda r: (-r[1]['turnover'], -r[1]['flow_3d_multiple'], r[0].symbol))
    ranked[LEADER_TRACK].sort(key=lambda r: (-r[1]['return_20d'], -r[1]['turnover'], r[0].symbol))
    return ranked


def rank_swing_prices(repository, store, krx_client, *, sessions, clock, sleeper):
    as_of = clock()
    securities = _common_shares(repository, sessions[-1])
    prices = []
    for market in MARKETS:
        market_securities = [row for row in securities if row.market.value == market]
        if not market_securities:
            continue
        values = _krx_values(store, krx_client, market, sessions, clock=clock, sleeper=sleeper)
        for security in market_securities:
            symbol = security.symbol
            if any(symbol not in day for day in values):
                continue
            cap = Decimal(values[-1][symbol]['market_cap'])
            if cap < MIN_MARKET_CAP or Decimal(values[-1][symbol]['turnover']) < 3_000_000_000:
                continue
            bars = [bar for bar in repository.bars_for(symbol, as_of=as_of, limit=25)
                    if bar.source == 'KRX_OPEN_API' and bar.trade_date <= sessions[-1]][-21:]
            if tuple(bar.trade_date for bar in bars) != sessions:
                continue
            signal = swing_price_signal(bars, [Decimal(day[symbol]['turnover']) for day in values])
            if signal:
                prices.append((security, {**signal, 'market_cap': cap}))
    return sorted(prices, key=lambda row: (-row[1]['turnover_multiple'], -row[1]['turnover'], row[0].symbol))


def safe_swing_shortlist(store, market_client, ranked, *, managed, clock, sleeper, limit, cache=None):
    cache = {} if cache is None else cache
    reference = cache.setdefault('reference', {})
    warnings = cache.setdefault('warnings', {})
    results = []
    as_of = clock()
    eligible = []
    for security, signal in ranked:
        symbol = security.symbol
        if symbol in managed:
            continue
        events = [event_from_dict(record['payload'])
                  for record in store.records('reviewed_event', symbol, as_of=as_of)]
        if score_news(symbol, events, None, as_of=as_of)['hard_exclusions']:
            continue
        eligible.append((security, signal))
    for batch in batched(eligible, 200):
        missing = [security.symbol for security, _ in batch if security.symbol not in reference]
        if missing:
            fetched = market_client.stock_reference(missing)
            reference.update({code: fetched.get(code, {}) for code in missing})
            sleeper(0.25)
        for security, signal in batch:
            row = reference.get(security.symbol, {})
            detail = row.get('koreanMarketDetail') or {}
            if (row.get('market') != security.market.value or row.get('status') != 'ACTIVE'
                    or not isinstance(detail, dict) or detail.get('krxTradingSuspended') is not False
                    or detail.get('liquidationTrading') is not False):
                continue
            if security.symbol not in warnings:
                warnings[security.symbol] = market_client.stock_warnings(security.symbol)
                sleeper(0.25)
            if warnings[security.symbol] & BLOCKED_WARNINGS:
                continue
            results.append((security, signal))
            if len(results) == limit:
                return results
    return results
