import React, { useState } from 'react'
import { Bar, CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import ProvenanceTag from './ProvenanceTag.jsx'

export default function InterventionsSection({
  interventions,
  selected,
  performance,
  canManage,
  canProgress,
  canMedia,
  canObserve,
  canTicket,
  onSelect,
  onOpenTicket,
  onAddProgress,
  onUploadMedia,
  onAddCost,
  onAddObservation,
}) {
  const [pct, setPct] = useState('50')
  const [progNotes, setProgNotes] = useState('')
  const [progLat, setProgLat] = useState('')
  const [progLon, setProgLon] = useState('')
  const [costAmt, setCostAmt] = useState('')
  const [costKind, setCostKind] = useState('actual')
  const [obsStatus, setObsStatus] = useState('operational')
  const [obsDepth, setObsDepth] = useState('')
  const [file, setFile] = useState(null)

  return (
    <div className="card">
      <div className="card-head">
        <h2>Historical &amp; Active Interventions, Costs &amp; Groundwater Impact</h2>
      </div>

      {!interventions ? (
        <p className="muted">Loading interventions…</p>
      ) : interventions.length === 0 ? (
        <div className="empty">No interventions recorded yet. Save an assessment and click &ldquo;Plan&rdquo; on a recommended structure.</div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>Title</th>
                <th>Structure</th>
                <th>Location</th>
                <th>Install Date</th>
                <th>Status</th>
                <th>Ticket</th>
                <th className="num">Est. Cost (₹)</th>
              </tr>
            </thead>
            <tbody>
              {interventions.map((iv) => (
                <tr
                  key={iv.id}
                  className="clickable"
                  aria-selected={selected?.id === iv.id}
                  onClick={() => onSelect(iv.id)}
                >
                  <td className="num">{iv.id}</td>
                  <td><b>{iv.title}</b></td>
                  <td><span className="chip">{iv.structure_type}</span></td>
                  <td className="mono muted">{iv.lat != null && iv.lon != null ? `${Number(iv.lat).toFixed(4)}, ${Number(iv.lon).toFixed(4)}` : (iv.district || 'Unassigned')}</td>
                  <td className="mono">{iv.install_date || '—'}</td>
                  <td><span className="chip">{iv.status}</span></td>
                  <td className="mono">{iv.ticket_id ? `#${iv.ticket_id}` : '—'}</td>
                  <td className="num">{iv.estimated_cost_inr != null ? Number(iv.estimated_cost_inr).toLocaleString() : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {selected && (
        <div style={{ marginTop: 14, display: 'grid', gap: 14 }}>
          <div className="grid-even">
            <div className="card" style={{ padding: 12 }}>
              <div className="card-head">
                <h2>Intervention #{selected.id}: {selected.title}</h2>
                <ProvenanceTag type="measured" />
              </div>
              <dl className="kv">
                <dt>Structure</dt><dd>{selected.structure_type}</dd>
                <dt>Status</dt><dd>{selected.status}</dd>
                <dt>Estimated cost</dt><dd>₹{Number(selected.cost_summary?.estimated_total_inr || 0).toLocaleString()} <ProvenanceTag type="estimated" /></dd>
                <dt>Actual cost</dt><dd>₹{Number(selected.cost_summary?.actual_total_inr || 0).toLocaleString()} <ProvenanceTag type="measured" /></dd>
                <dt>Linked DWLR stations</dt>
                <dd>{(selected.stations || []).length ? selected.stations.map((s) => `${s.station_id} (${s.distance_km ?? '?'} km)`).join(', ') : 'None within radius'}</dd>
                <dt>Governance ticket</dt><dd>{selected.ticket_id ? `Ticket #${selected.ticket_id}` : 'Not opened yet'}</dd>
              </dl>

              {canTicket && !selected.ticket_id && (
                <div style={{ marginTop: 8 }}>
                  <button type="button" className="primary" onClick={() => onOpenTicket(selected.id)}>
                    Open Implementation Governance Ticket
                  </button>
                </div>
              )}

              {canProgress && (
                <div style={{ marginTop: 10, borderTop: '1px solid var(--border-soft)', paddingTop: 8 }}>
                  <h3 className="h3">Log Progress</h3>
                  <div className="row">
                    <input type="number" min="0" max="100" style={{ width: 80 }} aria-label="Percent complete" value={pct} onChange={(e) => setPct(e.target.value)} />
                    <input placeholder="Notes" value={progNotes} onChange={(e) => setProgNotes(e.target.value)} />
                    <input placeholder="GPS lat (opt)" style={{ width: 100 }} value={progLat} onChange={(e) => setProgLat(e.target.value)} />
                    <input placeholder="GPS lon (opt)" style={{ width: 100 }} value={progLon} onChange={(e) => setProgLon(e.target.value)} />
                    <button
                      type="button"
                      onClick={() => onAddProgress(selected.id, {
                        milestone_status: Number(pct) >= 100 ? 'completed' : 'in_progress',
                        pct_complete: Number(pct),
                        notes: progNotes || null,
                        lat: progLat !== '' ? Number(progLat) : null,
                        lon: progLon !== '' ? Number(progLon) : null,
                      })}
                    >
                      Save Progress
                    </button>
                  </div>
                </div>
              )}

              {canManage && (
                <div style={{ marginTop: 10, borderTop: '1px solid var(--border-soft)', paddingTop: 8 }}>
                  <h3 className="h3">Record Cost (INR)</h3>
                  <div className="row">
                    <select value={costKind} onChange={(e) => setCostKind(e.target.value)} aria-label="Cost kind">
                      <option value="actual">Actual</option>
                      <option value="estimated">Estimated</option>
                    </select>
                    <input type="number" min="1" placeholder="Amount INR" value={costAmt} onChange={(e) => setCostAmt(e.target.value)} />
                    <button
                      type="button"
                      disabled={!costAmt || Number(costAmt) <= 0}
                      onClick={() => { onAddCost(selected.id, { cost_kind: costKind, amount_inr: Number(costAmt) }); setCostAmt('') }}
                    >
                      Add Cost
                    </button>
                  </div>
                </div>
              )}

              {canMedia && (
                <div style={{ marginTop: 10, borderTop: '1px solid var(--border-soft)', paddingTop: 8 }}>
                  <h3 className="h3">Upload Evidence Photo / PDF (≤5 MB)</h3>
                  <div className="row">
                    <input type="file" accept="image/jpeg,image/png,image/webp,application/pdf" onChange={(e) => setFile(e.target.files?.[0] || null)} />
                    <button type="button" disabled={!file} onClick={() => { onUploadMedia(selected.id, file); setFile(null) }}>
                      Upload
                    </button>
                  </div>
                </div>
              )}

              {canObserve && (
                <div style={{ marginTop: 10, borderTop: '1px solid var(--border-soft)', paddingTop: 8 }}>
                  <h3 className="h3">Post-Installation Observation</h3>
                  <div className="row">
                    <select value={obsStatus} onChange={(e) => setObsStatus(e.target.value)} aria-label="Functional status">
                      <option value="operational">Operational</option>
                      <option value="partially_operational">Partially operational</option>
                      <option value="silted_needs_maintenance">Silted (needs maintenance)</option>
                      <option value="dry">Dry</option>
                    </select>
                    <input type="number" step="0.1" placeholder="WL m bgl (opt)" style={{ width: 120 }} value={obsDepth} onChange={(e) => setObsDepth(e.target.value)} />
                    <button
                      type="button"
                      onClick={() => { onAddObservation(selected.id, { functional_status: obsStatus, water_level_m_bgl: obsDepth !== '' ? Number(obsDepth) : null, provenance: 'measured' }); setObsDepth('') }}
                    >
                      Log Observation
                    </button>
                  </div>
                </div>
              )}
            </div>

            <div className="card" style={{ padding: 12 }}>
              <div className="card-head">
                <h2>Pre / Post DWLR Groundwater Response</h2>
                <ProvenanceTag type="measured" />
              </div>
              {!performance ? (
                <p className="muted">Loading performance analytics…</p>
              ) : (
                <>
                  <div className="info" style={{ marginBottom: 8 }}>
                    <b>Attribution status:</b> {performance.attribution_status}
                    <div className="muted" style={{ marginTop: 4 }}>{performance.summary}</div>
                  </div>
                  {performance.comparison && (
                    <dl className="kv" style={{ marginBottom: 8 }}>
                      <dt>Station</dt><dd>{performance.selected_station_id}</dd>
                      <dt>Equal window</dt><dd>{performance.effective_window_days} days pre vs post</dd>
                      <dt>Water-level change (+ rise)</dt><dd>{performance.comparison.water_level_rise_m ?? '—'} m</dd>
                      <dt>Evidence check</dt><dd>{performance.sufficient_evidence ? 'Sufficient window (association only)' : 'Insufficient evidence'}</dd>
                    </dl>
                  )}
                  {Array.isArray(performance.response_series) && performance.response_series.length > 0 ? (
                    <div style={{ height: 210 }}>
                      <ResponsiveContainer>
                        <ComposedChart data={performance.response_series}>
                          <CartesianGrid strokeDasharray="2 4" vertical={false} />
                          <XAxis dataKey="date" fontSize={10} />
                          <YAxis yAxisId="d" orientation="left" reversed fontSize={11} unit=" m" />
                          <YAxis yAxisId="r" orientation="right" fontSize={11} unit=" mm" />
                          <Tooltip />
                          <Legend />
                          <Bar yAxisId="r" dataKey="rainfall_mm" name="Rainfall (mm)" fill="#38bdf8" />
                          <Line yAxisId="d" type="monotone" dataKey="depth_m_bgl" name="Depth (m bgl)" stroke="#0f172a" dot={false} />
                        </ComposedChart>
                      </ResponsiveContainer>
                    </div>
                  ) : (
                    <div className="empty">No paired DWLR series available for pre/post charting.</div>
                  )}
                  <h3 className="h3" style={{ marginTop: 8 }}>Scientific Limitations</h3>
                  <ul className="reasons">
                    {(performance.limitations || []).map((l, idx) => <li key={idx}>{l}</li>)}
                  </ul>
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
