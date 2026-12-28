import type { MouseEvent } from 'react'
import { MarketBriefings } from '../components/MarketBriefings'
import { ArrowUpRight } from 'lucide-react'
import { useCapabilities, useResource } from '../api/client'
import type { Presence, ReportList } from '../api/phaseB'
import { AppLink } from '../components/AppLink'
import { Badge, Empty, Pnl, ResourceState, Skeleton, SummaryMoney } from '../components/ui'
import { finite, money, numeric, percent } from '../utils/formatters'
import { evidenceLabel, labelForCode, reportTitle } from '../utils/labels'
import { labelFor, reasonsFor } from './daytradeData'
import type { DaytradeData } from './daytradeData'
import { MarketBreadth, uniqueCandidates } from './Swing'
import type { SwingReport } from './Swing'
import { LongTermStatus, ratioPercent } from './LongTerm'
import type { LongTermOverview } from './LongTerm'

type Experiment = { experiment_id: string; cost_bps: string | number; mode: string }
type ExperimentDetail = {
  cursor: number; total_events: number
  metrics: { max_drawdown?: string | null }
  state: { status?: string; equity: { return: string | null }[] }
}

const actions: Record<string, string> = {
  BUY_QUEUED: '매수 대기', MAINTAIN: '보유 유지', PENDING_MAINTAIN: '기존 매수 대기 유지',
  BUY_CANCELLED: '매수 취소', RISK_BLOCKED: '위험 판정으로 매수 차단', PAUSED: '매수 중지로 보류',
  SELL_QUEUED: '매도 대기', HOLD_NO_EXIT_TRIGGER: '보유 유지',
}

function count(value: number | undefined, suffix = '건') {
  return value == null ? '' : ' ' + numeric(value, suffix)
}

// AppLink switches routes before the account request has rendered its anchor.
function followAccountLink(event: MouseEvent<HTMLAnchorElement>) {
  if (event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return
  const main = document.getElementById('dashboard-main')
  const hash = event.currentTarget.hash
  if (!main || !hash) return
  const observer = new MutationObserver(() => {
    const section = document.getElementById(hash.slice(1))
    if (location.pathname === '/longterm' && location.hash === hash && !section) return
    observer.disconnect()
    window.clearTimeout(timeout)
    if (!section || location.hash !== hash) return
    requestAnimationFrame(() => {
      if (!section.isConnected || location.hash !== hash) return
      if (section instanceof HTMLDetailsElement) section.open = true
      section.tabIndex = -1
      section.focus({ preventScroll: true })
      section.scrollIntoView({ block: 'start' })
    })
  })
  const timeout = window.setTimeout(() => observer.disconnect(), 10000)
  observer.observe(main, { childList: true, subtree: true })
}

export default function Overview() {
  const capability = useCapabilities()
  const phaseB = capability?.phase_b_available !== false
  const research = useResource<ReportList>(phaseB ? '/api/research/reports' : null)
  const swing = useResource<ReportList>(phaseB ? '/api/swing/reports' : null)
  const researchReport = research.data?.latest ?? research.data?.reports?.[0]
  const swingSummary = swing.data?.latest ?? swing.data?.reports?.[0]
  const detail = useResource<Presence & { report?: SwingReport }>(swingSummary
    ? '/api/swing/reports/' + encodeURIComponent(swingSummary.report_id) : null, { immutable: true })
  const swingReport = detail.data?.report?.report_id === swingSummary?.report_id ? detail.data?.report : undefined
  const swingCount = swingReport && (swingReport.candidates || swingReport.tracks)
    ? uniqueCandidates(swingReport) : swingSummary?.candidate_count
  const account = useResource<LongTermOverview>('/api/longterm/overview')
  const daytrade = useResource<DaytradeData>('/api/daytrade/report?summary=1')
  const experimentsEnabled = capability?.read_only === false && capability.routes.includes('/experiments')
  const experiments = useResource<Experiment[]>(experimentsEnabled ? '/api/experiments' : null)
  const latest = experiments.data?.find(item => Number(item.cost_bps) === 30)
  const experiment = useResource<ExperimentDetail>(latest ? '/api/experiments/' + encodeURIComponent(latest.experiment_id) : null)
  const status = useResource<{ runner_errors?: Record<string, string> }>(experimentsEnabled ? '/api/status' : null)
  const day = daytrade.data?.report
  const longterm = account.data
  const run = experiment.data
  const recommendation = longterm?.latest_report?.recommendation
  const action = longterm?.latest_recommendation_action
  const sell = longterm?.pending_sell_count
  const buy = sell != null && longterm && longterm.pending_count >= sell ? longterm.pending_count - sell : undefined
  const exits = [
    ['악재 위험', longterm?.risk_exit_count], ['추세 이탈', longterm?.trend_exit_count], ['20일 교체', longterm?.rotation_exit_count],
  ] as const
  const recent = daytrade.data?.recent_cumulative ?? day?.recent_cumulative
  const sessions = Object.entries(day?.sessions ?? {}).sort(([a], [b]) => b.localeCompare(a))
  const locks = day?.current_risk?.locks ?? []
  const positions = Object.keys(day?.positions ?? {}).length
  const runnerErrors = Object.keys(status.data?.runner_errors ?? {}).length
  const daySource = evidenceLabel(day?.data_source ?? day?.dataset_kind)
  const researchPath = researchReport ? '/research?report=' + encodeURIComponent(researchReport.report_id) : '/research'
  const swingPath = swingSummary ? '/swing?report=' + encodeURIComponent(swingSummary.report_id) : '/swing'
  const priceSession = swingReport?.price_session ?? swingSummary?.price_session
  const decisions = researchReport?.decision_counts
  const finalCount = researchReport?.candidate_count == null ? undefined : Math.min(5, researchReport.candidate_count)
  const active = longterm && longterm.status !== 'NO_ACCOUNT'

  return <div className="stack page-content">
    <header className="page-heading">
      <h1>통합 홈</h1>
      {phaseB && <AppLink className="action-link" href="/ops">운영 상태 <ArrowUpRight size={15} /></AppLink>}
    </header>
    <section aria-label="오늘 달라진 점">
      <h2>오늘 달라진 점</h2>
      <nav className="jump-bar cluster" aria-label="계좌와 후보 바로가기">
        {active && <>
          <AppLink href="/longterm#pending-sell" onClick={followAccountLink}>매도 대기{count(sell)}</AppLink>
          <AppLink href="/longterm#recent-cancellations" onClick={followAccountLink}>취소된 매수{longterm.cancelled_buy_count != null &&
            ' 누적' + count(longterm.cancelled_buy_count)}</AppLink>
        </>}
        {phaseB && <>
          <AppLink href={researchPath}>장기 최종 후보{count(finalCount, '종목')}</AppLink>
          <AppLink href={swingPath}>스윙 후보{count(swingCount, '종목')}</AppLink>
        </>}
      </nav>
      <ResourceState loading={false} error={research.error} />
    </section>
    {phaseB && <MarketBriefings />}
    <div className="workspace-grid overview-grid">
      <article className="overview-card">
        <header className="section-header"><h2>장기 모의계좌</h2>
          <AppLink className="action-link" href="/longterm">계좌 보기 <ArrowUpRight size={15} /></AppLink></header>
        <div className="overview-card-content stack">
          <ResourceState loading={account.loading} error={account.error} />
          {longterm && <div className="cluster">
            <LongTermStatus status={longterm.status} />
            {longterm.metrics?.date && <span className="muted">{longterm.metrics.date} 기준</span>}
          </div>}
          {active && <>
            <div className="cluster">
              <strong>총자산 <SummaryMoney value={longterm.metrics?.total_assets} /></strong>
              <span>누적 수익률 <Pnl value={ratioPercent(longterm.metrics?.return)} format={percent} /></span>
            </div>
            <div className="cluster">
              <span>보유 종목{count(longterm.position_count, '종목')}</span>
              {buy != null ? <span>매수 대기{count(buy)}</span> : <span>체결 대기{count(longterm.pending_count)}</span>}
              {sell != null && <span>매도 대기{count(sell)}</span>}
            </div>
            <div className="cluster muted">{exits.map(([reason, total]) => total != null &&
              <span key={reason}>{reason}{count(total)}</span>)}</div>
            {longterm.missing_close_count > 0 && <p className="notice notice-warn">장기 계좌 종가 누락 {longterm.missing_close_count}종목</p>}
            {longterm.latest_report && <div className="cluster">
              <span>최근 1순위 추천</span>
              {recommendation ? <>
                <AppLink className="action-link" href={'/research?' + new URLSearchParams({
                  report: longterm.latest_report.report_id, symbol: recommendation.symbol })}>{recommendation.name} ({recommendation.symbol})</AppLink>
                <Badge>{action ? actions[action] ?? labelForCode(action, '처리 내역 미기록') : '처리 내역 미기록'}</Badge>
              </> : '없음'}
            </div>}
          </>}
          {researchReport && <div className="cluster">
            <AppLink className="action-link" href={researchPath}>
              {reportTitle(researchReport, 'research', research.data?.reports)}
            </AppLink>
            {decisions && <span>전체 매수 판정{count(decisions.BUY_RECOMMENDATION ?? 0)}</span>}
          </div>}
        </div>
      </article>
      {phaseB && <article className="overview-card">
        <header className="section-header"><h2>테마·스윙</h2>
          <AppLink className="action-link" href="/swing">스윙 상세 <ArrowUpRight size={15} /></AppLink></header>
        <div className="overview-card-content stack">
          <ResourceState loading={swing.loading || detail.loading} error={swing.error ?? detail.error} />
          {swingSummary ? <>
            <div className="cluster">
              {priceSession && <span>기준 거래일 {priceSession}</span>}
              {swingCount != null && <strong>고유 후보 {swingCount}종목</strong>}
            </div>
            {!detail.loading && <MarketBreadth value={swingReport?.market_breadth} />}
            {!!swingReport?.tracks?.length && <p>{swingReport.tracks.map(track =>
              labelForCode(track.id, track.label ?? '스윙 전략') + ' ' + track.candidates.length).join(' · ')}</p>}
            <AppLink className="action-link" href={swingPath}>{reportTitle(swingSummary, 'swing', swing.data?.reports)}</AppLink>
          </> : !swing.loading && !swing.error && <Empty>저장된 스윙 보고서가 없습니다.</Empty>}
        </div>
      </article>}
      <article className="overview-card">
        <header className="section-header"><h2>당일 단타</h2>
          <AppLink className="action-link" href="/daytrade">단타 상세 <ArrowUpRight size={15} /></AppLink></header>
        <div className="overview-card-content stack">
          <ResourceState loading={daytrade.loading} error={daytrade.error} />
          {day ? <>
            <div className="cluster">
              {sessions.length ? sessions.map(([date, state]) => <span key={date}>{date} · {labelFor(state)}</span>) : '거래일 기록 없음'}
              {daySource && <Badge>{daySource}</Badge>}
            </div>
            <div className="cluster">
              <strong>{sessions.length > 1 ? '기간' : '당일'} 손익 <Pnl value={finite(day.account.net_pnl)} format={money} /></strong>
              <span>수익률 <Pnl value={finite(day.account.return_pct)} format={percent} /></span>
              <span>매도 완료 {numeric(day.account.completed_trades, '회')}</span>
            </div>
            {recent && recent.sessions_counted > 0 ? <div className="cluster">
              <strong>최근 {recent.sessions_counted}거래일 실현손익 합계</strong>
              <Pnl value={finite(recent.total_net_pnl)} format={money} />
              <span>수익률 <Pnl value={finite(recent.total_return_pct)} format={percent} /></span>
              <span>{recent.wins}승 {recent.losses}패</span>
              {recent.source_mixed && <Badge tone="warn">서로 다른 시세 출처 포함</Badge>}
            </div> : <Empty>최근 거래일 합계 자료 없음</Empty>}
            <div className="cluster muted">
              <span>신규 진입 제한 · {locks.length ? reasonsFor(locks) : day.current_risk?.entry_allowed === false
                ? '진입 보류' : day.current_risk?.entry_allowed ? '없음' : '기록 없음'}</span>
              {positions > 0 && <span>미청산 보유 {positions}종목</span>}
            </div>
          </> : !daytrade.loading && !daytrade.error && <Empty>저장된 단타 기록이 없습니다.</Empty>}
        </div>
      </article>
    </div>
    {experimentsEnabled && <article className="overview-card">
      <header className="section-header"><h2>계산 검증 실험</h2><AppLink className="action-link" href={latest ? '/experiments?experiment=' + encodeURIComponent(latest.experiment_id) : '/experiments'}>실험 보기 <ArrowUpRight size={15} /></AppLink></header>
      <div className="overview-card-content stack">
        <ResourceState loading={false} error={experiments.error ?? experiment.error ?? status.error} />
        {runnerErrors > 0 && <p className="notice notice-warn">실험 실행 오류 {runnerErrors}건</p>}
        {experiments.loading || experiment.loading ? <Skeleton label="검증 실험 불러오는 중" />
          : !latest ? <Empty>저장된 왕복 비용 0.30% 실험이 없습니다.</Empty> : <>
          {evidenceLabel(latest?.mode) && <div><Badge>{evidenceLabel(latest?.mode)}</Badge></div>}
          <dl className="data-pairs"><dt>최근 왕복 0.30% 실험</dt><dd>{labelForCode(run?.state.status, '실험 확인 불가')}</dd>
            <dt>수익률</dt><dd><Pnl value={ratioPercent(run?.state.equity.at(-1)?.return)} format={percent} /></dd>
            <dt>최대 낙폭</dt><dd><Pnl value={ratioPercent(run?.metrics.max_drawdown)} format={percent} /></dd>
            <dt>처리 진행</dt><dd className="mono">{run ? run.cursor + ' / ' + run.total_events : '확인 불가'}</dd></dl>
        </>}
      </div>
    </article>}
  </div>
}
