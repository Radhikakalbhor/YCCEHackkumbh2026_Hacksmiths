import React, { useEffect, useMemo, useState } from 'react'
import { Area, Bar, CartesianGrid, ComposedChart, ErrorBar, Legend, Line, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from 'recharts'
import { api, LABEL_COLORS, SEASON_COLORS, SEASON_LABEL } from '../api.js'

// DWLR: raw vs QC-clean, QC flags, forecast band (conformal), rainfall bars.
// Seasonal: one line per season across years (usable readings), flagged raw readings as points, forecasts with
// 90% intervals. X is the survey YEAR: no dates are invented for seasonal readings.
export default function TrendChart({ stationId, refreshKey }) {
  const [d, setD] = useState(null), [err, setErr] = useState('')
  useEffect(() => {
    setD(null); setErr('')
    if (stationId) api(`/stations/${encodeURIComponent(stationId)}/series`).then(setD).catch((e) => setErr(String(e)))
  }, [stationId, refreshKey])
  if (!stationId) return null
  if (err) return <p className="err">{err}</p>
  if (!d) return <p className="muted">Loading series…</p>
  return d.resolution === 'seasonal' ? <Seasonal d={d} /> : <Dwlr d={d} />
}

function Seasonal({ d }) {
  const { rows, seasons, nFlag } = useMemo(() => {
    const by = new Map(), seasons = new Set()
    let nFlag = 0
    d.seasonal.forEach((r) => {
      const o = by.get(r.year) || { year: r.year }
      seasons.add(r.season)
      if (r.usable) o[r.season] = r.value_clean_m
      else if (r.value_raw_m != null) { o[`flag_${r.season}`] = r.value_raw_m; o[`why_${r.season}`] = `${r.label}: ${r.reason || ''}`; nFlag++ }
      by.set(r.year, o)
    })
    d.forecast.forEach((f) => {
      const y = +String(f.target_ts).slice(0, 4)
      const o = by.get(y) || { year: y }
      o[`fc_${f.horizon}`] = f.yhat
      o[`fcerr_${f.horizon}`] = f.lo != null ? [f.yhat - f.lo, f.hi - f.yhat] : [0, 0]
      by.set(y, o)
    })
    return { rows: [...by.values()].sort((a, b) => a.year - b.year), seasons: [...seasons], nFlag }
  }, [d])
  if (!d.seasonal.length) return <div className="empty">No readings stored for this station.</div>
  const usable = d.seasonal.filter((r) => r.usable).length
  return (
    <>
      <div style={{ width: '100%', height: 300 }} role="img" aria-label={`Seasonal depth by year: ${usable} usable readings, ${nFlag} flagged`}>
        <ResponsiveContainer>
          <ComposedChart data={rows} margin={{ top: 8, right: 16, left: 0, bottom: 4 }}>
            <CartesianGrid strokeDasharray="2 4" vertical={false} />
            <XAxis dataKey="year" type="number" domain={['dataMin', 'dataMax']} allowDecimals={false} fontSize={11} />
            <YAxis reversed domain={['auto', 'auto']} fontSize={11} width={48} label={{ value: 'depth m bgl', angle: -90, position: 'insideLeft', fontSize: 11 }} />
            <Tooltip formatter={(v, n) => [typeof v === 'number' ? `${v.toFixed(2)} m` : v, n]} />
            <Legend />
            {seasons.map((s) => <Line key={s} dataKey={s} name={`${SEASON_LABEL[s] || s} (QC-clean)`} stroke={SEASON_COLORS[s]} strokeWidth={2} dot={{ r: 3 }} connectNulls={false} />)}
            {seasons.map((s) => <Scatter key={`f${s}`} dataKey={`flag_${s}`} name={`${SEASON_LABEL[s] || s} flagged`} fill={LABEL_COLORS.OUTLIER} shape="cross" />)}
            {['next_season', 'next_year'].map((h) => (
              <Scatter key={h} dataKey={`fc_${h}`} name={`forecast ${h.replace('_', ' ')} (90%)`} fill={h === 'next_season' ? '#0f766e' : '#7c3aed'} shape="diamond">
                <ErrorBar dataKey={`fcerr_${h}`} width={6} strokeWidth={1.5} stroke={h === 'next_season' ? '#0f766e' : '#7c3aed'} direction="y" />
              </Scatter>))}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <p className="muted">{usable} usable / {d.seasonal.length} readings. Flagged readings (status, outlier, seasonal jump) are shown as crosses and excluded from analytics, forecasts and alerts.</p>
    </>
  )
}

function Dwlr({ d }) {
  const rows = useMemo(() => {
    const by = new Map()
    const day = (t) => String(t).slice(0, 10)
    d.clean.forEach((r) => {
      const k = day(r.ts)
      const o = by.get(k) || { t: k }
      o.raw = r.value_raw_m; o.clean = r.value_clean_m
      if (r.label !== 'NORMAL' && r.label !== 'TRUE_DEPLETION') { o.flag = r.value_raw_m ?? r.value_clean_m; o.label = r.label }
      if (r.label === 'TRUE_DEPLETION') o.depletion = r.value_clean_m
      by.set(k, o)
    })
    d.rain.forEach((r) => { const k = day(r.ts); const o = by.get(k) || { t: k }; o.rain = (o.rain || 0) + (r.rainfall_mm || 0); by.set(k, o) })
    d.forecast.forEach((f) => {
      const k = day(f.target_ts); const o = by.get(k) || { t: k }
      o.yhat = f.yhat; o.band = [f.lo, f.hi]; by.set(k, o)
    })
    const out = [...by.values()].sort((a, b) => (a.t < b.t ? -1 : 1))
    const last = [...out].reverse().find((o) => o.clean != null)
    if (last) { last.yhat = last.clean; last.band = [last.clean, last.clean] }      // connect band to last obs
    return out
  }, [d])
  if (!d.clean.length) return <div className="empty">No QC-processed readings for this station yet.</div>
  return (
    <div style={{ width: '100%', height: 300 }}>
      <ResponsiveContainer>
        <ComposedChart data={rows} margin={{ top: 5, right: 20, left: 0, bottom: 5 }}>
          <CartesianGrid strokeDasharray="2 4" vertical={false} />
          <XAxis dataKey="t" minTickGap={40} fontSize={11} />
          <YAxis yAxisId="d" reversed domain={['auto', 'auto']} fontSize={11} label={{ value: 'depth m bgl', angle: -90, position: 'insideLeft', fontSize: 11 }} />
          <YAxis yAxisId="r" orientation="right" fontSize={11} />
          <Tooltip />
          <Legend />
          <Bar yAxisId="r" dataKey="rain" name="rain mm" fill="#93c5fd" />
          <Area yAxisId="d" dataKey="band" name="forecast 90% band" fill="#fde68a" stroke="none" connectNulls />
          <Line yAxisId="d" dataKey="raw" name="raw" stroke="#94a3b8" dot={false} strokeWidth={1} />
          <Line yAxisId="d" dataKey="clean" name="QC-clean" stroke={LABEL_COLORS.NORMAL} dot={false} strokeWidth={1.5} />
          <Line yAxisId="d" dataKey="yhat" name="forecast" stroke="#b45309" strokeDasharray="4 3" connectNulls dot />
          <Scatter yAxisId="d" dataKey="flag" name="QC flag" fill={LABEL_COLORS.SENSOR_SPIKE} />
          <Scatter yAxisId="d" dataKey="depletion" name="true depletion" fill={LABEL_COLORS.TRUE_DEPLETION} />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  )
}
