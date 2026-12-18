import React, { useEffect, useState } from 'react'
import { api, fmt } from '../api.js'
import PipelineTimeline from '../components/PipelineTimeline.jsx'
import StationBrowser, { SummaryStrip } from '../components/StationBrowser.jsx'
import StationDetail from '../components/StationDetail.jsx'
import { UploadPanel } from '../components/Panels.jsx'
import { WeatherAnalytics, WeatherSkill, WeatherSummaryCard } from '../components/WeatherLazy.jsx'

// QC events, model metrics, raw vs clean data, CSV export.
export default function Researcher({ lang }) {
  const [sel, setSel] = useState(null), [qc, setQc] = useState(null), [m, setM] = useState({}), [k, setK] = useState(0)
  useEffect(() => { api('/metrics').then(setM).catch(() => {}) }, [k])
  useEffect(() => { setQc(null); if (sel) api(`/stations/${encodeURIComponent(sel)}/qc_events?limit=300`).then(setQc).catch(() => setQc([])) }, [sel, k])
  const qcr = m.qc_report?.heldout_types_and_magnitudes
  const fr = m.forecast_report?.metrics
  const sf = m.seasonal_forecast_report
  return (
    <>
      <SummaryStrip refreshKey={k} />
      <WeatherSummaryCard />
      <div className="grid2">
        <div className="card"><h2>Run a file through the pipeline</h2><UploadPanel lang={lang} onResult={() => setK(k + 1)} /></div>
        <div className="card"><h2>Live pipeline</h2><PipelineTimeline onDone={() => setK((x) => x + 1)} /></div>
      </div>
      <div className="grid-even">
        <StationBrowser onSelect={setSel} selected={sel} refreshKey={k} />
        <StationDetail stationId={sel} refreshKey={k} pdf={false} />
      </div>
      <div className="grid-even">
        <div className="card"><h2>QC events {sel && <span className="mono muted">{sel}</span>}</h2>
          {!sel ? <div className="empty">Select a station to see its QC events.</div> : !qc ? <p className="muted">Loading…</p> :
            qc.length === 0 ? <div className="empty">No QC events: every reading of this station passed QC.</div> :
              <div className="table-wrap"><table><thead><tr><th>period / ts</th><th>layer</th><th>label</th><th>status</th><th>why</th></tr></thead>
                <tbody>{qc.slice(0, 150).map((e) => {
                  const why = e.why ? JSON.parse(e.why) : {}
                  const txt = why.reason || [Object.keys(why.features || {}).slice(0, 3).join(', '), why.gates ? `gate: ${why.gates[0]}` : ''].filter(Boolean).join(' | ')
                  return <tr key={e.id}><td className="mono">{why.year ? `${why.year} ${why.season}` : e.ts.slice(0, 16)}</td><td><span className="chip">{e.layer}</span></td>
                    <td>{e.label}</td><td>{e.provisional ? 'provisional' : 'confirmed'}</td><td className="muted">{txt}</td></tr>
                })}</tbody></table></div>}
        </div>
        <div className="card"><h2>Model metrics</h2>
          {sf && <><h3 style={{ fontSize: 13, margin: '0 0 4px' }}>Seasonal forecasts: temporal holdout (last 2 years, embargoed), real data</h3>
            {Object.entries(sf.horizons || {}).map(([h, v]) => (
              <div key={h} style={{ marginBottom: 8 }}><div className="muted">{h.replace('_', ' ')}: n_train {v.n_train?.toLocaleString()}, n_test {v.n_test?.toLocaleString()}, best <b>{v.best}</b></div>
                <table><thead><tr><th>model</th><th className="num">RMSE m</th><th className="num">MAE m</th><th className="num">skill vs persistence</th><th className="num">90% cov.</th></tr></thead>
                  <tbody>{Object.entries(v.models || {}).map(([mn, x]) => <tr key={mn}><td>{mn}</td><td className="num">{fmt(x.rmse)}</td><td className="num">{fmt(x.mae)}</td><td className="num">{fmt(x.skill_vs_persistence, 3)}</td><td className="num">{fmt(x.coverage90_test, 2)}</td></tr>)}</tbody></table></div>))}</>}
          {qcr && <><h3 style={{ fontSize: 13, margin: '8px 0 4px' }}>DWLR QC held-out (synthetic), macro-F1 {qcr.macro_f1}</h3>
            <table><thead><tr><th>class</th><th className="num">P</th><th className="num">R</th></tr></thead><tbody>
              {Object.entries(qcr.per_class).filter(([c]) => c.toUpperCase() === c).map(([c, v]) => <tr key={c}><td>{c}</td><td className="num">{v.precision.toFixed(2)}</td><td className="num">{v.recall.toFixed(2)}</td></tr>)}
            </tbody></table></>}
          {fr && <><h3 style={{ fontSize: 13, margin: '8px 0 4px' }}>DWLR forecasts (synthetic)</h3>
            <table><thead><tr><th>model</th><th className="num">7d RMSE</th><th className="num">1m RMSE</th><th className="num">6m RMSE</th></tr></thead><tbody>
              {Object.entries(fr).map(([mn, v]) => <tr key={mn}><td>{mn}</td><td className="num">{fmt(v['7d']?.rmse, 3)}</td><td className="num">{fmt(v['1m']?.rmse, 3)}</td><td className="num">{fmt(v['6m']?.rmse, 3)}</td></tr>)}
            </tbody></table></>}
          <WeatherSkill />
          {!sf && !qcr && !fr && <div className="empty">No evaluation reports found in eval/.</div>}
        </div>
      </div>
      <WeatherAnalytics />
    </>
  )
}
