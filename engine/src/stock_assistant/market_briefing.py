"""Deterministic market notes from saved observations only."""
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import sqlite3

from .backtest import SWING_POLICY
from .daytrade.contracts import KST
from .daytrade.ledger import APPLICATION_ID as DAYTRADE_ID, isolated_path
from .research_data import ResearchData
from .validation import validate_analysis_time

CONTRACT = "MARKET_BRIEFING_V1"
PHASES = ("PRE_MARKET", "INTRADAY", "CLOSE")
PHASE_LABELS = {"PRE_MARKET": "장전", "INTRADAY": "장중", "CLOSE": "장마감"}
MISSING = "저장 자료 없음 또는 부족으로 확인 불가"


def normalize_phase(value: str) -> str:
    if value == "PRE_MARKET":
        return value
    if isinstance(value, str) and value.lower() in ("pre-market", "intraday", "close"):
        return value.upper().replace("-", "_")
    raise ValueError("expected pre-market, intraday or close")


def _known(value, cutoff):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.utcoffset() is not None and stamp <= cutoff
    except (TypeError, ValueError, OverflowError):
        return False


def _readonly(path):
    return closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True))


def _object(raw):
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _bar(raw, day, observed, cutoff):
    bar = _object(raw)
    if not bar or bar.get("trade_date", day) != day or not _known(bar.get("observed_at", observed), cutoff):
        return None
    try:
        close = Decimal(str(bar["close"]))
        if not close.is_finite() or close <= 0:
            return None
        volume = bar.get("volume")
        amount = close * volume if type(volume) is int and volume >= 0 else None
        return close, amount
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return None


def _daily(db, cutoff):
    db.execute("BEGIN")
    days = db.execute("""
        SELECT DISTINCT trade_date FROM ohlcv WHERE trade_date<=? ORDER BY trade_date DESC
    """, (cutoff.astimezone(KST).date().isoformat(),))
    prices = {}
    for (day,) in days:
        try:
            if date.fromisoformat(day).isoformat() != day:
                continue
        except (TypeError, ValueError):
            continue
        rows = db.execute("""
            SELECT symbol, observed_at, payload_json FROM ohlcv
            WHERE trade_date=? ORDER BY rowid
        """, (day,))
        bars = {}
        versions = {}
        for symbol, observed, raw in rows:
            if not _known(observed, cutoff):
                continue
            version = datetime.fromisoformat(observed)
            if symbol in versions and version < versions[symbol]:
                continue
            bar = _bar(raw, day, observed, cutoff)
            if bar is not None:
                versions[symbol] = version
                bars[symbol] = bar
        if bars:
            prices[day] = bars
            if len(prices) == 2:
                break
    sessions = list(prices)
    if not sessions:
        return {}, MISSING
    current = prices[sessions[0]]
    previous = prices[sessions[1]] if len(sessions) > 1 else {}
    moves = [close.compare(previous[s][0]) for s, (close, _) in current.items() if s in previous]
    amounts = [amount for _, amount in current.values() if amount is not None]
    info = {"trade_date": sessions[0], "symbols": len(current), "compared": len(moves)}
    parts = [f"{sessions[0]} 저장 {len(current):,}종목"]
    if moves:
        up, down, flat = sum(m > 0 for m in moves), sum(m < 0 for m in moves), moves.count(0)
        info.update(previous_date=sessions[1], up=up, down=down, flat=flat)
        parts.append(f"{sessions[1]} 대비 상승 {up:,} · 하락 {down:,} · 보합 {flat:,}종목")
    else:
        parts.append(f"등락 비교는 {MISSING}")
    try:
        total = sum(amounts)
    except ArithmeticError:
        total = None
    if amounts and total is not None:
        info.update(estimated_turnover=str(total), volume_symbols=len(amounts))
        parts.append(f"{len(amounts):,}종목 거래대금 추정 {total:,}원(종가×거래량 합계)")
    else:
        parts.append(f"거래대금은 {MISSING}")
    return info, ", ".join(parts)


def _report(db, kind, contract, cutoff):
    rows = db.execute("""
        SELECT rowid, input_id, observed_at
        FROM research_inputs WHERE kind=? AND (kind!='unified_report' OR symbol='ALL')
    """, (kind,))
    versions = []
    for rowid, identifier, observed in rows:
        if not _known(observed, cutoff):
            continue
        try:
            stamp = datetime.fromisoformat(observed).astimezone(timezone.utc)
        except OverflowError:
            continue
        versions.append((stamp, rowid, identifier, observed))
    for stamp, rowid, identifier, observed in sorted(versions, reverse=True):
        raw, = db.execute("SELECT payload_json FROM research_inputs WHERE rowid=?", (rowid,)).fetchone()
        report = _object(raw)
        if not report or report.get("contract") != contract:
            continue
        analyzed = report.get("as_of")
        if not _known(analyzed, stamp):
            continue
        count = len(report["candidates"]) if isinstance(report.get("candidates"), list) else None
        info = {"input_id": identifier, "observed_at": observed, "as_of": analyzed, "candidates": count}
        label = "합성 자료 " if report.get("mode") == "SYNTHETIC" else ""
        candidates = f"후보 {count}종목" if count is not None else f"후보 수는 {MISSING}"
        return info, f"{label}{stamp.astimezone(KST):%Y-%m-%d %H:%M} KST 저장, {candidates}"
    return {}, MISSING


def _recent(db, cutoff):
    since = cutoff - timedelta(days=7)
    news = {"recent_news_snapshot": set(), "swing_news_snapshot": set()}
    filings = set()
    rows = db.execute("""
        SELECT kind, symbol, observed_at, payload_json FROM research_inputs
        WHERE kind IN ('recent_news_snapshot','swing_news_snapshot','dart_filing','dart_cursor')
          AND julianday(observed_at) BETWEEN julianday(?) AND julianday(?)
    """, (since.isoformat(), cutoff.isoformat()))
    for kind, symbol, observed, raw in rows:
        if not _known(observed, cutoff) or datetime.fromisoformat(observed) < since:
            continue
        payload = _object(raw)
        if payload is None or not _known(payload.get("observed_at", observed), cutoff):
            continue
        if kind in news:
            news[kind].add(symbol.split(":")[-1])
            continue
        items = [payload] if kind == "dart_filing" else payload.get("filings")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or not _known(item.get("observed_at", observed), cutoff):
                continue
            published = item.get("published_at")
            url = item.get("url")
            if (isinstance(url, str) and url and _known(published, cutoff)
                    and datetime.fromisoformat(published) >= since):
                filings.add(url)
    return {**{key: len(symbols) for key, symbols in news.items()}, "dart_filing": len(filings)}


def _daytrade(root, cutoff):
    day = cutoff.astimezone(KST).date().isoformat()
    try:
        session = root.resolve() / "daily" / day
        if session.resolve() != session:
            return {}
        with _readonly(isolated_path(session)) as db:
            if db.execute("PRAGMA application_id").fetchone()[0] != DAYTRADE_ID:
                return {}
            if db.execute("SELECT value FROM meta WHERE key='synthetic'").fetchone() != ("false",):
                return {}
            rows = db.execute("SELECT at, payload, outcome FROM events")
            count = sum(1 for at, payload, outcome in rows if _known(at, cutoff)
                        and _object(payload) is not None and _object(outcome) is not None)
            return {"session": day, "events": count} if count else {}
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        return {}


def build_market_briefing(phase: str, *, stock_db: Path, research_db: Path,
                          as_of: datetime | None = None, daytrade_root: Path | None = None) -> dict:
    phase = normalize_phase(phase)
    cutoff = validate_analysis_time(as_of or datetime.now(timezone.utc))
    store = ResearchData(research_db, source_database=stock_db, read_only=True)
    sources = {}
    with _readonly(stock_db) as db:
        sources["ohlcv"], daily = _daily(db, cutoff)
    lines = [f"{cutoff.astimezone(KST):%Y-%m-%d %H:%M} KST {PHASE_LABELS[phase]} 시황", f"일봉 · {daily}"]
    with _readonly(store.path) as db:
        db.execute("BEGIN")
        for kind, contract, label in (("unified_report", "UNIFIED_RESEARCH_V1", "통합"),
                                      ("swing_report", SWING_POLICY, "스윙")):
            sources[kind], detail = _report(db, kind, contract, cutoff)
            lines.append(f"{label} 보고서 · {detail}")
        sources.update(_recent(db, cutoff))
    for kind, label, unit in (("recent_news_snapshot", "뉴스 검색 기록", "종목"),
                              ("swing_news_snapshot", "스윙 뉴스 검색 기록", "종목"),
                              ("dart_filing", "DART 공시", "건")):
        count = sources[kind]
        lines.append(f"최근 7일 {label} · " + (f"{count:,}{unit}" if count else MISSING))
    if phase != "PRE_MARKET" and daytrade_root is not None:
        state = sources["daytrade"] = _daytrade(daytrade_root, cutoff)
        lines.append("당일 단타 모의 원장 · " + (f"이벤트 {state['events']:,}건" if state else MISSING))
    return {"contract": CONTRACT, "phase": phase, "as_of": cutoff.isoformat(),
            "summary": "\n".join(lines)[:4000], "sources": sources}


def publish_market_briefing(phase: str, *, stock_db: Path, research_db: Path,
                            as_of: datetime | None = None, observed_at: datetime | None = None,
                            daytrade_root: Path | None = None) -> dict:
    cutoff = validate_analysis_time(as_of or datetime.now(timezone.utc))
    observed_at = validate_analysis_time(observed_at or cutoff, label="observed_at")
    if observed_at < cutoff:
        raise ValueError("observed_at must be at or after as_of")
    payload = build_market_briefing(phase, stock_db=stock_db, research_db=research_db,
                                    as_of=cutoff, daytrade_root=daytrade_root)
    store = ResearchData(research_db, source_database=stock_db)
    identifier = store.put("market_briefing", "ALL", payload, observed_at=observed_at)
    # Identical payloads retain their first observation via INSERT OR IGNORE.
    saved = store.get(identifier, as_of=datetime.now(timezone.utc))
    if saved is None:
        raise ValueError("saved briefing unavailable")
    return {"input_id": identifier, "observed_at": saved["observed_at"],
            **{key: payload[key] for key in ("phase", "as_of", "summary", "sources")}}
