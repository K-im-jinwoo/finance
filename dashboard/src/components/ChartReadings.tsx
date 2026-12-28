import { money, numeric } from '../utils/formatters'
import { MetricGrid } from './ui'

type Indicator = Record<string, number | string | null>
export type Readings = {
  trading_value?: { current: number; periods: { days: number; average: number | null; ratio: number | null }[] }
  analysis?: {
    moving_averages?: Indicator; rsi14?: Indicator; macd?: Indicator; bollinger?: Indicator; ichimoku?: Indicator
    candle?: { pattern: string }
    patterns?: { primary?: { name_ko?: string } | null; detected?: { code: string; name_ko: string; status: string; bias: string }[] }
  } | null
}

const candles: Record<string, string> = {
  NORMAL: '일반 봉', FLAT: '보합', BULLISH_ENGULFING: '상승 장악형', BEARISH_ENGULFING: '하락 장악형',
  HAMMER: '망치형', SHOOTING_STAR: '유성형', DOJI: '십자형', LONG_BULL: '장대양봉', LONG_BEAR: '장대음봉',
  THREE_WHITE_SOLDIERS: '적삼병', THREE_BLACK_CROWS: '흑삼병',
}
const statuses: Record<string, string> = { BREAKOUT: '돌파', BREAKDOWN: '이탈', FORMING: '형성 중', INSIDE: '범위 내' }
const biases: Record<string, string> = { BULLISH: '상승', BEARISH: '하락', NEUTRAL: '중립' }

export function ChartReadings({ analysis: a, trading_value: value }: Readings) {
  return <>
    {value && <section className="stack">
      <h4>추정 거래대금 · {money(value.current)}</h4>
      <p className="muted">종가 × 거래량 기준 · 기준일을 제외한 직전 거래일 평균과 비교합니다.</p>
      <MetricGrid metrics={value.periods.map(({ days, average, ratio }) => ({
        label: days + '일 평균 대비', value: ratio == null ? '확인 불가' : numeric(ratio, '배'), detail: money(average),
      }))} />
    </section>}
    {a?.rsi14 && <section className="stack">
      <h4>기술지표</h4>
      <MetricGrid metrics={[
        ...[5, 20, 60, 120].map(days => ({ label: days + '일 이동평균', value: money(a.moving_averages?.['sma' + days]) })),
        { label: 'RSI (14)', value: numeric(a.rsi14.value) },
        { label: 'MACD (12·26)', value: numeric(a.macd?.macd), detail: '신호선 ' + numeric(a.macd?.signal) },
        { label: '볼린저 상단 / 하단', value: money(a.bollinger?.upper) + ' / ' + money(a.bollinger?.lower) },
        { label: '일목 전환선 / 기준선', value: money(a.ichimoku?.tenkan) + ' / ' + money(a.ichimoku?.kijun) },
      ]} />
    </section>}
    {a?.candle && <section className="stack">
      <h4>차트 패턴 · 캔들 {candles[a.candle.pattern] ?? '확인 불가'}</h4>
      {a.patterns?.detected?.length ? <ul className="research-evidence-list">
        {a.patterns.detected.map(p => <li key={p.code}>
          <strong>{p.name_ko}</strong> · {biases[p.bias]} · {statuses[p.status]}
        </li>)}
      </ul> : <p className="muted">감지된 차트 패턴 없음</p>}
    </section>}
  </>
}
