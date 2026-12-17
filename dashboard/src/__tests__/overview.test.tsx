import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { CapabilitiesProvider, PollProvider } from '../api/client'
import Overview from '../pages/Overview'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const local = { read_only: false, orders_enabled: false, telegram_delivery_enabled: false,
  routes: ['/', '/longterm', '/experiments'], phase_b_available: true } as const

it('uses the persisted experiment marks and long-term warnings without assuming missing data', async () => {
  const responses: Record<string, unknown> = {
    '/api/longterm/overview': { status: 'RUNNING', position_count: 3, pending_count: 2, risk_exit_count: 1,
      missing_close_count: 1, metrics: { total_assets: '10000000', return: '0.01' } },
    '/api/experiments': [{ experiment_id: 'E-test', cost_bps: '30', mode: 'SYNTHETIC' }],
    '/api/experiments/E-test': { experiment_id: 'E-test', cursor: 4, total_events: 5,
      state: { status: 'RUNNING', equity: [{ return: '0.10' }, { return: null }] }, metrics: { max_drawdown: '-0.042' } },
    '/api/daytrade/report?summary=1': { report: null, present: false },
    '/api/status': { data_status: 'BLOCKED_NO_POINT_IN_TIME_DATASET' },
  }
  vi.stubGlobal('fetch', vi.fn(async (path: string) => Response.json(responses[path] ?? { present: false })))
  render(<PollProvider defaultInterval={0}>
    <CapabilitiesProvider value={{ ...local, routes: [...local.routes] }}><Overview /></CapabilitiesProvider>
  </PollProvider>)
  expect(screen.queryByText('Oracle 3년 검산 자료 미확보')).toBeNull()
  expect(await screen.findByText('체결 대기 2건')).toBeTruthy()
  expect(screen.getByText('악재 위험 1건')).toBeTruthy()
  expect(screen.getByText('장기 계좌 종가 누락 1종목')).toBeTruthy()
  expect(screen.getByRole('link', { name: '계좌 보기' }).getAttribute('href')).toBe('/longterm')
  expect(await screen.findByText('-4.2%')).toBeTruthy()
  const run = screen.getByRole('heading', { name: '계산 검증 실험' }).closest('article')!
  expect(within(run).getByText('확인 불가')).toBeTruthy()
  expect(within(run).queryByText('+10%')).toBeNull()
})

it('shows stored research and swing summaries and connects to operations', async () => {
  const responses: Record<string, unknown> = {
    '/api/longterm/overview': { status: 'NO_ACCOUNT' }, '/api/experiments': [],
    '/api/daytrade/report?summary=1': { present: false, report: null }, '/api/status': { data_status: 'BLOCKED_NO_POINT_IN_TIME_DATASET' },
    '/api/research/reports': { present: true, latest: { report_id: 'UR-snapshot', as_of: '2026-11-27T08:47:00+09:00', candidate_count: 9,
      decision_counts: { BUY_RECOMMENDATION: 3 } } },
    '/api/swing/reports': { present: true, latest: { report_id: 'SW-snapshot', as_of: '2026-11-26T08:47:00+09:00', candidate_count: 7 } },
    '/api/ops/overview': { present: true, verification: { data_status: 'CHECKED' } },
  }
  vi.stubGlobal('fetch', vi.fn(async (path: string) => Response.json(responses[path] ?? { present: false })))
  render(<PollProvider defaultInterval={0}>
    <CapabilitiesProvider value={{ ...local, routes: [...local.routes] }}><Overview /></CapabilitiesProvider>
  </PollProvider>)
  expect(await screen.findByText(/11월 27일 장기 리서치/)).toBeTruthy()
  expect(await screen.findByText(/11월 26일 테마·스윙/)).toBeTruthy()
  expect(screen.queryByText('UR-snapshot')).toBeNull()
  expect(screen.getByRole('link', { name: /11월 27일 장기 리서치/ }).getAttribute('href')).toBe('/research?report=UR-snapshot')
  expect(screen.getByRole('link', { name: /11월 26일 테마·스윙/ }).getAttribute('href')).toBe('/swing?report=SW-snapshot')
  expect(screen.getByRole('link', { name: '운영 상태' }).getAttribute('href')).toBe('/ops')
})

it('separates sell reasons, report verdicts, unique swing picks and recent realized performance', async () => {
  const responses: Record<string, unknown> = {
    '/api/longterm/overview': {
      status: 'RUNNING', position_count: 5, pending_count: 5, pending_sell_count: 3, risk_exit_count: 0,
      trend_exit_count: 2, rotation_exit_count: 1, cancelled_buy_count: 4, latest_recommendation_action: 'RISK_BLOCKED',
      latest_report: { report_id: 'UR-a', recommendation: { symbol: '900101', name: '합성 장비' } },
      metrics: { total_assets: '10500000', return: '0.05' },
    },
    '/api/research/reports': { present: true, latest: { report_id: 'UR-a', candidate_count: 5,
      decision_counts: { BUY_RECOMMENDATION: 18 } } },
    '/api/swing/reports': { present: true, latest: { report_id: 'SW-a', candidate_count: 2 } },
    '/api/swing/reports/SW-a': { present: true, report: {
      report_id: 'SW-a', price_session: '2026-12-15', market_breadth: { above_sma20: 9, total: 20, ratio_pct: '45' },
      tracks: [
        { id: 'SWING_FLOW_V1', candidates: [{ symbol: '100101' }, { symbol: '100102' }] },
        { id: 'SWING_LEADER_V1', candidates: [{ symbol: '100101' }] },
      ],
    } },
    '/api/daytrade/report?summary=1': {
      present: true, report: { sessions: { '2026-12-16': 'CLOSED' }, account: {
        net_pnl: '-20000', return_pct: '-0.2', completed_trades: 3,
      }, current_risk: { entry_allowed: false, locks: [] } },
      recent_cumulative: { sessions_counted: 4, total_net_pnl: '12345', total_return_pct: '0.12', wins: 7, losses: 3 },
    },
  }
  const api = vi.fn(async (path: string) => Response.json(responses[path] ?? { present: false }))
  vi.stubGlobal('fetch', api)
  const { container } = render(<PollProvider defaultInterval={0}><Overview /></PollProvider>)
  expect(await screen.findByText('지속 수급 초입 2 · 강세 주도주 1')).toBeTruthy()
  expect(screen.getByText('강세')).toBeTruthy()
  expect(screen.getByText('고유 후보 2종목')).toBeTruthy()
  expect(screen.getByText('매수 대기 2건')).toBeTruthy()
  expect(screen.getByText('추세 이탈 2건')).toBeTruthy()
  expect(screen.getByText('20일 교체 1건')).toBeTruthy()
  expect(screen.getByText('악재 위험 0건')).toBeTruthy()
  expect(screen.queryByText(/리스크 청산/)).toBeNull()
  expect(screen.getByText('위험 판정으로 매수 차단')).toBeTruthy()
  const links = within(screen.getByRole('navigation', { name: '계좌와 후보 바로가기' }))
  expect(links.getByRole('link', { name: '매도 대기 3건' }).getAttribute('href')).toBe('/longterm#pending-sell')
  expect(links.getByRole('link', { name: '취소된 매수 누적 4건' }).getAttribute('href')).toBe('/longterm#recent-cancellations')
  expect(screen.getByText('전체 매수 판정 18건')).toBeTruthy()
  expect(links.getByRole('link', { name: '장기 최종 후보 5종목' }).getAttribute('href')).toBe('/research?report=UR-a')
  expect(screen.getByText(/2026-12-16 · 마감/)).toBeTruthy()
  expect(screen.getByText('-20,000원')).toBeTruthy()
  expect(screen.getByText('최근 4거래일 실현손익 합계')).toBeTruthy()
  expect(screen.getByText('+12,345원')).toBeTruthy()
  expect(screen.getByText('+0.12%')).toBeTruthy()
  expect(screen.getByText('7승 3패')).toBeTruthy()
  expect(api.mock.calls.map(([path]) => path)).not.toContain('/api/daytrade/report')
  expect(container.querySelector('[title*="UR-"], [title*="SW-"]')).toBeNull()
})
