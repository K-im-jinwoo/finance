export type Presence = { present: boolean; reason?: string }

export type ReportSummary = {
  report_id: string
  as_of?: string | null
  observed_at?: string | null
  price_session?: string | null
  expected_price_session?: string | null
  policy_version?: string | null
  status?: string | null
  mode?: string | null
  candidate_count?: number
  decision_counts?: Record<string, number>
}
export type ReportList = Presence & { reports?: ReportSummary[]; latest?: ReportSummary | null }

const unavailableReasons: Record<string, string> = {
  LOCAL_SESSION_REQUIRED: '접속이 만료됐습니다. 대시보드를 다시 열어 주세요.',
  SESSION_AND_SAME_ORIGIN_REQUIRED: '접속을 확인할 수 없습니다. 대시보드를 다시 열어 주세요.',
  NETWORK: '자료를 받지 못했습니다. 연결을 확인하고 새로고침해 주세요.',
  INVALID_REPORT_ID: '보고서 링크가 올바르지 않습니다. 목록에서 다시 선택해 주세요.',
  DATABASE_MISSING: '연결할 로컬 데이터베이스 파일이 없습니다.',
  DATABASE_UNAVAILABLE: '저장된 자료를 읽지 못했습니다. 잠시 후 새로고침해 주세요.',
  REPORT_NOT_FOUND: '선택한 보고서가 없습니다. 목록에서 다른 보고서를 선택해 주세요.',
  DAYTRADE_SESSION_UNAVAILABLE: '이 날짜의 매매 기록이 없습니다. 다른 거래일을 선택해 주세요.',
  DAYTRADE_SESSION_NOT_RECORDED: '선택한 날짜의 매매 기록이 아직 없습니다. 잠시 후 새로고침해 주세요.',
  DAYTRADE_SESSION_DATE_MISMATCH: '선택한 날짜와 원장의 거래일이 일치하지 않습니다.',
  DAYTRADE_REPORT_UNAVAILABLE: '저장된 단타 원장을 읽을 수 없습니다.',
  DAYTRADE_SESSIONS_MISSING: '저장된 날짜별 단타 원장이 없습니다.',
  VERIFICATION_UNAVAILABLE: '저장된 검산 자료를 확인할 수 없습니다.',
}

export function unavailableReason(reason: string | undefined, fallback: string) {
  return reason ? unavailableReasons[reason] ?? fallback : fallback
}
