"""Issuer classifications, V1 summaries and observed investment-theme peers."""
from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal
from functools import lru_cache
import re
import unicodedata

from .briefing_theme_catalog import ALIASES, CATALOG
from .identifiers import is_korean_security_symbol


# Keep the V1 buckets separate from actual investment themes. A KSIC or KRX
# classification alone must never create a relationship between two issuers.
_PRIMARY_TERMS = {
    "반도체·HBM": ("반도체", "HBM", "DRAM", "D램", "낸드플래시", "파운드리", "웨이퍼"),
    "로봇·휴머노이드": ("로봇", "로보틱스", "휴머노이드", "협동로봇"),
    "원전": ("원자력", "원전", "소형모듈원자로", "SMR"),
    "방산": ("방산", "방위산업", "유도무기", "항공우주", "군용기", "무기및총포탄"),
    "조선": ("조선업", "조선기자재", "선박", "해양플랜트", "조선"),
    "2차전지·리튬": ("이차전지", "2차전지", "배터리", "축전지", "리튬", "양극재", "음극재", "전해액"),
    "바이오·제약": ("바이오", "제약", "생명공학", "의약품", "신약", "의료기기", "의약", "의료AI", "CDMO"),
    "보안·AI소프트웨어": ("보안", "사이버", "인공지능", "AI소프트웨어", "소프트웨어", "클라우드", "정보보호", "접근제어"),
    "전력기기": ("변압기", "배전반", "전력기기", "전력케이블", "송전", "전선", "전력설비"),
    "건설": ("건설", "토목", "건축", "시멘트"),
    "금융·창투사": ("금융", "은행", "보험", "증권", "창투", "창업투자", "벤처캐피탈", "벤처투자"),
    "희토류·소재": ("희토류", "희소금속", "영구자석", "비철금속", "신소재", "첨단소재"),
    "자동차": ("자동차", "차량부품", "자율주행"),
    "인터넷·게임": ("인터넷", "게임", "온라인플랫폼"),
    "엔터·미디어": ("엔터테인먼트", "영상제작", "영화", "방송", "음반"),
    "화장품": ("화장품", "뷰티"),
    "철강": ("철강", "제철", "강관"),
    "정유·화학": ("정유", "석유화학", "화학"),
    "운송·물류": ("해운", "항공운송", "물류", "운수창고"),
    "통신": ("통신업", "이동통신", "통신장비"),
    "우주·항공": ("위성통신", "인공위성"),
    "건강기능식품": ("건강기능식품",),
    "디스플레이 소재": ("디스플레이소재", "OLED소재"),
}
_BY_ISSUER = {name.casefold(): (primary, role, tags)
              for primary, rows in CATALOG.items() for name, role, tags in rows}
for alias, canonical in ALIASES.items():
    _BY_ISSUER[alias.casefold()] = _BY_ISSUER[canonical.casefold()]
BY_NAME = {name: row[0] for name, row in _BY_ISSUER.items()}
THEMES = tuple((label, terms, tuple(row[0] for row in CATALOG[label])) for label, terms in _PRIMARY_TERMS.items())
INDUSTRY_PREFIXES = {
    "261": "반도체·HBM", "311": "조선", "282": "2차전지·리튬", "21": "바이오·제약",
    "20423": "화장품", "29271": "반도체·HBM", "29280": "로봇·휴머노이드",
    "241": "철강", "242": "비철금속", "262": "전자부품", "264": "통신",
    "271": "바이오·제약", "281": "전력기기", "283": "전력기기",
    "5821": "인터넷·게임", "582": "보안·AI소프트웨어", "631": "인터넷·게임",
    "10": "식품", "11": "음료", "13": "섬유", "14": "의류", "17": "종이·펄프",
    "19": "정유·화학", "20": "정유·화학", "22": "고무·플라스틱", "23": "비금속광물",
    "25": "금속가공", "26": "전자기기", "27": "정밀기기", "28": "전기장비",
    "29": "기계", "30": "자동차", "35": "전기·가스", "38": "폐기물·재활용",
    "46": "도매", "47": "소매", "49": "운송·물류", "50": "운송·물류",
    "51": "운송·물류", "52": "운송·물류", "59": "엔터·미디어", "60": "엔터·미디어",
    "61": "통신", "62": "보안·AI소프트웨어", "63": "정보서비스", "68": "부동산",
    "70": "연구개발", "90": "엔터·미디어",
    "41": "건설", "42": "건설", "64": "금융·창투사",
    "65": "금융·창투사", "66": "금융·창투사",
}


def _text(value, limit=100):
    if not isinstance(value, str) or re.search(r"[\x00\x1b\ud800-\udfff]", value):
        return ""
    return " ".join(value.split())[:limit]


def _first(rows, fields):
    for row in rows:
        for field in fields:
            value = _text(row.get(field))
            if value and value.upper() not in ("기타", "미분류", "알 수 없음", "UNKNOWN", "-", "N/A"):
                return value
    return ""


def _theme(text):
    compact = text.upper().replace(" ", "")
    return next((theme for theme, terms, _ in THEMES if any(term in compact for term in terms)), "")


# External labels are normalized to the same vocabulary as the issuer catalog.
_DETAIL = {tag for _, _, tags in _BY_ISSUER.values() for tag in tags}
_THEME_ALIASES = {
    "ITO": "IT 운영", "CDMO(의약품위탁개발생산)": "CDMO", "IP(지식재산권)": "IP",
    "보안주(정보)": "정보보안", "정보보호": "정보보안", "사이버보안": "정보보안",
    "의료AI(의료인공지능)": "의료AI", "바이오인식(생체인식)": "모바일 보안·인증",
    "2차전지(소재/부품)": "2차전지", "2차전지(장비)": "2차전지", "이차전지": "2차전지",
    "양극재": "양극재 소재", "원자력발전": "원전", "원전관련주": "원전",
    "원자력발전소해체": "원전", "소형모듈원자로(SMR)": "SMR", "전력설비": "전력기기",
    "로봇(산업용/협동로봇등)": "로봇", "휴머노이드로봇": "휴머노이드",
    "온디바이스AI": "온디바이스AI", "HBM(고대역폭메모리)": "HBM",
    "반도체장비": "반도체 소부장", "반도체재료/부품": "반도체 소부장",
    "방위산업/전쟁및테러": "방산", "우주항공산업": "우주·항공",
    "화장품·뷰티": "화장품", "모바일게임(스마트폰)": "모바일 게임",
    "인터넷대표주": "인터넷 플랫폼", "종합물류": "물류", "항공/저가항공사(LCC)": "항공운송",
    "자율주행차": "자율주행", "희귀금속(희토류등)": "희토류", "엔터테인먼트": "K팝",
}
_NORMALIZED = {label.replace(" ", "").casefold(): label for label in _DETAIL}
_NORMALIZED.update({k.casefold(): v for k, v in _THEME_ALIASES.items()})
# Combined labels remain readable for old callers. Newly classified stocks always
# carry explicit tags, so e.g. an airline and a courier do not expand together.
EXPANDABLE_THEMES = _DETAIL | {"2차전지·리튬", "로봇·휴머노이드", "인터넷·게임", "운송·물류"}
_BUSINESS_TERMS = {
    "정보보안": ("정보보안", "정보보호", "접근제어", "문서보안", "네트워크보안", "모바일보안"),
    "의료AI": ("의료AI", "의료인공지능"), "CDMO": ("CDMO",), "바이오시밀러": ("바이오시밀러",),
    "2차전지": ("이차전지", "2차전지", "배터리", "양극재", "음극재", "전해액"),
    "리튬": ("리튬",), "양극재 소재": ("양극재",), "HBM": ("HBM", "고대역폭메모리"),
    "반도체 소부장": ("반도체장비", "반도체소재"), "파운드리": ("파운드리",),
    "로봇": ("로봇", "로보틱스"), "휴머노이드": ("휴머노이드",), "SMR": ("SMR", "소형모듈원자로"),
    "원전": ("원자력", "원전"), "조선": ("선박건조", "조선업"), "전력기기": ("전력기기", "변압기"),
    "변압기": ("변압기",), "화장품": ("화장품",), "게임": ("게임개발", "모바일게임"),
    "자동차부품": ("자동차부품",), "자율주행": ("자율주행",), "우주·항공": ("인공위성", "항공기부품"),
    "건강기능식품 원료": ("건강기능식품원료",), "디스플레이 소재": ("디스플레이소재",),
}


def investment_label(raw):
    return _NORMALIZED.get(_text(raw).replace(" ", "").casefold(), "")


_UNSAFE_MAP_LABEL = re.compile(r"""[\x00-\x1f\x7f\ud800-\udfff\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069<>&"'`]""")
_MAP_NOISE = re.compile(
    r"정치인|정치테마|인맥|대선|총선|탄핵|관리종목|투자경고|투자위험|정리매매|스팩|품절주|우선주|동전주|지주사|신규상장",
)
_SPAC = re.compile(r"(?<![A-Za-z0-9])SPAC(?![A-Za-z0-9])", re.I | re.ASCII)


def map_theme_label(raw):
    """Allow clean feed labels only for map aggregation, never issuer classification."""
    if verified := investment_label(raw):
        return verified
    if not isinstance(raw, str):
        return ""
    label = unicodedata.normalize("NFC", raw)
    if _UNSAFE_MAP_LABEL.search(label):
        return ""
    label = " ".join(label.split())
    compact = label.replace(" ", "")
    if compact.upper() in {"코스피", "코스닥", "KOSPI", "KOSDAQ"}:
        return ""
    if not 2 <= len(label) <= 40 or _MAP_NOISE.search(compact) or _SPAC.search(label):
        return ""
    return label


def investment_themes(stock):
    """Only explicit, detailed tags justify a peer. Never infer them from a sector."""
    if "themes" in stock:
        tags = stock["themes"]
        if not isinstance(tags, (list, tuple)):
            return ()
        return tuple(dict.fromkeys(t for t in tags if isinstance(t, str) and t in _DETAIL))
    label = stock.get("theme")
    if not stock.get("sector") and label in EXPANDABLE_THEMES:
        return (label,)
    return ()


def build_theme_dictionary(securities, profiles, sectors=None, *, symbols=(), external_themes=None):
    """Preserve the V1 primary label. Unknown symbols retain an empty mapping."""
    result = {}
    sectors = sectors or {}
    external_themes = external_themes or {}
    universe = set(securities) | set(profiles) | set(sectors) | set(symbols) | set(external_themes)
    for symbol in sorted(filter(is_korean_security_symbol, universe)):
        profile, security = profiles.get(symbol, {}), securities.get(symbol, {})
        rows = (profile, security)
        business = _first(rows, ("business_description", "business", "main_business", "business_area", "description"))
        sector = _first(({"sector": sectors.get(symbol)}, security, profile), ("sector", "krx_sector"))
        industry = _first(rows, ("industry_name", "industry", "induty_name")) or sector
        if not industry and (profile.get("kind") == "FINANCIAL" or security.get("company_kind") == "FINANCIAL"):
            industry = "금융업"
        label = _first(rows, ("theme",))
        code = _first(rows, ("industry_code", "induty_code"))
        name = _first((security, profile), ("name", "corp_name")).casefold()
        primary, role, catalog_tags = _BY_ISSUER.get(name, ("", "", ()))
        tags = list(catalog_tags)
        if not tags and business:
            compact = business.upper().replace(" ", "")
            tags.extend(tag for tag, terms in _BUSINESS_TERMS.items() if any(t in compact for t in terms))
        for source in ([label], profile.get("themes"), security.get("themes"), external_themes.get(symbol)):
            if isinstance(source, (list, tuple)):
                tags.extend(tag for value in source[:8] if (tag := investment_label(value)))
        tags = list(dict.fromkeys(tags))[:8]
        theme = _theme(label) or label or _theme(business) or primary or (tags[0] if tags else "")
        if not theme and code.isdigit():
            theme = next((INDUSTRY_PREFIXES[code[:n]] for n in range(min(len(code), 5), 1, -1)
                          if code[:n] in INDUSTRY_PREFIXES), "")
        theme = (theme or _theme(industry) or industry)[:40]
        description = role or business or industry
        row = {k: v for k, v in (("theme", theme), ("description", description), ("sector", sector[:40])) if v}
        if theme:
            row["themes"] = tags
        result[symbol] = row
    return result


def summarize_themes(stocks, changes, session, news=(), *,
                     map_memberships: Mapping[str, Sequence[str]] | None = None, turnover_basis=None):
    map_memberships = map_memberships or {}
    classified_symbols = set()
    mapped_by_symbol = {}
    primary, detailed, sectors = defaultdict(list), defaultdict(list), defaultdict(list)
    rates, rounded_rates = {}, {}
    for symbol, pct in changes.items():
        stock = stocks[symbol]
        rate = Decimal(str(pct))
        if not rate.is_finite():
            continue
        rates[symbol] = rate
        rounded_rates[symbol] = round(float(rate), 2)
        tags = investment_themes(stock)
        mapped = tuple(label for raw in map_memberships.get(symbol, ()) if (label := map_theme_label(raw)))
        sector = stock.get("sector")
        theme = stock.get("theme") or (tags[0] if tags else sector)
        if not theme and mapped:
            mapped_by_symbol[symbol] = mapped
        if theme:
            primary[theme].append(symbol)
            classified_symbols.add(symbol)
        for tag in dict.fromkeys((*tags, *mapped)):
            detailed[tag].append(symbol)
        if sector:
            sectors[sector].append(symbol)
    articles = defaultdict(set)
    theme_articles = defaultdict(set)
    for item in news:
        for symbol in item.get("symbols") or [item.get("symbol")]:
            articles[symbol].add(item["title"].casefold())
        if not item.get("symbols") and not item.get("symbol"):
            for tag in item.get("themes", []):
                theme_articles[tag].add(item["title"].casefold())

    def tile(theme, members, *, extended=False, leading=False):
        count = len(members)
        average = sum(rates[s] for s in members) / count
        direction = -1 if average < 0 else 1
        ranked = sorted(members, key=lambda s: (-direction * rates[s], s))
        leader = ranked[0]
        avg = round(float(average), 2)
        weight = round(count * (1 + min(abs(avg), 10) / 10), 4)
        row = {"theme": theme, "avg_change_pct": avg, "weight": weight, "count": count,
               "leader_symbol": leader, "leader_name": stocks[leader]["name"]}
        if extended:
            up = sum(rounded_rates[s] > 0 for s in members)
            titles = {title for s in members for title in articles.get(s, ())}
            if leading:
                titles.update(theme_articles.get(theme, ()))
            news_count = len(titles)
            top = [{"symbol": s, "name": stocks[s]["name"], "change_pct": rounded_rates[s]}
                   for s in ranked[:4]]
            row.update(up_count=up, up_ratio_pct=round(100 * up / count, 1), news_count=news_count,
                       leader_change_pct=top[0]["change_pct"], members=top)
            if leading:
                row["weight"] = round(abs(avg), 4)
        return row

    def leading_order(row):
        avg = row["avg_change_pct"]
        direction = -1 if avg < 0 else 1
        members = detailed[row["theme"]]
        breadth = sum(direction * rounded_rates[s] > 0 for s in members) / len(members)
        return -abs(avg), -breadth, row["theme"]

    def by_weight(tiles):
        return sorted(tiles, key=lambda row: (-row["weight"], row["theme"]))

    # A catalog label always wins over a feed-only alias of the same member set.
    seen = {frozenset(members) for name, members in detailed.items() if name in _DETAIL}
    candidates = []
    for name, members in sorted(detailed.items()):
        if len(members) < 2:
            continue
        if name not in _DETAIL:
            if len(members) < 3 or turnover_basis != "ACTUAL":
                continue
            if sum((stocks[s].get("turnover") or 0) >= 10**9 for s in members) < 2:
                continue
            key = frozenset(members)
            if key in seen:
                continue
            seen.add(key)
        row = tile(name, members, extended=True, leading=True)
        if row["avg_change_pct"]:
            candidates.append(row)
    leading = sorted(candidates, key=leading_order)[:16]
    accepted = {row["theme"] for row in leading}
    for symbol, labels in mapped_by_symbol.items():
        if fallback := next((label for label in labels if label in accepted), None):
            primary[fallback].append(symbol)
            classified_symbols.add(symbol)
    if not primary:
        return {"present": False}

    tiles = [tile(name, members) for name, members in primary.items()]
    ranked = sorted(tiles, key=lambda row: (-row["avg_change_pct"], row["theme"]))
    return {"present": True, "session": session, "total_count": len(changes),
            "classified_count": len(classified_symbols), "leading_method": "ABS_MEAN_V1",
            "strong_themes": [row for row in ranked if row["avg_change_pct"] > 0][:3],
            "weak_themes": [row for row in reversed(ranked) if row["avg_change_pct"] < 0][:2],
            "theme_map": by_weight(tiles)[:16],
            "leading_themes": leading,
            "sector_map": by_weight(tile(k, v, extended=True) for k, v in sectors.items())[:64]}


@lru_cache(maxsize=512)
def _theme_pattern(label):
    patterns = []
    for term in [label, *(alias for alias, target in _THEME_ALIASES.items() if target == label)]:
        compact = term.replace(" ", "")
        if not compact:
            continue
        pattern = r"\s*".join(map(re.escape, compact))
        if re.match("[A-Za-z0-9]", compact[0]):
            pattern = r"(?<![A-Za-z0-9])" + pattern
        if re.match("[A-Za-z0-9]", compact[-1]):
            pattern += r"(?![A-Za-z0-9])"
        patterns.append(pattern)
    return re.compile("|".join(patterns) or r"(?!)", re.I | re.ASCII)


def mentions_theme(title, label):
    return bool(_theme_pattern(label).search(title))


def related_themes(primary, title, map_only_themes):
    tags = set(investment_themes(primary))
    map_spans = {m.span() for label in map_only_themes for m in _theme_pattern(label).finditer(title)}
    matched = set()
    for tag in tags:
        for match in _theme_pattern(tag).finditer(title):
            start, end = match.span()
            if any(ms <= start and end <= me and (ms, me) != (start, end) for ms, me in map_spans):
                continue
            matched.add(tag)
            break
    if matched or map_spans:
        return matched
    # Do not reintroduce an embedded acronym (IP in IPTV) through the fallback.
    return {tag for tag in tags if tag.casefold() not in title.casefold()}


def expand_related(issues, stocks, pre_market=None, *, map_only_themes=()):
    """Only same-theme, same-direction peers from the representative's own session."""
    for issue in issues:
        existing = issue["stocks"]
        if not existing or len(existing) >= 5:
            continue
        first = existing[0]
        universe = pre_market if pre_market and first["symbol"] in pre_market else stocks
        primary = universe.get(first["symbol"], {})
        tags = related_themes(primary, issue.get("title", ""), map_only_themes)
        rate = primary.get("change_pct")
        if not tags or not rate or rate != first.get("change_pct"):
            continue
        seen = {row["symbol"] for row in existing}
        peers = [row for symbol, row in universe.items() if symbol not in seen
                 and (row.get("change_pct") or 0) * rate > 0 and tags.intersection(investment_themes(row))]
        peers.sort(key=lambda row: (-abs(row["change_pct"]), row["symbol"]))
        for peer in peers[:5-len(existing)]:
            existing.append({k: peer[k] for k in ("symbol", "name", "change_pct", "description", "theme", "themes", "sector")
                             if k in peer} | {"relationship": "동반 상승" if rate > 0 else "동반 하락"})
