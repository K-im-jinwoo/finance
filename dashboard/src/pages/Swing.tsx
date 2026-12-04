import { useResource } from '../api/client'
import { unavailableReason } from '../api/phaseB'
import type { Presence, ReportList } from '../api/phaseB'
import { AppLink } from '../components/AppLink'
import { Badge, Empty, Panel, Pnl, ResourceState, Skeleton, SummaryMoney, Select } from '../components/ui'
import { finite, kst, numeric, percent } from '../utils/formatters'
import { evidenceLabel, evidenceText, labelForCode, reportName } from '../utils/labels'
import { useRouteQuery } from '../utils/routeQuery'
import SwingPerformance from './SwingPerformance'

const categories: Record<string, string> = {
  CONTRACT: '수주·계약', EARNINGS: '실적', POLICY: '정책', APPROVAL: '인허가', THEME: '사업·테마',
}

type Article = { category: string; title?: string; url?: string; excerpt?: string; published_at?: string }
type Candidate = {
  symbol: string; name?: string; action_decision?: string; expected_holding_period?: string
  turnover?: string | number; turnover_multiple?: string | number; close?: string | number
  return_5d?: string | number; price?: { strategy?: string }
  hermes_duration?: string | null; hermes_evidence_index?: number | null; news_evidence?: Article[]
}
type SwingReport = {
  report_id: string; as_of?: string; price_session?: string; policy_version?: string
  mode?: string; status?: string; candidates?: Candidate[]
}
const durationText: Record<string, string> = { ONE_OFF: '단발성 가능', POTENTIALLY_PERSISTENT: '지속 가능', UNCLEAR: '확인 필요' }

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

function SwingCandidates({ report, category }: { report: SwingReport; category: string }) {
  const candidates = (report.candidates ?? []).filter(candidate =>
    !category || candidate.news_evidence?.some(article => article.category === category))
  if (!candidates.length) return <Empty>{category ? '이 분류의 촉매가 기록된 후보가 없습니다.' : '저장된 스윙 후보가 없습니다.'}</Empty>
  return <ul className="evidence-list">
    {candidates.map(candidate => {
      const duration = candidate.hermes_duration
      const evidence = candidate.news_evidence ?? []
      return <li key={candidate.symbol} className="stack">
        <header className="section-header">
          <h3><AppLink className="action-link" href={'/research?' + new URLSearchParams({ symbol: candidate.symbol })}>
            {candidate.name} <span className="mono">{candidate.symbol}</span>
          </AppLink></h3>
          <div className="cluster">
            {candidate.action_decision && <Badge>{labelForCode(candidate.action_decision)}</Badge>}
            <Badge tone={duration === 'POTENTIALLY_PERSISTENT' ? 'ok' : duration === 'ONE_OFF' ? 'warn' : 'unknown'}>
              지속성 {durationText[duration ?? ''] ?? '확인 필요'}
            </Badge>
          </div>
        </header>
        <div className="cluster muted">
          <span>거래대금 <SummaryMoney value={candidate.turnover} /></span>
          <span>20일 대비 {numeric(candidate.turnover_multiple, '배')}</span>
          <span>5거래일 수익률 <Pnl value={ratio(candidate.return_5d)} format={percent} /></span>
          {candidate.price?.strategy && <span>{labelForCode(candidate.price.strategy)}</span>}
          {candidate.expected_holding_period && <span>{evidenceText(candidate.expected_holding_period.replace(/(\d+(?:[–~-]\d+)?) trading days?/, '$1거래일'))}</span>}
        </div>
        {evidence.length > 0 && <details open={category ? true : undefined}>
          <summary>촉매 기사 근거 ({evidence.filter(article => !category || article.category === category).length}건)</summary>
          <ul className="evidence-list">
            {evidence.map((article, index) => {
              if (category && article.category !== category) return null
              const href = safeArticleLink(article.url)
              return <li key={index} className="stack">
                <div className="cluster"><Badge>{categories[article.category] ?? '기타 촉매'}</Badge>
                  <span className="muted">{kst(article.published_at)}</span>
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
  const selected = query.get('report') ?? list.data?.latest?.report_id ?? ''
  const detail = useResource<Presence & { report?: SwingReport }>(!performance && selected
    ? '/api/swing/reports/' + encodeURIComponent(selected) : null)
  const report = detail.data?.report
  const reports = list.data?.reports ?? []

  function tabLink(next: boolean) {
    const params = new URLSearchParams(query)
    if (next) params.set('view', 'performance')
    else params.delete('view')
    const search = params.toString()
    return '/swing' + (search ? '?' + search : '')
  }

  return <div className="stack page-content">
    <header className="page-heading"><h1>테마·스윙 & 성과</h1></header>
    <nav className="cluster experiment-tabs" aria-label="스윙·성과 보기">
      {[false, true].map(next => <a key={String(next)} href={tabLink(next)} aria-current={next === performance ? 'page' : undefined}
        onClick={event => {
          if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
          event.preventDefault()
          updateQuery({ view: next ? 'performance' : null })
        }}>{next ? '사후 성과 트래커' : '스윙 보고서'}</a>)}
    </nav>
    {performance ? <SwingPerformance query={query} updateQuery={updateQuery} /> : <Panel
      title={report ? <span title={report.report_id}>{reportName(report, 'swing', reports)}</span> : '테마·스윙 보고서'}
      actions={report && <AppLink className="action-link swing-track-link"
        href={'/swing?' + new URLSearchParams({ view: 'performance', track: 'swing', performance_report: report.report_id })}>
        이 보고서 수익률 추적
      </AppLink>}>
      <ResourceState loading={false} error={list.error ?? detail.error} />
      {(list.loading || detail.loading) && <Skeleton label="스윙 보고서 불러오는 중" />}
      {list.data?.present && <div className="toolbar">
        <label>스윙 보고서
          <Select value={selected} onChange={event => updateQuery({ report: event.target.value })}>
            {!selected && <option value="">저장된 보고서 없음</option>}
            {selected && !list.data.reports?.some(row => row.report_id === selected) && <option value={selected} title={selected}>{report ? reportName(report, 'swing', reports) : '선택한 보고서'}</option>}
            {list.data.reports?.map(row => <option key={row.report_id} value={row.report_id} title={row.report_id}>
              {reportName(row, 'swing', reports)}
            </option>)}
          </Select>
        </label>
        <label>촉매 분류
          <Select value={category} onChange={event => updateQuery({ catalyst: event.target.value })}>
            <option value="">전체</option>
            {Object.entries(categories).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </Select>
        </label>
      </div>}
      {list.data && !list.data.present && <Empty>{unavailableReason(list.data.reason, '저장된 스윙 보고서가 없습니다.')}</Empty>}
      {detail.data && !detail.data.present && <Empty>{unavailableReason(detail.data.reason, '선택한 스윙 보고서를 확인할 수 없습니다.')}</Empty>}
      {report && <><div className="summary-line">
        {report.status && report.status !== 'UNKNOWN' && <span>{labelForCode(report.status)}</span>}
        {report.policy_version && <span>{labelForCode(report.policy_version, '스윙 전략')}</span>}
        {evidenceLabel(report.mode) && <span>{evidenceLabel(report.mode)}</span>}
        {report.as_of && <span className="muted">{kst(report.as_of)}</span>}
      </div><SwingCandidates report={report} category={category} /></>}
    </Panel>}
  </div>
}
