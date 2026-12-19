import React, { useEffect, useState } from 'react'
import { api, LABEL_COLORS } from '../api.js'

function parseReason(why) {
  if (!why) return '—'
  try {
    const j = typeof why === 'string' ? JSON.parse(why) : why
    return j.reason || (j.gates && j.gates[0]) || (j.features ? Object.keys(j.features).slice(0, 3).join(', ') : '—')
  } catch {
    return String(why).slice(0, 80)
  }
}

export default function QcValidationPanel({ onSelectStation, selectedStation }) {
  const [data, setData] = useState(null)
  const [err, setErr] = useState('')
  const [k, setK] = useState(0)

  useEffect(() => {
    setErr('')
    api('/qc/summary').then(setData).catch((e) => setErr(String(e)))
  }, [k])

  const dwlrEntries = Object.entries(data?.dwlr?.labels || {}).sort((a, b) => b[1] - a[1])
  const seasEntries = Object.entries(data?.seasonal?.labels || {}).sort((a, b) => b[1] - a[1])

  return (
    <div className="card" aria-label="Smart Data Validation and Quality Control">
      <div className="card-head">
        <h2>Smart Data Validation &amp; Quality Control</h2>
        <span className="sp" />
        <button type="button" onClick={() => setK((x) => x + 1)}>Refresh</button>
      </div>

      {err && <p className="err" role="alert">{err}</p>}
      {!data && !err && <p className="muted">Loading QC summary…</p>}

      {data && (
        <>
          <div className="kpis" style={{ marginBottom: 12 }}>
            <div className="kpi"><div className="v">{data.total_evaluated.toLocaleString()}</div><div className="l">Evaluated readings</div></div>
            <div className="kpi"><div className="v" style={{ color: 'var(--ok)' }}>{data.total_usable.toLocaleString()}</div><div className="l">Valid / usable</div></div>
            <div className="kpi"><div className="v" style={{ color: 'var(--high)' }}>{data.total_flagged.toLocaleString()}</div><div className="l">Flagged / non-normal</div></div>
            <div className="kpi"><div className="v" style={{ color: 'var(--crit)' }}>{data.sensor_spike_count.toLocaleString()}</div><div className="l">Sensor spikes</div></div>
            <div className="kpi"><div className="v" style={{ color: 'var(--warn)' }}>{data.sensor_drift_count.toLocaleString()}</div><div className="l">Sensor drift</div></div>
            <div className="kpi"><div className="v">{data.flatline_count.toLocaleString()}</div><div className="l">Flatlines</div></div>
            <div className="kpi"><div className="v">{data.missing_gap_count.toLocaleString()}</div><div className="l">Missing gaps</div></div>
            <div className="kpi"><div className="v">{data.affected_stations.toLocaleString()}</div><div className="l">Affected stations</div></div>
          </div>

          <div className="grid-even" style={{ marginBottom: 12 }}>
            <div>
              <h3 style={{ fontSize: 13, margin: '0 0 6px' }}>6-hourly DWLR QC ({data.dwlr.evaluated.toLocaleString()} evaluated · {data.dwlr.usable.toLocaleString()} usable)</h3>
              {dwlrEntries.length === 0 ? <div className="empty">No DWLR QC records.</div> : (
                <div style={{ display: 'grid', gap: 6 }}>
                  {dwlrEntries.map(([lbl, n]) => {
                    const pct = data.dwlr.evaluated ? (n / data.dwlr.evaluated) * 100 : 0
                    return (
                      <div key={lbl} style={{ display: 'grid', gridTemplateColumns: '140px 1fr 78px', gap: 8, alignItems: 'center', fontSize: 12 }}>
                        <span className="chip">{lbl}</span>
                        <div className="bar"><span style={{ width: `${Math.max(pct, 0.5)}%`, background: LABEL_COLORS[lbl] || 'var(--none)' }} /></div>
                        <span className="num">{n.toLocaleString()}</span>
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
            <div>
              <h3 style={{ fontSize: 13, margin: '0 0 6px' }}>Seasonal survey QC ({data.seasonal.evaluated.toLocaleString()} evaluated · {data.seasonal.usable.toLocaleString()} usable)</h3>
              {seasEntries.length === 0 ? <div className="empty">No seasonal QC records.</div> : (
                <div style={{ display: 'grid', gap: 6 }}>
                  {seasEntries.map(([lbl, n]) => {
                    const pct = data.seasonal.evaluated ? (n / data.seasonal.evaluated) * 100 : 0
                    return (
                      <div key={lbl} style={{ display: 'grid', gridTemplateColumns: '160px 1fr 78px', gap: 8, alignItems: 'center', fontSize: 12 }}>
                        <span className="chip">{lbl}</span>
                        <div className="bar"><span style={{ width: `${Math.max(pct, 0.5)}%`, background: LABEL_COLORS[lbl] || 'var(--none)' }} /></div>
                        <span className="num">{n.toLocaleString()}</span>
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          </div>

          <h3 style={{ fontSize: 13, margin: '0 0 6px' }}>Latest 25 flagged QC events</h3>
          {!data.latest_events?.length ? (
            <div className="empty">No QC events logged yet.</div>
          ) : (
            <div className="table-wrap" style={{ maxHeight: 280 }}>
              <table>
                <thead>
                  <tr><th>station</th><th>timestamp / period</th><th>layer</th><th>label</th><th>reason</th></tr>
                </thead>
                <tbody>
                  {data.latest_events.map((e) => (
                    <tr
                      key={e.id}
                      className="clickable"
                      tabIndex={0}
                      aria-selected={selectedStation === e.station_id}
                      style={{ cursor: 'pointer' }}
                      onClick={() => onSelectStation && onSelectStation(e.station_id)}
                      onKeyDown={(ev) => (ev.key === 'Enter' || ev.key === ' ') && onSelectStation && onSelectStation(e.station_id)}
                    >
                      <td className="mono" style={{ textDecoration: 'underline' }}>{e.station_id}</td>
                      <td className="mono">{String(e.ts || '').slice(0, 16)}</td>
                      <td><span className="chip">{e.layer}</span></td>
                      <td><span className="chip" style={{ color: LABEL_COLORS[e.label] }}>{e.label}</span></td>
                      <td className="muted">{parseReason(e.why)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="muted" style={{ marginTop: 6 }}>
            QC runs automatically during ingestion and streaming; displayed counts reflect the latest persisted results in Supabase PostgreSQL (raw readings are immutable).
          </p>
        </>
      )}
    </div>
  )
}
