import React, { useEffect, useMemo, useState } from 'react'
import { api, fmt, riskClass } from '../api.js'
import { Recommendations } from './Panels.jsx'

const LIFECYCLE = [
  { key: 'ALERT', label: 'Alert' },
  { key: 'DECISION_SUPPORT', label: 'Decision Support' },
  { key: 'FIELD_IMPLEMENTATION', label: 'Ticket Assignment' },
  { key: 'GEO_TAGGED_OFFICER_REPORT', label: 'Field Report' },
  { key: 'OUTCOME', label: 'Outcome Tracking' },
]

export default function CrisisResponsePanel({ me, lang = 'en', onSelectStation }) {
  const [counts, setCounts] = useState([])
  const [alerts, setAlerts] = useState(null)
  const [tickets, setTickets] = useState([])
  const [officers, setOfficers] = useState([])
  const [selId, setSelId] = useState(null)
  const [an, setAn] = useState(null)
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [k, setK] = useState(0)
  const [officerId, setOfficerId] = useState('')
  const [intervention, setIntervention] = useState('')

  const perms = useMemo(() => new Set(me?.permissions || []), [me])
  const canManage = perms.has('assign_ticket') || me?.role === 'ADMIN' || me?.role === 'WATER_MANAGER'
  const canAdvance = perms.has('advance_ticket') || canManage
  const canClose = perms.has('close_ticket') || canManage

  useEffect(() => {
    setErr('')
    api('/alerts/counts').then(setCounts).catch(() => {})
    api(`/alerts?lang=${lang}&status=OPEN`).then((rows) => {
      setAlerts(rows)
      setSelId((prev) => prev ?? rows?.[0]?.id ?? null)
    }).catch((e) => setErr(String(e)))
    api('/tickets').then(setTickets).catch(() => setTickets([]))
    if (canManage) {
      api('/users/officers').then(setOfficers).catch(() => setOfficers([]))
    }
  }, [lang, k, canManage])

  const selected = useMemo(() => (alerts || []).find((a) => a.id === selId) || null, [alerts, selId])
  const ticket = useMemo(() => {
    if (!selected) return null
    return tickets.find((t) => t.alert_id === selected.id) || null
  }, [tickets, selected])

  useEffect(() => {
    setAn(null)
    if (selected?.station_id) {
      api(`/stations/${encodeURIComponent(selected.station_id)}/analytics`).then(setAn).catch(() => setAn(null))
    }
  }, [selected?.station_id])

  const act = async (path, body) => {
    setMsg(''); setErr('')
    try {
      await api(path, { method: 'POST', body })
      setMsg('Workflow updated.')
      setOfficerId('')
      setIntervention('')
      setK((x) => x + 1)
    } catch (e) {
      setErr(String(e))
    }
  }

  const openCounts = useMemo(() => {
    const out = { total: 0, Critical: 0, Warning: 0, Watch: 0 }
    for (const r of counts) {
      if (r.status === 'OPEN') {
        out.total += r.n
        if (r.severity in out) out[r.severity] += r.n
      }
    }
    return out
  }, [counts])

  const stageIdx = ticket ? LIFECYCLE.findIndex((s) => s.key === ticket.state) : 0
  const analytics = an?.analytics

  return (
    <div className="card" aria-label="Crisis Response and Decision Support">
      <div className="card-head">
        <h2>Crisis Response &amp; Decision Support</h2>
        <span className="sp" />
        <span className="chip">{me?.role || 'USER'}</span>
        {msg && <span className="muted" role="status">{msg}</span>}
      </div>

      {err && <p className="err" role="alert">{err}</p>}

      <div className="kpis" style={{ marginBottom: 12 }}>
        <div className="kpi"><div className="v">{openCounts.total.toLocaleString()}</div><div className="l">Open alerts</div></div>
        <div className="kpi"><div className="v" style={{ color: 'var(--crit)' }}>{openCounts.Critical.toLocaleString()}</div><div className="l">Critical</div></div>
        <div className="kpi"><div className="v" style={{ color: 'var(--high)' }}>{openCounts.Warning.toLocaleString()}</div><div className="l">Warning</div></div>
        <div className="kpi"><div className="v" style={{ color: 'var(--warn)' }}>{openCounts.Watch.toLocaleString()}</div><div className="l">Watch</div></div>
        <div className="kpi"><div className="v">{tickets.length.toLocaleString()}</div><div className="l">Visible tickets</div></div>
      </div>

      <div className="grid-even">
        <div>
          <h3 style={{ fontSize: 13, margin: '0 0 6px' }}>Active alerts</h3>
          {!alerts ? (
            <p className="muted">Loading alerts…</p>
          ) : alerts.length === 0 ? (
            <div className="empty">No open alerts. Alerts fire only on QC-validated readings.</div>
          ) : (
            <div className="table-wrap" style={{ maxHeight: 320 }}>
              <table>
                <thead>
                  <tr><th>station</th><th>trigger</th><th>severity</th><th>date</th></tr>
                </thead>
                <tbody>
                  {alerts.slice(0, 60).map((a) => (
                    <tr
                      key={a.id}
                      className="clickable"
                      aria-selected={a.id === selId}
                      onClick={() => {
                        setSelId(a.id)
                        onSelectStation && onSelectStation(a.station_id)
                      }}
                    >
                      <td className="mono">{a.station_id}</td>
                      <td><span className="chip">{a.alert_type}</span></td>
                      <td><span className={`badge ${riskClass(a.severity)}`}>{a.severity}</span></td>
                      <td className="mono">{String(a.ts || '').slice(0, 10)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div style={{ display: 'grid', gap: 10, alignContent: 'start' }}>
          <h3 style={{ fontSize: 13, margin: 0 }}>Selected alert response &amp; evidence</h3>
          {!selected ? (
            <div className="empty">Select an active alert to inspect evidence, recommendations, and lifecycle status.</div>
          ) : (
            <>
              <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>
                <b className="mono">{selected.station_id}</b>
                <span className={`badge ${riskClass(selected.severity)}`}>{selected.severity}</span>
                <span className="chip">{selected.alert_type}</span>
                <span className="muted">{String(selected.ts || '').slice(0, 10)}</span>
              </div>

              <div className="row" style={{ gap: 4, flexWrap: 'wrap' }} aria-label="Response lifecycle">
                {LIFECYCLE.map((s, idx) => (
                  <span
                    key={s.key}
                    className="chip"
                    style={{
                      background: idx <= stageIdx ? 'var(--accent)' : 'var(--surface-2)',
                      color: idx <= stageIdx ? 'var(--on-accent)' : 'var(--muted)',
                      borderColor: idx <= stageIdx ? 'var(--accent)' : 'var(--border-soft)',
                    }}
                  >
                    {idx + 1}. {s.label}
                  </span>
                ))}
              </div>

              <div>
                <div className="muted" style={{ marginBottom: 4 }}>Alert summary</div>
                <div style={{ fontSize: 13 }}>{selected.text}</div>
              </div>

              <div>
                <div className="muted" style={{ marginBottom: 4 }}>Groundwater evidence</div>
                {analytics ? (
                  <dl className="kv" style={{ fontSize: 12 }}>
                    <dt>risk class</dt><dd>{analytics.risk?.level || analytics.risk || 'Data unavailable'}</dd>
                    <dt>trend</dt><dd>{analytics.trend_m_per_year != null ? `${fmt(analytics.trend_m_per_year, 3)} m/yr` : 'Data unavailable'}</dd>
                    <dt>30-day slope</dt><dd>{analytics.slope_30d_m_per_day != null ? `${fmt(analytics.slope_30d_m_per_day * 100, 2)} cm/day` : 'Data unavailable'}</dd>
                  </dl>
                ) : (
                  <div className="muted">No station analytics record available.</div>
                )}
              </div>

              <div>
                <div className="muted" style={{ marginBottom: 4 }}>Grounded mitigation recommendations &amp; citations</div>
                <Recommendations ticket={ticket} />
              </div>

              <div>
                <div className="muted" style={{ marginBottom: 4 }}>Role-based actions</div>
                {!ticket ? (
                  <div className="muted">No ticket opened for this alert yet (tickets open automatically for Warning/Critical alerts).</div>
                ) : canManage ? (
                  <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>
                    {ticket.state === 'ALERT' && canAdvance && (
                      <button onClick={() => act(`/tickets/${ticket.id}/decision_support`, { language: lang })}>
                        Accept decision support
                      </button>
                    )}
                    {ticket.state === 'DECISION_SUPPORT' && (
                      officers.length === 0 ? (
                        <span className="muted">No FIELD_OFFICER accounts configured yet.</span>
                      ) : (
                        <>
                          <select aria-label="Select field officer" value={officerId} onChange={(e) => setOfficerId(e.target.value)}>
                            <option value="">officer…</option>
                            {officers.map((o) => <option key={o.id} value={o.id}>{o.username}</option>)}
                          </select>
                          <input aria-label="Intervention" placeholder="intervention" value={intervention} onChange={(e) => setIntervention(e.target.value)} />
                          <button className="primary" disabled={!officerId || !intervention} onClick={() => act(`/tickets/${ticket.id}/assign`, { officer_id: +officerId, intervention })}>
                            Assign ticket
                          </button>
                        </>
                      )
                    )}
                    {ticket.state === 'GEO_TAGGED_OFFICER_REPORT' && canClose && (
                      <button className="primary" onClick={() => act(`/tickets/${ticket.id}/close`)}>
                        Evaluate &amp; close
                      </button>
                    )}
                    {ticket.state === 'OUTCOME' && (
                      <span className="chip">Outcome: {ticket.notes?.outcome?.verdict || 'recorded'}</span>
                    )}
                  </div>
                ) : (
                  <div className="muted">
                    View-only access for role <b>{me?.role}</b>. Only Water Managers/Admins can assign tickets or close outcomes; assigned Field Officers submit reports in Field Tasks.
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
