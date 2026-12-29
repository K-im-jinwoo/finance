import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { PollProvider } from '../api/client'
import { MarketBriefings } from '../components/MarketBriefings'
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

it('switches rankings, phases and older records of the same phase', async () => {
  mount(Market)
  expect(await screen.findByText('설명 4')).toBeTruthy()
  expect(screen.getByText('환율 확인')).toBeTruthy()
  const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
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
