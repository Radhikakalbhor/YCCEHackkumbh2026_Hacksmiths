import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import StationMap from '../map/StationMap.jsx'
import { AlertsTable, Exports } from '../components/Panels.jsx'

// State/district risk map, alert counts, intervention outcomes, PDF briefs.
export default function Policymaker({ lang }) {
  const [counts, setCounts] = useState([]), [outcomes, setOutcomes] = useState([]), [sel, setSel] = useState(null)
  useEffect(() => {
    api('/alerts/counts').then(setCounts).catch(() => {})
    api('/tickets').then(setOutcomes).catch(() => {})
  }, [])
  const byDistrict = counts.reduce((m, r) => { const k = r.district || 'unassigned'; m[k] = (m[k] || 0) + r.n; return m }, {})
  return (
    <>
      <div className="grid2">
        <div className="card"><h2>Risk map</h2><StationMap onSelect={setSel} /></div>
        <div className="card">
          <h2>Alert counts</h2>
          <table><thead><tr><th>district</th><th>alerts</th></tr></thead>
            <tbody>{Object.entries(byDistrict).map(([d, n]) => <tr key={d}><td>{d}</td><td>{n}</td></tr>)}</tbody></table>
          <table style={{ marginTop: 8 }}><thead><tr><th>trigger</th><th>severity</th><th>status</th><th>n</th></tr></thead>
            <tbody>{counts.map((r, i) => <tr key={i}><td>{r.alert_type}</td><td>{r.severity}</td><td>{r.status}</td><td>{r.n}</td></tr>)}</tbody></table>
          <h2 style={{ marginTop: 12 }}>Station brief {sel && <Exports stationId={sel} csv={false} />}</h2>
          {!sel && <p className="muted">Click a station for its PDF brief.</p>}
        </div>
      </div>
      <div className="card"><h2>Intervention outcomes (data-driven)</h2>
        <table><thead><tr><th>ticket</th><th>station</th><th>intervention</th><th>verdict</th><th>slope before → after (cm/day)</th></tr></thead>
          <tbody>{outcomes.filter((t) => t.notes?.outcome).map((t) => (
            <tr key={t.id}><td>{t.id}</td><td>{t.station_id}</td><td>{t.notes.implementation?.intervention}</td>
              <td>{t.notes.outcome.verdict}</td><td>{t.notes.outcome.pre_slope_cm_per_day} → {t.notes.outcome.post_slope_cm_per_day}</td></tr>))}</tbody></table>
      </div>
      <div className="card"><h2>Alerts</h2><AlertsTable lang={lang} onSelect={setSel} /></div>
    </>
  )
}
