import React, { lazy, Suspense, useEffect, useState } from 'react'
import { api, setToken } from './api.js'
import Policymaker from './pages/Policymaker.jsx'
import Researcher from './pages/Researcher.jsx'
import WaterManager from './pages/WaterManager.jsx'
import FieldOfficer from './pages/FieldOfficer.jsx'
import NormsNotice from './components/NormsNotice.jsx'
const Explorer3D = lazy(() => import('./pages/Explorer3D.jsx'))

const PAGES = { POLICYMAKER: Policymaker, RESEARCHER: Researcher, WATER_MANAGER: WaterManager, FIELD_OFFICER: FieldOfficer }
const TITLES = { POLICYMAKER: 'Policy overview', RESEARCHER: 'Research & QC', WATER_MANAGER: 'Water management', FIELD_OFFICER: 'Field tasks', EXPLORER: '3D Groundwater Explorer' }
const explorer = <Suspense fallback={<div className="muted">Loading map…</div>}><Explorer3D /></Suspense>

const Logo = () => (
  <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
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
    <main className="login"><form className="card" onSubmit={submit}>
      <div className="brand"><Logo /> NeerSetu</div>
      <p className="muted">Groundwater monitoring · sign in with your role account.</p>
      <label className="field">username<input value={u} onChange={(e) => setU(e.target.value)} autoComplete="username" required /></label>
      <label className="field" style={{ marginTop: 8 }}>password<input type="password" value={p} onChange={(e) => setP(e.target.value)} autoComplete="current-password" required /></label>
      <div className="row" style={{ marginTop: 12 }}><button className="primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button></div>
      {err && <p className="err" role="alert">{err}</p>}
      <p className="muted">Accounts are created by an administrator (python -m backend.governance.auth create-user).</p>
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
          {roles.map((r) => <button key={r} aria-current={!exploring && r === role ? 'page' : undefined} onClick={() => setView(r)}>{TITLES[r]}</button>)}
          <button aria-current={exploring ? 'page' : undefined} onClick={() => setView('EXPLORER')}>{TITLES.EXPLORER}</button>
        </nav>
        <div className="grow" />
        <label className="field">language
          <select value={lang} onChange={(e) => setLang(e.target.value)}>
            <option value="en">English</option><option value="mr">मराठी</option><option value="hi">हिन्दी</option>
          </select></label>
        <div className="who">{me.name} · {me.role}</div>
        <button onClick={() => { setToken(''); setMe(null) }}>Sign out</button>
      </aside>
      <main className="content">
        <div className="page-head"><h1>{TITLES[exploring ? 'EXPLORER' : role]}</h1></div>
        {exploring ? explorer : <><NormsNotice /><Page me={me} lang={lang} /></>}
      </main>
    </div>
  )
}
