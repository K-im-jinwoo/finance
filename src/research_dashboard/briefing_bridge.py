"""Read saved AI commentary from research_inputs. No generation or refresh on GET."""
from datetime import datetime, timezone
import json

from .phase_b_db import DB_ERRORS, _research_database, absent, instant, research_database_path


def market_briefings(root):
    now = datetime.now(timezone.utc)
    latest = {}
    try:
        with _research_database(research_database_path(root)) as db:
            rows = db.execute("""
                SELECT observed_at, payload_json FROM research_inputs
                WHERE kind='market_briefing' AND symbol='ALL'
                  AND julianday(observed_at) <= julianday(?)
                ORDER BY julianday(observed_at) DESC, rowid DESC
            """, (now.isoformat(),))
            for observed, raw in rows:
                try:
                    record = json.loads(raw)
                    if not isinstance(record, dict) or record.get("contract") != "MARKET_BRIEFING_V1":
                        continue
                    phase = record["phase"]
                    if phase not in ("PRE_MARKET", "INTRADAY", "CLOSE"):
                        continue
                    summary = record["summary"]
                    if not isinstance(summary, str) or not summary.strip() or len(summary) > 4000:
                        continue
                    as_of = instant(record["as_of"])
                    if not as_of <= instant(observed) <= now:
                        continue
                    if phase not in latest or as_of > instant(latest[phase]["as_of"]):
                        latest[phase] = {"as_of": as_of.isoformat(), "observed_at": observed,
                                         "summary": summary.strip()}
                except (KeyError, ValueError, TypeError, OverflowError):
                    continue
    except FileNotFoundError:
        return absent("DATABASE_MISSING")
    except DB_ERRORS:
        return absent("DATABASE_UNAVAILABLE")
    return {"present": True, "briefings": latest}
