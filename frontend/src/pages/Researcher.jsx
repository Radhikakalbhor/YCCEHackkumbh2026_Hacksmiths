import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import StationMap from '../map/StationMap.jsx'
import TrendChart from '../charts/TrendChart.jsx'
import PipelineTimeline from '../components/PipelineTimeline.jsx'
import { Exports, UploadPanel } from '../components/Panels.jsx'

// QC events, model metrics, raw vs clean data, CSV export.
export default function Researcher({ lang }) {
  const [sel, setSel] = useState(null), [qc, setQc] = useState([]), [m, setM] = useState({}), [k, setK] = useState(0)
  useEffect(() => { api('/metrics').then(setM).catch(() => {}) }, [k])
  useEffect(() => { if (sel) api(`/stations/${encodeURIComponent(sel)}/qc_events?limit=300`).then(setQc).catch(() => setQc([])) }, [sel, k])
  const qcr = m.qc_report?.heldout_types_and_magnitudes
  const fr = m.forecast_report?.metrics
  return (
    <>
      <div className="card"><h2>Run a file through the pipeline</h2><UploadPanel lang={lang} onResult={() => setK(k + 1)} /></div>
      <div className="grid2">
        <div className="card"><h2>Stations</h2><StationMap onSelect={setSel} refreshKey={k} /></div>
        <div className="card"><h2>Live pipeline</h2><PipelineTimeline onDone={() => setK((x) => x + 1)} /></div>
      </div>
      <div className="card"><h2>Raw vs clean: {sel || '—'} <Exports stationId={sel} pdf={false} /></h2><TrendChart stationId={sel} refreshKey={k} /></div>
      <div className="grid2">
        <div className="card"><h2>QC events</h2>
          <table><thead><tr><th>ts</th><th>label</th><th>status</th><th>conf.</th><th>why (top evidence)</th></tr></thead>
            <tbody>{qc.slice(0, 120).map((e) => {
              const why = e.why ? JSON.parse(e.why) : {}
              const top = Object.keys(why.features || {}).slice(0, 3).join(', ')
              return <tr key={e.id}><td>{e.ts.slice(0, 16)}</td><td>{e.label}</td><td>{e.provisional ? 'provisional' : 'confirmed'}</td>
                <td>{Number(e.confidence).toFixed(2)}</td><td className="muted">{top}{why.gates ? ` | gate: ${why.gates[0]}` : ''}</td></tr>
            })}</tbody></table>
        </div>
        <div className="card"><h2>Model metrics (synthetic evaluation)</h2>
          {qcr && <><b>QC held-out macro-F1 {qcr.macro_f1}</b>
            <table><thead><tr><th>class</th><th>P</th><th>R</th></tr></thead><tbody>
              {Object.entries(qcr.per_class).filter(([c]) => c.toUpperCase() === c).map(([c, v]) => <tr key={c}><td>{c}</td><td>{v.precision.toFixed(2)}</td><td>{v.recall.toFixed(2)}</td></tr>)}
            </tbody></table></>}
          {fr && <table style={{ marginTop: 8 }}><thead><tr><th>model</th><th>7d RMSE</th><th>1m RMSE</th><th>6m RMSE</th></tr></thead><tbody>
            {Object.entries(fr).map(([mn, v]) => <tr key={mn}><td>{mn}</td><td>{v['7d']?.rmse}</td><td>{v['1m']?.rmse}</td><td>{v['6m']?.rmse}</td></tr>)}
          </tbody></table>}
        </div>
      </div>
    </>
  )
}
