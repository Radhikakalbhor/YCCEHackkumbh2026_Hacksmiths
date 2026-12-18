import React, { useEffect, useState } from 'react'
import { api, setToken } from './api.js'
import Policymaker from './pages/Policymaker.jsx'
import Researcher from './pages/Researcher.jsx'
import WaterManager from './pages/WaterManager.jsx'
import FieldOfficer from './pages/FieldOfficer.jsx'
import NormsNotice from './components/NormsNotice.jsx'

const PAGES = { POLICYMAKER: Policymaker, RESEARCHER: Researcher, WATER_MANAGER: WaterManager, FIELD_OFFICER: FieldOfficer }

function Login({ onLogin }) {
  const [u, setU] = useState(''), [p, setP] = useState(''), [err, setErr] = useState('')
  const submit = async (e) => {
    e.preventDefault()
    try {
      const r = await api('/auth/login', { method: 'POST', body: { username: u, password: p } })
      setToken(r.token); onLogin(r)
    } catch (x) { setErr(String(x)) }
  }
  return (
    <main><form className="card officer" onSubmit={submit}>
      <h2>NeerSetu sign in</h2>
      <p><input placeholder="username" value={u} onChange={(e) => setU(e.target.value)} autoComplete="username" /></p>
      <p><input placeholder="password" type="password" value={p} onChange={(e) => setP(e.target.value)} autoComplete="current-password" /></p>
      <button className="primary">Sign in</button> {err && <span className="err">{err}</span>}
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
  const role = view && roles.includes(view) ? view : roles[0]
  const Page = PAGES[role]
  return (
    <>
      <header>
        <h1>NeerSetu</h1>
        {roles.length > 1 && roles.map((r) => <button key={r} className={r === role ? 'primary' : ''} onClick={() => setView(r)}>{r}</button>)}
        <span className="muted">{me.name} · {me.role}</span>
        <select value={lang} onChange={(e) => setLang(e.target.value)} aria-label="language">
          <option value="en">English</option><option value="mr">मराठी</option><option value="hi">हिन्दी</option>
        </select>
        <button onClick={() => { setToken(''); setMe(null) }}>Sign out</button>
      </header>
      <main>
        <NormsNotice />
        <Page me={me} lang={lang} />
      </main>
    </>
  )
}
