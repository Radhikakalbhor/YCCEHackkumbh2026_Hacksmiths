import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import StationMap from '../map/StationMap.jsx'
import TrendChart from '../charts/TrendChart.jsx'
import PipelineTimeline from '../components/PipelineTimeline.jsx'
import { AlertsTable, Exports, Recommendations, UploadPanel } from '../components/Panels.jsx'

// Station detail, forecasts, tickets, assignment.
export default function WaterManager({ lang }) {
  const [sel, setSel] = useState(null), [k, setK] = useState(0)
  const [tickets, setTickets] = useState([]), [officers, setOfficers] = useState([]), [fc, setFc] = useState([])
  const [msg, setMsg] = useState('')
  useEffect(() => { api('/tickets').then(setTickets).catch(() => {}); api('/users/officers').then(setOfficers).catch(() => {}) }, [k])
  useEffect(() => { if (sel) api(`/forecasts/${encodeURIComponent(sel)}`).then(setFc).catch(() => setFc([])) }, [sel, k])
  const act = async (path, body) => {
    try { await api(path, { method: 'POST', body }); setMsg('ok'); setK(k + 1) } catch (e) { setMsg(String(e)) }
  }
  return (
    <>
      <div className="card"><h2>Ingest</h2><UploadPanel lang={lang} onResult={() => setK(k + 1)} /></div>
      <div className="grid2">
        <div className="card"><h2>Stations</h2><StationMap onSelect={setSel} refreshKey={k} /></div>
        <div className="card"><h2>Live pipeline</h2><PipelineTimeline onDone={() => setK((x) => x + 1)} /></div>
      </div>
      <div className="card"><h2>Station {sel || '—'} <Exports stationId={sel} /></h2>
        <TrendChart stationId={sel} refreshKey={k} />
        <table><thead><tr><th>horizon</th><th>target</th><th>forecast (m bgl)</th><th>90% interval</th><th>model</th></tr></thead>
          <tbody>{fc.slice(0, 3).map((f) => <tr key={f.id}><td>{f.horizon}</td><td>{f.target_ts}</td><td>{f.yhat.toFixed(2)}</td><td>{f.lo.toFixed(2)} – {f.hi.toFixed(2)}</td><td>{f.model}</td></tr>)}</tbody></table>
      </div>
      <div className="card"><h2>Tickets {msg && <span className="muted">{msg}</span>}</h2>
        <table><thead><tr><th>#</th><th>station</th><th>alert</th><th>state</th><th>recommendations</th><th>action</th></tr></thead>
          <tbody>{tickets.map((t) => (
            <tr key={t.id}><td>{t.id}</td><td>{t.station_id}</td><td>{t.alert_type} / {t.severity}</td><td>{t.state}</td>
              <td style={{ maxWidth: 420 }}><Recommendations ticket={t} /></td>
              <td>
                {t.state === 'ALERT' && <button onClick={() => act(`/tickets/${t.id}/decision_support`, { language: lang })}>Accept decision support</button>}
                {t.state === 'DECISION_SUPPORT' && <AssignForm officers={officers} onAssign={(o, iv) => act(`/tickets/${t.id}/assign`, { officer_id: o, intervention: iv })} />}
                {t.state === 'GEO_TAGGED_OFFICER_REPORT' && <button onClick={() => act(`/tickets/${t.id}/close`)}>Evaluate & close</button>}
                {t.state === 'OUTCOME' && <span>{t.notes.outcome?.verdict}</span>}
              </td></tr>))}</tbody></table>
      </div>
      <div className="card"><h2>Alerts</h2><AlertsTable lang={lang} refreshKey={k} onSelect={setSel} /></div>
    </>
  )
}

function AssignForm({ officers, onAssign }) {
  const [o, setO] = useState(''), [iv, setIv] = useState('')
  return (
    <span style={{ display: 'inline-flex', gap: 4, flexWrap: 'wrap' }}>
      <select value={o} onChange={(e) => setO(e.target.value)}><option value="">officer…</option>{officers.map((x) => <option key={x.id} value={x.id}>{x.username}</option>)}</select>
      <input placeholder="intervention" value={iv} onChange={(e) => setIv(e.target.value)} />
      <button disabled={!o || !iv} onClick={() => onAssign(+o, iv)}>Assign</button>
    </span>
  )
}
