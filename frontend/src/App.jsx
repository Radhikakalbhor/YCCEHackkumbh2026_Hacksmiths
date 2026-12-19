import React, { lazy, Suspense, useEffect, useState } from 'react'
import { api, setToken } from './api.js'
import Policymaker from './pages/Policymaker.jsx'
import Researcher from './pages/Researcher.jsx'
import WaterManager from './pages/WaterManager.jsx'
import FieldOfficer from './pages/FieldOfficer.jsx'
import DemoMode from './pages/DemoMode.jsx'
const Explorer3D = lazy(() => import('./pages/Explorer3D.jsx'))

const PAGES = { POLICYMAKER: Policymaker, RESEARCHER: Researcher, WATER_MANAGER: WaterManager, FIELD_OFFICER: FieldOfficer }
const TITLES = { POLICYMAKER: 'Policy overview', RESEARCHER: 'Research & QC', WATER_MANAGER: 'Water management', FIELD_OFFICER: 'Field tasks', EXPLORER: '3D Groundwater Explorer', DEMO: 'Demo mode' }
const explorer = <Suspense fallback={<div className="muted">Loading map…</div>}><Explorer3D /></Suspense>

const Logo = () => (
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" aria-hidden="true">
    <path d="M12 2.5C8 7.5 5.5 11 5.5 14.5a6.5 6.5 0 0 0 13 0C18.5 11 16 7.5 12 2.5z" /><path d="M5 20h14" />
  </svg>
)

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
  useEffect(() => { api('/auth/me').then(setMe).catch(() => setMe(null)) }, [])
  useEffect(() => { localStorage.setItem('ns_lang', lang) }, [lang])
  if (!me) return <Login onLogin={(r) => setMe({ role: r.role, name: r.username, permissions: r.permissions })} />
  const roles = me.role === 'ADMIN' ? Object.keys(PAGES) : [me.role]
  const exploring = view === 'EXPLORER'
  const demoing = view === 'DEMO'
  const role = view && roles.includes(view) ? view : roles[0]
  const Page = PAGES[role]
  if (role === 'FIELD_OFFICER' && roles.length === 1) {          // mobile-first PWA: no sidebar
    return (<main className="content"><div className="page-head"><div className="brand"><Logo /> NeerSetu</div>
      <span className="sp" style={{ flex: 1 }} /><button onClick={() => setView(exploring ? null : 'EXPLORER')}>{exploring ? 'Field tasks' : '3D explorer'}</button>
      <button onClick={() => { setToken(''); setMe(null) }}>Sign out</button></div>
      {exploring ? explorer : <Page me={me} lang={lang} />}</main>)
  }
  return (
    <div className="shell">
      <aside className="side">
        <div className="brand"><Logo /> NeerSetu</div>
        <nav className="nav" aria-label="dashboards">
          <button aria-current={exploring ? 'page' : undefined} onClick={() => setView('EXPLORER')}>{TITLES.EXPLORER}</button>
          {roles.map((r) => <button key={r} aria-current={!exploring && !demoing && r === role ? 'page' : undefined} onClick={() => setView(r)}>{TITLES[r]}</button>)}
          <button aria-current={demoing ? 'page' : undefined} onClick={() => setView('DEMO')}>{TITLES.DEMO}</button>
        </nav>
        <div className="grow" />
        <label className="field">Language
          <select value={lang} onChange={(e) => setLang(e.target.value)}>
            <option value="en">English</option><option value="mr">मराठी</option><option value="hi">हिन्दी</option>
          </select></label>
        <div className="who">{me.name} · {me.role}</div>
        <button onClick={() => { setToken(''); setMe(null) }}>Sign out</button>
      </aside>
      <main className="content">
        <div className="page-head"><h1>{TITLES[exploring ? 'EXPLORER' : demoing ? 'DEMO' : role]}</h1></div>
        {exploring ? explorer : demoing ? <DemoMode /> : <Page me={me} lang={lang} />}
      </main>
    </div>
  )
}
