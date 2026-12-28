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

it('keeps empty phases separate from the saved market commentary', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ present: true, briefings: {
    INTRADAY: { as_of: '2025-01-02T03:00:00Z', summary: '장중 시황 예시' },
  } })))
  render(<PollProvider defaultInterval={0}><MarketBriefings /></PollProvider>)
  expect(await screen.findByText('장중 시황 예시')).toBeTruthy()
  expect(screen.getAllByText('저장된 브리핑 없음')).toHaveLength(2)
})
