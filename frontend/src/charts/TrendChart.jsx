import React, { useEffect, useMemo, useState } from 'react'
import { Area, Bar, ComposedChart, Legend, Line, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from 'recharts'
import { api, LABEL_COLORS } from '../api.js'

// Raw vs QC-clean series, QC flags overlaid, forecast band (conformal interval), rainfall bars.
export default function TrendChart({ stationId, refreshKey }) {
  const [d, setD] = useState(null), [err, setErr] = useState('')
  useEffect(() => {
    if (!stationId) return
    api(`/stations/${encodeURIComponent(stationId)}/series`).then(setD).catch((e) => setErr(String(e)))
  }, [stationId, refreshKey])

  const rows = useMemo(() => {
    if (!d) return []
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

  if (!stationId) return <p className="muted">Select a station on the map.</p>
  if (err) return <p className="err">{err}</p>
  return (
    <div style={{ width: '100%', height: 320 }}>
      <ResponsiveContainer>
        <ComposedChart data={rows} margin={{ top: 5, right: 20, left: 0, bottom: 5 }}>
          <XAxis dataKey="t" minTickGap={40} fontSize={11} />
          <YAxis yAxisId="d" reversed domain={['auto', 'auto']} fontSize={11} label={{ value: 'depth m bgl', angle: -90, position: 'insideLeft', fontSize: 11 }} />
          <YAxis yAxisId="r" orientation="right" fontSize={11} />
          <Tooltip />
          <Legend />
          <Bar yAxisId="r" dataKey="rain" name="rain mm" fill="#aecbfa" />
          <Area yAxisId="d" dataKey="band" name="forecast 90% band" fill="#fde293" stroke="none" connectNulls />
          <Line yAxisId="d" dataKey="raw" name="raw" stroke="#9aa0a6" dot={false} strokeWidth={1} />
          <Line yAxisId="d" dataKey="clean" name="QC-clean" stroke={LABEL_COLORS.NORMAL} dot={false} strokeWidth={1.5} />
          <Line yAxisId="d" dataKey="yhat" name="forecast" stroke="#e37400" strokeDasharray="4 3" connectNulls dot />
          <Scatter yAxisId="d" dataKey="flag" name="QC flag" fill={LABEL_COLORS.SENSOR_SPIKE} />
          <Scatter yAxisId="d" dataKey="depletion" name="true depletion" fill={LABEL_COLORS.TRUE_DEPLETION} />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  )
}
