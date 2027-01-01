import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { PollProvider } from '../api/client'
import { MarketBriefings } from '../components/MarketBriefings'
import { ThemeMap } from '../components/ThemeMap'
import Market from '../pages/Market'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const stock = { name: '예시전자', symbol: '001234', change_pct: 5.2, turnover: 123000000000 }
const latest = {
  id: 'new', phase: 'CLOSE', as_of: '2026-12-28T06:30:00Z', generator: 'HERMES_AI',
  headline: '반도체 강세', summary: '마감 원문', checkpoints: ['환율 확인'],
  issues: [1, 2, 3, 4].map(n => ({ title: '이슈 ' + n, detail: '설명 ' + n, stocks: [stock] })),
  movers: { session: '2026-12-28', gainers: [stock], turnover: [{ ...stock, name: '거래종목' }],
    losers: [{ ...stock, name: '약세종목', change_pct: -8.1 }] },
}
const old = { id: 'old', phase: 'CLOSE', as_of: '2026-12-24T06:30:00Z', summary: '지난 마감\n과거 원문' }
const data = { present: true, history: [latest, old], briefings: { CLOSE: latest,
  PRE_MARKET: { ...old, generator: 'FALLBACK_EVIDENCE', summary: '개장 전 요약' } } }

function mount(Page: typeof Market, payload: unknown = data) {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(payload)))
  render(<PollProvider defaultInterval={0}><Page /></PollProvider>)
}

it.each([
  ['PRE_MARKET', '오늘 볼 이슈 TOP 3'],
  ['INTRADAY', '지금 뜨는 이슈 TOP 3'],
  ['CLOSE', '오늘 뜬 이슈 TOP 3'],
])('labels only the top three home issues for %s', async (phase, title) => {
  mount(MarketBriefings, { present: true, briefings: { [phase]: { ...latest, phase } } })
  expect(await screen.findByText(title)).toBeTruthy()
  expect(screen.getAllByText(/^이슈 \d$/).map(node => node.textContent)).toEqual(['이슈 1', '이슈 2', '이슈 3'])
})

it('keeps the home card compact and shows KST and signed changes', async () => {
  mount(MarketBriefings)
  expect(await screen.findByText('반도체 강세')).toBeTruthy()
  expect(screen.getByText('26.12.28 15:30 KST 기준')).toBeTruthy()
  expect(screen.getByText('AI 브리핑')).toBeTruthy()
  expect(screen.getAllByText(/^이슈 /)).toHaveLength(3)
  expect(screen.getAllByText('+5.2%')[0].closest('.pnl-up')).toBeTruthy()
  expect(screen.queryByText(/이슈 4|설명 1|마감 원문|지난 마감/)).toBeNull()
})

it('keeps the market link available without records', async () => {
  mount(MarketBriefings, { present: false })
  expect(await screen.findByText('저장된 브리핑이 없습니다.')).toBeTruthy()
  expect(screen.getByRole('link').getAttribute('href')).toBe('/market')
})

it('groups by KST day, sorts phases and shows the saved evidence in phase layouts', async () => {
  const close = {
    ...latest, highlights: ['시장 요약', '대표 종목', '오늘 이슈'],
    issues: [{ title: '산업', detail: '배경', stocks: [{ ...stock, description: '테스트 장비 제조' }] }],
    distribution: { present: true, session: '2026-12-28', up: 3, flat: 1, down: 3, equal_weight_avg_pct: 0.1,
      buckets: ['+10% 이상', '+5~10%', '0~5%', '보합', '0~-5%', '-5~-10%', '-10% 이하'].map(label => ({ label, count: 1 })) },
    upper_limits: { present: true, count: 1, session: '2026-12-28', leaders: [{ ...stock, reason: '공급계약 발표' }], others: [] },
    news_keywords: [{ keyword: '장비', summary: '업계 소식' }],
    disclosures_news: [{ ...stock, kind: 'DISCLOSURE', title: '증권 공시' }],
    issue_followup: [{ ...stock, prev_pct: 1.2, current_pct: 5.2 }],
    schedule: [{ date: '2026-12-29', label: '휴장', kind: 'HOLIDAY' }],
  }
  const morning = { ...close, id: 'morning', phase: 'PRE_MARKET', as_of: '2026-12-27T23:35:00Z' }
  const noon = { ...close, id: 'noon', phase: 'INTRADAY', as_of: '2026-12-28T03:00:00Z' }
  mount(Market, { present: true, history: [close, morning, noon, old] })
  expect(await screen.findByText('한눈에 보기')).toBeTruthy()
  const day = within(screen.getByRole('group', { name: '2026-12-28' }))
  expect(day.getAllByRole('button').map(button => button.querySelector('strong')?.textContent)).toEqual(['장마감', '장중', '장전'])
  for (const label of ['등락률 분포', '오늘의 상한가', '공급계약 발표', '테스트 장비 제조', '지금 뉴스 키워드 TOP 4',
    '오늘 나온 공시·뉴스', '아침에 본 이슈, 지금은', '내일부터 일정', '휴장', '내일 볼 것']) expect(screen.getByText(label)).toBeTruthy()
  expect(screen.getByText('+0.1%')).toBeTruthy()
  fireEvent.click(day.getByRole('button', { name: /장전/ }))
  expect(screen.getByText('오늘 체크할 것')).toBeTruthy()
  expect(screen.queryByText('아침에 본 이슈, 지금은')).toBeNull()
  fireEvent.click(day.getByRole('button', { name: /장중/ }))
  expect(screen.getByText('마감까지 볼 것')).toBeTruthy()
})

it('keeps overseas, Korean flows, partial evidence and dual buys in their own sessions', async () => {
  const market_overview = {
    present: true, as_of: latest.as_of, session: '2026-12-28',
    kospi: { value: 2456.7, change_pct: 0.7, equal_avg_pct: -0.6, as_of: '2026-12-28T06:30:00Z' },
    kosdaq: { value: 754, change_pct: 1.1, equal_avg_pct: null },
    investor_flow: { kospi: { foreign: 100000000, institution: -100000000, retail: 0 } },
    foreign_top_buys: [{ ...stock, name: '외국인집중', net_buy: 10000000 }],
    institution_top_buys: [{ ...stock, name: '기관집중', net_buy: 10000000 }],
    dual_buys: [{ ...stock, name: '동반매수', net_buy: 20000000 }],
  }
  const us_market = { present: true, as_of: '2026-12-28T21:00:00Z', summary: '미국장',
    indices: [{ code: '^GSPC', name: 'S&P500', value: 5600, change_pct: 1.1 }],
    featured: [{ symbol: 'AMD', name: 'AMD', change_pct: -1.1 }] }
  const morning = { ...latest, id: 'newer', phase: 'PRE_MARKET', as_of: '2026-12-28T23:35:00Z', us_market, market_overview }
  const close = { ...latest, market_overview }
  const noon = { ...latest, phase: 'INTRADAY', market_overview }
  mount(Market, { present: true, history: [morning], briefings: { CLOSE: close, INTRADAY: noon } })
  expect(await screen.findByText('간밤 미국장')).toBeTruthy()
  expect(screen.getByText('15:30 KST 시세')).toBeTruthy()
  for (const label of ['어제 국장', '2,456.7', '-0.6%', '외국인집중', '기관집중', 'S&P500', 'AMD']) {
    expect(screen.getByText(label)).toBeTruthy()
  }
  const table = within(screen.getByRole('table', { name: '투자자별 순매수' }))
  expect(table.getByText('-1억 원').closest('.pnl-down')).toBeTruthy()
  expect(table.getByText('0원')).toBeTruthy()
  expect(screen.queryByText('동반매수')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '장중' }))
  expect(screen.getByText('지금 시장')).toBeTruthy()
  expect(screen.queryByText('간밤 미국장')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '장마감' }))
  expect(screen.getByText('오늘 시장')).toBeTruthy()
  expect(screen.getByText('동반매수')).toBeTruthy()
})

it('distinguishes premarket, noon comparisons and after-hours changes from daily returns', async () => {
  const snapshot = {
    present: true, count: 5, universe_count: 10, up_count: 3, down_count: 2, base_session: '2026-12-24',
    as_of: '2026-12-27T23:30:00Z', first_quote_at: '2026-12-27T23:29:00Z', last_quote_at: '2026-12-27T23:30:00Z',
    leaders: [{ ...stock, theme: '장비' }],
  }
  const pre = { ...latest, phase: 'PRE_MARKET', as_of: '2026-12-27T23:35:00Z', pre_market: snapshot }
  const noon = { ...latest, phase: 'INTRADAY', as_of: '2026-12-28T03:00:00Z',
    intraday_snapshot: { ...snapshot, as_of: '2026-12-28T03:00:00Z' },
    issue_followup: [{ ...stock, prev_pct: 5.2, current_pct: 2, prev_as_of: snapshot.as_of }] }
  const close = { ...latest, as_of: '2026-12-28T09:10:00Z', after_hours: {
    ...snapshot, as_of: '2026-12-28T09:00:00Z', base_session: '2026-12-28',
    leaders: [{ ...stock, change_pct: 1.3, reason: '이유가 될 뉴스가 안 보여요' }],
  } }
  mount(Market, { present: true, briefings: { PRE_MARKET: pre, INTRADAY: noon, CLOSE: close } })
  expect(await screen.findByText('시간외에서 오른 종목')).toBeTruthy()
  expect(screen.getByText('18:00 KST 기준')).toBeTruthy()
  expect(screen.getByText('이유가 될 뉴스가 안 보여요')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '장전' }))
  expect(screen.getByText('지금 프리마켓')).toBeTruthy()
  expect(screen.getByText('10종목 중 5종목 관측')).toBeTruthy()
  expect(screen.queryByText('시간외에서 오른 종목')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '장중' }))
  expect(screen.getByText('08:30 → 지금')).toBeTruthy()
  expect(screen.getByText('-3.2%p').closest('.pnl-down')).toBeTruthy()
})

const themeRows = Array.from({ length: 16 }, (_, i) => ({
  theme: '분류' + i, avg_change_pct: i % 2 ? -i : i + 0.5, weight: 16 - i,
  count: 16 - i, leader_name: '대표기업' + i, leader_symbol: String(i).padStart(6, '0'),
}))
const themeSummary = {
  present: true, session: '2026-12-28', classified_count: 136, total_count: 150,
  strong_themes: [themeRows[0]], weak_themes: [themeRows[1]], theme_map: themeRows,
}

it('shows premarket themes even without a public feed and filters listing dates by phase', async () => {
  const schedule = [
    { date: '2026-12-28', kind: 'IPO', label: '테스트 공모 청약' },
    { date: '2026-12-29', kind: 'LISTING', label: '테스트 상장' },
  ]
  const pre = { ...latest, phase: 'PRE_MARKET', theme_summary: themeSummary, schedule }
  const noon = { ...latest, phase: 'INTRADAY', theme_summary: themeSummary,
    issues: [{ title: '관련 기업', stocks: [{ ...stock, relationship: '동반 상승', description: '장비 생산' }] }] }
  mount(Market, { present: true, briefings: { PRE_MARKET: pre, INTRADAY: noon, CLOSE: { ...latest, schedule } } })
  expect(await screen.findByText('강한 테마')).toBeTruthy()
  expect(screen.getByText('약한 테마')).toBeTruthy()
  expect(screen.getByText('IPO')).toBeTruthy()
  expect(screen.queryByText('신규상장')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '장중' }))
  expect(screen.getByText('지금 테마맵')).toBeTruthy()
  expect(screen.getByText('동반 상승')).toBeTruthy()
  expect(screen.getByText('장비 생산')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '장마감' }))
  expect(screen.queryByText('IPO')).toBeNull()
  expect(screen.getByText('신규상장')).toBeTruthy()
  expect(screen.getByText('테스트 상장')).toBeTruthy()
})

it('partitions 16 non-overlapping areas and exposes the full leader on hover and keyboard focus', () => {
  let resize: (entries: { contentRect: { width: number } }[]) => void
  vi.stubGlobal('ResizeObserver', class {
    constructor(callback: typeof resize) { resize = callback }
    observe() {}
    disconnect() {}
  })
  render(<ThemeMap data={themeSummary} live />)
  const group = screen.getByRole('group', { name: '테마별 평균 등락률' })
  const tiles = within(group).getAllByRole('button')
  expect(tiles).toHaveLength(16)
  for (const width of [200, 254, 280, 324, 662, 720, 1180]) {
    act(() => resize([{ contentRect: { width } }]))
    const bounds = tiles.map(tile => ({
      x: parseFloat(tile.style.left) * width / 100, y: parseFloat(tile.style.top),
      w: parseFloat(tile.style.width) * width / 100, h: parseFloat(tile.style.height),
    }))
    expect(bounds.reduce((total, b) => total + b.w * b.h, 0)).toBeCloseTo(width * parseFloat(group.style.height), 1)
    expect(bounds[0].w * bounds[0].h).toBeGreaterThan(bounds[15].w * bounds[15].h)
    for (const [i, a] of bounds.entries()) {
      expect(a.w).toBeGreaterThanOrEqual(89.99)
      expect(a.h).toBeGreaterThanOrEqual(63.99)
      for (const b of bounds.slice(i + 1)) {
        expect(a.x + a.w <= b.x + 0.01 || b.x + b.w <= a.x + 0.01 ||
          a.y + a.h <= b.y + 0.01 || b.y + b.h <= a.y + 0.01).toBe(true)
      }
    }
  }
  expect(tiles[0].classList.contains('tile-up')).toBe(true)
  expect(tiles[1].classList.contains('tile-down')).toBe(true)
  fireEvent.mouseEnter(tiles[1])
  expect(within(screen.getByRole('status')).getByText('대표기업1')).toBeTruthy()
  fireEvent.mouseLeave(group)
  act(() => tiles[15].focus())
  expect(tiles[15].getAttribute('aria-pressed')).toBe('true')
  expect(within(screen.getByRole('status')).getByText('000015')).toBeTruthy()
  expect(tiles[15].getAttribute('aria-label')).toContain('-15%')
})

const newsTitles = ['지금 뉴스 키워드 TOP 4', '오늘 나온 공시·뉴스']
const followup = '아침에 본 이슈, 지금은'
it.each([
  { phase: 'PRE_MARKET', main: ['지금 프리마켓', '간밤 미국장', '어제 국장', '오늘 체크할 것', '오늘 볼 이슈', '오늘 일정'],
    extra: ['한눈에 보기', '등락률 분포', '오늘의 상한가', ...newsTitles] },
  { phase: 'INTRADAY', main: ['지금 시장', '등락률 분포', '지금 테마맵', '지금 뜨는 이슈', followup, ...newsTitles, '마감까지 볼 것'],
    extra: ['한눈에 보기', '장중 시세', '오늘의 상한가', '오늘 일정'] },
  { phase: 'CLOSE', main: ['한눈에 보기', '오늘 시장', '등락률 분포', '오늘 뜬 이슈', '오늘 테마맵', '오늘의 상한가', '내일 볼 것', '내일부터 일정'],
    extra: ['시간외에서 오른 종목', followup, ...newsTitles] },
])('orders the $phase main panels and keeps supplementary V1 evidence accessible', async ({ phase, main, extra }) => {
  const session = '2026-12-28'
  const snapshot = { present: true, count: 1, universe_count: 1, up_count: 1, down_count: 0,
    as_of: latest.as_of, first_quote_at: latest.as_of, last_quote_at: latest.as_of, base_session: session, leaders: [stock] }
  const item = { ...latest, phase, theme_summary: themeSummary, highlights: ['첫째', '둘째', '셋째'],
    pre_market: snapshot, intraday_snapshot: snapshot, after_hours: snapshot,
    us_market: { present: true, as_of: latest.as_of, indices: [{ code: '^GSPC', name: 'S&P500', value: 5600, change_pct: 1 }], featured: [] },
    market_overview: { present: true, session, as_of: latest.as_of, kospi: { value: 2510, change_pct: 1 },
      investor_flow: {}, foreign_top_buys: [], institution_top_buys: [], dual_buys: [] },
    distribution: { present: true, session, up: 1, flat: 0, down: 0, buckets: [{ label: '+5~10%', count: 1 }] },
    upper_limits: { present: true, session, count: 1, leaders: [stock], others: [] },
    news_keywords: [{ keyword: '장비', summary: '소식' }], disclosures_news: [{ ...stock, kind: 'NEWS', title: '공급 계약' }],
    issue_followup: [{ ...stock, prev_pct: 1, current_pct: 2 }],
    schedule: [session, '2026-12-29'].map(date => ({ date, label: '행사', kind: 'IPO' })) }
  mount(Market, { present: true, history: [item] })
  const toggle = await screen.findByText('보조 자료')
  const details = toggle.closest('details')!
  expect(toggle.tagName).toBe('SUMMARY')
  expect(details.classList.contains('system-details')).toBe(true)
  expect(details.open).toBe(false)
  let prior = screen.getByText('시황 브리핑')
  for (const label of main) {
    const node = screen.getByText(label)
    expect(node.closest('details')).toBeNull()
    expect(prior.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    prior = node
  }
  expect(screen.getByText('원문 브리핑').closest('details')).not.toBe(details)
  fireEvent.click(toggle)
  expect(details.open).toBe(true)
  if (phase === 'PRE_MARKET') expect(screen.queryByText(followup)).toBeNull()
  for (const label of [...extra, '주도 종목 스냅샷']) expect(screen.getByText(label).closest('details')).toBe(details)
  if (phase === 'CLOSE') {
    expect(screen.getByText('2026-12-28 일봉 기준')).toBeTruthy()
    expect(screen.queryByText('지금 테마맵')).toBeNull()
  }
  if (phase === 'INTRADAY') expect(screen.getByText('2026-12-28 12:00 관측')).toBeTruthy()
})

it('shows delayed KRX coverage, index counts and actual turnover during trading', async () => {
  const session = themeSummary.session
  const item = { ...latest, phase: 'INTRADAY', theme_summary: { ...themeSummary, delayed: true },
    movers: { ...latest.movers, turnover_basis: 'ACTUAL' },
    market_overview: { present: true, session, as_of: latest.as_of, investor_flow: {},
      kospi: { value: 2500, change_pct: 1, equal_avg_pct: 2, stock_count: 80 },
      kosdaq: { value: 750, change_pct: -1, equal_avg_pct: -2, stock_count: 110 },
      foreign_top_buys: [], institution_top_buys: [], dual_buys: [] },
    distribution: { present: true, session, up: 100, flat: 20, down: 70, delayed: true, source: 'KRX_DELAYED',
      kospi_count: 80, kosdaq_count: 110, coverage_pct: 95, universe_count: 200, buckets: [{ label: '상승', count: 100 }] } }
  mount(Market, { present: true, history: [item] })
  fireEvent.click(await screen.findByText('보조 자료'))
  expect(screen.getAllByText('KRX 20분 지연')).toHaveLength(2)
  for (const label of ['(80종목)', '(110종목)', '코스피 80 · 코스닥 110', '수집률 95% (190/200)',
    '2026-12-28 KRX 20분 지연 기준']) expect(screen.getByText(label)).toBeTruthy()
  const movers = within(screen.getByRole('table', { name: '주도 종목' }))
  expect(movers.getByRole('columnheader', { name: '거래대금' })).toBeTruthy()
  expect(movers.queryByText('추정 거래대금')).toBeNull()
})

it('labels the previous intraday theme map without implying a current observation', async () => {
  mount(Market, { present: true, history: [{ ...latest, phase: 'INTRADAY',
    theme_summary: { ...themeSummary, session: '2026-12-24' } }] })
  const panel = (await screen.findByText('직전 거래일 테마맵')).closest('section')!
  expect(panel.textContent).toContain('직전 거래일 · 2026-12-24 일봉 기준')
  expect(panel.textContent).not.toContain('12:00 관측')
})

it('renders an old V1 premarket map with the prior session and no live label', async () => {
  const pre = { ...latest, phase: 'PRE_MARKET', as_of: '2026-12-27T23:35:00Z',
    theme_summary: { present: true, session: '2026-12-24', theme_map: themeRows, classified_count: 136, total_count: 150 } }
  mount(Market, { present: true, history: [pre] })
  const panel = (await screen.findByText('직전 거래일 테마맵')).closest('section')!
  expect(panel.textContent).toContain('직전 거래일 · 2026-12-24 일봉 기준')
  expect(within(panel).getByRole('group', { name: '테마별 평균 등락률' })).toBeTruthy()
  const tile = within(panel).getByRole('button', { name: /대표기업1 · / })
  fireEvent.click(tile)
  expect(tile.getAttribute('aria-pressed')).toBe('true')
  expect(screen.queryByText('지금 테마맵')).toBeNull()
  expect(within(panel).queryByRole('group', { name: '지도 선택' })).toBeNull()
})

it('identifies the previous session independently on the close distribution, map and limits', async () => {
  const session = '2026-12-24'
  mount(Market, { present: true, history: [{ ...latest, theme_summary: { ...themeSummary, session },
    distribution: { present: true, session, up: 2, flat: 0, down: 0, buckets: [{ label: '+5~10%', count: 2 }] },
    upper_limits: { present: true, session, count: 1, leaders: [stock], others: [] } }] })
  await screen.findByText('직전 거래일 테마맵')
  expect(screen.queryByText('오늘 테마맵')).toBeNull()
  for (const label of ['직전 거래일 테마맵', '등락률 분포', '직전 거래일 상한가']) {
    const panel = screen.getByText(label).closest('section')!
    expect(panel.textContent).toContain(session)
    expect(panel.textContent).toContain('직전 거래일')
  }
  expect(screen.queryByText('오늘의 상한가')).toBeNull()
  expect(screen.queryByText(/12:00 관측/)).toBeNull()
})

it('switches rankings, phases and older records of the same phase', async () => {
  mount(Market)
  expect(await screen.findByText('설명 4')).toBeTruthy()
  expect(screen.getByText('환율 확인')).toBeTruthy()
  const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
  fireEvent.click(screen.getByText('보조 자료'))
  expect(within(screen.getByRole('table')).getByText('1,230억 원')).toBeTruthy()
  click('거래대금 상위')
  expect(screen.getByText('거래종목')).toBeTruthy()
  click('하락 상위')
  expect(screen.getByText('-8.1%').closest('.pnl-down')).toBeTruthy()
  fireEvent.click(screen.getByText('원문 브리핑'))
  expect(screen.getByText('마감 원문').closest('details')?.open).toBe(true)
  click('장전')
  expect(screen.getByText('저장 근거 요약')).toBeTruthy()
  click('장중')
  expect(screen.getByText('저장된 브리핑이 없습니다.')).toBeTruthy()
  click(/지난 마감/)
  expect(screen.getByText(/과거 원문/).closest('details')?.open).toBe(true)
  expect(screen.queryByRole('table')).toBeNull()
  click('장마감')
  expect(screen.getByText('설명 4')).toBeTruthy()
  click('전체 최신')
  expect(screen.getByText('AI 브리핑')).toBeTruthy()
})

const securityLeader = { symbol: '100001', name: '지니언스', change_pct: 15, description: '네트워크 접근제어' }
const securityPeer = { symbol: '100002', name: '파수AI', change_pct: 9, description: '문서 보안', relationship: '동반 상승' }
const securityTile = {
  theme: '정보보안', count: 2, up_count: 2, up_ratio_pct: 100, news_count: 3, avg_change_pct: 12,
  weight: 15, leader_symbol: securityLeader.symbol, leader_name: securityLeader.name, leader_change_pct: 15,
  members: [securityLeader, securityPeer],
}
const sectorTile = { ...securityTile, theme: '일반서비스', avg_change_pct: 1.25, count: 20, up_count: 9, up_ratio_pct: 45 }
const securityBriefing = {
  ...latest, headline: '정보보안 동반 강세', schedule: [], disclosures_news: [], news_keywords: [],
  data_status: { news_count: 0, schedule_count: 0, after_hours: 'PENDING', distribution_present: true },
  issues: [{ title: '보안 기업 동향', detail: '두 회사 모두 상승했습니다.', stocks: [securityLeader, securityPeer] }],
  theme_summary: { ...themeSummary, leading_themes: [securityTile], sector_map: [sectorTile] },
}

it('places the history before a readable article and aligns issuer roles with signed returns', async () => {
  mount(Market, { present: true, history: [securityBriefing, old] })
  const archive = await screen.findByRole('complementary', { name: '브리핑 이력' })
  const article = screen.getByRole('article', { name: '브리핑 본문' })
  expect(archive.parentElement).toBe(article.parentElement)
  expect(archive.nextElementSibling).toBe(article)
  expect(within(archive).getByRole('button', { name: /정보보안 동반/ }).getAttribute('aria-pressed')).toBe('true')
  const related = within(article).getByRole('list', { name: '관련주' })
  const rows = within(related).getAllByRole('listitem')
  expect(rows).toHaveLength(2)
  expect(related.querySelector('img, .badge')).toBeNull()
  expect(rows[0].querySelector('[aria-hidden="true"]')?.textContent).toBe('지')
  expect(within(rows[0]).getByText('네트워크 접근제어')).toBeTruthy()
  expect(within(rows[1]).getByText('파수AI')).toBeTruthy()
  expect(within(rows[1]).getByText('문서 보안')).toBeTruthy()
  expect(within(rows[1]).getByText('동반 상승')).toBeTruthy()
  expect(within(rows[1]).getByText('+9%').closest('.market-rate')).toBe(rows[1].lastElementChild)
  fireEvent.click(within(archive).getByRole('button', { name: /지난 마감/ }))
  expect(within(article).queryByRole('list', { name: '관련주' })).toBeNull()
  expect(within(article).getByText(/과거 원문/)).toBeTruthy()
})

it('defaults to detailed themes and updates breadth, leaders and peers when switching to sectors', async () => {
  mount(Market, { present: true, history: [securityBriefing, { ...old, theme_summary: themeSummary }] })
  const leading = await screen.findByRole('button', { name: '주도 테마맵' })
  const sectors = screen.getByRole('button', { name: '업종맵' })
  expect(leading.getAttribute('aria-pressed')).toBe('true')
  const information = () => within(screen.getByRole('status'))
  expect(information().getByText('정보보안')).toBeTruthy()
  expect(information().getByText('상승 비율 100% (2종목)')).toBeTruthy()
  expect(information().getByText('뉴스 3건')).toBeTruthy()
  expect(information().getByText('지니언스')).toBeTruthy()
  expect(information().getByText('파수AI')).toBeTruthy()
  expect(information().getByText('+9%')).toBeTruthy()
  fireEvent.click(sectors)
  expect(sectors.getAttribute('aria-pressed')).toBe('true')
  expect(screen.getByRole('group', { name: '업종별 평균 등락률' })).toBeTruthy()
  expect(information().getByText('일반서비스')).toBeTruthy()
  expect(information().getByText('상승 비율 45% (9종목)')).toBeTruthy()
  expect(information().getByText('+1.25%')).toBeTruthy()
  fireEvent.click(leading)
  expect(information().getByText('정보보안')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: /지난 마감/ }))
  expect(screen.queryByRole('group', { name: '지도 선택' })).toBeNull()
  expect(screen.getByRole('button', { name: /분류0 ·/ })).toBeTruthy()
  expect(information().getByText('대표기업0')).toBeTruthy()
})

it('keeps an old primary map reachable when only leading themes were added', () => {
  render(<ThemeMap live={false} data={{ ...themeSummary, leading_themes: [securityTile] }} />)
  fireEvent.click(screen.getByRole('button', { name: '업종맵' }))
  expect(within(screen.getByRole('status')).getByText('대표기업0')).toBeTruthy()
  expect(screen.queryByText(/KRX 업종/)).toBeNull()
})

it('keeps missing feeds in a collapsed status panel and leaves checkpoints in place of empty schedules', async () => {
  mount(Market, { present: true, history: [securityBriefing, old] })
  const toggle = await screen.findByText('데이터 상태')
  const panel = toggle.closest('details')!
  expect(panel.open).toBe(false)
  expect(screen.getByText('환율 확인').closest('details')).toBeNull()
  expect(screen.queryByText('내일부터 일정')).toBeNull()
  expect(screen.queryByText(/자료 없음|확인 불가|오늘 새로 나온 뉴스/)).toBeNull()
  fireEvent.click(toggle)
  expect(panel.open).toBe(true)
  for (const label of ['당일 뉴스 0건', '내일부터 일정 0건', '시간외 18:00 관측 전']) {
    expect(within(panel).getByText(label)).toBeTruthy()
  }
  fireEvent.click(screen.getByRole('button', { name: /지난 마감/ }))
  expect(screen.queryByText('데이터 상태')).toBeNull()
})

it('starts with a collapsed archive on phones and returns to the selected article', async () => {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('max-width'), addEventListener: vi.fn(), removeEventListener: vi.fn(),
  }))
  mount(Market)
  const summary = await screen.findByText('최근 브리핑 이력')
  const archive = summary.closest('details')!
  expect(archive.open).toBe(false)
  fireEvent.click(summary)
  expect(archive.open).toBe(true)
  fireEvent.click(within(archive).getByRole('button', { name: /지난 마감/ }))
  expect(archive.open).toBe(false)
  expect(screen.getByText(/과거 원문/)).toBeTruthy()
})

const comparisonRates = [22.6, 17.1, 16.5, 16, 15.4, 14.1, 12.9, 10.1, 9.8, 9.6, 9.6, 9.5]
const rankedTiles = [...comparisonRates, -8, -3, 2.99, -0.1].map((rate, i) => ({
  ...securityTile, theme: '순위' + (i + 1), avg_change_pct: rate, weight: Math.abs(rate),
}))
const rankedSummary = { ...themeSummary, leading_themes: rankedTiles, sector_map: [sectorTile] }
const absoluteSummary = { ...rankedSummary, leading_method: 'ABS_MEAN_V1' as const }
const themeGroup = () => screen.getByRole('group', { name: '테마별 평균 등락률' })

it('allocates the twelve comparison tiles within 2% of absolute mean area without overlap', () => {
  render(<ThemeMap data={absoluteSummary} live />)
  expect(screen.getByText(/면적은 평균 등락률의 절댓값에 비례하며/)).toBeTruthy()
  const group = themeGroup()
  expect(within(group).getAllByRole('button')).toHaveLength(12)
  const height = parseFloat(group.style.height)
  const total = comparisonRates.reduce((a, b) => a + b)
  // Horizontal coordinates are percentages and vertical coordinates are pixels.
  const cells = comparisonRates.map((rate, i) => {
    const { style } = within(group).getByRole('button', { name: new RegExp('^순위' + (i + 1) + ' ·') })
    const x = parseFloat(style.left), y = parseFloat(style.top)
    const w = parseFloat(style.width), h = parseFloat(style.height)
    const expected = 100 * height * rate / total
    expect(Math.abs(w * h / expected - 1)).toBeLessThanOrEqual(0.02)
    expect(x >= 0 && y >= 0 && x + w <= 100.0001 && y + h <= height + 0.0001).toBe(true)
    return { x, y, w, h }
  })
  for (const [i, a] of cells.entries()) {
    for (const b of cells.slice(i + 1)) {
      expect(a.x + a.w <= b.x + 0.0001 || b.x + b.w <= a.x + 0.0001 ||
        a.y + a.h <= b.y + 0.0001 || b.y + b.h <= a.y + 0.0001).toBe(true)
    }
  }
})

it('expands to sixteen solid tiles with signed tiers and resets on the sector tab', () => {
  render(<ThemeMap data={absoluteSummary} live />)
  fireEvent.click(screen.getByRole('button', { name: '전체 16개 테마 보기' }))
  const tiles = within(themeGroup()).getAllByRole('button')
  expect(tiles).toHaveLength(16)
  for (const [i, tile] of tiles.entries()) {
    const rate = rankedTiles[i].avg_change_pct
    expect(tile.classList.contains('tile-solid')).toBe(true)
    expect(tile.classList.contains('tier-' + (i < 8 ? 3 : i < 14 ? 2 : 1))).toBe(true)
    expect(tile.getAttribute('aria-label')).toContain((rate > 0 ? '+' : '') + rate + '%')
  }
  fireEvent.focus(tiles[15])
  expect(tiles[15].getAttribute('aria-pressed')).toBe('true')
  expect(within(screen.getByRole('status')).getByText('순위16')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '상위 12개만 보기' }))
  expect(within(themeGroup()).getAllByRole('button')).toHaveLength(12)
  fireEvent.click(screen.getByRole('button', { name: '업종맵' }))
  expect(screen.getByText(/KRX 업종.*종목 수와 평균 변동 폭/)).toBeTruthy()
  expect(screen.getByRole('button', { name: /^일반서비스 ·/ }).classList.contains('tile-solid')).toBe(false)
})

it('keeps the same ranking in the narrow list and restores the plot on resize', () => {
  let resize: (entries: { contentRect: { width: number } }[]) => void
  vi.stubGlobal('ResizeObserver', class {
    constructor(callback: typeof resize) { resize = callback }
    observe() {}
    disconnect() {}
  })
  render(<ThemeMap data={absoluteSummary} live />)
  act(() => resize([{ contentRect: { width: 320 } }]))
  expect(themeGroup().classList.contains('market-map-list')).toBe(true)
  expect(within(themeGroup()).getAllByRole('button').map(b => b.getAttribute('aria-label')?.split(' · ')[0]))
    .toEqual(rankedTiles.slice(0, 12).map(t => t.theme))
  act(() => resize([{ contentRect: { width: 720 } }]))
  expect(themeGroup().classList.contains('market-map-plot')).toBe(true)
})

it('preserves all sixteen legacy leading tiles, original caption and sector navigation', () => {
  render(<ThemeMap data={rankedSummary} live />)
  expect(within(themeGroup()).getAllByRole('button')).toHaveLength(16)
  expect(themeGroup().querySelector('.tile-solid')).toBeNull()
  expect(screen.getByText('2종목 이상인 투자 테마의 평균 등락률입니다. 면적은 등락 폭과 방향, 거래대금, 뉴스 수를 반영합니다.')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '업종맵' }))
  expect(screen.getByRole('group', { name: '업종별 평균 등락률' })).toBeTruthy()
})

it('switches to a ranked list for a subpixel cell at 720px and restores a balanced treemap', () => {
  let resize: (entries: { contentRect: { width: number } }[]) => void
  vi.stubGlobal('ResizeObserver', class {
    constructor(callback: typeof resize) { resize = callback }
    observe() {}
    disconnect() {}
  })
  const extremes = [30, 0.01].map((rate, i) => ({ ...rankedTiles[i], avg_change_pct: rate, weight: rate }))
  const { rerender } = render(<ThemeMap data={{ ...absoluteSummary, leading_themes: extremes }} live />)
  act(() => resize([{ contentRect: { width: 720 } }]))
  expect(themeGroup().classList.contains('market-map-list')).toBe(true)
  const buttons = within(themeGroup()).getAllByRole('button')
  expect(buttons.map(b => b.getAttribute('aria-label')?.split(' · ').slice(0, 2)))
    .toEqual([['순위1', '+30%'], ['순위2', '+0.01%']])
  fireEvent.focus(buttons[1])
  expect(buttons[1].getAttribute('aria-pressed')).toBe('true')

  const balanced = rankedTiles.map(tile => ({ ...tile, avg_change_pct: 5, weight: 5 }))
  rerender(<ThemeMap data={{ ...absoluteSummary, leading_themes: balanced }} live />)
  expect(themeGroup().classList.contains('market-map-plot')).toBe(true)
  expect(within(themeGroup()).getAllByRole('button')).toHaveLength(12)
  fireEvent.click(screen.getByRole('button', { name: '전체 16개 테마 보기' }))
  expect(themeGroup().classList.contains('market-map-plot')).toBe(true)
  expect(within(themeGroup()).getAllByRole('button')).toHaveLength(16)
})
