import React, { useEffect, useState } from 'react'
import { api, download, RISK_COLORS } from '../api.js'

const SEV = { Watch: RISK_COLORS.Moderate, Warning: RISK_COLORS.High, Critical: RISK_COLORS.Critical }

export function AlertsTable({ lang, refreshKey, onSelect }) {
  const [rows, setRows] = useState([]), [err, setErr] = useState('')
  useEffect(() => { api(`/alerts?lang=${lang}`).then(setRows).catch((e) => setErr(String(e))) }, [lang, refreshKey])
  if (err) return <p className="err">{err}</p>
  return (
    <table><thead><tr><th>#</th><th>station</th><th>severity</th><th>status</th><th>message</th></tr></thead>
      <tbody>{rows.slice(0, 100).map((a) => (
        <tr key={a.id} onClick={() => onSelect && onSelect(a.station_id)} style={{ cursor: 'pointer' }}>
          <td>{a.id}</td><td>{a.station_id}</td>
          <td><span className="tag" style={{ background: SEV[a.severity] }}>{a.severity}</span></td>
          <td>{a.status}</td><td>{a.text}</td>
        </tr>))}</tbody></table>
  )
}

export function UploadPanel({ lang, onResult }) {
  const [file, setFile] = useState(null), [busy, setBusy] = useState(false), [msg, setMsg] = useState('')
  const [speed, setSpeed] = useState(6 * 3600)
  const send = async (path) => {
    if (!file) return
    const f = new FormData(); f.append('file', file); f.append('lang', lang)
    if (path === '/replay') f.append('speed', String(speed))
    setBusy(true); setMsg('')
    try { const r = await api(path, { method: 'POST', form: f }); setMsg(path === '/replay' ? `replay ${r.replay_id}: ${r.rows} rows` : `processed ${r.rows} rows in ${r.total_s} s`); onResult && onResult(r) }
    catch (e) { setMsg(String(e)) } finally { setBusy(false) }
  }
  return (
    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
      <input type="file" accept=".csv,.json,.jsonl,.xlsx,.txt" onChange={(e) => setFile(e.target.files[0])} />
      <button className="primary" disabled={busy || !file} onClick={() => send('/upload')}>Run pipeline</button>
      <label className="muted">replay speed (data-s per s) <input type="number" value={speed} onChange={(e) => setSpeed(+e.target.value)} style={{ width: 90 }} /></label>
      <button disabled={busy || !file} onClick={() => send('/replay')}>Replay</button>
      <span className="muted">{msg}</span>
    </div>
  )
}

export function Exports({ stationId, csv = true, pdf = true }) {
  if (!stationId) return null
  return (
    <span style={{ display: 'inline-flex', gap: 6 }}>
      {csv && <button onClick={() => download(`/export/${encodeURIComponent(stationId)}.csv`, `${stationId}.csv`)}>CSV</button>}
      {pdf && <button onClick={() => download(`/export/${encodeURIComponent(stationId)}.pdf`, `${stationId}_brief.pdf`)}>PDF brief</button>}
    </span>
  )
}

export function Recommendations({ ticket }) {
  const ds = ticket?.notes?.decision_support?.recommendations || ticket?.notes?.suggested_recommendations || []
  if (!ds.length) return <p className="muted">No recommendations yet.</p>
  return <ul>{ds.map((r, i) => <li key={i} style={{ fontSize: 13 }}>{r.text_translated || r.text}{r.offline_mode && <span className="tag" style={{ background: '#5f6368', marginLeft: 6 }}>offline mode</span>}</li>)}</ul>
}
