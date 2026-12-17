import { memo, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode, MouseEvent, KeyboardEvent } from 'react'
import { compactWonAxis, finite, kst, money, percent } from '../utils/formatters'
import { Empty, Pnl, Table } from './ui'

export type ChartPoint = { time: string; equity: number | null; drawdown?: number | null; risk?: string | null; omitted?: boolean }
export type ChartFill = { time: string; label: string; side: string }
type CostSeries = { bps: 10 | 30 | 60; points: ChartPoint[] }
type Plot = { top: number; bottom: number; min: number; max: number; ticks?: number[] }
type PointCoordinate = { x: number; y: number; value: number }

const DEFAULT_WIDTH = 720
const AXIS_GUTTER = 76
const END_PADDING = 20

function usePlotWidth() {
  const figure = useRef<HTMLElement>(null)
  const [width, setWidth] = useState(DEFAULT_WIDTH)
  useEffect(() => {
    const element = figure.current
    if (!element || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(([entry]) => {
      setWidth(Math.max(240, Math.round(entry.contentRect.width)))
    })
    observer.observe(element)
    return () => observer.disconnect()
  }, [])
  return { figure, width }
}
const dashes = { 10: undefined, 30: '8 5', 60: '2 5' } as const
function observationTime(value: string) {
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : kst(value, true)
}

function shortTime(time: number, daily: boolean) {
  const stamp = kst(new Date(time).toISOString())
  return daily ? stamp.slice(3, 8).replace('.', '/') : stamp.slice(9)
}

function chronological<T extends { time: string }>(rows: T[]) {
  return rows.filter(row => Number.isFinite(Date.parse(row.time)))
    .sort((a, b) => Date.parse(a.time) - Date.parse(b.time))
}

function values<T extends { time: string }>(rows: T[], getValue: (row: T) => number | null | undefined) {
  return rows.flatMap(row => {
    const value = getValue(row)
    return value != null && Number.isFinite(value) ? [value] : []
  })
}

function bounds(items: number[], min = 0, max = 0) {
  if (items.length) {
    min = items.reduce((extreme, item) => Math.min(extreme, item), Infinity)
    max = items.reduce((extreme, item) => Math.max(extreme, item), -Infinity)
  }
  const padding = (max - min || Math.abs(max) || 1) * (min === max ? 0.025 : 0.08)
  return { min: min - padding, max: max + padding }
}

function domain(rows: { time: string }[], width: number) {
  const timestamps = rows.map(row => Date.parse(row.time)).filter(Number.isFinite)
  if (!timestamps.length) return null
  const first = timestamps.reduce((a, b) => Math.min(a, b), Infinity)
  const last = timestamps.reduce((a, b) => Math.max(a, b), -Infinity)
  const end = width - END_PADDING
  return {
    first, last, daily: shortTime(first, true) !== shortTime(last, true) || last - first >= 86_400_000,
    x: (time: string | number) => {
      if (first === last) return (AXIS_GUTTER + end) / 2
      const instant = typeof time === 'string' ? Date.parse(time) : time
      return AXIS_GUTTER + (instant - first) / (last - first) * (end - AXIS_GUTTER)
    },
  }
}

function yValue(value: number, plot: Plot) {
  return plot.bottom - (value - plot.min) / (plot.max - plot.min) * (plot.bottom - plot.top)
}

const SegmentedLine = memo(function SegmentedLine({ points, x, field, plot, className, dash }: {
  points: ChartPoint[]; x: (time: string) => number; field: 'equity' | 'drawdown'
  plot: Plot; className: string; dash?: string
}) {
  const segments: PointCoordinate[][] = []
  let current: PointCoordinate[] | null = null
  for (const point of points) {
    const value = point[field]
    if (value == null || !Number.isFinite(value)) {
      current = null
      continue
    }
    if (!current) {
      current = []
      segments.push(current)
    }
    current.push({ x: x(point.time), y: yValue(value, plot), value })
  }
  return <>{segments.map((segment, index) => {
    const first = segment[0]
    if (segment.length === 1) return <circle key={index} className={className} data-segment=""
      cx={first.x} cy={first.y} r="2.5" strokeDasharray={dash} />
    const path = segment.map(({ x, y }, i) => (i === 0 ? 'M' : 'L') + x + ',' + y).join(' ')
    return <path key={index} className={className} data-segment="" strokeDasharray={dash} d={path} />
  })}</>
})

function Axis({ plot, format, title, width }: { plot: Plot; format: (n: number) => string; title: string; width: number }) {
  return <g aria-hidden="true">
    {title && <text className="chart-axis-title" x={AXIS_GUTTER} y={plot.top - 10}>{title}</text>}
    {(plot.ticks ?? [plot.min, (plot.min + plot.max) / 2, plot.max]).map(value => {
      const y = yValue(value, plot)
      return <g key={value}>
        <line className="chart-gridline" x1={AXIS_GUTTER} y1={y} x2={width - END_PADDING} y2={y} />
        <text className="chart-axis-text" x={AXIS_GUTTER - 8} y={y + 4} textAnchor="end">{format(value)}</text>
      </g>
    })}
  </g>
}

function TimeAxis({ first, last, x, y, daily }: NonNullable<ReturnType<typeof domain>> & { y: number }) {
  const middle = first + (last - first) / 2
  const labels = [first, middle, last].map(at => shortTime(at, daily))
  const moments = labels[0] === labels[2] ? [first] : x(last) - x(first) < 300 || new Set(labels).size < 3
    ? [first, last] : [first, middle, last]
  return <g aria-hidden="true">
    {moments.map((at, index) => <text key={at} className="chart-axis-text" x={x(at)} y={y}
      textAnchor={moments.length === 1 ? 'middle' : index === 0 ? 'start' : index === moments.length - 1 ? 'end' : 'middle'}>
      {shortTime(at, daily)}
    </text>)}
  </g>
}

// Place 3–5 grid lines on round values, including exactly zero for return curves.
function tickPlot(items: number[], top: number, bottom: number, minimumStep: number) {
  const { min, max } = bounds(items)
  const target = Math.max(minimumStep, (max - min) / 4)
  const magnitude = 10 ** Math.floor(Math.log10(target))
  const step = ([1, 2, 5, 10].find(n => n * magnitude >= target) ?? 10) * magnitude
  const first = Math.floor(min / step)
  const last = Math.ceil(max / step)
  const ticks = Array.from({ length: last - first + 1 }, (_, i) => (first + i) * step)
  return { min: ticks[0], max: ticks[ticks.length - 1], top, bottom, ticks }
}

function wonPlot(items: number[], top: number, bottom: number) {
  const plot = tickPlot(items, top, bottom, 1)
  const format = plot.ticks[1] - plot.min >= 10_000 ? compactWonAxis : (n: number) => n.toLocaleString('ko-KR')
  return { ...plot, format }
}

function useCursor(rows: ChartPoint[], width: number) {
  const [selected, select] = useState<string | null>(null)
  const index = useMemo(() => new Map(rows.map((point, i) => [point.time, i])), [rows])
  const active = selected === null ? rows.length - 1 : index.get(selected) ?? rows.length - 1
  const times = useMemo(() => rows.map(row => Date.parse(row.time)), [rows])
  function handlers(axis: NonNullable<ReturnType<typeof domain>>, onMove?: () => void) {
    function pick(event: MouseEvent<SVGSVGElement>) {
      const box = event.currentTarget.getBoundingClientRect()
      if (!box.width || !rows.length || (event.target as Element).closest('.chart-marker')) return
      const position = (event.clientX - box.left) * width / box.width
      const ratio = (position - AXIS_GUTTER) / (width - END_PADDING - AXIS_GUTTER)
      const target = axis.first + ratio * (axis.last - axis.first)
      let left = 0, right = times.length - 1
      while (left < right) {
        const middle = Math.floor((left + right) / 2)
        if (times[middle] < target) left = middle + 1
        else right = middle
      }
      if (left && target - times[left - 1] < times[left] - target) left--
      onMove?.()
      select(rows[left].time)
    }
    function move(event: KeyboardEvent<SVGSVGElement>) {
      if (event.target !== event.currentTarget || !rows.length) return
      const keys: Record<string, number> = { ArrowRight: active + 1, ArrowLeft: active - 1, Home: 0, End: rows.length - 1 }
      if (!Object.hasOwn(keys, event.key)) return
      event.preventDefault()
      onMove?.()
      select(rows[Math.max(0, Math.min(rows.length - 1, keys[event.key]))].time)
    }
    return { tabIndex: 0, onPointerMove: pick, onPointerDown: pick, onClick: pick, onKeyDown: move }
  }
  return { point: rows[active], handlers, select }
}

function Crosshair({ x, plot, value, bottom = plot.bottom }: {
  x: number; plot: Plot; value: number | null; bottom?: number
}) {
  const y = value === null ? null : yValue(value, plot)
  return <g className="chart-crosshair" aria-hidden="true" pointerEvents="none">
    <line x1={x} x2={x} y1={plot.top} y2={bottom} />
    {y !== null && <>
      <line x1={AXIS_GUTTER} x2={x} y1={y} y2={y} />
      <circle cx={x} cy={y} r={4} />
    </>}
  </g>
}

function groupFills(fills: ChartFill[]) {
  const groups = new Map<number, ChartFill[]>()
  for (const fill of fills) {
    const time = Date.parse(fill.time)
    const group = groups.get(time)
    if (group) group.push(fill)
    else groups.set(time, [fill])
  }
  return [...groups].map(([time, rows]) => {
    const buys = rows.filter(fill => fill.side === 'BUY').length
    const sells = rows.length - buys
    const summary = [buys && '매수 ' + buys, sells && '매도 ' + sells].filter(Boolean).join(' · ')
    const description = [observationTime(rows[0].time), summary,
      ...rows.map(fill => buys && sells ? (fill.side === 'BUY' ? '매수 ' : '매도 ') + fill.label : fill.label)].join(' · ')
    return { time, summary, description, buys, sells }
  })
}

const RiskBands = memo(function RiskBands({ points, x, plot, last }: {
  points: ChartPoint[]; x: (time: string | number) => number; plot: Plot; last: number
}) {
  return <>{points.map((point, index) => {
    if (!point.risk) return null
    const from = x(point.time)
    const to = points[index + 1] ? x(points[index + 1].time) : x(last)
    return <rect key={index} className="chart-risk" x={from} y={plot.top}
      width={Math.max(2, to - from)} height={plot.bottom - plot.top}><title>{point.risk}</title></rect>
  })}</>
})

function ChartData({ label, count, children }: {
  label: string; count: number; children: (start: number, end: number) => ReactNode
}) {
  const [open, setOpen] = useState(false)
  const [requestedPage, setPage] = useState(0)
  const pageSize = 200
  const pages = Math.max(1, Math.ceil(count / pageSize))
  const page = Math.min(requestedPage, pages - 1)
  return <details className="chart-data" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{label}</summary>
    {open && <>
      {children(page * pageSize, (page + 1) * pageSize)}
      {pages > 1 && <div className="cluster">
        <button disabled={page === 0} onClick={() => setPage(page - 1)}>이전</button>
        <span className="mono" aria-live="polite">{page + 1} / {pages}페이지</span>
        <button disabled={page === pages - 1} onClick={() => setPage(page + 1)}>다음</button>
      </div>}
    </>}
  </details>
}

export function EquityDrawdownChart({ points, fills = [], label }: {
  points: ChartPoint[]; fills?: ChartFill[]; label: string
}) {
  const ordered = useMemo(() => chronological(points), [points])
  const keyedFills = useMemo(() => chronological(fills), [fills])
  const groups = useMemo(() => groupFills(keyedFills), [keyedFills])
  const [focus, setFocus] = useState<number | null>(null)
  const { figure, width } = usePlotWidth()
  const cursor = useCursor(ordered, width)
  const current = cursor.point
  const timeDomain = useMemo(() => domain([...ordered, ...keyedFills], width), [ordered, keyedFills, width])
  const { risk, high, low, plotted, hasGap, omitted, hasMarks } = useMemo(() => {
    const marks = values(ordered, point => point.equity)
    const drawdowns = values(ordered, point => point.drawdown)
    const min = drawdowns.reduce((a, b) => Math.min(a, b), 0)
    const max = drawdowns.reduce((a, b) => Math.max(a, b), 0)
    return {
      risk: ordered.some(point => point.risk),
      high: wonPlot(marks, 32, 160),
      low: { min: min === 0 ? -1 : min, max, top: 201, bottom: 266 },
      plotted: new Map(ordered.map(point => [Date.parse(point.time), point])),
      hasGap: ordered.some(point => point.equity == null && !point.omitted),
      omitted: ordered.some(point => point.omitted),
      hasMarks: marks.length > 0,
    }
  }, [ordered])
  if (!timeDomain) return <figure ref={figure}><Empty>표시할 자산 평가 시점이 없습니다.</Empty></figure>
  if (ordered.length === 1) return <figure ref={figure} className="chart-single" aria-label={label}>
    <figcaption>{observationTime(current.time)} · 평가자산 {money(current.equity)} · 낙폭 {percent(current.drawdown)}
      {current.risk && ' · ' + current.risk}</figcaption>
    {groups.map(group => <p key={group.time}>{group.description}</p>)}
  </figure>
  return <figure ref={figure} className="chart stack">
    <figcaption className="cluster chart-caption">
      <span className="legend"><i className="legend-line legend-equity" />평가자산</span>
      <span className="legend"><i className="legend-line legend-drawdown" />고점 대비 낙폭</span>
      {keyedFills.some(fill => fill.side === 'BUY') && <span className="legend"><i className="legend-buy" />모의 매수</span>}
      {keyedFills.some(fill => fill.side === 'SELL') && <span className="legend"><i className="legend-sell" />모의 매도</span>}
      {risk && <span className="legend"><i className="legend-risk" />위험 제한 구간</span>}
    </figcaption>
    {hasGap &&
      <p className="muted">평가 누락 구간은 선을 연결하지 않습니다.</p>}
    {omitted &&
      <p className="muted">원장에서 보관 범위를 넘겨 생략한 구간은 선을 연결하지 않습니다.</p>}
    {!hasMarks && <p className="muted">확인 가능한 평가자산이 없습니다.</p>}
    {current && <div className="chart-readout" aria-live="polite">
      <span>{timeDomain.daily ? kst(current.time).slice(0, 8) : kst(current.time, true)}</span>
      <strong>{money(current.equity)}</strong><span>낙폭 {percent(current.drawdown)}</span>
      {current.risk && <span>{current.risk}</span>}
    </div>}
    <svg className="plot" viewBox={'0 0 ' + width + ' 296'} role="group" aria-label={label}
      {...cursor.handlers(timeDomain, () => setFocus(null))}>
      <RiskBands points={ordered} x={timeDomain.x} plot={high} last={timeDomain.last} />
      <Axis plot={high} format={high.format} title="평가자산 (원)" width={width} />
      <Axis plot={low} format={value => percent(Number(value.toFixed(2)))} title="고점 대비 낙폭 (%)" width={width} />
      <SegmentedLine points={ordered} x={timeDomain.x} field="equity" plot={high} className="chart-equity" />
      <SegmentedLine points={ordered} x={timeDomain.x} field="drawdown" plot={low} className="chart-drawdown" />
      {current && <Crosshair x={timeDomain.x(current.time)} plot={high} value={current.equity} bottom={low.bottom} />}
      {groups.map(({ time, summary, description, buys, sells }) => {
        const x = timeDomain.x(time)
        const value = plotted.get(time)?.equity
        const y = value == null ? high.bottom + 10 : yValue(value, high)
        const show = () => {
          setFocus(time)
          const point = plotted.get(time)
          if (point) cursor.select(point.time)
        }
        return <g key={time} tabIndex={0} role="button" aria-label={description} className="chart-marker"
          onFocus={show} onMouseEnter={show} onPointerDown={show} onClick={show}
          onKeyDown={event => {
            if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); show() }
          }}>
          <circle className="chart-hit" cx={x} cy={y} r={14} fill="transparent" pointerEvents="all" aria-hidden="true" />
          {buys > 0 && <path className="chart-fill-buy" d={'M' + (x - 6) + ' ' + (y + (sells ? 12 : 6)) + 'l6,-11 6,11Z'} />}
          {sells > 0 && <path className="chart-fill-sell" d={'M' + (x - 6) + ' ' + (y - (buys ? 12 : 6)) + 'l6,11 6,-11Z'} />}
          {buys + sells > 1 && <text className="chart-group-label" x={x} y={y < high.top + 22 ? y + 25 : y - 15}
            textAnchor={x > width / 2 ? 'end' : 'start'}>{summary}</text>}
        </g>
      })}
      <TimeAxis {...timeDomain} y={287} />
    </svg>
    {keyedFills.length > 0 && <p className="muted chart-focus" aria-live="polite">
      {groups.find(group => group.time === focus)?.description ?? '체결 표식을 선택하면 종목과 시각을 볼 수 있습니다.'}
    </p>}
    <ChartData label="차트 데이터 보기" count={ordered.length}>{(start, end) =>
      <Table label={label + ' 데이터'} columns={['평가 시각', '평가자산', '고점 대비 낙폭', '위험 상태']}>
        {ordered.slice(start, end).map((point, index) => <tr key={index}>
          <td>{observationTime(point.time)}</td><td className="mono">{point.omitted ? '보관 범위 생략' : money(point.equity)}</td>
          <td className="mono"><Pnl value={point.equity === null ? null : point.drawdown} format={percent} /></td>
          <td>{point.risk ?? '잠금 표시 없음'}</td>
        </tr>)}
      </Table>}
    </ChartData>
    {keyedFills.length > 0 && <ChartData label="체결 표식 데이터 보기" count={keyedFills.length}>{(start, end) =>
      <Table label={label + ' 체결 표식'} columns={['체결 시각', '내용']}>
        {keyedFills.slice(start, end).map((fill, index) => <tr key={index}><td>{observationTime(fill.time)}</td><td>{fill.side === 'BUY' ? '매수' : '매도'} · {fill.label}</td></tr>)}
      </Table>}
    </ChartData>}
  </figure>
}

export function CostComparisonChart({ series }: { series: CostSeries[] }) {
  const ordered = useMemo(() => series.map(item => ({ ...item, points: chronological(item.points) })), [series])
  const rows = useMemo(() => ordered.flatMap(item =>
    item.points.map(point => ({ ...point, bps: item.bps }))), [ordered])
  const { figure, width } = usePlotWidth()
  const costs = useMemo(() => ordered.map(item => ({
    bps: item.bps, marks: new Map(item.points.map(point => [Date.parse(point.time), point.equity])),
  })), [ordered])
  const moments = useMemo(() => chronological([...new Map(ordered.flatMap(item =>
    item.points.map(point => [Date.parse(point.time), point] as const))).values()]), [ordered])
  const cursor = useCursor(moments, width)
  const timeDomain = useMemo(() => domain(rows, width), [rows, width])
  const plot = useMemo(() => wonPlot(values(rows, point => point.equity), 28, 188), [rows])
  if (!timeDomain) return <figure ref={figure}><Empty>비교할 비용별 자산 평가가 없습니다.</Empty></figure>
  return <figure ref={figure} className="chart stack">
    <figcaption className="cluster chart-caption">{ordered.map(item =>
      <span className="legend" key={item.bps}><i className={'legend-line legend-cost-' + item.bps} />{item.bps}bps</span>)}</figcaption>
    {rows.some(point => point.equity == null) && <p className="muted">평가 누락 구간은 표시하지 않습니다.</p>}
    <div className="chart-readout" aria-live="polite">
      <span>{observationTime(cursor.point.time)}</span>
      {costs.map(item => <span key={item.bps}>{item.bps}bps {money(item.marks.get(Date.parse(cursor.point.time)))}</span>)}
    </div>
    {moments.length > 1 && <svg className="plot" viewBox={'0 0 ' + width + ' 219'} role="group"
      aria-label="10·30·60bps 비용 비교 자산 추이" {...cursor.handlers(timeDomain)}>
      <Axis plot={plot} format={plot.format} title="평가자산 (원)" width={width} />
      {ordered.map(item => <SegmentedLine key={item.bps} points={item.points} x={timeDomain.x} field="equity"
        plot={plot} className={'chart-cost-' + item.bps} dash={dashes[item.bps]} />)}
      <Crosshair x={timeDomain.x(cursor.point.time)} plot={plot} value={cursor.point.equity} />
      <TimeAxis {...timeDomain} y={210} />
    </svg>}
    <ChartData label="비용별 차트 데이터 보기" count={rows.length}>{(start, end) =>
      <Table label="비용별 자산 데이터" columns={['왕복 비용', '평가 시각', '평가자산']}>
        {rows.slice(start, end).map((point, index) => <tr key={index}>
          <td>{point.bps}bps</td><td>{observationTime(point.time)}</td><td className="mono">{money(point.equity)}</td>
        </tr>)}
      </Table>}
    </ChartData>
  </figure>
}

export type SwingDailyPoint = {
  trade_date: string
  close: number | string | null
  net_return: number | string | null
}

type SwingCurveProps = {
  curve?: readonly SwingDailyPoint[]
  daily_curve?: readonly SwingDailyPoint[]
  evaluationDate?: string | null
  label?: string
}

export function SwingDailyCurveChart({ curve, daily_curve, evaluationDate, label = '일별 순수익률' }: SwingCurveProps) {
  const rows = useMemo(() => chronological((curve ?? daily_curve ?? []).map(row => {
    const ratio = finite(row.net_return)
    return { time: row.trade_date, close: finite(row.close), equity: ratio === null ? null : ratio * 100 }
  })), [curve, daily_curve])
  const { figure, width } = usePlotWidth()
  const cursor = useCursor(rows, width)
  const axis = domain(rows, width)
  const rates = values(rows, point => point.equity)
  if (!axis || !rates.length) return <figure ref={figure}><Empty>진입 후 평가 가능한 종가가 아직 없습니다.</Empty></figure>
  const current = rows.find(row => row.time === cursor.point.time)!
  const plot = tickPlot([0, ...rates], 32, 174, 0.01)
  const at = evaluationDate ? Date.parse(evaluationDate) : NaN
  const evaluated = rows.find(row => Date.parse(row.time) === at)
  const future = rows.findIndex(row => Date.parse(row.time) > at)
  const solid = future < 0 ? rows : rows.slice(0, future)
  const extension = future < 0 ? [] : rows.slice(evaluated ? future - 1 : future)
  const zero = yValue(0, plot)
  return <figure ref={figure} className="chart stack" aria-label={label}>
    <figcaption className="chart-readout" aria-live="polite">
      <span>{current.time}</span><strong>{label} <Pnl value={current.equity} format={percent} /></strong>
      <span>종가 {money(current.close)}</span>
    </figcaption>
    {rows.length > 1 && <svg className="plot" role="group" aria-label={label + ' 추이'}
      viewBox={'0 0 ' + width + ' 206'} {...cursor.handlers(axis)}>
      <Axis plot={plot} format={percent} title="" width={width} />
      <line className="chart-zero" x1={AXIS_GUTTER} x2={width - END_PADDING} y1={zero} y2={zero} />
      <SegmentedLine points={solid} x={axis.x} field="equity" plot={plot} className="chart-equity" />
      <SegmentedLine points={extension} x={axis.x} field="equity" plot={plot} className="chart-equity chart-extension" dash="5 5" />
      {evaluated && <g className="chart-evaluation">
        <line x1={axis.x(at)} x2={axis.x(at)} y1={plot.top} y2={plot.bottom} />
        {evaluated.equity !== null && <circle cx={axis.x(at)} cy={yValue(evaluated.equity, plot)} r={5} />}
        <text x={axis.x(at)} y={19} textAnchor={axis.x(at) > width / 2 ? 'end' : 'start'}>평가일</text>
      </g>}
      <Crosshair x={axis.x(current.time)} plot={plot} value={current.equity} />
      <TimeAxis {...axis} y={197} />
    </svg>}
    <div className="chart-caption cluster">
      <span>기준선 0%</span>
      {evaluationDate && <span>평가일 {evaluationDate}{!evaluated || evaluated.equity === null ? ' · 종가 미확인' : ''}</span>}
      {extension.length > 0 && <span>점선은 평가 후 계속 보유한 경우</span>}
    </div>
    <ChartData label="날짜별 수익률 보기" count={rows.length}>{(start, end) =>
      <Table label={label + ' 데이터'} columns={['거래일', '종가', '순수익률']} numericColumns={[1, 2]} stickyFirstColumn>
        {rows.slice(start, end).map(row => <tr key={row.time}>
          <th scope="row">{row.time}{row === evaluated && ' · 평가일'}</th>
          <td>{money(row.close)}</td><td><Pnl value={row.equity} format={percent} /></td>
        </tr>)}
      </Table>}
    </ChartData>
  </figure>
}
