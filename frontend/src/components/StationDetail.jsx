import React, { useEffect, useState } from 'react'
import { Bar, BarChart, CartesianGrid, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api, fmt, riskClass, SEASON_LABEL } from '../api.js'
import TrendChart from '../charts/TrendChart.jsx'
import { Exports } from './Panels.jsx'
import { WeatherEvidence } from './WeatherLazy.jsx'

// Station detail: trend (raw vs clean + QC flags + forecast band), risk class with reasons, slopes,
// recharge per year, forecasts with intervals. All from /stations/{id}/series and /stations/{id}/analytics.
export default function StationDetail({ stationId, refreshKey, csv = true, pdf = true }) {
  const [a, setA] = useState(null), [cmp, setCmp] = useState(null), [err, setErr] = useState('')
  useEffect(() => {
    setA(null); setCmp(null); setErr('')
    if (stationId) {
      const id = encodeURIComponent(stationId)
      api(`/stations/${id}/analytics`).then(setA).catch((e) => setErr(String(e)))
      api(`/forecasts/${id}/compare`).then(setCmp).catch(() => {})
    }
  }, [stationId, refreshKey])
  if (!stationId) return <div className="card"><h2>Station detail</h2><div className="empty">Select a station from the table or map.</div></div>
  const an = a?.analytics
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="mono">{stationId}</h2>
        {an && <span className={`badge ${riskClass(an.risk?.level || an.risk)}`}>{an.risk?.level || an.risk}</span>}
        {an?.resolution && <span className="chip">{an.resolution}</span>}
        {an?.low_confidence && <span className="chip" title="fewer than 5 usable years">low confidence</span>}
        <span className="sp" /><Exports stationId={stationId} csv={csv} pdf={pdf} />
      </div>
      {err && <p className="err">{err}</p>}
      {a && !a.station?.lat && <p className="muted">No coordinates in the source data for this station{a.station?.meta?.key_column ? ` (keyed by ${a.station.meta.key_column} = ${a.station.meta.key_value})` : ''}.</p>}
      <TrendChart stationId={stationId} refreshKey={refreshKey} />
      {a && !an && <div className="empty">{a.why_empty}</div>}
      {an && an.resolution === 'seasonal' && <SeasonalAnalytics an={an} />}
      {an && an.resolution !== 'seasonal' && <DwlrAnalytics an={an} cmp={cmp} />}
      {a && <WeatherEvidence stationId={stationId} />}
    </div>
  )
}

function Risk({ risk }) {
  return (<div><h3 style={{ fontSize: 13, margin: '12px 0 4px' }}>Why this risk class</h3>
    <ul className="reasons">{(risk.reasons || risk.risk_reasons || []).map((r, i) => <li key={i}>{r}</li>)}</ul></div>)
}

function SeasonalAnalytics({ an }) {
  const rec = an.recharge || []
  const fc = an.forecast || {}
  return (
    <div className="grid-even" style={{ marginTop: 12 }}>
      <div>
        <Risk risk={an.risk} />
        <h3 style={{ fontSize: 13, margin: '12px 0 4px' }}>Long-term trend (Theil–Sen, + = deepening)</h3>
        <table><thead><tr><th>season</th><th className="num">m/yr</th><th className="num">90% CI</th><th className="num">MK p</th><th className="num">n</th></tr></thead>
          <tbody>{Object.entries(an.slopes || {}).map(([s, t]) => (
            <tr key={s}><td>{SEASON_LABEL[s] || s}</td><td className="num">{fmt(t.slope_m_per_yr, 3)}</td>
              <td className="num">{t.slope_m_per_yr == null ? '—' : `${fmt(t.slope_lo, 2)} … ${fmt(t.slope_hi, 2)}`}</td>
              <td className="num">{fmt(t.mk_p, 3)}</td><td className="num">{t.n}</td></tr>))}</tbody></table>
        <p className="muted">Trend: {an.depletion_trend}. Usable years: {an.usable_years} ({an.years?.join('–')}). QC: {Object.entries(an.qc_labels || {}).map(([k, v]) => `${k} ${v}`).join(', ')}.</p>
        <h3 style={{ fontSize: 13, margin: '12px 0 4px' }}>Forecasts</h3>
        <table><thead><tr><th>horizon</th><th>target</th><th className="num">depth m bgl</th><th className="num">90% interval</th><th>model</th></tr></thead>
          <tbody>{Object.entries(fc).map(([h, f]) => f.available ? (
            <tr key={h}><td>{h.replace('_', ' ')}</td><td>{SEASON_LABEL[f.target_season] || f.target_season} {f.target_year}</td>
              <td className="num">{fmt(f.yhat_depth_m)}</td><td className="num">{fmt(f.lo)} – {fmt(f.hi)}</td>
              <td>{f.model}{f.low_confidence && <span className="chip" style={{ marginLeft: 4 }}>low confidence</span>}</td></tr>
          ) : <tr key={h}><td>{h}</td><td colSpan={4} className="muted">{f.reason}</td></tr>)}</tbody></table>
        {Object.keys(fc).length === 0 && <div className="empty">No forecast: the forecast step has not run for this station.</div>}
        {Object.values(fc)[0]?.holdout_n_test && <p className="muted">Holdout RMSE {fmt(Object.values(fc)[0].holdout_rmse_m)} m on {Object.values(fc)[0].holdout_n_test.toLocaleString()} test samples (last 2 years, embargoed). Target periods are nominal season windows, not survey dates.</p>}
      </div>
      <div>
        <h3 style={{ fontSize: 13, margin: '12px 0 4px' }}>Monsoon rise &amp; WTF recharge per year</h3>
        {rec.length === 0 ? <div className="empty">No year has both a usable pre- and post-monsoon reading.</div> : <>
          <div style={{ height: 160 }}>
            <ResponsiveContainer>
              <BarChart data={rec} margin={{ top: 4, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="2 4" vertical={false} />
                <XAxis dataKey="year" fontSize={11} /><YAxis fontSize={11} unit=" m" width={44} />
                <ReferenceLine y={0} stroke="var(--muted)" />
                <Tooltip formatter={(v) => `${(+v).toFixed(2)} m`} />
                <Bar dataKey="rise_m" name="pre→post rise" fill="#0369a1" />
              </BarChart>
            </ResponsiveContainer>
          </div>
          <table><thead><tr><th>year</th><th className="num">pre</th><th className="num">post</th><th className="num">rise m</th><th className="num">recharge mm (Sy range)</th></tr></thead>
            <tbody>{rec.map((r) => <tr key={r.year}><td>{r.year}</td><td className="num">{fmt(r.pre_m)}</td><td className="num">{fmt(r.post_m)}</td>
              <td className="num" style={{ color: r.rise_m < 0 ? 'var(--crit)' : undefined }}>{fmt(r.rise_m)}</td>
              <td className="num">{fmt(r.recharge_wtf_mm, 0)} ({fmt(r.recharge_wtf_mm_lo, 0)}–{fmt(r.recharge_wtf_mm_hi, 0)})</td></tr>)}</tbody></table>
          <p className="muted">{an.recharge_method}. Sy {an.sy?.default} ({an.aquifer}) from norms.json{an.norms_verified ? '' : ' (UNVERIFIED placeholder)'}.</p>
        </>}
        {an.dry_or_beyond_depth_surveys > 0 && <p className="notice">{an.dry_or_beyond_depth_surveys} survey(s) recorded the well dry or the water below well depth.</p>}
      </div>
    </div>
  )
}

function DwlrAnalytics({ an, cmp }) {
  const fc = an.forecast?.horizons || {}
  const gwlModels = cmp?.gwl?.models || {}
  const benchModels = cmp?.benchmark?.models || {}
  const stage = cmp?.stage
  const qcCounts = cmp?.anomalies?.qc_label_counts || {}
  const alerts = cmp?.anomalies?.recent_alerts || []
  return (
    <div style={{ marginTop: 12, display: 'grid', gap: 12 }}>
      <div className="grid-even">
        <div>
          <Risk risk={{ reasons: an.risk_reasons }} />
          <h3 style={{ fontSize: 13, margin: '12px 0 4px' }}>Real-time anomaly detection (L1/L2/Isolation Forest/Discriminator)</h3>
          <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
            {Object.entries(qcCounts).map(([k, v]) => <span key={k} className="chip">{k}: {v.toLocaleString()}</span>)}
          </div>
          {alerts.length > 0 && (
            <ul className="reasons" style={{ marginTop: 6 }}>
              {alerts.slice(0, 4).map((al) => (
                <li key={al.id}><b>{al.severity}</b> · {al.alert_type} ({al.status}) · {String(al.ts).slice(0, 10)}</li>
              ))}
            </ul>
          )}
        </div>
        <div>
          <dl className="kv">
            <dt>30-day slope</dt><dd>{an.slope_30d_m_per_day == null ? 'Data unavailable' : `${fmt(an.slope_30d_m_per_day * 100, 2)} cm/day`}</dd>
            <dt>long-term trend</dt><dd>{fmt(an.trend_m_per_year, 3)} m/yr</dd>
            <dt>depth percentile</dt><dd>{fmt(an.depth_percentile, 0)}</dd>
            <dt>stage (proxy)</dt><dd>{an.stage_pct_proxy == null ? 'Data unavailable' : `${fmt(an.stage_pct_proxy, 0)}% ${an.stage_category_proxy || ''}`} <span className="muted">(12-mo daily proxy{an.norms_verified ? '' : '; unverified norms'})</span></dd>
            <dt>CGWB annual assessment</dt><dd className="muted">{an.cgwb_annual_assessment ? JSON.stringify(an.cgwb_annual_assessment) : 'not loaded (separate from daily proxy)'}</dd>
            <dt>rain lag</dt><dd>{an.rain_lag_days ?? 'Data unavailable'}{an.rain_lag_days != null ? ' d' : ''}</dd>
          </dl>
          {Object.keys(fc).length > 0 ? (
            <table style={{ marginTop: 8 }}><thead><tr><th>horizon</th><th>target</th><th className="num">m bgl</th><th className="num">90% interval</th><th>model</th></tr></thead>
              <tbody>{Object.entries(fc).map(([h, f]) => <tr key={h}><td>{h}</td><td>{String(f.target_date).slice(0, 10)}</td>
                <td className="num">{fmt(f.yhat_depth_m)}</td><td className="num">{fmt(f.lo)} – {fmt(f.hi)}</td><td>{f.model}</td></tr>)}</tbody></table>
          ) : <div className="empty" style={{ marginTop: 8 }}>No forecast: needs ≥30 QC-valid days and loaded forecast models.</div>}
        </div>
      </div>

      {cmp?.available && (
        <>
          <div>
            <h3 style={{ fontSize: 13, margin: '4px 0' }}>Multi-horizon GWL forecasts (6 trained models, conformal 90% interval)</h3>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr><th>model</th><th className="num">7d (m)</th><th className="num">1m (m)</th><th className="num">6m (m)</th><th className="num">latency</th></tr>
                </thead>
                <tbody>
                  {Object.entries(gwlModels).map(([mn, mv]) => (
                    <tr key={mn}>
                      <td><b>{mn}</b></td>
                      {['7d', '1m', '6m'].map((h) => {
                        const x = mv.horizons?.[h]
                        return <td key={h} className="num">{x ? `${fmt(x.yhat_depth_m)} [${fmt(x.lo)}–${fmt(x.hi)}]` : '—'}</td>
                      })}
                      <td className="num">{mv.latency_ms} ms</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="muted" style={{ marginTop: 4 }}>{cmp.model_training_note}</p>
          </div>

          <div className="grid-even">
            <div>
              <h3 style={{ fontSize: 13, margin: '4px 0' }}>Real-data model benchmark (this station&apos;s validated history)</h3>
              {cmp.benchmark?.available ? (
                <table>
                  <thead><tr><th>model</th><th className="num">7d RMSE</th><th className="num">1m RMSE</th><th className="num">6m RMSE</th></tr></thead>
                  <tbody>
                    {Object.entries(benchModels).map(([mn, bm]) => (
                      <tr key={mn}>
                        <td>{mn}</td>
                        {['7d', '1m', '6m'].map((h) => <td key={h} className="num">{bm[h]?.rmse != null ? `${fmt(bm[h].rmse, 2)} (n=${bm[h].n_eval})` : '—'}</td>)}
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : <div className="empty">{cmp.benchmark?.reason || 'Benchmark unavailable.'}</div>}
            </div>
            <div>
              <h3 style={{ fontSize: 13, margin: '4px 0' }}>Extraction-stage (proxy) forecasts</h3>
              {stage?.available ? (
                <table>
                  <thead><tr><th>model</th><th className="num">7d %</th><th className="num">1m %</th><th className="num">6m %</th></tr></thead>
                  <tbody>
                    {Object.entries(stage.models || {}).map(([mn, sv]) => (
                      <tr key={mn}>
                        <td>{mn}</td>
                        {sv.trained ? ['7d', '1m', '6m'].map((h) => <td key={h} className="num">{fmt(sv.horizons?.[h]?.yhat_stage_pct, 1)}%</td>) : <td colSpan={3} className="muted">Untrained for stage proxy</td>}
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : <div className="empty">{stage?.reason || 'Stage-proxy forecast unavailable.'}</div>}
            </div>
          </div>
        </>
      )}
    </div>
  )
}
