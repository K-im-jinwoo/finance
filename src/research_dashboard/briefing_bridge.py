"""Read saved AI commentary from research_inputs. No generation or refresh on GET."""
from datetime import date, datetime, time, timedelta, timezone
import json
import math
import re

from stock_assistant.briefing_feeds import SNAPSHOTS, clean_market_overview, clean_us_market
from stock_assistant.daytrade.contracts import KST
from stock_assistant.identifiers import is_korean_security_symbol

from .phase_b_db import DB_ERRORS, _research_database, absent, instant, research_database_path


def _utf8(value):
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _finite(value):
    if type(value) in (int, float):
        try:
            if math.isfinite(value):
                return value
        except OverflowError:
            pass
    return None


def _count(value):
    return value if type(value) is int and 0 <= value <= 10**8 else None


def _date(value):
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except (ValueError, TypeError):
        pass
    return None


def _today_timestamp(value, cutoff, *, morning=False):
    try:
        local = instant(value).astimezone(KST)
        if local > cutoff or local.date() != cutoff.astimezone(KST).date():
            return False
        return not morning or local.time() == time(8, 30)
    except (ValueError, TypeError, OverflowError):
        return False


def _rows(rows, limit, text, *, required=(), numbers=()):
    """Allowlist fields at each level. Never return provider or model objects verbatim."""
    result = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        if any(k in row and (not _utf8(row[k]) or len(row[k]) > text[k])
               for k in ("date", "time", "published_at", "prev_as_of") if k in text):
            continue
        item = {k: row[k][:length] for k, length in text.items() if _utf8(row.get(k))}
        for key in numbers:
            if key in row:
                item[key] = _finite(row[key])
        if any(item.get(k) in (None, "") for k in required):
            continue
        result.append(item)
        if len(result) == limit:
            break
    return result


def _label(value, limit=40):
    return (_utf8(value) and 0 < len(value) <= limit and value == value.strip()
            and not re.search(r"[\x00-\x1f\x7f<>]", value))


def _stocks(rows, limit=5):
    result = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or not is_korean_security_symbol(row.get("symbol")):
            continue
        clean = _rows([row], 1, {"symbol": 12, "name": 64, "description": 100, "reason": 200, "theme": 80,
                                  "relationship": 16}, required=("symbol", "name"), numbers=("change_pct", "turnover"))
        if not clean:
            continue
        item = clean[0]
        if _label(row.get("sector")):
            item["sector"] = row["sector"]
        tags = row.get("themes")
        if isinstance(tags, list) and len(tags) <= 8 and all(_label(tag) for tag in tags):
            item["themes"] = list(dict.fromkeys(tags))
        result.append(item)
        if len(result) == limit:
            break
    return result


def _data_status(row, phase, fields, cutoff):
    """Only surface status keys supplied by V1, reconciled with what survived validation."""
    result = {}
    local = cutoff.astimezone(KST)
    day = local.date().isoformat()
    if _count(row.get("news_count")) is not None:
        headlines = fields.get("disclosures_news", [])
        news = sum(item["kind"] == "NEWS" for item in headlines)
        # The mixed disclosures/news card can show only five headlines.
        result["news_count"] = max(news, row["news_count"]) if news and len(headlines) == 5 else news
    if _count(row.get("schedule_count")) is not None and row["schedule_count"] <= 32:
        result["schedule_count"] = sum(event["date"] > day if phase == "CLOSE" else event["date"] == day
                                       for event in fields.get("schedule", []))
    if type(row.get("distribution_present")) is bool:
        result["distribution_present"] = fields.get("distribution", {}).get("present", False)
    if phase == "CLOSE" and row.get("after_hours") in ("PENDING", "OBSERVED", "UNAVAILABLE"):
        section, hour, minute = SNAPSHOTS[phase]
        result["after_hours"] = ("OBSERVED" if fields.get(section, {}).get("present") else
                                 "PENDING" if local.time() < time(hour, minute) else "UNAVAILABLE")
    return result


def _distribution(row, day):
    missing = {"present": False}
    if row.get("present") is not True or not _date(row.get("session")) or row["session"] > day:
        return missing
    buckets = _rows(row.get("buckets"), 7, {"label": 16}, required=("label", "count"), numbers=("count",))
    if len(buckets) != 7 or any(_count(item["count"]) is None for item in buckets):
        return missing
    counts = [item["count"] for item in buckets]
    totals = [sum(counts[:3]), counts[3], sum(counts[4:])]
    if not sum(counts) or totals != [_count(row.get(k)) for k in ("up", "flat", "down")]:
        return missing
    result = {"present": True, "session": row["session"], "buckets": buckets,
              "up": totals[0], "flat": totals[1], "down": totals[2],
              "equal_weight_avg_pct": _finite(row.get("equal_weight_avg_pct"))}
    for key in ("kospi_count", "kosdaq_count", "universe_count"):
        if _count(row.get(key)) is not None:
            result[key] = row[key]
    coverage = _finite(row.get("coverage_pct"))
    if coverage is not None and 0 <= coverage <= 100:
        result["coverage_pct"] = coverage
    if row.get("source") in ("KRX_DELAYED", "KRX_EOD", "OHLCV", "INTRADAY_SAMPLE"):
        result["source"] = row["source"]
    if isinstance(row.get("delayed"), bool):
        result["delayed"] = row["delayed"]
    total = sum(counts)
    if result.get("universe_count", total) < total:
        return missing
    if ("kospi_count" in result and "kosdaq_count" in result
            and result["kospi_count"] + result["kosdaq_count"] > total):
        return missing
    if "source" in result and (result["source"] == "KRX_DELAYED") != result.get("delayed", False):
        return missing
    return result


def _upper_limits(row, day):
    if (row.get("present") is not True or _count(row.get("count")) is None
            or not _date(row.get("session")) or row["session"] > day):
        return {"present": False}
    others = row.get("others")
    return {"present": True, "session": row["session"], "count": row["count"],
            "leaders": _stocks(row.get("leaders"), 3),
            "others": [name[:64] for name in others[:500] if _utf8(name)] if isinstance(others, list) else []}


def _map_tiles(rows, classified, *, leading):
    result = {}
    for row in rows if isinstance(rows, list) else ():
        if (not isinstance(row, dict) or not _label(row.get("theme")) or row["theme"] in result
                or not is_korean_security_symbol(row.get("leader_symbol")) or not _label(row.get("leader_name"), 64)):
            continue
        count, up, news = (_count(row.get(key)) for key in ("count", "up_count", "news_count"))
        avg, weight, ratio, leader = (_finite(row.get(key)) for key in
                                       ("avg_change_pct", "weight", "up_ratio_pct", "leader_change_pct"))
        if (not count or count > classified or (leading and count < 2)
                or up is None or up > count or news is None
                or avg is None or not -100 <= avg <= 10000 or weight is None or not 0 < weight <= 10**9
                or ratio is None or not 0 <= ratio <= 100 or abs(ratio - 100 * up / count) > 0.050001
                or leader is None or not -100 <= leader <= 10000):
            continue
        members = row.get("members")
        if not isinstance(members, list) or not 1 <= len(members) <= min(count, 4):
            continue
        clean = []
        for member in members:
            if (not isinstance(member, dict) or not is_korean_security_symbol(member.get("symbol"))
                    or not _label(member.get("name"), 64) or _finite(member.get("change_pct")) is None
                    or not -100 <= member["change_pct"] <= 10000):
                break
            clean.append({key: member[key] for key in ("symbol", "name", "change_pct")})
        if (len(clean) != len(members) or len({item["symbol"] for item in clean}) != len(members)
                or clean[0] != {"symbol": row["leader_symbol"], "name": row["leader_name"], "change_pct": leader}):
            continue
        if len(clean) == count:
            # The engine independently rounds constituent rates and the raw mean to 2 decimals.
            rates = [item["change_pct"] for item in clean]
            if sum(rate > 0 for rate in rates) != up or abs(sum(rates) / count - avg) > 0.010001:
                continue
        result[row["theme"]] = {"theme": row["theme"], "leader_symbol": row["leader_symbol"],
                                "leader_name": row["leader_name"], "leader_change_pct": leader,
                                "count": count, "up_count": up, "up_ratio_pct": ratio, "news_count": news,
                                "avg_change_pct": avg, "weight": weight, "members": clean}
        if len(result) == (16 if leading else 64):
            break
    return list(result.values())


def _themes(section, cutoff):
    session = _date(section.get("session"))
    classified, total = _count(section.get("classified_count")), _count(section.get("total_count"))
    if (section.get("present") is not True or not session or session > cutoff.astimezone(KST).date().isoformat()
            or not classified or not total or classified > total):
        return {"present": False}
    result = {"present": True, "session": session, "classified_count": classified, "total_count": total}
    if isinstance(section.get("delayed"), bool):
        result["delayed"] = section["delayed"]
    for key, limit in (("strong_themes", 3), ("weak_themes", 2), ("theme_map", 16)):
        tiles = {}
        rows = _rows(section.get(key), limit, {"theme": 40, "leader_symbol": 12, "leader_name": 64},
                     required=("theme", "leader_symbol", "leader_name", "avg_change_pct", "weight", "count"),
                     numbers=("avg_change_pct", "weight", "count"))
        for tile in rows:
            if (not _count(tile["count"]) or tile["count"] > classified or not 0 < tile["weight"] <= 10**9
                    or not is_korean_security_symbol(tile["leader_symbol"])
                    or (key == "strong_themes" and tile["avg_change_pct"] <= 0)
                    or (key == "weak_themes" and tile["avg_change_pct"] >= 0)):
                continue
            tiles.setdefault(tile["theme"], tile)
        result[key] = list(tiles.values())
    if section.get("leading_method") == "ABS_MEAN_V1":
        result["leading_method"] = "ABS_MEAN_V1"
    for key in ("leading_themes", "sector_map"):
        if isinstance(section.get(key), list):
            result[key] = _map_tiles(section[key], classified, leading=key == "leading_themes")
    return result if result["theme_map"] else {"present": False}


def _schedule(rows):
    events = []
    for item in _rows(rows, 32, {"date": 10, "time": 5, "kind": 16, "label": 120},
                      required=("date", "kind", "label")):
        if not _date(item["date"]) or item["kind"] not in ("OPEN", "HOLIDAY", "IPO", "LISTING"):
            continue
        if "time" in item:
            try:
                if time.fromisoformat(item["time"]).strftime("%H:%M") != item["time"]:
                    continue
            except ValueError:
                continue
        events.append(item)
    return events


def _snapshot(section, cutoff, hour, minute):
    missing = {"present": False}
    if section.get("present") is not True:
        return missing
    target = cutoff.astimezone(KST).replace(hour=hour, minute=minute, second=0, microsecond=0)
    try:
        if not _utf8(section.get("as_of")) or instant(section["as_of"]) != target or target > cutoff:
            return missing
        first = instant(section["first_quote_at"])
        last = instant(section["last_quote_at"])
        if not target - timedelta(minutes=5) <= first <= last <= target:
            return missing
        base = date.fromisoformat(section["base_session"])
        age = (target.date() - base).days
        if not (age == 0 if hour == 18 else 1 <= age <= 7):
            return missing
    except (KeyError, ValueError, TypeError, OverflowError):
        return missing
    counts = {key: _count(section.get(key)) for key in ("up_count", "down_count", "count", "universe_count")}
    if (None in counts.values() or not counts["count"] or counts["count"] > counts["universe_count"]
            or counts["up_count"] + counts["down_count"] > counts["count"]):
        return missing
    return {"present": True, "as_of": section["as_of"], "base_session": base.isoformat(),
            "first_quote_at": first.isoformat(), "last_quote_at": last.isoformat(), **counts,
            "summary": section["summary"][:240] if _utf8(section.get("summary")) else "",
            "leaders": [stock for stock in _stocks(section.get("leaders"), 3) if (stock.get("change_pct") or 0) > 0]}


def _details(record):
    fields = {}
    cutoff = instant(record["as_of"])
    day = cutoff.astimezone(KST).date().isoformat()
    if isinstance(record.get("us_market"), dict):
        fields["us_market"] = clean_us_market(record["us_market"], cutoff)
    if isinstance(record.get("market_overview"), dict):
        fields["market_overview"] = clean_market_overview(record["market_overview"], cutoff,
                                                        closing=record["phase"] == "CLOSE")
    if isinstance(record.get("theme_summary"), dict):
        fields["theme_summary"] = _themes(record["theme_summary"], cutoff)
    section, hour, minute = SNAPSHOTS[record["phase"]]
    if isinstance(record.get(section), dict):
        fields[section] = _snapshot(record[section], cutoff, hour, minute)
    headline = record.get("headline")
    if _utf8(headline) and headline.strip():
        fields["headline"] = headline.strip()[:160]
    if record.get("generator") in ("HERMES_AI", "FALLBACK_EVIDENCE"):
        fields["generator"] = record["generator"]
    if isinstance(record.get("issues"), list):
        fields["issues"] = [
            {"title": item["title"][:300], "detail": item["detail"][:1000], "stocks": _stocks(item.get("stocks"))}
            for item in record["issues"][:5] if isinstance(item, dict)
            and all(_utf8(item.get(k)) for k in ("title", "detail"))
        ]
    if isinstance(record.get("checkpoints"), list):
        fields["checkpoints"] = [c[:500] for c in record["checkpoints"][:4] if _utf8(c)]
    if isinstance(record.get("highlights"), list):
        fields["highlights"] = [line[:240] for line in record["highlights"][:3] if _utf8(line) and line.strip()]
    if isinstance(record.get("distribution"), dict):
        fields["distribution"] = _distribution(record["distribution"], day)
    if isinstance(record.get("upper_limits"), dict):
        fields["upper_limits"] = _upper_limits(record["upper_limits"], day)
    if isinstance(record.get("news_keywords"), list):
        fields["news_keywords"] = _rows(record["news_keywords"], 4, {"keyword": 40, "summary": 300, "symbol": 12},
                                        required=("keyword", "summary"))
    if isinstance(record.get("disclosures_news"), list):
        items = _rows(record["disclosures_news"], 5, {"kind": 16, "symbol": 12, "name": 64, "title": 200,
                      "summary": 300, "published_at": 40}, required=("kind", "name", "title"), numbers=("change_pct",))
        fields["disclosures_news"] = [
            row for row in items if row["kind"] in ("DISCLOSURE", "NEWS")
            and ("published_at" not in row or _today_timestamp(row["published_at"], cutoff))
        ]
    if isinstance(record.get("issue_followup"), list):
        items = _rows(record["issue_followup"], 5, {"theme": 80, "symbol": 12, "name": 64, "prev_as_of": 40},
                      required=("symbol", "name"), numbers=("prev_pct", "current_pct"))
        fields["issue_followup"] = [
            row for row in items if is_korean_security_symbol(row["symbol"])
            and ("prev_as_of" not in row or _today_timestamp(row["prev_as_of"], cutoff, morning=True))
        ]
    if isinstance(record.get("schedule"), list):
        fields["schedule"] = _schedule(record["schedule"])
    if isinstance(record.get("data_status"), dict):
        status = _data_status(record["data_status"], record["phase"], fields, cutoff)
        if status:
            fields["data_status"] = status
    movers = record.get("movers")
    if isinstance(movers, dict):
        fields["movers"] = {key: _stocks(movers.get(key)) for key in ("gainers", "losers", "turnover")}
        fields["movers"]["session"] = movers.get("session") if _utf8(movers.get("session")) else None
        if movers.get("turnover_basis") in ("ACTUAL", "ESTIMATED"):
            fields["movers"]["turnover_basis"] = movers["turnover_basis"]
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
