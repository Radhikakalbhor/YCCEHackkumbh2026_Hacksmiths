import React, { useEffect, useMemo, useState } from 'react'
import { api, RISK_COLORS, RISK_ORDER, riskClass } from '../api.js'
import StationMap from '../map/StationMap.jsx'

const PAGE = 50

// KPI strip from /summary (real counts; explains empty state when nothing is ingested yet).
export function SummaryStrip({ refreshKey }) {
  const [s, setS] = useState(null), [err, setErr] = useState('')
  useEffect(() => { api('/summary').then(setS).catch((e) => setErr(String(e))) }, [refreshKey])
  if (err) return <p className="err">{err}</p>
  if (!s) return <div className="kpis" aria-busy="true" />
  const total = Object.values(s.risk || {}).reduce((a, b) => a + b, 0) || 1
  return (
    <div className="kpis">
      <div className="kpi"><div className="v">{s.stations.toLocaleString()}</div><div className="l">stations / wells</div></div>
      <div className="kpi"><div className="v">{s.stations_with_coords.toLocaleString()}</div><div className="l">with coordinates</div></div>
      <div className="kpi"><div className="v">{(s.readings_timestamp + s.readings_seasonal).toLocaleString()}</div>
        <div className="l">readings ({s.readings_seasonal.toLocaleString()} seasonal)</div></div>
      <div className="kpi"><div className="v">{s.open_alerts.toLocaleString()}</div><div className="l">open alerts</div></div>
      <div className="kpi" style={{ gridColumn: 'span 2' }}>
        <div className="l">risk class distribution</div>
        <div className="bar-stack" role="img" aria-label={RISK_ORDER.map((k) => `${k} ${s.risk?.[k] || 0}`).join(', ')}>
          {RISK_ORDER.map((k) => s.risk?.[k] ? <span key={k} style={{ width: `${(100 * s.risk[k]) / total}%`, background: RISK_COLORS[k] }} /> : null)}
        </div>
        <div className="row" style={{ marginTop: 8, gap: 12, fontSize: 12 }}>
          {RISK_ORDER.map((k) => (
            <span key={k} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, color: 'var(--fg-2)' }}>
              <span style={{ width: 8, height: 8, borderRadius: '50%', background: RISK_COLORS[k] }} />
              {k} <span className="mono muted">{(s.risk?.[k] || 0).toLocaleString()}</span>
            </span>
          ))}
          {s.risk?.['(not analysed)'] ? <span className="muted">Not analysed <span className="mono">{s.risk['(not analysed)'].toLocaleString()}</span></span> : null}
        </div>
      </div>
      {s.stations === 0 && <div className="empty" style={{ gridColumn: '1 / -1' }}>No data ingested yet. Upload a DWLR or seasonal survey file to run the pipeline.</div>}
    </div>
  )
}

// Map of stations with true coordinates + filterable, paged station table (all stations, incl. those without
// coordinates). Never generates coordinates.
export default function StationBrowser({ onSelect, selected, refreshKey, title = 'Stations' }) {
  const [data, setData] = useState(null), [err, setErr] = useState('')
  const [q, setQ] = useState(''), [risk, setRisk] = useState(''), [page, setPage] = useState(0)
  useEffect(() => { api('/map').then(setData).catch((e) => setErr(String(e))) }, [refreshKey])
  const withCoords = (data || []).filter((d) => d.has_coords).length
  const rows = useMemo(() => {
    const rank = (r) => { const i = RISK_ORDER.indexOf(r); return i < 0 ? 9 : i }
    return (data || [])
      .filter((d) => (!q || d.station_id.toLowerCase().includes(q.toLowerCase())) && (!risk || d.risk === risk))
      .sort((a, b) => rank(a.risk) - rank(b.risk) || (b.risk_score || 0) - (a.risk_score || 0) || b.open_alerts - a.open_alerts)
  }, [data, q, risk])
  useEffect(() => setPage(0), [q, risk])
  if (err) return <div className="card"><h2>{title}</h2><p className="err">{err}</p></div>
  if (!data) return <div className="card"><h2>{title}</h2><p className="muted">Loading stations…</p></div>
  const view = rows.slice(page * PAGE, (page + 1) * PAGE)
  return (
    <div className="card">
      <div className="card-head"><h2>{title}</h2><span className="muted">{data.length.toLocaleString()} total · {withCoords.toLocaleString()} with coordinates</span></div>
      {data.length === 0 && <div className="empty">No stations yet: nothing has been ingested.</div>}
      {data.length > 0 && withCoords < data.length && (
        <div className="notice" style={{ marginBottom: 12 }} role="status">
          <b>{(data.length - withCoords).toLocaleString()} station(s) have no coordinates</b>: the source file carries no
          latitude/longitude and no station metadata file was found to join, so they are listed below and not placed on
          the map. Add a station metadata file (station key, lat, lon) to map them.
        </div>
      )}
      <StationMap data={data} onSelect={onSelect} />
      {data.length > 0 && <>
        <div className="row" style={{ margin: '12px 0 8px' }}>
          <label className="field">search station<input value={q} onChange={(e) => setQ(e.target.value)} placeholder="id contains…" /></label>
          <label className="field">risk<select value={risk} onChange={(e) => setRisk(e.target.value)}>
            <option value="">all</option>{RISK_ORDER.map((r) => <option key={r} value={r}>{r}</option>)}</select></label>
          <span className="muted" style={{ alignSelf: 'end' }}>{rows.length.toLocaleString()} match(es)</span>
        </div>
        <div className="table-wrap">
          <table>
            <thead><tr><th>station</th><th>risk</th><th className="num">score</th><th className="num">open alerts</th><th>data</th><th>coordinates</th></tr></thead>
            <tbody>{view.map((d) => (
              <tr key={d.station_id} className="clickable" aria-selected={selected === d.station_id} tabIndex={0}
                onClick={() => onSelect(d.station_id)} onKeyDown={(e) => e.key === 'Enter' && onSelect(d.station_id)}>
                <td className="mono">{d.station_id}</td>
                <td><span className={`badge ${riskClass(d.risk)}`}>{d.risk}</span></td>
                <td className="num">{d.risk_score ?? '—'}</td><td className="num">{d.open_alerts}</td>
                <td><span className="chip">{d.resolution}</span></td>
                <td className="muted">{d.has_coords ? `${(+d.lat).toFixed(3)}, ${(+d.lon).toFixed(3)}` : 'none in source'}</td>
              </tr>))}</tbody>
          </table>
        </div>
        <div className="row" style={{ marginTop: 8 }}>
          <button disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
          <span className="muted">page {page + 1} / {Math.max(1, Math.ceil(rows.length / PAGE))}</span>
          <button disabled={(page + 1) * PAGE >= rows.length} onClick={() => setPage(page + 1)}>Next</button>
        </div>
      </>}
    </div>
  )
}
