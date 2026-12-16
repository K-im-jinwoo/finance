"""Daily swing recommendation snapshot. Screening and evidence are code-owned."""
from datetime import datetime, timedelta, timezone
import hashlib
from itertools import zip_longest
import re
from time import sleep

from .backtest import SWING_DECISION, SWING_POLICY
from .models import to_json_value
from .news_cost import MAX_UNIFIED_NEWS_CALLS
from .news_discovery import _matches, discover_news
from .providers.news import NewsArticle
from .research_workflow import collect_calendar, market_session
from .swing_market import (
    DUAL_STRATEGY, TRACK_DESCRIPTIONS, TRACK_LABELS, compute_market_breadth,
    managed_equity_codes, rank_swing_tracks, safe_swing_shortlist, swing_histories,
)

SWING_NEWS_LIMIT = 15
KST = timezone(timedelta(hours=9))
THEME_EVENTS = ('신제품출시', '서비스출시', '상용화완료', '양산개시', '공장가동', '수출개시', '공급개시')
SPECULATION = ('기대', '전망', '예정', '논의', '검토', '가능성', '유력', '수주전',
               '입찰참여', '미확정', '상용화추진')
POLICY_ACTIONS = ('확정', '선정', '시행', '통과', '공고', '승인')
RISK_TERMS = ('횡령', '배임', '유상증자', '유증', '감자', '거래정지', '상장폐지', '감사의견거절',
              '의견거절', '소송', '리콜', '부도', '회생신청', '회생절차', '적자전환', '전환사채',
              '신주인수권부사채', '부인', '취소', '해지', '오보', '사실무근', '루머', '풍문', '찌라시',
              '불발', '미체결', '결정된사항없', '인수설', '매각설', '수주설', '합병설', '계약설')
THEME_TERMS = ('보안주', '보안株', '수혜', '강세', '동반상승', '동반급등', '일제히상승', '들썩',
               '수급집중', '수급쏠림', '수급유입', '순매수', '매수세', '돈몰린', '자금유입',
               '거래대금', '손바뀜', '주목', '확대', '성장', '수요증가', '기대감')
CYBER_EVENT = re.compile(r'해킹|사이버공격|유출|침해사고')
CYBER_BENEFIT = re.compile(r'보안주|보안株|수혜|강세|수요증가|수요확대|보안투자확대')


def _issuer_title(title, security):
    if _matches(title, security.name, title.casefold()):
        return True
    # Sector headlines can list short issuer names after an incident. Apply
    # the same token boundary to risk headlines so their veto cannot be lost.
    if len(security.name) != 2 or not re.search(rf'(?<!\w){re.escape(security.name)}(?!\w)', title, re.I):
        return False
    compact = re.sub(r'\s+', '', title)
    return ('보안주' in compact or CYBER_EVENT.search(compact) is not None
            or any(term in compact for term in RISK_TERMS))


def _cyber_risk(compact, name):
    """Allow sector beneficiaries only when the incident is not attributed to the issuer."""
    if not CYBER_EVENT.search(compact):
        return False
    issuer = re.sub(r'\s+', '', name.casefold())
    victim = re.search(re.escape(issuer) + r'(?:이|가|의|서|에서|은|는)?(?:\(\d{6}\))?[,·…:]*'
                       r'(?:고객|서버|개인|회원|대규모|내부|시스템|정보|자료|데이터)*'
                       r'(?:(?:해킹|사이버공격)(?:피해|당|받|발생|으로|에따른|사고|의혹)|유출|침해사고)',
                       compact)
    if victim:
        return True
    if not CYBER_BENEFIT.search(compact):
        return True
    # Keep ambiguous reports of actual damage blocked. A sector headline about
    # another victim must identify the external event separately from this issuer.
    for incident in re.finditer(r'(?:해킹|사이버공격)(?:피해|당|받|사고)|유출|침해사고', compact):
        prefix = compact[:incident.start()].rsplit(issuer, 1)[-1]
        if not re.search(r'(?:타사|타기업|다른기업|해외|미국|거래소|통신사|금융사|국내기업).{0,14}$', prefix):
            return True
    return False


def swing_report_id(session):
    digest = hashlib.sha256(f'{SWING_POLICY}:{session.isoformat()}'.encode()).hexdigest()
    return 'SW-' + digest[:24]


def swing_catalysts(security, articles, *, as_of):
    evidence = {}
    items = sorted(articles, key=lambda article: (-article.published_at.timestamp(), article.url))
    for article in items:
        if not (as_of - timedelta(hours=72) <= article.published_at <= article.observed_at <= as_of):
            continue
        title = article.title.casefold()
        if not _issuer_title(article.title, security):
            continue
        compact = re.sub(r'\s+', '', title)
        events = discover_news([article], [security], as_of=as_of, lookback_hours=72)['events']
        category = events[0]['category'] if events else None
        if (category == 'NEWS_RISK' or any(term in compact for term in RISK_TERMS)
                or _cyber_risk(compact, security.name)):
            return []
        factual = compact.replace('기대감', '')
        if any(term in factual for term in SPECULATION):
            continue
        if category == 'POLICY' and not any(term in compact for term in POLICY_ACTIONS):
            continue
        if category is None:
            if any(term in compact for term in ('동반약세', '하락', '급락', '감소', '악화', '둔화')):
                continue
            if any(term in compact for term in (*THEME_EVENTS, *THEME_TERMS)):
                category = 'THEME'
        if category is None:
            continue
        title_key = re.sub(r'[^0-9a-z가-힣]', '', title)
        if title_key not in evidence and all(row['url'] != article.url for row in evidence.values()):
            evidence[title_key] = {'category': category, 'title': article.title, 'url': article.url,
                                   'excerpt': article.description[:220],
                                   'published_at': article.published_at.isoformat()}
    # At equal publication time prefer confirmed company events to general theme news.
    return sorted(evidence.values(), key=lambda row: (
        -datetime.fromisoformat(row['published_at']).timestamp(), row['category'] == 'THEME'))[:3]


def _swing_news(store, client, shortlist, *, session, clock):
    results = {}
    missing = []
    for security, _ in shortlist:
        record = store.latest('swing_news_snapshot', f'{session}:{security.symbol}', as_of=clock())
        if record:
            results[security.symbol] = record['payload']['articles']
        else:
            missing.append(security)
    # One shared reservation per run. Cached snapshots do not consume the call budget.
    missing = missing[:MAX_UNIFIED_NEWS_CALLS]
    if missing:
        client.archive_batch(len(missing))
        for security in missing:
            page = client.archive_page(query=security.name, start=1)
            articles = [article for article in page.articles if _issuer_title(article.title, security)]
            encoded = to_json_value(articles)
            store.put('swing_news_snapshot', f'{session}:{security.symbol}', {'articles': encoded}, observed_at=page.observed_at)
            results[security.symbol] = encoded
    return {symbol: [NewsArticle(title=row['title'], url=row['url'],
                                 published_at=datetime.fromisoformat(row['published_at']),
                                 observed_at=datetime.fromisoformat(row['observed_at']),
                                 description=row['description']) for row in articles]
            for symbol, articles in results.items()}


def refresh_swing(repository, store, *, krx_client, market_client, news_client,
                  management_list=managed_equity_codes, clock=None, sleeper=sleep):
    clock = clock or (lambda: datetime.now(timezone.utc))
    collect_calendar(store, market_client, clock=clock)
    now = clock()
    pending = {'contract': SWING_POLICY, 'status': 'VERIFY_PENDING', 'orders_enabled': False, 'candidates': []}
    calendar = store.latest('market_calendar', 'KR', as_of=now)
    if calendar and calendar['payload']['date'] == now.astimezone(KST).date().isoformat():
        today = calendar['payload']['calendar']['today']
        if not today['integrated'].get('regularMarket'):
            return {**pending, 'status': 'SKIPPED', 'reason': 'SWING_NON_TRADING_DAY'}
    session, _ = market_session(store, as_of=now)
    check = repository.latest_daily_check(as_of=now)
    if session is None or not check or check.get('status') != 'READY' or check.get('target_date') != session.isoformat():
        return {**pending, 'reason': 'SWING_KRX_DAILY_UNVERIFIED'}
    previous = store.latest('swing_report', session.isoformat(), as_of=now)
    if previous:
        return previous['payload']
    sessions = tuple(day for day in repository.krx_sessions(after=session - timedelta(days=120), as_of=now)
                     if day <= session)[-65:]
    if len(sessions) < 21 or sessions[-1] != session:
        return {**pending, 'reason': 'SWING_KRX_HISTORY_INCOMPLETE'}

    histories = swing_histories(repository, sessions=sessions, as_of=now)
    breadth = compute_market_breadth(repository, sessions=sessions, as_of=now, histories=histories)
    ranked = rank_swing_tracks(repository, store, krx_client, sessions=sessions, clock=clock,
                               sleeper=sleeper, histories=histories)
    managed = management_list() if any(ranked.values()) else set()
    market_cache = {}
    shortlists = {track: safe_swing_shortlist(
        store, market_client, ranked[track], managed=managed, clock=clock, sleeper=sleeper,
        limit=SWING_NEWS_LIMIT, cache=market_cache) for track in TRACK_LABELS}
    # Interleave by track rank before reserving news calls. Each symbol is fetched once.
    unique = {}
    for pair in zip_longest(*shortlists.values()):
        for item in pair:
            if item is not None:
                unique.setdefault(item[0].symbol, item)
    news = _swing_news(store, news_client, unique.values(), session=session, clock=clock)
    now = clock()
    evidence = {s: swing_catalysts(unique[s][0], articles, as_of=now) for s, articles in news.items()}
    candidates, tracks = {}, []
    for track, shortlist in shortlists.items():
        selected = []
        for security, signal in shortlist:
            symbol = security.symbol
            articles = evidence.get(symbol)
            if not articles:
                continue
            if symbol not in candidates:
                published = datetime.fromisoformat(articles[0]['published_at'])
                candidates[symbol] = {
                    'symbol': symbol, 'name': security.name, **signal, 'strategy_tracks': [track],
                    'news_reference_date': published.astimezone(KST).date(), 'news_evidence': articles,
                    'action_decision': SWING_DECISION, 'expected_holding_period': '3/5/10 거래일',
                    'price': {'strategy': track}}
            else:
                candidates[symbol].update(strategy_tracks=list(TRACK_LABELS), strategy_track=DUAL_STRATEGY,
                                          strategy_label=' · '.join(TRACK_LABELS.values()),
                                          price={'strategy': DUAL_STRATEGY})
            selected.append(candidates[symbol])
            if len(selected) == 3:
                break
        tracks.append({'id': track, 'label': TRACK_LABELS[track], 'description': TRACK_DESCRIPTIONS[track],
                       'candidates': selected})
    report = to_json_value({'contract': SWING_POLICY, 'policy_version': SWING_POLICY, 'report_id': swing_report_id(session),
                           'as_of': now, 'price_session': session, 'status': 'READY', 'orders_enabled': False,
                           'market_breadth': breadth, 'tracks': tracks, 'news_checked_count': len(news),
                           'news_unchecked_count': len(unique) - len(news), 'candidates': list(candidates.values())})
    return store.publish_swing_report(session, report, observed_at=now)
