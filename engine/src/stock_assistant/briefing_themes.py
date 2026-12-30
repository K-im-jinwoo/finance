"""One primary theme per issuer, with prices and attribution kept separate."""
from collections import defaultdict
from decimal import Decimal
import re

from .identifiers import is_korean_security_symbol


# Specific business terms precede broad industry labels. The names are exact
# aliases, not substring matches (e.g. a newspaper name must not imply shipbuilding).
THEMES = (
    ("반도체·HBM", ("반도체", "HBM", "DRAM", "D램", "낸드플래시", "파운드리", "웨이퍼"),
     ("삼성전자", "SK하이닉스", "한미반도체", "리노공업", "테크윙", "이오테크닉스", "원익IPS", "HPSP", "DB하이텍")),
    ("로봇·휴머노이드", ("로봇", "로보틱스", "휴머노이드", "협동로봇"),
     ("두산로보틱스", "레인보우로보틱스", "로보티즈", "유진로봇", "로보스타", "에스피지")),
    ("원전", ("원자력", "원전", "소형모듈원자로", "SMR"),
     ("두산에너빌리티", "한전기술", "한전KPS", "우리기술")),
    ("방산", ("방산", "방위산업", "유도무기", "항공우주", "군용기", "무기및총포탄"),
     ("한화에어로스페이스", "LIG넥스원", "한화시스템", "한국항공우주", "현대로템", "풍산")),
    ("조선", ("조선업", "조선기자재", "선박", "해양플랜트", "조선"),
     ("HD한국조선해양", "HD현대중공업", "한화오션", "삼성중공업", "HD현대미포", "한화엔진")),
    ("2차전지·리튬", ("이차전지", "2차전지", "배터리", "축전지", "리튬", "양극재", "음극재", "전해액"),
     ("LG에너지솔루션", "삼성SDI", "에코프로", "에코프로비엠", "포스코퓨처엠", "엘앤에프", "엔켐")),
    ("바이오·제약", ("바이오", "제약", "생명공학", "의약품", "신약", "의료기기", "의약"),
     ("삼성바이오로직스", "셀트리온", "알테오젠", "유한양행", "한미약품", "녹십자", "리가켐바이오")),
    ("보안·AI소프트웨어", ("보안", "사이버", "인공지능", "AI소프트웨어", "소프트웨어", "클라우드", "정보보호"),
     ("안랩", "라온시큐어", "이스트소프트", "더존비즈온", "한글과컴퓨터", "솔트룩스", "알체라")),
    ("전력기기", ("변압기", "배전반", "전력기기", "전력케이블", "송전", "전선", "전력설비"),
     ("HD현대일렉트릭", "효성중공업", "LS ELECTRIC", "대한전선", "제룡전기", "일진전기")),
    ("건설", ("건설", "토목", "건축", "시멘트"), ("현대건설", "대우건설", "GS건설", "DL이앤씨", "HDC현대산업개발")),
    ("금융·창투사", ("금융", "은행", "보험", "증권", "창투", "창업투자", "벤처캐피탈", "벤처투자"),
     ("KB금융", "하나금융지주", "신한지주", "우리금융지주", "삼성화재", "미래에셋증권", "아주IB투자")),
    ("희토류·소재", ("희토류", "희소금속", "영구자석", "비철금속", "신소재", "첨단소재"),
     ("유니온머티리얼", "동국알앤에스", "고려아연", "쎄노텍")),
    ("자동차", ("자동차", "차량부품", "자율주행"), ("현대차", "기아", "현대모비스", "HL만도", "현대위아")),
    ("인터넷·게임", ("인터넷", "게임", "온라인플랫폼"), ("NAVER", "카카오", "크래프톤", "엔씨소프트", "넷마블")),
    ("엔터·미디어", ("엔터테인먼트", "영상제작", "영화", "방송", "음반"), ("하이브", "에스엠", "JYP Ent.", "와이지엔터테인먼트")),
    ("화장품", ("화장품", "뷰티"), ("아모레퍼시픽", "코스맥스", "한국콜마", "에이피알")),
    ("철강", ("철강", "제철", "강관"), ("POSCO홀딩스", "현대제철", "동국제강")),
    ("정유·화학", ("정유", "석유화학", "화학"), ("S-Oil", "롯데케미칼", "금호석유화학")),
    ("운송·물류", ("해운", "항공운송", "물류", "운수창고"), ("HMM", "팬오션", "대한항공", "CJ대한통운")),
    ("통신", ("통신업", "이동통신", "통신장비"), ("SK텔레콤", "KT", "LG유플러스")),
)
BY_NAME = {name.casefold(): theme for theme, _, names in THEMES for name in names}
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


def build_theme_dictionary(securities, profiles, sectors=None, *, symbols=()):
    """Cover the whole input universe. Unclassified securities retain an empty mapping."""
    result = {}
    sectors = sectors or {}
    for symbol in sorted(set(securities) | set(profiles) | set(sectors) | set(symbols)):
        if not is_korean_security_symbol(symbol):
            continue
        profile, security = profiles.get(symbol, {}), securities.get(symbol, {})
        rows = (profile, security)
        business = _first(rows, ("business_description", "business", "main_business", "business_area", "description"))
        industry = _first((*rows, {"sector": sectors.get(symbol)}), ("industry_name", "industry", "sector", "induty_name"))
        if not industry and (profile.get("kind") == "FINANCIAL" or security.get("company_kind") == "FINANCIAL"):
            industry = "금융업"
        label = _first(rows, ("theme",))
        code = _first(rows, ("industry_code", "induty_code"))
        name = _text(security.get("name")).casefold()
        theme = _theme(label) or label or _theme(business) or BY_NAME.get(name)
        if not theme and code.isdigit():
            theme = next((INDUSTRY_PREFIXES[code[:n]] for n in range(min(len(code), 5), 1, -1)
                          if code[:n] in INDUSTRY_PREFIXES), "")
        theme = (theme or _theme(industry) or industry)[:40]
        description = business or industry or (f"{theme} 관련 업종" if theme else "")
        result[symbol] = {k: v for k, v in (("theme", theme), ("description", description)) if v}
    return result


def summarize_themes(stocks, changes, session):
    groups = defaultdict(list)
    for symbol, pct in changes.items():
        theme = stocks[symbol].get("theme")
        if theme and Decimal(str(pct)).is_finite():
            groups[theme].append(symbol)
    if not groups:
        return {"present": False}
    tiles = []
    for theme, members in groups.items():
        count = len(members)
        average = sum(changes[s] for s in members) / count
        direction = -1 if average < 0 else 1
        leader = min(members, key=lambda s: (-direction * changes[s], s))
        avg = round(float(average), 2)
        # Area reflects membership and a capped movement bonus, never a proxy for market cap.
        weight = round(count * (1 + min(abs(avg), 10) / 10), 4)
        tiles.append({"theme": theme, "avg_change_pct": avg, "weight": weight, "count": count,
                      "leader_symbol": leader, "leader_name": stocks[leader]["name"]})
    ranked = sorted(tiles, key=lambda row: (-row["avg_change_pct"], row["theme"]))
    return {"present": True, "session": session, "total_count": len(changes),
            "classified_count": sum(row["count"] for row in tiles),
            "strong_themes": [row for row in ranked if row["avg_change_pct"] > 0][:3],
            "weak_themes": [row for row in reversed(ranked) if row["avg_change_pct"] < 0][:2],
            "theme_map": sorted(tiles, key=lambda row: (-row["weight"], row["theme"]))[:16]}


EXPANDABLE_THEMES = {
    "반도체·HBM", "2차전지·리튬", "방산", "조선", "원전", "전력기기", "로봇·휴머노이드", "바이오·제약",
    "화장품·뷰티", "엔터·미디어", "게임", "자동차", "우주·항공", "보안·AI소프트웨어", "해운·항공",
}


def expand_related(issues, stocks, pre_market=None):
    """Only same-theme, same-direction peers from the representative's own session."""
    for issue in issues:
        existing = issue["stocks"]
        if not existing or len(existing) >= 5:
            continue
        first = existing[0]
        universe = pre_market if pre_market and first["symbol"] in pre_market else stocks
        primary = universe.get(first["symbol"], {})
        theme, rate = primary.get("theme"), primary.get("change_pct")
        if theme not in EXPANDABLE_THEMES or not rate or rate != first.get("change_pct"):
            continue
        seen = {row["symbol"] for row in existing}
        peers = [row for symbol, row in universe.items() if symbol not in seen and row.get("theme") == theme
                 and (row.get("change_pct") or 0) * rate > 0]
        peers.sort(key=lambda row: (-abs(row["change_pct"]), row["symbol"]))
        for peer in peers[:5-len(existing)]:
            existing.append({k: peer[k] for k in ("symbol", "name", "change_pct", "description", "theme") if k in peer}
                            | {"relationship": "동반 상승" if rate > 0 else "동반 하락"})
