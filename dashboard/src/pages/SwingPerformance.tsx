import { useMemo, useRef, useState } from 'react'
import { useResource } from '../api/client'
import { unavailableReason } from '../api/phaseB'
import type { Presence } from '../api/phaseB'
import { AppLink } from '../components/AppLink'
import { Badge, Empty, MetricGrid, Panel, Pnl, ResourceState, Select, Table } from '../components/ui'
import { feePercent, finite, money, numeric, percent } from '../utils/formatters'
import { labelForCode, reportName } from '../utils/labels'
import type { useRouteQuery } from '../utils/routeQuery'

const tracks = {
  swing: { label: '테마·스윙', horizons: [3, 5, 10], primary: 5, reportKind: 'swing' },
  longterm: { label: '장기 리서치', horizons: [5, 20, 60], primary: 20, reportKind: 'research' },
  legacy: { label: '이전 아카이브', horizons: [5, 20, 60], primary: 20, reportKind: 'performance' },
} as const
const trackChoices = ['swing', 'longterm', 'legacy', 'all'] as const
const statuses = {
  PENDING_HORIZON: '추적 중', COMPLETE: '집계 완료', PENDING_ENTRY: '매수 대기', UNTRADABLE_ENTRY: '거래 불가',
}
const statusChoices = ['all', 'PENDING_HORIZON', 'COMPLETE', 'PENDING_ENTRY', 'UNTRADABLE_ENTRY'] as const
const pageSize = 20

type ItemTrack = keyof typeof tracks
type Track = typeof trackChoices[number]
type Status = keyof typeof statuses
type Amount = string | number | null
type PerformanceRecord = {
  report_id: string; symbol: string; trading_days: number; status: Status
  name?: string | null; signal_at?: string | null; decision?: string | null; strategy?: string | null
  entry_date?: string | null; entry_price?: Amount; exit_date?: string | null; round_trip_cost_bps?: Amount
  latest_close?: Amount; latest_close_date?: string | null; elapsed_trading_days?: number | null
  current_net_return?: Amount; current_gross_return?: Amount; gross_return?: Amount; net_return?: Amount
}
type Item = {
  key: string; track: ItemTrack; report: Report; symbol: string; name?: string | null
  horizons: Map<number, PerformanceRecord>; status: Status; quote: PerformanceRecord
}
type Report = { report_id: string; signal_at?: string | null; timestamp: number; track: ItemTrack }
type SortKey = 'signal' | 'current' | number
type Sort = { key: SortKey; direction: 'ascending' | 'descending' }
const initialSort: Sort = { key: 'signal', direction: 'descending' }

function trackOf(id: string): ItemTrack | undefined {
  if (id.startsWith('SW-')) return 'swing'
  if (id.startsWith('UR-')) return 'longterm'
  if (id.startsWith('R-')) return 'legacy'
}

function ratio(value: unknown) {
  const number = finite(value)
  return number === null ? null : number * 100
}

function currentReturn(record: PerformanceRecord) {
  if (record.entry_date && record.latest_close_date && record.latest_close_date < record.entry_date) return null
  return ratio(record.current_net_return) ?? ratio(record.current_gross_return)
}

function signalTime(id: string, signal?: string | null) {
  const timestamp = signal ? Date.parse(signal) : NaN
  if (Number.isFinite(timestamp)) return timestamp
  const legacy = /^R-(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})Z-/.exec(id)
  return legacy ? Date.parse(`${legacy[1]}-${legacy[2]}-${legacy[3]}T${legacy[4]}:${legacy[5]}:00Z`) : 0
}

function byReportDate(a: Report, b: Report) {
  return b.timestamp - a.timestamp || a.report_id.localeCompare(b.report_id)
}

function pivot(records: PerformanceRecord[]) {
  const reports = new Map<string, Report>()
  const groups = new Map<string, { report: Report; symbol: string; horizons: Map<number, PerformanceRecord> }>()
  for (const record of records) {
    const { report_id, signal_at, symbol, trading_days } = record
    const track = trackOf(report_id)
    if (!track) continue
    let report = reports.get(report_id)
    if (!report) {
      report = { report_id, track, signal_at, timestamp: signalTime(report_id, signal_at) }
      reports.set(report_id, report)
    } else if (!report.signal_at && signal_at) {
      report.signal_at = signal_at
      report.timestamp = signalTime(report_id, signal_at)
    }
    const key = report_id + ':' + symbol
    const group = groups.get(key) ?? { report, symbol, horizons: new Map() }
    group.horizons.set(trading_days, record)
    groups.set(key, group)
  }
  const items: Item[] = Array.from(groups, ([key, group]) => {
    const rows = [...group.horizons.values()]
    const tracking = rows.find(row => row.status === 'PENDING_HORIZON')
    const waiting = rows.find(row => row.status === 'PENDING_ENTRY')
    const blocked = rows.find(row => row.status === 'UNTRADABLE_ENTRY')
    return { ...group, key, track: group.report.track, name: rows.find(row => row.name)?.name,
      status: (tracking ?? waiting ?? blocked ?? rows[0]).status,
      quote: tracking ?? rows.find(row => finite(row.entry_price) !== null) ?? rows[0] }
  })
  return { items, reports: [...reports.values()].sort(byReportDate) }
}

function returnStats(values: (number | null)[]) {
  const valid = values.filter((value): value is number => value !== null)
  return {
    count: valid.length,
    average: valid.length ? valid.reduce((sum, value) => sum + value, 0) / valid.length : null,
    winRate: valid.length ? valid.filter(value => value > 0).length / valid.length * 100 : null,
  }
}

function completedReturn(record?: PerformanceRecord) {
  return record?.status === 'COMPLETE' ? ratio(record.net_return) : null
}

function periodGroups(items: Item[], track: Track, horizons: readonly number[]) {
  const groups = new Map<string, { label: string; records: PerformanceRecord[] }>()
  for (const item of items) {
    for (const record of item.horizons.values()) {
      if (!horizons.includes(record.trading_days)) continue
      const key = JSON.stringify([item.track, record.decision, record.strategy])
      const setup = record.strategy === 'UNAVAILABLE' ? '' : labelForCode(record.strategy, '')
      const decision = labelForCode(record.decision, tracks[item.track].label)
      const group = groups.get(key) ?? {
        label: [track === 'all' && decision !== tracks[item.track].label ? tracks[item.track].label : '', decision, setup].filter(Boolean).join(' · '),
        records: [],
      }
      group.records.push(record)
      groups.set(key, group)
    }
  }
  return groups
}

function PeriodSummary({ items, track, horizons }: { items: Item[]; track: Track; horizons: readonly number[] }) {
  const groups = periodGroups(items, track, horizons)
  const label = '기간별 평균 수익률 · 승률'
  return <Panel title={label}>
    {groups.size ? <div className="performance-summary"><Table label={label} columns={['구분', '평가 기간', '완료 건수', '진행·대기', '평균 순수익률', '승률']}
      numericColumns={[2, 3, 4, 5]}>
      {[...groups].flatMap(([key, group]) => horizons.flatMap(horizon => {
        const records = group.records.filter(record => record.trading_days === horizon)
        if (track === 'all' && !records.length) return []
        const stats = returnStats(records.map(completedReturn))
        const pending = records.filter(row => row.status === 'PENDING_HORIZON' || row.status === 'PENDING_ENTRY').length
        return <tr key={key + horizon}>
          <th scope="row">{group.label}</th><td>{horizon}거래일</td>
          <td>{numeric(stats.count, '건')}</td><td>{numeric(pending, '건')}</td>
          <td><Pnl value={stats.average} format={percent} emptyText="집계 대기" /></td>
          <td>{stats.winRate === null ? <span className="muted">집계 대기</span> : percent(stats.winRate)}</td>
        </tr>
      }))}
    </Table></div> : <Empty>선택한 조건의 기간별 성과가 없습니다.</Empty>}
  </Panel>
}

function reportLink(report: Report, symbol?: string) {
  const params = new URLSearchParams({ report: report.report_id })
  if (symbol && report.track !== 'swing') params.set('symbol', symbol)
  return (report.track === 'swing' ? '/swing?' : '/research?') + params
}

function HorizonReturn({ record }: { record?: PerformanceRecord }) {
  if (!record) return <span className="muted">—</span>
  if (record.status !== 'COMPLETE') return <span className="muted">{statuses[record.status]}</span>
  const gross = ratio(record.gross_return)
  const fee = finite(record.round_trip_cost_bps)
  const details = [gross !== null && '비용 전 ' + percent(gross), fee !== null && '수수료 ' + feePercent(fee),
    record.exit_date && '청산일 ' + record.exit_date].filter(Boolean).join(' · ')
  return <span title={details || undefined}><Pnl value={completedReturn(record)} format={percent} /></span>
}

function trackingRow(item: Item, horizons: readonly number[], reportLabel: string) {
  const { quote, report, name, symbol, status } = item
  const hasEntry = (finite(quote.entry_price) ?? 0) > 0
  return <tr key={item.key}>
    <th scope="row"><AppLink className="action-link performance-symbol" href={reportLink(report, symbol)}>
      {name && name !== symbol ? <><strong>{name}</strong><span className="mono muted">{symbol}</span></> : <strong className="mono">{symbol}</strong>}
    </AppLink></th>
    <td><AppLink className="action-link report-name" href={reportLink(report)}>{reportLabel}</AppLink></td>
    <td>{hasEntry ? <><div>{money(quote.entry_price)}</div><div className="performance-date muted">{quote.entry_date ?? '—'}</div></>
      : <span className="muted">{status === 'PENDING_ENTRY' || status === 'UNTRADABLE_ENTRY' ? statuses[status] : '—'}</span>}</td>
    <td>
      <div>{finite(quote.latest_close) === null ? <span className="muted">—</span> : money(quote.latest_close)}</div>
      {quote.latest_close_date && <div className="performance-date muted">{quote.latest_close_date}</div>}
      <div><Pnl value={currentReturn(quote)} format={percent} emptyText="—" /></div>
      {status === 'PENDING_HORIZON' && quote.elapsed_trading_days != null &&
        <div className="performance-date muted">D+{quote.elapsed_trading_days}거래일</div>}
    </td>
    {horizons.map(days => <td key={days}><HorizonReturn record={item.horizons.get(days)} /></td>)}
    <td><Badge tone={status === 'COMPLETE' ? 'ok' : status === 'UNTRADABLE_ENTRY' ? 'warn' : 'unknown'}>{statuses[status]}</Badge></td>
  </tr>
}

export default function SwingPerformance({ query, updateQuery }: ReturnType<typeof useRouteQuery>) {
  const resource = useResource<Presence & { records?: PerformanceRecord[] }>('/api/performance')
  const { items, reports } = useMemo(() => pivot(resource.data?.records ?? []), [resource.data?.records])
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState<typeof statusChoices[number]>('all')
  const [sort, setSort] = useState<Sort>(initialSort)
  const [page, setPage] = useState(0)
  const table = useRef<HTMLDivElement>(null)
  const reportId = query.get('performance_report') ?? ''
  const requestedTrack = trackChoices.find(value => value === query.get('track'))
  const selectedReportTrack = trackOf(reportId)
  const horizonParam = query.get('horizon') ?? ''
  const requestedHorizon = /^[1-9]\d*$/.test(horizonParam) ? Number(horizonParam) : null
  const track = requestedTrack === 'all' ? 'all' : selectedReportTrack ?? requestedTrack ?? (requestedHorizon ? 'all' : 'swing')

  const trackItems = items.filter(item => track === 'all' || item.track === track)
  const trackReports = reports.filter(report => track === 'all' || report.track === track)
  const reportItems = reportId ? trackItems.filter(item => item.report.report_id === reportId) : trackItems
  const linkedHorizon = requestedHorizon && reportItems.some(item => item.horizons.has(requestedHorizon)) ? requestedHorizon : null
  const term = search.trim().toLocaleLowerCase('ko-KR')
  const matches = reportItems.filter(item => (!linkedHorizon || item.horizons.has(linkedHorizon)) &&
    (!term || item.symbol.includes(term) || item.name?.toLocaleLowerCase('ko-KR').includes(term)))
  const filtered = matches.filter(item => status === 'all' || item.status === status)
  const horizons: readonly number[] = track === 'all'
    ? [...new Set(trackItems.flatMap(item => [...item.horizons.keys()]))].sort((a, b) => a - b) : tracks[track].horizons
  const primary = track === 'all' ? '대표 기간' : tracks[track].primary + '거래일'
  const tracking = filtered.filter(item => item.status === 'PENDING_HORIZON')
  const progress = tracking.length + filtered.filter(item => item.status === 'PENDING_ENTRY').length
  const complete = filtered.filter(item => item.status === 'COMPLETE').length
  const current = returnStats(tracking.map(item => currentReturn(item.quote))).average
  const primaryStats = returnStats(filtered.map(item => completedReturn(item.horizons.get(tracks[item.track].primary))))
  const sortKeys: (SortKey | null)[] = [null, 'signal', null, 'current', ...horizons.map(days =>
    (track === 'all' ? days === 5 || days === 20 : days === tracks[track].primary) ? days : null)]
  const activeSort = sortKeys.includes(sort.key) ? sort : initialSort
  const readSort = (item: Item) => activeSort.key === 'signal' ? (item.report.timestamp || null)
    : activeSort.key === 'current' ? currentReturn(item.quote) : completedReturn(item.horizons.get(activeSort.key))
  const ordered = filtered.sort((a, b) => {
    const left = readSort(a), right = readSort(b)
    if (left === null && right !== null) return 1
    if (right === null && left !== null) return -1
    const diff = (left ?? 0) - (right ?? 0)
    return (activeSort.direction === 'ascending' ? diff : -diff) || byReportDate(a.report, b.report) || a.symbol.localeCompare(b.symbol)
  })
  const pages = Math.max(1, Math.ceil(ordered.length / pageSize))
  const displayedPage = Math.min(page, pages - 1)
  const visible = ordered.slice(displayedPage * pageSize, (displayedPage + 1) * pageSize)
  const hasFilters = Boolean(search || reportId || linkedHorizon || status !== 'all')
  const hasCustomHorizons = track !== 'all' && filtered.some(item => [...item.horizons.keys()].some(days => !horizons.includes(days)))
  const usesStoredFees = filtered.some(item => [...item.horizons.values()].some(row => finite(row.round_trip_cost_bps) !== 30))
  const names = useMemo(() => new Map(reports.map(report => [report.report_id,
    reportName(report, tracks[report.track].reportKind, reports.filter(peer => peer.track === report.track))])), [reports])

  function goToPage(next: number) {
    setPage(next)
    const scroll = table.current?.querySelector('.table-scroll')
    if (scroll) scroll.scrollTop = 0
  }

  function resetFilters() {
    setSearch('')
    setStatus('all')
    updateQuery({ track, performance_report: null, horizon: null })
    goToPage(0)
  }

  if (!resource.data?.present) return <>
    <ResourceState loading={resource.loading} error={resource.error} />
    {resource.data && <Empty>{unavailableReason(resource.data.reason, '저장된 사후 성과를 불러올 수 없습니다.')}</Empty>}
  </>

  const tableLabel = '종목별 수익률 추적'
  return <div className="stack swing-performance">
    <ResourceState loading={false} error={resource.error} />
    <div className="performance-tracks" role="group" aria-label="성과 구분">
      {trackChoices.map(value => {
        const count = value === 'all' ? items.length : items.filter(item => item.track === value).length
        return <button type="button" key={value} aria-pressed={track === value} onClick={() => {
          if (value === track) return
          updateQuery({ track: value, performance_report: null, horizon: null })
          setSort(initialSort)
          goToPage(0)
        }}>{value === 'all' ? '전체' : tracks[value].label} <span>{numeric(count)}</span></button>
      })}
    </div>
    <MetricGrid metrics={[
      { label: '추적 종목', value: numeric(ordered.length, '종목'), detail: `진행 중 ${numeric(progress)} · 완료 ${numeric(complete)}` },
      { label: '현재 추적 평균 수익률', value: <Pnl value={current} format={percent} emptyText={tracking.length ? '종가 대기' : '진행 중 없음'} /> },
      { label: primary + ' 평균', value: <Pnl value={primaryStats.average} format={percent} emptyText="집계 대기" />,
        detail: track === 'all' ? '스윙 5거래일 · 장기·이전 20거래일' : undefined },
      { label: primary + ' 승률', value: primaryStats.winRate === null ? <span className="muted">집계 대기</span> : percent(primaryStats.winRate) },
    ]} />
    <PeriodSummary items={filtered} track={track} horizons={horizons} />
    <Panel title={tableLabel}>
      <div className="toolbar performance-toolbar">
        <label className="performance-search">종목명 또는 코드 검색
          <input type="search" value={search} onChange={event => { setSearch(event.target.value); goToPage(0) }} />
        </label>
        <label>보고서
          <Select value={reportId} onChange={event => {
            updateQuery({ track, performance_report: event.target.value, horizon: null })
            goToPage(0)
          }}>
            <option value="">저장된 전체 보고서</option>
            {reportId && !names.has(reportId) && <option value={reportId}>선택한 보고서</option>}
            {trackReports.map(report => <option key={report.report_id} value={report.report_id}>{names.get(report.report_id)}</option>)}
          </Select>
        </label>
        {hasFilters && <button type="button" onClick={resetFilters}>필터 초기화</button>}
      </div>
      {linkedHorizon && <p className="muted">{linkedHorizon}거래일 평가 기록이 있는 종목</p>}
      <div className="cluster performance-filters" role="group" aria-label="종목 상태 필터">
        {statusChoices.map(value => <button type="button" key={value} aria-pressed={status === value} onClick={() => {
          setStatus(value)
          goToPage(0)
        }}>{value === 'all' ? '전체' : statuses[value]} <span>{numeric(value === 'all' ? matches.length : matches.filter(item => item.status === value).length)}</span></button>)}
      </div>
      {hasCustomHorizons && <div><button type="button" onClick={() => {
        updateQuery({ track: 'all', horizon: null })
        goToPage(0)
      }}>전체 평가 기간 보기</button></div>}
      {visible.length ? <>
        <p className="muted performance-scroll-hint">표를 좌우로 밀면 최근 종가와 기간별 수익률을 볼 수 있습니다.</p>
        <div ref={table} className="performance-results">
          <Table label={tableLabel} columns={['종목', '추천일 · 보고서', '진입일 · 진입가', '최근 종가 · 현재 수익률', ...horizons.map(days => days + '거래일'), '상태']}
            numericColumns={[2, 3, ...horizons.map((_, index) => index + 4)]}
            sort={{ column: sortKeys.indexOf(activeSort.key), direction: activeSort.direction,
              sortableColumns: sortKeys.flatMap((key, index) => key === null ? [] : [index]), onChange: index => {
                const key = sortKeys[index]
                if (key === null) return
                setSort({ key, direction: key === activeSort.key && activeSort.direction === 'descending' ? 'ascending' : 'descending' })
                goToPage(0)
              } }}>
            {visible.map(item => trackingRow(item, horizons, names.get(item.report.report_id) ?? '저장된 보고서'))}
          </Table>
        </div>
        <nav className="performance-pagination" aria-label="종목 추적 페이지">
          <button type="button" disabled={displayedPage === 0} onClick={() => goToPage(displayedPage - 1)}>이전</button>
          <span role="status">{displayedPage + 1} / {pages} 페이지 (총 {numeric(ordered.length, '건')})</span>
          <button type="button" disabled={displayedPage === pages - 1} onClick={() => goToPage(displayedPage + 1)}>다음</button>
        </nav>
      </> : <div className="stack performance-empty" role="group" aria-label="종목 검색 결과">
        <Empty>{hasFilters ? '조건에 맞는 종목이 없습니다.' : '이 구분에 저장된 추적 종목이 없습니다.'}</Empty>
        <button type="button" onClick={resetFilters}>필터 초기화</button>
      </div>}
      <details className="performance-method">
        <summary>수익률 계산 기준 보기</summary>
        <p className="muted">추천 다음 거래일 시가로 진입하고 각 거래일 종가로 청산한 가상 수익률입니다. {usesStoredFees
          ? '순수익률에는 저장된 왕복 수수료가 반영됩니다. 기본 수수료는 0.30%이며 세금은 별도입니다.'
          : '모든 순수익률은 왕복 수수료 0.30%를 차감하며 세금은 별도입니다.'} 진행 중 항목의 현재 수익률은 최신 KRX 종가 기준입니다. 가상 검증 데이터는 검증용 종가를 사용합니다.</p>
      </details>
    </Panel>
  </div>
}
