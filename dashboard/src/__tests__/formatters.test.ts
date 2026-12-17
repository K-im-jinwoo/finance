import { describe, expect, it, vi } from 'vitest'
import { compactMultiple, compactWonAxis, koreanUnit, kst, money, spreadText, summaryMoney, turnoverText } from '../utils/formatters'

import { evidenceLabel, labelForCode, reportName, reportTitle } from '../utils/labels'

describe('당일 단타 표시 계약', () => {
  it('반올림한 원화와 한국어 자릿수를 표시한다', () => {
    expect(money(-3500.5, true)).toBe('-3,501원')
    expect(money(-0.49, true)).toBe('0원')
    expect(money('3000.5', true)).toBe('+3,001원')
    expect(koreanUnit(10_003_585.5)).toBe('1,000만 3,586원')
    expect(koreanUnit(-100_000_000, true)).toBe('-1억 원')
    expect(koreanUnit(null)).toBe('확인 불가')
    expect(money(true)).toBe('확인 불가')
  })

  it('거래대금과 스프레드 표시를 보존한다', () => {
    expect(turnoverText(558_099_999_999)).toBe('5,580억 원')
    expect(turnoverText(12_999)).toBe('1만 원')
    expect(spreadText(7.7, true)).toBe('0.08% (7.7bps)')
    expect(spreadText(null, false)).toBe('호가 수신 대기')
    expect(spreadText(-1, false)).toBe('확인 불가')
  })
})

it('formats summary money and minute timestamps while keeping fill seconds available', () => {
  expect(summaryMoney(4_234_680_895)).toBe('42.3억 원')
  expect(money(4_234_680_895)).toBe('4,234,680,895원')
  expect(kst('2026-11-27T01:54:57Z')).toBe('26.11.27 10:54')
  expect(kst('2026-11-27T01:54:57Z', true)).toBe('26.11.27 10:54:57')
})

it('distinguishes reports from the same Korean calendar day without exposing their IDs', () => {
  const first = { report_id: 'UR-first', as_of: '2026-11-26T23:47:00Z' }
  const second = { report_id: 'UR-second', as_of: '2026-11-27T09:15:00+09:00' }
  expect(reportName(first, 'research')).toBe('261127 장기 리서치 보고서')
  expect(reportName(first, 'research', [first, second])).toBe('261127 장기 리서치 보고서 (08:47)')
  expect(reportName(second, 'research', [first, second])).toBe('261127 장기 리서치 보고서 (09:15)')
  expect(evidenceLabel('UNKNOWN')).toBeUndefined()
  expect(labelForCode('NEW_BACKEND_CODE')).toBe('확인 불가')
})

it('uses readable Korean dates in Seoul and disambiguates prior years and same-day reports', () => {
  vi.useFakeTimers()
  try {
    vi.setSystemTime(new Date('2026-12-17T03:00:00Z'))
    const morning = { report_id: 'UR-a', as_of: '2026-12-16T23:00:00Z' }
    const later = { report_id: 'UR-b', as_of: '2026-12-17T13:00:00Z' }
    expect(reportTitle(morning, 'research')).toBe('12월 17일 장기 리서치')
    expect(reportTitle(morning, 'research', [morning, later])).toBe('12월 17일 장기 리서치 (08:00)')
    expect(reportTitle({ report_id: 'SW-a', price_session: '2025-01-02' }, 'swing')).toBe('2025년 1월 2일 테마·스윙')
  } finally { vi.useRealTimers() }
})

it('rounds chart units and distinguishes new strategies, exits and evidence', () => {
  expect(compactMultiple('19.6552')).toBe('19.7배')
  expect(compactMultiple(2)).toBe('2.0배')
  expect(compactMultiple(null)).toBe('확인 불가')
  expect(compactWonAxis(10400453)).toBe('1,040만')
  expect(compactWonAxis(-20000)).toBe('-2만')
  expect(labelForCode('SWING_DUAL_V1')).toBe('두 전략 공통')
  expect(labelForCode('EXIT_MA20_BREAK')).toBe('20일선 이탈(반등) · 매도 대기')
  expect(labelForCode('EXIT_REBALANCE_ROTATION')).toBe(labelForCode('REBALANCE_WATCH_ROTATION'))
  expect(labelForCode('STALE_SIGNAL_NO_LONGER_BUY')).toBe('매수 추천 해제로 자동 취소')
  expect(labelForCode('MISSING_VOLUME_SPIKE')).toBe('거래량 급증 부족')
  expect(labelForCode('TURNOVER_STABLE_OR_RISING')).toContain('회전율')
  for (const code of ['original_annual_income_equal', 'stored_annual_income_equal', 'stored_ttm_income_equal']) {
    expect(labelForCode(code)).toContain('영업이익')
  }
})
