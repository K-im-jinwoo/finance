import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { CostComparisonChart, EquityDrawdownChart, SwingDailyCurveChart } from '../components/Charts'

import { CandlestickChart } from '../components/CandlestickChart'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const points = [
  { time: '2026-11-25T09:00:00+09:00', equity: 100, drawdown: 0 },
  { time: '2026-11-25T09:01:00+09:00', equity: null, drawdown: null },
  { time: '2026-11-25T09:02:00+09:00', equity: 98, drawdown: -2 },
]

it('splits missing marks and exposes fills and keyboard data without inline styles', () => {
  const { container } = render(<EquityDrawdownChart label="테스트 자산" points={points}
    fills={[{ time: points[1].time, label: '005930 가상 매수', side: 'BUY' }]} />)
  expect(container.querySelectorAll('.chart-equity[data-segment]')).toHaveLength(2)
  expect(container.querySelector('.chart-fill-buy')).not.toBeNull()
  const hit = container.querySelector('.chart-marker > circle.chart-hit')
  expect(hit?.getAttribute('r')).toBe('14')
  expect(hit?.getAttribute('fill')).toBe('transparent')
  expect(hit?.getAttribute('pointer-events')).toBe('all')
  fireEvent.mouseEnter(hit!)
  expect(container.querySelector('.chart-focus')?.textContent).toContain('005930 가상 매수')
  expect(container.querySelector('style, [style]')).toBeNull()
  const details = screen.getByText('차트 데이터 보기').closest('details')!
  expect(screen.queryByRole('table', { name: '테스트 자산 데이터' })).toBeNull()
  details.open = true
  fireEvent(details, new Event('toggle'))
  expect(screen.getByRole('table', { name: '테스트 자산 데이터' }).textContent).toContain('확인 불가')
})

it('uses different stroke patterns for the three cost assumptions', () => {
  const { container } = render(<CostComparisonChart series={[
    { bps: 10, points }, { bps: 30, points }, { bps: 60, points },
  ]} />)
  expect(container.querySelector('.chart-cost-10')?.getAttribute('stroke-dasharray')).toBeNull()
  expect(container.querySelector('.chart-cost-30')?.getAttribute('stroke-dasharray')).toBe('8 5')
  expect(container.querySelector('.chart-cost-60')?.getAttribute('stroke-dasharray')).toBe('2 5')
})

it('groups simultaneous fills and exposes all names by hover, click and focus', () => {
  const daily = [
    { time: '2026-11-30T15:30:00+09:00', equity: 10000000, drawdown: 0 },
    { time: '2026-12-01T15:30:00+09:00', equity: 10400000, drawdown: 0 },
  ]
  const names = ['한빛', '대양', '미래']
  const { container } = render(<EquityDrawdownChart label="장기" points={daily}
    fills={names.map(label => ({ label, side: 'BUY', time: daily[0].time }))} />)
  const marker = screen.getByRole('button', { name: /매수 3/ })
  expect(container.querySelectorAll('.chart-marker')).toHaveLength(1)
  expect(marker.textContent).toContain('매수 3')
  for (const trigger of [fireEvent.mouseEnter, fireEvent.click, fireEvent.focus]) {
    trigger(marker)
    for (const name of names) expect(container.querySelector('.chart-focus')?.textContent).toContain(name)
  }
  expect(screen.getByText('11/30')).toBeTruthy()
  expect(container.querySelector('.chart-readout')?.textContent).toContain('10,000,000원')
  fireEvent.keyDown(screen.getByRole('group', { name: '장기' }), { key: 'End' })
  expect(container.querySelector('.chart-readout')?.textContent).toContain('10,400,000원')
})

it('shows only one observation as a line of text and separates intraday clock labels', () => {
  const { container, rerender } = render(<EquityDrawdownChart label="당일" points={points.slice(0, 1)} />)
  expect(container.querySelector('svg')).toBeNull()
  expect(container.textContent).toContain('평가자산 100원')
  rerender(<EquityDrawdownChart label="당일" points={points} />)
  expect(screen.getByText('09:00')).toBeTruthy()
  expect(screen.getByText('09:02')).toBeTruthy()
})

it('shows daily returns as percentages and continues beyond the evaluation date with a dashed line', () => {
  const curve = [
    { trade_date: '2026-11-20', close: '101', net_return: '-0.003' },
    { trade_date: '2026-11-23', close: '110', net_return: '0.097' },
    { trade_date: '2026-11-24', close: '106', net_return: '0.057' },
  ]
  const { container, rerender } = render(<SwingDailyCurveChart curve={curve} evaluationDate="2026-11-23" />)
  expect(container.querySelector('.chart-zero')).toBeTruthy()
  expect(container.querySelector('.chart-evaluation circle')).toBeTruthy()
  expect(container.querySelector('path.chart-extension')?.getAttribute('stroke-dasharray')).toBe('5 5')
  const chart = screen.getByRole('group', { name: '일별 순수익률 추이' })
  fireEvent.keyDown(chart, { key: 'ArrowLeft' })
  expect(container.querySelector('figcaption')?.textContent).toContain('+9.7%')
  vi.spyOn(chart, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 720, 206))
  fireEvent.click(chart, { clientX: 76 })
  expect(container.querySelector('figcaption')?.textContent).toContain('-0.3%')
  rerender(<SwingDailyCurveChart daily_curve={curve.slice(0, 2)} evaluationDate="2026-11-23" />)
  expect(container.querySelector('.chart-extension')).toBeNull()
  rerender(<SwingDailyCurveChart curve={[]} />)
  expect(container.querySelector('.plot')).toBeNull()
})

const bars = Array.from({ length: 120 }, (_, i) => ({
  date: new Date(Date.UTC(2026, 0, 1 + i)).toISOString().slice(0, 10),
  open: 100, high: 250, low: 90, close: 101 + i, volume: 100,
  sma5: 110, sma20: 108, sma60: 105, sma120: 100, atr14: 15, rsi14: 50,
}))

it.each([[390, 60], [640, 120]])('selects a readable default at %ipx and navigates candle windows', (width, count) => {
  vi.stubGlobal('innerWidth', width)
  const { container } = render(<CandlestickChart bars={bars} />)
  expect(container.querySelectorAll('.research-candle')).toHaveLength(count)
  expect(container.querySelector('.research-chart-sma-5')).toBeNull()
  expect(container.querySelector('.research-chart-sma-120')).toBeNull()
  expect(container.querySelector('.research-chart-sma-20')).toBeTruthy()
  expect(container.querySelector('.research-chart-sma-60')).toBeTruthy()
  expect(container.querySelector('.research-chart-atr')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '변동폭·상대강도' }))
  expect(container.querySelector('.research-chart-rsi')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '20일' }))
  expect(container.querySelectorAll('.research-candle')).toHaveLength(20)
  const day = screen.getByRole('slider', { name: '차트 거래일' })
  fireEvent.click(screen.getByText('이전'))
  expect(day.getAttribute('aria-valuetext')).toBe(bars[99].date)
  expect(screen.getByText('최신 종가 220원')).toBeTruthy()
  expect(screen.getByText('선택일 ' + bars[99].date)).toBeTruthy()
  fireEvent.click(screen.getByText('다음'))
  expect(day.getAttribute('aria-valuetext')).toBe(bars[119].date)
  fireEvent.click(screen.getByText('이전'))
  fireEvent.click(screen.getByText('최신'))
  expect(day.getAttribute('aria-valuetext')).toBe(bars[119].date)
})
