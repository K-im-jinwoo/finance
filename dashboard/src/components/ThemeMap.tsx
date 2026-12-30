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
}

export type ThemeSummary = {
  delayed?: boolean
  session: string; classified_count: number; total_count: number
  theme_map: ThemeTile[]; strong_themes: ThemeTile[]; weak_themes: ThemeTile[]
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

export function ThemeMap({ data, live, title = '지금 테마맵', previous, delayed }: {
  data: ThemeSummary; live: boolean; title?: string; previous?: boolean; delayed?: boolean
}) {
  const figure = useRef<HTMLElement>(null)
  const [width, setWidth] = useState(720)
  const [selected, setSelected] = useState('')
  const [hovered, setHovered] = useState('')
  useEffect(() => {
    if (!figure.current || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(200, Math.round(entry.contentRect.width))))
    observer.observe(figure.current)
    return () => observer.disconnect()
  }, [])

  const tiles = data.theme_map.filter(tile => tile.weight > 0 && Number.isFinite(tile.weight)
    && Number.isFinite(tile.avg_change_pct)).slice(0, 16)
  if (!tiles.length) return null
  const pinned = tiles.find(tile => tile.theme === selected) ?? tiles[0]
  const active = tiles.find(tile => tile.theme === hovered) ?? pinned
  const columns = Math.max(2, Math.min(5, Math.floor(width / 145)))
  const height = Math.max(144, Math.ceil(tiles.length / columns) * 116,
    Math.ceil(tiles.length / Math.floor(width / minWidth)) * minHeight)
  const minimum = tiles.reduce((total, tile) => total + tile.weight, 0) / tiles.length * 0.45
  const rows = tiles.map(tile => ({ tile, size: Math.max(minimum, tile.weight) }))
  const cells = partition(rows, { width, height, top: 0, left: 0 })

  const basis = !previous && delayed ? 'KRX 20분 지연 기준' : live ? '12:00 관측' : '일봉 기준'
  return <Panel title={title} actions={<span className="muted">{previous && '직전 거래일 · '}{data.session} {basis}</span>}>
    <figure ref={figure} className="market-map">
      <figcaption className="muted">
        {numeric(data.total_count)}종목 중 {numeric(data.classified_count)}종목 분류 · 면적은 종목 수와 평균 변동 폭을 반영합니다.
      </figcaption>
      <div className="market-map-plot" role="group" aria-label="테마별 평균 등락률" style={{ height }}
        onMouseLeave={() => setHovered('')}>
        {cells.map(({ tile, width: w, height: h, top, left }) => {
          const value = tile.avg_change_pct
          const change = (value > 0 ? '+' : '') + percent(value)
          const tone = value > 0 ? 'up' : value < 0 ? 'down' : 'flat'
          const label = [tile.theme, change, tile.count + '종목', '대표주 ' + tile.leader_name, tile.leader_symbol].join(' · ')
          const select = () => { setSelected(tile.theme); setHovered('') }
          return <button key={tile.theme} type="button" className={'market-tile tile-' + tone}
            style={{ left: left / width * 100 + '%', top, width: w / width * 100 + '%', height: h }}
            aria-label={label} aria-pressed={pinned === tile} title={label}
            onMouseEnter={() => setHovered(tile.theme)} onFocus={select} onClick={select}>
            <span className="market-tile-name">{tile.theme}</span>
            <strong>{change}</strong>
            {h >= 90 && w >= 100 && <span className="market-tile-leader">{tile.leader_name}</span>}
          </button>
        })}
      </div>
      <div className="cluster market-map-detail" role="status">
        <strong>{active.theme}</strong><Pnl value={active.avg_change_pct} format={percent} />
        <span>{numeric(active.count)}종목</span>
        <span className="muted">대표주</span><strong>{active.leader_name}</strong>
        <span className="muted mono">{active.leader_symbol}</span>
      </div>
    </figure>
  </Panel>
}
