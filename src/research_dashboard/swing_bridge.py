"""Read saved swing publications and stored performance records."""
from bisect import bisect_right
from datetime import datetime, timezone
from decimal import Decimal

from stock_assistant.backtest import SWING_POLICY
from stock_assistant.models import to_json_value
from stock_assistant.performance import KST, PerformanceStatus, summarize_performance
from stock_assistant.research_repository import ReadOnlyResearchRepository

from .phase_b_db import (
    DB_ERRORS, PERFORMANCE_ID, REPORT_MODES, SWING_ID, absent, dict_list, read_report,
    read_report_summaries, safe_evidence, scalar_fields, stock_database_path, valid_id,
)


_KIND = "swing_report"
_DURATIONS = ("ONE_OFF", "POTENTIALLY_PERSISTENT", "UNCLEAR")
_KRX = "KRX_OPEN_API"
_FIXTURE = "SYNTHETIC_FIXTURE"
_RETURN_PRECISION = Decimal("0.000001")
_CANDIDATE_FIELDS = (
    "symbol name rank turnover turnover_multiple sma20 close return_5d market_cap "
    "news_reference_date action_decision expected_holding_period"
)


def list_swing_reports(root):
    return read_report_summaries(root, kind=_KIND, contract=SWING_POLICY, id_pattern=SWING_ID)


def get_swing_report(root, report_id):
    if not valid_id(SWING_ID, report_id):
        return absent("INVALID_REPORT_ID")
    result = read_report(root, report_id, kind=_KIND, contract=SWING_POLICY)
    if not result["present"]:
        return result
    report = result["report"]
    safe = scalar_fields(report, "report_id contract policy_version as_of price_session status reason "
                                "orders_enabled news_checked_count")
    if report.get("mode") in REPORT_MODES:
        safe["mode"] = report["mode"]
    safe["candidates"] = [_safe_candidate(row) for row in dict_list(report.get("candidates"))]
    return {"present": True, "report": safe}


def _safe_candidate(row):
    candidate = scalar_fields(row, _CANDIDATE_FIELDS)
    if "price" in row:
        candidate["price"] = scalar_fields(row["price"], "strategy")
    articles = dict_list(row.get("news_evidence"))
    candidate["news_evidence"] = [safe_evidence(article) for article in articles]
    # Swing delivery currently calculates Hermes duration in memory. A report
    # without a saved classification cannot establish what Hermes reported.
    duration = row.get("hermes_duration")
    index = row.get("hermes_evidence_index")
    candidate["hermes_duration"] = duration if duration in _DURATIONS else None
    candidate["hermes_evidence_index"] = (
        index if candidate["hermes_duration"] and type(index) is int and 0 <= index < len(articles) else None
    )
    return candidate


def get_performance(root, report_id=None):
    if report_id is not None and not valid_id(PERFORMANCE_ID, report_id):
        return absent("INVALID_REPORT_ID")
    try:
        repository = ReadOnlyResearchRepository(stock_database_path(root))
        records = repository.list_performance_records(report_id=report_id)
        return {"present": True, "records": _enrich_records(repository, records), "summary": summarize_performance(records)}
    except FileNotFoundError:
        return absent("DATABASE_MISSING")
    except DB_ERRORS:
        return absent("DATABASE_UNAVAILABLE")


def _enrich_records(repository, records):
    if not records:
        return []
    symbols = sorted({record.symbol for record in records})
    names = repository.security_names(symbols)
    closes, sessions = _tracking_prices(repository, symbols, records, as_of=datetime.now(KST))
    enriched = []
    for record in records:
        bar = closes.get(record.symbol)
        close = Decimal(bar["close"]) if bar else None
        close_date = bar["trade_date"] if bar else None
        gross = net = elapsed = None
        if (
            close is not None
            and record.entry_price is not None
            and record.entry_price > 0
            and (not record.entry_date or not close_date or close_date >= record.entry_date)
            and record.status not in (PerformanceStatus.PENDING_ENTRY, PerformanceStatus.UNTRADABLE_ENTRY)
        ):
            price_ratio = close / record.entry_price
            fee = (record.round_trip_cost_bps or Decimal(0)) / 10_000
            gross = (price_ratio - 1).quantize(_RETURN_PRECISION)
            net = (price_ratio * (1 - fee) - 1).quantize(_RETURN_PRECISION)
        if record.entry_date and close_date and record.entry_date <= close_date:
            dates = sessions.get(bar["source"], ())
            elapsed = bisect_right(dates, close_date) - bisect_right(dates, record.entry_date)
        enriched.append(to_json_value(record) | to_json_value({
            "name": names.get(record.symbol), "latest_close": close, "latest_close_date": close_date,
            "current_gross_return": gross, "current_net_return": net, "elapsed_trading_days": elapsed,
        }))
    return enriched


def _tracking_prices(repository, symbols, records, *, as_of):
    close_query = """
        SELECT trade_date, json_extract(payload_json, '$.close') AS close, json_extract(payload_json, '$.source') AS source
        FROM ohlcv WHERE json_extract(payload_json, '$.source')=?
          AND symbol=? AND trade_date<=? AND observed_at<=?
          AND CAST(json_extract(payload_json, '$.close') AS REAL)>0
          AND CAST(json_extract(payload_json, '$.volume') AS INTEGER)>0
        ORDER BY trade_date DESC, observed_at DESC LIMIT 1
    """
    through = as_of.date().isoformat()
    observed = as_of.astimezone(timezone.utc).isoformat()
    first_entry = min((record.entry_date for record in records if record.entry_date), default=through)
    closes = {}
    sessions = {}
    with repository._connect() as connection:
        for symbol in symbols:
            for source in (_KRX, _FIXTURE):
                row = connection.execute(close_query, (source, symbol, through, observed)).fetchone()
                if row is not None:
                    closes[symbol] = row
                    break
        sources = {bar["source"] for bar in closes.values() if bar["trade_date"] > first_entry}
        if sources:
            placeholders = ",".join("?" for _ in sources)
            last_close = max(bar["trade_date"] for bar in closes.values())
            for row in connection.execute(f"""
                SELECT DISTINCT trade_date, json_extract(payload_json, '$.source') AS source FROM ohlcv
                WHERE trade_date>? AND trade_date<=? AND observed_at<=?
                  AND json_extract(payload_json, '$.source') IN ({placeholders})
                ORDER BY trade_date
            """, (first_entry, last_close, observed, *sorted(sources))):
                sessions.setdefault(row["source"], []).append(row["trade_date"])
    return closes, sessions
