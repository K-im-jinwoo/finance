import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import App from '../App'

const id = 'UR-aaaaaaaaaaaaaaaaaaaaaaaa'
const account = {
  status: 'RUNNING', policy: { max_positions: 5, round_trip_bps: 30 },
  updated_at: '2026-11-13T09:30:00Z', latest_report: { mode: 'SYNTHETIC' },
  risk_exit_count: 1, missing_close_count: 1,
  metrics: { total_assets: null, return: null, unrealized_pnl: null, realized_pnl: '0', cash: '8000000', max_drawdown: '-0.02' },
  positions: [{ symbol: '005930', name: '합성 반도체', entry_report_id: id, entry_date: '2026-11-12',
    entry_price: '100000', quantity: 19, decision: 'VERIFY_PENDING', review_status: 'REVIEW_REQUIRED', close_missing: true }],
  pending: [{ id: 1, name: '합성 반도체', symbol: '005930', side: 'SELL', status: 'PENDING', reason: 'EXCLUDED',
    signal_reason: 'EXCLUDED', signal_date: '2026-11-13', report_id: id }],
  orders: [], fills: [], equity: [{ date: '2026-11-13', total_assets: null, drawdown: null }], reports: [],
}

afterEach(() => {
  cleanup()
  window.history.replaceState(null, '', '/')
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function serve(readOnly: boolean, data: unknown = account, action?: () => Promise<Response>) {
  const fetch = vi.fn(async (path: string, init?: RequestInit) => Response.json(
    path === '/api/capabilities'
      ? { read_only: readOnly, routes: ['/', '/longterm', '/daytrade', '/experiments', '/research', '/swing', '/ops'], phase_b_available: true }
      : path === '/api/longterm/account' || init?.method === 'POST' ? data : { present: false },
  ))
  if (action) {
    const get = fetch.getMockImplementation()!
    fetch.mockImplementation((path, init) => init?.method === 'POST' ? action() : get(path, init))
  }
  vi.stubGlobal('fetch', fetch)
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  return fetch
}

it('redirects Hermes and hides local actions and experiments on the integrated read-only server', async () => {
  const api = serve(true)
  window.history.replaceState(null, '', '/hermes')
  render(<App />)
  expect(await screen.findByRole('heading', { name: '장기 모의계좌', level: 1 })).toBeTruthy()
  expect(await screen.findByText('수수료 0.30%')).toBeTruthy()
  expect(screen.queryByText('읽기 전용', { selector: '.badge' })).toBeNull()
  expect(location.pathname).toBe('/longterm')
  expect(within(screen.getByRole('navigation', { name: '대시보드 메뉴' })).getAllByRole('link')).toHaveLength(6)
  expect(screen.queryByRole('button', { name: '매수 중지' })).toBeNull()
  expect(screen.queryByRole('button', { name: '원장 갱신' })).toBeNull()
  expect(api.mock.calls.some(([path]) => path.startsWith('/api/experiments'))).toBe(false)
})

it('keeps the integrated home off the local experiment and status APIs from first load', async () => {
  const api = serve(true)
  render(<App />)
  await screen.findByRole('heading', { name: '통합 홈', level: 1 })
  expect(screen.queryByText('READ_ONLY')).toBeNull()
  expect(screen.queryByRole('heading', { name: '계산 검증 실험' })).toBeNull()
  expect(api.mock.calls.some(([path]) => path === '/api/status' || path.startsWith('/api/experiments'))).toBe(false)
})

it('shows risk and missing-price context, links the entry report chart, and posts only explicit controls', async () => {
  const api = serve(false)
  window.history.replaceState(null, '', '/longterm')
  render(<App />)
  expect((await screen.findAllByText('검토 필요'))[0]).toBeTruthy()
  expect(screen.getByText('종가 누락 1종목')).toBeTruthy()
  expect(screen.getByText('리스크 청산 대기 1건')).toBeTruthy()
  const link = within(screen.getByRole('table', { name: '보유 종목' })).getByRole('link', { name: /합성 반도체/ })
  expect(link.getAttribute('href')).toBe('/research?report=' + id + '&symbol=005930')
  fireEvent.click(await screen.findByRole('button', { name: '매수 중지' }))
  await waitFor(() => expect(api.mock.calls.some(([path, init]) => path === '/api/longterm/account/pause' && init?.method === 'POST')).toBe(true))
})

it('compares sorted finite equity marks by trading-session offsets and displays available history', async () => {
  const marks = [
    { date: '2026-11-16', total_assets: '1100' }, { date: '2026-11-09', total_assets: '1000' },
    { date: '2026-11-10', total_assets: '1020' }, { date: '2026-11-11', total_assets: '1040' },
    { date: '2026-11-12', total_assets: '1060' }, { date: '2026-11-13', total_assets: '1080' },
    { date: '2026-11-17', total_assets: null },
  ]
  serve(true, { ...account, equity: marks, metrics: { ...account.metrics, return: '0.10' } })
  window.history.replaceState(null, '', '/longterm')
  render(<App />)
  const strip = await screen.findByRole('group', { name: '기간별 수익률' })
  expect(within(strip).getByText('1거래일').parentElement?.textContent).toContain('+1.85%')
  expect(within(strip).getByText('1주 (5거래일)').parentElement?.textContent).toContain('+10%')
  expect(within(strip).getByText('자료 축적 중 (5/20거래일)')).toBeTruthy()
  expect(within(strip).getByText('누적').parentElement?.textContent).toContain('+10%')
  expect(within(strip).queryByText('확인 불가')).toBeNull()
})

it('calculates a 20-session return once both endpoints exist', async () => {
  const equity = Array.from({ length: 21 }, (_, index) => ({ date: `2026-11-${String(index + 1).padStart(2, '0')}`,
    total_assets: String(1000 - index * 5) }))
  serve(true, { ...account, equity })
  window.history.replaceState(null, '', '/longterm')
  render(<App />)
  const strip = await screen.findByRole('group', { name: '기간별 수익률' })
  expect(within(strip).getByText('1개월 (20거래일)').parentElement?.textContent).toContain('-10%')
})

it('discloses older fills and audit reports and names symbols from the ledger', async () => {
  const reports = Array.from({ length: 11 }, (_, index) => ({
    report_id: `UR-${index}`, as_of: `2026-11-${10 + index}T06:00:00Z`,
    recommendation: { symbol: '035420', name: '합성 검색', rank: 1 },
    actions: [{ symbol: '005930', action: 'MAINTAIN' }, { symbol: '035420', action: 'BUY_QUEUED' },
      { symbol: '000660', action: 'RISK_BLOCKED' }, { symbol: '000270', action: 'REVIEW_REQUIRED' }],
  }))
  const fills = Array.from({ length: 11 }, (_, index) => ({
    id: index, symbol: '000660', name: '합성 메모리', side: 'BUY', trade_date: `2026-11-${10 + index}`,
    price: '100', quantity: 1, fee: '0',
  }))
  serve(true, { ...account, fills, reports, orders: [{ symbol: '000270', name: '합성 자동차', status: 'FILLED' }] })
  window.history.replaceState(null, '', '/longterm')
  render(<App />)
  const history = await screen.findByRole('region', { name: '체결·청산 이력' })
  const audit = screen.getByRole('region', { name: '리서치 반영 이력' })
  for (const region of [history, audit]) {
    expect(within(region).getAllByRole('row')).toHaveLength(region === audit ? 6 : 11)
    fireEvent.click(within(region).getByRole('button', { name: '전체 보기 (11건)' }))
    expect(within(region).getAllByRole('row')).toHaveLength(12)
    fireEvent.click(within(region).getByRole('button', { name: '접기' }))
    expect(within(region).getAllByRole('row')).toHaveLength(region === audit ? 6 : 11)
  }
  const latest = within(audit).getAllByRole('row')[1]
  expect(latest.textContent).toContain('11월 20일')
  fireEvent.click(within(latest).getByText('판정 4건'))
  for (const name of ['합성 반도체 (005930)', '합성 검색 (035420)', '합성 메모리 (000660)', '합성 자동차 (000270)']) {
    expect(within(latest).getByText(name)).toBeTruthy()
  }
})

it.each([
  ['RUNNING', '매수 중지', '매수 중지 중…'], ['PAUSED', '매수 재개', '매수 재개 중…'],
  ['RUNNING', '원장 갱신', '원장 갱신 중…'], ['NO_ACCOUNT', '계좌 시작', '계좌 생성 중…'],
])('shows busy feedback for %s / %s', async (status, label, busyLabel) => {
  let resolve!: (response: Response) => void
  const pending = new Promise<Response>(done => { resolve = done })
  serve(false, { ...account, status }, () => pending)
  window.history.replaceState(null, '', '/longterm')
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: label }))
  expect((screen.getByRole('button', { name: busyLabel }) as HTMLButtonElement).disabled).toBe(true)
  resolve(Response.json(account))
  await waitFor(() => expect(screen.queryByRole('button', { name: busyLabel })).toBeNull())
})

it('separates the defense, evaluation, pending and executed exit, and stale buy cancellation', async () => {
  serve(true, { ...account, status: 'PAUSED', trend_exit_count: 1, risk_exit_count: 0, cancelled_buy_count: 2,
    positions: [{ ...account.positions[0], ma60_armed: false, held_sessions: 19, review_status: 'EXIT_MA20_BREAK', decision: 'WATCH' }],
    pending: [{ ...account.pending[0], signal_reason: 'MA20_TREND_BREAK', reason: 'MA20_TREND_BREAK' }],
    orders: ['WATCH', 'VERIFY_PENDING'].map((decision, id) => ({ ...account.pending[0], id, side: 'BUY', status: 'CANCELLED',
      reason: 'STALE_SIGNAL_NO_LONGER_BUY', latest_evaluation: { decision } })),
    trades: [{ ...account.pending[0], trade_date: '2026-11-14', signal_reason: 'MA60_TREND_BREAK', price: '99000', quantity: 10 }],
  })
  window.history.replaceState(null, '', '/longterm')
  render(<App />)
  const table = await screen.findByRole('table', { name: '보유 종목' })
  expect(table.closest('.table-sticky-col')).toBeTruthy()
  for (const text of ['반등형 20일선 방어', '19거래일 보유', '보고서 · 관찰', '20일선 이탈(반등) · 매도 대기']) {
    expect(table.textContent).toContain(text)
    expect(document.querySelector('.mobile-cards')?.textContent).toContain(text)
  }
  expect(screen.getByText('보유 관리와 매도는 계속됩니다.')).toBeTruthy()
  fireEvent.click(screen.getByRole('link', { name: '최근 취소 2' }))
  expect(document.querySelector('details#recent-cancellations[open]')).toBeTruthy()
  expect(screen.getByText('관찰 전환으로 자동 취소')).toBeTruthy()
  expect(screen.getByText('매수 추천 해제로 자동 취소')).toBeTruthy()
  const history = screen.getByRole('table', { name: '체결·청산 이력' })
  expect(history.textContent).toContain('60일선 이탈')
  expect(history.textContent).toContain('2026-11-13')
})

it('does not treat a missing intermediate valuation as a one-day return', async () => {
  serve(true, { ...account, equity: ['100', null, '120'].map((total_assets, i) => ({ date: '2026-11-1' + i, total_assets })) })
  window.history.replaceState(null, '', '/longterm')
  render(<App />)
  expect((await screen.findByText('1거래일')).parentElement?.textContent).toContain('—')
})
