import { useId, useState } from 'react'
import { postJson, useCapabilities, useRefresh, useResource } from '../api/client'
import { AppLink } from '../components/AppLink'
import { EquityDrawdownChart } from '../components/Charts'
import { Badge, Empty, MetricGrid, Panel, Pnl, ResourceState, Skeleton, SummaryMoney, Table } from '../components/ui'
import { feePercent, finite, kst, money, numeric, percent, summaryMoney } from '../utils/formatters'
import { evidenceText, labelForCode, reportTitle } from '../utils/labels'
import '../styles/longterm.css'

type Scalar = string | null
type Report = {
  report_id: string
  as_of: string
  signal_date: string
  mode?: string
  recommendation?: { symbol: string; name: string; rank: number } | null
  actions: { symbol: string; action: string; reason?: string }[]
}
type Mark = {
  date: Scalar; closed_at?: string; total_assets: Scalar; return: Scalar; cash: Scalar
  drawdown: Scalar; max_drawdown: Scalar; unrealized_pnl: Scalar; realized_pnl: Scalar
}
export type LongTermOverview = {
  status: 'NO_ACCOUNT' | 'RUNNING' | 'PAUSED'
  policy: { initial_cash: string; max_positions: number; round_trip_bps: number }
  updated_at: Scalar
  latest_report: Report | null
  position_count: number
  pending_count: number
  pending_sell_count?: number; trend_exit_count?: number; rotation_exit_count?: number
  cancelled_buy_count?: number; latest_recommendation_action?: string | null
  risk_exit_count: number
  missing_close_count: number
  metrics: (Mark & { cash_weight: Scalar }) | null
}
type Position = {
  symbol: string; name: string; quantity: number; entry_date: string; entry_price: string
  entry_report_id: string; latest_report_id: Scalar; last_close?: string; last_close_date?: string
  market_value: Scalar; weight: Scalar; return: Scalar; unrealized_pnl: Scalar
  held_sessions?: number; ma60_armed?: boolean | null
  review_status: string; decision: Scalar; close_missing?: boolean
}
type Order = {
  id: number; symbol: string; name: string; side: 'BUY' | 'SELL'; report_id: string
  signal_date: string; status: 'PENDING' | 'DEFER' | 'FILLED' | 'CANCELLED'
  latest_evaluation?: { decision?: Scalar }
  reason: string; signal_reason: string; cancellation_report_id?: string
}
type Fill = {
  id: number; symbol: string; name: string; side: 'BUY' | 'SELL'; report_id: string
  order_id?: number; signal_reason?: Scalar; signal_date?: Scalar
  trade_date: string; closed_at?: string; price: string; quantity: number; fee: string; realized_pnl: Scalar
}
type LongTermAccount = LongTermOverview & {
  positions: Position[]; pending: Order[]; orders: Order[]; fills: Fill[]; trades?: Fill[]; equity: Mark[]; reports: Report[]
}

const statusLabels = { RUNNING: '운영 중', PAUSED: '매수 중지 중', NO_ACCOUNT: '계좌 미생성' }
const labels: Record<string, string> = {
  ACCOUNT_PAUSED: '계좌 일시중지', BUY_CANCELLED: '매수 취소', BUY_QUEUED: '매수 대기',
  SELL_QUEUED: '매도 대기', BUY_RECOMMENDATION: '매수 추천', WATCH: '관찰',
  VERIFY_PENDING: '검증 대기', EXCLUDED: '제외 판정', NOT_APPLICABLE: '평가 대상 아님',
  HOLD_NO_EXIT_TRIGGER: '보유 유지', REVIEW_REQUIRED: '검토 필요', MAINTAIN: '보유 유지',
  PENDING_MAINTAIN: '기존 매수 대기 유지', PAUSED: '일시중지 중 신규 매수 보류',
  RISK_BLOCKED: '리스크로 신규 매수 차단', RISK_PENALTY: '리스크 감점', RISK_SIGNAL: '리스크 감지',
  CANCELLED_BY_RISK_OR_EXCLUSION: '리스크 또는 제외 판정으로 취소', POSITION_LIMIT: '보유 한도 도달',
  INSUFFICIENT_CASH: '매수 가능 금액 부족', MISSING_POSITION_CLOSE: '보유 종목 종가 누락',
  PENDING_UNTRADABLE_CLOSE: '거래 가능한 공식 종가 대기',
}

export function LongTermStatus({ status }: { status: LongTermOverview['status'] | undefined }) {
  return <Badge tone={status === 'RUNNING' ? 'ok' : status === 'PAUSED' ? 'warn' : 'unknown'}>
    {status ? statusLabels[status] : '상태 확인 불가'}
  </Badge>
}

export function ratioPercent(value: unknown) {
  const number = finite(value)
  return number === null ? null : Number((number * 100).toFixed(2))
}

function reportLink(report: string, symbol?: string) {
  return '/research?' + new URLSearchParams(symbol ? { report, symbol } : { report })
}

function TradeSide({ side }: { side: Order['side'] }) {
  return <Badge tone={side === 'SELL' ? 'warn' : 'unknown'}>{side === 'BUY' ? '매수' : '매도'}</Badge>
}

function Defense({ row }: { row: Position }) {
  return <>
    <strong>{row.ma60_armed == null ? '기준 확인 전' : row.ma60_armed ? '60일선 방어' : '반등형 20일선 방어'}</strong>
    {row.held_sessions != null && <div className="muted">{row.held_sessions}거래일 보유 · 교체 검토 기준 20거래일</div>}
  </>
}

function Review({ row }: { row: Position }) {
  const selling = ['RISK_SIGNAL', 'RISK_PENALTY', 'EXCLUDED'].includes(row.review_status)
  return <>
    <div>보고서 · {row.decision ? labels[row.decision] ?? labelForCode(row.decision) : '판정 없음'}</div>
    <div>계좌 · <Badge tone={selling || row.review_status.startsWith('EXIT_') ? 'warn' : 'unknown'}>
      {labels[row.review_status] ?? labelForCode(row.review_status, '처리 확인 중')}{selling && ' · 매도 대기'}
    </Badge></div>
    {row.latest_report_id && row.latest_report_id !== row.entry_report_id &&
      <AppLink className="action-link" href={reportLink(row.latest_report_id)}>최근 보고서</AppLink>}
  </>
}

function Positions({ positions }: { positions: Position[] }) {
  return <Panel title="보유 종목">
    {positions.length ? <>
      <div className="mobile-cards">{positions.map(row => <article key={row.symbol}>
        <div className="cluster">
          <AppLink className="action-link" href={reportLink(row.entry_report_id, row.symbol)}>{row.name} ({row.symbol})</AppLink>
          <Pnl value={ratioPercent(row.return)} format={percent} />
        </div>
        <Defense row={row} />
        <Review row={row} />
        {row.close_missing && <Badge tone="warn">당일 종가 누락</Badge>}
        <details><summary>보유 상세</summary>
          <p>{row.entry_date} 편입 · {money(row.entry_price)} · {numeric(row.quantity, '주')}</p>
          <p>종가 {money(row.last_close)} {row.last_close_date} · 평가 {money(row.market_value)} ({percent(ratioPercent(row.weight))})</p>
          <p>평가손익 <Pnl value={finite(row.unrealized_pnl)} format={money} /></p>
        </details>
      </article>)}</div>
      <Table stickyFirstColumn className="desktop-table" label="보유 종목" columns={['종목', '편입일 · 편입가', '최근 종가', '수량', '평가금액 · 비중', '평가손익 · 수익률', '방어선 · 보유 기간', '보고서 판정 · 계좌 처리']}
      numericColumns={[1, 2, 3, 4, 5]}>
      {positions.map(position => <tr key={position.symbol}>
        <th scope="row"><AppLink className="action-link longterm-symbol" href={reportLink(position.entry_report_id, position.symbol)}>
          <strong>{position.name}</strong><span className="mono">{position.symbol}</span>
        </AppLink></th>
        <td><div className="mono">{position.entry_date}</div><div className="mono muted">{money(position.entry_price)}</div></td>
        <td><div className="mono">{money(position.last_close)}</div>
          {position.last_close_date && <div className="mono muted">{position.last_close_date}</div>}
          {position.close_missing && <Badge tone="warn">당일 종가 누락</Badge>}</td>
        <td className="mono">{numeric(position.quantity, '주')}</td>
        <td><div className="mono">{money(position.market_value)}</div><div className="mono muted">{percent(ratioPercent(position.weight))}</div></td>
        <td><Pnl value={finite(position.unrealized_pnl)} format={money} /><div><Pnl value={ratioPercent(position.return)} format={percent} /></div></td>
        <td><Defense row={position} /></td>
        <td><Review row={position} /></td>
      </tr>)}
    </Table></> : <Empty>현재 보유한 종목이 없습니다.</Empty>}
  </Panel>
}

function PendingOrders({ orders }: { orders: Order[] }) {
  const side = orders[0].side === 'BUY' ? '매수 대기' : '매도 대기'
  return <Panel title={side}>
    <Table stickyFirstColumn label={side} columns={['종목', '신호 기준일', '상태 · 사유']}>
      {orders.map(order => <tr key={order.id}>
        <th scope="row">{order.name} <span className="mono muted">{order.symbol}</span></th>
        <td className="mono">{order.signal_date}</td>
        <td><div className="cluster"><Badge tone={order.status === 'DEFER' ? 'warn' : 'unknown'}>{order.status === 'DEFER' ? '보류' : '대기'}</Badge>
          {labels[order.signal_reason] ?? evidenceText(order.signal_reason)}</div>
          {order.reason !== order.signal_reason && <div className="muted">{labels[order.reason] ?? evidenceText(order.reason)}</div>}</td>
      </tr>)}
    </Table>
  </Panel>
}

const historyLimit = 10

function HistoryToggle({ count, expanded, onToggle, limit = historyLimit }: { limit?: number; count: number; expanded: boolean; onToggle: () => void }) {
  return count > limit && <div><button type="button" aria-expanded={expanded} onClick={onToggle}>
    {expanded ? '접기' : `전체 보기 (${numeric(count, '건')})`}
  </button></div>
}

function TradeHistory({ fills, orders }: { fills: Fill[]; orders: Order[] }) {
  const [expanded, setExpanded] = useState(false)
  const [cancellationsExpanded, setCancellationsExpanded] = useState(false)
  const latest = [...fills].sort((a, b) => b.trade_date.localeCompare(a.trade_date) || b.id - a.id)
  const cancellations = orders.filter(order => order.side === 'BUY' && order.status === 'CANCELLED').reverse()
  return <Panel title="체결·청산 이력">
    {latest.length ? <Table label="체결·청산 이력" columns={['체결일', '구분', '종목', '종가 · 수량', '거래비용', '실현손익', '매도 사유 · 신호일']}
      numericColumns={[3, 4, 5]}>
      {latest.slice(0, expanded ? latest.length : historyLimit).map(fill => <tr key={fill.order_id ?? fill.id}>
        <td className="mono">{fill.trade_date}</td>
        <td><TradeSide side={fill.side} /></td>
        <th scope="row">{fill.name} <span className="mono muted">{fill.symbol}</span></th>
        <td className="mono">{money(fill.price)} · {numeric(fill.quantity, '주')}</td>
        <td className="mono">{money(fill.fee)}</td>
        <td>{fill.side === 'SELL' ? <Pnl value={finite(fill.realized_pnl)} format={money} /> : '—'}</td>
        <td>{fill.side === 'SELL' ? <>
          {fill.signal_reason ? (labels[fill.signal_reason] ?? labelForCode(fill.signal_reason)).replace(' · 매도 대기', '') : '사유 미기록'}
          <div className="mono">{fill.signal_date}</div>
        </> : '—'}</td>
      </tr>)}
    </Table> : <Empty>아직 체결된 거래가 없습니다.</Empty>}
    <HistoryToggle count={latest.length} expanded={expanded} onToggle={() => setExpanded(value => !value)} />
    {!!cancellations.length && <details id="recent-cancellations">
      <summary>취소된 매수 {cancellations.length}건</summary>
      <Table label="취소된 매수" columns={['종목', '신호 기준일', '취소 사유']}>
        {cancellations.slice(0, cancellationsExpanded ? cancellations.length : historyLimit).map(order => <tr key={order.id}>
          <th scope="row">{order.name} <span className="mono muted">{order.symbol}</span></th>
          <td className="mono">{order.signal_date}</td>
          <td>{order.reason === 'STALE_SIGNAL_NO_LONGER_BUY' && order.latest_evaluation?.decision === 'WATCH'
            ? '관찰 전환으로 자동 취소' : labels[order.reason] ?? evidenceText(order.reason)}{order.cancellation_report_id &&
            <div><AppLink className="action-link" href={reportLink(order.cancellation_report_id)}>취소 근거 보고서</AppLink></div>}</td>
        </tr>)}
      </Table>
      <HistoryToggle count={cancellations.length} expanded={cancellationsExpanded} onToggle={() => setCancellationsExpanded(value => !value)} />
    </details>}
  </Panel>
}

function ReportAudit({ reports, names }: { reports: Report[]; names: Map<string, string> }) {
  const [expanded, setExpanded] = useState(false)
  const latest = [...reports].sort((a, b) => Date.parse(b.as_of) - Date.parse(a.as_of))
  return <Panel title="리서치 반영 이력">
    {latest.length ? <div className="longterm-audit"><Table label="리서치 반영 이력" columns={['보고서', '판정 기준', '반영 결과']}>
      {latest.slice(0, expanded ? latest.length : 5).map(report => <tr key={report.report_id}>
        <th scope="row"><AppLink className="action-link mono" href={reportLink(report.report_id)}>{reportTitle(report, 'research', reports)}</AppLink></th>
        <td className="mono">{kst(report.as_of)}</td>
        <td>{report.actions.length ? <details>
          <summary>판정 {report.actions.length}건</summary>
          <ul className="reason-list">
            {report.actions.map(({ symbol, action, reason }) => <li key={symbol + action}>
              <span>{names.has(symbol) ? `${names.get(symbol)} (${symbol})` : symbol}</span> {Object.hasOwn(labels, action) ? labels[action] : labelForCode(action, '기타 계좌 처리')}
              {reason && ' · ' + (labels[reason] ?? evidenceText(reason))}
            </li>)}
          </ul>
        </details> : '주문 또는 보유 변경 없음'}</td>
      </tr>)}
    </Table></div> : <Empty>원장에 반영된 통합 리서치 보고서가 없습니다.</Empty>}
    <HistoryToggle limit={5} count={latest.length} expanded={expanded} onToggle={() => setExpanded(value => !value)} />
  </Panel>
}

function securityNames(data: LongTermAccount) {
  const names = new Map<string, string>()
  for (const row of [...data.reports.map(report => report.recommendation), ...data.orders, ...data.fills, ...data.positions]) {
    if (row?.name && row.name !== row.symbol) names.set(row.symbol, row.name)
  }
  return names
}

function PeriodReturns({ equity, cumulative }: { equity: Mark[]; cumulative?: Scalar }) {
  const heading = useId()
  const dated = equity.filter((mark): mark is Mark & { date: string } => !!mark.date)
    .sort((a, b) => a.date.localeCompare(b.date))
  const points = dated.map(mark => finite(mark.total_assets))
  while (points.length && points.at(-1) === null) points.pop()
  const latest = points.at(-1)
  const available = Math.max(0, points.length - 1)
  const periods = [[1, '1거래일'], [5, '1주 (5거래일)'], [20, '1개월 (20거래일)']] as const
  return <div className="period-returns" role="group" aria-labelledby={heading}>
    <h3 id={heading}>기간별 수익률</h3>
    {points.length > 0 && points.length < dated.length && <span className="muted">{dated[points.length - 1].date} 평가 기준</span>}
    <dl>
      {periods.map(([days, label]) => {
        const previous = points.at(-1 - days)
        return <div key={days}><dt>{label}</dt><dd>
          {latest != null && previous !== undefined ? <Pnl value={previous != null && previous > 0 ? (latest / previous - 1) * 100 : null} format={percent} emptyText="—" />
            : <span className="muted">자료 축적 중 ({available}/{days}거래일)</span>}
        </dd></div>
      })}
      <div><dt>누적</dt><dd><Pnl value={ratioPercent(cumulative)} format={percent} emptyText="자료 축적 중" /></dd></div>
    </dl>
  </div>
}

const accountPath = '/api/longterm/account'
type Action = 'init' | 'pause' | 'resume' | 'refresh'
const actionText: Record<Action, [label: string, busy: string]> = {
  init: ['계좌 시작', '계좌 생성 중…'], pause: ['매수 중지', '매수 중지 중…'],
  resume: ['매수 재개', '매수 재개 중…'], refresh: ['원장 갱신', '원장 갱신 중…'],
}

export default function LongTerm() {
  const account = useResource<LongTermAccount>(accountPath)
  const capability = useCapabilities()
  const refresh = useRefresh()
  const [busy, setBusy] = useState<Action | null>(null)
  const [feedback, setFeedback] = useState<{ error: boolean; text: string } | null>(null)
  const data = account.data
  const buys = data?.pending.filter(order => order.side === 'BUY') ?? []
  const sells = data?.pending.filter(order => order.side === 'SELL') ?? []
  const cancelled = data?.cancelled_buy_count ?? data?.orders.filter(o => o.side === 'BUY' && o.status === 'CANCELLED').length ?? 0
  const metrics = data?.metrics
  const policy = data?.policy
  const controls: Action[] = data?.status === 'NO_ACCOUNT' ? ['init'] : [data?.status === 'RUNNING' ? 'pause' : 'resume', 'refresh']

  async function apply(action: Action) {
    setBusy(action)
    setFeedback(null)
    try {
      await postJson<LongTermAccount>(action === 'refresh' ? '/api/longterm/refresh' : accountPath + '/' + action, {})
      setFeedback({ error: false, text: {
        init: '장기 모의계좌를 생성했습니다.', refresh: '원장을 갱신했습니다.',
        pause: '신규 매수와 대기 매수의 체결을 중지했습니다.', resume: '매수를 재개했습니다.',
      }[action] })
      refresh()
    } catch (error) {
      setFeedback({ error: true, text: error instanceof Error ? error.message : '계좌 작업을 완료하지 못했습니다.' })
    } finally {
      setBusy(null)
    }
  }

  return <div className="stack page-content longterm-page">
    <header className="page-heading"><h1>장기 모의계좌</h1></header>
    <section className="status-band longterm-status" aria-label="계좌 상태 및 제어">
      {account.loading ? <Skeleton label="장기 계좌 상태 불러오는 중" /> : <div className="summary-line">
        {data && <span><LongTermStatus status={data.status} /></span>}
        {policy && <>
          <span>다음 거래일 종가</span><span>최대 {policy.max_positions}종목</span>
          <span className="amount">수수료 {feePercent(policy.round_trip_bps)}</span>
        </>}
      </div>}
      {data?.updated_at && <span className="mono muted">최근 갱신 {kst(data.updated_at)}</span>}
      {capability?.read_only === false && data && <div className="cluster longterm-actions">
        {controls.map(action => <button type="button" key={action} disabled={busy !== null} aria-busy={busy === action} onClick={() => void apply(action)}>
          {actionText[action][busy === action ? 1 : 0]}
        </button>)}
      </div>}
      {data?.status === 'PAUSED' && <p>보유 관리와 매도는 계속됩니다.</p>}
    </section>
    {data && data.status !== 'NO_ACCOUNT' && <nav className="jump-bar cluster" aria-label="계좌 바로가기">
      <a href="#holdings">보유 {data.positions.length}</a>
      <a href="#pending-buy">매수 대기 {buys.length}</a>
      <a href="#pending-sell">매도 대기 {data.pending_sell_count ?? sells.length}</a>
      <a href="#recent-cancellations" onClick={() => {
        const section = document.getElementById('recent-cancellations')
        if (section instanceof HTMLDetailsElement) section.open = true
      }}>최근 취소 {cancelled}</a>
    </nav>}
    <ResourceState loading={false} error={account.error} />
    {feedback && <p className={feedback.error ? 'notice notice-danger' : 'muted'} role="status">{feedback.text}</p>}
    {data?.status === 'NO_ACCOUNT' && <Empty>생성된 장기 모의계좌가 없습니다. 첫 계좌는 생성 시점의 최신 통합 리서치부터 반영합니다.</Empty>}
    {data && data.status !== 'NO_ACCOUNT' && <>
      {(data.risk_exit_count > 0 || data.missing_close_count > 0 || !!data.trend_exit_count || !!data.rotation_exit_count) && <div className="cluster" aria-label="장기 계좌 경고">
        {data.risk_exit_count > 0 && <Badge tone="warn">리스크 청산 대기 {data.risk_exit_count}건</Badge>}
        {!!data.trend_exit_count && <Badge tone="warn">방어선 이탈 {data.trend_exit_count}건</Badge>}
        {!!data.rotation_exit_count && <Badge>순환교체 {data.rotation_exit_count}건</Badge>}
        {data.missing_close_count > 0 && <Badge tone="warn">종가 누락 {data.missing_close_count}종목</Badge>}
      </div>}
      <MetricGrid metrics={[
        { label: '총자산', value: <SummaryMoney value={metrics?.total_assets} />, detail: metrics?.date },
        { label: '누적 수익률', value: <Pnl value={ratioPercent(metrics?.return)} format={percent} /> },
        { label: '평가손익', value: <Pnl value={finite(metrics?.unrealized_pnl)} format={summaryMoney} /> },
        { label: '실현손익', value: <Pnl value={finite(metrics?.realized_pnl)} format={summaryMoney} /> },
        { label: '현금', value: <SummaryMoney value={metrics?.cash} />, detail: '비중 ' + percent(ratioPercent(metrics?.cash_weight)) },
        { label: '최대 낙폭 (MDD)', value: <Pnl value={ratioPercent(metrics?.max_drawdown)} format={percent} /> },
      ]} />
      <Panel title="일별 자산 및 낙폭">
        <PeriodReturns equity={data.equity} cumulative={metrics?.return} />
        <EquityDrawdownChart label="장기 모의계좌 일별 자산 및 낙폭"
          points={data.equity.map(mark => ({ time: mark.closed_at ?? mark.date ?? '', equity: finite(mark.total_assets), drawdown: ratioPercent(mark.drawdown) }))}
          fills={data.fills.map(fill => ({ time: fill.closed_at ?? fill.trade_date, label: fill.name, side: fill.side }))} />
      </Panel>
      <div id="holdings"><Positions positions={data.positions} /></div>
      <div id="pending-buy">{buys.length ? <PendingOrders orders={buys} /> : '대기 중인 매수가 없습니다.'}</div>
      <div id="pending-sell">{sells.length ? <PendingOrders orders={sells} /> : '대기 중인 매도가 없습니다.'}</div>
      <TradeHistory fills={data.trades ?? data.fills} orders={data.orders} />
      {!cancelled && <p id="recent-cancellations" className="muted">취소된 매수가 없습니다.</p>}
      <ReportAudit reports={data.reports} names={securityNames(data)} />
    </>}
  </div>
}
