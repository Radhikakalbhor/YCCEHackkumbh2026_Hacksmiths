import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import { Recommendations } from '../components/Panels.jsx'

// Mobile PWA: assigned tickets + GPS-tagged report submission. Reports queue offline and sync when back online.
const QUEUE = 'ns_report_queue'

export default function FieldOfficer() {
  const [tickets, setTickets] = useState([]), [msg, setMsg] = useState(''), [k, setK] = useState(0)
  const [queued, setQueued] = useState(JSON.parse(localStorage.getItem(QUEUE) || '[]'))
  useEffect(() => { api('/tickets').then(setTickets).catch((e) => setMsg(String(e))) }, [k])
  useEffect(() => {
    const flush = async () => {
      const q = JSON.parse(localStorage.getItem(QUEUE) || '[]'), left = []
      for (const r of q) { try { await api(`/tickets/${r.tid}/report`, { method: 'POST', body: r.body }) } catch { left.push(r) } }
      localStorage.setItem(QUEUE, JSON.stringify(left)); setQueued(left); if (left.length < q.length) setK((x) => x + 1)
    }
    window.addEventListener('online', flush); flush()
    return () => window.removeEventListener('online', flush)
  }, [])
  const open = tickets.filter((t) => t.state === 'FIELD_IMPLEMENTATION')
  return (
    <div className="officer">
      <div className="card"><h2>My assigned tickets</h2>{msg && <p className="err">{msg}</p>}
        {queued.length > 0 && <p className="notice">{queued.length} report(s) queued offline — will sync automatically</p>}
        {open.length === 0 && <p className="muted">No open assignments</p>}
        {open.map((t) => <TicketCard key={t.id} t={t} onDone={(m) => { setMsg(m); setK(k + 1) }} onQueue={(r) => { const q = [...queued, r]; localStorage.setItem(QUEUE, JSON.stringify(q)); setQueued(q) }} />)}
      </div>
      <div className="card"><h2>Completed</h2>
        {tickets.filter((t) => t.state !== 'FIELD_IMPLEMENTATION').map((t) => <div key={t.id} className="muted">#{t.id} {t.station_id} — {t.state}</div>)}
      </div>
    </div>
  )
}

function TicketCard({ t, onDone, onQueue }) {
  const [pos, setPos] = useState(null), [notes, setNotes] = useState(''), [photo, setPhoto] = useState(null), [err, setErr] = useState('')
  const locate = () => {
    if (!navigator.geolocation) return setErr('GPS not available on this device')
    navigator.geolocation.getCurrentPosition((p) => setPos({ lat: p.coords.latitude, lon: p.coords.longitude, acc: p.coords.accuracy }),
      (e) => setErr(e.message), { enableHighAccuracy: true, timeout: 15000 })
  }
  const submit = async () => {
    setErr('')
    let photo_path = null
    try {
      if (photo) {
        const form = new FormData()
        form.append('file', photo)
        const up = await api(`/tickets/${t.id}/photo`, { method: 'POST', form })
        photo_path = up.photo_path
      }
      const body = { lat: pos.lat, lon: pos.lon, ts: new Date().toISOString(), notes, photo_path }
      await api(`/tickets/${t.id}/report`, { method: 'POST', body })
      onDone(`ticket ${t.id} reported`)
    } catch (e) {
      if (!navigator.onLine) {
        onQueue({ tid: t.id, body: { lat: pos.lat, lon: pos.lon, ts: new Date().toISOString(), notes } })
        onDone('offline: report queued')
      } else setErr(String(e))
    }
  }
  return (
    <div className="ticket-item">
      <div><b>#{t.id} · {t.station_id}</b> <span className="muted">{t.alert_type} · {t.severity}</span></div>
      <div className="muted">Station location: {t.location_status === 'available' && t.lat != null && t.lon != null ? `${Number(t.lat).toFixed(5)}, ${Number(t.lon).toFixed(5)}` : 'location unavailable'}</div>
      <div className="muted">Intervention: {t.notes?.implementation?.intervention || '—'}</div>
      <Recommendations ticket={t} />
      <div className="row">
        <button type="button" onClick={locate}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
            <path d="M12 21s-6-5.3-6-10a6 6 0 1 1 12 0c0 4.7-6 10-6 10Z" /><circle cx="12" cy="11" r="2.2" />
          </svg>
          Get GPS
        </button>
        {pos && <span className="muted mono">{pos.lat.toFixed(5)}, {pos.lon.toFixed(5)} (±{Math.round(pos.acc)} m)</span>}
      </div>
      <label className="field">Site photo (optional, PNG/JPEG/WEBP, ≤5 MB)<input type="file" accept="image/png,image/jpeg,image/webp" capture="environment" onChange={(e) => setPhoto(e.target.files?.[0] || null)} /></label>
      <textarea rows={3} style={{ width: '100%' }} placeholder="Summary of work completed on site" value={notes} onChange={(e) => setNotes(e.target.value)} />
      <div className="row">
        <button className="primary" disabled={!pos || !notes} onClick={submit}>Submit geo-tagged report</button>
        {err && <span className="err">{err}</span>}
      </div>
    </div>
  )
}
