import React, { useEffect, useState } from 'react'
import { api, download } from '../api.js'
import { WeatherAlertEvidence } from './WeatherAlertEvidence.jsx'

export function AlertsTable({ lang, refreshKey, onSelect, limit = 200 }) {
  const [rows, setRows] = useState(null), [err, setErr] = useState(''), [status, setStatus] = useState('OPEN')
  useEffect(() => { api(`/alerts?lang=${lang}${status ? `&status=${status}` : ''}`).then(setRows).catch((e) => setErr(String(e))) }, [lang, refreshKey, status])
  if (err) return <p className="err">{err}</p>
  if (!rows) return <p className="muted">Loading alerts…</p>
  return (
    <>
      <div className="row" style={{ marginBottom: 8 }}>
        <label className="field">status<select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="OPEN">open</option><option value="CLEARED">cleared</option><option value="">all</option></select></label>
        <span className="muted" style={{ alignSelf: 'end' }}>{rows.length >= 500 ? 'latest 500' : rows.length} alert(s){rows.length > limit ? `, showing ${limit}` : ''}</span>
      </div>
      {rows.length === 0 ? <div className="empty">No {status ? status.toLowerCase() : ''} alerts. Alerts fire only on QC-validated readings.</div> :
        <div className="table-wrap"><table><thead><tr><th>#</th><th>station</th><th>trigger</th><th>severity</th><th>status</th><th>message</th></tr></thead>
          <tbody>{rows.slice(0, limit).map((a) => (
            <tr key={a.id} className="clickable" tabIndex={0} onClick={() => onSelect && onSelect(a.station_id)} onKeyDown={(e) => e.key === 'Enter' && onSelect && onSelect(a.station_id)}>
              <td className="num">{a.id}</td><td className="mono">{a.station_id}</td><td><span className="chip">{a.alert_type}</span></td>
              <td><span className={`badge ${a.severity}`}>{a.severity}</span></td>
              <td>{a.status}</td><td>{a.text}{a.offline_mode && <span className="chip" style={{ marginLeft: 6 }}>offline mode</span>}<WeatherAlertEvidence alert={a} /></td>
            </tr>))}</tbody></table></div>}
    </>
  )
}

export function UploadPanel({ lang, onResult }) {
  const [file, setFile] = useState(null), [busy, setBusy] = useState(false), [msg, setMsg] = useState(''), [res, setRes] = useState(null)
  const [speed, setSpeed] = useState(6 * 3600)
  const send = async (path) => {
    if (!file) return
    const f = new FormData(); f.append('file', file); f.append('lang', lang)
    if (path === '/replay') f.append('speed', String(speed))
    setBusy(true); setMsg(''); setRes(null)
    try {
      const r = await api(path, { method: 'POST', form: f })
      setRes(r)
      setMsg(path === '/replay' ? `replay ${r.replay_id}: ${r.rows} rows` :
        `processed ${r.rows.toLocaleString()} rows · ${(r.stations_count ?? r.stations.length).toLocaleString()} station(s) · ${r.total_s} s`)
      onResult && onResult(r)
    } catch (e) { setMsg(String(e)) } finally { setBusy(false) }
  }
  const m = res?.mapping
  return (
    <div>
      <div className="row">
        <input type="file" aria-label="data file" accept=".csv,.json,.jsonl,.xlsx,.txt" onChange={(e) => setFile(e.target.files[0])} />
        <button className="primary" disabled={busy || !file} onClick={() => send('/upload')}>{busy ? 'Running…' : 'Run pipeline'}</button>
        <label className="field">replay speed (data-s per s)<input type="number" value={speed} onChange={(e) => setSpeed(+e.target.value)} style={{ width: 110 }} /></label>
        <button disabled={busy || !file} onClick={() => send('/replay')}>Replay</button>
      </div>
      {msg && <p className={msg.startsWith('4') || msg.startsWith('5') ? 'err' : 'muted'} role="status">{msg}</p>}
      {m && (
        <div className="info">
          <b>Schema mapping</b> · resolution <span className="chip">{m.resolution}</span> · unit {m.unit} ({m.unit_source}) · {m.level_kind}
          · station key: {m.station_id_source} · coordinates: {m.has_coordinates ? 'yes' : 'none'}
          {m.flag_counts && Object.keys(m.flag_counts).length > 0 && <div className="muted">quality flags: {Object.entries(m.flag_counts).map(([k, v]) => `${k} ${v.toLocaleString()}`).join(' · ')}</div>}
          {(m.notes || []).map((n, i) => <div key={i} className="muted">• {n}</div>)}
        </div>
      )}
    </div>
  )
}

export function Exports({ stationId, csv = true, pdf = true }) {
  if (!stationId) return null
  return (
    <span className="row">
      {csv && <button onClick={() => download(`/export/${encodeURIComponent(stationId)}.csv`, `${stationId}.csv`)}>Export CSV</button>}
      {pdf && <button onClick={() => download(`/export/${encodeURIComponent(stationId)}.pdf`, `${stationId}_brief.pdf`)}>PDF brief</button>}
    </span>
  )
}

export function Recommendations({ ticket }) {
  const ds = ticket?.notes?.decision_support?.recommendations || ticket?.notes?.suggested_recommendations || []
  if (!ds.length) return <p className="muted">No recommendations yet</p>
  return <ul className="reasons">{ds.map((r, i) => <li key={i}>{r.text_translated || r.text}{r.offline_mode && <span className="chip" style={{ marginLeft: 6 }}>offline mode</span>}</li>)}</ul>
}
