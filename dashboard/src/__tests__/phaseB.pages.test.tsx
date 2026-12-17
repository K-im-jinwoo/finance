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
  expect(await screen.findByText('영향 지속 가능')).toBeTruthy()
  expect(screen.getAllByText('5거래일 수익률')).toHaveLength(2)
  expect(screen.getByText('+3.45%')).toBeTruthy()
  expect(screen.getByText('영향 지속 여부 미확인')).toBeTruthy()
  const candidate = screen.getByRole('link', { name: /합성 장비/ }) as HTMLAnchorElement
  expect(new URL(candidate.href).searchParams.get('symbol')).toBe('900101')
  expect(new URL(candidate.href).searchParams.get('performance_report')).toBe(swingId)
  expect(screen.getAllByRole('link', { name: '최근 장기 리서치' })[0].getAttribute('href')).toBe('/research?symbol=900101')
  expect(document.querySelector('[href^="javascript:"]')).toBeNull()
  const reportLink = screen.getByRole('link', { name: '이 보고서 수익률 추적' }) as HTMLAnchorElement
  expect(new URL(reportLink.href).searchParams.get('performance_report')).toBe(swingId)
  fireEvent.change(screen.getByRole('combobox', { name: '뉴스 종류' }), { target: { value: 'CONTRACT' } })
  expect(screen.getByRole('link', { name: '합성 기사' }).getAttribute('href')).toBe('https://example.invalid/evidence')
  expect(screen.queryByRole('heading', { name: /합성 소재/ })).toBeNull()
  const tracker = screen.getByRole('link', { name: '추천 이후 수익률' })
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
  expect(within(row).getByRole('link', { name: /합성 장비/ }).getAttribute('href')).toBe('/swing?report=' + swingId + '&symbol=900101')
  expect(within(row).getByRole('link', { name: /11월 27일 테마·스윙/ })).toBeTruthy()
  expect(within(row).getByText('10,000원')).toBeTruthy()
  expect(within(row).getByText('10,500원')).toBeTruthy()
  expect(within(row).getByText('D+3거래일')).toBeTruthy()
  expect(within(row).getByText('+3.45%').closest('[title]')?.getAttribute('title')).toContain('수수료 0.30% · 평가일 2026-12-02')
  const summary = screen.getByRole('table', { name: '기간별 평균 수익률 · 승률' })
  expect(summary.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(within(summary).getByRole('row', { name: /기존 스윙 3거래일 1건 0건 \+3.45% 100%/ })).toBeTruthy()
  expect(within(summary).getByRole('row', { name: /기존 스윙 5거래일 0건 2건 집계 대기/ })).toBeTruthy()
  expect(screen.getByText('현재 추적 평균 수익률').parentElement?.textContent).toContain('+4.69%')
  expect(screen.queryByText('확인 불가')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '가상 진입 전 1' }))
  expect(screen.getByRole('button', { name: '가상 진입 전 1' }).getAttribute('aria-pressed')).toBe('true')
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
  expect(within(table).getByRole('link', { name: /11월 26일 장기 리서치/ }).getAttribute('href')).toBe('/research?report=' + longtermId + '&symbol=900101')
  const options = within(screen.getByRole('combobox', { name: '보고서' })).getAllByRole('option') as HTMLOptionElement[]
  expect(options.map(option => option.value)).toEqual(['', newerLongtermId, longtermId])
  fireEvent.click(screen.getByRole('button', { name: '이전 방식 보고서 1' }))
  expect(within(table).getByRole('link', { name: /11월 13일 성과 평가/ }).getAttribute('href')).toBe('/research?report=' + regularId + '&symbol=900103')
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
  fireEvent.click(within(table).getByRole('button', { name: /현재 수익률/ }))
  expect(within(table).getAllByRole('rowheader')[0].querySelector('a')?.textContent).toBe('900100')
  fireEvent.click(within(table).getByRole('button', { name: '5거래일' }))
  expect(within(table).getAllByRole('rowheader')[0].querySelector('a')?.textContent).toBe('900122')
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
      { symbol: '900101', quantity: '13', average_price: '50700', brokers: ['합성 증권사 A', '합성 증권사 B'] },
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
  expect(within(await screen.findByRole('table', { name: '증권사 합산 보유' })).getByText('13주')).toBeTruthy()
  const gauges = screen.getAllByRole('progressbar') as HTMLProgressElement[]
  expect(gauges.map(gauge => [gauge.value, gauge.max])).toEqual([[640, 2000], [12_340, 50_000]])
  expect(screen.getByText('뉴스 제공처에서 수집 중단')).toBeTruthy()
  expect(screen.queryByText('무료 정책 확인 불가')).toBeNull()
  expect(screen.getByText('다음 수집까지 대기')).toBeTruthy()
  expect(within(screen.getByRole('table', { name: '보관 가격 계산 대조' })).getByText('일치')).toBeTruthy()
  expect(screen.getByText('마지막 수집 당시 모니터링')).toBeTruthy()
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
      items: [{ ...holding, broker: '합성 증권사' }],
      positions: [{ ...holding, brokers: ['합성 증권사'] },
        { ...holding, symbol: '900102', brokers: ['합성 증권사'] }],
      theses: [{ symbol: '900101', thesis_id: 'TEST', status: 'APPROVED', facts: [] }],
      reviews: [{ symbol: '900101', present: false }],
    },
    symbol_names: { '900103': '합성 전력', '900104': '합성 소재' },
    verification: { present: true, actual_price_validation: { results: [
      { symbol: '900103', start: '2026-07-01', end: '2026-11-13' },
    ] }, actual_financial_validation: { symbol: '900104', all_equal: true } },
  } })
  render(<PollProvider defaultInterval={0}><Ops /></PollProvider>)
  const aggregate = await screen.findByRole('table', { name: '증권사 합산 보유' })
  expect(within(aggregate).getByRole('rowheader', { name: '합성 반도체 900101' })).toBeTruthy()
  expect(within(aggregate).getByRole('rowheader', { name: '900102' })).toBeTruthy()
  const raw = screen.getByRole('table', { name: '증권사별 원본 보유' })
  expect(within(raw).getByText('합성 반도체 900101')).toBeTruthy()
  expect(screen.getByText('합성 반도체 900101 · 승인', { selector: 'summary' })).toBeTruthy()
  expect(screen.getByText('합성 반도체 900101', { selector: '.evidence-list li strong' })).toBeTruthy()
  const prices = screen.getByRole('table', { name: '보관 가격 계산 대조' })
  expect(within(prices).getByRole('rowheader', { name: '합성 전력 900103' })).toBeTruthy()
  expect(screen.getByText('재무 계산 대조 합성 소재 900104 · 일치', { selector: 'summary' })).toBeTruthy()
})

it('shows a local source absence without inventing holdings or budget values', async () => {
  useApi({ '/api/ops/overview': { present: false, holdings: { present: false, reason: 'DATABASE_MISSING' } } })
  render(<PollProvider defaultInterval={0}><Ops /></PollProvider>)
  await waitFor(() => expect(screen.getByText('연결할 로컬 데이터베이스 파일이 없습니다.')).toBeTruthy())
  expect(screen.queryByRole('progressbar')).toBeNull()
  expect(screen.queryByRole('table', { name: '증권사 합산 보유' })).toBeNull()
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
  expect(await screen.findByText('신규 진입 차단 기록 없음')).toBeTruthy()
  expect(screen.getByText('별도 등록 보유 내역 0종목')).toBeTruthy()
  expect(screen.getByText('사용량 기록 없음')).toBeTruthy()
  expect(screen.getByText('2,000회')).toBeTruthy()
  expect(screen.getByText('50,000회')).toBeTruthy()
  expect(screen.getByText('3년 백테스트 자료 일부 부족')).toBeTruthy()
  expect(screen.getByText('9월 30일')).toBeTruthy()
  expect(screen.queryByRole('progressbar')).toBeNull()
})

const common = { symbol: '900101', name: '공통 종목', flow_3d_multiple: '19.6552', return_20d: '0.212',
  return_5d: '0.086', strategy_tracks: ['SWING_FLOW_V1', 'SWING_LEADER_V1'] }

it('shows each track with the right metric, counts duplicates once and keeps report and symbol links', async () => {
  window.history.replaceState(null, '', '/swing?report=' + swingId + '&symbol=900101')
  useApi({
    '/api/swing/reports': { present: true, latest: { report_id: swingId }, reports: [{ report_id: swingId }] },
    ['/api/swing/reports/' + swingId]: { present: true, report: {
      report_id: swingId, status: 'READY', policy_version: 'SWING_THEME_V1',
      as_of: '2026-12-16T08:00:00+09:00', price_session: '2026-12-15',
      market_breadth: { above_sma20: 4499, total: 10000, ratio_pct: '44.99', regime: 'WEAK' },
      news_checked_count: 16, news_unchecked_count: 4, candidates: [common],
      tracks: [
        { id: 'SWING_FLOW_V1', candidates: [common] },
        { id: 'SWING_LEADER_V1', candidates: [common] },
      ],
    } },
    '/api/performance': { present: true, records: [performanceRecord(swingId, common.symbol, 5)] },
  })
  const { container } = render(<PollProvider defaultInterval={0}><Swing /></PollProvider>)
  expect(await screen.findByText('고유 후보 1종목')).toBeTruthy()
  expect(screen.getByText('약세 주의')).toBeTruthy()
  expect(screen.getByText(/4,499\/10,000/)).toBeTruthy()
  expect(screen.getByText('뉴스 확인 16종목')).toBeTruthy()
  expect(screen.getByText('미확인 4종목')).toBeTruthy()
  expect(screen.getByText('기준 거래일 2026-12-15')).toBeTruthy()
  expect(screen.getAllByText('공통 포착')).toHaveLength(2)
  const sections = container.querySelectorAll('.track-grid > section')
  expect(sections[0].textContent).toContain('지속 수급 초입 (최대 3)')
  expect(sections[0].textContent).toContain('3일 수급 배수 19.7배')
  expect(sections[1].textContent).toContain('강세 주도주 (최대 3)')
  expect(sections[1].textContent).toContain('+21.2%')
  expect(container.textContent).not.toMatch(/19\.6552|확정|테마 모멘텀|SW-|SWING_/)
  expect(container.querySelector('[title*="SW-"]')).toBeNull()
  fireEvent.click(screen.getByRole('link', { name: '추천 이후 수익률' }))
  expect((await screen.findByRole('searchbox') as HTMLInputElement).value).toBe(common.symbol)
  expect(new URLSearchParams(location.search).get('performance_report')).toBe(swingId)
  fireEvent.click(screen.getByRole('link', { name: '스윙 보고서' }))
  expect(new URLSearchParams(location.search).get('report')).toBe(swingId)
  expect(new URLSearchParams(location.search).get('symbol')).toBe(common.symbol)
  expect(await screen.findByText('고유 후보 1종목')).toBeTruthy()
})

it('distinguishes no market sample from weakness and keeps the historical day multiple rounded', async () => {
  useApi({
    '/api/swing/reports': { present: true, latest: { report_id: swingId } },
    ['/api/swing/reports/' + swingId]: { present: true, report: {
      report_id: swingId, market_breadth: { above_sma20: 0, total: 0, ratio_pct: 0, regime: 'WEAK' },
      candidates: [{ symbol: '900100', turnover_multiple: 19.6552 }],
    } },
  })
  render(<PollProvider defaultInterval={0}><Swing /></PollProvider>)
  expect(await screen.findByText('시장 자료 없음')).toBeTruthy()
  expect(screen.queryByText('약세 주의')).toBeNull()
  expect(screen.getByText('당일 거래대금 배수 19.7배')).toBeTruthy()
})

it('groups by strategy, keeps distinct reports, selects evaluation dates and renders one daily history', async () => {
  window.history.replaceState(null, '', '/swing?view=performance')
  const curve = [
    { trade_date: '2026-11-30', close: 100, net_return: '-0.003' },
    { trade_date: '2026-12-03', close: 110, net_return: '0.097' },
    { trade_date: '2026-12-07', close: 105, net_return: '0.047' },
  ]
  const shared = { status: 'COMPLETE', name: '바다', entry_date: '2026-11-30', entry_price: 100,
    strategy: 'SWING_DUAL_V1', strategy_label: '지속 수급 초입 · 강세 주도주', daily_curve: curve,
    latest_close: 105, latest_close_date: '2026-12-07', current_net_return: '0.047', price_source: 'KRX_OPEN_API' }
  useApi({ '/api/performance': { present: true, records: [
    performanceRecord(swingId, '900101', 3, { ...shared, exit_date: '2026-12-03', net_return: '0.097' }),
    performanceRecord(swingId, '900101', 5, { ...shared, exit_date: '2026-12-07', net_return: '0.047' }),
    performanceRecord('SW-a', '900101', 3, { strategy: 'SWING_FLOW_V1', price_source: 'SYNTHETIC_FIXTURE' }),
    performanceRecord('SW-b', '900102', 10, { strategy_label: '강세 주도주' }),
    performanceRecord('SW-c', '900103', 5, { strategy: 'SWING_THEME_V1' }),
    performanceRecord(longtermId, '900111', 20),
  ] } })
  const { container } = render(<PollProvider defaultInterval={0}><Swing /></PollProvider>)
  const summary = await screen.findByRole('table', { name: '기간별 평균 수익률 · 승률' })
  for (const strategy of ['두 전략 공통', '지속 수급 초입', '강세 주도주', '기존 스윙']) {
    expect(within(summary).getAllByText(strategy).length).toBeGreaterThan(0)
  }
  expect(screen.getByText('추천 기록 4건 · 고유 3종목')).toBeTruthy()
  expect(screen.getByText('검증용 종가')).toBeTruthy()
  expect(screen.getByText(/진입일 D\+0 시가/)).toBeTruthy()
  const table = screen.getByRole('table', { name: '종목별 수익률 추적' })
  const row = within(table).getByRole('row', { name: /바다/ })
  const expand = within(row).getByRole('button', { name: '날짜별 추이' })
  fireEvent.click(expand)
  const chart = screen.getByRole('region', { name: '날짜별 추이' })
  expect(within(chart).getByText('KRX 종가')).toBeTruthy()
  expect(chart.querySelector('.chart-evaluation')).toBeTruthy()
  fireEvent.change(within(chart).getByRole('combobox', { name: '평가일 선택' }), { target: { value: '3' } })
  expect(chart.querySelector('.chart-extension')).toBeTruthy()
  expect(chart.textContent).toContain('평가일 순수익 +9.7%')
  fireEvent.click(within(chart).getByText('날짜별 수익률 보기'))
  expect(await within(chart).findByRole('table', { name: '일별 순수익률 데이터' })).toBeTruthy()
  fireEvent.click(within(chart).getByText('추이 닫기'))
  expect(document.activeElement).toBe(expand)
  expect(container.querySelector('.chart-evaluation')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '전체 5' }))
  for (const period of [3, 5, 10, 20]) {
    const column = within(table).getByRole('columnheader', { name: period + '거래일' })
    fireEvent.click(within(column).getByRole('button'))
    expect(column.getAttribute('aria-sort')).toBe('descending')
    fireEvent.click(within(column).getByRole('button'))
    expect(column.getAttribute('aria-sort')).toBe('ascending')
  }
})

it('keeps the registered portfolio separate from paper positions and explains missing operations data', async () => {
  useApi({ '/api/ops/overview': {
    present: true, holdings_count: 0, longterm_position_count: 5, holdings: { present: true, positions: [] },
    daytrade: { present: true, status: 'OBSERVING' }, news_budget: { present: false },
    verification: { present: true, actual_financial_validation: {
      symbol: '900101', checks: { original_annual_income_equal: true, stored_ttm_income_equal: true },
    } },
  } })
  const { container } = render(<PollProvider defaultInterval={0}><Ops /></PollProvider>)
  expect(await screen.findByText('장기 모의계좌 보유 5종목')).toBeTruthy()
  expect(screen.getByText('별도 등록 보유 내역 0종목')).toBeTruthy()
  expect(screen.getByRole('link', { name: '장기 계좌 보기' }).getAttribute('href')).toBe('/longterm')
  expect(screen.getByText('일봉 집계 자료 없음')).toBeTruthy()
  expect(screen.getByText('원문 연간 영업이익')).toBeTruthy()
  expect(screen.getByText('저장된 최근 12개월 영업이익')).toBeTruthy()
  expect(container.textContent).not.toMatch(/확인 불가 · 확인 불가|쿨다운|검산|순이익/)
})
