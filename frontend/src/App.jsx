import React, { lazy, Suspense, useEffect, useState } from 'react'
import { api, setToken } from './api.js'
import Policymaker from './pages/Policymaker.jsx'
import Researcher from './pages/Researcher.jsx'
import WaterManager from './pages/WaterManager.jsx'
import FieldOfficer from './pages/FieldOfficer.jsx'
import GradientWaves from './components/GradientWaves.jsx'
const Explorer3D = lazy(() => import('./pages/Explorer3D.jsx'))
const RainwaterPlanner = lazy(() => import('./pages/RainwaterPlanner.jsx'))
const LstmDashboard = lazy(() => import('./pages/LstmDashboard.jsx'))

function CommonBackground() {
  return (
    <div className="app-bg-waves" aria-hidden="true">
      <GradientWaves
        horizonColor="#5cc3f6"
        waveColor="#4b74d9"
        crestColor="#f5d0fe"
        backgroundColor="transparent"
        lightMode
        speed={0.4}
        amplitude={2.5}
        height={7}
        tilt={62}
        relief={1}
        lightAngle={120}
        opacity={0.85}
        intro={false}
        mouseInteraction
        swellOnClick
      />
    </div>
  )
}

const PAGES = { POLICYMAKER: Policymaker, RESEARCHER: Researcher, WATER_MANAGER: WaterManager, FIELD_OFFICER: FieldOfficer }
const TITLES = { POLICYMAKER: 'Policy overview', RESEARCHER: 'Research & QC', WATER_MANAGER: 'Water management', FIELD_OFFICER: 'Field tasks', EXPLORER: '3D Groundwater Explorer', RWH: 'Rainwater Harvesting & Recharge Planner', LSTM: 'AI Groundwater Prediction (LSTM)' }
const explorer = <Suspense fallback={<div className="muted">Loading map…</div>}><Explorer3D /></Suspense>

const Logo = () => (
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" aria-hidden="true">
    <path d="M12 2.5C8 7.5 5.5 11 5.5 14.5a6.5 6.5 0 0 0 13 0C18.5 11 16 7.5 12 2.5z" /><path d="M5 20h14" />
  </svg>
)

const NAV_ICONS = {
  EXPLORER: (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <polygon points="12 2 2 7 12 12 22 7 12 2" />
      <polyline points="2 17 12 22 22 17" />
      <polyline points="2 12 12 17 22 12" />
    </svg>
  ),
  POLICYMAKER: (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="3" y="3" width="7" height="7" rx="1" />
      <rect x="14" y="3" width="7" height="7" rx="1" />
      <rect x="3" y="14" width="7" height="7" rx="1" />
      <rect x="14" y="14" width="7" height="7" rx="1" />
    </svg>
  ),
  RESEARCHER: (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
    </svg>
  ),
  WATER_MANAGER: (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z" />
    </svg>
  ),
  FIELD_OFFICER: (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z" />
      <circle cx="12" cy="10" r="3" />
    </svg>
  ),
  RWH: (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z" />
      <path d="M7 20h10" />
    </svg>
  ),
  LSTM: (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <polyline points="2 18 7 12 11 15 16 7 22 10" />
      <circle cx="16" cy="7" r="2" />
    </svg>
  ),
  LANG: (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M3.6 9h16.8M3.6 15h16.8" />
      <path d="M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18" />
    </svg>
  ),
  LOGOUT: (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
      <polyline points="16 17 21 12 16 7" />
      <line x1="21" y1="12" x2="9" y2="12" />
    </svg>
  ),
}

function Login({ onLogin }) {
  const [u, setU] = useState(''), [p, setP] = useState(''), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      const r = await api('/auth/login', { method: 'POST', body: { username: u, password: p } })
      setToken(r.token); onLogin(r)
    } catch (x) { setErr(String(x)) } finally { setBusy(false) }
  }
  return (
    <main className="login"><form className="card" onSubmit={submit} style={{ display: 'grid', gap: 12 }}>
      <div className="brand" style={{ marginBottom: 0 }}><Logo /> NeerSetu</div>
      <p className="muted" style={{ margin: 0 }}>Groundwater monitoring workspace</p>
      <label className="field">Username<input value={u} onChange={(e) => setU(e.target.value)} autoComplete="username" required /></label>
      <label className="field">Password<input type="password" value={p} onChange={(e) => setP(e.target.value)} autoComplete="current-password" required /></label>
      <div className="row" style={{ marginTop: 4 }}><button className="primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button></div>
      {err && <p className="err" role="alert" style={{ margin: 0 }}>{err}</p>}
      <p className="muted" style={{ margin: 0 }}>Accounts are provisioned by an administrator via <span className="mono">backend.governance.auth</span></p>
    </form></main>
  )
}

export default function App() {
  const [me, setMe] = useState(null)
  const [lang, setLang] = useState(localStorage.getItem('ns_lang') || 'en')
  const [view, setView] = useState(null)
  const [navOpen, setNavOpen] = useState(false)
  useEffect(() => { api('/auth/me').then(setMe).catch(() => setMe(null)) }, [])
  useEffect(() => { localStorage.setItem('ns_lang', lang) }, [lang])
  if (!me) {
    return (
      <>
        <CommonBackground />
        <Login onLogin={(r) => setMe({ role: r.role, name: r.username, permissions: r.permissions })} />
      </>
    )
  }
  const roles = me.role === 'ADMIN' ? Object.keys(PAGES) : [me.role]
  const exploring = view === 'EXPLORER'
  const planningRwh = view === 'RWH'
  const predictingLstm = view === 'LSTM'
  const role = view && roles.includes(view) ? view : roles[0]
  const Page = PAGES[role]
  const rwhPage = <Suspense fallback={<div className="muted">Loading Rainwater Planner…</div>}><RainwaterPlanner me={me} lang={lang} /></Suspense>
  const lstmPage = <Suspense fallback={<div className="muted">Loading AI Prediction (LSTM)…</div>}><LstmDashboard me={me} onOpenRainwater={() => setView('RWH')} /></Suspense>
  if (role === 'FIELD_OFFICER' && roles.length === 1) {          // mobile-first PWA: no sidebar
    return (
      <>
        <CommonBackground />
        <main className="content"><div className="page-head"><div className="brand"><Logo /> NeerSetu</div>
          <span className="sp" style={{ flex: 1 }} />
          <button onClick={() => setView(planningRwh ? null : 'RWH')}>{planningRwh ? 'Field tasks' : 'Rainwater planner'}</button>
          <button onClick={() => setView(exploring ? null : 'EXPLORER')}>{exploring ? 'Field tasks' : '3D explorer'}</button>
          <button onClick={() => { setToken(''); setMe(null) }}>Sign out</button></div>
          {exploring ? explorer : planningRwh ? rwhPage : <Page me={me} lang={lang} />}</main>
      </>
    )
  }
  const initial = (me.name || '?').slice(0, 1).toUpperCase()
  return (
    <>
      <CommonBackground />
      <div className="shell">
      <aside
        className={`side${navOpen ? ' open' : ''}`}
        data-open={navOpen ? 'true' : 'false'}
        onMouseEnter={() => setNavOpen(true)}
        onMouseLeave={() => setNavOpen(false)}
      >
        <div className="brand" title="NeerSetu">
          <span className="nav-ico"><Logo /></span>
          <span className="nav-label">NeerSetu</span>
        </div>
        <nav className="nav" aria-label="dashboards">
          <button
            className="nav-item"
            title={TITLES.EXPLORER}
            aria-current={exploring ? 'page' : undefined}
            onClick={() => setView('EXPLORER')}
          >
            <span className="nav-ico">{NAV_ICONS.EXPLORER}</span>
            <span className="nav-label">{TITLES.EXPLORER}</span>
          </button>
          <button
            className="nav-item"
            title={TITLES.RWH}
            aria-current={planningRwh ? 'page' : undefined}
            onClick={() => setView('RWH')}
          >
            <span className="nav-ico">{NAV_ICONS.RWH}</span>
            <span className="nav-label">{TITLES.RWH}</span>
          </button>
          <button
            className="nav-item"
            title={TITLES.LSTM}
            aria-current={predictingLstm ? 'page' : undefined}
            onClick={() => setView('LSTM')}
          >
            <span className="nav-ico">{NAV_ICONS.LSTM}</span>
            <span className="nav-label">{TITLES.LSTM}</span>
          </button>
          {roles.map((r) => (
            <button
              key={r}
              className="nav-item"
              title={TITLES[r]}
              aria-current={!exploring && !planningRwh && !predictingLstm && r === role ? 'page' : undefined}
              onClick={() => setView(r)}
            >
              <span className="nav-ico">{NAV_ICONS[r]}</span>
              <span className="nav-label">{TITLES[r]}</span>
            </button>
          ))}
        </nav>
        <div className="grow" />
        <div className="side-footer">
          <label className="side-lang" title="Language">
            <span className="nav-ico">{NAV_ICONS.LANG}</span>
            <select
              className="nav-label"
              aria-label="Language"
              value={lang}
              onChange={(e) => setLang(e.target.value)}
            >
              <option value="en">English</option><option value="mr">मराठी</option><option value="hi">हिन्दी</option>
              <option value="gu">ગુજરાતી</option><option value="ta">தமிழ்</option><option value="te">తెలుగు</option>
              <option value="bn">বাংলা</option><option value="kn">ಕನ್ನಡ</option>
            </select>
          </label>
          <div className="side-user" title={`${me.name} · ${me.role}`}>
            <span className="user-avatar" aria-hidden="true">{initial}</span>
            <span className="nav-label who">{me.name} · {me.role}</span>
          </div>
          <button
            className="nav-item signout-btn"
            title="Sign out"
            onClick={() => { setToken(''); setMe(null) }}
          >
            <span className="nav-ico">{NAV_ICONS.LOGOUT}</span>
            <span className="nav-label">Sign out</span>
          </button>
        </div>
      </aside>
      <main className="content">
        <div className="page-head"><h1>{TITLES[exploring ? 'EXPLORER' : planningRwh ? 'RWH' : predictingLstm ? 'LSTM' : role]}</h1></div>
        {exploring ? explorer : planningRwh ? rwhPage : predictingLstm ? lstmPage : <Page me={me} lang={lang} />}
      </main>
    </div>
    </>
  )
}
