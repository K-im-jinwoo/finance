import { useResource } from '../api/client'
import { unavailableReason, type Presence } from '../api/phaseB'
import { kst, percent } from '../utils/formatters'
import { AppLink } from './AppLink'
import type { ThemeSummary } from './ThemeMap'
import { Badge, Empty, Panel, Pnl, ResourceState } from './ui'

export const issueTitles = { PRE_MARKET: '오늘 볼 이슈', INTRADAY: '지금 뜨는 이슈', CLOSE: '오늘 뜬 이슈' }
export const phases = { PRE_MARKET: '장전', INTRADAY: '장중', CLOSE: '장마감' }
export type Phase = keyof typeof phases
export const phaseKeys = Object.keys(phases) as Phase[]
export type Stock = {
  name: string; symbol: string; change_pct?: number | null; turnover?: number | null
  description?: string; reason?: string; theme?: string; themes?: string[]; sector?: string; relationship?: string
}
type Issue = { title: string; detail?: string; stocks?: Stock[] }
type Distribution = {
  session: string; buckets: { label: string; count: number }[]
  up: number; flat: number; down: number; equal_weight_avg_pct: number | null
  kospi_count?: number; kosdaq_count?: number; universe_count?: number; coverage_pct?: number
  source?: 'KRX_DELAYED' | 'KRX_EOD' | 'OHLCV' | 'INTRADAY_SAMPLE'; delayed?: boolean
}
export type Section<T> = { present: false } | ({ present: true } & T)
export const markets = { kospi: '코스피', kosdaq: '코스닥' }
export type MarketKey = keyof typeof markets
type MarketIndex = { value: number; change_pct: number; equal_avg_pct?: number | null; stock_count?: number; as_of?: string }
type Buy = Stock & { net_buy: number }
type Flow = { foreign?: number; institution?: number; retail?: number }
type MarketOverview = Partial<Record<MarketKey, MarketIndex>> & {
  as_of: string; session: string; investor_flow: Partial<Record<MarketKey, Flow>>
  foreign_top_buys: Buy[]; institution_top_buys: Buy[]; dual_buys: Buy[]
}
type Snapshot = Section<{
  as_of: string; first_quote_at: string; last_quote_at: string; base_session: string | null
  up_count: number; down_count: number; count: number; universe_count: number; summary: string; leaders: Stock[]
}>
type RecordBody = {
  as_of: string
  observed_at?: string
  summary: string
  headline?: string
  highlights?: string[]
  data_status?: {
    news_count?: number; schedule_count?: number; distribution_present?: boolean
    after_hours?: 'PENDING' | 'OBSERVED' | 'UNAVAILABLE'
  }
  us_market?: Section<{
    as_of: string; summary: string; indices: (MarketIndex & { code: string; name: string })[]
    featured: Stock[]
  }>
  market_overview?: Section<MarketOverview>
  theme_summary?: Section<ThemeSummary>
  pre_market?: Snapshot
  intraday_snapshot?: Snapshot
  after_hours?: Snapshot
  distribution?: Section<Distribution>
  upper_limits?: Section<{ session: string; count: number; leaders: Stock[]; others: string[] }>
  news_keywords?: { keyword: string; summary: string; symbol?: string }[]
  disclosures_news?: (Stock & { kind: 'DISCLOSURE' | 'NEWS'; title: string; summary?: string; published_at?: string })[]
  issue_followup?: (Stock & { prev_pct?: number | null; current_pct?: number | null; prev_as_of?: string })[]
  schedule?: { date: string; time?: string; kind: string; label: string }[]
  generator?: 'HERMES_AI' | 'FALLBACK_EVIDENCE'
  issues?: Issue[]
  checkpoints?: string[]
  movers?: { session?: string | null; gainers?: Stock[]; turnover?: Stock[]; losers?: Stock[]; turnover_basis?: 'ACTUAL' | 'ESTIMATED' }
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

function RelatedStocks({ rows }: { rows: Stock[] }) {
  return <ul className="market-related" aria-label="관련주">
    {rows.map(stock => {
      const name = stock.name || stock.symbol
      const role = stock.description || stock.sector
      return <li key={stock.symbol} className="market-stock-row">
        <span className="market-monogram" aria-hidden="true">{name.match(/^[a-z]{1,2}/i)?.[0].toUpperCase() ?? Array.from(name)[0]}</span>
        <div className="market-company">
          <div className="cluster">
            <strong>{name}</strong>
            {stock.relationship && <span className="market-relationship">{stock.relationship}</span>}
          </div>
          {role && <span className="muted">{role}</span>}
        </div>
        <span className="market-rate"><Pnl value={stock.change_pct} format={percent} emptyText="—" /></span>
      </li>
    })}
  </ul>
}

export function Issues({ issues, compact = false }: { issues: Issue[]; compact?: boolean }) {
  return <ol className={compact ? 'market-issues compact' : 'market-issues'}>
    {issues.map((issue, index) => <li key={index}>
      <span className="market-number">{index + 1}</span>
      <div className={compact ? 'cluster' : 'stack'}>
        <strong>{issue.title}</strong>
        {!compact && issue.detail && <p>{issue.detail}</p>}
        {!!issue.stocks?.length && (compact
          ? <div className="cluster" aria-label="관련주">
            {issue.stocks.map(stock => <Badge key={stock.symbol}>{stock.name || stock.symbol}
              {stock.change_pct != null && <> <Pnl value={stock.change_pct} format={percent} /></>}
            </Badge>)}
          </div>
          : <RelatedStocks rows={issue.stocks} />)}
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
        <h3>{issueTitles[latest.phase]} TOP 3</h3>
        <Issues issues={latest.issues.slice(0, 3)} compact />
      </>}
    </>}
  </Panel>
}
