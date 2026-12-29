import { Activity, CandlestickChart, FlaskConical, House, Menu, Moon, Newspaper, PanelLeftClose, PanelLeftOpen, RefreshCw, Search, Settings, Sun, TrendingUp } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { CapabilitiesProvider, PollProvider, usePolling, useResource } from './api/client'
import type { Capabilities, PollInterval } from './api/client'
import { AppLink, AppNavigation } from './components/AppLink'
import { Badge, Drawer, PageErrorBoundary, ResourceState, Select } from './components/ui'
import Daytrade from './pages/Daytrade'
import Experiments from './pages/Experiments'
import LongTerm from './pages/LongTerm'
import Market from './pages/Market'
import Overview from './pages/Overview'
import Research from './pages/Research'
import Swing from './pages/Swing'
import Ops from './pages/Ops'
import { kst } from './utils/formatters'

const routes = [
  { path: '/', label: '통합 홈', compact: '홈', icon: House, page: Overview },
  { path: '/market', label: '증시', compact: '증시', icon: Newspaper, page: Market },
  { path: '/longterm', label: '장기 모의계좌', compact: '장기', icon: Activity, page: LongTerm },
  { path: '/daytrade', label: '당일 단타', compact: '단타', icon: CandlestickChart, page: Daytrade },
  { path: '/experiments', label: '계산 검증 실험', compact: '실험', icon: FlaskConical, page: Experiments },
  { path: '/research', label: '종목 리서치', compact: '리서치', icon: Search, page: Research },
  { path: '/swing', label: '테마·스윙', compact: '스윙', icon: TrendingUp, page: Swing },
  { path: '/ops', label: '운영 상태', compact: '운영', icon: Settings, page: Ops },
]
const mobilePaths = ['/', '/longterm', '/swing', '/daytrade']
const phaseBRoutes = new Set(['/market', '/research', '/swing', '/ops'])

export function canonicalLocation(url: URL) {
  if (url.pathname === '/hermes') return '/longterm' + url.search + url.hash
  if (url.pathname === '/' && url.searchParams.has('experiment')) return '/experiments' + url.search + url.hash
  return url.pathname + url.search + url.hash
}

function initialPath() {
  const url = new URL(window.location.href)
  const canonical = canonicalLocation(url)
  if (canonical !== url.pathname + url.search + url.hash) window.history.replaceState(null, '', canonical)
  return window.location.pathname
}

function preference(key: string, fallback: string) {
  try { return window.localStorage.getItem(key) ?? fallback }
  catch { return fallback }
}

function savePreference(key: string, value: string) {
  try { window.localStorage.setItem(key, value) }
  catch { /* The current tab still keeps its selected preference. */ }
}

function Workspace({ path, openPath }: { path: string; openPath: (href: string) => boolean }) {
  const { data: capability, error, loading } = useResource<Capabilities>('/api/capabilities')
  const { interval, setInterval, refresh, checkedAt } = usePolling()
  const [theme, setTheme] = useState(() => preference('finance.theme', 'light') === 'dark' ? 'dark' : 'light')
  const [pnl, setPnl] = useState(() => preference('finance.pnl', 'krx') === 'global' ? 'global' : 'krx')
  const [compact, setCompact] = useState(false)
  const [menu, setMenu] = useState(false)
  const main = useRef<HTMLElement>(null)
  const navigationFrame = useRef<number | null>(null)

  useEffect(() => () => {
    if (navigationFrame.current !== null) cancelAnimationFrame(navigationFrame.current)
  }, [])

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'dark' ? '#000000' : '#F5F5F7')
    savePreference('finance.theme', theme)
  }, [theme])
  useEffect(() => {
    document.documentElement.dataset.pnl = pnl
    savePreference('finance.pnl', pnl)
  }, [pnl])

  const active = routes.find(route => route.path === path)
  const readOnly = capability?.read_only === true
  const allowedRoutes = capability
    ? routes.filter(route => capability.routes.includes(route.path) && !(readOnly && route.path === '/experiments')) : []
  const tabs = mobilePaths.flatMap(href => allowedRoutes.filter(route => route.path === href))
  const more = allowedRoutes.filter(route => route.path === '/market' || route.path === '/research' || route.path === '/ops')
  const pageAllowed = !capability || allowedRoutes.some(route => route.path === path)
  const phaseBUnavailable = phaseBRoutes.has(path) && capability?.phase_b_available === false
  const Page = phaseBUnavailable ? null : active?.page
  const pnlLabel = pnl === 'krx' ? '상승 빨강' : '상승 초록'
  const nextPnlLabel = pnl === 'krx' ? '상승 초록' : '상승 빨강'

  useEffect(() => {
    document.title = (active?.label ?? '페이지 안내') + ' · Finance'
  }, [active])

  function navigate(href: string) {
    const moved = openPath(href)
    setMenu(false)
    if (!moved) return
    if (navigationFrame.current !== null) cancelAnimationFrame(navigationFrame.current)
    navigationFrame.current = requestAnimationFrame(() => {
      navigationFrame.current = null
      window.scrollTo(0, 0)
      main.current?.focus()
    })
  }

  function navItems(items: typeof routes, mobile = false) {
    return items.map(({ path: href, label, compact: short, icon: Icon }) =>
      <AppLink key={href} href={href}
        aria-current={href === path ? 'page' : undefined} aria-label={label} title={label}>
        <Icon size={19} strokeWidth={1.5} aria-hidden="true" />
        <span>{mobile ? short : label}</span>
      </AppLink>)
  }

  return <AppNavigation.Provider value={navigate}>
    <CapabilitiesProvider value={capability}>
      <a className="skip-link" href="#dashboard-main">본문으로 건너뛰기</a>
      <div className={compact ? 'app app-collapsed' : 'app'}>
        <aside className="sidebar" aria-label="사이드바">
          <div className="brand">
            <Activity size={21} aria-hidden="true" /><span>Finance</span>
            <button className="icon-button collapse-button" aria-label={compact ? '사이드바 펼치기' : '사이드바 접기'}
              aria-expanded={!compact} onClick={() => setCompact(!compact)}>
              {compact ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
            </button>
          </div>
          <nav className="primary-nav" aria-label="대시보드 메뉴">{navItems(allowedRoutes)}</nav>
          <p className="sidebar-note">모의투자 전용</p>
        </aside>
        <div className="app-main">
          <header className="global-bar">
            <div className="cluster global-context">
              <span className="mobile-brand">Finance</span>
              <Badge>모의</Badge>
              {capability?.fixture_mode === 'SYNTHETIC' && <Badge>테스트 데이터</Badge>}
            </div>
            <div className="cluster global-tools">
              <span className="last-check mono" aria-live="off">{checkedAt ? kst(checkedAt) : '확인 대기'}</span>
              <label className="visually-hidden" htmlFor="poll-interval">자동 새로고침 주기</label>
              <Select id="poll-interval" value={interval} onChange={event => setInterval(Number(event.target.value) as PollInterval)}>
                <option value={5}>5초</option><option value={30}>30초</option><option value={0}>일시정지</option>
              </Select>
              <button className="icon-button" aria-label="수동 새로고침" onClick={refresh}><RefreshCw size={18} /></button>
              <button className="pnl-toggle" aria-label={pnlLabel + ' (' + nextPnlLabel + '으로 전환)'} aria-pressed={pnl === 'global'}
                onClick={() => setPnl(pnl === 'krx' ? 'global' : 'krx')}>
                {pnlLabel}
              </button>
              <button className="icon-button" aria-label={theme === 'dark' ? '라이트 테마로 전환' : '다크 테마로 전환'}
                onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
                {theme === 'dark' ? <Sun size={19} /> : <Moon size={19} />}
              </button>
            </div>
          </header>
          <main id="dashboard-main" ref={main} tabIndex={-1} className="page">
            <ResourceState loading={loading} error={error} />
            {!pageAllowed && <><h1>지원하지 않는 화면</h1><p>이 서버에서 이 화면을 열 수 없습니다.</p><AppLink className="action-link" href="/daytrade">당일 단타 열기</AppLink></>}
            {pageAllowed && Page && <PageErrorBoundary key={path}><Page /></PageErrorBoundary>}
            {pageAllowed && !Page && <>
              <h1>{active?.label ?? '페이지를 찾을 수 없습니다'}</h1>
              {phaseBUnavailable && <p className="notice">저장된 자료에 연결할 수 없습니다. 잠시 후 새로고침해 주세요.</p>}
              {!active && <AppLink className="action-link" href="/">통합 홈으로 이동</AppLink>}
            </>}
          </main>
        </div>
        {allowedRoutes.length > 0 && <nav className="mobile-tabs" aria-label="주요 화면">
          {navItems(tabs, true)}
          <button onClick={() => setMenu(true)} aria-expanded={menu} aria-haspopup="dialog"
            aria-current={more.some(route => route.path === path) ? 'page' : undefined}><Menu size={19} aria-hidden="true" />더보기</button>
        </nav>}
        {menu && <Drawer title="대시보드 메뉴" onClose={() => setMenu(false)}>
          {more.length > 0 && <nav className="primary-nav" aria-label="추가 메뉴">{navItems(more)}</nav>}
          <label className="mobile-poll">손익 색상
            <Select value={pnl} onChange={event => setPnl(event.target.value)}>
              <option value="krx">상승 빨강</option><option value="global">상승 초록</option>
            </Select>
          </label>
          <label className="mobile-poll">자동 새로고침 주기
            <Select value={interval} onChange={event => setInterval(Number(event.target.value) as PollInterval)}>
              <option value={5}>5초</option><option value={30}>30초</option><option value={0}>일시정지</option>
            </Select>
          </label>
        </Drawer>}
      </div>
    </CapabilitiesProvider>
  </AppNavigation.Provider>
}

export default function App() {
  const [path, setPath] = useState(initialPath)

  useEffect(() => {
    const handlePop = () => setPath(initialPath())
    window.addEventListener('popstate', handlePop)
    return () => window.removeEventListener('popstate', handlePop)
  }, [])

  function openPath(href: string) {
    const current = new URL(window.location.href)
    const destination = new URL(canonicalLocation(new URL(href, current)), current)
    const samePage = destination.pathname === current.pathname
    if (destination.href === current.href || (samePage && !destination.search && !destination.hash)) return false
    window.history.pushState(null, '', destination)
    if (samePage) window.dispatchEvent(new PopStateEvent('popstate'))
    else setPath(destination.pathname)
    return true
  }

  return <PollProvider defaultInterval={path === '/daytrade' ? 5 : 30}>
    <Workspace path={path} openPath={openPath} />
  </PollProvider>
}
