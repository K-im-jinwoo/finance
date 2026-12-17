import { useEffect, useRef } from 'react'
import { useResource } from '../api/client'
import { unavailableReason } from '../api/phaseB'
import type { Presence, ReportList } from '../api/phaseB'
import { AppLink } from '../components/AppLink'
import { Badge, Empty, Pnl, ResourceState, Skeleton, SummaryMoney, Select } from '../components/ui'
import { compactMultiple, finite, kst, numeric, percent } from '../utils/formatters'
import { evidenceLabel, labelForCode, reportTitle } from '../utils/labels'
import { useRouteQuery } from '../utils/routeQuery'
import SwingPerformance from './SwingPerformance'

const categories: Record<string, string> = {
  CONTRACT: '수주·계약', EARNINGS: '실적', POLICY: '정책', APPROVAL: '인허가', THEME: '사업·테마',
}

type Article = { category: string; title?: string; url?: string; excerpt?: string; published_at?: string }
type Candidate = {
  symbol: string; name?: string
  turnover?: string | number; turnover_multiple?: string | number; close?: string | number
  strategy_tracks?: string[]; flow_3d_multiple?: string | number; return_20d?: string | number
  return_5d?: string | number; price?: { strategy?: string }
  hermes_duration?: string | null; hermes_evidence_index?: number | null; news_evidence?: Article[]
}
type Breadth = { above_sma20: number; total: number; ratio_pct: string | number; regime?: string }
type SwingTrack = { id: string; label?: string; description?: string; candidates: Candidate[] }
export type SwingReport = {
  report_id: string; as_of?: string; price_session?: string; mode?: string; status?: string
  candidates?: Candidate[]; tracks?: SwingTrack[]; market_breadth?: Breadth
  news_checked_count?: number; news_unchecked_count?: number
}
const durationText: Record<string, string> = { ONE_OFF: '일시적일 수 있음', POTENTIALLY_PERSISTENT: '영향 지속 가능' }

export function MarketBreadth({ value }: { value?: Breadth }) {
  const pct = finite(value?.ratio_pct)
  if (!value || !value.total || pct === null) return <p className="muted">시장 자료 없음</p>
  const weak = pct < 45
  // Keep the side of the threshold visible even for a value such as 44.99%.
  const digits = weak && pct >= 44.95 ? 2 : 1
  const display = weak && Number(pct.toFixed(digits)) >= 45 ? '45.0% 미만' : pct.toFixed(digits) + '%'
  return <div className="cluster">
    <span>시장 상태 · 20일선 위 {display} ({numeric(value.above_sma20)}/{numeric(value.total)})</span>
    <Badge tone={weak ? 'warn' : 'ok'}>{weak ? '약세 주의' : '강세'}</Badge>
  </div>
}

export function uniqueCandidates(report: SwingReport) {
  const candidates = report.tracks?.length ? report.tracks.flatMap(track => track.candidates.slice(0, 3)) : report.candidates ?? []
  return new Set(candidates.map(candidate => candidate.symbol)).size
}

function ratio(value: unknown) {
  const number = finite(value)
  return number === null ? null : number * 100
}

function safeArticleLink(value?: string) {
  if (!value) return null
  try {
    const url = new URL(value)
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null
  } catch {
    return null
  }
}

function SwingCandidates({ report, track, category, symbol }: {
  report: SwingReport; track?: SwingTrack; category: string; symbol: string | null
}) {
  const rows = track ? track.candidates.slice(0, 3) : report.candidates ?? []
  const candidates = rows.filter(candidate => !category || candidate.news_evidence?.some(article => article.category === category))
  if (!candidates.length) return <Empty>{category ? '이 뉴스 종류에 맞는 후보가 없습니다.' : '조건을 충족한 후보가 없습니다.'}</Empty>
  return <ul className="evidence-list">
    {candidates.map(candidate => {
      const duration = candidate.hermes_duration
      const evidence = candidate.news_evidence ?? []
      const common = (candidate.strategy_tracks?.length ?? 0) >= 2 || candidate.price?.strategy === 'SWING_DUAL_V1'
      const query = new URLSearchParams({ view: 'performance', track: 'swing', report: report.report_id,
        performance_report: report.report_id, symbol: candidate.symbol })
      return <li key={candidate.symbol} className={'stack' + (candidate.symbol === symbol ? ' research-highlight' : '')}
        tabIndex={-1} data-selected={candidate.symbol === symbol || undefined}>
        <header className="cluster">
          <h3>{rows.indexOf(candidate) + 1}. <AppLink className="action-link" href={'/swing?' + query}>
            {candidate.name} <span className="mono">{candidate.symbol}</span>
          </AppLink></h3>
          {common && <Badge tone="ok">공통 포착</Badge>}
        </header>
        <div className="cluster">
          {track?.id === 'SWING_FLOW_V1' && <strong>3일 수급 배수 {compactMultiple(candidate.flow_3d_multiple)}</strong>}
          {track?.id === 'SWING_LEADER_V1' && <strong>20일 수익률 <Pnl value={ratio(candidate.return_20d)} format={percent} /></strong>}
          {!track && finite(candidate.turnover_multiple) !== null &&
            <strong>당일 거래대금 배수 {compactMultiple(candidate.turnover_multiple)}</strong>}
          {finite(candidate.turnover) !== null && <span>거래대금 <SummaryMoney value={candidate.turnover} /></span>}
          <span>5거래일 수익률 <Pnl value={ratio(candidate.return_5d)} format={percent} emptyText="자료 없음" /></span>
        </div>
        <div className="cluster">
          <Badge tone={duration === 'POTENTIALLY_PERSISTENT' ? 'ok' : 'unknown'}>
            {durationText[duration ?? ''] ?? '영향 지속 여부 미확인'}
          </Badge>
          <AppLink className="action-link" href={'/research?' + new URLSearchParams({ symbol: candidate.symbol })}>최근 장기 리서치</AppLink>
        </div>
        {evidence.length > 0 && <details open={category ? true : undefined}>
          <summary>선정 근거 기사 ({evidence.filter(article => !category || article.category === category).length}건)</summary>
          <ul className="evidence-list">
            {evidence.map((article, index) => {
              if (category && article.category !== category) return null
              const href = safeArticleLink(article.url)
              return <li key={index} className="stack">
                <div className="cluster"><Badge>{categories[article.category] ?? '기타 뉴스'}</Badge>
                  <span className="muted">{article.published_at && kst(article.published_at)}</span>
                  {candidate.hermes_evidence_index === index && <Badge>지속성 판단 근거</Badge>}
                </div>
                {href ? <a className="action-link" href={href} target="_blank" rel="noreferrer">{article.title ?? '기사 원문'}</a>
                  : <strong>{article.title ?? '기사 제목 확인 불가'}</strong>}
                {article.excerpt && <p>{article.excerpt}</p>}
              </li>
            })}
          </ul>
        </details>}
      </li>
    })}
  </ul>
}

export default function Swing() {
  const { query, updateQuery } = useRouteQuery()
  const performance = query.get('view') === 'performance'
  const category = query.get('catalyst') ?? ''
  const list = useResource<ReportList>(performance ? null : '/api/swing/reports')
  const selected = query.get('report') ?? list.data?.latest?.report_id ?? list.data?.reports?.[0]?.report_id ?? ''
  const symbol = query.get('symbol')
  const detail = useResource<Presence & { report?: SwingReport }>(!performance && selected
    ? '/api/swing/reports/' + encodeURIComponent(selected) : null, { immutable: true })
  const report = detail.data?.report?.report_id === selected ? detail.data.report : null
  const reports = list.data?.reports ?? []
  const content = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!symbol || !report) return
    const frame = requestAnimationFrame(() => content.current?.querySelector<HTMLElement>('[data-selected]')?.focus())
    return () => cancelAnimationFrame(frame)
  }, [report, symbol])

  function tabLink(next: boolean) {
    const params = new URLSearchParams(query)
    if (next === performance) return '/swing' + (params.size ? '?' + params : '')
    if (next) {
      params.set('view', 'performance')
      if (query.has('report') && selected) {
        params.set('report', selected)
        params.set('performance_report', selected)
        params.set('track', 'swing')
      }
    } else {
      params.delete('view')
      const id = params.get('performance_report')
      if (id?.startsWith('SW-')) params.set('report', id)
    }
    return '/swing' + (params.size ? '?' + params : '')
  }

  return <div className="stack">
    <header className="page-heading">
      <h1>테마·스윙</h1>
      <nav className="cluster experiment-tabs" aria-label="스윙·성과 보기">
        {[false, true].map(next => <a key={String(next)} href={tabLink(next)}
          onClick={event => {
            if (event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return
            event.preventDefault()
            if (next === performance) return
            const params = new URL(event.currentTarget.href).searchParams
            updateQuery({ view: params.get('view'), track: params.get('track'), report: params.get('report'),
              performance_report: params.get('performance_report') })
          }}
          aria-current={next === performance ? 'page' : undefined}>
          {next ? '추천 이후 수익률' : '스윙 보고서'}
        </a>)}
      </nav>
    </header>
    {performance ? <SwingPerformance query={query} updateQuery={updateQuery} /> : <div className="stack" ref={content}>
      <ResourceState loading={false} error={list.error ?? detail.error} />
      {(list.loading || detail.loading) && <Skeleton label="스윙 보고서 불러오는 중" />}
      {list.data?.present && <div className="toolbar">
        <Select aria-label="스윙 보고서" value={selected} onChange={event => updateQuery({ report: event.target.value,
          performance_report: null, symbol: null, search: null, horizon: null, catalyst: null })}>
          {!selected && <option value="">저장된 보고서 없음</option>}
          {selected && !reports.some(row => row.report_id === selected) &&
            <option value={selected}>{report ? reportTitle(report, 'swing', reports) : '선택한 보고서'}</option>}
          {reports.map(row => <option key={row.report_id} value={row.report_id}>{reportTitle(row, 'swing', reports)}</option>)}
        </Select>
        <Select aria-label="뉴스 종류" value={category} onChange={event => updateQuery({ catalyst: event.target.value })}>
          <option value="">뉴스 종류 전체</option>
          {Object.entries(categories).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </Select>
      </div>}
      {list.data && !list.data.present && <Empty>{unavailableReason(list.data.reason, '저장된 스윙 보고서가 없습니다.')}</Empty>}
      {detail.data && !detail.data.present && <Empty>{unavailableReason(detail.data.reason, '선택한 스윙 보고서를 확인할 수 없습니다.')}</Empty>}
      {report && <>
        <section className="status-band stack" aria-label="스윙 보고서 요약">
          <MarketBreadth value={report.market_breadth} />
          <div className="cluster">
            <strong>고유 후보 {uniqueCandidates(report)}종목</strong>
            {report.news_checked_count != null && <span>뉴스 확인 {report.news_checked_count}종목</span>}
            {report.news_unchecked_count != null && <span>미확인 {report.news_unchecked_count}종목</span>}
            {evidenceLabel(report.mode) && <Badge>{evidenceLabel(report.mode)}</Badge>}
          </div>
          <div className="cluster muted">
            {report.price_session && <span>기준 거래일 {report.price_session}</span>}
            {report.as_of && <span>작성 {kst(report.as_of)}</span>}
          </div>
        </section>
        {report.tracks?.length ? <div className="track-grid">
          {report.tracks.map(track => <section className="panel" key={track.id}>
            <header className="section-header"><h2>{labelForCode(track.id, track.label ?? '스윙 전략')} (최대 3)</h2></header>
            <div className="panel-content">
              <SwingCandidates report={report} track={track} category={category} symbol={symbol} />
            </div>
          </section>)}
        </div> : <section className="panel">
          <header className="section-header"><h2>테마·스윙 보고서</h2></header>
          <div className="panel-content">
            <SwingCandidates report={report} category={category} symbol={symbol} />
          </div>
        </section>}
        <div><AppLink className="action-link" href={'/swing?' + new URLSearchParams({
          view: 'performance', track: 'swing', report: report.report_id, performance_report: report.report_id,
          ...(symbol ? { symbol } : {}),
        })}>이 보고서 수익률 추적</AppLink></div>
      </>}
    </div>}
  </div>
}
