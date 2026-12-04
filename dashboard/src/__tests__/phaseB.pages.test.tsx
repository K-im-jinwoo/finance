import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { PollProvider } from '../api/client'
import Ops from '../pages/Ops'
import Swing from '../pages/Swing'

const swingId = 'SW-cccccccccccccccccccccccc'
const regularId = 'R-20261113T0900Z-AB12CD34'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

function useApi(responses: Record<string, unknown>) {
  const api = vi.fn(async (path: string) => Response.json(responses[path] ?? { present: false }))
  vi.stubGlobal('fetch', api)
  return api
}

const longtermId = 'UR-bbbbbbbbbbbbbbbbbbbbbbbb'
const newerLongtermId = 'UR-aaaaaaaaaaaaaaaaaaaaaaaa'

function performanceRecord(report_id: string, symbol: string, trading_days: number, fields: Record<string, unknown> = {}) {
  return { report_id, symbol, trading_days, status: 'PENDING_HORIZON', signal_at: '2026-11-27T07:00:00Z',
    decision: report_id.startsWith('SW-') ? 'SWING_CANDIDATE' : 'BUY_RECOMMENDATION', strategy: 'UNAVAILABLE', ...fields }
}

it('filters saved swing evidence and links the report and candidates to their trackers', async () => {
  window.history.replaceState(null, '', '/swing')
  const summaries = [{ report_id: swingId, price_session: '2026-11-13', candidate_count: 2 }]
  useApi({
    '/api/swing/reports': { present: true, reports: summaries, latest: summaries[0] },
    ['/api/swing/reports/' + swingId]: { present: true, report: {
      report_id: swingId, mode: 'SYNTHETIC', candidates: [
        { symbol: '900101', name: '합성 장비', return_5d: '0.0345', hermes_duration: 'POTENTIALLY_PERSISTENT', hermes_evidence_index: 0,
          news_evidence: [{ category: 'CONTRACT', title: '합성 기사', url: 'https://example.invalid/evidence' }] },
        { symbol: '900102', name: '합성 소재',
          news_evidence: [{ category: 'EARNINGS', title: '저장된 실적', url: 'javascript:alert(1)' }] },
      ],
    } },
  })
  render(<PollProvider defaultInterval={0}><Swing /></PollProvider>)
  expect(await screen.findByText('지속성 지속 가능')).toBeTruthy()
  expect(screen.getAllByText('5거래일 수익률')).toHaveLength(2)
  expect(screen.getByText('+3.45%')).toBeTruthy()
  expect(screen.getByText('지속성 확인 필요')).toBeTruthy()
  expect(screen.getByRole('link', { name: /합성 장비/ }).getAttribute('href')).toBe('/research?symbol=900101')
  expect(screen.getByRole('link', { name: '이 보고서 수익률 추적' }).getAttribute('href'))
    .toBe('/swing?view=performance&track=swing&performance_report=' + swingId)
  fireEvent.change(screen.getByRole('combobox', { name: '촉매 분류' }), { target: { value: 'CONTRACT' } })
  expect(screen.getByRole('link', { name: '합성 기사' }).getAttribute('href')).toBe('https://example.invalid/evidence')
  expect(screen.queryByRole('heading', { name: /합성 소재/ })).toBeNull()
  const tracker = screen.getByRole('link', { name: '사후 성과 트래커' })
  fireEvent.click(tracker)
  expect(tracker.getAttribute('aria-current')).toBe('page')
  expect(window.location.search).toContain('view=performance')
})

it('pivots swing horizons by report and symbol and shows filtered KPIs, status and prices', async () => {
  window.history.replaceState(null, '', '/swing?view=performance')
  const entry = { name: '합성 장비', entry_date: '2026-11-30', entry_price: '10000', latest_close: '10500',
    latest_close_date: '2026-12-03', current_net_return: '0.04685', elapsed_trading_days: 3 }
  useApi({ '/api/performance': { present: true, records: [
    performanceRecord(swingId, '900101', 3, { ...entry, status: 'COMPLETE', net_return: '0.0345',
      gross_return: '0.0376', exit_date: '2026-12-02', round_trip_cost_bps: '30' }),
    performanceRecord(swingId, '900101', 5, entry),
    performanceRecord(swingId, '900101', 10, entry),
    performanceRecord(swingId, '900102', 5, { name: '합성 소재', status: 'PENDING_ENTRY' }),
    performanceRecord(longtermId, '900101', 20),
    performanceRecord(regularId, '900101', 60),
  ] } })
  render(<PollProvider defaultInterval={0}><Swing /></PollProvider>)
  const table = await screen.findByRole('table', { name: '종목별 수익률 추적' })
  expect(within(table).getAllByRole('row')).toHaveLength(3)
  expect(within(table).queryByRole('columnheader', { name: '20거래일' })).toBeNull()
  expect(within(table).getByRole('columnheader', { name: '추천일 · 보고서' }).getAttribute('aria-sort')).toBe('descending')
  const row = within(table).getByRole('row', { name: /합성 장비/ })
  expect(within(row).getByRole('link', { name: /합성 장비/ }).getAttribute('href')).toBe('/swing?report=' + swingId)
  expect(within(row).getByRole('link', { name: /261127 테마·스윙 보고서/ })).toBeTruthy()
  expect(within(row).getByText('10,000원')).toBeTruthy()
  expect(within(row).getByText('10,500원')).toBeTruthy()
  expect(within(row).getByText('D+3거래일')).toBeTruthy()
  expect(within(row).getByText('+3.45%').closest('[title]')?.getAttribute('title')).toContain('수수료 0.30% · 청산일 2026-12-02')
  const summary = screen.getByRole('table', { name: '기간별 평균 수익률 · 승률' })
  expect(summary.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(within(summary).getByRole('row', { name: /스윙 후보 3거래일 1건 0건 \+3.45% 100%/ })).toBeTruthy()
  expect(within(summary).getByRole('row', { name: /스윙 후보 5거래일 0건 2건 집계 대기/ })).toBeTruthy()
  expect(screen.getByText('현재 추적 평균 수익률').parentElement?.textContent).toContain('+4.69%')
  expect(screen.queryByText('확인 불가')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '매수 대기 1' }))
  expect(screen.getByRole('button', { name: '매수 대기 1' }).getAttribute('aria-pressed')).toBe('true')
  expect(within(table).queryByRole('row', { name: /합성 장비/ })).toBeNull()
  expect(screen.getByText('현재 추적 평균 수익률').parentElement?.textContent).toContain('진행 중 없음')
  fireEvent.change(screen.getByRole('searchbox', { name: '종목명 또는 코드 검색' }), { target: { value: '없는 종목' } })
  expect(screen.getByText('조건에 맞는 종목이 없습니다.')).toBeTruthy()
  fireEvent.click(within(screen.getByRole('group', { name: '종목 검색 결과' })).getByRole('button', { name: '필터 초기화' }))
  expect(within(screen.getByRole('table', { name: '종목별 수익률 추적' })).getAllByRole('row')).toHaveLength(3)
})

it('opens long-term and legacy report deep links and orders the track report options by signal time', async () => {
  window.history.replaceState(null, '', '/swing?view=performance&track=swing&performance_report=' + longtermId)
  useApi({ '/api/performance': { present: true, records: [
    performanceRecord(longtermId, '900101', 20, { signal_at: '2026-11-26T14:00:00Z' }),
    performanceRecord(newerLongtermId, '900102', 20, { signal_at: '2026-11-26T23:10:00Z' }),
    performanceRecord(regularId, '900103', 60, { signal_at: null }),
  ] } })
  render(<PollProvider defaultInterval={0}><Swing /></PollProvider>)
  const table = await screen.findByRole('table', { name: '종목별 수익률 추적' })
  expect(screen.getByRole('button', { name: '장기 리서치 2' }).getAttribute('aria-pressed')).toBe('true')
  expect(within(table).getByRole('link', { name: '261126 장기 리서치 보고서' }).getAttribute('href')).toBe('/research?report=' + longtermId)
  const options = within(screen.getByRole('combobox', { name: '보고서' })).getAllByRole('option') as HTMLOptionElement[]
  expect(options.map(option => option.value)).toEqual(['', newerLongtermId, longtermId])
  fireEvent.click(screen.getByRole('button', { name: '이전 아카이브 1' }))
  expect(within(table).getByRole('link', { name: '261113 성과 평가 보고서' }).getAttribute('href')).toBe('/research?report=' + regularId)
  expect(window.location.search).toContain('track=legacy')
  expect(window.location.search).not.toContain('performance_report')
  fireEvent.click(screen.getByRole('button', { name: '전체 3' }))
  expect(within(table).getAllByRole('row')).toHaveLength(4)
})

it('paginates 20 pivot rows and sorts by current and primary-horizon return', async () => {
  window.history.replaceState(null, '', '/swing?view=performance')
  const records = Array.from({ length: 23 }, (_, index) => performanceRecord(swingId, String(900100 + index), 5,
    { status: 'COMPLETE', net_return: String(index / 1000), current_net_return: String((22 - index) / 1000) }))
  useApi({ '/api/performance': { present: true, records } })
  render(<PollProvider defaultInterval={0}><Swing /></PollProvider>)
  const table = await screen.findByRole('table', { name: '종목별 수익률 추적' })
  expect(within(table).getAllByRole('row')).toHaveLength(21)
  expect(screen.getByText('1 / 2 페이지 (총 23건)')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '다음' }))
  expect(within(table).getAllByRole('row')).toHaveLength(4)
  expect(screen.getByText('2 / 2 페이지 (총 23건)')).toBeTruthy()
  fireEvent.click(within(table).getByRole('button', { name: /최근 종가/ }))
  expect(within(table).getAllByRole('rowheader')[0].textContent).toBe('900100')
  fireEvent.click(within(table).getByRole('button', { name: '5거래일' }))
  expect(within(table).getAllByRole('rowheader')[0].textContent).toBe('900122')
  fireEvent.change(screen.getByRole('searchbox', { name: '종목명 또는 코드 검색' }), { target: { value: '900121' } })
  expect(screen.getByText('1 / 1 페이지 (총 1건)')).toBeTruthy()
  expect(within(table).getAllByRole('rowheader')).toHaveLength(1)
})

it('honors old horizon links with stored fees and suppresses returns based on a pre-entry close', async () => {
  window.history.replaceState(null, '', '/swing?view=performance&horizon=7')
  useApi({ '/api/performance': { present: true, records: [
    performanceRecord(longtermId, '900101', 7, { status: 'COMPLETE', net_return: '0.05', round_trip_cost_bps: '45' }),
    performanceRecord(longtermId, '900102', 7, { current_net_return: '0.60', latest_close: '1600',
      entry_price: '1000', entry_date: '2026-11-30', latest_close_date: '2026-11-27' }),
    performanceRecord(swingId, '900103', 5),
  ] } })
  render(<PollProvider defaultInterval={0}><Swing /></PollProvider>)
  const table = await screen.findByRole('table', { name: '종목별 수익률 추적' })
  expect(screen.getByRole('button', { name: '전체 3' }).getAttribute('aria-pressed')).toBe('true')
  expect(screen.getByText('7거래일 평가 기록이 있는 종목')).toBeTruthy()
  expect(within(table).getAllByRole('rowheader')).toHaveLength(2)
  expect(within(table).getByRole('columnheader', { name: '7거래일' })).toBeTruthy()
  expect(within(table).getByText('+5%').closest('[title]')?.getAttribute('title')).toContain('수수료 0.45%')
  expect(within(table).getByText('1,600원')).toBeTruthy()
  expect(within(table).queryByText('+60%')).toBeNull()
  expect(screen.getByText(/순수익률에는 저장된 왕복 수수료가 반영됩니다/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '장기 리서치 2' }))
  expect(within(table).queryByRole('columnheader', { name: '7거래일' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '전체 평가 기간 보기' }))
  expect(within(table).getByRole('columnheader', { name: '7거래일' })).toBeTruthy()
})

it('renders native news gauges, aggregated holdings, recorded validation and daemon state', async () => {
  useApi({ '/api/ops/overview': {
    present: true, holdings: { present: true, positions: [
      { symbol: '900101', quantity: '13', average_price: '50700', brokers: ['합성 브로커 A', '합성 브로커 B'] },
    ] },
    news_budget: { present: true, day: '2026-11-26', monthly_used: 12_340, monthly_limit: 50_000,
      daily_used: 640, daily_limit: 2000, provider_halted: true, policy_status: 'UNKNOWN',
      cooldowns: { SWING: { status: 'COOLDOWN' } } },
    verification: { present: true, mode: 'SYNTHETIC', oracle_inventory: { tables: { financial_snapshots: { symbols: 5 } } },
      actual_price_validation: { results: [{ symbol: '900101', start: '2026-07-01', end: '2026-11-13',
        calculation_dates_checked: 60, source_features_equal_independent_formulas: true }] } },
    daytrade: { present: true, status: 'OBSERVING', ws_frames: 2000, active_sockets: 1, entry_blocked: true,
      live_settings: { max_daily_entries: 3, strategy_config: { take_profit_bps: '60' } } },
  } })
  const view = render(<PollProvider defaultInterval={0}><Ops /></PollProvider>)
  expect(within(await screen.findByRole('table', { name: '브로커 합산 보유' })).getByText('13주')).toBeTruthy()
  const gauges = screen.getAllByRole('progressbar') as HTMLProgressElement[]
  expect(gauges.map(gauge => [gauge.value, gauge.max])).toEqual([[640, 2000], [12_340, 50_000]])
  expect(screen.getByText('제공자 차단 있음')).toBeTruthy()
  expect(screen.queryByText('무료 정책 확인 불가')).toBeNull()
  expect(screen.getByText('쿨다운 중')).toBeTruthy()
  expect(within(screen.getByRole('table', { name: '보관 가격 검산' })).getByText('일치')).toBeTruthy()
  expect(screen.getByText('장중 모니터링')).toBeTruthy()
  expect(screen.queryByText('OBSERVING')).toBeNull()
  expect(screen.queryByText('strategy_config.take_profit_bps')).toBeNull()
  expect(view.container.querySelector('main h2, .page-content h2')?.textContent).toBe('단타 자동 수집기')
  expect(view.container.querySelector('.system-details')?.hasAttribute('open')).toBe(false)
  expect(view.container.querySelector('[style]')).toBeNull()
})

it('displays saved names alongside codes in holdings and verification, with a code-only fallback', async () => {
  const holding = { symbol: '900101', quantity: '13', average_price: '50700' }
  useApi({ '/api/ops/overview': {
    present: true,
    holdings: { present: true, symbol_names: { '900101': '합성 반도체' },
      items: [{ ...holding, broker: '합성 브로커' }],
      positions: [{ ...holding, brokers: ['합성 브로커'] },
        { ...holding, symbol: '900102', brokers: ['합성 브로커'] }],
      theses: [{ symbol: '900101', thesis_id: 'TEST', status: 'APPROVED', facts: [] }],
      reviews: [{ symbol: '900101', present: false }],
    },
    symbol_names: { '900103': '합성 전력', '900104': '합성 소재' },
    verification: { present: true, actual_price_validation: { results: [
      { symbol: '900103', start: '2026-07-01', end: '2026-11-13' },
    ] }, actual_financial_validation: { symbol: '900104', all_equal: true } },
  } })
  render(<PollProvider defaultInterval={0}><Ops /></PollProvider>)
  const aggregate = await screen.findByRole('table', { name: '브로커 합산 보유' })
  expect(within(aggregate).getByRole('rowheader', { name: '합성 반도체 900101' })).toBeTruthy()
  expect(within(aggregate).getByRole('rowheader', { name: '900102' })).toBeTruthy()
  const raw = screen.getByRole('table', { name: '브로커별 원본 보유' })
  expect(within(raw).getByText('합성 반도체 900101')).toBeTruthy()
  expect(screen.getByText('합성 반도체 900101 · 승인', { selector: 'summary' })).toBeTruthy()
  expect(screen.getByText('합성 반도체 900101', { selector: 'strong' })).toBeTruthy()
  const prices = screen.getByRole('table', { name: '보관 가격 검산' })
  expect(within(prices).getByRole('rowheader', { name: '합성 전력 900103' })).toBeTruthy()
  expect(screen.getByText('재무 검산 합성 소재 900104 · 일치', { selector: 'summary' })).toBeTruthy()
})

it('shows a local source absence without inventing holdings or budget values', async () => {
  useApi({ '/api/ops/overview': { present: false, holdings: { present: false, reason: 'DATABASE_MISSING' } } })
  render(<PollProvider defaultInterval={0}><Ops /></PollProvider>)
  await waitFor(() => expect(screen.getByText('연결할 로컬 데이터베이스 파일이 없습니다.')).toBeTruthy())
  expect(screen.queryByRole('progressbar')).toBeNull()
  expect(screen.queryByRole('table', { name: '브로커 합산 보유' })).toBeNull()
})

it('keeps confirmed limits, unavailable usage and a genuinely empty holdings list distinct', async () => {
  useApi({ '/api/ops/overview': {
    present: true,
    holdings: { present: true, positions: [] },
    news_budget: { present: false, daily_limit: 2000, monthly_limit: 50000 },
    daytrade: { present: true, status: 'OBSERVING' },
    verification: { present: true, data_status: 'THREE_YEAR_INCOMPLETE_ORACLE_INVENTORY',
      checked_at_kst: '2026-09-30T12:23:35+09:00' },
  } })
  render(<PollProvider defaultInterval={0}><Ops /></PollProvider>)
  expect(await screen.findByText('신규 진입 여부 확인 불가')).toBeTruthy()
  expect(screen.getByText('등록된 보유 종목 0개')).toBeTruthy()
  expect(screen.getByText('사용량 확인 불가')).toBeTruthy()
  expect(screen.getByText('2,000회')).toBeTruthy()
  expect(screen.getByText('50,000회')).toBeTruthy()
  expect(screen.getByText('3년 백테스트 자료 일부 부족')).toBeTruthy()
  expect(screen.getByText('9월 30일')).toBeTruthy()
  expect(screen.queryByRole('progressbar')).toBeNull()
})
