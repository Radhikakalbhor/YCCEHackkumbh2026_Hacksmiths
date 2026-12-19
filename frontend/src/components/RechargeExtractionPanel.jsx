import React, { useEffect, useState } from 'react'
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api, fmt, RISK_COLORS, RISK_ORDER, riskClass } from '../api.js'

export default function RechargeExtractionPanel({ onSelectStation }) {
  const [data, setData] = useState(null)
  const [err, setErr] = useState('')
  const [k, setK] = useState(0)

  useEffect(() => {
    setErr('')
    api('/analytics/summary').then(setData).catch((e) => setErr(String(e)))
  }, [k])

  const riskChart = data
    ? RISK_ORDER.filter((rk) => data.risk_distribution?.[rk]).map((rk) => ({ name: rk, count: data.risk_distribution[rk] }))
    : []

  const av = data?.availability || {}

  return (
    <div className="card" aria-label="Recharge and Extraction Analytics">
      <div className="card-head">
        <h2>Recharge &amp; Extraction Analytics</h2>
        <span className="sp" />
        <button type="button" onClick={() => setK((x) => x + 1)}>Refresh</button>
      </div>

      {err && <p className="err" role="alert">{err}</p>}
      {!data && !err && <p className="muted">Loading analytics summary…</p>}

      {data && (
        <>
          <div className="kpis" style={{ marginBottom: 12 }}>
            <div className="kpi"><div className="v">{data.stations_analyzed.toLocaleString()}</div><div className="l">Analyzed stations</div></div>
            <div className="kpi"><div className="v" style={{ color: 'var(--crit)' }}>{data.trends.falling.toLocaleString()}</div><div className="l">Falling (deepening)</div></div>
            <div className="kpi"><div className="v" style={{ color: 'var(--ok)' }}>{data.trends.rising.toLocaleString()}</div><div className="l">Rising (improving)</div></div>
            <div className="kpi"><div className="v">{data.trends.steady.toLocaleString()}</div><div className="l">Steady</div></div>
            <div className="kpi"><div className="v">{data.seasonal_recovery.recovered.toLocaleString()}</div><div className="l">Monsoon recovery (+)</div></div>
            <div className="kpi"><div className="v">{data.seasonal_recovery.median_latest_rise_m != null ? `${fmt(data.seasonal_recovery.median_latest_rise_m)} m` : '—'}</div><div className="l">Median pre→post rise</div></div>
          </div>

          <div className="grid-even" style={{ marginBottom: 12 }}>
            <div>
              <h3 style={{ fontSize: 13, margin: '0 0 6px' }}>Statistical groundwater risk distribution</h3>
              {riskChart.length === 0 ? <div className="empty">No analyzed risk records.</div> : (
                <div style={{ height: 190 }}>
                  <ResponsiveContainer>
                    <BarChart data={riskChart} margin={{ top: 4, right: 8, left: 0, bottom: 0 }}>
                      <CartesianGrid strokeDasharray="2 4" vertical={false} />
                      <XAxis dataKey="name" fontSize={11} />
                      <YAxis fontSize={11} width={48} />
                      <Tooltip formatter={(v) => [Number(v).toLocaleString(), 'stations']} />
                      <Bar dataKey="count">
                        {riskChart.map((d) => (
                          <Cell key={d.name} fill={RISK_COLORS[d.name] || '#64748b'} />
                        ))}
                      </Bar>
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              )}
              <dl className="kv" style={{ marginTop: 8, fontSize: 12 }}>
                <dt>DWLR median slope</dt><dd>{data.trends.dwlr_median_slope_m_per_yr != null ? `${fmt(data.trends.dwlr_median_slope_m_per_yr, 3)} m/yr` : 'Data unavailable'}</dd>
                <dt>Seasonal pre-monsoon median</dt><dd>{data.trends.seasonal_pre_median_slope_m_per_yr != null ? `${fmt(data.trends.seasonal_pre_median_slope_m_per_yr, 3)} m/yr` : 'Data unavailable'}</dd>
                <dt>Seasonal post-monsoon median</dt><dd>{data.trends.seasonal_post_median_slope_m_per_yr != null ? `${fmt(data.trends.seasonal_post_median_slope_m_per_yr, 3)} m/yr` : 'Data unavailable'}</dd>
              </dl>
            </div>

            <div>
              <h3 style={{ fontSize: 13, margin: '0 0 6px' }}>Fastest-deepening stations (derived Theil–Sen slope)</h3>
              {!data.top_deepening?.length ? <div className="empty">No slope records available.</div> : (
                <div className="table-wrap" style={{ maxHeight: 240 }}>
                  <table>
                    <thead><tr><th>station</th><th>res</th><th>risk</th><th className="num">m/yr</th></tr></thead>
                    <tbody>
                      {data.top_deepening.map((s) => (
                        <tr
                          key={s.station_id}
                          className="clickable"
                          tabIndex={0}
                          style={{ cursor: 'pointer' }}
                          onClick={() => onSelectStation && onSelectStation(s.station_id)}
                          onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && onSelectStation && onSelectStation(s.station_id)}
                        >
                          <td className="mono" style={{ textDecoration: 'underline' }}>{s.station_id}</td>
                          <td><span className="chip">{s.resolution}</span></td>
                          <td><span className={`badge ${riskClass(s.risk)}`}>{s.risk}</span></td>
                          <td className="num">{fmt(s.slope_m_per_yr, 3)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>

          <div className="notice" style={{ display: 'grid', gap: 4, fontSize: 12 }}>
            <div><b>Seasonal recovery:</b> {data.seasonal_recovery.note} ({data.seasonal_recovery.recovered.toLocaleString()} recovered · {data.seasonal_recovery.no_recovery.toLocaleString()} no recovery · {data.seasonal_recovery.no_paired_year.toLocaleString()} no paired pre/post year).</div>
            {!av.has_rainfall && <div><b>Rainfall correlation &amp; lag:</b> {av.rainfall_reason}</div>}
            {!av.has_extraction && <div><b>Official extraction stage (%):</b> {av.extraction_reason}</div>}
            {!av.has_aquifer_classification && <div><b>Aquifer-specific classification:</b> {av.aquifer_reason} Statistical risk above is derived from water-level decline trends only.</div>}
            {!av.norms_verified && <div><b>WTF / RIF recharge norms:</b> {av.norms_reason}</div>}
          </div>
        </>
      )}
    </div>
  )
}
