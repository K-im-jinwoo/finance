import { useEffect, useRef, useState } from 'react'
import { unavailableReason } from '../api/phaseB'
import {
  BriefingHeader, headline, Issues, issueTitles, markets, phaseKeys, phases, useBriefings, type Briefing, type MarketKey, type Phase,
} from '../components/MarketBriefings'
import { ThemeMap, type ThemeSummary } from '../components/ThemeMap'
import { Badge, Empty, Panel, Pnl, ResourceState, Table } from '../components/ui'
import { kst, numeric, percent, summaryMoney, turnoverText } from '../utils/formatters'

const sessionDate = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit',
})
const dayOf = (item: Briefing) => sessionDate.format(new Date(item.as_of))
const checks = { PRE_MARKET: '오늘 체크할 것', INTRADAY: '마감까지 볼 것', CLOSE: '내일 볼 것' }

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
    {rows?.length ? <Table label="주도 종목" columns={['종목', '등락률', movers.turnover_basis === 'ACTUAL' ? '거래대금' : '추정 거래대금']} numericColumns={[1, 2]}>
      {rows.map(stock => <tr key={stock.symbol}>
        <td>{stock.name} <span className="muted mono">{stock.symbol}</span></td>
        <td><Pnl value={stock.change_pct} format={percent} /></td>
        <td>{turnoverText(stock.turnover)}</td>
      </tr>)}
    </Table> : <Empty>저장된 순위가 없습니다.</Empty>}
  </Panel>
}

function UsMarket({ item }: { item: Briefing }) {
  const snapshot = item.us_market
  if (!snapshot?.present) return null
  return <Panel title="간밤 미국장" actions={<time className="muted" dateTime={snapshot.as_of}>{kst(snapshot.as_of)} KST</time>}>
    <div className="market-indices">
      {snapshot.indices.map(index => <div key={index.code} className="market-entry">
        <span className="muted">{index.name}</span>
        <div className="cluster"><strong>{numeric(index.value)}</strong><Pnl value={index.change_pct} format={percent} /></div>
      </div>)}
    </div>
    {!!snapshot.featured.length && <div className="cluster" aria-label="미국 특징주">
      {snapshot.featured.map(stock => <Badge key={stock.symbol}>{stock.name} <Pnl value={stock.change_pct} format={percent} /></Badge>)}
    </div>}
  </Panel>
}

const marketTitles = { PRE_MARKET: '어제 국장', INTRADAY: '지금 시장', CLOSE: '오늘 시장' }
const marketKeys = Object.keys(markets) as MarketKey[]
const buyGroups = [
  ['foreign_top_buys', '외국인 순매수 TOP 3'], ['institution_top_buys', '기관 순매수 TOP 3'],
  ['dual_buys', '외국인·기관 쌍끌이 종목'],
] as const

function ThemeLeaders({ themes }: { themes: ThemeSummary }) {
  return <>
    <span className="muted">{themes.session} · 분류 종목 동일가중 평균</span>
    {([['강한 테마', themes.strong_themes ?? []], ['약한 테마', themes.weak_themes ?? []]] as const).map(([label, rows]) =>
      <div className="cluster" key={label}>
        <h3>{label}</h3>
        {rows.length ? rows.map(row =>
          <Badge key={row.theme}>{row.theme} <Pnl value={row.avg_change_pct} format={percent} /></Badge>
        ) : <span className="muted">해당 테마 없음</span>}
      </div>)}
  </>
}

function DomesticMarket({ item }: { item: Briefing }) {
  const overview = item.market_overview
  const themes = item.phase === 'PRE_MARKET' && item.theme_summary?.present
    && (item.theme_summary.strong_themes?.length || item.theme_summary.weak_themes?.length)
    ? <ThemeLeaders themes={item.theme_summary} /> : null
  if (!overview?.present) return themes && <Panel title={marketTitles[item.phase]}>{themes}</Panel>
  const flows = marketKeys.filter(key => overview.investor_flow[key])
  return <Panel title={marketTitles[item.phase]} actions={<span className="muted">{overview.session} 거래일 · {kst(overview.as_of)} KST 관측</span>}>
    {item.distribution?.present && item.distribution.delayed && <Badge>KRX 20분 지연</Badge>}
    <div className="market-indices">
      {marketKeys.map(key => {
        const index = overview[key]
        return index && <div className="market-entry" key={key}>
          <div className="cluster">
            <h3>{markets[key]}</h3>
            {index.as_of && <time className="muted" dateTime={index.as_of}>{kst(index.as_of).slice(-5)} KST 시세</time>}
          </div>
          <div className="cluster"><strong>{numeric(index.value)}</strong><Pnl value={index.change_pct} format={percent} /></div>
          {index.equal_avg_pct != null && <div className="cluster muted">종목 평균 {index.stock_count != null && <span>({numeric(index.stock_count)}종목)</span>}
            <Pnl value={index.equal_avg_pct} format={percent} /></div>}
        </div>
      })}
    </div>
    {!!flows.length && <>
      <h3>투자자별 순매수</h3>
      <Table label="투자자별 순매수" columns={['시장', '외국인', '기관', '개인']} numericColumns={[1, 2, 3]}>
        {flows.map(key => <tr key={key}>
          <td>{markets[key]}</td>
          {(['foreign', 'institution', 'retail'] as const).map(investor =>
            <td key={investor}><Pnl value={overview.investor_flow[key]?.[investor]} format={summaryMoney} emptyText="—" /></td>)}
        </tr>)}
      </Table>
    </>}
    {buyGroups.map(([key, label]) => !!overview[key].length && (key !== 'dual_buys' || item.phase === 'CLOSE') &&
      <div className="market-entry" key={key}>
        <h3>{label}</h3>
        <div className="cluster">{overview[key].map(stock =>
          <Badge key={stock.symbol}>{stock.name} <Pnl value={stock.net_buy} format={summaryMoney} /></Badge>)}</div>
      </div>)}
    {themes}
  </Panel>
}

function Breadth({ item }: { item: Briefing }) {
  const dist = item.distribution
  if (!dist?.present) return null
  const max = Math.max(1, ...dist.buckets.map(row => row.count))
  return <Panel title="등락률 분포" actions={<span className="muted">{dist.session !== dayOf(item) && '직전 거래일 · '}{dist.session} 기준</span>}>
    <div className="cluster">
      {dist.delayed && <Badge>KRX 20분 지연</Badge>}
      <strong>{(dist.source ? dist.source === 'INTRADAY_SAMPLE' : item.intraday_snapshot?.present) ? '관측 종목 평균' : '전 종목 평균'} <Pnl value={dist.equal_weight_avg_pct} format={percent} /></strong>
      <span className="muted">동일가중 · 비교 가능 {numeric(dist.up + dist.flat + dist.down)}종목</span>
      {dist.kospi_count != null && dist.kosdaq_count != null &&
        <span className="muted">코스피 {numeric(dist.kospi_count)} · 코스닥 {numeric(dist.kosdaq_count)}</span>}
      {dist.coverage_pct != null && dist.universe_count != null &&
        <span className="muted">수집률 {dist.coverage_pct}% ({numeric(dist.up + dist.flat + dist.down)}/{numeric(dist.universe_count)})</span>}
    </div>
    <div className="market-buckets">
      {dist.buckets.map(({ label, count }, index) => <div key={label} className="market-bucket">
        <span>{label}</span>
        <span className="market-track" aria-hidden="true"><span
          className={index < 3 ? 'pnl-up' : index > 3 ? 'pnl-down' : 'pnl-flat'}
          style={{ width: 100 * count / max + '%' }} /></span>
        <span className="num">{numeric(count)}</span>
      </div>)}
    </div>
    <div className="cluster">
      <strong className="pnl-up">상승 {numeric(dist.up)}</strong>
      <span className="muted">보합 {numeric(dist.flat)}</span>
      <strong className="pnl-down">하락 {numeric(dist.down)}</strong>
    </div>
  </Panel>
}

function UpperLimits({ item }: { item: Briefing }) {
  const limits = item.upper_limits
  if (!limits?.present) return null
  return <Panel title={limits.session === dayOf(item) ? '오늘의 상한가' : '직전 거래일 상한가'}
    actions={<Badge>{numeric(limits.count)}종목</Badge>}>
    <p className="muted">{limits.session} · 전일 대비 +29.5% 이상 기준</p>
    {limits.leaders.map(stock => <div className="market-entry" key={stock.symbol}>
      <div className="cluster"><strong>{stock.name}</strong><span className="mono muted">{stock.symbol}</span>
        <Pnl value={stock.change_pct} format={percent} /></div>
      {stock.reason && <p>{stock.reason}</p>}
    </div>)}
    {!!limits.others.length && <p className="muted">그 외 · {limits.others.join(', ')}</p>}
  </Panel>
}

function News({ item }: { item: Briefing }) {
  if (!item.news_keywords?.length && !item.disclosures_news?.length) return null
  return <div className="market-pair">
    {!!item.news_keywords?.length && <Panel title="지금 뉴스 키워드 TOP 4">
      {item.news_keywords.map((row, index) =>
        <div className="market-entry" key={row.keyword}>
          <strong><span className="market-number">{index + 1}</span> {row.keyword}</strong>
          <p>{row.summary}</p>
        </div>)}
    </Panel>}
    {!!item.disclosures_news?.length && <Panel title="오늘 나온 공시·뉴스">
      {item.disclosures_news.map((row, index) =>
        <div className="market-entry" key={index}>
          <div className="cluster">
            <Badge>{row.kind === 'DISCLOSURE' ? '공시' : '뉴스'}</Badge>
            <strong>{row.name}</strong>
            {row.change_pct != null && <Pnl value={row.change_pct} format={percent} />}
            {row.published_at && <time className="muted" dateTime={row.published_at}>{kst(row.published_at).slice(-5)}</time>}
          </div>
          <p>{row.title}</p>
          {row.summary && row.summary !== row.title && <p className="muted">{row.summary}</p>}
        </div>)}
    </Panel>}
  </div>
}

function SnapshotCard({ item }: { item: Briefing }) {
  const snapshot = item.phase === 'CLOSE' ? item.after_hours : item.phase === 'PRE_MARKET' ? item.pre_market : item.intraday_snapshot
  if (!snapshot?.present) return null
  const title = { PRE_MARKET: '지금 프리마켓', INTRADAY: '장중 시세', CLOSE: '시간외에서 오른 종목' }[item.phase]
  return <Panel title={title} actions={<time className="muted" dateTime={snapshot.as_of}>{kst(snapshot.as_of).slice(-5)} KST 기준</time>}>
    <div className="cluster">
      <strong className="pnl-up">오른 종목 {numeric(snapshot.up_count)}</strong>
      <strong className="pnl-down">내린 종목 {numeric(snapshot.down_count)}</strong>
      <span className="muted">{numeric(snapshot.universe_count)}종목 중 {numeric(snapshot.count)}종목 관측</span>
    </div>
    <p className="muted">{snapshot.base_session} 종가 대비 · 체결 시각 {kst(snapshot.first_quote_at).slice(-5)}~{kst(snapshot.last_quote_at).slice(-5)} KST</p>
    {snapshot.leaders.map(stock => <div key={stock.symbol} className="market-entry">
      <div className="cluster">
        <strong>{stock.name}</strong><span className="mono muted">{stock.symbol}</span>
        <Pnl value={stock.change_pct} format={percent} />{stock.theme && <Badge>{stock.theme}</Badge>}
      </div>
      {stock.reason && <p>{stock.reason}</p>}
    </div>)}
    {snapshot.up_count === 0 && <Empty>관측 종목 중 상승한 종목이 없습니다.</Empty>}
  </Panel>
}

function Followup({ item }: { item: Briefing }) {
  if (!item.issue_followup?.length) return null
  const timed = item.issue_followup.every(row => row.prev_as_of)
  const target = item.phase === 'CLOSE' ? '종가' : '지금'
  return <Panel title="아침에 본 이슈, 지금은" actions={<span className="muted">{timed ? '08:30' : '장전 기록'} → {target}</span>}>
    {item.issue_followup.map(row => <div key={row.symbol} className="market-comparison">
      <div><strong>{row.name}</strong><p className="muted">{row.theme}</p></div>
      <div className="cluster">
        <Pnl value={row.prev_pct} format={percent} emptyText="—" /> →
        <Pnl value={row.current_pct} format={percent} emptyText="—" />
        {timed && row.prev_pct != null && row.current_pct != null && <Badge>
          변화 <Pnl value={Math.round((row.current_pct - row.prev_pct) * 100) / 100} format={value => numeric(value, '%p')} />
        </Badge>}
      </div>
    </div>)}
  </Panel>
}

function Schedule({ item }: { item: Briefing }) {
  if (!item.schedule) return null
  const close = item.phase === 'CLOSE'
  const rows = item.schedule.filter(row => close ? row.date > dayOf(item) : row.date === dayOf(item))
  if (!rows.length) return null
  return <Panel title={close ? '내일부터 일정' : '오늘 일정'}>
    {rows.map((row, index) => <div className="cluster" key={index}>
      <time className="muted mono" dateTime={row.date}>{row.date} {row.time}</time>
      {row.kind === 'IPO' && <Badge>IPO</Badge>}
      {row.kind === 'LISTING' && <Badge>신규상장</Badge>}
      <strong>{row.label}</strong>
    </div>)}
  </Panel>
}

function DataStatus({ item }: { item: Briefing }) {
  const status = item.data_status
  if (!status || !Object.keys(status).length) return null
  const afterHours = { PENDING: '18:00 관측 전', OBSERVED: '18:00 관측 완료', UNAVAILABLE: '미관측' }
  return <details className="system-details market-data-status">
    <summary>데이터 상태</summary>
    <div className="cluster">
      {status.news_count != null && <Badge>당일 뉴스 {numeric(status.news_count)}건</Badge>}
      {status.schedule_count != null && <Badge>{item.phase === 'CLOSE' ? '내일부터' : '오늘'} 일정 {numeric(status.schedule_count)}건</Badge>}
      {status.distribution_present != null && <Badge>등락 분포 {status.distribution_present ? '집계 완료' : '미집계'}</Badge>}
      {status.after_hours && <Badge>시간외 {afterHours[status.after_hours]}</Badge>}
    </div>
  </details>
}

function Detail({ item }: { item: Briefing }) {
  const pre = item.phase === 'PRE_MARKET'
  const intraday = item.phase === 'INTRADAY'
  const close = item.phase === 'CLOSE'
  const issues = !!item.issues?.length && <Panel title={issueTitles[item.phase]}><Issues issues={item.issues} /></Panel>
  const glance = !!item.highlights?.length && <div className="market-glance">
    <h3>한눈에 보기</h3>
    <ul>{item.highlights.map((line, index) => <li key={index}>{line}</li>)}</ul>
  </div>
  const checklist = !!item.checkpoints?.length && <Panel title={checks[item.phase]}>
    <ul className="stack">{item.checkpoints.map((point, i) => <li key={i}>{point}</li>)}</ul>
  </Panel>
  const previous = !!item.theme_summary?.present && item.theme_summary.session !== dayOf(item)
  const map = item.theme_summary?.present && <ThemeMap data={item.theme_summary}
    title={previous ? '직전 거래일 테마맵' : intraday ? '지금 테마맵' : '오늘 테마맵'} previous={previous}
    delayed={item.theme_summary.delayed}
    live={intraday && !previous && !!item.intraday_snapshot?.present} />
  const extras = [
    !close && glance,
    pre && item.distribution?.present && <Breadth item={item} />,
    !close && item.upper_limits?.present && <UpperLimits item={item} />,
    (intraday ? item.intraday_snapshot?.present : close && item.after_hours?.present) && <SnapshotCard item={item} />,
    close && !!item.issue_followup?.length && <Followup item={item} />,
    !intraday && !!(item.news_keywords?.length || item.disclosures_news?.length) && <News item={item} />,
    intraday && item.schedule?.some(row => row.date === dayOf(item)) && <Schedule item={item} />,
    item.movers && rankings.some(([key]) => item.movers?.[key]?.length) && <Movers movers={item.movers} />,
  ].filter(Boolean)
  return <>
    <Panel title="시황 브리핑">
      <BriefingHeader item={item} />
      {close && glance}
    </Panel>
    {pre && <><SnapshotCard item={item} /><UsMarket item={item} /></>}
    <DomesticMarket item={item} />
    {pre ? checklist : <Breadth item={item} />}
    {!close && map}
    {issues}
    {intraday && <><Followup item={item} /><News item={item} /></>}
    {close && <>{map}<UpperLimits item={item} /></>}
    {!pre && checklist}
    {!intraday && <Schedule item={item} />}
    <DataStatus item={item} />
    {!!extras.length && <details className="system-details">
      <summary>보조 자료</summary>
      <div className="stack">{extras.map((section, i) => <div key={i}>{section}</div>)}</div>
    </details>}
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
  const archive = useRef<HTMLDetailsElement>(null)
  useEffect(() => {
    const desktop = window.matchMedia?.('(min-width: 1100px)')
    if (!desktop || !archive.current) return
    const resize = () => { if (archive.current) archive.current.open = desktop.matches }
    resize()
    desktop.addEventListener('change', resize)
    return () => desktop.removeEventListener('change', resize)
  }, [!!history.length])
  const item = historyId != null ? history.find(entry => entry.id === historyId)
    : phase === 'ALL' ? latest : current.find(entry => entry.phase === phase) ?? history.find(entry => entry.phase === phase)
  const days = new Map<string, typeof history>()
  for (const entry of history) {
    const day = dayOf(entry)
    if (!days.has(day)) days.set(day, [])
    days.get(day)?.push(entry)
  }

  function chooseHistory(id: string) {
    setHistoryId(id)
    if (archive.current && window.matchMedia?.('(max-width: 1099px)').matches) archive.current.open = false
    heading.current?.focus()
  }

  return <div className="stack market-page">
    <div className="page-heading">
      <h1 ref={heading} tabIndex={-1}>증시</h1>
      <div className="cluster market-tabs" role="group" aria-label="브리핑 시간대">
        {(['ALL', ...phaseKeys] as const).map(key => <button key={key} aria-pressed={historyId == null && phase === key}
          onClick={() => { setHistoryId(undefined); setPhase(key) }}>
          {key === 'ALL' ? '전체 최신' : phases[key]}
        </button>)}
      </div>
    </div>
    <ResourceState loading={loading} error={error} />
    <div className="market-layout">
      {!!history.length && <aside className="market-archive" aria-label="브리핑 이력">
        <details className="system-details" ref={archive} open>
          <summary>최근 브리핑 이력</summary>
          <div className="stack">
            {Array.from(days, ([day, entries]) => <div className="market-day" role="group" aria-label={day} key={day}>
              <h3>{day}</h3>
              {entries.sort((a, b) => phaseKeys.indexOf(b.phase) - phaseKeys.indexOf(a.phase)).map(entry =>
                <button className="market-history" key={entry.id}
                  aria-pressed={entry.id === item?.id || (!item?.id && item?.phase === entry.phase && entry.as_of === item.as_of)}
                  onClick={() => chooseHistory(entry.id)}>
                  <strong>{phases[entry.phase]}</strong>
                  <time className="mono muted" dateTime={entry.as_of}>{kst(entry.as_of).slice(-5)} KST</time>
                  <span>{headline(entry)}</span>
                </button>)}
            </div>)}
          </div>
        </details>
      </aside>}
      <article className="stack market-article" aria-label="브리핑 본문">
        {data && !item && <Empty>{historyId != null ? '이력이 갱신됐습니다. 다른 브리핑을 선택해 주세요.'
          : unavailableReason(data.reason, '저장된 브리핑이 없습니다.')}</Empty>}
        {item && <Detail key={item.id ?? item.phase + item.as_of} item={item} />}
      </article>
    </div>
  </div>
}
