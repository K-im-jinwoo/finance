"""Optional batch-only market feeds. Sanitizers are pure and also guard saved inputs."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser
from http.client import HTTPException
from inspect import signature
import json
import logging
import re
from time import monotonic, sleep
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import Request, build_opener

from .briefing_themes import investment_label, map_theme_label
from .daytrade.contracts import KST, instant
from .daytrade.service_runtime import NoRedirect
from .identifiers import is_korean_security_symbol
from .providers.http import (AuthenticationError, BinaryResponse, NetworkError, ProviderError, RateLimitError,
                             UpstreamSchemaError, get_json, post_form_json)
from .providers.krx import KRX_SECURITY_ENDPOINTS
from .providers.toss import TOSS_BASE_URL, TOSS_SOURCE, normalize_toss_candles, normalize_toss_prices
from .repository import _intraday_candle_from_dict, _market_quote_from_dict

US_INDICES = {"^DJI": "다우", "^GSPC": "S&P500", "^IXIC": "나스닥", "^SOX": "필라델피아 반도체"}
US_FEATURED = {"NVDA": "엔비디아", "AVGO": "브로드컴", "AMD": "AMD", "INTC": "인텔", "MU": "마이크론"}
KR_MARKETS = {"KOSPI": "STK", "KOSDAQ": "KSQ"}
INVESTORS = {"외국인": "foreign", "기관합계": "institution", "개인": "retail"}
KRX_STAT = "https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd"
KRX_HEADERS = {
    "Referer": "https://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd?menuId=MDC0201",
    "Origin": "https://data.krx.co.kr",
    "User-Agent": "Mozilla/5.0",
}
TIMEOUT = 5
SNAPSHOTS = {"PRE_MARKET": ("pre_market", 8, 30), "INTRADAY": ("intraday_snapshot", 12, 0),
             "CLOSE": ("after_hours", 18, 0)}


def _number(raw, *, integer=False, decimal=False):
    if type(raw) not in (str, int, float, Decimal):
        return None
    text = str(raw).strip().replace("−", "-")
    if len(text) > 40 or not re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", text):
        return None
    number = Decimal(text.replace(",", ""))
    if abs(number) > 10**18 or (integer and number != int(number)):
        return None
    if decimal:
        return number
    return int(number) if integer else float(number)


def _pct(value):
    number = _number(value.removesuffix("%") if isinstance(value, str) else value)
    return round(number, 2) if number is not None and -100 <= number <= 10000 else None


def _stamp(value, cutoff, days=5):
    try:
        stamp = instant(value)
        if cutoff - timedelta(days=days) <= stamp <= cutoff:
            return stamp
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _dict(row):
    return row if isinstance(row, dict) else {}


def _rows(rows):
    return (row for row in rows if isinstance(row, dict)) if isinstance(rows, list) else ()


def _name(value):
    if isinstance(value, str) and not re.search(r"[\x00-\x1f\ud800-\udfff]", value):
        return value.strip()[:64]
    return ""


logger = logging.getLogger(__name__)


def _diagnose(event, **fields):
    logger.info("%s %s", event, json.dumps(fields, ensure_ascii=False), extra=fields)


def _request(fetch, url, query, *, parser=None, session=None):
    krx = url == KRX_STAT
    endpoint = query["bld"].split("/")[-1] if krx else ("naver_index" if "/index/" in url else "us_chart")
    stats = dict(endpoint=endpoint, http_status=None, stage="request", response_keys=[],
                 raw_rows=0, date_matched_rows=0, undated_rows=0, valid_rows=0)
    if krx:
        stats.update(bld=endpoint, market=query.get("mktId"), investor=query.get("invstTpCd"))
    try:
        if krx:
            post = post_form_json if fetch is None else fetch
            options = dict(form=query, headers=KRX_HEADERS, timeout_seconds=TIMEOUT)
            if fetch is not None:
                try:
                    signature(fetch).bind(url, **options)
                    for attr in ("side_effect", "_mock_wraps"):
                        target = getattr(fetch, attr, None)
                        if callable(target):
                            signature(target).bind(url, **options)
                except (TypeError, ValueError):
                    del options["headers"]
            response = post(url, **options)
        else:
            response = (fetch or get_json)(url, query=query, timeout_seconds=TIMEOUT)
        status = getattr(response, "status", None)
        stats.update(http_status=status if isinstance(status, int) else None, stage="http")
        if status != 200:
            return {}
        payload = _dict(getattr(response, "payload", None))
        stats.update(stage="payload", response_keys=[
            key for key in payload if isinstance(key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,31}", key)
            and not re.search("token|secret|auth|password|client|api_key", key, re.I)][:24])
        if parser:
            stats["stage"] = "parse"
            result = parser(payload, session, stats=stats)
            if result:
                stats["stage"] = "success"
            return result
        if payload:
            stats["stage"] = "success"
        return payload
    except (HTTPException, OSError, ProviderError, ValueError, OverflowError, RecursionError) as exc:
        context = _dict(getattr(exc, "request_context", None))
        status = context.get("http_status")
        stats.update(exception=type(exc).__name__, http_status=status if isinstance(status, int) else None)
        if context.get("phase") in ("CONNECTION_OR_HEADERS", "RESPONSE_BODY", "JSON_DECODE", "RESPONSE_STATUS"):
            stats["stage"] = context["phase"]
        return {}
    finally:
        _diagnose("market_feed", **stats)


def parse_us_chart(payload, code, cutoff):
    """One-day chart only. chartPreviousClose on multi-day charts is a different baseline."""
    chart = _dict(_dict(payload).get("chart"))
    results = chart.get("result")
    if chart.get("error") or not isinstance(results, list) or len(results) != 1:
        return None
    meta = _dict(_dict(results[0]).get("meta"))
    if meta.get("symbol") != code:
        return None
    epoch = _number(meta.get("regularMarketTime"), integer=True)
    if epoch is None or not 0 < epoch < 10**10:
        return None
    stamp = _stamp(datetime.fromtimestamp(epoch, timezone.utc), cutoff)
    value = _number(meta.get("regularMarketPrice"))
    previous = _number(meta.get("previousClose", meta.get("chartPreviousClose")))
    if not stamp or not value or value <= 0 or not previous or previous <= 0:
        return None
    rate = _pct((value / previous - 1) * 100)
    if rate is None:
        return None
    return {"code": code, "value": value, "change_pct": rate, "as_of": stamp.isoformat()}


def clean_us_market(data, cutoff):
    stamp = _stamp(_dict(data).get("as_of"), cutoff)
    if not stamp or data.get("present") is not True:
        return {"present": False}
    indices, featured = {}, {}
    for row in _rows(data.get("indices")):
        code = _name(row.get("code"))
        value, pct = _number(row.get("value")), _pct(row.get("change_pct"))
        traded_at = _stamp(row.get("as_of"), stamp)
        if "as_of" in row and not traded_at:
            continue
        if "regularMarketTime" in row:
            epoch = _number(row["regularMarketTime"], integer=True)
            if epoch is None or not 0 < epoch < 10**10:
                continue
            traded_at = _stamp(datetime.fromtimestamp(epoch, timezone.utc), stamp)
            if not traded_at:
                continue
        if code in US_INDICES and value and value > 0 and pct is not None:
            indices[code] = {"code": code, "name": US_INDICES[code], "value": value, "change_pct": pct}
            if traded_at:
                indices[code]["as_of"] = traded_at.isoformat()
    for row in _rows(data.get("featured")):
        symbol, pct = _name(row.get("symbol")), _pct(row.get("change_pct"))
        traded_at = _stamp(row.get("as_of"), cutoff)
        if "as_of" in row and not traded_at:
            continue
        if symbol in US_FEATURED and pct is not None:
            featured[symbol] = {"symbol": symbol, "name": US_FEATURED[symbol], "change_pct": pct}
            if traded_at:
                featured[symbol]["as_of"] = traded_at.isoformat()
    if not indices:
        return {"present": False}
    summary = " · ".join(f"{row['name']} {row['change_pct']:+.2f}%" for row in indices.values())
    return {"present": True, "as_of": stamp.isoformat(), "summary": summary,
            "indices": list(indices.values()), "featured": list(featured.values())}


def collect_us_market(cutoff, *, fetch=None):
    rows = []
    for code in (*US_INDICES, *US_FEATURED):
        url = "https://query1.finance.yahoo.com/v8/finance/chart/" + quote(code, safe="")
        payload = _request(fetch, url, {"interval": "1d", "range": "1d"})
        row = parse_us_chart(payload, code, cutoff)
        if row:
            rows.append(row)
    latest = max((instant(row["as_of"]) for row in rows if row["code"] in US_INDICES), default=None)
    if not latest:
        return {"present": False}
    # A suspended ticker or an independently stale endpoint must not pollute a different session.
    rows = [row for row in rows if instant(row["as_of"]).date() == latest.date()]
    return clean_us_market({
        "present": True, "as_of": latest.isoformat(),
        "indices": [row for row in rows if row["code"] in US_INDICES],
        "featured": [{"symbol": row["code"], "change_pct": row["change_pct"], "as_of": row["as_of"]}
                     for row in rows if row["code"] in US_FEATURED],
    }, cutoff)


def _kr_traded_at(row, cutoff):
    try:
        traded_at = datetime.fromisoformat(row.get("localTradedAt"))
        if traded_at.tzinfo is None:
            traded_at = traded_at.replace(tzinfo=KST)
    except (TypeError, ValueError, OverflowError):
        return None
    return _stamp(traded_at, cutoff, 7)


def _closed_index(row):
    return any(row.get(key) in ("CLOSE", "CLOSED") for key in ("marketStatus", "market_status", "session"))


def parse_kr_index(payload, market, cutoff):
    row = _dict(payload)
    if market not in KRX_SECURITY_ENDPOINTS or row.get("itemCode", row.get("symbolCode", market)) != market:
        return None
    stamp = _kr_traded_at(row, cutoff)
    value, rate = _number(row.get("closePrice")), _pct(row.get("fluctuationsRatio"))
    if stamp and value and value > 0 and rate is not None:
        index = {"as_of": stamp.isoformat(), "value": value, "change_pct": rate}
        if _closed_index(row):
            index["market_status"] = "CLOSE"
        return index
    return None


def _krx_rows(payload, session, stats=None, *, sectors=False):
    rows = payload.get("block1") if sectors else payload.get("output", payload.get("OutBlock_1"))
    if stats is not None:
        stats["raw_rows"] = len(rows) if isinstance(rows, list) else 0
    for row in _rows(rows):
        if "TRD_DD" not in row and "BAS_DD" not in row:
            if stats is not None:
                stats["undated_rows"] += 1
            yield row
            continue
        stamp = row.get("TRD_DD", row.get("BAS_DD"))
        if isinstance(stamp, str) and stamp.replace("/", "").replace("-", "") == session.replace("-", ""):
            if stats is not None:
                stats["date_matched_rows"] += 1
            yield row


def _krx_clock(raw):
    match = re.fullmatch(r"(\d{4}\.\d{2}\.\d{2}) (AM|PM) (0?[1-9]|1[012]):(\d\d):(\d\d)", _name(raw))
    if match:
        try:
            day = date.fromisoformat(match[1].replace(".", "-"))
            hour = int(match[3]) % 12 + (12 if match[2] == "PM" else 0)
            return datetime(day.year, day.month, day.day, hour, int(match[4]), int(match[5]), tzinfo=KST)
        except ValueError:
            pass
    return None


def collect_krx_market_prices(session, *, phase="INTRADAY", cutoff=None, clock=None, fetch=None):
    def parse_prices(payload, session, *, stats):
        effective_cutoff = instant(clock()) if clock else (instant(cutoff) if cutoff is not None else None)
        stamp = _krx_clock(payload.get("CURRENT_DATETIME"))
        if stamp is None:
            if phase == "CLOSE":
                return {}
        else:
            start = (15, 30) if phase == "CLOSE" else (9, 0)
            if (stamp.date().isoformat() != session or (stamp.hour, stamp.minute) < start
                    or (effective_cutoff is not None and stamp > effective_cutoff)):
                return {}
        rows = {}
        untraded_rows = {}
        for row in _krx_rows(payload, session, stats):
            if stamp is None and "TRD_DD" not in row and "BAS_DD" not in row:
                continue
            market = _name(row.get("MKT_NM"))
            if market == "KOSDAQ GLOBAL":
                market = "KOSDAQ"
            symbol = _name(row.get("ISU_SRT_CD"))
            if market not in KR_MARKETS or not is_korean_security_symbol(symbol):
                continue
            metadata = {"name": _name(row.get("ISU_ABBRV")) or symbol, "market": market,
                        "sector_type": _name(row.get("SECT_TP_NM"))}
            volume = _number(row.get("ACC_TRDVOL"), integer=True)
            if volume == 0:
                if symbol not in rows:
                    untraded_rows[symbol] = metadata
                continue
            turnover = _number(row.get("ACC_TRDVAL"), integer=True)
            cap = _number(row.get("MKTCAP"), integer=True)
            close, pct = (_number(row.get(key), decimal=True) for key in ("TDD_CLSPRC", "FLUC_RT"))
            if (volume is None or volume < 0 or turnover is None or turnover < 0
                    or close is None or close <= 0 or pct is None or not -100 < pct <= 10000):
                continue
            untraded_rows.pop(symbol, None)
            rows[symbol] = {"symbol": symbol, **metadata,
                            "close": close, "change_pct": pct, "volume": volume, "turnover": turnover,
                            "market_cap": cap if cap is not None and cap >= 0 else None}
        stats.update(valid_rows=len(rows), untraded_count=len(untraded_rows))
        if not rows:
            return {}
        delayed = phase == "INTRADAY"
        return {"present": True, "session": session, "source": "KRX_DELAYED" if delayed else "KRX_EOD",
                "delayed": delayed, "delay_minutes": 20 if delayed else 0,
                "as_of": stamp.isoformat() if stamp else None, "untraded_count": len(untraded_rows),
                "untraded_rows": untraded_rows, "rows": rows}

    query = {"bld": "dbms/MDC/STAT/standard/MDCSTAT01501", "mktId": "ALL", "trdDd": session.replace("-", ""),
             "share": "1", "money": "1", "csvxls_isNo": "false", "locale": "ko_KR"}
    return _request(fetch, KRX_STAT, query, parser=parse_prices, session=session) or {"present": False}


def parse_investors(payload, session, *, stats=None):
    totals = {}
    for row in _krx_rows(payload, session, stats):
        # KRX 12009 daily, summary view, net trading value, won (TRDVAL2 is other corporations).
        if row.get("TRD_DD") and "TRDVAL1" in row and "TRDVAL5" not in row:
            valid = False
            for field, key in (("TRDVAL1", "institution"), ("TRDVAL3", "retail"), ("TRDVAL4", "foreign")):
                net = _number(row.get(field), integer=True)
                if net is not None:
                    totals[key] = net
                    valid = True
            if valid and stats is not None:
                stats["valid_rows"] += 1
            continue
        key = INVESTORS.get(_name(row.get("INVST_TP_NM")))
        net = _number(row.get("NETBID_TRDVAL", row.get("TRDVAL_NETBUY")), integer=True)
        if key and net is not None:
            totals[key] = net
            if stats is not None:
                stats["valid_rows"] += 1
    return totals


def parse_buys(payload, session, *, stats=None):
    buys = {}
    for row in _krx_rows(payload, session, stats):
        symbol = row.get("ISU_SRT_CD") or row.get("ISU_CD")
        name = _name(row.get("ISU_ABBRV") or row.get("ISU_NM"))
        net = _number(row.get("NETBID_TRDVAL", row.get("NETBUY_TRDVAL")), integer=True)
        if is_korean_security_symbol(symbol) and name and net and net > 0:
            if stats is not None:
                stats["valid_rows"] += 1
            buys[symbol] = {"symbol": symbol, "name": name, "net_buy": net}
    return sorted(buys.values(), key=lambda row: (-row["net_buy"], row["symbol"]))


def clean_market_overview(data, cutoff, *, closing=False):
    stamp = _stamp(_dict(data).get("as_of"), cutoff, 7)
    if not stamp or data.get("present") is not True:
        return {"present": False}
    try:
        session = date.fromisoformat(data["session"])
        if session > stamp.astimezone(KST).date() or (cutoff.astimezone(KST).date() - session).days > 7:
            return {"present": False}
    except (TypeError, ValueError, KeyError):
        return {"present": False}
    result = {"present": True, "as_of": stamp.isoformat(), "session": session.isoformat(), "investor_flow": {}}
    for key in ("kospi", "kosdaq"):
        index = _dict(data.get(key))
        value, rate = _number(index.get("value")), _pct(index.get("change_pct"))
        timestamps = []
        if "as_of" in index:
            timestamps.append(_stamp(index["as_of"], stamp, 7))
        if "localTradedAt" in index:
            timestamps.append(_kr_traded_at(index, stamp))
        timestamp_ok = all(t and t.astimezone(KST).date() == session for t in timestamps)
        if closing:
            # The envelope records the fetch time, which can be hours after the last index tick.
            market_close = datetime.combine(session, datetime.min.time(), KST).replace(hour=15, minute=30)
            timestamp_ok = timestamp_ok and (min(timestamps) >= market_close if timestamps else _closed_index(index))
        if value and value > 0 and rate is not None and timestamp_ok:
            result[key] = {"value": value, "change_pct": rate, "equal_avg_pct": _pct(index.get("equal_avg_pct"))}
            if type(index.get("stock_count")) is int and index["stock_count"] > 0:
                result[key]["stock_count"] = index["stock_count"]
            if timestamps:
                result[key]["as_of"] = min(timestamps).isoformat()
            if _closed_index(index):
                result[key]["market_status"] = "CLOSE"
        flow = _dict(_dict(data.get("investor_flow")).get(key))
        totals = {k: net for k in INVESTORS.values() if (net := _number(flow.get(k), integer=True)) is not None}
        if totals:
            result["investor_flow"][key] = totals
    for group in ("foreign_top_buys", "institution_top_buys", "dual_buys"):
        rows = {}
        for row in _rows(data.get(group)):
            symbol, name = row.get("symbol"), _name(row.get("name"))
            net = _number(row.get("net_buy"), integer=True)
            if is_korean_security_symbol(symbol) and name and net and net > 0:
                rows[symbol] = {"symbol": symbol, "name": name, "net_buy": net}
        result[group] = sorted(rows.values(), key=lambda row: (-row["net_buy"], row["symbol"]))[:3]
    if not any(result.get(key) for key in ("kospi", "kosdaq", "investor_flow", "foreign_top_buys",
                                           "institution_top_buys", "dual_buys")):
        return {"present": False}
    return result


def collect_kr_flow(cutoff, phase, daily_session=None, *, fetch=None, clock=None):
    """Amounts use won throughout. Only compare single-session, unscaled KRX data."""
    today = cutoff.astimezone(KST).date()
    indices = {}
    for market in KR_MARKETS:
        payload = _request(fetch, f"https://m.stock.naver.com/api/index/{market}/basic", {})
        index = parse_kr_index(payload, market, instant(clock()) if clock else cutoff)
        if index:
            indices[market] = index
    dates = {market: instant(index["as_of"]).astimezone(KST).date() for market, index in indices.items()}
    session = today
    if phase == "PRE_MARKET":
        previous = [day for day in dates.values() if day < today]
        if daily_session:
            previous.append(date.fromisoformat(daily_session))
        session = max((day for day in previous if day < today), default=None)
        if not session or (today - session).days > 7:
            return {"present": False}
    iso_day = session.isoformat()
    params = {"strtDd": session.strftime("%Y%m%d"), "endDd": session.strftime("%Y%m%d"),
              "share": "1", "money": "1", "locale": "ko_KR"}
    result = {"present": True, "as_of": cutoff.isoformat(), "session": iso_day, "investor_flow": {}}
    for market, market_id in KR_MARKETS.items():
        if dates.get(market) == session:
            result[market.lower()] = indices[market]
        query = {**params, "bld": "dbms/MDC/STAT/standard/MDCSTAT02202", "mktId": market_id,
                 "inqTpCd": "2", "trdVolVal": "2", "askBid": "3", "etf": "", "etn": "", "elw": ""}
        result["investor_flow"][market.lower()] = _request(
            fetch, KRX_STAT, query, parser=parse_investors, session=iso_day)
    buys = {}
    for key, code in (("foreign", "9000"), ("institution", "7050")):
        query = {**params, "bld": "dbms/MDC/STAT/standard/MDCSTAT02401", "mktId": "ALL", "invstTpCd": code}
        buys[key] = _request(fetch, KRX_STAT, query, parser=parse_buys, session=iso_day) or []
        result[key + "_top_buys"] = buys[key][:3]
    # Intersect before truncating each list. A dual buy can fall outside either top three.
    institutions = {row["symbol"]: row["net_buy"] for row in buys["institution"]}
    result["dual_buys"] = [
        {**row, "net_buy": row["net_buy"] + institutions[row["symbol"]]}
        for row in buys["foreign"] if row["symbol"] in institutions
    ]
    # An intraday tick can arrive after the batch started. Never backdate the observation.
    if clock:
        cutoff = instant(clock())
        if cutoff.astimezone(KST).date() != today:
            return {"present": False}
        result["as_of"] = cutoff.isoformat()
    return clean_market_overview(result, cutoff, closing=phase == "CLOSE")


def collect_sectors(session, *, fetch=None):
    """KRX 12025. Only the sector name is needed, never the prices in this response."""
    if not session:
        return {}
    def parse_sectors(payload, session, *, stats):
        parsed = {}
        for row in _krx_rows(payload, session, stats, sectors=True):
            symbol, label = row.get("ISU_SRT_CD"), _name(row.get("IDX_IND_NM"))
            if is_korean_security_symbol(symbol) and label:
                parsed[symbol] = label
                stats["valid_rows"] += 1
        return parsed

    sectors = {}
    for market_id in KR_MARKETS.values():
        query = {"bld": "dbms/MDC/STAT/standard/MDCSTAT03901", "trdDd": session.replace("-", ""),
                 "mktId": market_id, "locale": "ko_KR"}
        sectors.update(_request(fetch, KRX_STAT, query, parser=parse_sectors, session=session))
    return sectors


class _ThemeLinks(HTMLParser):
    """Read list anchors and issuer cells only in their respective Naver tables."""

    containers = ("aside", "nav", "div", "section", "table")

    def __init__(self, allow_map_labels=False):
        super().__init__()
        self.normalize_label = map_theme_label if allow_map_labels else investment_label
        self.themes, self.symbols = {}, set()
        self.tables = []
        self.sidebar = []
        self.in_row = self.name_cell = False
        self.anchor = None
        self.text = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        classes = (fields.get("class") or "").split()
        if tag in self.containers:
            sidebar_table = tag == "table" and any(
                re.search("aside|sidebar", value, re.I) for value in [*classes, fields.get("id") or ""])
            self.sidebar.append(sidebar_table or tag in ("aside", "nav") or fields.get("role") == "complementary"
                                or bool({"aside", "sidebar"}.intersection([*classes, fields.get("id")]))
                                or bool(self.sidebar and self.sidebar[-1]))
        if self.sidebar and self.sidebar[-1]:
            return
        if tag == "table":
            self.tables.append(classes)
            self.in_row = self.name_cell = False
            self.anchor = None
        if not self.tables or not ("type_1" in self.tables[-1] or "type_5" in self.tables[-1]):
            return
        if tag == "tr":
            self.in_row, self.name_cell = True, False
        if tag == "td":
            self.name_cell = self.in_row and "name" in classes
        if tag != "a":
            return
        self.anchor = None
        self.text = []
        url = urlsplit(fields.get("href") or "")
        if url.scheme not in ("", "https", "http") or (url.netloc and url.netloc != "finance.naver.com"):
            return
        params = parse_qs(url.query, max_num_fields=12)
        if ("type_1" in self.tables[-1] and url.path == "/sise/sise_group_detail.naver"
                and params.get("type") == ["theme"]):
            code = params.get("no", [""])[0]
            if re.fullmatch("[0-9]{1,6}", code):
                self.anchor = ("theme", code)
        if "type_5" in self.tables[-1] and self.name_cell and url.path == "/item/main.naver":
            symbol = params.get("code", [""])[0]
            if is_korean_security_symbol(symbol):
                self.anchor = ("issuer", symbol)

    def handle_endtag(self, tag):
        if tag in self.containers and self.sidebar:
            hidden = self.sidebar.pop()
            if hidden or tag != "table":
                return
        if self.sidebar and self.sidebar[-1]:
            return
        if tag == "a" and self.anchor:
            kind, code = self.anchor
            label = "".join(self.text)
            if kind == "theme" and (theme := self.normalize_label(label)):
                self.themes.setdefault(code, theme)
            elif kind == "issuer" and label.strip():
                self.symbols.add(code)
        if tag == "table" and self.tables:
            self.tables.pop()
        if tag in ("table", "tr"):
            self.in_row = False
        if tag in ("table", "tr", "td"):
            self.name_cell = False
        if tag in ("table", "tr", "td", "a"):
            self.anchor = None

    def handle_data(self, data):
        if self.anchor and not (self.sidebar and self.sidebar[-1]):
            self.text.append(data)


_THEME_PAGE_LIMIT = 2_000_000


def _theme_page(url, *, query, timeout_seconds, deadline):
    # Bound the response while reading it. This optional HTML source needs
    # neither the news credentials nor redirects to other pages.
    request = Request(url + "?" + urlencode(query),
                      headers={"Accept": "text/html", "User-Agent": "stock-assistant/0.1"})
    with build_opener(NoRedirect()).open(request, timeout=timeout_seconds) as response:
        raw = bytearray()
        read_chunk = getattr(response, "read1", None) or response.read
        # read1 returns after one underlying read, even for a chunked body.
        # Shrink the socket timeout to the remaining batch budget when available.
        while len(raw) <= _THEME_PAGE_LIMIT:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("theme batch deadline")
            sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
            if sock is not None:
                sock.settimeout(min(timeout_seconds, remaining))
            chunk = read_chunk(min(16_384, _THEME_PAGE_LIMIT + 1 - len(raw)))
            if not isinstance(chunk, bytes):
                raise ValueError("invalid theme response")
            if not chunk:
                break
            raw.extend(chunk)
        return BinaryResponse(response.status, bytes(raw))


def collect_themes(*, fetch=None, snapshot=False, existing_groups=None, now=None,
                   max_pages=3, max_details=12, timeout_budget=10.0, ttl_hours=24):
    """Sample verified labels or refresh a bounded map snapshot. Never follow page URLs."""
    deadline = monotonic() + (timeout_budget if snapshot else 6)

    def page(path, query):
        try:
            url = "https://finance.naver.com/sise/" + path
            timeout = min(2, deadline - monotonic())
            if timeout <= 0:
                return None
            response = (fetch(url, query=query, timeout_seconds=timeout) if fetch else
                        _theme_page(url, query=query, timeout_seconds=timeout, deadline=deadline))
            if monotonic() >= deadline:
                return None
            raw = getattr(response, "payload", None)
            if getattr(response, "status", None) != 200 or not isinstance(raw, bytes) or len(raw) > _THEME_PAGE_LIMIT:
                return None
            parser = _ThemeLinks(allow_map_labels=snapshot)
            try:
                html = raw.decode("utf-8")
            except UnicodeDecodeError:
                html = raw.decode("cp949", errors="replace")
            try:
                parser.feed(html)
                parser.close()
            except AssertionError:  # HTMLParser may raise on an unknown marked declaration.
                return None
            return parser if monotonic() < deadline else None
        except (HTTPException, OSError, ProviderError, ValueError, OverflowError, RecursionError):
            return None

    if snapshot:
        now = instant(now) if now is not None else datetime.now(timezone.utc)
        groups = {row["source_id"]: row for row in existing_groups or ()}
        labels = {}
        for number in range(1, max_pages + 1):
            listing = page("theme.naver", {"page": str(number)})
            if not listing or not listing.themes:
                break
            for code, label in listing.themes.items():
                labels.setdefault(code, label)

        expired = now - timedelta(hours=ttl_hours)
        pending = [code for code in labels if code not in groups]
        pending.extend(code for code in labels if code in groups and instant(groups[code]["observed_at"]) < expired)
        changed = False
        for code in pending[:max(0, max_details)]:
            if monotonic() >= deadline:
                break
            detail = page("sise_group_detail.naver", {"type": "theme", "no": code})
            if not detail or not detail.symbols:
                continue
            symbols = sorted(detail.symbols)[:500]
            # Persist a successful observation even when membership is unchanged.
            changed = True
            groups[code] = {"source_id": code, "label": labels[code], "symbols": symbols,
                            "observed_at": now.isoformat()}
        return {"schema_version": 1, "source": "NAVER_THEME", "observed_at": now.isoformat(),
                "groups": list(groups.values()), "changed": changed}

    listing = page("theme.naver", {"page": "1"})
    result = {}
    if listing:
        for code, label in list(listing.themes.items())[:6]:
            if monotonic() >= deadline:
                break
            group = page("sise_group_detail.naver", {"type": "theme", "no": code})
            if group:
                for symbol in sorted(group.symbols)[:500]:
                    tags = result.setdefault(symbol, [])
                    if label not in tags:
                        tags.append(label)
    return result


def _payload(raw):
    try:
        return _dict(json.loads(raw))
    except (TypeError, ValueError, RecursionError):
        return {}


class SessionPrices:
    """Latest valid price per symbol at the requested KST instant, never at the later timer time."""

    def __init__(self, phase, cutoff, closes):
        self.key, hour, minute = SNAPSHOTS[phase]
        self.target = cutoff.astimezone(KST).replace(hour=hour, minute=minute, second=0, microsecond=0)
        self.start = self.target - timedelta(minutes=5)
        self.cutoff = cutoff
        self.base = {}
        self.base_day = None
        self.points = {}
        self.outside_window = 0
        self.candle_fills = 0
        today = self.target.date().isoformat()
        for day, bars in closes.items():
            if (day == today if phase == "CLOSE" else day < today):
                if (self.target.date() - date.fromisoformat(day)).days <= 7:
                    self.base = {symbol: price for symbol, (price, _) in bars.items()}
                    self.base_day = day
                break

    def set_base(self, day, closes_map):
        if self.key == "after_hours" and not self.base and day == self.target.date().isoformat() and closes_map:
            self.base_day = day
            self.base = dict(closes_map)

    def _add(self, symbol, price, source, observed):
        if not is_korean_security_symbol(symbol) or symbol not in self.base:
            return
        try:
            stamp, received = instant(source), instant(observed)
            if not (self.start <= stamp <= self.target <= self.cutoff and stamp <= received <= self.cutoff):
                self.outside_window += 1
                return
            value = Decimal(str(price))
            if not value.is_finite() or value <= 0 or abs(value.adjusted()) > 20:
                return
            pct = (value / self.base[symbol] - 1) * 100
            if not -100 < pct <= 10000:
                return
        except (TypeError, ValueError, ArithmeticError):
            return
        if symbol not in self.points or (stamp, received) > self.points[symbol][:2]:
            self.points[symbol] = (stamp, received, pct)

    def _log(self, stage, reason, **fields):
        _diagnose("session_prices", snapshot=self.key, stage=stage, reason=reason,
                  outside_window=self.outside_window, candle_fills=self.candle_fills,
                  observed_count=len(self.points), **fields)

    def read_stock(self, db):
        if not self.base or self.cutoff < self.target:
            self._log("read_stock", "no_base" if not self.base else "outside_window")
            return
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, field in (("market_quotes", "source_timestamp"), ("intraday_candles", "timestamp")):
            if table not in tables:
                continue
            rows = db.execute(f"""
                SELECT symbol, {field}, observed_at, payload_json FROM {table}
                WHERE julianday({field}) BETWEEN julianday(?) AND julianday(?)
                  AND julianday(observed_at)<=julianday(?)
            """, (self.start.isoformat(), self.target.isoformat(), self.cutoff.isoformat()))
            for symbol, stamp, observed, raw in rows:
                row = _payload(raw)
                if row.get("symbol") != symbol or row.get("source") != TOSS_SOURCE or row.get("synthetic"):
                    continue
                try:
                    if instant(row[field]) != instant(stamp) or instant(row["observed_at"]) != instant(observed):
                        continue
                    if table == "market_quotes":
                        price = _market_quote_from_dict(row).last_price
                    else:
                        candle = _intraday_candle_from_dict(row)
                        if not candle.volume:
                            continue
                        price = candle.close
                except (ValueError, TypeError, KeyError, ArithmeticError):
                    continue
                self._add(symbol, price, stamp, observed)

        self._log("read_stock", "observed" if self.points else "no_valid_rows")

    def read_daytrade(self, db):
        before = len(self.points)
        if not self.base or self.cutoff < self.target:
            self._log("read_daytrade", "no_base" if not self.base else "outside_window")
            return
        rows = db.execute("""
            SELECT e.at, o.payload FROM observations o JOIN events e ON e.id=o.event_id
            WHERE e.kind='MARKET' AND julianday(e.at) BETWEEN julianday(?) AND julianday(?)
        """, (self.start.isoformat(), self.cutoff.isoformat()))
        for at, raw in rows:
            row = _payload(raw)
            if (row.get("market") != "INTEGRATED_KR" or row.get("issues") != []
                    or row.get("session_id") != self.target.date().isoformat()
                    or row.get("source") not in ("TOSS_OPENAPI", "TOSS_WEBSOCKET", "TOSS_REST_CANDLES",
                                                 "TOSS_WS_COMPLETED_1M")):
                continue
            observed = _stamp(row.get("received_at_utc"), self.cutoff)
            if not observed or observed != _stamp(at, self.cutoff):
                continue
            payload = _payload(row.get("payload_json"))
            if row.get("kind") in ("price", "trade"):
                self._add(row.get("symbol"), payload.get("price"), row.get("source_timestamp"), observed)
            elif row.get("kind") == "candles":
                for candle in _rows(payload.get("candles")):
                    if (_number(candle.get("volume")) or 0) > 0:
                        self._add(row.get("symbol"), candle.get("close"), candle.get("timestamp"), observed)

        self._log("read_daytrade", "observed" if len(self.points) > before else "no_new_symbols")

    def collect(self, fetch, priority, *, clock=lambda: datetime.now(timezone.utc), pause=sleep, max_symbols: int = 4000):
        """Bounded Toss reads only. Request completed 1m candles for later quotes in the priority list."""
        self.candle_fills = 0
        reason = "failed"
        try:
            reason = self._collect(fetch, priority, clock, pause, max_symbols)
        finally:
            self._log("collect", reason or "complete")

    def _accept_prices(self, batch, rows):
        if not isinstance(rows, list) or not rows:
            raise UpstreamSchemaError("Toss prices result must be a non-empty array")
        symbols = [_dict(row).get("symbol") for row in rows]
        if (not all(isinstance(s, str) for s in symbols) or len(set(symbols)) != len(rows)
                or not set(symbols).issubset(batch)):
            self._log("prices", "symbol_set_mismatch", requested=len(batch), returned=len(rows))
            return
        untraded = invalid = 0
        before = len(self.points)
        for row in rows:
            if "timestamp" in row and row["timestamp"] in (None, ""):
                untraded += 1
                continue
            try:
                quote, = normalize_toss_prices({"result": [row]}, observed_at=self.cutoff)
            except (UpstreamSchemaError, ValueError, ArithmeticError, RecursionError):
                invalid += 1
                continue
            self._add(quote.symbol, quote.last_price, quote.source_timestamp, quote.observed_at)
        self._log("prices", "batch_summary", requested=len(batch), untraded=untraded,
                  invalid=invalid, accepted=len(self.points) - before, missing_from_response=len(batch) - len(rows))

    def _collect(self, fetch, priority, clock, pause, max_symbols):
        if fetch is None:
            return "missing_token"
        if not self.base:
            return "no_base"
        if not self.target <= self.cutoff <= self.target + timedelta(minutes=20):
            return "outside_window"
        deadline = monotonic() + 35
        symbols = list(dict.fromkeys(s for s in [*priority, *self.base] if s in self.base and s not in self.points))
        symbols = symbols[:max(0, min(max_symbols, 4000))]
        for start in range(0, len(symbols), 200):
            if monotonic() > deadline:
                return "deadline"
            batch = symbols[start:start+200]
            try:
                response = fetch(TOSS_BASE_URL + "/api/v1/prices", query={"symbols": ",".join(batch)},
                                 timeout_seconds=TIMEOUT)
                if getattr(response, "status", None) != 200:
                    return "http_error"
                self.cutoff = instant(clock())
                self._accept_prices(batch, _dict(getattr(response, "payload", None)).get("result"))
            except (AuthenticationError, RateLimitError, NetworkError, HTTPException, OSError) as exc:
                return type(exc).__name__
            except (ProviderError, ValueError, ArithmeticError, RecursionError) as exc:
                self._log("normalize", type(exc).__name__)
            pause(0.45)
        missing = [s for s in symbols if s not in self.points]
        for symbol in missing[:12]:
            if monotonic() > deadline:
                return "deadline"
            try:
                response = fetch(TOSS_BASE_URL + "/api/v1/candles",
                                 query={"symbol": symbol, "interval": "1m", "count": "30", "adjusted": "false"},
                                 timeout_seconds=TIMEOUT)
                if getattr(response, "status", None) != 200:
                    return "http_error"
                self.cutoff = instant(clock())
                candles = normalize_toss_candles(_dict(getattr(response, "payload", None)), symbol=symbol,
                                                 observed_at=self.cutoff)
                for candle in candles:
                    if candle.volume > 0:
                        self._add(symbol, candle.close, candle.timestamp, candle.observed_at)
                if symbol in self.points:
                    self.candle_fills += 1
            except (AuthenticationError, RateLimitError, NetworkError, HTTPException, OSError) as exc:
                return type(exc).__name__
            except (ProviderError, ValueError, ArithmeticError, RecursionError) as exc:
                self._log("normalize", type(exc).__name__)
            pause(0.5)

    def changes(self):
        return {symbol: self.points[symbol][2] for symbol in sorted(self.points)}

    def section(self, stocks, news):
        if not self.points:
            return {"present": False}
        changes = self.changes()
        up = [s for s, rate in changes.items() if rate > 0]
        down = sum(rate < 0 for rate in changes.values())
        leaders = []
        for symbol in sorted(up, key=changes.get, reverse=True)[:3]:
            row = stocks[symbol]
            leader = {"symbol": symbol, "name": row["name"], "change_pct": round(float(changes[symbol]), 2)}
            if self.key == "after_hours":
                leader["reason"] = next((r["title"] for r in news if symbol in (r.get("symbols") or [r["symbol"]])
                                         and _stamp(r.get("published_at"), self.target, 1)),
                                         "이유가 될 뉴스가 안 보여요")
            else:
                leader["theme"] = row.get("theme") or row.get("description", "업종 미분류")
            leaders.append(leader)
        return {"present": True, "as_of": self.target.isoformat(), "base_session": self.base_day,
                "first_quote_at": min(p[0] for p in self.points.values()).isoformat(),
                "last_quote_at": max(p[0] for p in self.points.values()).isoformat(),
                "up_count": len(up), "down_count": down, "count": len(changes), "universe_count": len(self.base),
                "summary": f"관측 {len(changes):,}종목 중 상승 {len(up):,} · 하락 {down:,}", "leaders": leaders}
