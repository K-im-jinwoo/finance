import { useEffect, useRef, useState } from 'react'
import { numeric, percent } from '../utils/formatters'
import { Panel, Pnl } from './ui'

export type ThemeTile = {
  theme: string
  avg_change_pct: number
  weight: number
  count: number
  leader_symbol: string
  leader_name: string
  leader_change_pct?: number
  up_ratio_pct?: number
  up_count?: number
  news_count?: number
  members?: { symbol: string; name: string; change_pct: number }[]
}

export type ThemeSummary = {
  delayed?: boolean
  session: string; classified_count: number; total_count: number
  theme_map: ThemeTile[]; strong_themes?: ThemeTile[]; weak_themes?: ThemeTile[]
  leading_method?: 'ABS_MEAN_V1'
  leading_themes?: ThemeTile[]; sector_map?: ThemeTile[]
}

type Box = { left: number; top: number; width: number; height: number }
type Weighted = { tile: ThemeTile; size: number }
type Cell = Box & { tile: ThemeTile }
const minWidth = 90
const minHeight = 64

// Leave enough space on both sides of each cut for a name and an unclipped percentage.
function partition(rows: Weighted[], box: Box): Cell[] {
  if (rows.length === 1) return [{ ...box, tile: rows[0].tile }]
  const total = rows.reduce((sum, row) => sum + row.size, 0)
  const across = box.width >= 2 * minWidth && (box.width > box.height * 1.55 || box.height < 2 * minHeight)
  const length = across ? box.width : box.height
  const unit = across ? minWidth : minHeight
  const capacity = Math.floor(across ? box.height / minHeight : box.width / minWidth)
  let split = 1
  let cut = length / 2
  let best = Infinity
  let partial = 0
  for (let i = 1; i < rows.length; i++) {
    partial += rows[i - 1].size
    const lower = Math.ceil(i / capacity) * unit
    const upper = length - Math.ceil((rows.length - i) / capacity) * unit
    const distance = Math.abs(partial / total - 0.5)
    if (lower > upper || distance >= best) continue
    best = distance
    split = i
    cut = Math.max(lower, Math.min(upper, length * partial / total))
  }
  const a = { ...box }
  const b = { ...box }
  if (across) {
    a.width = cut
    b.left += cut
    b.width -= cut
  } else {
    a.height = cut
    b.top += cut
    b.height -= cut
  }
  return [...partition(rows.slice(0, split), a), ...partition(rows.slice(split), b)]
}

// Grow a strip along the shorter edge while its worst aspect ratio improves.
function squarify(rows: Weighted[], box: Box): Cell[] {
  if (rows.length === 1) return [{ ...box, tile: rows[0].tile }]
  const vertical = box.width >= box.height
  const edge = vertical ? box.height : box.width
  const scale = box.width * box.height / rows.reduce((sum, row) => sum + row.size, 0)
  let area = 0
  let worst = Infinity
  let count = 0
  for (const row of rows) {
    const next = area + row.size * scale
    const thickness = next / edge
    // Input is ranked by descending absolute mean, so the endpoints are the extremes.
    const ratio = Math.max(rows[0].size * scale / thickness ** 2, thickness ** 2 / (row.size * scale))
    if (ratio > worst) break
    area = next
    worst = ratio
    count++
  }
  const thickness = area / edge
  let offset = 0
  const strip = rows.slice(0, count).map(({ tile, size }) => {
    const length = size * scale / thickness
    const cell = vertical
      ? { tile, left: box.left, top: box.top + offset, width: thickness, height: length }
      : { tile, left: box.left + offset, top: box.top, width: length, height: thickness }
    offset += length
    return cell
  })
  if (count === rows.length) return strip
  const rest = vertical
    ? { ...box, left: box.left + thickness, width: box.width - thickness }
    : { ...box, top: box.top + thickness, height: box.height - thickness }
  return [...strip, ...squarify(rows.slice(count), rest)]
}

function validTile(tile: ThemeTile) {
  return tile.weight > 0 && Number.isFinite(tile.weight) && Number.isFinite(tile.avg_change_pct)
}

function TileDetail({ tile }: { tile: ThemeTile }) {
  const peers = tile.members?.filter(row => row.symbol !== tile.leader_symbol).slice(0, 3) ?? []
  return <div className="market-map-detail stack" role="status" aria-atomic="true">
    <div className="cluster">
      <strong>{tile.theme}</strong>
      <span className="muted">평균 등락률</span><Pnl value={tile.avg_change_pct} format={percent} />
      <span>{numeric(tile.count)}종목</span>
      {tile.up_ratio_pct != null && <span>상승 비율 {percent(tile.up_ratio_pct)}
        {tile.up_count != null && ' (' + numeric(tile.up_count) + '종목)'}</span>}
      {!!tile.news_count && <span className="muted">뉴스 {numeric(tile.news_count)}건</span>}
    </div>
    <ul className="market-map-members" aria-label="대표주 및 주요 동반주">
      {[{ symbol: tile.leader_symbol, name: tile.leader_name, change_pct: tile.leader_change_pct }, ...peers].map((row, i) =>
        <li key={row.symbol}>
          <span className="muted">{i === 0 ? '대표주' : '동반주'}</span>
          <span className="cluster"><strong>{row.name}</strong><span className="muted mono">{row.symbol}</span></span>
          {row.change_pct != null && <Pnl value={row.change_pct} format={percent} />}
        </li>)}
    </ul>
  </div>
}

export function ThemeMap({ data, live, title = '지금 테마맵', previous, delayed }: {
  data: ThemeSummary; live: boolean; title?: string; previous?: boolean; delayed?: boolean
}) {
  const figure = useRef<HTMLElement>(null)
  const [width, setWidth] = useState(720)
  const [selected, setSelected] = useState('')
  const [hovered, setHovered] = useState('')
  const [mode, setMode] = useState<'leading' | 'sector'>('leading')
  const [expanded, setExpanded] = useState(false)
  useEffect(() => {
    if (!figure.current || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(200, Math.round(entry.contentRect.width))))
    observer.observe(figure.current)
    return () => observer.disconnect()
  }, [])

  const leading = data.leading_themes?.filter(tile => validTile(tile) &&
    (data.leading_method !== 'ABS_MEAN_V1' || tile.avg_change_pct !== 0)) ?? []
  const sectors = data.sector_map?.filter(validTile) ?? []
  const legacy = data.theme_map.filter(validTile)
  const secondary = sectors.length ? sectors : legacy
  const showLeading = !!leading.length && (mode === 'leading' || !secondary.length)
  const showSectors = !showLeading && !!sectors.length
  const isAbsMean = showLeading && data.leading_method === 'ABS_MEAN_V1'
  const source = isAbsMean ? leading.slice(0, 16) : showLeading ? leading : secondary
  const limit = isAbsMean ? 12 : 16
  const tiles = source.slice(0, expanded ? 64 : limit)
  if (!tiles.length) return null
  function switchMap(next: typeof mode) {
    setMode(next)
    setSelected('')
    setHovered('')
    setExpanded(false)
  }
  const pinned = tiles.find(tile => tile.theme === selected) ?? tiles[0]
  const active = tiles.find(tile => tile.theme === hovered) ?? pinned
  const columns = Math.max(2, Math.min(5, Math.floor(width / 145)))
  const height = Math.max(144, Math.ceil(tiles.length / columns) * 116,
    Math.ceil(tiles.length / Math.floor(width / minWidth)) * minHeight)
  const minimum = isAbsMean ? 0 : tiles.reduce((total, tile) => total + tile.weight, 0) / tiles.length * 0.45
  const rows = tiles.map(tile => ({ tile, size: isAbsMean ? Math.abs(tile.avg_change_pct) : Math.max(minimum, tile.weight) }))
  const box = { width, height, top: 0, left: 0 }
  const cells = isAbsMean ? squarify(rows, box) : partition(rows, box)
  const listView = isAbsMean && (width < 340 || cells.some(cell => cell.width < 40 || cell.height < 24))

  const basis = !previous && delayed ? 'KRX 20분 지연 기준' : live ? '12:00 관측' : '일봉 기준'
  return <Panel title={title} actions={<span className="muted">{previous && '직전 거래일 · '}{data.session} {basis}</span>}>
    {!!leading.length && !!secondary.length && <div className="cluster market-tabs" role="group" aria-label="지도 선택">
      <button type="button" aria-pressed={showLeading} onClick={() => switchMap('leading')}>주도 테마맵</button>
      <button type="button" aria-pressed={!showLeading} onClick={() => switchMap('sector')}>업종맵</button>
    </div>}
    <figure ref={figure} className="market-map">
      <figcaption className="muted">
        {isAbsMean ? '같은 테마에 속한 종목의 평균 등락률입니다. 면적은 평균 등락률의 절댓값에 비례하며, 한 종목이 여러 테마에 포함될 수 있습니다.'
          : showLeading ? '2종목 이상인 투자 테마의 평균 등락률입니다. 면적은 등락 폭과 방향, 거래대금, 뉴스 수를 반영합니다.'
          : <>{showSectors ? 'KRX 업종' : '대표 분류'} · {numeric(data.total_count)}종목 중{' '}
            {numeric(showSectors ? sectors.reduce((n, row) => n + row.count, 0) : data.classified_count)}종목 분류 · 면적은 종목 수와 평균 변동 폭을 반영합니다.</>}
      </figcaption>
      <div className={listView ? 'market-map-list' : 'market-map-plot'} role="group" aria-label={showSectors ? '업종별 평균 등락률' : '테마별 평균 등락률'} style={listView ? undefined : { height }}
        onMouseLeave={() => setHovered('')}>
        {cells.map(({ tile, width: w, height: h, top, left }) => {
          const value = tile.avg_change_pct
          const change = (value > 0 ? '+' : '') + percent(value)
          const tone = value > 0 ? 'up' : value < 0 ? 'down' : 'flat'
          const tier = Math.abs(value) < 3 ? 1 : Math.abs(value) < 10 ? 2 : 3
          const label = [tile.theme, change, tile.count + '종목', '대표주 ' + tile.leader_name, tile.leader_symbol].join(' · ')
          const select = () => { setSelected(tile.theme); setHovered('') }
          return <button key={tile.theme} type="button" className={'market-tile tile-' + tone + (isAbsMean ? ' tile-solid tier-' + tier : '')}
            style={listView ? undefined : { left: left / width * 100 + '%', top, width: w / width * 100 + '%', height: h }}
            aria-label={label} aria-pressed={pinned === tile} title={label}
            onMouseEnter={() => setHovered(tile.theme)} onFocus={select} onClick={select}>
            <span className="market-tile-name">{tile.theme}</span>
            <strong>{change}</strong>
            {!listView && h >= 90 && w >= 100 && <span className="market-tile-leader">{tile.leader_name}</span>}
          </button>
        })}
      </div>
      {source.length > limit && <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? '상위 ' + limit + '개만 보기' : '전체 ' + source.length + (showLeading ? '개 테마 보기' : '개 업종 보기')}
      </button>}
      <TileDetail tile={active} />
    </figure>
  </Panel>
}
