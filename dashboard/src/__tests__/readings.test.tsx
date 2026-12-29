import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ChartReadings } from '../components/ChartReadings'
import { MarketBriefings } from '../components/MarketBriefings'
import { PollProvider } from '../api/client'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('shows the estimate, indicator and supplemental pattern', () => {
  render(<ChartReadings trading_value={{ current: 200, periods: [{ days: 5, average: 100, ratio: 2 }] }}
    analysis={{ rsi14: { value: 52 }, candle: { pattern: 'THREE_WHITE_SOLDIERS' },
      patterns: { detected: [{ code: 'TRIPLE_BOTTOM', name_ko: '삼중바닥', bias: 'BULLISH', status: 'FORMING' }] } }} />)
  for (const value of ['2배', '52', '삼중바닥', /적삼병/]) expect(screen.getByText(value)).toBeTruthy()
})

it('shows only the newest saved phase and first line for legacy commentary', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ present: true, briefings: {
    INTRADAY: { as_of: '2025-01-02T03:00:00Z', summary: '장중 시황 예시\n원문 상세' },
    CLOSE: { as_of: '2025-01-01T06:30:00Z', summary: '전일 마감' },
  } })))
  render(<PollProvider defaultInterval={0}><MarketBriefings /></PollProvider>)
  expect(await screen.findByText('장중 시황 예시')).toBeTruthy()
  expect(screen.getByText('장중')).toBeTruthy()
  expect(screen.queryByText(/원문 상세|전일 마감|저장된 브리핑 없음/)).toBeNull()
  expect(screen.getByRole('link', { name: '증시 전체 보기 ↗' }).getAttribute('href')).toBe('/market')
})
