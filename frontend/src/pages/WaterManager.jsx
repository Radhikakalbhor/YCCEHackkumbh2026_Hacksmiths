import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import PipelineTimeline from '../components/PipelineTimeline.jsx'
import StationBrowser, { SummaryStrip } from '../components/StationBrowser.jsx'
import StationDetail from '../components/StationDetail.jsx'
import { AlertsTable, Recommendations, UploadPanel } from '../components/Panels.jsx'
import { WeatherSummaryCard } from '../components/WeatherLazy.jsx'

const TICKET_PAGE = 100

// Station detail, forecasts, tickets, assignment.
export default function WaterManager({ lang }) {
  const [sel, setSel] = useState(null), [k, setK] = useState(0)
  const [tickets, setTickets] = useState(null), [officers, setOfficers] = useState([]), [msg, setMsg] = useState('')
  const [state, setState] = useState('')
  useEffect(() => { api('/tickets').then(setTickets).catch(() => setTickets([])); api('/users/officers').then(setOfficers).catch(() => {}) }, [k])
  const act = async (path, body) => {
    try { await api(path, { method: 'POST', body }); setMsg('saved'); setK(k + 1) } catch (e) { setMsg(String(e)) }
  }
  const shown = (tickets || []).filter((t) => !state || t.state === state)
  return (
    <>
      <SummaryStrip refreshKey={k} />
      <WeatherSummaryCard />
      <div className="grid2">
        <div className="card"><h2>Ingest</h2><UploadPanel lang={lang} onResult={() => setK(k + 1)} /></div>
        <div className="card"><h2>Live pipeline</h2><PipelineTimeline onDone={() => setK((x) => x + 1)} /></div>
      </div>
      <div className="grid-even">
        <StationBrowser onSelect={setSel} selected={sel} refreshKey={k} />
        <StationDetail stationId={sel} refreshKey={k} />
      </div>
      <div className="card">
        <div className="card-head"><h2>Tickets</h2>
          <select aria-label="ticket state" value={state} onChange={(e) => setState(e.target.value)}>
            <option value="">all states</option>{['ALERT', 'DECISION_SUPPORT', 'FIELD_IMPLEMENTATION', 'GEO_TAGGED_OFFICER_REPORT', 'OUTCOME'].map((s) => <option key={s}>{s}</option>)}</select>
          <span className="muted">{shown.length.toLocaleString()} ticket(s){shown.length > TICKET_PAGE ? `, showing ${TICKET_PAGE}` : ''}</span>
          <span className="sp" />{msg && <span className="muted" role="status">{msg}</span>}</div>
        {!tickets ? <p className="muted">Loading…</p> : shown.length === 0 ? <div className="empty">No tickets. Tickets open automatically for Warning/Critical alerts.</div> :
          <div className="table-wrap"><table><thead><tr><th>#</th><th>station</th><th>location</th><th>alert</th><th>state</th><th>recommendations</th><th>action</th></tr></thead>
            <tbody>{shown.slice(0, TICKET_PAGE).map((t) => (
              <tr key={t.id}><td className="num">{t.id}</td><td className="mono"><a href="#" onClick={(e) => { e.preventDefault(); setSel(t.station_id) }}>{t.station_id}</a></td>
                <td className="mono muted">{t.location_status === 'available' && t.lat != null && t.lon != null ? `${Number(t.lat).toFixed(4)}, ${Number(t.lon).toFixed(4)}` : 'location unavailable'}</td>
                <td><span className="chip">{t.alert_type}</span> <span className={`badge ${t.severity}`}>{t.severity}</span></td><td>{t.state}</td>
                <td style={{ maxWidth: 420 }}><Recommendations ticket={t} /></td>
                <td>
                  {t.state === 'ALERT' && <button onClick={() => act(`/tickets/${t.id}/decision_support`, { language: lang })}>Accept decision support</button>}
                  {t.state === 'DECISION_SUPPORT' && <AssignForm officers={officers} onAssign={(o, iv) => act(`/tickets/${t.id}/assign`, { officer_id: o, intervention: iv })} />}
                  {t.state === 'GEO_TAGGED_OFFICER_REPORT' && <button onClick={() => act(`/tickets/${t.id}/close`)}>Evaluate &amp; close</button>}
                  {t.state === 'OUTCOME' && <span>{t.notes.outcome?.verdict}</span>}
                </td></tr>))}</tbody></table></div>}
      </div>
      <div className="card"><h2>Alerts</h2><AlertsTable lang={lang} refreshKey={k} onSelect={setSel} /></div>
    </>
  )
}

function AssignForm({ officers, onAssign }) {
  const [o, setO] = useState(''), [iv, setIv] = useState('')
  if (!officers.length) return <span className="muted">No field officers: create one (role FIELD_OFFICER).</span>
  return (
    <span className="row">
      <select aria-label="officer" value={o} onChange={(e) => setO(e.target.value)}><option value="">officer…</option>{officers.map((x) => <option key={x.id} value={x.id}>{x.username}</option>)}</select>
      <input aria-label="intervention" placeholder="intervention" value={iv} onChange={(e) => setIv(e.target.value)} />
      <button disabled={!o || !iv} onClick={() => onAssign(+o, iv)}>Assign</button>
    </span>
  )
}
