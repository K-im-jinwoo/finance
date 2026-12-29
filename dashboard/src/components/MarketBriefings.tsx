import { useResource } from '../api/client'
import { unavailableReason, type Presence } from '../api/phaseB'
import { kst, percent } from '../utils/formatters'
import { AppLink } from './AppLink'
import { Badge, Empty, Panel, Pnl, ResourceState } from './ui'

export const phases = { PRE_MARKET: '장전', INTRADAY: '장중', CLOSE: '장마감' }
export type Phase = keyof typeof phases
export const phaseKeys = Object.keys(phases) as Phase[]
type Stock = { name: string; symbol: string; change_pct?: number | null; turnover?: number | null }
type Issue = { title: string; detail?: string; stocks?: Stock[] }
type RecordBody = {
  as_of: string
  observed_at?: string
  summary: string
  headline?: string
  generator?: 'HERMES_AI' | 'FALLBACK_EVIDENCE'
  issues?: Issue[]
  checkpoints?: string[]
  movers?: { session?: string | null; gainers?: Stock[]; turnover?: Stock[]; losers?: Stock[] }
}
export type Briefing = RecordBody & { phase: Phase; id?: string }
type Briefings = Presence & {
  briefings?: Partial<Record<Phase, RecordBody>>
  history?: (Briefing & { id: string })[]
}

export function headline(item: Briefing) {
  return item.headline?.trim() || item.summary.trim().split(/\r?\n/, 1)[0]
}

export function useBriefings() {
  const resource = useResource<Briefings>('/api/research/briefings')
  const { data } = resource
  const history = data?.present ? data.history ?? [] : []
  const current: Briefing[] = phaseKeys.flatMap(phase => {
    const record = data?.present && data.briefings?.[phase]
    return record ? [{ ...record, phase }] : []
  })
  const latest = history[0] ?? current.sort((a, b) => Date.parse(b.as_of) - Date.parse(a.as_of))[0]
  return { ...resource, history, current, latest }
}

export function BriefingHeader({ item }: { item: Briefing }) {
  return <>
    <div className="cluster">
      <Badge>{phases[item.phase]}</Badge>
      {item.generator === 'HERMES_AI' && <Badge tone="ok">AI 브리핑</Badge>}
      {item.generator === 'FALLBACK_EVIDENCE' && <Badge>저장 근거 요약</Badge>}
      <time className="muted mono" dateTime={item.as_of}>{kst(item.as_of)} KST 기준</time>
    </div>
    <h3 className="market-headline">{headline(item)}</h3>
  </>
}

export function Issues({ issues, compact = false }: { issues: Issue[]; compact?: boolean }) {
  return <ol className={compact ? 'market-issues compact' : 'market-issues'}>
    {issues.map((issue, index) => <li key={index}>
      <span className="market-number">{index + 1}</span>
      <div className={compact ? 'cluster' : 'stack'}>
        <strong>{issue.title}</strong>
        {!compact && issue.detail && <p>{issue.detail}</p>}
        {!!issue.stocks?.length && <div className="cluster" aria-label="관련주">
          {issue.stocks.map(stock => <Badge key={stock.symbol}>
            {stock.name || stock.symbol} {stock.change_pct != null && <Pnl value={stock.change_pct} format={percent} />}
          </Badge>)}
        </div>}
      </div>
    </li>)}
  </ol>
}

export function MarketBriefings() {
  const { data, latest, loading, error } = useBriefings()
  return <Panel title="시황 브리핑" actions={<AppLink className="action-link" href="/market">증시 전체 보기 ↗</AppLink>}>
    <ResourceState loading={loading} error={error} />
    {data && !latest && <Empty>{unavailableReason(data.reason, '저장된 브리핑이 없습니다.')}</Empty>}
    {latest && <>
      <div className="stack market-preview"><BriefingHeader item={latest} /></div>
      {!!latest.issues?.length && <>
        <h3>지금 뜨는 이슈 TOP 3</h3>
        <Issues issues={latest.issues.slice(0, 3)} compact />
      </>}
    </>}
  </Panel>
}
