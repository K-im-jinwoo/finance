import { useResource } from '../api/client'
import { unavailableReason } from '../api/phaseB'
import { AppLink } from '../components/AppLink'
import { Badge, Empty, Panel, Pnl, ResourceState, Skeleton, Table } from '../components/ui'
import { compactDate, finite, kst, money, monthDay, numeric, percent } from '../utils/formatters'
import { evidenceText, labelForCode } from '../utils/labels'
import type { DaemonSummary, NewsBudget, OpsData, OpsVerification, SymbolNames } from './opsData'

const labels: Record<string, string> = {
  DRAFT: '초안', APPROVED: '승인', ACTIVE: '유효', REVIEW_REQUIRED: '재검토 필요', INVALIDATED: '무효화',
  FULL_EXIT_REVIEW: '전량 청산 검토', FULL_OR_PARTIAL_EXIT_REVIEW: '전량 또는 일부 청산 검토',
  PARTIAL_PROFIT_REVIEW: '일부 익절 검토', HOLD_REMAINDER_WITH_INVALIDATION: '잔여분 무효화 조건 관리',
  DO_NOT_AVERAGE_DOWN_WITHOUT_REVALIDATION: '재검증 전 추가 매수 보류',
  HOLD_WITH_REVIEW_CONDITIONS: '확인 조건을 지켜보며 보유', NEW_BUY_HOLD: '신규 매수 보류',
  UNKNOWN: '확인 불가', READY: '대기 해제', ACTIVE_COOLDOWN: '다음 수집까지 대기', COOLDOWN: '다음 수집까지 대기',
  WAITING: '대기 중', BLOCKED: '차단', AVAILABLE: '사용 가능', HALTED: '일시 중지',
}

export function statusLabel(value?: string | null) {
  return value ? labels[value] ?? labelForCode(value) : '확인 불가'
}

function yesNo(value?: boolean | null, yes = '예', no = '아니요') {
  return value == null ? '확인 불가' : value ? yes : no
}

function portfolioReturn(value: unknown) {
  const ratio = finite(value)
  return ratio === null ? null : ratio * 100
}

function DetailsList({ title, items }: { title: string; items?: string[] }) {
  return items?.length ? <section className="stack"><h3>{title}</h3><ul className="evidence-list">
    {items.map((item, index) => <li key={index}>{evidenceText(item)}</li>)}
  </ul></section> : null
}

function symbolLabel(symbol: string, names: SymbolNames) {
  const name = names[symbol]?.trim()
  return name ? name + ' ' + symbol : symbol
}

const reviewReasons: Record<string, string> = {
  THESIS_UNAVAILABLE: '등록된 투자 논리가 없습니다.',
  THESIS_REVIEW_REQUIRED: '기존 투자 논리를 먼저 다시 확인해 주세요.',
  SCREENING_UNAVAILABLE: '저장된 종목 평가가 없습니다.',
  PRICE_UNAVAILABLE: '평가에 필요한 가격이 없습니다.',
  REVIEW_INPUT_UNAVAILABLE: '보유 검토에 필요한 자료가 부족합니다.',
}

function Portfolio({ data, names }: { data: OpsData; names: SymbolNames }) {
  const value = data.holdings
  const count = data.holdings_count ?? (value?.present ? value.positions?.length : undefined)
  return <Panel title="보유 현황">
    <div className="cluster">
      <strong>장기 모의계좌 보유 {data.longterm_status === 'NO_ACCOUNT' ? '계좌 미생성'
        : data.longterm_position_count == null ? '자료 없음' : numeric(data.longterm_position_count, '종목')}</strong>
      <AppLink className="action-link" href="/longterm">장기 계좌 보기</AppLink>
    </div>
    <h3>별도 등록 보유 내역 {count == null ? '자료 없음' : numeric(count, '종목')}</h3>
    {!value?.present
      ? <Empty>{unavailableReason(value?.reason, '등록 내역을 불러오지 못했습니다. 잠시 후 다시 확인해 주세요.')}</Empty>
      : <>

        {value.positions?.length ? <>
          <ul className="mobile-cards reason-list">
            {value.positions.map(row => <li key={row.symbol}>
              <strong>{symbolLabel(row.symbol, names)}</strong>
              <p>{numeric(row.quantity, '주')} · 평균 취득가 {money(row.average_price)}</p>
              <p className="muted">{row.brokers.join(' · ') || '증권사 미등록'}</p>
            </li>)}
          </ul>
          <Table className="desktop-table" stickyFirstColumn label="증권사 합산 보유" columns={['종목', '합산 수량', '가중평균 취득가', '증권사']}>
          {value.positions.map(row => <tr key={row.symbol}><th scope="row">{symbolLabel(row.symbol, names)}</th>
            <td className="mono">{numeric(row.quantity, '주')}</td><td className="mono">{money(row.average_price)}</td>
            <td>{row.brokers.join(' · ') || '증권사 미등록'}</td></tr>)}
        </Table></> : null}
        {!!value.items?.length && <details><summary>증권사별 원본 보유 ({value.items.length}건)</summary>
          <Table stickyFirstColumn label="증권사별 원본 보유" columns={['증권사', '종목', '수량', '평균 취득가', '취득일']}>
            {value.items.map(row => <tr key={row.broker + ':' + row.symbol}>
              <th scope="row">{row.broker}</th><td>{symbolLabel(row.symbol, names)}</td>
              <td className="mono">{numeric(row.quantity, '주')}</td><td className="mono">{money(row.average_price)}</td>
              <td className="mono">{row.acquired_on ?? '취득일 미등록'}</td></tr>)}
          </Table>
        </details>}
        {!!value.theses?.length && <section className="stack">
          <h3>투자 논리</h3>
          {value.theses.map(row => <details key={row.thesis_id}>
            <summary>{symbolLabel(row.symbol, names)} · {statusLabel(row.status)}</summary>
            <p className="muted">{kst(row.created_at)}</p>
            <DetailsList title="확인한 사실" items={row.facts} />
            <DetailsList title="가정" items={row.assumptions} />
            <DetailsList title="무효화 조건" items={row.invalidation_conditions} />
            <DetailsList title="추가 확인 조건" items={row.additional_check_conditions} />
          </details>)}
        </section>}
        {!!value.reviews?.length && <section className="stack">
          <h3>보유 검토</h3><ul className="evidence-list">
            {value.reviews.map(row => <li key={row.symbol} className="stack">
              <div className="cluster"><strong>{symbolLabel(row.symbol, names)}</strong>
                <Badge>{row.present === false ? '검토 보류' : statusLabel(row.thesis_status)}</Badge>
                {row.current_price != null && <span className="mono">{money(row.current_price)}</span>}
                {row.return_rate != null && <Pnl value={portfolioReturn(row.return_rate)} format={percent} />}
                {row.price_date && <span className="muted">가격 기준 {row.price_date}</span>}
              </div>
              {row.present === false && <p className="muted">{reviewReasons[row.reason ?? ''] ?? '보유 검토에 필요한 자료가 부족합니다.'}</p>}
              {row.actions?.length ? <p>{row.actions.map(statusLabel).join(' · ')}</p> : null}
              {row.reasons?.length ? <p className="muted">{row.reasons.map(reason => evidenceText(reason)).join(' · ')}</p> : null}
              {row.additional_checks?.length ? <details><summary>추가 확인</summary>
                <ul>{row.additional_checks.map((item, index) => <li key={index}>{evidenceText(item)}</li>)}</ul>
              </details> : null}
            </li>)}
          </ul>
        </section>}
      </>}
  </Panel>
}

function BudgetGauge({ id, label, used, limit }: {
  id: string; label: string; used?: number | null; limit?: number | null
}) {
  const limitKnown = limit != null && limit > 0
  const usageKnown = used != null && used >= 0
  return <div className="stack ops-gauge">
    <div className="section-header">
      <label htmlFor={limitKnown && usageKnown ? id : undefined}>{label} 한도</label>
      <strong className="amount">{limit == null ? '한도 미설정' : numeric(limit, '회')}</strong>
    </div>
    {usageKnown && <p className="muted">사용량 <span className="amount">{numeric(used, '회')}</span></p>}
    {limitKnown && usageKnown && <progress id={id} max={limit} value={Math.min(limit, used)} />}
  </div>
}

function NewsUsage({ value }: { value?: NewsBudget }) {
  const dayBlocked = value?.day_blocked ?? value?.blocked_today ??
    (value?.daily_used != null && value.daily_limit != null && value.daily_limit > 0 ? value.daily_used >= value.daily_limit : null)
  const monthBlocked = value?.month_blocked ?? value?.blocked_month ??
    (value?.monthly_used != null && value.monthly_limit != null && value.monthly_limit > 0 ? value.monthly_used >= value.monthly_limit : null)
  return <Panel title="뉴스 수집 한도">
    {(!value?.present || (value.daily_used == null && value.monthly_used == null)) &&
      <div><Badge>사용량 기록 없음</Badge></div>}
    {(value?.present || value?.daily_limit != null || value?.monthly_limit != null) && <>
      <BudgetGauge id="daily-news-budget" label="일" used={value.daily_used} limit={value.daily_limit} />
      <BudgetGauge id="monthly-news-budget" label="월" used={value.monthly_used} limit={value.monthly_limit} />
    </>}
    {value?.present && (dayBlocked || monthBlocked || value.provider_halted) && <div className="cluster">
      {dayBlocked && <Badge tone="warn">일 한도 도달</Badge>}
      {monthBlocked && <Badge tone="warn">월 한도 도달</Badge>}
      {value.provider_halted && <Badge tone="warn">뉴스 제공처에서 수집 중단</Badge>}
    </div>}
    {!!value?.present && value.cooldowns && Object.keys(value.cooldowns).length > 0 && <details><summary>수집 대기 시간</summary>
      <Table label="뉴스 수집 대기 시간" columns={['수집 구분', '상태', '최근 예약', '다음 가능 시각']}>
        {['DEFAULT', 'SWING'].map(scope => {
          const row = value.cooldowns?.[scope]
          if (!row) return null
          return <tr key={scope}><th scope="row">{labelForCode(scope)}</th>
            <td>{row.status === 'READY' ? '수집 가능' : statusLabel(row.status)}</td>
            <td className="amount">{row.last_reserved_at ? kst(row.last_reserved_at) : '예약 기록 없음'}</td><td className="amount">{row.available_at ? kst(row.available_at) : '예정 시각 없음'}</td></tr>
        })}
      </Table>
    </details>}
  </Panel>
}

function Verification({ value }: { value?: OpsVerification }) {
  const tables = value?.oracle_inventory?.tables
  const ohlcv = tables?.ohlcv
  const financial = tables?.financial_snapshots
  const lastCheck = monthDay(value?.checked_at_kst)
  const isHistorical = Boolean(lastCheck && compactDate(value?.checked_at_kst) !== compactDate(new Date().toISOString()))
  const warning = /INCOMPLETE|BLOCKED/.test(value?.data_status ?? '')
  return <Panel title="자료 수집과 계산 대조">
    {!value || value.present === false ? <Empty>계산 대조 자료 없음</Empty> : <>
      <div className="cluster">
        {warning ? <Badge tone="warn">{labelForCode(value.data_status)}</Badge>
          : <strong>{labelForCode(value.data_status, '계산 대조 상태 미기록')}</strong>}
        {lastCheck && <span className="muted">마지막 계산 대조 <time dateTime={value.checked_at_kst}>{lastCheck}</time>
          {isHistorical && ' · 과거 기록'}</span>}
      </div>
      <dl className="data-pairs">
        <dt>거래소 일봉</dt><dd>{[
          ohlcv?.symbols != null && numeric(ohlcv.symbols, '종목'),
          ohlcv?.distinct_dates != null && numeric(ohlcv.distinct_dates, '일'),
        ].filter(Boolean).join(' · ') || '일봉 집계 자료 없음'}</dd>
        {ohlcv?.trade_date_range?.length && ohlcv.trade_date_range.every(Boolean) ? <>
          <dt>일봉 기간</dt><dd>{ohlcv.trade_date_range.join(' ~ ')}</dd>
        </> : null}
        <dt>공시 재무</dt><dd>{financial?.symbols != null ? numeric(financial.symbols, '종목') : '재무 집계 자료 없음'}</dd>
      </dl>
    </>}
  </Panel>
}

function DaytradeStatus({ value }: { value?: DaemonSummary }) {
  return <Panel title="단타 자동 수집기" actions={<AppLink className="action-link" href="/daytrade">당일 단타 보기</AppLink>}>
    {!value?.present ? <Empty>{unavailableReason(value?.reason, '저장된 단타 상태가 없습니다.')}</Empty> : <>
      <div className="cluster">
        <strong className="ops-lead">{value.status === 'OBSERVING'
          ? '마지막 수집 당시 모니터링' : labelForCode(value.status, '수집 상태 미기록')}</strong>
        {value.at && <time className="muted" dateTime={value.at}>{kst(value.at)}</time>}
      </div>
      <div><Badge tone={value.entry_blocked === true ? 'warn' : 'unknown'}>
        {value.entry_blocked === true ? '마지막 수집 당시 신규 진입 차단' : '신규 진입 차단 기록 없음'}
      </Badge></div>
      {value.unclosed_positions != null && <p className="muted">미청산 보유 <span className="amount">{numeric(value.unclosed_positions, '종목')}</span></p>}
    </>}
  </Panel>
}

function SystemDetails({ daytrade, verification, names }: {
  daytrade?: DaemonSummary; verification?: OpsVerification; names: SymbolNames
}) {
  const prices = verification?.actual_price_validation?.results
  const financial = verification?.actual_financial_validation
  if (!daytrade?.present && !prices?.length && !financial) return null

  return <details className="system-details">
    <summary>시스템 상세</summary>
    <div className="stack">
      {daytrade?.present && <>
        <h3>단타 수집 기록</h3>
        <dl className="data-pairs">
          <dt>시세 연결</dt><dd>{daytrade.active_sockets == null ? '연결 기록 없음' : numeric(daytrade.active_sockets, '개')}</dd>
          <dt>수신 건수</dt><dd>{daytrade.ws_frames == null ? '수신 기록 없음' : numeric(daytrade.ws_frames, '건')}</dd>
          <dt>오류 기록</dt><dd>{daytrade.error_code ? labelForCode(daytrade.error_code, '오류 유형 미분류') : '표시된 오류 없음'}</dd>
          <dt>알림 상태</dt><dd>{daytrade.notification_status === 'UNKNOWN' ? '알림 상태 미확인' : labelForCode(daytrade.notification_status, '알림 기록 없음')}</dd>
          <dt>시세 인증 상태</dt><dd>{daytrade.token_status === 'UNKNOWN' ? '인증 상태 미확인' : labelForCode(daytrade.token_status, '인증 기록 없음')}
            {daytrade.token_valid_until && ' · ' + kst(daytrade.token_valid_until)}</dd>
        </dl>
      </>}
      {prices?.length ? <Table label="보관 가격 계산 대조" columns={['종목', '자료 기간', '계산 기준일', '독립 계산 일치']}>
        {prices.map((entry, index) => <tr key={index}><th scope="row">{symbolLabel(entry.symbol, names)}</th>
          <td className="amount">{entry.start} ~ {entry.end}</td><td>{numeric(entry.calculation_dates_checked, '일')}</td>
          <td>{yesNo(entry.source_features_equal_independent_formulas, '일치', '불일치')}</td></tr>)}
      </Table> : null}
      {financial && <details><summary>재무 계산 대조 {financial.symbol && symbolLabel(financial.symbol, names)} · {yesNo(financial.all_equal, '일치', '불일치')}</summary>
        <p className="muted">{[financial.observed_at && kst(financial.observed_at), labelForCode(financial.division, '')].filter(Boolean).join(' · ')}</p>
        <Table label="재무 계산 대조 항목" columns={['계산 대조 항목', '일치 여부']}>
          {Object.entries(financial.checks ?? {}).map(([name, match]) => <tr key={name}>
            <th scope="row">{labelForCode(name, '확인 항목')}</th><td>{yesNo(match, '일치', '불일치')}</td>
          </tr>)}
        </Table>
      </details>}
    </div>
  </details>
}

export default function Ops() {
  const { data, loading, error } = useResource<OpsData>('/api/ops/overview')
  const names = { ...data?.holdings?.symbol_names, ...data?.symbol_names }
  return <div className="stack page-content ops-page">
    <header className="page-heading"><h1>운영 상태</h1></header>
    <ResourceState loading={false} error={error} />
    {loading && <Skeleton label="운영 상태 불러오는 중" />}
    {data && <>
      {!data.present && <p className="notice">{unavailableReason(data.reason, '표시할 운영 기록이 없습니다.')}</p>}
      <DaytradeStatus value={data.daytrade} />
      <div className="workspace-grid ops-grid"><Portfolio data={data} names={names} /><NewsUsage value={data.news_budget} /></div>
      <Verification value={data.verification} />
      <SystemDetails daytrade={data.daytrade} verification={data.verification} names={names} />
    </>}
  </div>
}
