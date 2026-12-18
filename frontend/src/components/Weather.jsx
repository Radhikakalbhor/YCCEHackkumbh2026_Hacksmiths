import React, { useEffect, useMemo, useState } from 'react'
import { Bar, BarChart, CartesianGrid, ReferenceLine, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis } from 'recharts'
import { api, fmt } from '../api.js'

// Weather intelligence panels (lazy-loaded). Every value shows its provenance; gaps are shown, never filled.

const CAT_CLASS = { observed: 'cat-observed', reanalysis: 'cat-reanalysis', forecast: 'cat-forecast' }

export function Prov({ p, compact }) {
  if (!p || !p.category) return <span className="chip">provenance unavailable</span>
  return (
    <span className="prov">
      <span className={`chip ${CAT_CLASS[p.category] || ''}`} title="data category">{p.category}</span>
      {!compact && <span className="chip" title={p.source}>{(p.source || '').split(' (')[0]}</span>}
      {!compact && p.resolution && <span className="chip">{p.resolution}</span>}
      {p.quality && p.quality !== 'OK' && <span className="chip warn" title="data quality">{p.quality}</span>}
      {p.fetched_at && <span className="muted" title="fetched at">fetched {String(p.fetched_at).slice(0, 10)}</span>}
    </span>
  )
}

const val = (v, d = 1, unit = '') => (v == null ? <span className="muted">not available</span> : <>{fmt(v, d)}{unit}</>)
const rng = (a, d = 1, unit = '') => (!a ? <span className="muted">not available</span> :
  <>{fmt(a.mean, d)}{unit} <span className="muted">({fmt(a.min, d)}–{fmt(a.max, d)}, {a.n_cells} cell{a.n_cells > 1 ? 's' : ''})</span></>)

function useApi(path) {
  const [s, setS] = useState({ data: null, err: '' })
  useEffect(() => {
    let live = true
    setS({ data: null, err: '' })
    if (path) api(path).then((d) => live && setS({ data: d, err: '' })).catch((e) => live && setS({ data: null, err: String(e) }))
    return () => { live = false }
  }, [path])
  return s
}

// ------------------------------------------------------------------ Regional Weather Summary
export function WeatherSummaryCard() {
  const [district, setDistrict] = useState('')
  const all = useApi('/weather/summary')
  const cur = useApi(district ? `/weather/summary?district=${encodeURIComponent(district)}` : null)
  const s = district ? cur.data : all.data
  const err = district ? cur.err : all.err
  const districts = all.data?.districts || []
  return (
    <div className="card weather-card">
      <div className="card-head"><h2>Regional weather summary</h2>
        {districts.length > 0 && <select aria-label="district" value={district} onChange={(e) => setDistrict(e.target.value)}>
          <option value="">all mapped stations</option>{districts.map((d) => <option key={d}>{d}</option>)}</select>}
        <span className="sp" />
        {s?.cached_as_of && <span className={`chip ${s.forecast_stale ? 'warn' : ''}`} title="served from cache; no live API call per request">
          cached as of {String(s.cached_as_of).slice(0, 16).replace('T', ' ')} UTC{s.forecast_stale ? ' · stale' : ''}</span>}
      </div>
      {err && <p className="err">{err.startsWith('403') ? 'Your role has no map/weather access.' : err}</p>}
      {!s && !err && <p className="muted">Loading weather…</p>}
      {s && !s.available && <div className="empty">{s.why}</div>}
      {s?.available && <>
        <p className="muted" style={{ marginTop: 0 }}>{s.cells} weather cell(s) · {s.stations} station(s) with coordinates. Weather is context for groundwater: rainfall is not recharge.</p>
        <div className="kpis">
          <div className="kpi"><div className="kpi-label">current temperature</div><div className="kpi-val">{rng(s.current_temp_c?.value, 1, ' °C')}</div>
            <Prov p={s.current_temp_c} compact /></div>
          <div className="kpi"><div className="kpi-label">rain, last 7 days</div><div className="kpi-val">{rng(s.recent?.rain_7d_mm, 0, ' mm')}</div>
            <Prov p={s.recent} compact /></div>
          <div className="kpi"><div className="kpi-label">rain, last 30 days</div><div className="kpi-val">{rng(s.recent?.rain_30d_mm, 0, ' mm')}</div>
            <Prov p={s.recent} compact /></div>
          <div className="kpi"><div className="kpi-label">consecutive dry days</div><div className="kpi-val">{rng(s.recent?.consecutive_dry_days, 0)}</div>
            <span className="muted">rain &lt; 2.5 mm/day</span></div>
          <div className="kpi"><div className="kpi-label">next 7 days rain</div><div className="kpi-val">{rng(s.forecast_7d?.rain_total_mm, 0, ' mm')}</div>
            <Prov p={s.forecast_7d} compact /></div>
        </div>
        {s.recent?.note && <p className="muted">Recent values: {s.recent.note} (as of {s.recent.as_of}).</p>}
        {s.forecast_7d?.days?.length > 0 && <div style={{ height: 130 }}>
          <ResponsiveContainer><BarChart data={s.forecast_7d.days} margin={{ top: 4, right: 8, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="2 4" vertical={false} /><XAxis dataKey="date" fontSize={11} tickFormatter={(d) => String(d).slice(5, 10)} />
            <YAxis fontSize={11} unit=" mm" width={48} /><Tooltip formatter={(v, n) => [n === 'rain_mm' ? `${fmt(v, 1)} mm` : `${fmt(v, 0)} %`, n === 'rain_mm' ? 'rain (mean of cells)' : 'max rain probability']} />
            <Bar dataKey="rain_mm" name="rain_mm" fill="#0369a1" /></BarChart></ResponsiveContainer></div>}
        <ObservedIndicators obs={s.observed_indicators} />
        {s.missing?.length > 0 && <p className="notice">Missing: {s.missing.join('; ')}</p>}
      </>}
    </div>
  )
}

function ObservedIndicators({ obs }) {
  const keys = Object.keys(obs || {})
  if (!keys.length) return <div className="empty">No observed weather indicators yet (run weather-backfill).</div>
  return (
    <details style={{ marginTop: 8 }}><summary>Observed / reanalysis indicators (definitions and sources)</summary>
      <table><thead><tr><th>indicator</th><th className="num">value</th><th>as of</th><th>provenance</th></tr></thead>
        <tbody>{keys.map((k) => <tr key={k}><td title={obs[k].definition}>{k.replaceAll('_', ' ')}<div className="muted">{obs[k].definition}</div></td>
          <td className="num">{rng(obs[k].value, 1)}</td><td>{obs[k].as_of}</td><td><Prov p={obs[k]} /></td></tr>)}</tbody></table>
      <p className="muted">Deficits are proxy indicators, not IMD/CGWB drought assessments.</p>
    </details>
  )
}

// ------------------------------------------------------------------ weather-groundwater analytics
function Corr({ r }) {
  if (!r) return null
  if (r.status !== 'ok') return <span className="chip warn">{r.status} · n={r.n}</span>
  return <span className="chip" title={r.note}>ρ = {fmt(r.rho, 2)} [{fmt(r.ci90?.[0], 2)}, {fmt(r.ci90?.[1], 2)}] · n={r.n} · p={fmt(r.p, 3)} · {r.confidence} confidence</span>
}

function ScatterPanel({ title, a, x, y, xl, yl, filter }) {
  const pts = useMemo(() => (a?.points || []).filter((p) => p[x] != null && p[y] != null && filter(p)), [a, filter])
  return (
    <div className="card"><h3 className="h3">{title}</h3>
      {!a ? <div className="empty">Not computed yet (run weather-analytics).</div> : <>
        <Corr r={a} />
        {pts.length === 0 ? <div className="empty">No points for this filter.</div> :
          <div style={{ height: 200 }}><ResponsiveContainer><ScatterChart margin={{ top: 8, right: 8, left: 0, bottom: 8 }}>
            <CartesianGrid strokeDasharray="2 4" /><XAxis type="number" dataKey={x} name={xl} fontSize={11} />
            <YAxis type="number" dataKey={y} name={yl} fontSize={11} width={44} /><ZAxis range={[28, 28]} />
            <ReferenceLine y={0} stroke="var(--muted)" />
            <Tooltip cursor={{ strokeDasharray: '3 3' }} formatter={(v) => fmt(v, 2)} labelFormatter={() => ''} />
            <Scatter data={pts} fill="#0369a1" /></ScatterChart></ResponsiveContainer></div>}
        <p className="muted">x: {a.x} · y: {a.y}. {pts.length} point(s) shown.</p></>}
    </div>
  )
}

export function WeatherAnalytics() {
  const r = useApi('/weather/analytics?scope=all&limit=50')
  const [district, setDistrict] = useState(''), [year, setYear] = useState('')
  const by = useMemo(() => Object.fromEntries((r.data?.rows || []).map((x) => [x.analysis, x.payload])), [r.data])
  const pts = by.rain_vs_monsoon_rise?.points || []
  const districts = [...new Set(pts.map((p) => p.district).filter(Boolean))].sort()
  const years = [...new Set(pts.map((p) => p.year))].sort()
  const filter = useMemo(() => (p) => (!district || p.district === district) && (!year || String(p.year) === year), [district, year])
  const meta = by.meta
  if (r.err) return <div className="card"><h2>Weather × groundwater</h2><p className="err">{r.err}</p></div>
  if (!r.data) return <div className="card"><h2>Weather × groundwater</h2><p className="muted">Loading…</p></div>
  return (
    <div className="card">
      <div className="card-head"><h2>Weather × groundwater (season-aligned)</h2>
        <select aria-label="district filter" value={district} onChange={(e) => setDistrict(e.target.value)}><option value="">all districts</option>{districts.map((d) => <option key={d}>{d}</option>)}</select>
        <select aria-label="year filter" value={year} onChange={(e) => setYear(e.target.value)}><option value="">all years</option>{years.map((y) => <option key={y}>{y}</option>)}</select>
      </div>
      {meta && <p className="muted" style={{ marginTop: 0 }}>{meta.coverage?.vidarbha_qc_validated} QC-validated Vidarbha stations (of {meta.coverage?.vidarbha_mapped} with coordinates); {meta.atal}. {r.data.note}</p>}
      <div className="grid-even">
        <ScatterPanel title="Monsoon rainfall vs pre→post-monsoon rise" a={by.rain_vs_monsoon_rise} x="rain_interval_post_mm" y="monsoon_rise_m" xl="rain mm" yl="rise m" filter={filter} />
        <ScatterPanel title="Summer temperature vs summer deepening" a={by.summer_heat_vs_deepening} x="tmax_mean_pre_c" y="summer_deepening_m" xl="Tmax °C" yl="deepening m" filter={filter} />
        <ScatterPanel title="Rainfall deficit vs next-season change" a={by.deficit_vs_next_season} x="rain_post_anom_pct" y="next_season_change_m" xl="anomaly %" yl="change m" filter={filter} />
        <ScatterPanel title="Mar–May Tmax vs decline slope (6-hourly)" a={by.summer_tmax_vs_decline_slope} x="tmax_mean_c" y="slope_cm_per_day" xl="Tmax °C" yl="cm/day" filter={filter} />
      </div>
      <div className="grid-even">
        <div><h3 className="h3">Post-monsoon recovery vs own history</h3>
          {!by.post_monsoon_recovery ? <div className="empty">Not computed.</div> :
            <div className="table-wrap" style={{ maxHeight: 260 }}><table><thead><tr><th>station</th><th>year</th><th className="num">rise m</th><th className="num">own-history pctile</th><th className="num">rain anom %</th></tr></thead>
              <tbody>{by.post_monsoon_recovery.rows.filter(filter).map((x, i) => <tr key={i}><td className="mono">{x.station_id}</td><td>{x.year}</td><td className="num">{fmt(x.monsoon_rise_m)}</td>
                <td className="num">{x.own_history_years < 5 ? <span className="muted" title={`only ${x.own_history_years} year(s)`}>insufficient</span> : fmt(x.recovery_pctile_own_history, 0)}</td><td className="num">{fmt(x.rain_post_anom_pct, 0)}</td></tr>)}</tbody></table></div>}
        </div>
        <div><h3 className="h3">District × season comparison (Jun–Nov rainfall anomaly)</h3>
          {!by.district_season_comparison ? <div className="empty">Not computed.</div> : <>
            <div style={{ height: 200 }}><ResponsiveContainer><BarChart data={by.district_season_comparison.rows.filter(filter).map((x) => ({ ...x, label: `${x.district} ${x.year}` }))} margin={{ top: 4, right: 8, left: 0, bottom: 30 }}>
              <CartesianGrid strokeDasharray="2 4" vertical={false} /><XAxis dataKey="label" fontSize={10} angle={-30} textAnchor="end" interval={0} />
              <YAxis fontSize={11} unit="%" width={44} /><ReferenceLine y={-20} stroke="var(--crit)" strokeDasharray="4 3" /><ReferenceLine y={0} stroke="var(--muted)" />
              <Tooltip formatter={(v) => `${fmt(v, 0)} %`} /><Bar dataKey="rain_anom_pct" name="rain anomaly" fill="#0369a1" /></BarChart></ResponsiveContainer></div>
            <p className="muted">{by.district_season_comparison.note}. Dashed line: −20% (deficient, proxy).</p></>}
        </div>
      </div>
      {by.rain_response_lag_summary && <p className="muted">Rain → level response lag (6-hourly): median {val(by.rain_response_lag_summary.median_lag_days, 0, ' days')} across {by.rain_response_lag_summary.stations} station(s); {by.rain_response_lag_summary.method}.</p>}
    </div>
  )
}

// ------------------------------------------------------------------ station weather evidence + skill
export function WeatherEvidence({ stationId }) {
  const r = useApi(stationId ? `/weather/station/${encodeURIComponent(stationId)}` : null)
  if (!stationId) return null
  if (r.err) return <p className="muted">Weather evidence: {r.err.startsWith('404') ? 'no weather mapping for this station.' : r.err}</p>
  if (!r.data) return <p className="muted">Loading weather evidence…</p>
  const d = r.data
  if (!d.available) return <div className="notice">Weather: not joined — {d.why}.</div>
  const ws = d.weather_stress
  return (
    <div className="weather-evidence">
      <h3 className="h3">Weather evidence <span className="muted">cell {d.mapping.cell_id}</span></h3>
      {ws ? <p><span className={`chip stress-${ws.modifier}`}>{ws.modifier}</span> {ws.label}{ws.year ? ` · season ${ws.year}` : ''}
        {ws.rules_fired?.length > 0 && <span className="muted"> · rules: {ws.rules_fired.join(', ')}</span>}</p> : <p className="muted">Weather-stress modifier not available (needs QC-validated season-window levels).</p>}
      {ws?.evidence && <table><thead><tr><th>component</th><th className="num">value</th><th className="num">threshold</th><th>source</th></tr></thead>
        <tbody>{ws.evidence.map((e) => <tr key={e.component}><td>{e.component.replaceAll('_', ' ')}</td><td className="num">{val(e.value, 2)}</td><td className="num">{val(e.threshold, 1)}</td><td className="muted">{e.source}</td></tr>)}</tbody></table>}
      {d.rain_response_lag?.lag_days != null && <p className="muted">Rain → level response: best lag {d.rain_response_lag.lag_days} d (ρ {fmt(d.rain_response_lag.rho, 2)}, n={d.rain_response_lag.n}, {d.rain_response_lag.confidence} confidence).</p>}
      <details><summary>Latest weather indicators ({d.indicators?.length || 0})</summary>
        <table><tbody>{(d.indicators || []).map((i) => <tr key={i.indicator}><td title={i.definition}>{i.indicator.replaceAll('_', ' ')}</td><td className="num">{val(i.value, 1)}</td><td>{i.as_of}</td><td><Prov p={i} compact /></td></tr>)}</tbody></table></details>
    </div>
  )
}

export function WeatherSkill() {
  const r = useApi('/weather/skill')
  if (r.err) return r.err.startsWith('403') ? null : <p className="err">{r.err}</p>
  if (!r.data) return <p className="muted">Loading weather-vs-baseline skill…</p>
  const s = r.data.payload
  if (!s) return <div className="empty">{r.data.why}</div>
  const dec = s.decision || {}
  return (
    <div><h3 className="h3">Weather-augmented vs groundwater-only (same blind holdout, real QC-validated data)</h3>
      <table><thead><tr><th>pipeline / horizon</th><th>best groundwater-only</th><th className="num">RMSE</th><th>best with weather</th><th className="num">RMSE</th><th className="num">Δ RMSE</th><th>weather features</th></tr></thead>
        <tbody>{Object.entries(dec).map(([k, v]) => <tr key={k}><td>{k.replace('_', ' ')}</td><td>{v.best_groundwater_only || '—'}</td><td className="num">{fmt(v.rmse_gw, 3)}</td>
          <td>{v.best_weather || '—'}</td><td className="num">{fmt(v.rmse_weather, 3)}</td><td className="num">{fmt(v.delta_rmse, 3)}</td>
          <td>{v.why ? <span className="muted">{v.why}</span> : v.weather_on ? <span className="chip cat-observed">helps</span> : <span className="chip">off (no gain)</span>}</td></tr>)}</tbody></table>
      <p className="muted">{(s.notes || []).join(' ')}</p>
    </div>
  )
}
