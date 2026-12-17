import { compactDate, kst, reportDateLabel } from './formatters'

const labels: Record<string, string> = {
  SWING_FLOW_V1: '지속 수급 초입', SWING_LEADER_V1: '강세 주도주', SWING_DUAL_V1: '두 전략 공통',
  MA60_TREND_BREAK: '60일선 이탈 · 매도 대기', EXIT_MA60_BREAK: '60일선 이탈 · 매도 대기',
  MA20_TREND_BREAK: '20일선 이탈(반등) · 매도 대기', EXIT_MA20_BREAK: '20일선 이탈(반등) · 매도 대기',
  REBALANCE_WATCH_ROTATION: '20일 관찰 교체 매도', EXIT_REBALANCE_ROTATION: '20일 관찰 교체 매도',
  STALE_SIGNAL_NO_LONGER_BUY: '매수 추천 해제로 자동 취소', CANCELLED_BY_RISK_OR_EXCLUSION: '위험·제외 판정으로 취소',
  BUY_CANCELLED: '매수 취소', CANCELLED: '취소', DEFER: '보류', STRONG: '강세', WEAK: '약세장 주의',
  ACTIVE_RISK: '위험 반영 중', UNVERIFIED: '검증 전', FINANCIAL_DOUBLE_COUNT_PREVENTED: '재무 점수에 이미 반영',
  ANNUAL_AND_TTM_POSITIVE: '연간·최근 12개월 흑자', OCF_POSITIVE: '영업현금흐름 양수',
  TURNOVER_STABLE_OR_RISING: '매출채권·재고 회전율 안정', TURNOVER_WEAKENING: '회전율 하락',
  SYNTHETIC_PAPER_V1: '단타 모의전략 (FC1)', MISSING_VWAP_BREAKOUT: '평균가 돌파 미충족',
  MISSING_RISING_CLOSE: '종가 상승 미충족', MISSING_VOLUME_SPIKE: '거래량 급증 부족',
  MISSING_BID_DEPTH: '매수 잔량 부족', SUBSCRIPTION_WARMUP: '초기 시세 수신 중',
  MOMENTUM_WEAK_GRACE: '상승세 둔화 관찰', HIGH_PRICE: '가격 상한 초과', MARKET_CAP_UNAVAILABLE: '시총 미확인',
  LOW_MARKET_CAP: '시총 하한 미달', HIGH_MARKET_CAP: '시총 상한 초과', CHANGE_RATE_UNAVAILABLE: '등락률 미확인',
  LOW_CHANGE_RATE: '등락률 하한 미달', HIGH_CHANGE_RATE: '등락률 상한 초과',
  ENTRY_WINDOW_WARMUP: '진입 전 시세 수집 중', CANDIDATE_ENTRY_BLOCKED: '후보 매수 차단',
  CANDIDATE_SYMBOL_MISMATCH: '후보 종목 불일치', SESSION_DATE_MISMATCH: '거래일 불일치',
  SESSION_ID_MISMATCH: '거래 회차 불일치', FUTURE_OBSERVATION: '관측 시각 오류', FUTURE_SOURCE_TIMESTAMP: '시세 시각 오류',
  CAUTION: '차트 주의', CHART_CAUTION: '차트 주의로 매수 보류', BREAKDOWN: '지지선 이탈',
  ENTRY_READY: '진입 조건 충족', WAIT_BREAKOUT: '돌파 대기', WAIT_PULLBACK: '눌림목 대기',
  LIQUIDITY_LOW: '유동성 부족', OPERATING_LOSS: '영업 적자', OCF_NON_POSITIVE: '영업현금흐름 0 이하',
  OCF_UNAVAILABLE: '영업현금흐름 미확인', FCF_NON_NEGATIVE: '잉여현금흐름 0 이상',
  FCF_UNAVAILABLE_OPTIONAL: '잉여현금흐름 자료 없음', FCF_CAUSE_REVIEW_REQUIRED: '잉여현금흐름 원인 확인 필요',
  FCF_GROWTH_INVESTMENT_VERIFIED: '성장 투자 확인', FCF_NEGATIVE_CAUSE_UNVERIFIED: '잉여현금흐름 적자 원인 미확인',
  FCF_NEGATIVE_DUE_TO_GROWTH_INVESTMENT: '성장 투자로 잉여현금흐름 적자',
  FCF_NEGATIVE_GROWTH_INVESTMENT: '성장 투자에 따른 잉여현금흐름 적자',
  THREE_YEAR_VERIFIED_ANNUAL_PROFIT: '3년 연간 흑자 확인', THREE_YEAR_PROFIT_HISTORY_UNAVAILABLE: '3년 이익 이력 부족',
  TURNOVER_HISTORY_UNAVAILABLE: '회전율 이력 부족', PROFIT_PERIODS_UNAVAILABLE: '비교할 실적 기간 부족',
  ANNUAL_PROFIT_HISTORY_STALE: '연간 이익 이력 갱신 필요', ANNUAL_PROFIT_SOURCE_CONFLICT: '연간 이익 자료 불일치',
  TTM_STALE: '최근 12개월 실적 갱신 필요', MATERIAL_EVENT_REVIEW_REQUIRED: '중요 사건 원문 확인 필요',
  NEWS_HISTORY_COVERAGE_UNAVAILABLE: '과거 뉴스 조사 범위 미확인', NEWS_RECENT_COVERAGE_UNAVAILABLE: '최근 뉴스 조사 범위 미확인',
  NEWS_REFRESH_COOLDOWN: '다음 뉴스 수집 대기', DART_COLLECTION_NOT_CURRENT: '최신 전자공시 수집 필요',
  UNRESOLVED_NEGATIVE_EVENT: '해소되지 않은 악재', FINANCIAL_SCORE_BELOW_THRESHOLD: '재무 점수 미달',
  FINANCIAL_SNAPSHOT_UNAVAILABLE: '평가일 재무 자료 미확인', TOTAL_SCORE_BELOW_THRESHOLD: '총점 기준 미달',
  PRICE_HISTORY_UNAVAILABLE: '과거 가격 자료 부족', PRICE_REFRESH_UNVERIFIED: '시세 갱신 미확인',
  PRICE_SESSION_INCOMPLETE: '거래일 시세 불완전', PRICE_SETUP_UNAVAILABLE: '가격 조건 미확인', PRICE_UNAVAILABLE: '시세 미확인',
  MARKET_DATA_UNAVAILABLE: '시장 자료 미확인', MARKET_SESSION_CLOSE_UNVERIFIED: '마감 여부 미확인',
  VERIFIED_MARKET_SESSION_UNAVAILABLE: '확인된 거래일 없음', STOCK_METADATA_STALE: '종목 정보 갱신 필요',
  STOCK_METADATA_UNAVAILABLE: '종목 정보 미확인', COMPANY_KIND_UNAVAILABLE: '기업 유형 미확인',
  SEPARATE_ASSET_POLICY_REQUIRED: '별도 자산 평가 기준 필요', SPAC_EXCLUDED: '기업인수목적회사 제외',
  SECURITY_NOT_LISTED_AS_OF: '기준일 미상장', NOT_COMMON_STOCK: '보통주 외 종목', NOT_EVALUATED: '미평가',
  CONTRACT: '계약', EARNINGS: '실적', APPROVAL: '인허가', POLICY: '정책', THEME: '테마·업종',
  MANAGEMENT: '경영·감사', DILUTION: '지분 희석', BUSINESS_DAMAGE: '사업 훼손',
  PARTIAL: '일부 수집', COLLECTED: '수집 완료', REVIEWED: '검토 완료', VERIFIED: '검증 완료',
  POSITIVE: '긍정', NEUTRAL: '중립', NEGATIVE: '부정', RESOLVED: '해소', ACTIVE: '진행 중',
  PROVIDER_LIMIT: '자료 제공 한도 도달', OUTSIDE_RECENT_WINDOW: '최근 조사 기간 밖', SCOPE_MISMATCH: '조사 범위 불일치',
  RISK_HISTORY_COVERAGE_UNAVAILABLE: '저장된 위험 이력 범위 확인 불가',
  UNKNOWN: '확인 불가', OBSERVING: '장중 모니터링', LIVE_RECORDED: '실시간 시세 기록',
  OBSERVED: '실제 시세', OBSERVATION: '실제 시세', SYNTHETIC: '가상 검증',
  LIVE: '실시간 장중', REPLAY: '과거 재현', PAPER_ONLY: '모의투자 전용', READ_ONLY: '조회 전용',
  APPROVED_CONSERVATIVE_V1: '보수형 단타 전략', SWING_CANDIDATE: '스윙 후보',
  SWING_THEME_V1: '기존 스윙', UNIFIED_RESEARCH_V1: '통합 리서치 기준',
  SYNTHETIC_AUDIT_V1: '가상 검증 기준', DEFAULT: '장기 리서치', SWING: '테마·스윙',
  READY: '확정', COMPLETE: '완료', COMPLETED: '완료', RUNNING: '운영 중', PAUSED: '일시중지', FAILED: '실패',
  VALID: '유효', INVALID: '무효', EXPIRING: '만료 임박', EXPIRED: '만료',
  AVAILABLE: '사용 가능', UNAVAILABLE: '확인 불가', RESERVED: '발송 예약', SENT: '발송 완료',
  BLOCKED: '차단', HALTED: '일시 중지', ERROR: '오류', WAITING: '대기 중', COOLDOWN: '대기 시간 적용 중',
  ACTIVE_COOLDOWN: '대기 시간 적용 중', CHECKED: '검산 완료',
  THREE_YEAR_INCOMPLETE_ORACLE_INVENTORY: '3년 백테스트 자료 일부 부족',
  BLOCKED_NO_POINT_IN_TIME_DATASET: '3년 백테스트 검증 자료 미확보',
  RESTART_LOCKED: '재시작 잠금', STATE_STORE_UNAVAILABLE: '상태 기록 확인 불가',
  MARKET_HOLIDAY_OR_NON_STANDARD_SESSION: '휴장 또는 특별 거래일',
  STOPPED_BEFORE_OPEN: '개장 전 중지', AFTER_MARKET_NO_COLLECTION: '장 마감 후 수집 종료',
  ALREADY_CLOSED: '이미 마감', CLOSED_WITHOUT_COLLECTION: '수집 없이 마감',
  STOPPED: '중지됨', CLOSED: '마감', ALREADY_RUNNING: '이미 운영 중',
  AUTH: '인증 오류', NETWORK: '연결 오류', STATE: '상태 기록 오류', DATA: '데이터 오류',
  BUY_RECOMMENDATION: '매수 추천', WATCH: '관찰', VERIFY_PENDING: '검증 보류',
  EXCLUDED: '제외', NOT_APPLICABLE: '평가 대상 아님', BUY: '매수', SELL: '매도', HOLD: '대기',
  MOMENTUM: '모멘텀', MOMENTUM_CONTINUATION: '모멘텀 지속', BOTTOM_REBOUND: '바닥 반등',
  WAIT_FOR_SETUP: '진입 조건 대기', BREAKOUT: '돌파', PULLBACK: '눌림목',
  SCORED: '점수 반영', VERIFIED_ACTIVE: '검증 완료', NOT_SCORED: '점수 미반영',
  CONSOLIDATED: '연결재무제표', SEPARATE: '별도재무제표', CFS: '연결재무제표', OFS: '별도재무제표',
  SHORT_TERM: '단기', MEDIUM_TERM: '중기', LONG_TERM: '장기',
  'SYNTHETIC PROFIT': '검증용 익절 종목', 'SYNTHETIC TIME EXIT': '검증용 시간 청산 종목',
  SIMULATED_FILL: '모의 체결', OBSERVATION_ONLY: '시세 관측만 수행', FIXTURE_ASSUMPTION: '샘플 비용 가정',
  V1: '기본 기준', PAPER: '모의 거래', PAPER_FIXTURE: '모의 거래 샘플', MARK_UNCERTAIN: '평가 확인 불가',
  INTEGRATED_KR: '국내 통합 시세', NEXT_QUOTE: '다음 호가 기준', SIMULATED: '모의 체결',
  COST_POLICY_UNKNOWN: '비용 기준 확인 불가', REVIEW_REQUIRED: '검토 필요',
  PRICE_BREAKDOWN: '가격 기준 이탈', GENERAL_FINANCIAL: '일반 재무 조건', DISCLOSURE: '공시 검토',
  NEGATIVE_DISCLOSURE: '부정적 공시', NEWS_REVERSAL: '뉴스 근거 약화',
  PENDING: '대기', REJECTED: '제외', SKIPPED: '건너뜀', UNKNOWN_EVIDENCE: '근거 확인 불가',
  UNFLATTENED: '미청산 보유', PRIORITY_REVIEW: '우선 검토', BUY_HOLD: '신규 매수 보류',
  original_annual_income_equal: '원문 연간 영업이익',
  original_annual_ocf_equal: '원문 연간 영업현금흐름',
  original_interim_cumulative_equal: '원문 중간 누적 실적',
  previous_comparative_equal_separate_prior_year_report: '비교 전기 실적과 전년도 공시 대조',
  original_ttm_formula_equal: '원문 최근 12개월 계산식',
  stored_annual_income_equal: '저장된 연간 영업이익',
  stored_ttm_income_equal: '저장된 최근 12개월 영업이익',
  stored_operating_income_equal: '저장된 영업이익',
  stored_annual_ocf_equal: '저장된 연간 영업현금흐름',
  stored_periods_equal: '저장된 회계 기간',
  stored_receipt_links_equal: '저장된 공시 원문 링크',
}

export function labelForCode(value?: string | null, fallback = '확인 불가'): string {
  return value && Object.hasOwn(labels, value) ? labels[value] : fallback
}

export function evidenceLabel(value?: string | null): string | undefined {
  return ['LIVE_RECORDED', 'OBSERVED', 'OBSERVATION', 'SYNTHETIC'].includes(value ?? '')
    ? labelForCode(value) : undefined
}

export function evidenceText(value?: string | null, fallback = '확인 불가'): string {
  if (!value?.trim()) return fallback
  if (Object.hasOwn(labels, value)) return labels[value]
  return /^[A-Za-z][A-Za-z0-9_.:-]*$/.test(value) ? fallback : readableLog(value)
}

// Archived notes can contain raw identifiers mixed into otherwise readable prose.
export function readableLog(value: string, lookup = labelForCode) {
  return value
    .replace(/\b(?:UR|SW|E)-[A-Za-z0-9-]+\b/g, '저장된 기록')
    .replace(/\borders_enabled=false\s*·\s*PAPER_READY=(?:true|false)\s*·\s*/g, '')
    .replace(/\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/g, code => lookup(code))
    .replace(/\b(?:BUY|SELL|HOLD|PAPER|LIVE|REPLAY|OBSERVATION|OBSERVED|OBSERVING|SYNTHETIC|READY|UNKNOWN|VALID|INVALID|REJECTED|SKIPPED|CLOSED|V1)\b/g, code => lookup(code))
}

type ReportIdentity = {
  report_id: string; as_of?: string | null; signal_at?: string | null; signal_date?: string | null; price_session?: string | null
}
type ReportKind = 'research' | 'swing' | 'performance'

function reportTimestamp(report: ReportIdentity) {
  const idDate = /^R-(\d{4})(\d{2})(\d{2})T/.exec(report.report_id)
  return report.as_of ?? report.signal_at ?? report.signal_date ?? report.price_session ??
    (idDate ? idDate.slice(1, 4).join('-') : undefined)
}

function reportDate(report: ReportIdentity) {
  return compactDate(reportTimestamp(report))
}

export function reportName(report: ReportIdentity, kind: ReportKind, peers: readonly ReportIdentity[] = []) {
  const name = { research: '장기 리서치 보고서', swing: '테마·스윙 보고서', performance: '성과 평가 보고서' }[kind]
  const date = reportDate(report)
  if (!date) return name
  const sameDay = peers.some(other => other.report_id !== report.report_id && reportDate(other) === date)
  const timestamp = report.as_of ?? report.signal_at
  const time = sameDay && timestamp ? kst(timestamp).split(' ')[1] : undefined
  return date + ' ' + name + (time ? ' (' + time + ')' : '')
}

// Keep reportName for callers that still use compact archive names.
export function reportTitle(report: ReportIdentity, kind: ReportKind, peers: readonly ReportIdentity[] = []) {
  const name = { research: '장기 리서치', swing: '테마·스윙', performance: '성과 평가' }[kind]
  const date = reportDateLabel(reportTimestamp(report))
  if (!date) return name
  const duplicate = peers.some(other => other.report_id !== report.report_id && reportDate(other) === reportDate(report))
  const time = report.as_of ?? report.signal_at
  return date + ' ' + name + (duplicate && time ? ' (' + kst(time).split(' ')[1] + ')' : '')
}
