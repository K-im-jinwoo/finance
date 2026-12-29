import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { PollProvider, postJson, usePolling, useResource } from '../api/client'
import App, { canonicalLocation } from '../App'

const researchFailure = vi.hoisted(() => ({ active: false }))
vi.mock('../pages/Research', async importOriginal => {
  const { default: Research } = await importOriginal<typeof import('../pages/Research')>()
  return { default: () => {
    if (researchFailure.active) throw new Error('intentional render error')
    return <Research />
  } }
})

afterEach(() => {
  cleanup()
  researchFailure.active = false
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
  document.documentElement.dataset.theme = 'dark'
  document.documentElement.dataset.pnl = 'krx'
  window.history.replaceState(null, '', '/')
})

it('canonicalizes legacy links without changing the query or fragment', () => {
  const query = '?experiment=E-test&event=A%2B1&trade=t&report=r&x=x&x=y'
  expect(canonicalLocation(new URL('http://127.0.0.1/' + query + '#anchor'))).toBe('/experiments' + query + '#anchor')
  expect(canonicalLocation(new URL('http://127.0.0.1/hermes?account=abc'))).toBe('/longterm?account=abc')
})

it('hides other tracks and writes no paper action when the server is read-only', async () => {
  window.history.replaceState(null, '', '/daytrade')
  const api = vi.fn(async (path: string) => new Response(JSON.stringify(path === '/api/capabilities'
    ? { read_only: true, orders_enabled: false, telegram_delivery_enabled: false, routes: ['/daytrade'], phase_b_available: false }
    : { present: false, report: null, sample_available: true })))
  vi.stubGlobal('fetch', api)
  render(<App />)
  expect(await screen.findByRole('heading', { name: '당일 단타', level: 1 })).toBeTruthy()
  expect(screen.queryByText('READ_ONLY')).toBeNull()
  expect(screen.queryByRole('link', { name: '통합 홈' })).toBeNull()
  expect(screen.queryByRole('link', { name: '계산 검증 실험' })).toBeNull()
  expect(screen.queryByRole('button', { name: '오프라인 샘플 실행' })).toBeNull()
  expect(api.mock.calls.map(([path]) => path).sort()).toEqual(['/api/capabilities', '/api/daytrade/report'])
})

it('persists theme and market color settings independently', async () => {
  window.history.replaceState(null, '', '/research')
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
    read_only: false, orders_enabled: false, telegram_delivery_enabled: false, routes: ['/research'], phase_b_available: false,
  }))))
  render(<App />)
  expect(await screen.findByText('저장된 자료에 연결할 수 없습니다. 잠시 후 새로고침해 주세요.')).toBeTruthy()
  expect(document.documentElement.dataset.theme).toBe('light')
  fireEvent.click(screen.getByRole('button', { name: '다크 테마로 전환' }))
  const pnlToggle = screen.getByRole('button', { name: /^상승 빨강/ })
  expect(pnlToggle.getAttribute('aria-pressed')).toBe('false')
  fireEvent.click(pnlToggle)
  expect(screen.getByRole('button', { name: /^상승 초록/ }).getAttribute('aria-pressed')).toBe('true')
  await waitFor(() => expect(document.documentElement.dataset.theme).toBe('dark'))
  expect(document.documentElement.dataset.pnl).toBe('global')
  expect(localStorage.getItem('finance.theme')).toBe('dark')
  expect(localStorage.getItem('finance.pnl')).toBe('global')
})

it('navigates from the overview without reloading and preserves the selected experiment query', async () => {
  const id = 'E-300000000000000000000000'
  const responses: Record<string, unknown> = {
    '/api/capabilities': { read_only: false, orders_enabled: false, telegram_delivery_enabled: false,
      routes: ['/', '/longterm', '/daytrade', '/experiments', '/research', '/swing', '/ops'], phase_b_available: false },
    '/api/longterm/overview': { status: 'NO_ACCOUNT' },
    '/api/daytrade/report': { present: false, report: null, sample_available: false },
    '/api/experiments': [{ experiment_id: id, cost_bps: '30', mode: 'SYNTHETIC', state: 'READY' }],
    '/api/status': { data_status: 'BLOCKED_NO_POINT_IN_TIME_DATASET' },
  }
  const api = vi.fn(async (path: string) => path in responses
    ? Response.json(responses[path]) : Response.json({ error: 'NOT_FOUND' }, { status: 404 }))
  vi.stubGlobal('fetch', api)
  const scroll = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  try {
    const { container } = render(<App />)
    expect(within(container.querySelector('.global-bar')!).queryByText('MULTI-TRACK')).toBeNull()
    const link = await screen.findByRole('link', { name: '실험 보기' })
    await waitFor(() => expect(link.getAttribute('href')).toBe('/experiments?experiment=' + id))
    expect(fireEvent.click(link)).toBe(false)
    expect(await screen.findByRole('heading', { name: '계산 검증 실험', level: 1 })).toBeTruthy()
    expect(location.pathname + location.search).toBe('/experiments?experiment=' + id)
    const menus = screen.getByRole('navigation', { name: '대시보드 메뉴' })
    fireEvent.click(within(menus).getByRole('link', { name: '계산 검증 실험' }))
    expect(location.search).toBe('?experiment=' + id)
    expect(api.mock.calls.filter(([path]) => path === '/api/capabilities')).toHaveLength(1)
  } finally {
    scroll.mockRestore()
  }
})

function mockPhaseB(extra: Record<string, unknown> = {}) {
  const routes = ['/', '/market', '/longterm', '/daytrade', '/experiments', '/research', '/swing', '/ops']
  const endpoints: Record<string, unknown> = {
    '/api/capabilities': { read_only: false, orders_enabled: false, telegram_delivery_enabled: false,
      routes, phase_b_available: true },
    ...extra,
  }
  vi.stubGlobal('fetch', vi.fn(async (path: string) => Response.json(endpoints[path] ?? { present: false })))
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
}

it('contains a page render failure, allows retry and resets the boundary when navigating', async () => {
  const reportId = 'UR-fixture'
  mockPhaseB({
    '/api/research/reports': { present: true, latest: { report_id: reportId }, reports: [{ report_id: reportId }] },
    ['/api/research/reports/' + reportId]: { present: false, reason: 'REPORT_NOT_FOUND' },
  })
  window.history.replaceState(null, '', '/research')
  researchFailure.active = true
  vi.spyOn(console, 'error').mockImplementation(() => {})
  const { container } = render(<App />)
  const main = screen.getByRole('main')
  const navigation = screen.getByRole('navigation', { name: '대시보드 메뉴' })
  const fallback = within(main).getByRole('alert')
  expect(fallback.textContent).toContain('화면을 표시하는 중 오류가 발생했습니다.')
  expect(fallback.textContent).not.toContain('intentional render error')
  expect(screen.getByRole('button', { name: '수동 새로고침' })).toBeTruthy()
  expect(container.querySelector('.global-bar')).toBeTruthy()

  researchFailure.active = false
  fireEvent.click(within(main).getByRole('button', { name: '다시 시도' }))
  expect(await within(main).findByRole('heading', { name: '종목 리서치', level: 1 })).toBeTruthy()
  expect(within(main).queryByRole('alert')).toBeNull()

  const navigate = (name: string) => fireEvent.click(within(navigation).getByRole('link', { name }))
  navigate('운영 상태')
  researchFailure.active = true
  navigate('종목 리서치')
  expect(await within(main).findByRole('alert')).toBeTruthy()

  navigate('운영 상태')
  expect(location.pathname).toBe('/ops')
  expect(await within(main).findByRole('heading', { name: '운영 상태', level: 1 })).toBeTruthy()
  expect(within(main).queryByRole('alert')).toBeNull()
})

it('shows only one synthetic-data chip and keeps internal evidence codes out of the header', async () => {
  const reportId = 'SW-fixture'
  mockPhaseB({
    '/api/capabilities': { read_only: false, orders_enabled: false, telegram_delivery_enabled: false, routes: ['/ops', '/swing'], phase_b_available: true, fixture_mode: 'SYNTHETIC' },
    '/api/swing/reports': { present: true, latest: { report_id: reportId }, reports: [{ report_id: reportId }] },
    ['/api/swing/reports/' + reportId]: { present: true, report: { report_id: reportId } },
  })
  window.history.replaceState(null, '', '/ops')
  const { container } = render(<App />)
  const header = within(container.querySelector('.global-bar')!)
  expect(header.queryByText('MULTI-TRACK')).toBeNull()
  const navigation = await within(screen.getByRole('navigation', { name: '대시보드 메뉴' })).findByRole('link', { name: '테마·스윙' })
  fireEvent.click(navigation)
  expect(await header.findAllByText('테스트 데이터')).toHaveLength(1)
  expect(await screen.findByRole('heading', { name: '테마·스윙 보고서', level: 2 })).toBeTruthy()
  expect(screen.queryByText(reportId)).toBeNull()
  expect(header.queryByText('UNKNOWN')).toBeNull()
  const tabs = screen.getByRole('navigation', { name: '스윙·성과 보기' })
  fireEvent.click(within(tabs).getByRole('link', { name: '추천 이후 수익률' }))
  expect(header.queryByText('MULTI-TRACK')).toBeNull()
  fireEvent.click(within(tabs).getByRole('link', { name: '스윙 보고서' }))
  expect(header.queryByText('UNKNOWN')).toBeNull()
})

it('keeps the four mobile destinations in order and highlights More for secondary pages', async () => {
  mockPhaseB()
  window.history.replaceState(null, '', '/research')
  render(<App />)
  const tabs = within(await screen.findByRole('navigation', { name: '주요 화면' }))
  expect(tabs.getAllByRole('link').map(link => link.textContent)).toEqual(['홈', '장기', '스윙', '단타'])
  const more = tabs.getByRole('button', { name: '더보기' })
  expect(more.getAttribute('aria-current')).toBe('page')
  expect(screen.getByText('모의')).toBeTruthy()
  fireEvent.click(more)
  const drawer = within(screen.getByRole('dialog'))
  expect(drawer.getAllByRole('link').map(link => link.textContent)).toEqual(['증시', '종목 리서치', '운영 상태'])
  expect(drawer.getByRole('link', { name: '증시' }).getAttribute('href')).toBe('/market')
  fireEvent.change(drawer.getByRole('combobox', { name: '손익 색상' }), { target: { value: 'global' } })
  expect(document.documentElement.dataset.pnl).toBe('global')
  fireEvent.change(drawer.getByRole('combobox', { name: '자동 새로고침 주기' }), { target: { value: '0' } })
  fireEvent.click(drawer.getByRole('link', { name: '운영 상태' }))
  expect(location.pathname).toBe('/ops')
  expect(more.getAttribute('aria-current')).toBe('page')
  fireEvent.click(tabs.getByRole('link', { name: '테마·스윙' }))
  expect(more.getAttribute('aria-current')).toBeNull()
  await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)) })
  expect(window.scrollTo).toHaveBeenLastCalledWith(0, 0)
  expect(document.activeElement).toBe(screen.getByRole('main'))
})

it('opens the market page immediately after home in the sidebar', async () => {
  mockPhaseB()
  window.history.replaceState(null, '', '/research')
  render(<App />)
  const menu = within(await screen.findByRole('navigation', { name: '대시보드 메뉴' }))
  const link = await menu.findByRole('link', { name: '증시' })
  expect(menu.getAllByRole('link').slice(0, 2).map(a => a.textContent)).toEqual(['통합 홈', '증시'])
  fireEvent.click(link)
  expect(await screen.findByRole('heading', { name: '증시', level: 1 })).toBeTruthy()
  expect(await screen.findByText('저장된 브리핑이 없습니다.')).toBeTruthy()
})

function Probe({ path, immutable }: { path: string; immutable?: boolean }) {
  const { data, error } = useResource<{ value: string }>(path, { immutable })
  const { refresh, setInterval } = usePolling()
  return <><span>{error ?? data?.value}</span>
    <button onClick={refresh}>갱신</button>
    <button onClick={() => setInterval(0)}>멈춤</button>
  </>
}

it('waits a full interval after a slow response and cancels the next timer on pause', async () => {
  vi.useFakeTimers()
  let finish!: (response: Response) => void
  const request = vi.fn().mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve }))
    .mockImplementation(async () => Response.json({ value: '두 번째' }))
  vi.stubGlobal('fetch', request)
  render(<PollProvider defaultInterval={5}><Probe path="/api/research/reports" /></PollProvider>)
  await act(() => vi.advanceTimersByTimeAsync(17000))
  expect(request).toHaveBeenCalledTimes(1)
  await act(async () => { finish(Response.json({ value: '첫 번째' })); await vi.advanceTimersByTimeAsync(0) })
  expect(screen.getByText('첫 번째')).toBeTruthy()
  await act(() => vi.advanceTimersByTimeAsync(4999))
  expect(request).toHaveBeenCalledTimes(1)
  await act(() => vi.advanceTimersByTimeAsync(1))
  expect(request).toHaveBeenCalledTimes(2)
  fireEvent.click(screen.getByText('멈춤'))
  await act(() => vi.advanceTimersByTimeAsync(30000))
  expect(request).toHaveBeenCalledTimes(2)
})

it.each([
  ['/api/research/reports/UR-first', undefined],
  ['/api/swing/reports/SW-first', undefined],
  ['/api/archive/item', true],
] as const)('loads immutable %s once, then honors manual refresh and a new selection', async (path, immutable) => {
  vi.useFakeTimers()
  const request = vi.fn(async () => Response.json({ value: '저장본' }))
  vi.stubGlobal('fetch', request)
  const view = (url: string) => <PollProvider defaultInterval={30}><Probe path={url} immutable={immutable} /></PollProvider>
  const { rerender } = render(view(path))
  await act(() => vi.advanceTimersByTimeAsync(90000))
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText('갱신'))
  await act(() => vi.advanceTimersByTimeAsync(0))
  expect(request).toHaveBeenCalledTimes(2)
  rerender(view(path + '-second'))
  await act(() => vi.advanceTimersByTimeAsync(30000))
  expect(request).toHaveBeenCalledTimes(3)
})

it('explains failed actions without exposing browser network errors', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValueOnce(new TypeError('Failed to fetch'))
    .mockResolvedValueOnce(Response.json({ error: 'LOCAL_SESSION_REQUIRED' }, { status: 401 })))
  await expect(postJson('/api/action', {})).rejects.toThrow(/연결.*새로고침/)
  await expect(postJson('/api/action', {})).rejects.toThrow(/만료.*다시 열어/)
})
