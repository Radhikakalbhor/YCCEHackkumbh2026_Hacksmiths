import React, { useEffect, useMemo, useState } from 'react'
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api, fmt, LABEL_COLORS, riskClass } from '../api.js'

const NA = <span className="muted">Data unavailable</span>

function parseWhy(why) {
  if (!why) return '—'
  try {
    const j = typeof why === 'string' ? JSON.parse(why) : why
    return j.reason || (j.gates && j.gates[0]) || (j.features ? Object.keys(j.features).slice(0, 3).join(', ') : '—')
  } catch {
    return String(why).slice(0, 120)
  }
}

function shortDate(ts) {
  return ts ? String(ts).replace('T', ' ').slice(0, 10) : '—'
}

export default function DemoMode() {
  const [list, setList] = useState(null)
  const [sid, setSid] = useState('')
  const [data, setData] = useState(null)
  const [cmp, setCmp] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    setErr('')
    api('/demo/stations')
      .then((res) => {
        setList(res)
        if (res?.stations?.length) {
          setSid((prev) => prev || res.stations[0].station_id)
        }
      })
      .catch((e) => setErr(String(e)))
  }, [])

  useEffect(() => {
    if (!sid) return
    let cancelled = false
    setBusy(true)
    setErr('')
    setData(null)
    setCmp(null)
    const id = encodeURIComponent(sid)
    Promise.all([
      api(`/demo/station/${id}?limit=500`),
      api(`/forecasts/${id}/compare`).catch(() => null),
    ])
      .then(([d, c]) => {
        if (cancelled) return
        setData(d)
        setCmp(c)
      })
      .catch((e) => {
        if (!cancelled) setErr(String(e))
      })
      .finally(() => {
        if (!cancelled) setBusy(false)
      })
    return () => { cancelled = true }
  }, [sid])

  const chartData = useMemo(() => {
    if (!data?.series?.length) return []
    return data.series.map((p) => ({
      date: shortDate(p.ts),
      ts: p.ts,
      raw: p.value_raw_m,
      clean: p.value_clean_m,
      label: p.label,
    }))
  }, [data])

  const st = data?.station
  const counts = data?.counts
  const an = data?.analytics
  const md = data?.missing_data || {}
  const prov = data?.provenance || {}
  const gwlModels = cmp?.gwl?.models || {}
  const hasForecastRows = (data?.persisted_forecasts?.length || 0) > 0
  const hasModelForecasts = cmp?.available && Object.keys(gwlModels).length > 0

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <div className="card">
        <div className="card-head">
          <h2>Read-only Demo Mode</h2>
          <span className="chip">Imported datasets only</span>
          <span className="chip">Read-only</span>
          <span className="sp" />
          {list?.stations?.length > 0 && (
            <label className="row" style={{ fontSize: 12 }}>
              <span className="muted">Station</span>
              <select
                aria-label="Select demo station"
                value={sid}
                onChange={(e) => setSid(e.target.value)}
              >
                {list.stations.map((s) => (
                  <option key={s.station_id} value={s.station_id}>
                    {s.station_id} ({s.district || 'Unknown'} · {s.raw_count.toLocaleString()} raw · {s.qc_event_count.toLocaleString()} QC)
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>

        <p className="muted" style={{ margin: 0 }}>
          Displays actual records directly from Supabase PostgreSQL tables without modifying imported datasets,
          generating synthetic measurements, or querying external sources.
        </p>

        {err && <p className="err" role="alert" style={{ marginTop: 12 }}>{err}</p>}
        {!list && !err && <p className="muted" style={{ marginTop: 12 }}>Loading imported stations…</p>}
        {list && !list.stations?.length && (
          <div className="empty" style={{ marginTop: 12 }}>
            No imported DWLR stations with QC-validated records are available in the database
          </div>
        )}
      </div>

      {busy && <div className="card muted">Loading station records and analytics…</div>}

      {data && (
        <>
          <div className="kpis">
            <div className="kpi">
              <div className="v">{counts?.raw_count?.toLocaleString() ?? 'Data unavailable'}</div>
              <div className="l">Historical observations (readings_raw)</div>
            </div>
            <div className="kpi">
              <div className="v">{counts?.clean_count?.toLocaleString() ?? 'Data unavailable'}</div>
              <div className="l">QC-processed rows (readings_clean)</div>
            </div>
            <div className="kpi">
              <div className="v">{(data.qc_counts || []).reduce((a, b) => a + b.count, 0).toLocaleString()}</div>
              <div className="l">QC events logged (qc_events)</div>
            </div>
            <div className="kpi">
              <div className="v">{data.alerts?.length?.toLocaleString() ?? '0'}</div>
              <div className="l">Alerts (recent 25 shown)</div>
            </div>
            <div className="kpi">
              <div className="v">{an?.risk?.level || an?.risk || 'Data unavailable'}</div>
              <div className="l">Analytical risk class</div>
            </div>
          </div>

          <div className="card">
            <div className="card-head">
              <h2>1. Station metadata &amp; data provenance</h2>
              <span className="chip">Station metadata</span>
            </div>
            <div className="grid-even">
              <dl className="kv">
                <dt>Station ID</dt><dd>{st?.station_id || NA}</dd>
                <dt>District / state</dt><dd>{st?.district || 'Data unavailable'}{st?.state ? `, ${st.state}` : ''}</dd>
                <dt>Coordinates</dt><dd>{st?.lat != null && st?.lon != null ? `${Number(st.lat).toFixed(5)}, ${Number(st.lon).toFixed(5)}` : NA}</dd>
                <dt>Unit / kind</dt><dd>{st?.unit || 'Data unavailable'} · {st?.level_kind || 'Data unavailable'}</dd>
                <dt>Date range</dt><dd>{counts?.date_min ? `${shortDate(counts.date_min)} to ${shortDate(counts.date_max)}` : NA}</dd>
                <dt>Raw source tag(s)</dt><dd>{data.raw_sources?.length ? data.raw_sources.join(', ') : NA}</dd>
              </dl>
              <dl className="kv">
                <dt>Historical obs.</dt><dd>{prov.historical_observation}</dd>
                <dt>QC classification</dt><dd>{prov.qc_classification}</dd>
                <dt>Analytics</dt><dd>{prov.analytical_result}</dd>
                <dt>Forecasts</dt><dd>{prov.model_forecast}</dd>
                <dt>Synthetic data</dt><dd>{data.synthetic_data ? 'yes' : 'no'}</dd>
                <dt>External sources</dt><dd>{data.external_sources ? 'yes' : 'no'}</dd>
              </dl>
            </div>
          </div>

          <div className="card">
            <div className="card-head">
              <h2>2. Historical groundwater trend (raw vs QC-cleaned)</h2>
              <span className="chip">Historical observation</span>
              <span className="chip">QC-derived classification</span>
              <span className="sp" />
              <span className="muted">
                Showing {data.series_returned.toLocaleString()} of {data.series_total.toLocaleString()} rows ({st?.unit || 'm'})
              </span>
            </div>
            {chartData.length === 0 ? (
              <div className="empty">Insufficient historical data for this station</div>
            ) : (
              <div style={{ height: 280 }}>
                <ResponsiveContainer>
                  <LineChart data={chartData} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="2 4" vertical={false} />
                    <XAxis dataKey="date" fontSize={11} minTickGap={36} />
                    <YAxis fontSize={11} width={48} reversed />
                    <Tooltip
                      formatter={(v, name) => [v != null ? `${fmt(v, 3)} ${st?.unit || 'm'}` : 'Data unavailable', name]}
                      labelFormatter={(lbl, payload) => {
                        const row = payload?.[0]?.payload
                        return row ? `${String(row.ts).replace('T', ' ').slice(0, 16)} · QC: ${row.label || '—'}` : lbl
                      }}
                    />
                    <Legend />
                    <Line type="monotone" dataKey="raw" name="Raw (readings_raw)" stroke="#94a3b8" dot={false} strokeWidth={1.25} connectNulls={false} />
                    <Line type="monotone" dataKey="clean" name="QC-cleaned (readings_clean)" stroke="var(--accent)" dot={false} strokeWidth={1.75} connectNulls={false} />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            )}
          </div>

          <div className="grid-even">
            <div className="card">
              <div className="card-head">
                <h2>3. Genuine anomaly &amp; QC detection</h2>
                <span className="chip">QC-derived classification</span>
              </div>
              {!data.qc_counts?.length ? (
                <div className="empty">No qualifying anomaly or QC events in the available records for this station</div>
              ) : (
                <>
                  <div style={{ display: 'grid', gap: 6, marginBottom: 16 }}>
                    {data.qc_counts.map((q) => {
                      const total = data.qc_counts.reduce((a, b) => a + b.count, 0) || 1
                      return (
                        <div key={q.label} style={{ display: 'grid', gridTemplateColumns: '150px 1fr 64px', gap: 8, alignItems: 'center', fontSize: 12 }}>
                          <span className="chip">{q.label}</span>
                          <div className="bar"><span style={{ width: `${Math.max((q.count / total) * 100, 1)}%`, background: LABEL_COLORS[q.label] || 'var(--none)' }} /></div>
                          <span className="num">{q.count.toLocaleString()}</span>
                        </div>
                      )
                    })}
                  </div>
                  <div className="table-wrap" style={{ maxHeight: 260 }}>
                    <table>
                      <thead><tr><th>Timestamp</th><th>Layer</th><th>Label</th><th>Reason</th></tr></thead>
                      <tbody>
                        {data.qc_events.map((e) => (
                          <tr key={e.id}>
                            <td className="mono">{shortDate(e.ts)}</td>
                            <td><span className="chip">{e.layer}</span></td>
                            <td><span className="chip" style={{ color: LABEL_COLORS[e.label] }}>{e.label}</span></td>
                            <td className="muted">{parseWhy(e.why)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </div>

            <div className="card">
              <div className="card-head">
                <h2>4. Analytics &amp; alerts</h2>
                <span className="chip">Calculated analytical result</span>
              </div>
              {an ? (
                <dl className="kv" style={{ marginBottom: 16 }}>
                  <dt>Risk class</dt><dd><span className={`badge ${riskClass(an.risk?.level || an.risk)}`}>{an.risk?.level || an.risk || 'Data unavailable'}</span></dd>
                  <dt>30-day slope</dt><dd>{an.slope_30d_m_per_day != null ? `${fmt(an.slope_30d_m_per_day * 100, 2)} cm/day` : NA}</dd>
                  <dt>Long-term trend</dt><dd>{an.trend_m_per_year != null ? `${fmt(an.trend_m_per_year, 3)} m/yr` : NA}</dd>
                  <dt>Depth percentile</dt><dd>{an.depth_percentile != null ? `${fmt(an.depth_percentile, 0)}` : NA}</dd>
                  <dt>Rain lag</dt><dd>{an.rain_lag_days != null ? `${an.rain_lag_days} d` : NA}</dd>
                </dl>
              ) : (
                <div className="empty" style={{ marginBottom: 16 }}>Data unavailable: no persisted analytics record for this station</div>
              )}

              {!data.alerts?.length ? (
                <div className="empty">No qualifying alerts triggered by the available records for this station</div>
              ) : (
                <div className="table-wrap" style={{ maxHeight: 240 }}>
                  <table>
                    <thead><tr><th>Date</th><th>Trigger</th><th>Severity</th><th>Status</th><th>Message</th></tr></thead>
                    <tbody>
                      {data.alerts.map((a) => (
                        <tr key={a.id}>
                          <td className="mono">{shortDate(a.ts)}</td>
                          <td><span className="chip">{a.alert_type}</span></td>
                          <td><span className={`badge ${riskClass(a.severity)}`}>{a.severity}</span></td>
                          <td>{a.status}</td>
                          <td className="muted">{a.message || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>

          <div className="card">
            <div className="card-head">
              <h2>5. Model-generated forecasts &amp; missing-data disclosures</h2>
              <span className="chip">Model-generated forecast</span>
            </div>
            {hasModelForecasts ? (
              <>
                <div className="table-wrap" style={{ marginBottom: 12 }}>
                  <table>
                    <thead>
                      <tr><th>Model</th><th className="num">7d (m)</th><th className="num">1m (m)</th><th className="num">6m (m)</th><th className="num">Latency</th></tr>
                    </thead>
                    <tbody>
                      {Object.entries(gwlModels).map(([mn, mv]) => (
                        <tr key={mn}>
                          <td>{mn}</td>
                          {['7d', '1m', '6m'].map((h) => {
                            const x = mv.horizons?.[h]
                            return <td key={h} className="num">{x ? `${fmt(x.yhat_depth_m)} [${fmt(x.lo)}–${fmt(x.hi)}]` : 'Data unavailable'}</td>
                          })}
                          <td className="num">{mv.latency_ms} ms</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="muted" style={{ margin: '0 0 12px' }}>{cmp.model_training_note}</p>
              </>
            ) : hasForecastRows ? (
              <div className="table-wrap" style={{ marginBottom: 12 }}>
                <table>
                  <thead><tr><th>Horizon</th><th>Target</th><th>Model</th><th className="num">Depth (m)</th><th className="num">Interval</th></tr></thead>
                  <tbody>
                    {data.persisted_forecasts.map((f, i) => (
                      <tr key={i}>
                        <td>{f.horizon}</td>
                        <td className="mono">{shortDate(f.target_ts)}</td>
                        <td>{f.model || '—'}</td>
                        <td className="num">{f.yhat_depth_m != null ? fmt(f.yhat_depth_m) : 'Data unavailable'}</td>
                        <td className="num">{f.lo != null && f.hi != null ? `${fmt(f.lo)}–${fmt(f.hi)}` : 'Data unavailable'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="empty" style={{ marginBottom: 12 }}>
                Data unavailable: no persisted forecast rows exist in the forecasts table and trained model outputs are unavailable for this station
              </div>
            )}

            <div className="notice" style={{ display: 'grid', gap: 4, fontSize: 12 }}>
              {md.rainfall_in_groundwater_dataset && <div><b>Rainfall:</b> {md.rainfall_reason}</div>}
              {!md.extraction_volumes_available && <div><b>Extraction stage:</b> {md.extraction_reason}</div>}
              {!md.aquifer_metadata_available && <div><b>Aquifer metadata:</b> Not present in imported station records; specific-yield norms remain unverified</div>}
            </div>
          </div>

          <div className="card">
            <div className="card-head">
              <h2>6. Traceable source records (sample)</h2>
              <span className="chip">Historical observation</span>
              <span className="muted">Latest 20 rows from readings_clean joined to readings_raw</span>
            </div>
            <div className="table-wrap" style={{ maxHeight: 280 }}>
              <table>
                <thead>
                  <tr>
                    <th>Timestamp</th>
                    <th className="num">Original value</th>
                    <th>Unit</th>
                    <th className="num">Raw (m)</th>
                    <th className="num">Clean (m)</th>
                    <th>QC label</th>
                    <th>Source</th>
                  </tr>
                </thead>
                <tbody>
                  {data.series.slice(-20).reverse().map((r, i) => (
                    <tr key={`${r.ts}-${i}`}>
                      <td className="mono">{String(r.ts).replace('T', ' ').slice(0, 16)}</td>
                      <td className="num">{r.value_original != null ? fmt(r.value_original, 3) : '—'}</td>
                      <td className="mono">{r.unit_original || '—'}</td>
                      <td className="num">{r.value_raw_m != null ? fmt(r.value_raw_m, 3) : '—'}</td>
                      <td className="num">{r.value_clean_m != null ? fmt(r.value_clean_m, 3) : '—'}</td>
                      <td><span className="chip" style={{ color: LABEL_COLORS[r.label] }}>{r.label || '—'}</span></td>
                      <td className="muted">{r.source || 'readings_raw'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
