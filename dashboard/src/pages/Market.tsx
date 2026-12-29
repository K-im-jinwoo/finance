import { useRef, useState } from 'react'
import { unavailableReason } from '../api/phaseB'
import {
  BriefingHeader, headline, Issues, phaseKeys, phases, useBriefings, type Briefing, type Phase,
} from '../components/MarketBriefings'
import { Empty, Panel, Pnl, ResourceState, Table } from '../components/ui'
import { kst, percent, turnoverText } from '../utils/formatters'

const rankings = [
  ['gainers', '상승 상위'], ['turnover', '거래대금 상위'], ['losers', '하락 상위'],
] as const

function Movers({ movers }: { movers: NonNullable<Briefing['movers']> }) {
  const [ranking, setRanking] = useState<typeof rankings[number][0]>('gainers')
  const rows = movers[ranking]
  return <Panel title="주도 종목 스냅샷" actions={movers.session && <span className="muted">{movers.session} 기준</span>}>
    <div className="cluster market-tabs" role="group" aria-label="종목 순위">
      {rankings.map(([key, label]) => <button key={key} aria-pressed={ranking === key}
        onClick={() => setRanking(key)}>{label}</button>)}
    </div>
    {rows?.length ? <Table label="주도 종목" columns={['종목', '등락률', '추정 거래대금']} numericColumns={[1, 2]}>
      {rows.map(stock => <tr key={stock.symbol}>
        <td>{stock.name} <span className="muted mono">{stock.symbol}</span></td>
        <td><Pnl value={stock.change_pct} format={percent} /></td>
        <td>{turnoverText(stock.turnover)}</td>
      </tr>)}
    </Table> : <Empty>저장된 순위가 없습니다.</Empty>}
  </Panel>
}

function Detail({ item }: { item: Briefing }) {
  return <>
    <Panel title="시황 브리핑">
      <BriefingHeader item={item} />
    </Panel>
    {!!item.issues?.length && <Panel title="지금 뜨는 이슈"><Issues issues={item.issues} /></Panel>}
    {!!item.checkpoints?.length && <Panel title="체크포인트 / 주의점">
      <ul className="stack">{item.checkpoints.map((point, i) => <li key={i}>{point}</li>)}</ul>
    </Panel>}
    {item.movers && rankings.some(([key]) => item.movers?.[key]?.length) && <Movers movers={item.movers} />}
    <details className="system-details" open={!item.headline && item.summary.trim() !== headline(item)}>
      <summary>원문 브리핑</summary>
      <p className="market-original">{item.summary}</p>
    </details>
  </>
}

export default function Market() {
  const { data, loading, error, history, latest, current } = useBriefings()
  const [phase, setPhase] = useState<Phase | 'ALL'>('ALL')
  const [historyId, setHistoryId] = useState<string>()
  const heading = useRef<HTMLHeadingElement>(null)
  const item = historyId != null ? history.find(entry => entry.id === historyId)
    : phase === 'ALL' ? latest : current.find(entry => entry.phase === phase) ?? history.find(entry => entry.phase === phase)

  return <div className="stack">
    <h1 ref={heading} tabIndex={-1}>증시</h1>
    <div className="cluster market-tabs" role="group" aria-label="브리핑 시간대">
      {(['ALL', ...phaseKeys] as const).map(key => <button key={key} aria-pressed={historyId == null && phase === key}
        onClick={() => { setHistoryId(undefined); setPhase(key) }}>
        {key === 'ALL' ? '전체 최신' : phases[key]}
      </button>)}
    </div>
    <ResourceState loading={loading} error={error} />
    {data && !item && <Empty>{historyId != null ? '이력이 갱신됐습니다. 다른 브리핑을 선택해 주세요.'
      : unavailableReason(data.reason, '저장된 브리핑이 없습니다.')}</Empty>}
    {item && <Detail key={item.id ?? item.phase + item.as_of} item={item} />}
    {!!history.length && <Panel title="최근 브리핑 이력">
      {history.map(entry => <button className="market-history" key={entry.id} aria-pressed={entry.id === item?.id}
        onClick={() => { setHistoryId(entry.id); heading.current?.focus() }}>
        <time className="mono muted" dateTime={entry.as_of}>{kst(entry.as_of)} KST</time>
        <strong>{phases[entry.phase]}</strong>
        <span>{headline(entry)}</span>
      </button>)}
    </Panel>}
  </div>
}
