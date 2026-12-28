import { useResource } from '../api/client'
import { unavailableReason, type Presence } from '../api/phaseB'
import { kst } from '../utils/formatters'
import { Empty, Panel, ResourceState } from './ui'

const phases = [['PRE_MARKET', '장전'], ['INTRADAY', '장중'], ['CLOSE', '장마감']] as const
type Briefings = Presence & { briefings?: Record<string, { as_of: string; summary: string }> }

export function MarketBriefings() {
  const { data, loading, error } = useResource<Briefings>('/api/research/briefings')
  return <Panel title="AI 시황 브리핑">
    <ResourceState loading={loading} error={error} />
    {data && !data.present && <Empty>{unavailableReason(data.reason, '저장된 시황을 확인할 수 없습니다.')}</Empty>}
    {data?.present && <>
      <p className="muted">시간대별 최근 저장본 · 기준일이 서로 다를 수 있습니다. (한국 시간)</p>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 240px), 1fr))', gap: 'var(--space-3)' }}>
        {phases.map(([phase, label]) => {
          const item = data.briefings?.[phase]
          return <section className="stack" key={phase}>
            <h3>{label}</h3>
            {item ? <>
              <time className="muted mono" dateTime={item.as_of}>{kst(item.as_of)}</time>
              <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{item.summary}</p>
            </> : <p className="muted">저장된 브리핑 없음</p>}
          </section>
        })}
      </div>
    </>}
  </Panel>
}
