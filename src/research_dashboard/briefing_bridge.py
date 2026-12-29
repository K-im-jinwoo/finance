"""Read saved AI commentary from research_inputs. No generation or refresh on GET."""
from datetime import datetime, timezone
import json
import math

from .phase_b_db import DB_ERRORS, _research_database, absent, instant, research_database_path


def _utf8(value):
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _stocks(rows):
    result = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or not all(_utf8(row.get(k)) for k in ("symbol", "name")):
            continue
        stock = {"symbol": row["symbol"][:12], "name": row["name"][:64]}
        for key in ("change_pct", "turnover"):
            if key in row:
                value = row[key]
                stock[key] = value if type(value) in (int, float) and math.isfinite(value) else None
        result.append(stock)
        if len(result) == 5:
            break
    return result


def _details(record):
    fields = {}
    headline = record.get("headline")
    if _utf8(headline) and headline.strip():
        fields["headline"] = headline.strip()[:160]
    if record.get("generator") in ("HERMES_AI", "FALLBACK_EVIDENCE"):
        fields["generator"] = record["generator"]
    if isinstance(record.get("issues"), list):
        fields["issues"] = [
            {"title": item["title"][:300], "detail": item["detail"][:1000], "stocks": _stocks(item.get("stocks"))}
            for item in record["issues"][:3] if isinstance(item, dict)
            and all(_utf8(item.get(k)) for k in ("title", "detail"))
        ]
    if isinstance(record.get("checkpoints"), list):
        fields["checkpoints"] = [c[:500] for c in record["checkpoints"][:4] if _utf8(c)]
    movers = record.get("movers")
    if isinstance(movers, dict):
        fields["movers"] = {key: _stocks(movers.get(key)) for key in ("gainers", "losers", "turnover")}
        fields["movers"]["session"] = movers.get("session") if _utf8(movers.get("session")) else None
    return fields


def market_briefings(root):
    now = datetime.now(timezone.utc)
    records = []
    try:
        with _research_database(research_database_path(root)) as db:
            rows = db.execute("""
                SELECT rowid, input_id, observed_at, payload_json FROM research_inputs
                WHERE kind='market_briefing' AND symbol='ALL'
                  AND julianday(observed_at) <= julianday(?)
            """, (now.isoformat(),))
            for rowid, identifier, observed, raw in rows:
                try:
                    record = json.loads(raw)
                    if not isinstance(record, dict) or record.get("contract") != "MARKET_BRIEFING_V1":
                        continue
                    phase = record["phase"]
                    if phase not in ("PRE_MARKET", "INTRADAY", "CLOSE"):
                        continue
                    summary = record["summary"]
                    if not _utf8(summary) or not summary.strip() or len(summary) > 4000:
                        continue
                    as_of = instant(record["as_of"])
                    observed_dt = instant(observed)
                    if not as_of <= observed_dt <= now or not _utf8(identifier) or not _utf8(observed):
                        continue
                    item = {"as_of": as_of.isoformat(), "observed_at": observed,
                            "summary": summary.strip(), **_details(record)}
                    records.append(((as_of, observed_dt, rowid), identifier, phase, item))
                except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
                    continue
    except FileNotFoundError:
        return absent("DATABASE_MISSING")
    except DB_ERRORS:
        return absent("DATABASE_UNAVAILABLE")
    latest, history = {}, []
    for _, identifier, phase, item in sorted(records, key=lambda row: row[0], reverse=True):
        latest.setdefault(phase, item)
        if len(history) < 30:
            history.append({"id": identifier, "phase": phase, **item})
        elif len(latest) == 3:
            break
    return {"present": True, "briefings": latest, "history": history}
