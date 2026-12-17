import { ArrowDown, ArrowUp, ArrowUpDown, ChevronDown, X } from 'lucide-react'
import { Children, cloneElement, Component, isValidElement, useEffect, useId, useRef } from 'react'
import type { ComponentProps, ReactNode } from 'react'
import { money, numeric, summaryMoney } from '../utils/formatters'

type Tone = 'ok' | 'warn' | 'danger' | 'unknown'

export function Badge({ children, tone = 'unknown' }: { children: ReactNode; tone?: Tone }) {
  return <span className={'badge badge-' + tone}>{children}</span>
}

export function Skeleton({ label = '자료 불러오는 중' }: { label?: string }) {
  return <div className="stack skeleton-list" role="status" aria-label={label}>
    <span aria-hidden="true" /><span aria-hidden="true" /><span aria-hidden="true" />
  </div>
}

export function SummaryMoney({ value, signed = false }: { value: unknown; signed?: boolean }) {
  return <span className="amount" title={money(value, signed)}>{summaryMoney(value, signed)}</span>
}

export function Select(props: ComponentProps<'select'>) {
  return <span className="select-control">
    <select {...props} />
    <ChevronDown className="select-chevron" size={14} aria-hidden="true" focusable="false" />
  </span>
}

export function Panel({ title, children, actions }: { title: ReactNode; children: ReactNode; actions?: ReactNode }) {
  const id = useId()
  return <section className="panel" aria-labelledby={id}>
    <header className="section-header">
      <h2 id={id}>{title}</h2>
      {actions != null && <div className="cluster">{actions}</div>}
    </header>
    <div className="panel-content stack">{children}</div>
  </section>
}

export class PageErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    if (!this.state.failed) return this.props.children
    return <Panel title="화면을 불러오지 못했습니다">
      <p className="notice notice-danger" role="alert">화면을 표시하는 중 오류가 발생했습니다.</p>
      <div className="cluster">
        <button type="button" onClick={() => this.setState({ failed: false })}>다시 시도</button>
      </div>
    </Panel>
  }
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>
}

export function ResourceState({ loading, error }: { loading: boolean; error: string | null }) {
  if (!loading && !error) return null
  return error ? <p className="notice notice-danger" role="status">{error}</p> : <Skeleton />
}

export function Pnl({ value, format = numeric, signedText, emptyText = '확인 불가' }: {
  value: number | null | undefined
  format?: (value: number) => string
  signedText?: string
  emptyText?: string
}) {
  if (value == null || !Number.isFinite(value)) return <span className="muted">{emptyText}</span>
  const positive = value > 0
  const negative = value < 0
  const Icon = positive ? ArrowUp : ArrowDown
  const text = signedText ?? ((positive ? '+' : negative ? '-' : '') + format(Math.abs(value)))
  const tone = positive ? 'up' : negative ? 'down' : 'flat'
  return <span className={'pnl pnl-' + tone} title={format === summaryMoney ? money(value, true) : undefined}>
    {(positive || negative) && <Icon size={15} aria-hidden="true" />}
    <span>{text}</span>
  </span>
}

type Sort = {
  column: number
  direction: 'ascending' | 'descending'
  sortableColumns: number[]
  onChange: (column: number) => void
}

export function Table({ label, columns, children, sort, numericColumns, stickyFirstColumn, className }: {
  label: string; columns: string[]; children: ReactNode; sort?: Sort; numericColumns?: number[]; stickyFirstColumn?: boolean; className?: string
}) {
  const rows = numericColumns ? Children.map(children, row => {
    if (!isValidElement<{ children: ReactNode }>(row) || row.type !== 'tr') return row
    return cloneElement(row, {}, Children.map(row.props.children, (cell, index) => {
      if (!numericColumns.includes(index) || !isValidElement<{ className?: string }>(cell)) return cell
      return cloneElement(cell, { className: [cell.props.className, 'num'].filter(Boolean).join(' ') })
    }))
  }) : children
  return <div className={['table-scroll', stickyFirstColumn && 'table-sticky-col', className].filter(Boolean).join(' ')}
    role="region" aria-label={label + ' 스크롤 영역'} tabIndex={0}>
    <table aria-label={label}>
      <thead>
        <tr>{columns.map((title, index) => {
          const direction = sort?.column === index ? sort.direction : undefined
          return <th key={title} scope="col" aria-sort={direction} className={numericColumns?.includes(index) ? 'num' : undefined}>
            {sort?.sortableColumns.includes(index)
              ? <button className="table-sort" onClick={() => sort.onChange(index)}>
                  {title} {direction === 'ascending' && <ArrowUp size={14} aria-hidden="true" />}
                  {direction === 'descending' && <ArrowDown size={14} aria-hidden="true" />}
                  {!direction && <ArrowUpDown className="table-sort-indicator" size={12} aria-hidden="true" />}
                </button>
              : title}
          </th>
        })}</tr>
      </thead>
      <tbody>{rows}</tbody>
    </table>
  </div>
}

export function MetricGrid({ metrics }: { metrics: { label: string; value: ReactNode; detail?: ReactNode }[] }) {
  return <dl className="metric-grid" data-metric-count={metrics.length}>
    {metrics.map(({ label, value, detail }) => <div key={label} className="metric">
      <dt>{label}</dt>
      <dd className="metric-value">{value}</dd>
      {detail != null && <dd className="metric-detail">{detail}</dd>}
    </div>)}
  </dl>
}

export function Drawer({ title, children, onClose }: { title: ReactNode; children: ReactNode; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const id = useId()

  useEffect(() => {
    const element = dialog.current
    const previousFocus = document.activeElement
    if (!element) return
    if (element.showModal) element.showModal()
    else element.setAttribute('open', '')
    return () => {
      if (element.close) element.close()
      if (previousFocus instanceof HTMLElement && document.contains(previousFocus)) previousFocus.focus()
    }
  }, [])

  return <dialog className="drawer" ref={dialog} aria-labelledby={id} onCancel={event => {
    event.preventDefault()
    onClose()
  }}>
    <header className="section-header">
      <h2 id={id}>{title}</h2>
      <button className="icon-button" aria-label="상세 닫기" onClick={onClose}><X size={20} /></button>
    </header>
    <div className="drawer-content stack">{children}</div>
  </dialog>
}
